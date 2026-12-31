"""Tests for recursive structural profiling, envelope/polymorphism detection, and files 05 & 10."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.agents.graph import ConnectorSynthesisPipeline
from app.agents.prompts import (
    build_code_synthesis_messages,
    build_mapping_messages,
    extract_structural_profile,
)
from app.agents.state import (
    ConnectorGenerateRequest,
    FieldMappingDecision,
    SchemaMappingPlan,
)
from app.config import Settings
from app.sandbox.docker_runner import DockerSandboxRunner
from tests.test_agent_pipeline import ScriptedLLM

REPO_ROOT = Path(__file__).resolve().parents[2]
_CANDIDATE_TESTSET_DIRS = (
    REPO_ROOT / "messy_testset",
    Path(
        r"C:\Users\H P\.gemini\antigravity\brain\c0a82ed2-f549-40cf-8cd8-d5d29a684869\scratch\messy_testset\messy_testset"
    ),
)
MESSY_TESTSET_DIR = next((p for p in _CANDIDATE_TESTSET_DIRS if p.is_dir()), None)

_ALLOWED_PATTERN_CLASSES = {
    "iso_date",
    "epoch",
    "numeric_string",
    "email_like",
    "phone_like",
    "boolean_like",
    "free_text",
    None,
}


def _live_docker_ready() -> bool:
    if not DockerSandboxRunner.is_docker_available():
        return False
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return False
    proc = subprocess.run(
        [docker_bin, "image", "inspect", "syncforge-sandbox:latest"],
        capture_output=True,
        timeout=5.0,
        check=False,
    )
    return proc.returncode == 0


def _collect_all_key_names(node: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(k, str):
                keys.add(k)
            keys.update(_collect_all_key_names(v))
    elif isinstance(node, list):
        for item in node:
            keys.update(_collect_all_key_names(item))
    return keys


def _collect_all_scalar_values(node: Any) -> set[str]:
    """Collect distinct string/number values from sample inputs to assert zero leakage."""
    collected: set[str] = set()
    if isinstance(node, dict):
        for v in node.values():
            collected.update(_collect_all_scalar_values(v))
    elif isinstance(node, list):
        for item in node:
            collected.update(_collect_all_scalar_values(item))
    elif isinstance(node, str):
        s = node.strip()
        # Exclude short generic tokens/digits <= 2 chars that can match JSON structural field/count literals.
        if len(s) >= 3:
            collected.add(s)
    elif isinstance(node, (int, float)) and not isinstance(node, bool):
        s = str(node)
        if len(s) >= 4:
            collected.add(s)
    return collected


def _customer_target_schema() -> list[dict[str, Any]]:
    return [
        {
            "name": "customer_id",
            "field_type": "string",
            "required": True,
            "primary_key": True,
            "description": "8-character zero-padded customer ID",
        },
        {"name": "full_name", "field_type": "string", "required": True, "description": "Full name"},
        {"name": "email", "field_type": "string", "required": True, "description": "Primary email"},
        {"name": "phone", "field_type": "string", "required": True, "description": "E.164 phone or null"},
        {"name": "signup_date", "field_type": "string", "required": True, "description": "ISO YYYY-MM-DD date"},
        {"name": "plan", "field_type": "string", "required": True, "description": "Plan tier or null"},
        {"name": "mrr", "field_type": "decimal", "required": True, "description": "MRR Decimal quantized 2dp"},
        {"name": "active", "field_type": "boolean", "required": True, "description": "Active boolean"},
        {"name": "country", "field_type": "string", "required": True, "description": "Country name"},
    ]


class TestRecursiveStructuralProfile:
    def test_recursive_paths_array_selector_and_strict_per_path_keys(self) -> None:
        rows = [
            {
                "id": "43464098",
                "name": {"first": "Muskan", "last": "Kesarwani"},
                "contact": {
                    "emails": [
                        {"type": "personal", "value": "alt0@acme-secret.net", "primary": False},
                        {"type": "work", "value": "lead0@acme-secret.com", "primary": True},
                    ],
                    "phone": "+915018159083",
                },
                "billing": {"plan": "Pro", "amount": {"value": "2073.55", "currency": "USD"}},
                "meta": {"signup": "2022-03-18T00:00:00Z", "active": True, "country": "Germany"},
            },
            {
                "id": "12175295",
                "name": {"first": "Rohan", "last": "Patel"},
                "contact": {
                    "emails": [
                        {"type": "work", "value": "lead1@acme-secret.com", "primary": True},
                        {"type": "personal", "value": "alt1@acme-secret.net", "primary": False},
                    ],
                    "phone": None,
                },
                "billing": {"plan": "Free", "amount": {"value": "44.22", "currency": "USD"}},
                "meta": {"signup": "2022-04-12T00:00:00Z", "active": False, "country": "Germany"},
            },
        ]

        profile = extract_structural_profile(rows)
        serialized = json.dumps(profile)

        assert profile["records_path"] is None
        assert profile["record_count"] == 2
        assert profile["truncated"] is False

        # Every emitted path contains only permitted structural metadata keys and zero raw values
        expected_base_keys = {"path", "types", "presence_rate", "uniqueness_ratio", "array_length", "pattern_class"}
        for item in profile["paths"]:
            assert set(item.keys()) <= (expected_base_keys | {"selectable_by"})
            assert set(item["types"].keys()) == {"str", "int", "float", "bool", "null"}
            assert item["pattern_class"] in _ALLOWED_PATTERN_CLASSES

        by_path = {item["path"]: item for item in profile["paths"]}
        for required_path in (
            "id",
            "name.first",
            "name.last",
            "contact.emails",
            "contact.emails[].type",
            "contact.emails[].value",
            "contact.emails[].primary",
            "contact.phone",
            "billing.plan",
            "billing.amount.value",
            "billing.amount.currency",
            "meta.signup",
            "meta.active",
            "meta.country",
        ):
            assert required_path in by_path

        # Container-only intermediate objects are not emitted as flat leaves
        assert "contact" not in by_path
        assert "meta" not in by_path
        assert "billing" not in by_path

        assert by_path["contact.emails"]["array_length"] == {"min": 2, "max": 2, "avg": 2.0}
        assert by_path["contact.emails[].value"]["pattern_class"] == "email_like"
        assert by_path["contact.emails[].value"]["uniqueness_ratio"] == 1.0
        assert by_path["contact.emails[].value"]["selectable_by"] == "selectable_by(primary)"
        assert by_path["contact.emails[].primary"]["pattern_class"] == "boolean_like"
        assert "selectable_by" not in by_path["contact.emails[].primary"]
        assert by_path["contact.phone"]["types"] == {"str": 1, "int": 0, "float": 0, "bool": 0, "null": 1}
        assert by_path["billing.amount.value"]["pattern_class"] == "numeric_string"
        assert by_path["billing.amount.currency"]["uniqueness_ratio"] == 0.5
        assert by_path["meta.signup"]["pattern_class"] == "iso_date"
        assert by_path["meta.country"]["pattern_class"] == "free_text"

        for secret in (
            "Muskan",
            "Kesarwani",
            "Rohan",
            "Patel",
            "alt0@acme-secret.net",
            "lead0@acme-secret.com",
            "+915018159083",
            "2073.55",
            "44.22",
            "Germany",
            "USD",
            "personal",
            "work",
            "43464098",
        ):
            assert secret not in serialized

    def test_custom_boolean_sibling_selector_not_hardcoded_to_primary(self) -> None:
        rows = [
            {
                "addresses": [
                    {"city": "Austin", "is_default": False},
                    {"city": "Berlin", "is_default": True},
                ]
            }
        ]
        profile = extract_structural_profile(rows)
        by_path = {item["path"]: item for item in profile["paths"]}
        assert by_path["addresses[].city"]["selectable_by"] == "selectable_by(is_default)"
        assert "Austin" not in json.dumps(profile)
        assert "Berlin" not in json.dumps(profile)

    def test_envelope_detection_ignores_pagination_and_picks_largest_array(self) -> None:
        envelope = {
            "page": 1,
            "next": "cursor_secret_token_xyz",
            "total_pages": 4,
            "facets": [{"label": "tier"}, {"label": "country"}],
            "data": {
                "records": [
                    {"id": "1001", "email": "a@example.com", "createdAt": 1754006400},
                    {"customer_id": "1002", "e_mail": "b@example.com", "createdAt": 1754006401},
                    {"ID": "1003", "contactEmail": "c@example.com", "createdAt": 1754006402},
                ]
            },
        }
        profile = extract_structural_profile(envelope)
        serialized = json.dumps(profile)

        assert profile["records_path"] == "data.records"
        assert profile["record_count"] == 3
        assert len(profile["clusters"]) == 3
        assert {c["share"] for c in profile["clusters"]} == {round(1 / 3, 4)}

        paths = {item["path"]: item for item in profile["paths"]}
        assert "page" not in paths
        assert "next" not in paths
        assert "facets[].label" not in paths
        assert "id" in paths
        assert "customer_id" in paths
        assert "ID" in paths
        assert paths["createdAt"]["pattern_class"] == "epoch"
        assert "cursor_secret_token_xyz" not in serialized
        assert "a@example.com" not in serialized

    def test_ndjson_input_and_depth_breadth_caps(self) -> None:
        ndjson_lines = "\n".join(
            [
                json.dumps({"customer_id": 43464098, "signup_date": 1647561600, "active": 1}),
                json.dumps({"customer_id": "07912729", "signup_date": "2022-04-12", "active": "yes"}),
            ]
        )
        nd_profile = extract_structural_profile(ndjson_lines)
        assert nd_profile["records_path"] is None
        assert nd_profile["record_count"] == 2
        nd_paths = {p["path"]: p for p in nd_profile["paths"]}
        assert nd_paths["customer_id"]["types"] == {"str": 1, "int": 1, "float": 0, "bool": 0, "null": 0}
        assert nd_paths["signup_date"]["pattern_class"] in {"iso_date", "epoch"}

        # Depth cap stops runaway nesting
        deep: dict[str, Any] = {"leaf": "secret_deep_val"}
        for idx in range(12):
            deep = {f"lvl_{idx}": deep}
        deep_profile = extract_structural_profile([deep], max_depth=4)
        assert deep_profile["truncated"] is True
        assert all(p["path"].count(".") < 4 for p in deep_profile["paths"])
        assert "secret_deep_val" not in json.dumps(deep_profile)

        # Breadth cap stops wide object explosion
        wide = {f"col_{i:03d}": f"secret_val_{i}" for i in range(80)}
        wide_profile = extract_structural_profile([wide], max_paths=15, max_children_per_node=10)
        assert wide_profile["truncated"] is True
        assert len(wide_profile["paths"]) <= 15
        assert "secret_val_" not in json.dumps(wide_profile)

    def test_mapper_schema_accepts_paths_aliases_and_array_selector(self) -> None:
        plan = SchemaMappingPlan.model_validate(
            {
                "records_path": "data.records",
                "mappings": [
                    {
                        "target_field": "customer_id",
                        "source_fields": ["id", "customer_id", "ID"],
                        "transformation_rule": "Coalesce id aliases and restore 8-char zero-padding",
                        "confidence": 0.99,
                    },
                    {
                        "target_field": "email",
                        "source_fields": ["contact.emails[].value"],
                        "transformation_rule": "Select email element where primary is true",
                        "confidence": 0.98,
                        "select_by": "primary",
                    },
                    {
                        "target_field": "country",
                        "source_fields": ["meta.country"],
                        "transformation_rule": "Normalize nested country string",
                        "confidence": 0.99,
                    },
                ],
                "unmapped_source_fields": ["contact.emails[].type", "billing.amount.currency"],
                "notes": "Nested paths and polymorphic alias mapping",
            }
        )
        assert plan.records_path == "data.records"
        assert plan.mappings[0].source_fields == ["id", "customer_id", "ID"]
        assert plan.mappings[1].select_by == "primary"

        # Mapper and codegen prompts reference recursive features clearly
        msgs = build_mapping_messages(
            source_name="nested_json",
            target_name="canonical",
            source_schema=[{"name": "data", "inferred_type": "object", "description": "envelope"}],
            target_schema=_customer_target_schema(),
            structural_profile={"records_path": "data.records", "clusters": [], "paths": []},
        )
        assert "records_path" in str(msgs[0].content)
        assert "selectable_by" in str(msgs[0].content)

        code_msgs = build_code_synthesis_messages(
            entrypoint="transform",
            mapping_plan=plan.model_dump(),
            source_schema=[],
            target_schema=_customer_target_schema(),
            structural_profile={},
            attempt=1,
        )
        assert "ENVELOPE UNWRAPPING" in str(code_msgs[0].content)
        assert "ARRAY ELEMENT SELECTION" in str(code_msgs[0].content)


@pytest.mark.skipif(MESSY_TESTSET_DIR is None, reason="messy_testset dataset directory not available")
class TestMessyFilesZeroLeakAndEndToEnd:
    def test_zero_raw_values_leak_across_files_05_06_10_and_12(self) -> None:
        assert MESSY_TESTSET_DIR is not None
        datasets = [
            json.loads((MESSY_TESTSET_DIR / "05_nested_customers.json").read_text(encoding="utf-8")),
            (MESSY_TESTSET_DIR / "06_ndjson_type_drift.jsonl").read_text(encoding="utf-8"),
            json.loads((MESSY_TESTSET_DIR / "10_inconsistent_keys_envelope.json").read_text(encoding="utf-8")),
        ]
        for raw_dataset in datasets:
            profile = extract_structural_profile(raw_dataset)
            serialized = json.dumps(profile, ensure_ascii=False)
            parsed_for_vals = (
                [json.loads(ln) for ln in raw_dataset.splitlines() if ln.strip()]
                if isinstance(raw_dataset, str)
                else raw_dataset
            )
            schema_keys = _collect_all_key_names(parsed_for_vals)
            for secret in _collect_all_scalar_values(parsed_for_vals) - schema_keys:
                assert secret not in serialized
            # Structurally prove no value strings exist outside key names, paths, selectors, and fixed enums
            allowed_enums = {p for p in _ALLOWED_PATTERN_CLASSES if p is not None}
            for item in profile["paths"]:
                assert item["pattern_class"] in _ALLOWED_PATTERN_CLASSES
                path_parts = {seg.rstrip("[]") for seg in item["path"].split(".")}
                assert path_parts <= (schema_keys | {""})
                if "selectable_by" in item:
                    sel_key = item["selectable_by"].removeprefix("selectable_by(").removesuffix(")")
                    assert sel_key in schema_keys
            assert not any(
                v in allowed_enums and len(v) > 3 and v in _collect_all_scalar_values(parsed_for_vals) - schema_keys
                for v in allowed_enums
            )

        # Also assert zero PII tokens from 12_pii_in_freetext.csv + truth/pii_12_expected.json
        with (MESSY_TESTSET_DIR / "12_pii_in_freetext.csv").open("r", encoding="utf-8", newline="") as fh:
            rows_12 = list(csv.DictReader(fh))
        pii_expected = json.loads((MESSY_TESTSET_DIR / "truth/pii_12_expected.json").read_text(encoding="utf-8"))
        profile_12 = json.dumps(extract_structural_profile(rows_12), ensure_ascii=False)
        for pii_item in pii_expected if isinstance(pii_expected, list) else pii_expected.values():
            if isinstance(pii_item, dict):
                for v in pii_item.values():
                    if isinstance(v, str) and len(v.strip()) >= 3:
                        assert v.strip() not in profile_12
            elif isinstance(pii_item, list):
                for v in pii_item:
                    if isinstance(v, str) and len(v.strip()) >= 3:
                        assert v.strip() not in profile_12
            elif isinstance(pii_item, str) and len(pii_item.strip()) >= 3:
                assert pii_item.strip() not in profile_12

    def test_file_05_and_file_10_profile_structure_exactness(self) -> None:
        assert MESSY_TESTSET_DIR is not None

        # File 05: nested objects + email primary array
        rows_05 = json.loads((MESSY_TESTSET_DIR / "05_nested_customers.json").read_text(encoding="utf-8"))
        p05 = extract_structural_profile(rows_05)
        assert p05["records_path"] is None
        assert p05["record_count"] == 40
        paths_05 = {item["path"]: item for item in p05["paths"]}
        assert paths_05["meta.country"]["pattern_class"] == "free_text"
        assert paths_05["meta.country"]["presence_rate"] == 1.0
        assert paths_05["billing.amount.value"]["pattern_class"] == "numeric_string"
        assert paths_05["contact.emails[].value"]["pattern_class"] == "email_like"
        assert paths_05["contact.emails[].value"]["selectable_by"] == "selectable_by(primary)"
        assert paths_05["contact.phone"]["presence_rate"] == 1.0
        assert paths_05["contact.phone"]["types"]["null"] == 8

        # File 10: paginated envelope + polymorphic key aliases
        env_10 = json.loads((MESSY_TESTSET_DIR / "10_inconsistent_keys_envelope.json").read_text(encoding="utf-8"))
        p10 = extract_structural_profile(env_10)
        assert p10["records_path"] == "data.records"
        assert p10["record_count"] == 40
        assert len(p10["clusters"]) == 4
        assert round(sum(c["share"] for c in p10["clusters"]), 2) == 1.0
        all_cluster_keys = {k for c in p10["clusters"] for k in c["keys"]}
        assert {"id", "customer_id", "ID"} <= all_cluster_keys
        assert {"mrr", "monthly_revenue", "MRR"} <= all_cluster_keys
        assert "page" not in all_cluster_keys
        assert "next" not in all_cluster_keys
        paths_10 = {item["path"]: item for item in p10["paths"]}
        assert "MRR.amount" in paths_10
        assert paths_10["createdAt"]["pattern_class"] == "epoch"

    @pytest.mark.skipif(
        not _live_docker_ready(),
        reason="Live Docker daemon or 'syncforge-sandbox:latest' image is unavailable.",
    )
    def test_live_docker_pipeline_files_05_and_10_map_9_of_9_and_exceed_95_pct_accuracy(self) -> None:
        assert MESSY_TESTSET_DIR is not None
        with (MESSY_TESTSET_DIR / "truth/base_truth.csv").open("r", encoding="utf-8", newline="") as fh:
            truth_rows = list(csv.DictReader(fh))

        runner = DockerSandboxRunner()

        # ------------------------------------------------------------------
        # File 05: nested customers + selectable_by(primary) email selection
        # ------------------------------------------------------------------
        rows_05 = json.loads((MESSY_TESTSET_DIR / "05_nested_customers.json").read_text(encoding="utf-8"))
        mapping_05 = {
            "records_path": None,
            "mappings": [
                {"target_field": "customer_id", "source_fields": ["id"], "transformation_rule": "restore_id_padding", "confidence": 0.99},
                {"target_field": "full_name", "source_fields": ["name.first", "name.last"], "transformation_rule": "join first and last with normalize_text", "confidence": 0.99},
                {"target_field": "email", "source_fields": ["contact.emails[].value"], "transformation_rule": "select where primary is true", "confidence": 0.99, "select_by": "primary"},
                {"target_field": "phone", "source_fields": ["contact.phone"], "transformation_rule": "normalize_phone", "confidence": 0.99},
                {"target_field": "signup_date", "source_fields": ["meta.signup"], "transformation_rule": "parse_dates", "confidence": 0.99},
                {"target_field": "plan", "source_fields": ["billing.plan"], "transformation_rule": "normalize_text", "confidence": 0.99},
                {"target_field": "mrr", "source_fields": ["billing.amount.value"], "transformation_rule": "parse_money 2dp", "confidence": 0.99},
                {"target_field": "active", "source_fields": ["meta.active"], "transformation_rule": "parse_bool", "confidence": 0.99},
                {"target_field": "country", "source_fields": ["meta.country"], "transformation_rule": "normalize_text", "confidence": 0.99},
            ],
            "unmapped_source_fields": ["contact.emails[].type", "billing.amount.currency"],
            "notes": "Nested paths with selectable_by(primary)",
        }
        code_05 = """
