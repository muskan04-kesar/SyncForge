"""Tests for indexed header normalization, duplicate deduplication, coalesce conflicts, and file 03."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

import pytest

from app.agents.graph import ConnectorSynthesisPipeline
from app.agents.prompts import extract_structural_profile
from app.agents.state import ConnectorGenerateRequest, SchemaMappingPlan
from app.config import Settings
from app.ingestion.headers import (
    deduplicate_headers,
    normalize_header,
    parse_csv_with_headers,
)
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
        {"name": "email", "field_type": "string", "required": True, "description": "Email address"},
        {"name": "phone", "field_type": "string", "required": True, "description": "E.164 phone"},
        {"name": "signup_date", "field_type": "string", "required": True, "description": "ISO YYYY-MM-DD date"},
        {
            "name": "plan",
            "field_type": "string",
            "required": True,
            "description": "Subscription tier name formatted in Title Case",
        },
        {"name": "mrr", "field_type": "decimal", "required": True, "description": "MRR Decimal 2dp ROUND_HALF_UP"},
        {"name": "active", "field_type": "boolean", "required": True, "description": "Boolean active flag"},
        {"name": "country", "field_type": "string", "required": True, "description": "Country name"},
    ]


class TestHeaderNormalizationAndDuplicates:
    def test_header_normalization_trim_nbsp_casefold_and_separators(self) -> None:
        assert normalize_header("e-mail") == "email"
        assert normalize_header("E_Mail") == "email"
        assert normalize_header(" Email ") == "email"
        assert normalize_header("e\u00a0mail") == "email"
        assert normalize_header("  Customer\u00a0ID ") == "customer_id"
        assert normalize_header("NAME ") == "name"
        assert normalize_header("Signup\u202fDate") == "signup_date"
        assert normalize_header("first-name") == "first_name"
        assert normalize_header("First Name") == "first_name"
        assert normalize_header("Straße") == "strasse"

    def test_deduplicate_headers_uses_indexed_triples_and_double_underscore_suffixes(self) -> None:
        cols = deduplicate_headers(["Phone", "phone", "PHONE ", "  e-mail  ", "E_Mail"])
        assert [c.as_triple() for c in cols] == [
            (0, "Phone", "phone"),
            (1, "phone", "phone"),
            (2, "PHONE ", "phone"),
            (3, "  e-mail  ", "email"),
            (4, "E_Mail", "email"),
        ]
        assert [c.unique_name for c in cols] == [
            "phone",
            "phone__2",
            "phone__3",
            "email",
            "email__2",
        ]

    def test_parse_csv_never_keys_by_name_alone_and_profile_exposes_duplicates(self) -> None:
        csv_text = (
            "\ufeff Customer ID,Phone,phone\n"
            "00000001,+915018159083,\n"
            "00000002,,+915091390996\n"
        )
        table = parse_csv_with_headers(csv_text)
        assert [c.unique_name for c in table.columns] == ["customer_id", "phone", "phone__2"]
        assert table.rows == [
            {"customer_id": "00000001", "phone": "+915018159083", "phone__2": ""},
            {"customer_id": "00000002", "phone": "", "phone__2": "+915091390996"},
        ]

        profile = extract_structural_profile(csv_text)
        assert len(profile["duplicate_headers"]) == 1
        dup = profile["duplicate_headers"][0]
        assert dup["normalized_header"] == "phone"
        assert dup["occurrences"] == 2
        assert dup["null_rates"] == [0.5, 0.5]
        assert dup["summary"] == "normalized header phone appears 2x, null rates 50% / 50%"
        assert "+915018159083" not in json.dumps(profile)
        assert "+915091390996" not in json.dumps(profile)

    def test_mapper_schema_accepts_coalesce_strategy(self) -> None:
        plan = SchemaMappingPlan.model_validate(
            {
                "mappings": [
                    {
                        "target_field": "phone",
                        "source_fields": ["phone", "phone__2", "phone__3"],
                        "transformation_rule": "Coalesce duplicate phone columns then normalize_phone",
                        "confidence": 0.99,
                        "strategy": "coalesce",
                    }
                ],
                "unmapped_source_fields": [],
                "notes": "Coalesce repeated phone columns",
            }
        )
        assert plan.mappings[0].strategy == "coalesce"
        assert plan.mappings[0].source_fields == ["phone", "phone__2", "phone__3"]


class TestThreeDuplicateColumnsAndConflictingPair:
    def test_three_duplicate_columns_with_conflicting_pair_coalesce_and_flag(self) -> None:
        # Three literally duplicate Phone headers plus a 4-row sample with one conflicting pair (row 1).
        csv_3dup = (
            "customer_id,Phone, phone ,PHONE \n"
            "00000001,+915018159083,,\n"
            "00000002,,+915091390996,+919999999999\n"
            "00000003,,,+915819482199\n"
            "00000004,+915378657975,+915378657975,\n"
        )
        table = parse_csv_with_headers(csv_3dup)
        assert [c.unique_name for c in table.columns] == ["customer_id", "phone", "phone__2", "phone__3"]

        profile = extract_structural_profile(csv_3dup)
        assert len(profile["duplicate_headers"]) == 1
        dup = profile["duplicate_headers"][0]
        assert dup["normalized_header"] == "phone"
        assert dup["occurrences"] == 3
        assert dup["null_rates"] == [0.5, 0.5, 0.5]
        assert dup["summary"] == "normalized header phone appears 3x, null rates 50% / 50% / 50%"

        mapping_json = json.dumps(
            {
                "mappings": [
                    {
                        "target_field": "customer_id",
                        "source_fields": ["customer_id"],
                        "transformation_rule": "restore_id_padding",
                        "confidence": 0.99,
                        "strategy": "direct",
                    },
                    {
                        "target_field": "phone",
                        "source_fields": ["phone", "phone__2", "phone__3"],
                        "transformation_rule": "Coalesce all three phone columns and flag conflicts",
                        "confidence": 0.99,
                        "strategy": "coalesce",
                    },
                ],
                "unmapped_source_fields": [],
                "notes": "3 duplicate phone columns with coalesce",
            }
        )
        code = """
