"""Tests for fixed body-only template, preflight checks, telemetry metrics, fingerprint cache, and File 06."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from pydantic import ValidationError
import fakeredis
import pytest

from app.agents.cache import VerifiedCodeCache, compute_pipeline_fingerprint
from app.agents.graph import ConnectorSynthesisPipeline
from app.agents.prompts import assemble_template_code, extract_structural_profile
from app.agents.state import ConnectorGenerateRequest, SchemaMappingPlan
from app.config import Settings
from app.sandbox.docker_runner import DockerSandboxRunner, SandboxExecutionResult
from app.security.ast_guard import ASTSecurityError, validate_code
from app.security.preflight import PreflightError, run_compile_preflight, run_pyflakes_preflight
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


def _simple_source_schema() -> list[dict[str, Any]]:
    return [
        {"name": "id", "inferred_type": "string"},
        {"name": "joined", "inferred_type": "string"},
        {"name": "amount", "inferred_type": "string"},
    ]


def _simple_target_schema() -> list[dict[str, Any]]:
    return [
        {"name": "id", "field_type": "string", "required": True, "primary_key": True},
        {"name": "joined", "field_type": "string", "required": True},
        {"name": "amount", "field_type": "decimal", "required": True},
    ]


def _simple_mapping_plan_json() -> str:
    return SchemaMappingPlan(
        records_path=None,
        mappings=[
            {
                "target_field": "id",
                "source_fields": ["id"],
                "transformation_rule": "Zero-pad to 6 chars",
                "confidence": 0.99,
            },
            {
                "target_field": "joined",
                "source_fields": ["joined"],
                "transformation_rule": "ISO date via parse_dates",
                "confidence": 0.99,
            },
            {
                "target_field": "amount",
                "source_fields": ["amount"],
                "transformation_rule": "Decimal 2dp via parse_money",
                "confidence": 0.99,
            },
        ],
        unmapped_source_fields=[],
        notes="Simple columnar plan.",
    ).model_dump_json()


class TokenTrackingLLM:
    """Fake LLM returning scripted replies with realistic LangChain usage_metadata tokens."""

    def __init__(self, responses: list[tuple[str, int, int]]) -> None:
        self._responses = list(responses)
        self.calls: list[list[Any]] = []

    def invoke(self, messages: list[Any]) -> SimpleNamespace:
        self.calls.append(messages)
        if not self._responses:
            raise AssertionError("TokenTrackingLLM ran out of scripted responses")
        content, in_tok, out_tok = self._responses.pop(0)
        return SimpleNamespace(
            content=content,
            usage_metadata={
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "total_tokens": in_tok + out_tok,
            },
        )


VALID_TEMPLATE_BODY = """```python
    ids, f1 = h.restore_id_padding([r.get("id") for r in rows], column="id")
    dates, f2 = h.parse_dates([r.get("joined") for r in rows], column="joined")
    amounts, f3 = h.parse_money([r.get("amount") for r in rows], quantize_2dp=True, column="amount")
    out_rows = [
        {
            "id": str(ids[i]) if ids[i] is not None else None,
            "joined": dates[i].isoformat() if dates[i] is not None else None,
            "amount": str(amounts[i]) if amounts[i] is not None else None,
        }
        for i in range(len(rows))
    ]
    return {"rows": out_rows, "flags": [*f1, *f2, *f3]}
```"""


class TestTemplateAndAstGuard:
    def test_assemble_template_wraps_indented_body_and_preserves_legacy(self) -> None:
        code, used_template = assemble_template_code(VALID_TEMPLATE_BODY, entrypoint="transform")
        assert used_template is True
        assert code.startswith("def transform(rows: list[dict], h) -> dict:")
        validate_code(code, entrypoint="transform")
        run_compile_preflight(code, entrypoint="transform")
        run_pyflakes_preflight(code, entrypoint="transform", template_mode=True)

        # Unindented body lines also assemble cleanly.
        unindented = "out = [{'x': r.get('x')} for r in rows]\nreturn {'rows': out, 'flags': []}"
        code2, used2 = assemble_template_code(unindented, entrypoint="custom_map")
        assert used2 is True
        assert code2.startswith("def custom_map(rows: list[dict], h) -> dict:")
        validate_code(code2, entrypoint="custom_map")

        # Legacy 1-arg module scripts preserve template_mode=False for backward compatibility.
        legacy = "from decimal import Decimal\ndef transform(payload):\n    return {'x': str(Decimal('1.00'))}\n"
        legacy_out, legacy_tpl = assemble_template_code(legacy, entrypoint="transform")
        assert legacy_tpl is False
        assert legacy_out == legacy.strip()

    def test_ast_guard_enforces_h_helper_namespace_and_rejects_escapes(self) -> None:
        with pytest.raises(ASTSecurityError) as bad_attr:
            validate_code(
                "def transform(rows, h):\n    vals, fl = h.parse_date([r.get('d') for r in rows])\n    return {'rows': [], 'flags': fl}\n"
            )
        assert bad_attr.value.rule == "blocked_module_attribute"

        with pytest.raises(ASTSecurityError) as shadow_err:
            validate_code("def transform(rows, h):\n    h = 123\n    return {'rows': rows, 'flags': []}\n")
        assert shadow_err.value.rule == "helper_shadowing"

        with pytest.raises(ASTSecurityError) as escape_err:
            validate_code("def transform(rows, h):\n    return {'leak': h}\n")
        assert escape_err.value.rule == "module_object_escape_blocked"

        with pytest.raises(ASTSecurityError) as sig_err:
            validate_code("def transform(a, b):\n    return {'rows': a, 'flags': []}\n")
        assert sig_err.value.rule == "invalid_entrypoint_signature"


class TestPreflightAndRetryControls:
    @pytest.mark.parametrize(
        ("bad_body", "expected_code"),
        [
            ("    x = [\n    return {'rows': [], 'flags': []}", "syntax_error"),
            ("    x = 1\n      y = 2\n    return {'rows': [], 'flags': []}", "indentation_error"),
            ("\tx = 1\n    return {'rows': [], 'flags': []}", "tab_error"),
        ],
    )
    def test_compile_preflight_catches_syntax_and_indent_errors_before_docker(
        self, bad_body: str, expected_code: str
    ) -> None:
        assembled, _ = assemble_template_code(bad_body, entrypoint="transform")
        with pytest.raises(PreflightError) as exc_info:
            run_compile_preflight(assembled, entrypoint="transform")
        assert exc_info.value.code == expected_code

    def test_pyflakes_preflight_catches_logic_and_template_errors(self) -> None:
        cases = [
            (
                "from decimal import Decimal\ndef transform(rows, h):\n    return {'rows': rows, 'flags': []}",
                True,
                "disallowed_import_in_template",
            ),
            (
                "def transform(rows, h):\n    import json\n    return {'rows': rows, 'flags': []}",
                True,
                "disallowed_import_in_body",
            ),
            (
                "def transform(rows, h):\n    out = [{'id': r.get('id')} for r in rows]\n",
                True,
                "missing_return",
            ),
            (
                "def transform(rows, h):\n    total = total + 1\n    return {'rows': [], 'flags': []}",
                True,
                "unbound_local",
            ),
        ]
        for snippet, tpl_mode, expected_code in cases:
            with pytest.raises(PreflightError) as exc_info:
                run_pyflakes_preflight(snippet, entrypoint="transform", template_mode=tpl_mode)
            assert exc_info.value.code == expected_code

    def test_max_retries_capped_at_3_and_metrics_recorded_with_zero_docker_calls_on_preflight_fail(
        self,
    ) -> None:
        with pytest.raises(ValidationError):
            Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=4)

        llm = TokenTrackingLLM(
            [
                (_simple_mapping_plan_json(), 100, 40),
                # Attempt 1: broken syntax
                ("    ids, f1 = h.restore_id_padding([\n    return {'rows': [], 'flags': []}", 80, 20),
                # Attempt 2: missing return
                ("    ids, f1 = h.restore_id_padding([r.get('id') for r in rows], column='id')", 90, 25),
                # Attempt 3: invalid helper method typo (`h.parse_date` instead of `parse_dates`)
                ("    dates, f1 = h.parse_date([r.get('joined') for r in rows], column='joined')\n    return {'rows': [], 'flags': f1}", 95, 30),
            ]
        )
        runner = MagicMock(spec=DockerSandboxRunner)
        fake_redis = fakeredis.FakeRedis(decode_responses=True)
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
            redis_client=fake_redis,
        )
        req = ConnectorGenerateRequest(
            tenant_id="tenant-pre",
            source_name="src",
            target_name="dst",
            source_schema=_simple_source_schema(),
            target_schema=_simple_target_schema(),
            sample_rows=[
                {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
                {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
            ],
        )
        resp = pipeline.run(req)

        # Zero syntax/preflight failures ever reached Docker!
        assert runner.run_batch_in_sandbox.call_count == 0
        assert runner.run_in_sandbox.call_count == 0

        assert resp.status == "failed"
        assert resp.attempts == 3
        assert resp.cache_hit is False
        assert resp.metrics.attempts == 3
        assert resp.metrics.failure_classes_per_attempt == [
            "syntax_error",
            "missing_return",
            "blocked_module_attribute",
        ]
        assert resp.metrics.tokens.prompt_tokens == 365
        assert resp.metrics.tokens.completion_tokens == 115
        assert resp.metrics.tokens.total_tokens == 480
        assert resp.metrics.latency_ms > 0.0

        # Structured feedback contains no sample values on retries.
        retry_prompt = str(llm.calls[2][1].content)
        assert '<untrusted_runtime_error stage="preflight">' in retry_prompt
        assert "<previous_attempt_code>" in retry_prompt
        assert "2024-01-05" not in retry_prompt
        assert "12.50" not in retry_prompt

    def test_preflight_auto_heals_then_verifies_without_wasting_docker_on_bad_attempt(self) -> None:
        llm = TokenTrackingLLM(
            [
                (_simple_mapping_plan_json(), 100, 40),
                # Attempt 1 fails indentation check before Docker
                ("    ids = [r.get('id') for r in rows]\n      return {'rows': [], 'flags': []}", 80, 15),
                # Attempt 2 succeeds cleanly
                (VALID_TEMPLATE_BODY, 110, 60),
            ]
        )
        runner = MagicMock(spec=DockerSandboxRunner)
        runner.run_batch_in_sandbox.return_value = SandboxExecutionResult(
            success=True,
            output={
                "rows": [
                    {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
                    {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
                ],
                "flags": [],
            },
            duration_ms=11.0,
            container_id="syncforge-sbx-heal",
        )
        fake_redis = fakeredis.FakeRedis(decode_responses=True)
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
            redis_client=fake_redis,
        )
        req = ConnectorGenerateRequest(
            tenant_id="tenant-heal",
            source_name="src",
            target_name="dst",
            source_schema=_simple_source_schema(),
            target_schema=_simple_target_schema(),
            sample_rows=[
                {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
                {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
            ],
        )
        resp = pipeline.run(req)

        assert resp.status == "verified"
        assert resp.attempts == 2
        assert runner.run_batch_in_sandbox.call_count == 1
        assert resp.metrics.failure_classes_per_attempt == ["indentation_error", "none"]
        assert resp.metrics.tokens.total_tokens == 405


class TestFingerprintCache:
    def test_fingerprint_invariant_to_row_count_but_sensitive_to_schema_changes(self) -> None:
        rows_2 = [
            {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
            {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
        ]
        rows_4 = [
            {"id": "000011", "joined": "2024-03-01", "amount": "10.00"},
            {"id": "000012", "joined": "2024-04-02", "amount": "20.00"},
            {"id": "000013", "joined": "2024-05-03", "amount": "30.00"},
            {"id": "000014", "joined": "2024-06-04", "amount": "40.00"},
        ]
        p1 = extract_structural_profile(rows_2)
        p2 = extract_structural_profile(rows_4)
        fp1 = compute_pipeline_fingerprint(p1, _simple_target_schema(), entrypoint="transform")
        fp2 = compute_pipeline_fingerprint(p2, _simple_target_schema(), entrypoint="transform")
        assert fp1 == fp2

        altered_target = _simple_target_schema()
        altered_target[2]["field_type"] = "integer"
        fp3 = compute_pipeline_fingerprint(p1, altered_target, entrypoint="transform")
        assert fp3 != fp1

    def test_cache_hit_reuses_verified_code_with_zero_llm_calls_and_runs_verifier(self) -> None:
        llm = TokenTrackingLLM(
            [
                (_simple_mapping_plan_json(), 120, 45),
                (VALID_TEMPLATE_BODY, 140, 70),
            ]
        )
        runner = MagicMock(spec=DockerSandboxRunner)
        runner.run_batch_in_sandbox.side_effect = [
            SandboxExecutionResult(
                success=True,
                output={
                    "rows": [
                        {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
                        {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
                    ],
                    "flags": [],
                },
                duration_ms=9.0,
                container_id="syncforge-sbx-c1",
            ),
            SandboxExecutionResult(
                success=True,
                output={
                    "rows": [
                        {"id": "000011", "joined": "2024-03-01", "amount": "10.00"},
                        {"id": "000012", "joined": "2024-04-02", "amount": "20.00"},
                        {"id": "000013", "joined": "2024-05-03", "amount": "30.00"},
                    ],
                    "flags": [],
                },
                duration_ms=8.0,
                container_id="syncforge-sbx-c2",
            ),
        ]

        fake_redis = fakeredis.FakeRedis(decode_responses=True)
        cache = VerifiedCodeCache(redis_client=fake_redis)
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
            cache=cache,
            redis_client=fake_redis,
        )

        req1 = ConnectorGenerateRequest(
            tenant_id="tenant-c",
            source_name="src",
            target_name="dst",
            source_schema=_simple_source_schema(),
            target_schema=_simple_target_schema(),
            sample_rows=[
                {"id": "000001", "joined": "2024-01-05", "amount": "12.50"},
                {"id": "000002", "joined": "2024-02-10", "amount": "19.99"},
            ],
        )
        r1 = pipeline.run(req1)
        assert r1.status == "verified"
        assert r1.cache_hit is False
        assert r1.metrics.cache_hit is False
        assert r1.metrics.tokens.total_tokens == 375
        assert len(llm.calls) == 2
        assert len(cache) == 1

        # New customer export with matching schema profile & different row count hits cache!
        req2 = ConnectorGenerateRequest(
            tenant_id="tenant-c",
            source_name="src",
            target_name="dst",
            source_schema=_simple_source_schema(),
            target_schema=_simple_target_schema(),
            sample_rows=[
                {"id": "000011", "joined": "2024-03-01", "amount": "10.00"},
                {"id": "000012", "joined": "2024-04-02", "amount": "20.00"},
                {"id": "000013", "joined": "2024-05-03", "amount": "30.00"},
            ],
        )
        r2 = pipeline.run(req2)
        assert r2.status == "verified"
        assert r2.cache_hit is True
        assert r2.metrics.cache_hit is True
        assert r2.metrics.tokens.total_tokens == 0
        assert r2.generated_code == r1.generated_code
        assert len(llm.calls) == 2  # Zero new LLM calls!
        assert runner.run_batch_in_sandbox.call_count == 2  # Verifier STILL ran on new file!

    def test_cached_code_failing_new_file_heals_cleanly(self) -> None:
        llm = TokenTrackingLLM(
            [
                (_simple_mapping_plan_json(), 100, 40),
                (VALID_TEMPLATE_BODY, 110, 50),
                # Repair script when cached run hits simulated data integrity violation on new batch:
                (VALID_TEMPLATE_BODY, 120, 55),
            ]
        )
        runner = MagicMock(spec=DockerSandboxRunner)
        runner.run_batch_in_sandbox.side_effect = [
            # Run 1 passes
            SandboxExecutionResult(
                success=True,
                output={
                    "rows": [{"id": "000001", "joined": "2024-01-05", "amount": "12.50"}],
                    "flags": [],
                },
                duration_ms=7.0,
                container_id="c1",
            ),
            # Run 2 cache hit fails data integrity (drops date -> None with zero flag)
            SandboxExecutionResult(
                success=True,
                output={
                    "rows": [{"id": "000011", "joined": None, "amount": "10.00"}],
                    "flags": [],
                },
                duration_ms=7.0,
                container_id="c2",
            ),
            # Attempt 2 repair succeeds
            SandboxExecutionResult(
                success=True,
                output={
                    "rows": [{"id": "000011", "joined": "2024-03-01", "amount": "10.00"}],
                    "flags": [],
                },
                duration_ms=7.0,
                container_id="c3",
            ),
        ]
        fake_redis = fakeredis.FakeRedis(decode_responses=True)
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
            redis_client=fake_redis,
        )
        req1 = ConnectorGenerateRequest(
            tenant_id="tenant-h",
            source_name="src",
            target_name="dst",
            source_schema=_simple_source_schema(),
            target_schema=_simple_target_schema(),
            sample_rows=[{"id": "000001", "joined": "2024-01-05", "amount": "12.50"}],
        )
        assert pipeline.run(req1).cache_hit is False

        req2 = ConnectorGenerateRequest(
            tenant_id="tenant-h",
            source_name="src",
            target_name="dst",
            source_schema=_simple_source_schema(),
            target_schema=_simple_target_schema(),
            sample_rows=[{"id": "000011", "joined": "2024-03-01", "amount": "10.00"}],
        )
        repaired = pipeline.run(req2)
        assert repaired.status == "verified"
        assert repaired.attempts == 2
        assert repaired.cache_hit is False
        assert repaired.metrics.failure_classes_per_attempt == ["data_integrity", "none"]
        assert len(llm.calls) == 3


@pytest.mark.skipif(not _live_docker_ready(), reason="Live syncforge-sandbox:latest image unavailable")
@pytest.mark.skipif(MESSY_TESTSET_DIR is None, reason="messy_testset fixture folder unavailable")
def test_file_06_ndjson_type_drift_passes_live_docker_within_2_attempts_after_preflight_catch() -> None:
    assert MESSY_TESTSET_DIR is not None
    raw_lines = (MESSY_TESTSET_DIR / "06_ndjson_type_drift.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in raw_lines if line.strip()]
    with (MESSY_TESTSET_DIR / "truth" / "base_truth.csv").open("r", encoding="utf-8", newline="") as fh:
        truth_rows = list(csv.DictReader(fh))

    plan_json = SchemaMappingPlan(
        records_path=None,
        mappings=[
            {"target_field": "customer_id", "source_fields": ["customer_id"], "transformation_rule": "restore_id_padding + str", "confidence": 0.99},
            {"target_field": "full_name", "source_fields": ["name"], "transformation_rule": "normalize_text", "confidence": 0.99},
            {"target_field": "email", "source_fields": ["email"], "transformation_rule": "normalize_text lower", "confidence": 0.99},
            {"target_field": "phone", "source_fields": ["phone"], "transformation_rule": "normalize_phone", "confidence": 0.99},
            {"target_field": "signup_date", "source_fields": ["signup_date"], "transformation_rule": "parse_dates ISO", "confidence": 0.99},
            {"target_field": "plan", "source_fields": ["plan"], "transformation_rule": "normalize_text title", "confidence": 0.99},
            {"target_field": "mrr", "source_fields": ["mrr"], "transformation_rule": "parse_money 2dp", "confidence": 0.99},
            {"target_field": "active", "source_fields": ["active"], "transformation_rule": "parse_bool", "confidence": 0.99},
            {"target_field": "country", "source_fields": ["country"], "transformation_rule": "normalize_text", "confidence": 0.99},
        ],
        unmapped_source_fields=[],
        notes="File 06 NDJSON type drift plan.",
    ).model_dump_json()

    # Attempt 1 simulates a syntax/indent glitch (caught BEFORE Docker!);
    # Attempt 2 is the clean body-only template script using `h.*`.
    bad_body_attempt1 = """
    cids, f1 = h.restore_id_padding([r.get("customer_id") for r in rows], column="customer_id")
      return {"rows": [], "flags": f1}
