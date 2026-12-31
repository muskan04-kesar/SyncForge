"""Unit, security, and messy_testset integration tests for sandbox_helpers and codegen."""

from __future__ import annotations

import ast
import csv
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.agents.graph import ConnectorSynthesisPipeline
from app.agents.prompts import (
    build_code_synthesis_messages,
    build_mapping_messages,
    extract_structural_profile,
    get_sandbox_helpers_catalog,
)
from app.agents.state import ConnectorGenerateRequest
from app.config import Settings
from app.sandbox import sandbox_helpers
from app.sandbox.docker_runner import DockerSandboxRunner, SandboxExecutionResult
from app.sandbox.sandbox_helpers import (
    coalesce,
    normalize_nulls,
    normalize_phone,
    normalize_text,
    parse_bool,
    parse_dates,
    parse_money,
    restore_id_padding,
)
from app.security.ast_guard import ASTSecurityError, validate_code

REPO_ROOT = Path(__file__).resolve().parents[2]
HELPERS_PATH = REPO_ROOT / "backend" / "app" / "sandbox" / "sandbox_helpers.py"
_CANDIDATE_TESTSET_DIRS = (
    REPO_ROOT / "messy_testset",
    Path(
        r"C:\Users\H P\.gemini\antigravity\brain\c0a82ed2-f549-40cf-8cd8-d5d29a684869\scratch\messy_testset\messy_testset"
    ),
)
MESSY_TESTSET_DIR = next((p for p in _CANDIDATE_TESTSET_DIRS if p.is_dir()), None)


def _assert_valid_flags(flags: list[dict[str, Any]], forbidden_literals: list[str] = ()) -> None:
    serialized = json.dumps(flags)
    for flag in flags:
        assert set(flag.keys()) == {"row_index", "column", "reason_code"}
        assert isinstance(flag["row_index"], int) and flag["row_index"] >= 0
        assert isinstance(flag["column"], str)
        assert isinstance(flag["reason_code"], str) and flag["reason_code"]
    for raw in forbidden_literals:
        if raw:
            assert raw not in serialized


def _load_csv_rows(filename: str, *, delimiter: str = ",", encoding: str = "utf-8") -> list[dict[str, str]]:
    assert MESSY_TESTSET_DIR is not None
    with (MESSY_TESTSET_DIR / filename).open("r", encoding=encoding, newline="") as fh:
        return list(csv.DictReader(fh, delimiter=delimiter))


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


# ---------------------------------------------------------------------------
# Security & Pure-Stdlib Contract Tests for sandbox_helpers
# ---------------------------------------------------------------------------


class TestSandboxHelpersInvariants:
    def test_module_is_pure_stdlib_and_never_uses_strptime(self) -> None:
        source = HELPERS_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".", 1)[0])
            elif isinstance(node, ast.Attribute):
                assert "strptime" not in node.attr
            elif isinstance(node, ast.Name):
                assert "strptime" not in node.id

        assert "strptime" not in "\n".join(
            line for line in source.splitlines() if not line.strip().startswith(("-", "#")) and "strptime``" not in line
        )
        assert imported <= {
            "__future__",
            "collections",
            "datetime",
            "decimal",
            "math",
            "re",
            "typing",
            "unicodedata",
        }

    def test_runtime_execution_never_imports_strptime(self, monkeypatch: pytest.MonkeyPatch) -> None:
        real_import = __import__

        def guarded_import(name: str, *args: Any, **kwargs: Any) -> Any:
            if "strptime" in name:
                raise ImportError("_strptime import is blocked")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr("builtins.__import__", guarded_import)
        sys.modules.pop("_strptime", None)

        dates, _ = parse_dates(["18 Mar 2022", "Nov 01, 2022", "05-Mar-24", "2025-01-30", 1647561600, 44638])
        assert dates[0] == date(2022, 3, 18)
        assert dates[2] == date(2024, 3, 5)
        assert "_strptime" not in sys.modules


# ---------------------------------------------------------------------------
# Unit Tests for Every Column Helper
# ---------------------------------------------------------------------------