def select_primary_email(items):
    if not isinstance(items, list):
        return None
    fallback = None
    for item in items:
        if not isinstance(item, dict):
            continue
        val = item.get("value")
        if val is not None and fallback is None:
            fallback = val
        if item.get("primary") is True:
            return val
    return fallback

def transform(rows: list[dict]) -> dict:
    ids, f1 = restore_id_padding([r.get("id") for r in rows], column="customer_id")
    raw_names = []
    for r in rows:
        nm = r.get("name")
        if isinstance(nm, dict):
            parts = [str(p).strip() for p in (nm.get("first"), nm.get("last")) if p is not None and str(p).strip()]
            raw_names.append(" ".join(parts) if parts else None)
        else:
            raw_names.append(None)
    names, f2 = normalize_text(raw_names, column="full_name")
    emails_raw = [
        select_primary_email(r.get("contact", {}).get("emails") if isinstance(r.get("contact"), dict) else None)
        for r in rows
    ]
    emails, f3 = normalize_text(emails_raw, column="email")
    phones, f4 = normalize_phone(
        [r.get("contact", {}).get("phone") if isinstance(r.get("contact"), dict) else None for r in rows],
        column="phone",
    )
    dates, f5 = parse_dates(
        [r.get("meta", {}).get("signup") if isinstance(r.get("meta"), dict) else None for r in rows],
        column="signup_date",
    )
    plans, f6 = normalize_text(
        [r.get("billing", {}).get("plan") if isinstance(r.get("billing"), dict) else None for r in rows],
        column="plan",
    )
    mrr_raw = [
        r.get("billing", {}).get("amount", {}).get("value")
        if isinstance(r.get("billing"), dict) and isinstance(r.get("billing", {}).get("amount"), dict)
        else None
        for r in rows
    ]
    mrrs, f7 = parse_money(mrr_raw, quantize_2dp=True, column="mrr")
    actives, f8 = parse_bool(
        [r.get("meta", {}).get("active") if isinstance(r.get("meta"), dict) else None for r in rows],
        column="active",
    )
    countries, f9 = normalize_text(
        [r.get("meta", {}).get("country") if isinstance(r.get("meta"), dict) else None for r in rows],
        column="country",
    )
    out = []
    for idx in range(len(rows)):
        out.append({
            "customer_id": ids[idx],
            "full_name": names[idx],
            "email": emails[idx],
            "phone": phones[idx],
            "signup_date": dates[idx].isoformat() if dates[idx] is not None else None,
            "plan": plans[idx],
            "mrr": str(mrrs[idx]) if mrrs[idx] is not None else None,
            "active": actives[idx],
            "country": countries[idx],
        })
    return {"rows": out, "flags": f1 + f2 + f3 + f4 + f5 + f6 + f7 + f8 + f9}