"""
    clean_body_attempt2 = """
    cids, f1 = h.restore_id_padding([r.get("customer_id") for r in rows], column="customer_id")
    names, f2 = h.normalize_text([r.get("name") for r in rows], column="full_name")
    emails, f3 = h.normalize_text([r.get("email") for r in rows], column="email")
    phones, f4 = h.normalize_phone([r.get("phone") for r in rows], column="phone")
    dates, f5 = h.parse_dates([r.get("signup_date") for r in rows], column="signup_date")
    plans, f6 = h.normalize_text([r.get("plan") for r in rows], column="plan")
    mrrs, f7 = h.parse_money([r.get("mrr") for r in rows], quantize_2dp=True, column="mrr")
    actives, f8 = h.parse_bool([r.get("active") for r in rows], column="active")
    countries, f9 = h.normalize_text([r.get("country") for r in rows], column="country")
    out_rows = []
    for i in range(len(rows)):
        out_rows.append(
            {
                "customer_id": str(cids[i]) if cids[i] is not None else None,
                "full_name": names[i],
                "email": emails[i].lower() if emails[i] is not None else None,
                "phone": phones[i],
                "signup_date": dates[i].isoformat() if dates[i] is not None else None,
                "plan": plans[i].title() if plans[i] is not None else None,
                "mrr": str(mrrs[i]) if mrrs[i] is not None else None,
                "active": actives[i],
                "country": countries[i],
            }
        )
    return {"rows": out_rows, "flags": [*f1, *f2, *f3, *f4, *f5, *f6, *f7, *f8, *f9]}
