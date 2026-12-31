"""Tests for data-integrity invariants (I1-I4), status taxonomy, zero-PII feedback, and broken baselines."""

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
from app.agents.prompts import extract_structural_profile
from app.agents.state import ConnectorGenerateRequest
from app.agents.verifier import verify_data_integrity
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


def _customer_target_schema(*, with_pk: bool = True) -> list[dict[str, Any]]:
    return [
        {
            "name": "customer_id",
            "field_type": "string",
            "required": True,
            "primary_key": with_pk,
            "description": "8-character zero-padded customer ID",
        },
        {"name": "full_name", "field_type": "string", "required": True, "description": "Full name"},
        {"name": "email", "field_type": "string", "required": True, "description": "Email address"},
        {"name": "phone", "field_type": "string", "required": True, "description": "E.164 phone or null"},
        {"name": "signup_date", "field_type": "string", "required": True, "description": "ISO date YYYY-MM-DD"},
        {"name": "plan", "field_type": "string", "required": True, "description": "Plan tier or null"},
        {"name": "mrr", "field_type": "decimal", "required": True, "description": "Monthly revenue 2dp Decimal"},
        {"name": "active", "field_type": "boolean", "required": True, "description": "Boolean active flag"},
        {"name": "country", "field_type": "string", "required": True, "description": "Country or null"},
    ]


# ---------------------------------------------------------------------------
# Direct Unit Tests for Invariants I1, I2, I3, I4 & Status Taxonomy
# ---------------------------------------------------------------------------