def transform(rows: list[dict]) -> dict:
    ids, f_id = restore_id_padding([r.get("customer_id") for r in rows], column="customer_id")
    merged, f_coal = coalesce(
        [r.get("phone") for r in rows],
        [r.get("phone__2") for r in rows],
        [r.get("phone__3") for r in rows],
        column="phone",
    )
    phones, f_ph = normalize_phone(merged, column="phone")
    out = [{"customer_id": ids[i], "phone": phones[i]} for i in range(len(rows))]
    return {"rows": out, "flags": f_id + f_coal + f_ph}
"""
        from unittest.mock import MagicMock

        # Execute local python or live Docker depending on availability
        if _live_docker_ready():
            runner: Any = DockerSandboxRunner()
        else:
            ns: dict[str, Any] = {}
            from app.sandbox import sandbox_helpers as sh

            ns.update(
                {
                    "coalesce": sh.coalesce,
                    "normalize_phone": sh.normalize_phone,
                    "restore_id_padding": sh.restore_id_padding,
                }
            )
            exec(compile(code, "<3dup>", "exec"), ns, ns)
            mock_out = ns["transform"](table.rows)
            runner = MagicMock(spec=DockerSandboxRunner)
            runner.run_batch_in_sandbox.return_value = MagicMock(
                success=True,
                output=mock_out,
                error=None,
                error_type=None,
                duration_ms=2.0,
            )

        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=ScriptedLLM([mapping_json, code]),
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=1),
        )
        req = ConnectorGenerateRequest.model_validate(
            {
                "tenant_id": "test-tenant",
                "source_name": "csv_3_dups",
                "target_name": "crm_phones",
                "source_schema": [
                    {"name": col.unique_name, "inferred_type": "string"}
                    for col in table.columns
                ],
                "target_schema": [
                    {"name": "customer_id", "field_type": "string", "required": True, "primary_key": True},
                    {"name": "phone", "field_type": "string", "required": True},
                ],
                "sample_rows": table.rows,
            }
        )
        res = pipeline.run(req)
        assert res.status == "verified_with_flags"
        assert [f.model_dump() for f in res.flags] == [
            {"row_index": 1, "column": "phone", "reason_code": "COALESCE_CONFLICT"}
        ]
        assert res.flagged_fraction == {"customer_id": 0.0, "phone": 0.25}
        # First non-null value preserved on conflicting row 1; row 2 recovers col 3; row 3 matching pair has no conflict
        assert [row["phone"] for row in res.sample_outputs] == [
            "+915018159083",
            "+915091390996",
            "+915819482199",
            "+915378657975",
        ]


@pytest.mark.skipif(MESSY_TESTSET_DIR is None, reason="messy_testset dataset directory not available")
class TestFile03DuplicateHeadersEndToEnd:
    def test_file_03_profile_and_coalesce_reach_100_percent_accuracy(self) -> None:
        assert MESSY_TESTSET_DIR is not None
        csv_text = (MESSY_TESTSET_DIR / "03_duplicate_headers_whitespace.csv").read_text(encoding="utf-8-sig")
        with (MESSY_TESTSET_DIR / "truth/base_truth.csv").open("r", encoding="utf-8", newline="") as fh:
            truth_rows = list(csv.DictReader(fh))

        table = parse_csv_with_headers(csv_text)
        assert [c.unique_name for c in table.columns] == [
            "customer_id",
            "name",
            "email",
            "phone",
            "phone__2",
            "signup_date",
            "plan",
            "mrr",
            "active",
            "country",
        ]
        assert len(table.rows) == 40

        profile = extract_structural_profile(csv_text)
        assert len(profile["duplicate_headers"]) == 1
        dup = profile["duplicate_headers"][0]
        assert dup["normalized_header"] == "phone"
        assert dup["occurrences"] == 2
        assert dup["null_rates"] == [0.5, 0.5]
        assert dup["summary"] == "normalized header phone appears 2x, null rates 50% / 50%"

        mapping_json = json.dumps(
            {
                "mappings": [
                    {"target_field": "customer_id", "source_fields": ["customer_id"], "transformation_rule": "restore_id_padding", "confidence": 0.99, "strategy": "direct"},
                    {"target_field": "full_name", "source_fields": ["name"], "transformation_rule": "normalize_text", "confidence": 0.99, "strategy": "direct"},
                    {"target_field": "email", "source_fields": ["email"], "transformation_rule": "normalize_text", "confidence": 0.99, "strategy": "direct"},
                    {"target_field": "phone", "source_fields": ["phone", "phone__2"], "transformation_rule": "coalesce + normalize_phone", "confidence": 0.99, "strategy": "coalesce"},
                    {"target_field": "signup_date", "source_fields": ["signup_date"], "transformation_rule": "parse_dates", "confidence": 0.99, "strategy": "direct"},
                    {"target_field": "plan", "source_fields": ["plan"], "transformation_rule": "normalize_text + title", "confidence": 0.99, "strategy": "direct"},
                    {"target_field": "mrr", "source_fields": ["mrr"], "transformation_rule": "parse_money 2dp", "confidence": 0.99, "strategy": "direct"},
                    {"target_field": "active", "source_fields": ["active"], "transformation_rule": "parse_bool", "confidence": 0.99, "strategy": "direct"},
                    {"target_field": "country", "source_fields": ["country"], "transformation_rule": "normalize_text", "confidence": 0.99, "strategy": "direct"},
                ],
                "unmapped_source_fields": [],
                "notes": "File 03 duplicate header coalescing",
            }
        )
        code = """