"""

    llm = ScriptedLLM([plan_json, bad_body_attempt1, clean_body_attempt2])
    pipeline = ConnectorSynthesisPipeline(
        sandbox_runner=DockerSandboxRunner(),
        llm=llm,
        settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
    )
    source_keys = list(rows[0].keys())
    source_schema = [{"name": key, "inferred_type": "string"} for key in source_keys]
    resp = pipeline.run(
        ConnectorGenerateRequest(
            tenant_id="tenant-file06",
            source_name="ndjson_type_drift",
            target_name="canonical_customers",
            source_schema=source_schema,
            target_schema=_customer_target_schema(),
            sample_rows=rows,
        )
    )

    assert resp.status == "verified"
    assert resp.attempts == 2
    assert resp.attempt_history[0].stage == "preflight"
    assert resp.metrics.failure_classes_per_attempt == ["indentation_error", "none"]
    assert len(resp.sample_outputs) == len(truth_rows)

    for idx, (got, truth) in enumerate(zip(resp.sample_outputs, truth_rows)):
        for col, expected_raw in truth.items():
            got_val = got[col]
            got_norm = ("true" if got_val else "false") if isinstance(got_val, bool) else str(got_val)
            assert got_norm == expected_raw, f"Row {idx} col {col}: {got_norm!r} != {expected_raw!r}"