class TestDataIntegrityInvariantsUnit:
    def test_i1_row_accounting_detects_silent_drops_and_accepts_reasoned_drops(self) -> None:
        input_rows = [
            {"id": "00000001", "notes": "Export v1"},
            {"id": "00000001", "notes": "valid"},
            {"id": "", "notes": "   "},
        ]
        target_schema = [
            {"name": "id", "field_type": "string", "required": True, "primary_key": True},
        ]
        mapping_plan = {"mappings": [{"target_field": "id", "source_fields": ["id"]}]}
        profile = [{"field_name": "id", "inferred_width": None}]

        # Dropping a row silently without dropped_rows fails I1
        silent_drop = verify_data_integrity(
            input_rows=input_rows,
            output_rows=[{"id": "00000001"}],
            flags=[],
            dropped_rows=[],
            target_schema=target_schema,
            mapping_plan=mapping_plan,
            structural_profile=profile,
        )
        assert silent_drop.passed is False
        assert silent_drop.status == "failed"
        assert silent_drop.violations[0].invariant_id == "I1"
        assert silent_drop.violations[0].reason_code == "ROW_ACCOUNTING_MISMATCH"

        # Invalid dropped reason code fails I1
        bad_reason = verify_data_integrity(
            input_rows=input_rows,
            output_rows=[{"id": "00000001"}],
            flags=[],
            dropped_rows=[
                {"row_index": 0, "reason_code": "PREAMBLE"},
                {"row_index": 2, "reason_code": "INVENTED_REASON"},
            ],
            target_schema=target_schema,
            mapping_plan=mapping_plan,
            structural_profile=profile,
        )
        assert bad_reason.passed is False
        assert bad_reason.violations[0].invariant_id == "I1"
        assert bad_reason.violations[0].reason_code == "INVALID_DROPPED_ROW_RECORD"

        # Valid reasoned drops pass I1 and keep status verified
        valid_drop = verify_data_integrity(
            input_rows=input_rows,
            output_rows=[{"id": "00000001"}],
            flags=[],
            dropped_rows=[
                {"row_index": 0, "reason_code": "PREAMBLE"},
                {"row_index": 2, "reason_code": "BLANK"},
            ],
            target_schema=target_schema,
            mapping_plan=mapping_plan,
            structural_profile=profile,
        )
        assert valid_drop.passed is True
        assert valid_drop.status == "verified"

    def test_i2_no_silent_null_and_verified_with_flags_status(self) -> None:
        input_rows = [
            {"dt": "18 Mar 2022"},
            {"dt": "01/02/2024"},
            {"dt": "N/A"},
        ]
        target_schema = [{"name": "signup_date", "field_type": "string", "required": True}]
        mapping_plan = {"mappings": [{"target_field": "signup_date", "source_fields": ["dt"]}]}
        profile = extract_structural_profile(input_rows)

        # Dropping row 1 date silently fails I2 with SILENT_DATA_LOSS(signup_date, 1)
        silent_res = verify_data_integrity(
            input_rows=input_rows,
            output_rows=[{"signup_date": "2022-03-18"}, {"signup_date": None}, {"signup_date": None}],
            flags=[],
            dropped_rows=[],
            target_schema=target_schema,
            mapping_plan=mapping_plan,
            structural_profile=profile,
        )
        assert silent_res.passed is False
        assert silent_res.status == "failed"
        assert any(
            v.invariant_id == "I2" and v.reason_code == "SILENT_DATA_LOSS(signup_date, 1)"
            for v in silent_res.violations
        )

        # Matching helper flag turns status into verified_with_flags + computes flagged_fraction
        flagged_res = verify_data_integrity(
            input_rows=input_rows,
            output_rows=[{"signup_date": "2022-03-18"}, {"signup_date": None}, {"signup_date": None}],
            flags=[{"row_index": 1, "column": "signup_date", "reason_code": "AMBIGUOUS_DATE"}],
            dropped_rows=[],
            target_schema=target_schema,
            mapping_plan=mapping_plan,
            structural_profile=profile,
        )
        assert flagged_res.passed is True
        assert flagged_res.status == "verified_with_flags"
        assert flagged_res.flagged_fraction == {"signup_date": round(1 / 3, 6)}

    def test_i3_type_validity_rejects_bad_dates_money_bools_id_width_and_null_tokens(self) -> None:
        input_rows = [
            {
                "customer_id": "07912729",
                "signup_date": "2022-03-18",
                "mrr": "44.22",
                "active": "true",
                "plan": "N/A",
            }
        ]
        schema = [
            {"name": "customer_id", "field_type": "string", "required": True, "primary_key": True},
            {"name": "signup_date", "field_type": "string", "required": True},
            {"name": "mrr", "field_type": "decimal", "required": True},
            {"name": "active", "field_type": "boolean", "required": True},
            {"name": "plan", "field_type": "string", "required": True},
        ]
        plan = {
            "mappings": [
                {"target_field": k, "source_fields": [k]}
                for k in ("customer_id", "signup_date", "mrr", "active", "plan")
            ]
        }
        profile = extract_structural_profile(input_rows)

        broken_out = [
            {
                "customer_id": "7912729",  # Lost leading 0 (len 7 vs inferred width 8)
                "signup_date": "18 Mar 2022",  # Not ISO date
                "mrr": "44.2",  # Not 2dp Decimal string
                "active": "true",  # Not JSON bool
                "plan": "N/A",  # Leaked null token string
            }
        ]
        res = verify_data_integrity(
            input_rows=input_rows,
            output_rows=broken_out,
            flags=[],
            dropped_rows=[],
            target_schema=schema,
            mapping_plan=plan,
            structural_profile=profile,
        )
        assert res.passed is False
        assert res.status == "failed"
        codes = {(v.column, v.reason_code) for v in res.violations}
        assert ("customer_id", "INVALID_ID_WIDTH") in codes
        assert ("signup_date", "INVALID_ISO_DATE") in codes
        assert ("mrr", "INVALID_DECIMAL_2DP") in codes
        assert ("active", "INVALID_BOOLEAN") in codes
        assert ("plan", "NULL_TOKEN_IN_OUTPUT") in codes

    def test_i4_primary_key_uniqueness_flags_source_dupes_and_rejects_collisions(self) -> None:
        schema = [{"name": "customer_id", "field_type": "string", "required": True, "primary_key": True}]
        plan = {"mappings": [{"target_field": "customer_id", "source_fields": ["customer_id"]}]}

        # Duplicate keys present in source get flagged DUPLICATE_KEY -> verified_with_flags
        dup_input = [{"customer_id": "00000001"}, {"customer_id": "00000001"}, {"customer_id": "00000002"}]
        res_dup = verify_data_integrity(
            input_rows=dup_input,
            output_rows=dup_input,
            flags=[],
            dropped_rows=[],
            target_schema=schema,
            mapping_plan=plan,
            structural_profile=extract_structural_profile(dup_input),
        )
        assert res_dup.passed is True
        assert res_dup.status == "verified_with_flags"
        assert [f["reason_code"] for f in res_dup.flags] == ["DUPLICATE_KEY", "DUPLICATE_KEY"]
        assert res_dup.flagged_fraction == {"customer_id": round(2 / 3, 6)}

        # Unique source keys collapsed into duplicates by broken transform fails I4
        unique_input = [{"customer_id": "00000001"}, {"customer_id": "00000002"}]
        res_collision = verify_data_integrity(
            input_rows=unique_input,
            output_rows=[{"customer_id": "00000001"}, {"customer_id": "00000001"}],
            flags=[],
            dropped_rows=[],
            target_schema=schema,
            mapping_plan=plan,
            structural_profile=extract_structural_profile(unique_input),
        )
        assert res_collision.passed is False
        assert res_collision.status == "failed"
        assert any(
            v.invariant_id == "I4" and v.reason_code == "PRIMARY_KEY_COLLISION"
            for v in res_collision.violations
        )