"""
        pipeline_05 = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=ScriptedLLM([json.dumps(mapping_05), code_05]),
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=1),
        )
        req_05 = ConnectorGenerateRequest.model_validate(
            {
                "tenant_id": "test-tenant",
                "source_name": "nested_json_05",
                "target_name": "canonical_customer",
                "source_schema": [{"name": k, "inferred_type": "object" if k != "id" else "string"} for k in rows_05[0].keys()],
                "target_schema": _customer_target_schema(),
                "sample_rows": rows_05,
            }
        )
        res_05 = pipeline_05.run(req_05)
        assert res_05.status == "verified"
        assert res_05.mapping_plan is not None and len(res_05.mapping_plan.mappings) == 9
        matched_05 = 0
        total_05 = 0
        for got, exp in zip(res_05.sample_outputs, truth_rows):
            for col, exp_val in exp.items():
                total_05 += 1
                got_val = "" if got.get(col) is None else ("true" if got[col] is True else ("false" if got[col] is False else str(got[col])))
                if got_val == exp_val:
                    matched_05 += 1
        assert (matched_05 / total_05) >= 0.95

        # ------------------------------------------------------------------
        # File 10: envelope data.records + polymorphic alias coalescing
        # ------------------------------------------------------------------
        env_10 = json.loads((MESSY_TESTSET_DIR / "10_inconsistent_keys_envelope.json").read_text(encoding="utf-8"))
        mapping_10 = {
            "records_path": "data.records",
            "mappings": [
                {"target_field": "customer_id", "source_fields": ["id", "customer_id", "ID"], "transformation_rule": "coalesce + restore_id_padding", "confidence": 0.99},
                {"target_field": "full_name", "source_fields": ["name", "userName", "fullName"], "transformation_rule": "coalesce + normalize_text", "confidence": 0.99},
                {"target_field": "email", "source_fields": ["email", "e_mail", "contactEmail"], "transformation_rule": "coalesce + normalize_text", "confidence": 0.99},
                {"target_field": "phone", "source_fields": ["phone", "tel", "phoneNumber"], "transformation_rule": "coalesce + normalize_phone", "confidence": 0.99},
                {"target_field": "signup_date", "source_fields": ["signup", "signup_date", "createdAt"], "transformation_rule": "coalesce + parse_dates", "confidence": 0.99},
                {"target_field": "plan", "source_fields": ["plan", "tier", "Plan"], "transformation_rule": "coalesce + normalize_text", "confidence": 0.99},
                {"target_field": "mrr", "source_fields": ["mrr", "monthly_revenue", "MRR.amount"], "transformation_rule": "coalesce + parse_money", "confidence": 0.99},
                {"target_field": "active", "source_fields": ["active", "is_active", "status"], "transformation_rule": "coalesce + parse_bool", "confidence": 0.99},
                {"target_field": "country", "source_fields": ["country", "Country"], "transformation_rule": "coalesce + normalize_text", "confidence": 0.99},
            ],
            "unmapped_source_fields": ["MRR.ccy"],
            "notes": "Unwrap data.records and coalesce polymorphic key clusters",
        }
        code_10 = """