class TestColumnHelpersUnit:
    def test_parse_dates_column_evidence_mixed_formats_and_ambiguity(self) -> None:
        # Column-level DMY evidence (18/03/2022 has a > 12) disambiguates 12/04/2022 as Apr 12
        dmy_vals = [
            "18 Mar 2022",
            "12/04/2022",
            "2025-01-30",
            "Nov 01, 2022",
            "05-Mar-24",
            "18.03.2022",
            "2024-07-23T10:15:00Z",
            1647561600,
            1647561600000,
        ]
        parsed, flags = parse_dates(dmy_vals, column="signup_date")
        assert flags == []
        assert parsed == [
            date(2022, 3, 18),
            date(2022, 4, 12),
            date(2025, 1, 30),
            date(2022, 11, 1),
            date(2024, 3, 5),
            date(2022, 3, 18),
            date(2024, 7, 23),
            date(2022, 3, 18),
            date(2022, 3, 18),
        ]

        # Column-level MDY evidence (03/25/2024) disambiguates 04/05/2024 as Apr 5
        mdy_parsed, mdy_flags = parse_dates(["03/25/2024", "04/05/2024"], column="d")
        assert mdy_flags == []
        assert mdy_parsed == [date(2024, 3, 25), date(2024, 4, 5)]

        # No >12 evidence anywhere in column -> flag AMBIGUOUS_DATE, never guess
        amb_parsed, amb_flags = parse_dates(["01/02/2024", "03-04-2024", "bad_date"], column="d")
        assert amb_parsed == [None, None, None]
        assert [f["reason_code"] for f in amb_flags] == [
            "AMBIGUOUS_DATE",
            "AMBIGUOUS_DATE",
            "INVALID_DATE",
        ]
        _assert_valid_flags(amb_flags, ["01/02/2024", "bad_date"])

        # Excel serials work ONLY when >=50% numeric, not as stray integers in text columns
        serial_ok, s_flags = parse_dates(["44638", "2022-04-12"], column="d")
        assert s_flags == []
        assert serial_ok == [date(2022, 3, 18), date(2022, 4, 12)]

        stray_parsed, stray_flags = parse_dates(["44638", "bad1", "bad2", "bad3"], column="d")
        assert stray_parsed == [None, None, None, None]
        assert len(stray_flags) == 4

    def test_parse_money_symbols_parentheses_comma_vs_point_and_round_half_up(self) -> None:
        us_vals = ["USD 2073.55", "$44.22", "$3,964.83", "($194.40)", "19.99-", "1.5e-3", "free"]
        us_parsed, us_flags = parse_money(us_vals, default_currency="USD", quantize_2dp=False, column="mrr")
        assert us_parsed == [
            Decimal("2073.55"),
            Decimal("44.22"),
            Decimal("3964.83"),
            Decimal("-194.40"),
            Decimal("-19.99"),
            Decimal("0.0015"),
            None,
        ]
        assert us_flags == [{"row_index": 6, "column": "mrr", "reason_code": "INVALID_MONEY"}]

        q_parsed, q_flags = parse_money(["1.005", "2.675", "1.5e-3"], quantize_2dp=True, column="amt")
        assert q_flags == []
        assert q_parsed == [Decimal("1.01"), Decimal("2.68"), Decimal("0.00")]

        eu_vals = ["€2.073,55", "EUR -136,76", "44,22", "2.000"]
        eu_parsed, eu_flags = parse_money(eu_vals, default_currency="EUR", quantize_2dp=True, column="mrr")
        assert eu_flags == []
        assert eu_parsed == [
            Decimal("2073.55"),
            Decimal("-136.76"),
            Decimal("44.22"),
            Decimal("2000.00"),
        ]

    def test_normalize_nulls_variants(self) -> None:
        raw = [
            "",
            "   ",
            "\u00a0",
            "n/a",
            "NA",
            "null",
            "NONE",
            "nan",
            "nil",
            "missing",
            "-",
            "--",
            "?",
            "#n/a",
            "#NULL!",
            None,
            "Pro",
            0,
            False,
        ]
        out, flags = normalize_nulls(raw, column="plan")
        assert flags == []
        assert out[:-3] == [None] * 16
        assert out[-3:] == ["Pro", 0, False]

    def test_parse_bool_variants_and_unknown(self) -> None:
        vals = [
            True,
            False,
            1,
            0,
            "true",
            "FALSE",
            "t",
            "F",
            "yes",
            "NO",
            "y",
            "n",
            "1",
            "0",
            "on",
            "off",
            "Active",
            "Inactive",
            "Ja",
            "Nein",
            None,
            "N/A",
            "maybe",
            2,
        ]
        out, flags = parse_bool(vals, column="active")
        assert out == [
            True,
            False,
            True,
            False,
            True,
            False,
            True,
            False,
            True,
            False,
            True,
            False,
            True,
            False,
            True,
            False,
            True,
            False,
            True,
            False,
            None,
            None,
            None,
            None,
        ]
        assert flags == [
            {"row_index": 22, "column": "active", "reason_code": "UNKNOWN_BOOL"},
            {"row_index": 23, "column": "active", "reason_code": "UNKNOWN_BOOL"},
        ]

    def test_normalize_text_nfkc_and_unicode_spaces(self) -> None:
        vals = [
            "  Rohan\u00a0Patel  ",
            "Vikram\u2003\u202fO’Neil",
            "\uff21\uff22\uff23\n\t  corp",
            None,
        ]
        out, flags = normalize_text(vals, column="full_name")
        assert flags == []
        assert out == ["Rohan Patel", "Vikram O’Neil", "ABC corp", None]

    def test_normalize_phone_e164_and_lossy_sci_flag(self) -> None:
        vals = [
            "05018159083",
            "+91 50913 90996",
            "+915819482199",
            "53786-57975",
            "(523) 667-1276",
            "9.15018E+11",
            9.15018e11,
            "12345",
            "none",
        ]
        out, flags = normalize_phone(vals, default_country_code="91", column="phone")
        assert out == [
            "+915018159083",
            "+915091390996",
            "+915819482199",
            "+915378657975",
            "+915236671276",
            None,
            None,
            None,
            None,
        ]
        assert flags == [
            {"row_index": 5, "column": "phone", "reason_code": "LOSSY_SCI_NOTATION"},
            {"row_index": 6, "column": "phone", "reason_code": "LOSSY_SCI_NOTATION"},
            {"row_index": 7, "column": "phone", "reason_code": "INVALID_PHONE"},
        ]

    def test_restore_id_padding_threshold_and_unknown_flag(self) -> None:
        # >=30% fixed-width zero-padded -> left-pad shorter digit values
        restorable = ["00031311", "07912729", "43464098", "31311", 7912729]
        restored, r_flags = restore_id_padding(restorable, column="customer_id")
        assert r_flags == []
        assert restored == ["00031311", "07912729", "43464098", "00031311", "07912729"]

        # <30% zero-padded with shorter IDs -> unchanged + PADDING_UNKNOWN
        ambiguous = ["00031311", "43464098", "12175295", "38870701", "7912729"]
        unchanged, u_flags = restore_id_padding(ambiguous, column="customer_id")
        assert unchanged == ambiguous
        assert u_flags == [{"row_index": 4, "column": "customer_id", "reason_code": "PADDING_UNKNOWN"}]

    def test_coalesce_first_non_null_and_conflict_flag(self) -> None:
        col_a = ["", "50913-90996", "same", "first"]
        col_b = ["5018159083", "", "same", "second"]
        out, flags = coalesce(col_a, col_b, column="phone")
        assert out == ["5018159083", "50913-90996", "same", "first"]
        assert flags == [{"row_index": 3, "column": "phone", "reason_code": "COALESCE_CONFLICT"}]