# ---------------------------------------------------------------------------
# Broken Transform & Zero-PII Feedback Integration Tests
# ---------------------------------------------------------------------------


class TestBrokenTransformsAndZeroPIIFeedback:
    def test_pipeline_rejects_broken_transforms_and_leaks_zero_sample_values_in_feedback(self) -> None:
        secret_date_raw = "18 Mar 2022"
        secret_name = "Muskan Kesarwani"
        secret_email = "secret_pii_user@acme.com"
        secret_null = "#NULL_SENTINEL"

        llm = ScriptedLLM(
            [
                json.dumps(
                    {
                        "mappings": [
                            {"target_field": "full_name", "source_fields": ["name"], "transformation_rule": "normalize name"},
                            {"target_field": "signup_date", "source_fields": ["dt"], "transformation_rule": "parse date"},
                            {"target_field": "plan", "source_fields": ["plan"], "transformation_rule": "normalize null"},
                        ],
                        "unmapped_source_fields": [],
                        "notes": "mapping",
                    }
                ),
                # Attempt 1 (broken): drops date to None without flagging + leaves "N/A" untouched
                "def transform(rows):\n"
                "    dates = [None for item in rows]\n"
                "    out = [{'full_name': r['name'].strip(), 'signup_date': d, 'plan': r['plan']} for r, d in zip(rows, dates)]\n"
                "    return {'rows': out, 'flags': []}\n",
                # Attempt 2 (repaired): calls helpers cleanly
                "def transform(rows):\n"
                "    names, f_n = normalize_text([r['name'] for r in rows], column='full_name')\n"
                "    dates, f_d = parse_dates([r['dt'] for r in rows], column='signup_date')\n"
                "    plans, f_p = normalize_nulls([r['plan'] for r in rows], column='plan')\n"
                "    out = [{'full_name': names[i], 'signup_date': dates[i].isoformat() if dates[i] else None, 'plan': plans[i]} for i in range(len(rows))]\n"
                "    return {'rows': out, 'flags': f_n + f_d + f_p}\n",
            ]
        )

        sample_rows = [
            {"name": secret_name, "dt": secret_date_raw, "plan": "N/A"},
            {"name": "Rohan Patel", "dt": "2022-04-12", "plan": secret_null},
        ]

        attempt1_mock = MagicMock(
            success=True,
            output={
                "rows": [
                    {"full_name": secret_name, "signup_date": None, "plan": "N/A"},
                    {"full_name": "Rohan Patel", "signup_date": None, "plan": secret_null},
                ],
                "flags": [],
            },
            error=None,
            error_type=None,
            duration_ms=10.0,
        )
        attempt2_mock = MagicMock(
            success=True,
            output={
                "rows": [
                    {"full_name": secret_name, "signup_date": "2022-03-18", "plan": None},
                    {"full_name": "Rohan Patel", "signup_date": "2022-04-12", "plan": secret_null},
                ],
                "flags": [],
            },
            error=None,
            error_type=None,
            duration_ms=10.0,
        )
        runner = MagicMock(spec=DockerSandboxRunner)
        runner.run_batch_in_sandbox.side_effect = [attempt1_mock, attempt2_mock]

        req = ConnectorGenerateRequest.model_validate(
            {
                "tenant_id": "acme-corp",
                "source_name": "broken_src",
                "target_name": "clean_tgt",
                "source_schema": [
                    {"name": "name", "inferred_type": "string"},
                    {"name": "dt", "inferred_type": "string"},
                    {"name": "plan", "inferred_type": "string"},
                ],
                "target_schema": [
                    {"name": "full_name", "field_type": "string", "required": True},
                    {"name": "signup_date", "field_type": "string", "required": True},
                    {"name": "plan", "field_type": "string", "required": True},
                ],
                "sample_rows": sample_rows,
            }
        )
        # Ensure secret_email in unrelated schema description/row test stays redacted too
        req.sample_rows[0]["name"] = secret_email
        attempt1_mock.output["rows"][0]["full_name"] = secret_email
        attempt2_mock.output["rows"][0]["full_name"] = secret_email

        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=2),
        )
        res = pipeline.run(req)
        assert res.status == "verified"
        assert res.attempts == 2
        assert res.attempt_history[0].stage == "data_integrity"
        assert res.attempt_history[0].passed is False

        # Attempt 2 prompt received structured feedback ONLY (invariant_id, column, counts, reason_codes)
        retry_human = str(llm.calls[2][1].content)
        assert "SILENT_DATA_LOSS(signup_date, 2)" in retry_human
        assert "NULL_TOKEN_IN_OUTPUT" in retry_human
        for forbidden in (secret_date_raw, secret_email, secret_name, secret_null, "Rohan Patel", "2022-04-12"):
            assert forbidden not in retry_human