def unwrap_records(rows: list[dict]) -> list[dict]:
    out = []
    for item in rows:
        if isinstance(item, dict) and isinstance(item.get("data"), dict) and isinstance(item["data"].get("records"), list):
            out.extend(item["data"]["records"])
        elif isinstance(item, dict):
            out.append(item)
    return out

def transform(rows: list[dict]) -> dict:
    recs = unwrap_records(rows)
    ids_c, f0 = coalesce([r.get("id") for r in recs], [r.get("customer_id") for r in recs], [r.get("ID") for r in recs], column="customer_id")
    ids, f1 = restore_id_padding(ids_c, column="customer_id")
    n_c, f2 = coalesce([r.get("name") for r in recs], [r.get("userName") for r in recs], [r.get("fullName") for r in recs], column="full_name")
    names, f3 = normalize_text(n_c, column="full_name")
    e_c, f4 = coalesce([r.get("email") for r in recs], [r.get("e_mail") for r in recs], [r.get("contactEmail") for r in recs], column="email")
    emails, f5 = normalize_text(e_c, column="email")
    p_c, f6 = coalesce([r.get("phone") for r in recs], [r.get("tel") for r in recs], [r.get("phoneNumber") for r in recs], column="phone")
    phones, f7 = normalize_phone(p_c, column="phone")
    d_c, f8 = coalesce([r.get("signup") for r in recs], [r.get("signup_date") for r in recs], [r.get("createdAt") for r in recs], column="signup_date")
    dates, f9 = parse_dates(d_c, column="signup_date")
    pl_c, f10 = coalesce([r.get("plan") for r in recs], [r.get("tier") for r in recs], [r.get("Plan") for r in recs], column="plan")
    plans, f11 = normalize_text(pl_c, column="plan")
    mrr_nested = [r.get("MRR", {}).get("amount") if isinstance(r.get("MRR"), dict) else None for r in recs]
    m_c, f12 = coalesce([r.get("mrr") for r in recs], [r.get("monthly_revenue") for r in recs], mrr_nested, column="mrr")
    mrrs, f13 = parse_money(m_c, quantize_2dp=True, column="mrr")
    a_c, f14 = coalesce([r.get("active") for r in recs], [r.get("is_active") for r in recs], [r.get("status") for r in recs], column="active")
    actives, f15 = parse_bool(a_c, column="active")
    c_c, f16 = coalesce([r.get("country") for r in recs], [r.get("Country") for r in recs], column="country")
    countries, f17 = normalize_text(c_c, column="country")
    out = []
    for idx in range(len(recs)):
        out.append({
            "customer_id": ids[idx],
            "full_name": names[idx],
            "email": emails[idx],
            "phone": phones[idx],
            "signup_date": dates[idx].isoformat() if dates[idx] is not None else None,
            "plan": plans[idx],
            "mrr": str(mrrs[idx]) if mrrs[idx] is not None else None,
            "active": actives[idx],
            "country": countries[idx],
        })
    return {"rows": out, "flags": f0 + f1 + f2 + f3 + f4 + f5 + f6 + f7 + f8 + f9 + f10 + f11 + f12 + f13 + f14 + f15 + f16 + f17}
"""
        pipeline_10 = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=ScriptedLLM([json.dumps(mapping_10), code_10]),
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=1),
        )
        req_10 = ConnectorGenerateRequest.model_validate(
            {
                "tenant_id": "test-tenant",
                "source_name": "envelope_json_10",
                "target_name": "canonical_customer",
                "source_schema": [
                    {"name": "page", "inferred_type": "integer"},
                    {"name": "next", "inferred_type": "null"},
                    {"name": "data", "inferred_type": "object"},
                ],
                "target_schema": _customer_target_schema(),
                "sample_rows": [env_10],
            }
        )
        res_10 = pipeline_10.run(req_10)
        assert res_10.status == "verified"
        assert res_10.mapping_plan is not None and len(res_10.mapping_plan.mappings) == 9
        matched_10 = 0
        total_10 = 0
        for got, exp in zip(res_10.sample_outputs, truth_rows):
            for col, exp_val in exp.items():
                total_10 += 1
                got_val = "" if got.get(col) is None else ("true" if got[col] is True else ("false" if got[col] is False else str(got[col])))
                if got_val == exp_val:
                    matched_10 += 1
        assert (matched_10 / total_10) >= 0.95