# ---------------------------------------------------------------------------
# messy_testset Helper Verification Against Truth Files (01, 02, 07, 08, 11)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(MESSY_TESTSET_DIR is None, reason="messy_testset dataset directory not available")
class TestMessyTestsetHelpers:
    def test_file_01_mixed_dates_currency_phone_bool_matches_base_truth(self) -> None:
        rows = _load_csv_rows("01_mixed_dates_currency.csv")
        truth = _load_csv_rows("truth/base_truth.csv")

        cids, f_id = restore_id_padding([r["customer_id"] for r in rows], column="customer_id")
        dates, f_dt = parse_dates([r["signup_date"] for r in rows], column="signup_date")
        moneys, f_mrr = parse_money([r["mrr"] for r in rows], quantize_2dp=True, column="mrr")
        phones, f_ph = normalize_phone([r["phone"] for r in rows], column="phone")
        bools, f_act = parse_bool([r["active"] for r in rows], column="active")

        assert f_id == f_dt == f_mrr == f_ph == f_act == []
        for idx, t in enumerate(truth):
            assert cids[idx] == t["customer_id"]
            assert dates[idx].isoformat() == t["signup_date"]
            assert str(moneys[idx]) == t["mrr"]
            assert phones[idx] == t["phone"]
            assert ("true" if bools[idx] else "false") == t["active"]

    def test_file_02_german_semicolon_bom_matches_base_truth(self) -> None:
        rows = _load_csv_rows("02_german_semicolon_bom.csv", delimiter=";", encoding="utf-8-sig")
        truth = _load_csv_rows("truth/base_truth.csv")

        dates, f_dt = parse_dates([r["Anmeldedatum"] for r in rows], column="signup_date")
        moneys, f_mrr = parse_money([r["MRR (EUR)"] for r in rows], default_currency="EUR", quantize_2dp=True, column="mrr")
        bools, f_act = parse_bool([r["Aktiv"] for r in rows], column="active")

        assert f_dt == f_mrr == f_act == []
        for idx, t in enumerate(truth):
            assert dates[idx].isoformat() == t["signup_date"]
            assert str(moneys[idx]) == t["mrr"]
            assert ("true" if bools[idx] else "false") == t["active"]

    def test_file_07_excel_damaged_flags_phones_and_padding_never_invents(self) -> None:
        rows = _load_csv_rows("07_excel_damaged.csv")
        truth = _load_csv_rows("truth/base_truth.csv")

        cids, f_id = restore_id_padding([r["customer_id"] for r in rows], column="customer_id")
        dates, f_dt = parse_dates([r["signup_date"] for r in rows], column="signup_date")
        phones, f_ph = normalize_phone([r["phone"] for r in rows], column="phone")

        assert f_dt == []
        assert all(dates[i].isoformat() == truth[i]["signup_date"] for i in range(len(truth)))

        # All 40 scientific-notation phones must be flagged LOSSY_SCI_NOTATION and never invented
        assert phones == [None] * len(rows)
        assert len(f_ph) == len(rows)
        assert all(f["reason_code"] == "LOSSY_SCI_NOTATION" for f in f_ph)

        # 0% leading-zero strings remain in 07 -> 5 shorter rows kept unchanged + flagged PADDING_UNKNOWN
        assert len(f_id) == 5
        assert all(f["reason_code"] == "PADDING_UNKNOWN" for f in f_id)
        flagged_id_rows = {f["row_index"] for f in f_id}
        for i, t in enumerate(truth):
            if i not in flagged_id_rows:
                assert cids[i] == t["customer_id"]

    def test_file_08_null_variants_matches_truth_08(self) -> None:
        rows = _load_csv_rows("08_null_variants.csv")
        truth = _load_csv_rows("truth/truth_08.csv")

        emails, f_e = normalize_nulls([r["email"] for r in rows], column="email")
        phones, f_ph = normalize_phone([r["phone"] for r in rows], column="phone")
        plans, f_p = normalize_nulls([r["plan"] for r in rows], column="plan")
        countries, f_c = normalize_nulls([r["country"] for r in rows], column="country")

        assert f_e == f_ph == f_p == f_c == []
        for idx, t in enumerate(truth):
            assert (emails[idx] or "") == t["email"]
            assert (phones[idx] or "") == t["phone"]
            assert (plans[idx] or "") == t["plan"]
            assert (countries[idx] or "") == t["country"]

    def test_file_11_cp1252_nbsp_matches_base_truth(self) -> None:
        rows = _load_csv_rows("11_cp1252_nbsp.csv", encoding="cp1252")
        truth = _load_csv_rows("truth/base_truth.csv")

        names, f_names = normalize_text([r["name"] for r in rows], column="full_name")
        assert f_names == []
        for idx, t in enumerate(truth):
            assert names[idx] == t["full_name"]