# ---------------------------------------------------------------------------
# Acceptance Test: Old Broken Baseline Code on Messy Files 01, 05, 08 Must FAIL
# ---------------------------------------------------------------------------


@pytest.mark.skipif(MESSY_TESTSET_DIR is None, reason="messy_testset dataset directory not available")
class TestOldBaselineFailsOnMessyFiles:
    def _load_01(self) -> list[dict[str, str]]:
        assert MESSY_TESTSET_DIR is not None
        with (MESSY_TESTSET_DIR / "01_mixed_dates_currency.csv").open("r", encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))

    def _load_05(self) -> list[dict[str, Any]]:
        assert MESSY_TESTSET_DIR is not None
        return json.loads((MESSY_TESTSET_DIR / "05_nested_customers.json").read_text(encoding="utf-8"))

    def _load_08(self) -> list[dict[str, str]]:
        assert MESSY_TESTSET_DIR is not None
        with (MESSY_TESTSET_DIR / "08_null_variants.csv").open("r", encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh))

    @staticmethod
    def _run_broken_baseline(
        rows: list[dict[str, Any]],
        source_schema: list[dict[str, Any]],
        mapping: list[dict[str, Any]],
        code: str,
        *,
        with_live_docker: bool,
    ) -> Any:
        llm = ScriptedLLM(
            [
                json.dumps({"mappings": mapping, "unmapped_source_fields": [], "notes": "baseline"}),
                code,
            ]
        )
        if with_live_docker:
            runner: Any = DockerSandboxRunner()
        else:
            # Simulate exact local execution in mock when Docker is absent in sandbox CI
            import ast

            runner = MagicMock(spec=DockerSandboxRunner)

            def fake_single(c: str, payload: dict[str, Any], **_kw: Any) -> Any:
                ns: dict[str, Any] = {}
                exec(compile(c, "<baseline>", "exec"), ns, ns)
                out = ns["transform"](payload)
                return MagicMock(success=True, output=out, error=None, error_type=None, duration_ms=1.0)

            runner.run_in_sandbox.side_effect = fake_single

        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=1),
        )
        req = ConnectorGenerateRequest.model_validate(
            {
                "tenant_id": "baseline-check",
                "source_name": "messy_src",
                "target_name": "canonical_customer",
                "source_schema": source_schema,
                "target_schema": _customer_target_schema(with_pk=True),
                "sample_rows": rows,
            }
        )
        return pipeline.run(req)

    @pytest.mark.parametrize("use_docker", [False])
    def test_old_baseline_code_on_file_01_dropping_34_dates_now_fails(self, use_docker: bool) -> None:
        rows = self._load_01()
        # Simulate pre-helpers baseline: ISO-only date parsing returns None on 34 non-ISO dates without flagging
        baseline_01_code = '''
import re
from decimal import Decimal, ROUND_HALF_UP

def transform(p: dict) -> dict:
    dt = p.get("signup_date", "").strip()
    iso_dt = dt if re.fullmatch(r"\\d{4}-\\d{2}-\\d{2}", dt) else None
    amt = Decimal(re.sub(r"[^0-9.-]", "", p["mrr"].replace("(", "-").replace(")", ""))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    ph = "+" + ("91" + re.sub(r"\\D", "", p["phone"])[-10:])
    act = str(p.get("active", "")).strip().lower() in ("1", "true", "yes", "y", "active")
    return {
        "customer_id": str(p["customer_id"]),
        "full_name": str(p["name"]).strip(),
        "email": str(p["email"]).strip(),
        "phone": ph,
        "signup_date": iso_dt,
        "plan": str(p["plan"]).strip(),
        "mrr": str(amt),
        "active": act,
        "country": str(p["country"]).strip(),
    }
'''
        mapping = [
            {"target_field": "customer_id", "source_fields": ["customer_id"], "transformation_rule": "id"},
            {"target_field": "full_name", "source_fields": ["name"], "transformation_rule": "name"},
            {"target_field": "email", "source_fields": ["email"], "transformation_rule": "email"},
            {"target_field": "phone", "source_fields": ["phone"], "transformation_rule": "phone"},
            {"target_field": "signup_date", "source_fields": ["signup_date"], "transformation_rule": "date"},
            {"target_field": "plan", "source_fields": ["plan"], "transformation_rule": "plan"},
            {"target_field": "mrr", "source_fields": ["mrr"], "transformation_rule": "mrr"},
            {"target_field": "active", "source_fields": ["active"], "transformation_rule": "active"},
            {"target_field": "country", "source_fields": ["country"], "transformation_rule": "country"},
        ]
        src_schema = [{"name": c, "inferred_type": "string"} for c in rows[0].keys()]
        res = self._run_broken_baseline(rows, src_schema, mapping, baseline_01_code, with_live_docker=use_docker)
        assert res.status == "failed"
        assert res.attempt_history[0].stage == "data_integrity"
        assert "SILENT_DATA_LOSS(signup_date, 34)" in (res.error or "")

    def test_old_baseline_code_on_file_05_partial_nested_extraction_now_fails(self) -> None:
        rows = self._load_05()
        # Simulate pre-helpers baseline on nested JSON (~64% fields ok, silently drops contact.phone, keeps ISO datetime & unextracted name/email)
        baseline_05_code = '''
def transform(p: dict) -> dict:
    return {
        "customer_id": str(p["id"]),
        "full_name": str(p["name"]),
        "email": str(p["contact"].get("emails", [{}])[0].get("value")),
        "phone": p.get("phone"),
        "signup_date": p["meta"]["signup"],
        "plan": p["billing"]["plan"],
        "mrr": str(p["billing"]["amount"]["value"]),
        "active": bool(p["meta"]["active"]),
        "country": p["meta"]["country"],
    }
'''
        mapping = [
            {"target_field": "customer_id", "source_fields": ["id"], "transformation_rule": "id"},
            {"target_field": "full_name", "source_fields": ["name"], "transformation_rule": "name"},
            {"target_field": "email", "source_fields": ["contact"], "transformation_rule": "email"},
            {"target_field": "phone", "source_fields": ["contact"], "transformation_rule": "phone"},
            {"target_field": "signup_date", "source_fields": ["meta"], "transformation_rule": "signup"},
            {"target_field": "plan", "source_fields": ["billing"], "transformation_rule": "plan"},
            {"target_field": "mrr", "source_fields": ["billing"], "transformation_rule": "mrr"},
            {"target_field": "active", "source_fields": ["meta"], "transformation_rule": "active"},
            {"target_field": "country", "source_fields": ["meta"], "transformation_rule": "country"},
        ]
        src_schema = [
            {"name": "id", "inferred_type": "string"},
            {"name": "name", "inferred_type": "object"},
            {"name": "contact", "inferred_type": "object"},
            {"name": "billing", "inferred_type": "object"},
            {"name": "meta", "inferred_type": "object"},
        ]
        res = self._run_broken_baseline(rows, src_schema, mapping, baseline_05_code, with_live_docker=False)
        assert res.status == "failed"
        assert res.attempt_history[0].stage == "data_integrity"
        assert "SILENT_DATA_LOSS(phone, 32)" in (res.error or "")
        assert "UNEXTRACTED_NESTED_VALUE" in (res.error or "")
        assert "INVALID_ISO_DATE" in (res.error or "")

    def test_old_baseline_code_on_file_08_leaving_null_tokens_now_fails(self) -> None:
        rows = self._load_08()
        # Simulate pre-helpers baseline leaving "N/A", "null", "#N/A", "-", "" intact
        baseline_08_code = '''
def transform(p: dict) -> dict:
    return {
        "customer_id": str(p["customer_id"]),
        "full_name": str(p["name"]).strip(),
        "email": str(p["email"]).strip(),
        "phone": str(p["phone"]).strip(),
        "signup_date": str(p["signup_date"]).strip(),
        "plan": str(p["plan"]).strip(),
        "mrr": str(p["mrr"]).strip(),
        "active": str(p["active"]).strip().lower() == "true",
        "country": str(p["country"]).strip(),
    }
'''
        mapping = [
            {"target_field": "customer_id", "source_fields": ["customer_id"], "transformation_rule": "id"},
            {"target_field": "full_name", "source_fields": ["name"], "transformation_rule": "name"},
            {"target_field": "email", "source_fields": ["email"], "transformation_rule": "email"},
            {"target_field": "phone", "source_fields": ["phone"], "transformation_rule": "phone"},
            {"target_field": "signup_date", "source_fields": ["signup_date"], "transformation_rule": "date"},
            {"target_field": "plan", "source_fields": ["plan"], "transformation_rule": "plan"},
            {"target_field": "mrr", "source_fields": ["mrr"], "transformation_rule": "mrr"},
            {"target_field": "active", "source_fields": ["active"], "transformation_rule": "active"},
            {"target_field": "country", "source_fields": ["country"], "transformation_rule": "country"},
        ]
        src_schema = [{"name": c, "inferred_type": "string"} for c in rows[0].keys()]
        res = self._run_broken_baseline(rows, src_schema, mapping, baseline_08_code, with_live_docker=False)
        assert res.status == "failed"
        assert res.attempt_history[0].stage == "data_integrity"
        assert "NULL_TOKEN_IN_OUTPUT" in (res.error or "")

    @pytest.mark.skipif(
        not _live_docker_ready(),
        reason="Live Docker daemon or 'syncforge-sandbox:latest' image is unavailable.",
    )
    def test_live_docker_old_baseline_files_01_05_08_fail_integrity_verifier(self) -> None:
        rows_01 = self._load_01()
        baseline_01_code = '''
import re
from decimal import Decimal, ROUND_HALF_UP

def transform(p: dict) -> dict:
    dt = p.get("signup_date", "").strip()
    iso_dt = dt if re.fullmatch(r"\\d{4}-\\d{2}-\\d{2}", dt) else None
    amt = Decimal(re.sub(r"[^0-9.-]", "", p["mrr"].replace("(", "-").replace(")", ""))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    ph = "+" + ("91" + re.sub(r"\\D", "", p["phone"])[-10:])
    act = str(p.get("active", "")).strip().lower() in ("1", "true", "yes", "y", "active")
    return {
        "customer_id": str(p["customer_id"]),
        "full_name": str(p["name"]).strip(),
        "email": str(p["email"]).strip(),
        "phone": ph,
        "signup_date": iso_dt,
        "plan": str(p["plan"]).strip(),
        "mrr": str(amt),
        "active": act,
        "country": str(p["country"]).strip(),
    }
'''
        mapping_01 = [
            {"target_field": "customer_id", "source_fields": ["customer_id"], "transformation_rule": "id"},
            {"target_field": "full_name", "source_fields": ["name"], "transformation_rule": "name"},
            {"target_field": "email", "source_fields": ["email"], "transformation_rule": "email"},
            {"target_field": "phone", "source_fields": ["phone"], "transformation_rule": "phone"},
            {"target_field": "signup_date", "source_fields": ["signup_date"], "transformation_rule": "date"},
            {"target_field": "plan", "source_fields": ["plan"], "transformation_rule": "plan"},
            {"target_field": "mrr", "source_fields": ["mrr"], "transformation_rule": "mrr"},
            {"target_field": "active", "source_fields": ["active"], "transformation_rule": "active"},
            {"target_field": "country", "source_fields": ["country"], "transformation_rule": "country"},
        ]
        res01 = self._run_broken_baseline(
            rows_01[:12],
            [{"name": c, "inferred_type": "string"} for c in rows_01[0].keys()],
            mapping_01,
            baseline_01_code,
            with_live_docker=True,
        )
        assert res01.status == "failed"
        assert "SILENT_DATA_LOSS(signup_date," in (res01.error or "")

        rows_05 = self._load_05()
        baseline_05_code = '''
def transform(p: dict) -> dict:
    return {
        "customer_id": str(p["id"]),
        "full_name": str(p["name"]),
        "email": str(p["contact"].get("emails", [{}])[0].get("value")),
        "phone": p.get("phone"),
        "signup_date": p["meta"]["signup"],
        "plan": p["billing"]["plan"],
        "mrr": str(p["billing"]["amount"]["value"]),
        "active": bool(p["meta"]["active"]),
        "country": p["meta"]["country"],
    }
'''
        mapping_05 = [
            {"target_field": "customer_id", "source_fields": ["id"], "transformation_rule": "id"},
            {"target_field": "full_name", "source_fields": ["name"], "transformation_rule": "name"},
            {"target_field": "email", "source_fields": ["contact"], "transformation_rule": "email"},
            {"target_field": "phone", "source_fields": ["contact"], "transformation_rule": "phone"},
            {"target_field": "signup_date", "source_fields": ["meta"], "transformation_rule": "signup"},
            {"target_field": "plan", "source_fields": ["billing"], "transformation_rule": "plan"},
            {"target_field": "mrr", "source_fields": ["billing"], "transformation_rule": "mrr"},
            {"target_field": "active", "source_fields": ["meta"], "transformation_rule": "active"},
            {"target_field": "country", "source_fields": ["meta"], "transformation_rule": "country"},
        ]
        src_schema_05 = [
            {"name": "id", "inferred_type": "string"},
            {"name": "name", "inferred_type": "object"},
            {"name": "contact", "inferred_type": "object"},
            {"name": "billing", "inferred_type": "object"},
            {"name": "meta", "inferred_type": "object"},
        ]
        res05 = self._run_broken_baseline(
            rows_05[:12],
            src_schema_05,
            mapping_05,
            baseline_05_code,
            with_live_docker=True,
        )
        assert res05.status == "failed"
        assert "UNEXTRACTED_NESTED_VALUE" in (res05.error or "")

        rows_08 = self._load_08()
        baseline_08_code = '''
def transform(p: dict) -> dict:
    return {
        "customer_id": str(p["customer_id"]),
        "full_name": str(p["name"]).strip(),
        "email": str(p["email"]).strip(),
        "phone": str(p["phone"]).strip(),
        "signup_date": str(p["signup_date"]).strip(),
        "plan": str(p["plan"]).strip(),
        "mrr": str(p["mrr"]).strip(),
        "active": str(p["active"]).strip().lower() == "true",
        "country": str(p["country"]).strip(),
    }
'''
        mapping_08 = [
            {"target_field": "customer_id", "source_fields": ["customer_id"], "transformation_rule": "id"},
            {"target_field": "full_name", "source_fields": ["name"], "transformation_rule": "name"},
            {"target_field": "email", "source_fields": ["email"], "transformation_rule": "email"},
            {"target_field": "phone", "source_fields": ["phone"], "transformation_rule": "phone"},
            {"target_field": "signup_date", "source_fields": ["signup_date"], "transformation_rule": "date"},
            {"target_field": "plan", "source_fields": ["plan"], "transformation_rule": "plan"},
            {"target_field": "mrr", "source_fields": ["mrr"], "transformation_rule": "mrr"},
            {"target_field": "active", "source_fields": ["active"], "transformation_rule": "active"},
            {"target_field": "country", "source_fields": ["country"], "transformation_rule": "country"},
        ]
        res08 = self._run_broken_baseline(
            rows_08,
            [{"name": c, "inferred_type": "string"} for c in rows_08[0].keys()],
            mapping_08,
            baseline_08_code,
            with_live_docker=True,
        )
        assert res08.status == "failed"
        assert "NULL_TOKEN_IN_OUTPUT" in (res08.error or "")