def transform(rows: list[dict]) -> dict:
    ids, f1 = restore_id_padding([r.get("customer_id") for r in rows], column="customer_id")
    names, f2 = normalize_text([r.get("name") for r in rows], column="full_name")
    emails, f3 = normalize_text([r.get("email") for r in rows], column="email")
    p_c, f4a = coalesce([r.get("phone") for r in rows], [r.get("phone__2") for r in rows], column="phone")
    phones, f4b = normalize_phone(p_c, column="phone")
    dates, f5 = parse_dates([r.get("signup_date") for r in rows], column="signup_date")
    plans, f6 = normalize_text([r.get("plan") for r in rows], column="plan")
    mrrs, f7 = parse_money([r.get("mrr") for r in rows], quantize_2dp=True, column="mrr")
    actives, f8 = parse_bool([r.get("active") for r in rows], column="active")
    countries, f9 = normalize_text([r.get("country") for r in rows], column="country")
    out = []
    for i in range(len(rows)):
        out.append({
            "customer_id": ids[i],
            "full_name": names[i],
            "email": emails[i],
            "phone": phones[i],
            "signup_date": dates[i].isoformat() if dates[i] is not None else None,
            "plan": plans[i].title() if plans[i] is not None else None,
            "mrr": str(mrrs[i]) if mrrs[i] is not None else None,
            "active": actives[i],
            "country": countries[i],
        })
    return {"rows": out, "flags": f1 + f2 + f3 + f4a + f4b + f5 + f6 + f7 + f8 + f9}
"""
        from unittest.mock import MagicMock

        if _live_docker_ready():
            runner: Any = DockerSandboxRunner()
        else:
            ns: dict[str, Any] = {}
            from app.sandbox import sandbox_helpers as sh

            ns.update(
                {
                    "coalesce": sh.coalesce,
                    "normalize_phone": sh.normalize_phone,
                    "normalize_text": sh.normalize_text,
                    "parse_bool": sh.parse_bool,
                    "parse_dates": sh.parse_dates,
                    "parse_money": sh.parse_money,
                    "restore_id_padding": sh.restore_id_padding,
                }
            )
            exec(compile(code, "<file03>", "exec"), ns, ns)
            runner = MagicMock(spec=DockerSandboxRunner)
            runner.run_batch_in_sandbox.return_value = MagicMock(
                success=True,
                output=ns["transform"](table.rows),
                error=None,
                error_type=None,
                duration_ms=2.0,
            )

        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=ScriptedLLM([mapping_json, code]),
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=1),
        )
        req = ConnectorGenerateRequest.model_validate(
            {
                "tenant_id": "test-tenant",
                "source_name": "csv_03_dups",
                "target_name": "canonical_customer",
                "source_schema": [
                    {"name": col.unique_name, "inferred_type": "string"}
                    for col in table.columns
                ],
                "target_schema": _customer_target_schema(),
                "sample_rows": table.rows,
            }
        )
        res = pipeline.run(req)
        assert res.status == "verified"
        assert res.flags == []
        assert len(res.sample_outputs) == 40

        matched = 0
        total = 0
        for got, exp in zip(res.sample_outputs, truth_rows):
            for col, exp_val in exp.items():
                total += 1
                got_val = "" if got.get(col) is None else ("true" if got[col] is True else ("false" if got[col] is False else str(got[col])))
                if got_val == exp_val:
                    matched += 1
        assert matched == 360
        assert total == 360