# ---------------------------------------------------------------------------
# Codegen Prompt Catalog, AST Gate & Live Docker Read-Only Mount Integration
# ---------------------------------------------------------------------------


class TestHelpersCodegenAndSecurityIntegration:
    def test_codegen_prompt_shows_only_signatures_and_docstrings_with_zero_raw_values(self) -> None:
        catalog = get_sandbox_helpers_catalog()
        for fn_name in sandbox_helpers.__all__:
            assert f"def {fn_name}(" in catalog

        # Implementation internals must never leak into the codegen prompt
        for impl_symbol in ("_AB_YYYY_RE", "_MONTH_MAP", "_prepare_money_token", "_collapse_unicode_spaces"):
            assert impl_symbol not in catalog

        sample_rows = [
            {
                "customer_id": "00031311",
                "name": "Rohan\xa0Patel",
                "email": "secret_user000@example.com",
                "signup_date": "18 Mar 2022",
                "mrr": "($194.40)",
                "active": "Ja",
            },
            {
                "customer_id": "7912729",
                "name": "Rohan\xa0Patel",
                "email": "secret_user000@example.com",
                "signup_date": "18 Mar 2022",
                "mrr": "($194.40)",
                "active": "Ja",
            },
        ]
        profile = extract_structural_profile(sample_rows)
        msgs = build_code_synthesis_messages(
            entrypoint="transform",
            mapping_plan={"mappings": [], "unmapped_source_fields": [], "notes": ""},
            source_schema=[
                {"name": k, "inferred_type": "string", "sample_values": [v], "description": ""}
                for k, v in sample_rows[0].items()
            ],
            target_schema=[{"name": "customer_id", "field_type": "string", "required": True}],
            structural_profile=profile,
            attempt=1,
        )
        full_prompt = "\n".join(str(m.content) for m in msgs)
        assert "<sandbox_helpers_api>" in full_prompt
        for raw_secret in ("00031311", "7912729", "Rohan", "Patel", "secret_user000@example.com", "18 Mar 2022", "194.40", "Ja"):
            assert raw_secret not in full_prompt

        # Structural profile metadata still surfaced safely without raw values
        map_msgs = build_mapping_messages(
            source_name="csv_in",
            target_name="saas_out",
            source_schema=[{"name": "mrr", "inferred_type": "string", "description": ""}],
            target_schema=[{"name": "mrr", "field_type": "decimal", "required": True}],
            structural_profile=profile,
        )
        assert "numeric_string" in str(map_msgs[1].content)
        assert "boolean_like" in str(map_msgs[1].content)
        assert "email_like" in str(map_msgs[1].content)

    def test_ast_guard_allows_helper_calls_and_blocks_shadowing_or_escapes(self) -> None:
        valid_direct = """
def transform(rows: list[dict]) -> dict:
    dates, f1 = parse_dates([r.get("d") for r in rows], column="d")
    out = [{"d": d.isoformat() if d is not None else None} for d in dates]
    return {"rows": out, "flags": f1}
"""
        report = validate_code(valid_direct)
        assert report.entrypoint == "transform"

        valid_imported = """
from sandbox_helpers import parse_money
def transform(rows: list[dict]) -> dict:
    vals, f1 = parse_money([r.get("m") for r in rows], quantize_2dp=True, column="m")
    return {"rows": [{"m": str(v) if v is not None else None} for v in vals], "flags": f1}
"""
        assert validate_code(valid_imported).imported_modules == ("sandbox_helpers",)

        valid_attr = """
def transform(rows: list[dict]) -> dict:
    vals, f1 = sandbox_helpers.parse_bool([r.get("a") for r in rows], column="a")
    return {"rows": [{"a": v} for v in vals], "flags": f1}
"""
        assert validate_code(valid_attr).entrypoint == "transform"

        blocked_cases = [
            "def transform(rows):\n    parse_dates = len\n    return {'rows': [], 'flags': []}",
            "def parse_dates(x):\n    return x\ndef transform(rows):\n    return {'rows': [], 'flags': []}",
            "def transform(rows):\n    return {'x': sandbox_helpers}",
            "def transform(rows):\n    return {'x': sandbox_helpers.__dict__}",
            "from sandbox_helpers import _make_flag\ndef transform(rows):\n    return {}",
        ]
        for bad in blocked_cases:
            with pytest.raises(ASTSecurityError):
                validate_code(bad)

    def test_docker_cli_mounts_sandbox_helpers_read_only(self) -> None:
        runner = DockerSandboxRunner()
        cmd = runner.build_docker_command("syncforge-sbx-helpers-test")
        vol_args = [arg for arg in cmd if ":/app/sandbox_helpers.py:ro" in arg]
        assert len(vol_args) == 1
        assert Path(vol_args[0].split(":/app/sandbox_helpers.py:ro")[0]).name == "sandbox_helpers.py"

    def test_pipeline_runs_batch_verification_when_code_uses_helpers(self) -> None:
        from tests.test_agent_pipeline import ScriptedLLM

        llm = ScriptedLLM(
            [
                json.dumps(
                    {
                        "mappings": [
                            {
                                "target_field": "signup_date",
                                "source_fields": ["raw_date"],
                                "transformation_rule": "Parse dates via parse_dates helper",
                                "confidence": 0.99,
                            }
                        ],
                        "unmapped_source_fields": [],
                        "notes": "Batch helper test",
                    }
                ),
                (
                    "def transform(rows: list[dict]) -> dict:\n"
                    "    dates, f_dt = parse_dates([r.get('raw_date') for r in rows], column='signup_date')\n"
                    "    return {\n"
                    "        'rows': [{'signup_date': d.isoformat() if d is not None else None} for d in dates],\n"
                    "        'flags': f_dt,\n"
                    "    }\n"
                ),
            ]
        )
        runner = MagicMock(spec=DockerSandboxRunner)
        runner.run_batch_in_sandbox.return_value = SandboxExecutionResult(
            success=True,
            output={
                "rows": [{"signup_date": "2022-03-18"}, {"signup_date": None}],
                "flags": [{"row_index": 1, "column": "signup_date", "reason_code": "AMBIGUOUS_DATE"}],
            },
            duration_ms=11.2,
            container_id="syncforge-sbx-batch-1",
        )

        req = ConnectorGenerateRequest.model_validate(
            {
                "tenant_id": "acme-corp",
                "source_name": "csv_in",
                "target_name": "crm_out",
                "source_schema": [{"name": "raw_date", "inferred_type": "string", "sample_values": ["18 Mar 2022"]}],
                "target_schema": [{"name": "signup_date", "field_type": "string", "required": True}],
                "sample_rows": [{"raw_date": "18 Mar 2022"}, {"raw_date": "01/02/2024"}],
            }
        )
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=2),
        )
        res = pipeline.run(req)
        assert res.status == "verified_with_flags"
        assert res.attempts == 1
        assert res.flagged_fraction == {"signup_date": 0.5}
        assert res.sample_outputs == [{"signup_date": "2022-03-18"}, {"signup_date": None}]
        assert [f.model_dump() for f in res.flags] == [
            {"row_index": 1, "column": "signup_date", "reason_code": "AMBIGUOUS_DATE"}
        ]
        runner.run_batch_in_sandbox.assert_called_once()
        runner.run_in_sandbox.assert_not_called()


