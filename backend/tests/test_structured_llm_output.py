"""Tests for Gemini structured JSON output, control-char fallback parsing, LLM_OUTPUT_INVALID retries,
friendly HTTP error responses (never 500), and zero-PII canary safety on retry messages.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any
from unittest.mock import MagicMock

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
for _p in (str(BACKEND_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import fakeredis
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from pydantic import ValidationError
import pytest

from app.agents.graph import ConnectorSynthesisPipeline, LLMOutputInvalidError
from app.agents.prompts import (
    LLMJSONParseError,
    extract_synthesized_body,
    format_structured_validation_error,
    message_content_to_text,
    parse_json_with_control_char_fallback,
    parse_schema_mapping_plan,
    sanitize_json_control_chars,
)
from app.agents.state import (
    CODE_SYNTHESIS_RESPONSE_SCHEMA,
    MAPPING_RESPONSE_SCHEMA,
    ConnectorGenerateRequest,
)
from app.config import Settings
from app.main import create_app, get_sandbox_runner
from app.sandbox.docker_runner import DockerSandboxRunner, SandboxExecutionResult
from app.security.llm_gateway import build_value_canary, invoke_llm_gateway
from tests.test_agent_pipeline import ScriptedLLM, _sample_request_dict, _valid_mapping_plan_json


class _StructuredFakeBoundLLM:
    def __init__(self, parent: StructuredCapableFakeLLM, bind_kwargs: dict[str, Any]) -> None:
        self._parent = parent
        self._bind_kwargs = bind_kwargs

    def invoke(self, messages: Any) -> AIMessage:
        self._parent.bind_calls.append(self._bind_kwargs)
        return self._parent.invoke(messages)


class StructuredCapableFakeLLM(ScriptedLLM):
    """Fake LLM advertising structured-output `.bind(...)` support cleanly."""

    supports_structured_output = True

    def __init__(self, responses: list[Any]) -> None:
        super().__init__(responses)
        self.bind_calls: list[dict[str, Any]] = []

    def bind(self, **kwargs: Any) -> _StructuredFakeBoundLLM:
        return _StructuredFakeBoundLLM(self, kwargs)


class TestSafeJSONFallbackParser:
    def test_unescaped_control_characters_inside_strings_preserve_structure_and_parse(self) -> None:
        # Strict json.loads fails on literal \n, \t, \r, and \x07 inside JSON string literals.
        raw_with_controls = (
            '{\n'
            '  "records_path": null,\n'
            '  "mappings": [\n'
            '    {\n'
            '      "target_field": "account_id",\n'
            '      "source_fields": ["cust_id"],\n'
            '      "transformation_rule": "Strip whitespace\nand tab\there",\n'
            '      "confidence": 0.99,\n'
            '      "strategy": "direct",\n'
            '      "select_by": null\n'
            '    }\n'
            '  ],\n'
            '  "unmapped_source_fields": [],\n'
            '  "notes": "Line 1\r\nLine 2\x07 bell"\n'
            '}'
        )
        with pytest.raises(json.JSONDecodeError):
            json.loads(raw_with_controls)

        sanitized = sanitize_json_control_chars(raw_with_controls)
        # Outer JSON indentation newlines must stay intact (structure NOT collapsed).
        assert '{\n  "records_path": null,' in sanitized

        plan = parse_schema_mapping_plan(raw_with_controls)
        assert plan.mappings[0].target_field == "account_id"
        assert "Strip whitespace\nand tab\there" == plan.mappings[0].transformation_rule
        assert "bell" in plan.notes

    def test_fenced_json_and_extra_prose_with_stray_braces_extract_cleanly(self) -> None:
        fenced = (
            "Sure! Here is the structured mapping plan {preliminary_note}:\n\n"
            "```json\n"
            '{\n  "records_path": null,\n  "mappings": [\n    {\n'
            '      "target_field": "account_id",\n      "source_fields": ["cust_id"],\n'
            '      "transformation_rule": "direct\nmultiline rule",\n      "confidence": 0.9,\n'
            '      "strategy": "direct",\n      "select_by": null\n    }\n  ],\n'
            '  "unmapped_source_fields": [],\n  "notes": "ok"\n}\n'
            "```\n"
            "Let me know if you want changes {done}."
        )
        plan = parse_schema_mapping_plan(fenced)
        assert plan.mappings[0].target_field == "account_id"
        assert plan.notes == "ok"

        prose_only = (
            "Note {unrelated_braces} before payload: "
            + _valid_mapping_plan_json()
            + " trailing prose {also_ignored}."
        )
        plan2 = parse_schema_mapping_plan(prose_only)
        assert len(plan2.mappings) == 4

        synth_fenced = 'Here is code:\n```json\n{"body": "    return {\'rows\': rows, \'flags\': []}"}\n```'
        assert "return {'rows': rows, 'flags': []}" in extract_synthesized_body(
            synth_fenced, require_structured_json=True
        )

    @pytest.mark.parametrize(
        "bad_payload",
        [
            '{"records_path": null, "mappings": [{"target_field": "account_id"',
            '```json\n{"records_path": null, "mappings": [',
            "Here is prose with no JSON object at all.",
            '["not", "a", "json", "object"]',
        ],
    )
    def test_truncated_or_missing_json_raises_structured_zero_value_parse_error(self, bad_payload: str) -> None:
        with pytest.raises(LLMJSONParseError) as exc_info:
            parse_json_with_control_char_fallback(bad_payload)
        formatted = format_structured_validation_error(exc_info.value)
        assert "LLM_OUTPUT_INVALID" in formatted
        assert "path=" in formatted
        assert "error_type=" in formatted
        assert "account_id" not in formatted


class TestStructuredOutputGatewayBinding:
    def test_gateway_binds_response_mime_type_schema_and_lowest_temperature(self) -> None:
        fake_llm = StructuredCapableFakeLLM([_valid_mapping_plan_json()])
        canary = build_value_canary([{"cust_id": "C-101"}], header_names=["cust_id"])

        invoke_llm_gateway(
            llm=fake_llm,
            messages=[{"role": "user", "content": "map fields"}],
            canary_index=canary,
            response_schema=MAPPING_RESPONSE_SCHEMA,
            enforce_lowest_temperature=True,
        )
        assert len(fake_llm.bind_calls) == 1
        assert fake_llm.bind_calls[0]["response_mime_type"] == "application/json"
        assert fake_llm.bind_calls[0]["response_json_schema"] == MAPPING_RESPONSE_SCHEMA
        assert fake_llm.bind_calls[0]["temperature"] == 0.0

    def test_gateway_detects_real_chat_google_generative_ai_and_validates_schemas(self) -> None:
        from langchain_google_genai import ChatGoogleGenerativeAI

        from app.security.llm_gateway import create_gemini_llm, llm_supports_structured_output

        real_llm = create_gemini_llm(
            Settings(_env_file=None, LLM_MODE="gemini", GEMINI_API_KEY="test-offline-gemini-key-placeholder")
        )
        assert isinstance(real_llm, ChatGoogleGenerativeAI)
        assert llm_supports_structured_output(real_llm) is True
        bound = real_llm.bind(
            response_mime_type="application/json",
            response_json_schema=MAPPING_RESPONSE_SCHEMA,
            temperature=0.0,
        )
        params = bound.bound._prepare_params(stop=None, **bound.kwargs)
        assert params.response_mime_type == "application/json"
        assert params.response_json_schema == MAPPING_RESPONSE_SCHEMA

    def test_gateway_falls_back_gracefully_when_model_rejects_json_schema(self) -> None:
        calls: list[dict[str, Any]] = []

        class _BoundFallback:
            def __init__(self, kwargs: dict[str, Any]) -> None:
                self._kwargs = kwargs

            def invoke(self, messages: Any) -> AIMessage:
                calls.append(self._kwargs)
                if "response_json_schema" in self._kwargs:
                    raise RuntimeError("400 INVALID_ARGUMENT: response_json_schema is not supported on this model")
                return AIMessage(content=_valid_mapping_plan_json())

        class _FallbackLLM:
            supports_structured_output = True

            def bind(self, **kwargs: Any) -> _BoundFallback:
                return _BoundFallback(kwargs)

            def invoke(self, messages: Any) -> AIMessage:
                return AIMessage(content=_valid_mapping_plan_json())

        canary = build_value_canary([{"cust_id": "C-101"}], header_names=["cust_id"])
        reply = invoke_llm_gateway(
            llm=_FallbackLLM(),
            messages=[{"role": "user", "content": "map fields"}],
            canary_index=canary,
            response_schema=MAPPING_RESPONSE_SCHEMA,
            enforce_lowest_temperature=True,
        )
        assert len(calls) == 2
        assert "response_json_schema" in calls[0]
        assert calls[1] == {"response_mime_type": "application/json", "temperature": 0.0}
        assert "account_id" in reply.content

    def test_eval_recording_proxy_preserves_structured_output_binding(self) -> None:
        from eval.score import RecordingLLMProxy
        from app.security.llm_gateway import llm_supports_structured_output

        inner = StructuredCapableFakeLLM([_valid_mapping_plan_json()])
        proxy = RecordingLLMProxy(inner)
        assert llm_supports_structured_output(proxy) is True

        canary = build_value_canary([{"cust_id": "C-101"}], header_names=["cust_id"])
        invoke_llm_gateway(
            llm=proxy,
            messages=[{"role": "user", "content": "map fields"}],
            canary_index=canary,
            response_schema=MAPPING_RESPONSE_SCHEMA,
            enforce_lowest_temperature=True,
        )
        assert len(inner.bind_calls) == 1
        assert inner.bind_calls[0]["response_mime_type"] == "application/json"
        assert len(proxy.recorded_requests) == 1


class TestRetryRecoveryFriendlyErrorsAndZeroPII:
    @staticmethod
    def _mock_valid_runner() -> MagicMock:
        runner = MagicMock(spec=DockerSandboxRunner)
        runner.run_batch_in_sandbox.return_value = SandboxExecutionResult(
            success=True,
            output={
                "rows": [
                    {
                        "account_id": "C-101",
                        "contact_name": "Ada Lovelace",
                        "amount_cents": 4995,
                        "tags": ["vip", "b2b"],
                    },
                    {
                        "account_id": "C-102",
                        "contact_name": "Grace Hopper",
                        "amount_cents": 12000,
                        "tags": ["enterprise"],
                    },
                ],
                "flags": [],
            },
            duration_ms=9.0,
            container_id="syncforge-sbx-struct",
        )
        return runner

    def test_retry_loop_recovers_from_truncated_mapping_and_invalid_synthesis_json(self) -> None:
        valid_body = (
            "    out = []\n"
            "    for r in rows:\n"
            "        out.append({\n"
            "            'account_id': str(r.get('cust_id') or ''),\n"
            "            'contact_name': 'name',\n"
            "            'amount_cents': 4995,\n"
            "            'tags': ['vip'],\n"
            "        })\n"
            "    return {'rows': out, 'flags': []}"
        )
        # Control characters inside the JSON body string + fenced JSON + extra prose
        mapping_with_controls = (
            "Here is the mapping plan:\n```json\n"
            + _valid_mapping_plan_json().replace(
                "Direct deterministic mapping.",
                "Direct mapping\nwith literal control\tchars.",
            )
            + "\n```"
        )
        synth_json_with_controls = '{"body": "' + valid_body.replace('"', '\\"') + '"}'

        llm = StructuredCapableFakeLLM(
            [
                # Map attempt 1: truncated JSON -> LLM_OUTPUT_INVALID
                '{"records_path": null, "mappings": [{"target_field": "account_id"',
                # Map attempt 2: fenced + prose + literal control chars inside JSON string -> recovers
                mapping_with_controls,
                # Synth attempt 1: truncated structured JSON -> LLM_OUTPUT_INVALID (zero Docker spin)
                '{"body": "    rows_out = [',
                # Synth attempt 2: valid structured JSON with unescaped \n inside string -> recovers
                synth_json_with_controls,
            ]
        )
        runner = self._mock_valid_runner()
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
        )
        req = ConnectorGenerateRequest.model_validate(_sample_request_dict())
        res = pipeline.run(req)

        assert res.status == "verified"
        assert res.attempts == 3
        assert res.metrics.failure_classes_per_attempt == [
            "LLM_OUTPUT_INVALID",
            "LLM_OUTPUT_INVALID",
            "none",
        ]
        # Verify both schemas were requested with temperature=0.0
        assert any(c.get("response_json_schema") == MAPPING_RESPONSE_SCHEMA for c in llm.bind_calls)
        assert any(c.get("response_json_schema") == CODE_SYNTHESIS_RESPONSE_SCHEMA for c in llm.bind_calls)
        assert all(c.get("temperature") == 0.0 for c in llm.bind_calls)
        # Verify retry prompts got structured error info without Docker spinning on bad synthesis JSON
        assert "json_decode_error" in llm.calls[1][1].content
        assert "json_decode_error" in llm.calls[3][1].content
        runner.run_batch_in_sandbox.assert_called_once()

    def test_exhausted_llm_output_invalid_returns_friendly_502_never_500(self) -> None:
        # 3 consecutive invalid mapping outputs -> retry budget runs out -> friendly HTTP 502 (never 500)
        bad_llm = StructuredCapableFakeLLM(
            [
                '{"records_path": null, "mappings": [{"target_field": "bad',
                '{"records_path": null, "mappings": [{"target_field": "bad", "source_fields": [], "transformation_rule": "x", "strategy": "not_a_valid_enum"}]}',
                '{"records_path": null, "mappings": [{"target_field": "nonexistent_target", "source_fields": ["cust_id"], "transformation_rule": "x", "confidence": 1.0, "strategy": "direct", "select_by": null}]}',
            ]
        )
        runner = MagicMock(spec=DockerSandboxRunner)
        fake_redis = fakeredis.FakeStrictRedis(decode_responses=True)
        app = create_app(
            settings=Settings(
                _env_file=None,
                MAX_SYNTHESIS_RETRIES=3,
                RATE_LIMIT_MAX_REQUESTS=100,
                FREE_DAILY_GENERATION_LIMIT=100,
            ),
            redis_client=fake_redis,
        )
        app.dependency_overrides[get_sandbox_runner] = lambda: runner

        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=bad_llm,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
            redis_client=fake_redis,
        )
        from app.main import get_synthesis_pipeline

        app.dependency_overrides[get_synthesis_pipeline] = lambda: pipeline
        client = TestClient(app)
        resp = client.post("/api/v1/connectors/generate", json=_sample_request_dict())

        assert resp.status_code == 502
        assert resp.status_code != 500
        detail = resp.json()["detail"]
        assert detail["error_type"] == "LLMOutputInvalid"
        assert detail["failure_class"] == "LLM_OUTPUT_INVALID"
        assert detail["attempts"] == 3
        runner.run_batch_in_sandbox.assert_not_called()

    def test_exhausted_synthesis_json_invalid_also_returns_502_never_500(self) -> None:
        bad_synth_llm = StructuredCapableFakeLLM(
            [
                _valid_mapping_plan_json(),
                '{"wrong_key": "missing body"}',
                '{"body": ""}',
                '{"body": "truncated',
            ]
        )
        runner = MagicMock(spec=DockerSandboxRunner)
        fake_redis = fakeredis.FakeStrictRedis(decode_responses=True)
        app = create_app(
            settings=Settings(
                _env_file=None,
                MAX_SYNTHESIS_RETRIES=3,
                RATE_LIMIT_MAX_REQUESTS=100,
                FREE_DAILY_GENERATION_LIMIT=100,
            ),
            redis_client=fake_redis,
        )
        app.dependency_overrides[get_sandbox_runner] = lambda: runner
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=bad_synth_llm,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
            redis_client=fake_redis,
        )
        from app.main import get_synthesis_pipeline

        app.dependency_overrides[get_synthesis_pipeline] = lambda: pipeline
        client = TestClient(app)
        resp = client.post("/api/v1/connectors/generate", json=_sample_request_dict())

        assert resp.status_code == 502
        assert resp.status_code != 500
        assert resp.json()["detail"]["failure_class"] == "LLM_OUTPUT_INVALID"
        runner.run_batch_in_sandbox.assert_not_called()

    def test_canary_zero_raw_values_leak_into_llm_retry_messages_even_when_poisoned(self) -> None:
        sensitive_values = [
            "Muskan Kesarwani",
            "secret@acme.com",
            "18 Mar 2022",
            "+915018159083",
            "2345 6789 0123",
        ]
        # Poisoned LLM failure attempts echo sensitive customer strings back inside broken JSON / unknown fields.
        poisoned_mapping_fail_1 = (
            '{"records_path": "Muskan Kesarwani", "mappings": [{"target_field": "Muskan Kesarwani", '
            '"source_fields": ["full_name"], "transformation_rule": "secret@acme.com", '
            '"confidence": 0.9, "strategy": "bad_enum", "select_by": null}]}'
        )
        poisoned_mapping_fail_2 = (
            '{"records_path": null, "mappings": [{"target_field": "secret@acme.com", '
            '"source_fields": ["email"], "transformation_rule": "+915018159083", '
            '"confidence": 0.9, "strategy": "direct", "select_by": null}]}'
        )
        valid_body = (
            "    out = []\n"
            "    for item in rows:\n"
            "        out.append({'account_id': str(item.get('cust_id') or ''), 'contact_name': 'ok', 'amount_cents': 100, 'tags': ['ok']})\n"
            "    return {'rows': out, 'flags': []}"
        )
        valid_mapping = _valid_mapping_plan_json()

        llm2 = StructuredCapableFakeLLM(
            [
                poisoned_mapping_fail_1,
                valid_mapping,
                '{"body": "truncated',
                json.dumps({"body": valid_body}),
            ]
        )
        runner = MagicMock(spec=DockerSandboxRunner)
        runner.run_batch_in_sandbox.return_value = SandboxExecutionResult(
            success=True,
            output={
                "rows": [
                    {"account_id": "C-101", "contact_name": "ok", "amount_cents": 100, "tags": ["ok"]},
                ],
                "flags": [],
            },
            duration_ms=5.0,
            container_id="syncforge-sbx-canary",
        )

        req_dict = _sample_request_dict(
            sample_rows=[
                {
                    "cust_id": "C-101",
                    "full_name": "Muskan Kesarwani",
                    "email": "secret@acme.com",
                    "signup_date": "18 Mar 2022",
                    "phone": "+915018159083",
                    "aadhaar": "2345 6789 0123",
                    "spend_usd": "49.95",
                    "raw_tags": ["VIP"],
                }
            ]
        )
        pipeline = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm2,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
        )
        res = pipeline.run(ConnectorGenerateRequest.model_validate(req_dict))
        assert res.status == "verified"

        all_outbound_prompts = "\n".join(
            message_content_to_text(getattr(msg, "content", msg))
            for call in llm2.calls
            for msg in call
        )
        for secret in sensitive_values:
            assert secret not in all_outbound_prompts, f"Leaked sensitive value {secret!r} into retry prompt!"
        assert "path=mappings.0.strategy error_type=literal_error" in all_outbound_prompts

        # Also prove invalid target_field names never leak back to LLM retry messages even when LLM echoes PII
        llm_unknown_target = StructuredCapableFakeLLM(
            [
                poisoned_mapping_fail_2,
                valid_mapping,
                json.dumps({"body": valid_body}),
            ]
        )
        pipeline2 = ConnectorSynthesisPipeline(
            sandbox_runner=runner,
            llm=llm_unknown_target,
            settings=Settings(_env_file=None, MAX_SYNTHESIS_RETRIES=3),
        )
        res2 = pipeline2.run(ConnectorGenerateRequest.model_validate(req_dict))
        assert res2.status == "verified"
        outbound2 = "\n".join(
            message_content_to_text(getattr(msg, "content", msg))
            for call in llm_unknown_target.calls
            for msg in call
        )
        for secret in sensitive_values:
            assert secret not in outbound2
        assert "path=mappings.0.target_field error_type=unknown_target_field" in outbound2
