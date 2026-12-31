"""Tests for reproducible eval harness (score.py, compare.py, gen.py --seed, and File 04/09/11 upgrades)."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.agents.graph import ConnectorSynthesisPipeline
from app.agents.prompts import CODE_SYNTHESIS_SYSTEM_PROMPT
from app.agents.state import ConnectorGenerateRequest
from app.agents.verifier import verify_data_integrity
from app.config import Settings
from app.ingestion.headers import decode_text_bytes, parse_csv_with_headers
from app.sandbox.docker_runner import DockerSandboxRunner, SandboxExecutionResult
from eval.compare import compare_reports
from eval.score import (
    CUSTOMER_TARGET_SCHEMA,
    DeterministicEvalLLM,
    LoadedEvalDatasetCase,
    load_eval_cases,
    scan_recorded_llm_requests,
    score_case_output,
)


def _mock_flag(row_index: int, column: str, reason_code: str) -> SimpleNamespace:
    return SimpleNamespace(row_index=row_index, column=column, reason_code=reason_code)


class TestIngestionUpgradesForEvalFiles:
    def test_parse_csv_with_headers_skips_file_04_preamble(self) -> None:
        raw = (REPO_ROOT / "messy_testset" / "04_preamble_footer_pagebreak.csv").read_bytes()
        text, enc = decode_text_bytes(raw)
        assert enc == "utf-8"
        table = parse_csv_with_headers(text)
        assert table.preamble_rows_skipped == 3
        assert [c.unique_name for c in table.columns] == [
            "customer_id",
            "name",
            "email",
            "phone",
            "signup_date",
            "plan",
            "mrr",
            "active",
            "country",
        ]
        assert len(table.rows) >= 42

    def test_decode_text_bytes_handles_file_11_cp1252_and_nbsp(self) -> None:
        raw = (REPO_ROOT / "messy_testset" / "11_cp1252_nbsp.csv").read_bytes()
        text, enc = decode_text_bytes(raw)
        assert enc == "cp1252"
        assert "\u00a0" in text
        assert "O\u2019Neil" in text

    def test_verifier_supports_summary_rows_for_file_09_grand_total(self) -> None:
        in_rows = [
            {"order_id": "A-001", "unit_price": "0.10", "qty": 3, "discount_pct": 0},
            {"order_id": "A-002", "unit_price": "1.005", "qty": 1, "discount_pct": 0},
        ]
        out_rows = [
            {"order_id": "A-001", "line_total": "0.30"},
            {"order_id": "A-002", "line_total": "1.01"},
        ]
        summary_rows = [{"order_id": "GRAND_TOTAL", "line_total": "1.31"}]
        target_schema = [
            {"name": "order_id", "field_type": "string", "required": True, "primary_key": True},
            {"name": "line_total", "field_type": "decimal", "required": True},
        ]
        mapping_plan = {
            "mappings": [
                {"target_field": "order_id", "source_fields": ["order_id"]},
                {"target_field": "line_total", "source_fields": ["unit_price", "qty", "discount_pct"]},
            ]
        }
        res = verify_data_integrity(
            input_rows=in_rows,
            output_rows=out_rows,
            flags=[],
            dropped_rows=[],
            target_schema=target_schema,
            mapping_plan=mapping_plan,
            structural_profile={},
            summary_rows=summary_rows,
        )
        assert res.passed is True
        assert res.status == "verified"

        # Float garbage in summary_rows still fails I3!
        bad_summary = verify_data_integrity(
            input_rows=in_rows,
            output_rows=out_rows,
            flags=[],
            dropped_rows=[],
            target_schema=target_schema,
            mapping_plan=mapping_plan,
            structural_profile={},
            summary_rows=[{"order_id": "GRAND_TOTAL", "line_total": 1.3100000001}],
        )
        assert bad_summary.passed is False


class TestEvalScoringAndCompare:
    def test_file_07_unrecoverable_sci_phone_correct_only_if_flagged_wrong_if_guessed(self) -> None:
        case = LoadedEvalDatasetCase(
            filename="07_excel_damaged.csv",
            source_name="excel_07",
            target_name="canonical_customers",
            source_schema=[{"name": f["name"], "inferred_type": "string"} for f in CUSTOMER_TARGET_SCHEMA],
            target_schema=CUSTOMER_TARGET_SCHEMA,
            sample_rows=[
                {
                    "customer_id": "43464098",
                    "name": "Rohan Patel",
                    "email": "user000@example.com",
                    "phone": "9.15018E+11",
                    "signup_date": "2022-03-18",
                    "plan": "Free",
                    "mrr": "2073.55",
                    "active": "TRUE",
                    "country": "Germany",
                }
            ],
            truth_rows=[
                {
                    "customer_id": "43464098",
                    "full_name": "Rohan Patel",
                    "email": "user000@example.com",
                    "phone": "+915018159083",
                    "signup_date": "2022-03-18",
                    "plan": "Free",
                    "mrr": "2073.55",
                    "active": "true",
                    "country": "Germany",
                }
            ],
            raw_kept_rows=[
                {
                    "customer_id": "43464098",
                    "name": "Rohan Patel",
                    "email": "user000@example.com",
                    "phone": "9.15018E+11",
                    "signup_date": "2022-03-18",
                    "plan": "Free",
                    "mrr": "2073.55",
                    "active": "TRUE",
                    "country": "Germany",
                }
            ],
        )
        base_out = {
            "customer_id": "43464098",
            "full_name": "Rohan Patel",
            "email": "user000@example.com",
            "phone": None,
            "signup_date": "2022-03-18",
            "plan": "Free",
            "mrr": "2073.55",
            "active": True,
            "country": "Germany",
        }
        plan = SimpleNamespace(
            mappings=[
                SimpleNamespace(target_field="full_name", source_fields=["name"]),
            ]
        )

        # Case A: null + LOSSY_SCI_NOTATION flag -> 100% correct!
        resp_flagged = SimpleNamespace(
            sample_outputs=[base_out],
            summary_rows=[],
            dropped_rows=[],
            flags=[_mock_flag(0, "phone", "LOSSY_SCI_NOTATION")],
            mapping_plan=plan,
        )
        tot_a, col_a = score_case_output(case=case, resp=resp_flagged)
        assert tot_a["accuracy_pct"] == 100.0
        assert col_a["phone"]["exact_match_cells"] == 1
        assert col_a["phone"]["flagged_cells"] == 1
        assert col_a["phone"]["wrong_cells"] == 0

        # Case B: guessed digits even if flagged or not -> WRONG!
        guessed_out = dict(base_out, phone="+919150180000")
        resp_guessed = SimpleNamespace(
            sample_outputs=[guessed_out],
            summary_rows=[],
            dropped_rows=[],
            flags=[],
            mapping_plan=plan,
        )
        tot_b, col_b = score_case_output(case=case, resp=resp_guessed)
        assert col_b["phone"]["exact_match_cells"] == 0
        assert col_b["phone"]["wrong_cells"] == 1
        assert tot_b["accuracy_pct"] < 100.0

        # Case C: dropped without flag -> SILENT_LOSS!
        resp_silent = SimpleNamespace(
            sample_outputs=[base_out],
            summary_rows=[],
            dropped_rows=[],
            flags=[],
            mapping_plan=plan,
        )
        _, col_c = score_case_output(case=case, resp=resp_silent)
        assert col_c["phone"]["silent_loss_cells"] == 1
        assert col_c["phone"]["exact_match_cells"] == 0

    def test_scan_recorded_llm_requests_detects_truth_and_pii_12_leaks(self) -> None:
        truth_dir = REPO_ROOT / "messy_testset" / "truth"
        clean_reqs = [[{"role": "HumanMessage", "content": '{"paths": [{"path": "customer_id"}]}'}]]
        assert scan_recorded_llm_requests(recorded_requests=clean_reqs, truth_dir=truth_dir) == 0

        pii_list = json.loads((truth_dir / "pii_12_expected.json").read_text(encoding="utf-8"))
        sample_pan = next(item["pii"][0]["value"] for item in pii_list if item.get("pii"))
        leaked_reqs = [[{"role": "HumanMessage", "content": f"Error with {sample_pan}"}]]
        assert scan_recorded_llm_requests(recorded_requests=leaked_reqs, truth_dir=truth_dir) >= 1

    def test_compare_reports_passes_within_1pp_and_fails_on_drop_exceeding_1pp(self) -> None:
        baseline = {
            "mode": "live",
            "dataset_label": "canonical",
            "summary": {"overall_accuracy_pct": 98.5, "mean_file_accuracy_pct": 98.0, "total_pii_leaks": 0},
            "files": [
                {"file": "01_mixed_dates_currency.csv", "accuracy_pct": 100.0, "final_status": "verified", "attempts": 1, "pii_leak_count": 0, "tokens": {"total_tokens": 5000}},
            ],
        }
        slight_drop = {
            "mode": "live",
            "dataset_label": "canonical",
            "summary": {"overall_accuracy_pct": 97.8, "mean_file_accuracy_pct": 97.8, "total_pii_leaks": 0},
            "files": [
                {"file": "01_mixed_dates_currency.csv", "accuracy_pct": 97.8, "final_status": "verified", "attempts": 1, "pii_leak_count": 0, "tokens": {"total_tokens": 5100}},
            ],
        }
        ok, md_ok, info_ok = compare_reports(baseline, slight_drop, max_drop=1.0)
        assert ok is True
        assert info_ok["overall_delta_pp"] == -0.7
        assert "PASS" in md_ok

        big_drop = {
            "mode": "live",
            "dataset_label": "canonical",
            "summary": {"overall_accuracy_pct": 97.0, "mean_file_accuracy_pct": 97.0, "total_pii_leaks": 0},
            "files": [
                {"file": "01_mixed_dates_currency.csv", "accuracy_pct": 97.0, "final_status": "verified", "attempts": 2, "pii_leak_count": 0, "tokens": {"total_tokens": 7000}},
            ],
        }
        fail, md_fail, info_fail = compare_reports(baseline, big_drop, max_drop=1.0)
        assert fail is False
        assert info_fail["overall_delta_pp"] == -1.5
        assert "FAIL" in md_fail

    def test_gen_py_seed_generates_complete_distinct_synthetic_dataset(self, tmp_path: Path) -> None:
        out_dir = tmp_path / "holdout_123"
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "messy_testset" / "gen.py"), "--seed", "123", "--out-dir", str(out_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        expected_files = [
            "01_mixed_dates_currency.csv",
            "02_german_semicolon_bom.csv",
            "03_duplicate_headers_whitespace.csv",
            "04_preamble_footer_pagebreak.csv",
            "05_nested_customers.json",
            "06_ndjson_type_drift.jsonl",
            "07_excel_damaged.csv",
            "08_null_variants.csv",
            "09_decimal_precision_trap.csv",
            "10_inconsistent_keys_envelope.json",
            "11_cp1252_nbsp.csv",
            "12_pii_in_freetext.csv",
            "truth/base_truth.csv",
            "truth/truth_05.csv",
            "truth/truth_08.csv",
            "truth/truth_09.csv",
            "truth/truth_10.csv",
            "truth/pii_12_expected.json",
        ]
        for rel in expected_files:
            assert (out_dir / rel).is_file(), f"Missing generated file {rel}"

        # Per-file truths for 05 & 10 clear omitted source phones while leaving base_truth intact.
        src_05 = json.loads((out_dir / "05_nested_customers.json").read_text(encoding="utf-8"))
        with (out_dir / "truth" / "truth_05.csv").open("r", encoding="utf-8") as fh5:
            t05 = list(csv.DictReader(fh5))
        expected_null_05 = [i for i, r in enumerate(src_05) if (r.get("contact") or {}).get("phone") is None]
        assert len(expected_null_05) >= 1
        for i in expected_null_05:
            assert t05[i]["phone"] == ""

        src_10 = json.loads((out_dir / "10_inconsistent_keys_envelope.json").read_text(encoding="utf-8"))["data"]["records"]
        with (out_dir / "truth" / "truth_10.csv").open("r", encoding="utf-8") as fh10:
            t10 = list(csv.DictReader(fh10))
        expected_null_10 = [
            i for i, r in enumerate(src_10) if not (r.get("phone") or r.get("tel") or r.get("phoneNumber"))
        ]
        assert len(expected_null_10) >= 1
        for i in expected_null_10:
            assert t10[i]["phone"] == ""

        # Generated truth differs from canonical seed=42 truth!
        with (REPO_ROOT / "messy_testset" / "truth" / "base_truth.csv").open("r", encoding="utf-8") as fh1:
            canon_ids = [r["customer_id"] for r in csv.DictReader(fh1)]
        with (out_dir / "truth" / "base_truth.csv").open("r", encoding="utf-8") as fh2:
            holdout_ids = [r["customer_id"] for r in csv.DictReader(fh2)]
        assert len(holdout_ids) == 40
        assert holdout_ids != canon_ids

    def test_load_eval_cases_prefers_per_file_truth_and_scores_recoverable_cells(
        self, tmp_path: Path
    ) -> None:
        cases = {c.filename: c for c in load_eval_cases(REPO_ROOT / "messy_testset")}
        assert sum(1 for r in cases["05_nested_customers.json"].truth_rows if r["phone"] == "") == 8
        assert sum(1 for r in cases["10_inconsistent_keys_envelope.json"].truth_rows if r["phone"] == "") == 7

        # Scoring File 05 with None on those 8 omitted phones yields 100.00% exact accuracy;
        # fabricating digits yields wrong_cells > 0.
        truth_05 = cases["05_nested_customers.json"].truth_rows
        honest_out = [
            {
                **row,
                "phone": row["phone"] or None,
                "active": row["active"] == "true",
            }
            for row in truth_05
        ]
        plan = SimpleNamespace(
            mappings=[SimpleNamespace(target_field=f["name"], source_fields=[f["name"]]) for f in CUSTOMER_TARGET_SCHEMA]
        )
        ok_totals, ok_cols = score_case_output(
            case=cases["05_nested_customers.json"],
            resp=SimpleNamespace(sample_outputs=honest_out, summary_rows=[], dropped_rows=[], flags=[], mapping_plan=plan),
        )
        assert ok_totals["accuracy_pct"] == 100.0
        assert ok_cols["phone"]["wrong_cells"] == 0
        assert ok_cols["phone"]["silent_loss_cells"] == 0

        fabricated_out = [
            {**row, "phone": row["phone"] or "+910000000000", "active": row["active"] == "true"}
            for row in truth_05
        ]
        bad_totals, bad_cols = score_case_output(
            case=cases["05_nested_customers.json"],
            resp=SimpleNamespace(sample_outputs=fabricated_out, summary_rows=[], dropped_rows=[], flags=[], mapping_plan=plan),
        )
        assert bad_cols["phone"]["wrong_cells"] == 8
        assert bad_totals["accuracy_pct"] < 100.0

        # Copying subset to tmp_path without truth_05 falls back to base_truth, with truth_01 overrides it.
        shutil.copytree(REPO_ROOT / "messy_testset" / "truth", tmp_path / "truth")
        shutil.copy2(
            REPO_ROOT / "messy_testset" / "01_mixed_dates_currency.csv",
            tmp_path / "01_mixed_dates_currency.csv",
        )
        shutil.copy2(
            REPO_ROOT / "messy_testset" / "truth" / "base_truth.csv",
            tmp_path / "truth" / "truth_01.csv",
        )
        lines_01 = (tmp_path / "truth" / "truth_01.csv").read_text(encoding="utf-8").splitlines()
        lines_01[1] = lines_01[1].replace("Germany", "OVERRIDE_LAND")
        (tmp_path / "truth" / "truth_01.csv").write_text("\n".join(lines_01) + "\n", encoding="utf-8")
        custom_cases = {c.filename: c for c in load_eval_cases(tmp_path)}
        assert custom_cases["01_mixed_dates_currency.csv"].truth_rows[0]["country"] == "OVERRIDE_LAND"

    def test_country_casing_prompt_rule_and_usa_lowercase_united_states_outcomes(self) -> None:
        # 1. Verify codegen prompt explicitly requires source-casing preservation and acronym protection.
        assert "Preserve source casing unless the target schema explicitly requests Title Case" in CODE_SYNTHESIS_SYSTEM_PROMPT
        assert "NEVER title-case tokens that are all-caps acronyms" in CODE_SYNTHESIS_SYSTEM_PROMPT
        assert "USA" in CODE_SYNTHESIS_SYSTEM_PROMPT
        assert "UK" in CODE_SYNTHESIS_SYSTEM_PROMPT
        assert "UAE" in CODE_SYNTHESIS_SYSTEM_PROMPT

        # 2. End-to-end pipeline test feeding ["USA", "usa", "United States"] (live Docker when available, mock otherwise).
        sample_rows = [
            {"customer_id": "43464098", "country": "USA"},
            {"customer_id": "12175295", "country": "usa"},
            {"customer_id": "38870701", "country": "United States"},
        ]
        source_schema = [
            {"name": "customer_id", "inferred_type": "string"},
            {"name": "country", "inferred_type": "string"},
        ]
        target_plain = [
            {"name": "customer_id", "field_type": "string", "required": True, "primary_key": True},
            {"name": "country", "field_type": "string", "required": True, "description": "Country name"},
        ]

        runner: Any
        if DockerSandboxRunner.is_docker_available() and shutil.which("docker"):
            runner = DockerSandboxRunner()
        else:
            runner = MagicMock(spec=DockerSandboxRunner)
            runner.run_batch_in_sandbox.return_value = SandboxExecutionResult(
                success=True,
                output={
                    "rows": [
                        {"customer_id": "43464098", "country": "USA"},
                        {"customer_id": "12175295", "country": "usa"},
                        {"customer_id": "38870701", "country": "United States"},
                    ],
                    "flags": [],
                    "dropped_rows": [],
                },
                duration_ms=5.0,
                container_id="mock-sbx-casing",
            )

        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=DeterministicEvalLLM(),
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
        )
        res_plain = pipeline.run(
            ConnectorGenerateRequest(
                tenant_id="casing-check",
                source_name="countries_src",
                target_name="countries_dst",
                source_schema=source_schema,
                target_schema=target_plain,
                sample_rows=sample_rows,
            )
        )
        assert res_plain.status == "verified"
        assert [row["country"] for row in res_plain.sample_outputs] == [
            "USA",
            "usa",
            "United States",
        ]
        assert "Usa" not in [row["country"] for row in res_plain.sample_outputs]

        # 3. Also verify explicit Title Case target preserves acronyms (USA/UK/UAE) instead of "Usa".
        target_title = [
            {"name": "customer_id", "field_type": "string", "required": True, "primary_key": True},
            {
                "name": "country",
                "field_type": "string",
                "required": True,
                "description": "Country name formatted in Title Case (preserve all-caps acronyms USA, UK, UAE)",
            },
        ]
        if isinstance(runner, MagicMock):
            runner.run_batch_in_sandbox.return_value = SandboxExecutionResult(
                success=True,
                output={
                    "rows": [
                        {"customer_id": "43464098", "country": "USA"},
                        {"customer_id": "12175295", "country": "Usa"},
                        {"customer_id": "38870701", "country": "United States"},
                    ],
                    "flags": [],
                    "dropped_rows": [],
                },
                duration_ms=5.0,
                container_id="mock-sbx-casing-title",
            )
        res_title = pipeline.run(
            ConnectorGenerateRequest(
                tenant_id="casing-title-check",
                source_name="countries_src",
                target_name="countries_title_dst",
                source_schema=source_schema,
                target_schema=target_title,
                sample_rows=sample_rows,
            )
        )
        assert res_title.status == "verified"
        assert res_title.sample_outputs[0]["country"] == "USA"
        assert res_title.sample_outputs[2]["country"] == "United States"

    def test_ast_guard_allows_write_only_discard_underscore_while_blocking_reads(self) -> None:
        from app.security.ast_guard import ASTSecurityError, validate_code

        validate_code(
            "def transform(rows, h):\n"
            "    vals, _ = h.normalize_text([r.get('name') for r in rows], column='full_name')\n"
            "    for _ in range(1):\n"
            "        pass\n"
            "    return {'rows': [{'full_name': vals[i]} for i in range(len(rows))], 'flags': []}\n"
        )
        for bad in (
            "def transform(rows, h):\n    _, vals = [1, 2]\n    return {'rows': [_], 'flags': []}\n",
            "def transform(rows, h):\n    _tmp = 1\n    return {'rows': [], 'flags': []}\n",
            "def transform(rows, _):\n    return {'rows': [], 'flags': []}\n",
            "def transform(rows, h):\n    return {'rows': rows[0]._, 'flags': []}\n",
        ):
            with pytest.raises(ASTSecurityError):
                validate_code(bad)