@pytest.mark.skipif(
    not _live_docker_ready(),
    reason="Live Docker daemon or 'syncforge-sandbox:latest' image is unavailable.",
)
class TestLiveDockerSandboxHelpers:
    def test_live_docker_batch_preimported_helpers_and_readonly_protection(self) -> None:
        runner = DockerSandboxRunner()
        script = '''
def transform(rows: list[dict]) -> dict:
    ids, f_id = restore_id_padding([r.get("id") for r in rows], column="id")
    dates, f_dt = parse_dates([r.get("dt") for r in rows], column="dt")
    amts, f_amt = parse_money([r.get("amt") for r in rows], quantize_2dp=True, column="amt")
    flags = f_id + f_dt + f_amt
    out = []
    for i in range(len(rows)):
        out.append({
            "id": ids[i],
            "dt": dates[i].isoformat() if dates[i] is not None else None,
            "amt": str(amts[i]) if amts[i] is not None else None,
        })
    return {"rows": out, "flags": flags}
'''
        rows = [
            {"id": "00031311", "dt": "18 Mar 2022", "amt": "($194.40)"},
            {"id": "31311", "dt": "12/04/2022", "amt": "1.005"},
            {"id": "07912729", "dt": "21/11/2024", "amt": "2.675"},
        ]
        res = runner.run_batch_in_sandbox(script, rows)
        assert res.success is True, res.error
        assert res.output == {
            "rows": [
                {"id": "00031311", "dt": "2022-03-18", "amt": "-194.40"},
                {"id": "00031311", "dt": "2022-04-12", "amt": "1.01"},
                {"id": "07912729", "dt": "2024-11-21", "amt": "2.68"},
            ],
            "flags": [],
        }

        # Verify container blocks module attribute gadget escapes even if ast_guard is bypassed
        docker_bin = shutil.which("docker")
        assert docker_bin is not None
        cmd = runner.build_docker_command("syncforge-helpers-bypass-test", docker_bin=docker_bin)
        bypass_env = json.dumps(
            {
                "code": "def transform(rows):\n    return {'x': str(sandbox_helpers.re)}",
                "rows": [{"a": 1}],
                "entrypoint": "transform",
            }
        ).encode("utf-8")
        proc = subprocess.run(cmd, input=bypass_env, capture_output=True, timeout=10.0, check=False)
        assert proc.returncode == 0
        parsed = json.loads(proc.stdout.decode("utf-8"))
        assert parsed["success"] is False
        assert parsed["error_type"] == "AttributeError"
