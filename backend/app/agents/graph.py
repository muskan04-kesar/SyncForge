"""LangGraph state machine for autonomous schema mapping, synthesis, and self-healing."""

from __future__ import annotations

import ast
import json
import time
from typing import Any, Literal

from langgraph.graph import END, START, StateGraph

from app.agents.cache import VerifiedCodeCache, compute_pipeline_fingerprint
from app.agents.prompts import (
    assemble_template_code,
    build_code_synthesis_messages,
    build_mapping_messages,
    extract_json_object,
    extract_structural_profile,
    message_content_to_text,
    strip_raw_source_samples,
)
from app.agents.state import (
    ConnectorGenerateRequest,
    ConnectorGenerateResponse,
    ConnectorSynthesisState,
    DroppedRowRecord,
    FlagRecord,
    RunMetrics,
    SchemaMappingPlan,
    TokenUsageMetrics,
    VerificationAttemptRecord,
)
from app.agents.verifier import verify_data_integrity
from app.config import Settings, get_settings
from app.observability import emit_telemetry_event
from app.redis_store import GlobalSpendGuard, create_redis_client
from app.sandbox.docker_runner import (
    DockerSandboxRunner,
    SandboxBusyError,
    SandboxExecutionError,
    SandboxTimeoutError,
    SandboxUnavailableError,
)
from app.sandbox.remote_client import RemoteSandboxClient
from app.security.ast_guard import (
    SANDBOX_HELPER_FUNCTIONS,
    SANDBOX_HELPER_MODULE,
    ASTSecurityError,
    validate_code,
)
from app.security.connector_token import issue_connector_token
from app.security.llm_gateway import (
    PiiLeakError,
    TokenBudgetExceededError,
    ValueCanaryIndex,
    build_value_canary,
    create_gemini_llm,
    extract_token_usage,
    format_safe_sandbox_error,
    invoke_llm_gateway,
)
from app.security.preflight import PreflightError, run_compile_preflight, run_pyflakes_preflight
from app.security.sanitizer import (
    SanitizationError,
    SanitizedFieldDefinition,
    _reject_unsafe_chars,
    sanitize_field_name,
    sanitize_identifier,
    sanitize_payload,
    sanitize_slug,
)


class LLMConfigurationError(RuntimeError):
    """Raised when Gemini credentials are missing or invalid for live synthesis."""


class SynthesisPipelineError(RuntimeError):
    """Raised when the upstream LLM fails to produce a valid structured plan."""


class ConnectorSynthesisPipeline:
    """Fail-closed LangGraph pipeline: Sanitize -> Map -> Code -> Verify/Heal."""

    def __init__(
        self,
        *,
        sandbox_runner: DockerSandboxRunner | RemoteSandboxClient,
        llm: Any = None,
        settings: Settings | None = None,
        cache: VerifiedCodeCache | None = None,
        spend_guard: GlobalSpendGuard | None = None,
        redis_client: Any = None,
    ) -> None:
        self.sandbox_runner = sandbox_runner
        self.settings = settings or get_settings()
        self._llm = llm
        active_redis = redis_client
        if active_redis is None and (cache is None or spend_guard is None):
            if self.settings.redis_url.strip():
                active_redis = create_redis_client(self.settings.redis_url)
        self._redis = active_redis
        self._cache = (
            cache
            if cache is not None
            else VerifiedCodeCache(
                redis_client=active_redis,
                max_entries=self.settings.cache_max_entries,
                ttl_seconds=self.settings.cache_ttl_seconds,
                schema_version=self.settings.cache_schema_version,
            )
        )
        has_redis_backing = active_redis is not None or bool(self.settings.redis_url.strip())
        self._spend_guard = (
            spend_guard
            if spend_guard is not None
            else GlobalSpendGuard(
                settings=self.settings,
                redis_client=active_redis,
                fail_closed=self.settings.redis_fail_closed if has_redis_backing else False,
            )
        )
        self._graph = self._compile_graph()

    @property
    def cache(self) -> VerifiedCodeCache:
        """Expose the pipeline's verified connector fingerprint cache."""
        return self._cache

    @property
    def spend_guard(self) -> GlobalSpendGuard:
        """Expose the pipeline's global budget and spend tracking guard."""
        return self._spend_guard

    def _get_llm(self) -> Any:
        if self._llm is not None:
            return self._llm
        if self.settings.llm_mode == "deterministic":
            self._llm = create_gemini_llm(self.settings)
            return self._llm
        if not self.settings.has_valid_gemini_api_key():
            raise LLMConfigurationError(
                "GEMINI_API_KEY is missing or still set to placeholder 'your_key_here'."
            )
        self._llm = create_gemini_llm(self.settings)
        return self._llm

    @staticmethod
    def _build_state_canary(state: ConnectorSynthesisState) -> tuple[ValueCanaryIndex, list[str]]:
        header_names = [
            str(f.get("name", ""))
            for f in state.get("source_schema_metadata", [])
            if f.get("name")
        ]
        canary = build_value_canary(
            state.get("sample_rows", []),
            header_names=header_names,
        )
        # Also register any stripped source_schema.sample_values as canaries.
        for src_item in state.get("source_schema", []):
            src_name = str(src_item.get("name", "source_schema"))
            for sv in src_item.get("sample_values", []) or []:
                canary.register_scalar(src_name, sv)
        return canary, header_names

    def _compile_graph(self) -> Any:
        builder = StateGraph(ConnectorSynthesisState)
        builder.add_node("sanitize", self._sanitize_node)
        builder.add_node("map_schema", self._map_schema_node)
        builder.add_node("synthesize_code", self._synthesize_code_node)
        builder.add_node("verify_and_heal", self._verify_and_heal_node)

        builder.add_edge(START, "sanitize")
        builder.add_conditional_edges(
            "sanitize",
            self._route_after_sanitize,
            {
                "map_schema": "map_schema",
                "verify_cached": "verify_and_heal",
                "end": END,
            },
        )
        builder.add_edge("map_schema", "synthesize_code")
        builder.add_edge("synthesize_code", "verify_and_heal")
        builder.add_conditional_edges(
            "verify_and_heal",
            self._route_after_verify,
            {"heal": "synthesize_code", "end": END},
        )
        return builder.compile()

    @staticmethod
    def _route_after_sanitize(
        state: ConnectorSynthesisState,
    ) -> Literal["map_schema", "verify_cached", "end"]:
        if state.get("sanitization_error"):
            return "end"
        if state.get("cache_hit") and state.get("generated_code"):
            return "verify_cached"
        return "map_schema"

    @staticmethod
    def _route_after_verify(state: ConnectorSynthesisState) -> Literal["heal", "end"]:
        if state.get("verification_passed") or state.get("fatal_infra_error"):
            return "end"
        attempt = state.get("attempt", 0)
        max_attempts = min(3, max(1, int(state.get("max_attempts", 3))))
        if attempt < max_attempts:
            return "heal"
        return "end"

    @staticmethod
    def _accumulate_tokens(
        existing: dict[str, int] | None,
        reply: Any,
    ) -> dict[str, int]:
        prev = existing or {}
        delta = extract_token_usage(reply)
        return {
            "prompt_tokens": int(prev.get("prompt_tokens", 0)) + delta["prompt_tokens"],
            "completion_tokens": int(prev.get("completion_tokens", 0)) + delta["completion_tokens"],
            "total_tokens": int(prev.get("total_tokens", 0)) + delta["total_tokens"],
        }

    def _sanitize_node(self, state: ConnectorSynthesisState) -> dict[str, Any]:
        """Layer 1 fail-closed validation of slugs, schemas, entrypoint, and sample rows."""
        try:
            tenant_id = sanitize_slug(state["tenant_id"], field_name="tenant_id")
            source_name = sanitize_slug(state["source_name"], field_name="source_name")
            target_name = sanitize_slug(state["target_name"], field_name="target_name")
            entrypoint = sanitize_identifier(state.get("entrypoint", "transform"), field_name="entrypoint")

            clean_source_schema: list[dict[str, Any]] = []
            seen_source: set[str] = set()
            for raw_src in state["source_schema"]:
                field_name = sanitize_field_name(raw_src.get("name"), field_name="source_schema.name")
                if field_name in seen_source:
                    raise SanitizationError(
                        f"Duplicate source field '{field_name}'.",
                        field="source_schema",
                        reason="duplicate_field",
                    )
                seen_source.add(field_name)

                inferred_type = raw_src.get("inferred_type", "string")
                if type(inferred_type) is not str or not inferred_type.strip():
                    raise SanitizationError(
                        "Source field inferred_type must be a non-empty string.",
                        field=f"source_schema.{field_name}.inferred_type",
                        reason="invalid_type",
                    )
                _reject_unsafe_chars(
                    inferred_type,
                    field_name=f"source_schema.{field_name}.inferred_type",
                    allow_whitespace=False,
                    allow_newlines=False,
                )

                desc = raw_src.get("description", "")
                if type(desc) is not str:
                    raise SanitizationError(
                        "Source field description must be a string.",
                        field=f"source_schema.{field_name}.description",
                        reason="invalid_type",
                    )
                _reject_unsafe_chars(
                    desc,
                    field_name=f"source_schema.{field_name}.description",
                    allow_whitespace=True,
                    allow_newlines=False,
                )

                clean_samples = sanitize_payload({"values": raw_src.get("sample_values", [])})["values"]
                clean_source_schema.append(
                    {
                        "name": field_name,
                        "inferred_type": inferred_type,
                        "sample_values": clean_samples,
                        "description": desc.strip(),
                    }
                )

            clean_target_schema: list[dict[str, Any]] = []
            seen_target: set[str] = set()
            for raw_tgt in state["target_schema"]:
                validated_target = SanitizedFieldDefinition.model_validate(raw_tgt)
                if validated_target.name in seen_target:
                    raise SanitizationError(
                        f"Duplicate target field '{validated_target.name}'.",
                        field="target_schema",
                        reason="duplicate_field",
                    )
                seen_target.add(validated_target.name)
                clean_target_schema.append(validated_target.model_dump())

            clean_rows = [sanitize_payload(row) for row in state["sample_rows"]]
        except SanitizationError as exc:
            return {
                "sanitization_error": {
                    "field": exc.field,
                    "reason": exc.reason,
                    "message": exc.message,
                }
            }
        except Exception as exc:
            return {
                "sanitization_error": {
                    "field": "request",
                    "reason": "schema_validation_failed",
                    "message": str(exc),
                }
            }

        structural_profile = extract_structural_profile(clean_rows)
        source_schema_metadata = strip_raw_source_samples(clean_source_schema)
        code_fingerprint = compute_pipeline_fingerprint(
            structural_profile,
            clean_target_schema,
            entrypoint=entrypoint,
        )
        cached_entry = self._cache.get(code_fingerprint)

        base_state: dict[str, Any] = {
            "tenant_id": tenant_id,
            "source_name": source_name,
            "target_name": target_name,
            "entrypoint": entrypoint,
            "source_schema": clean_source_schema,
            "source_schema_metadata": source_schema_metadata,
            "target_schema": clean_target_schema,
            "sample_rows": clean_rows,
            "structural_profile": structural_profile,
            "code_fingerprint": code_fingerprint,
            "cache_hit": cached_entry is not None,
            "used_template_mode": False,
            "token_usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "sanitization_error": None,
            "attempt": 1 if cached_entry is not None else 0,
            "attempt_history": [],
            "sample_outputs": [],
            "summary_rows": [],
            "flags": [],
            "dropped_rows": [],
            "flagged_fraction": {},
            "verification_passed": False,
            "verification_status": "failed",
            "fatal_infra_error": None,
        }
        if cached_entry is not None:
            base_state["mapping_plan"] = json.loads(json.dumps(cached_entry.mapping_plan))
            base_state["generated_code"] = cached_entry.generated_code
        return base_state

    def _invoke_with_budget_and_tokens(
        self,
        *,
        llm: Any,
        state: ConnectorSynthesisState,
        messages: list[Any],
        canary_index: ValueCanaryIndex,
        header_names: list[str],
    ) -> tuple[Any, dict[str, int]]:
        """Enforce global spend cap, per-request/per-run token caps, and record LLM cost."""
        self._spend_guard.assert_within_budget()
        used_so_far = int((state.get("token_usage") or {}).get("total_tokens", 0))
        if used_so_far >= self.settings.max_tokens_per_run:
            raise TokenBudgetExceededError(
                scope="run",
                limit=self.settings.max_tokens_per_run,
                observed=used_so_far,
            )

        def _on_response(reply: Any) -> None:
            delta = extract_token_usage(reply)
            self._spend_guard.record_spend(
                prompt_tokens=delta["prompt_tokens"],
                completion_tokens=delta["completion_tokens"],
                total_tokens=delta["total_tokens"],
                model_name=self.settings.gemini_model,
                tenant_id=state.get("tenant_id"),
            )

        raw_reply = invoke_llm_gateway(
            llm=llm,
            messages=messages,
            canary_index=canary_index,
            header_names=header_names,
            max_tokens_per_request=self.settings.max_tokens_per_request,
            on_response=_on_response,
        )
        updated_tokens = self._accumulate_tokens(state.get("token_usage"), raw_reply)
        if updated_tokens["total_tokens"] > self.settings.max_tokens_per_run:
            raise TokenBudgetExceededError(
                scope="run",
                limit=self.settings.max_tokens_per_run,
                observed=updated_tokens["total_tokens"],
            )
        return raw_reply, updated_tokens

    def _map_schema_node(self, state: ConnectorSynthesisState) -> dict[str, Any]:
        """Generate a validated SchemaMappingPlan from sanitized metadata (no raw values)."""
        llm = self._get_llm()
        messages = build_mapping_messages(
            source_name=state["source_name"],
            target_name=state["target_name"],
            source_schema=state["source_schema_metadata"],
            target_schema=state["target_schema"],
            structural_profile=state["structural_profile"],
        )
        canary_index, header_names = self._build_state_canary(state)
        raw_reply, updated_tokens = self._invoke_with_budget_and_tokens(
            llm=llm,
            state=state,
            messages=messages,
            canary_index=canary_index,
            header_names=header_names,
        )
        reply_text = message_content_to_text(getattr(raw_reply, "content", raw_reply))
        json_text = extract_json_object(reply_text)

        try:
            plan = SchemaMappingPlan.model_validate_json(json_text)
        except Exception as exc:
            raise SynthesisPipelineError(f"Schema-mapper LLM returned invalid plan JSON: {exc}") from exc

        allowed_targets = {f["name"] for f in state["target_schema"]}
        for mapping in plan.mappings:
            if mapping.target_field not in allowed_targets:
                raise SynthesisPipelineError(
                    f"Schema-mapper referenced unknown target field '{mapping.target_field}'."
                )

        return {
            "mapping_plan": plan.model_dump(),
            "token_usage": updated_tokens,
        }

    def _synthesize_code_node(self, state: ConnectorSynthesisState) -> dict[str, Any]:
        """Synthesize or repair the Python transformation function (no raw sample values)."""
        llm = self._get_llm()
        attempt = state.get("attempt", 0) + 1
        messages = build_code_synthesis_messages(
            entrypoint=state["entrypoint"],
            mapping_plan=state.get("mapping_plan") or {},
            source_schema=state["source_schema_metadata"],
            target_schema=state["target_schema"],
            structural_profile=state["structural_profile"],
            attempt=attempt,
            previous_code=state.get("generated_code", ""),
            last_error_stage=state.get("last_error_stage"),
            last_error=state.get("last_error"),
        )
        canary_index, header_names = self._build_state_canary(state)
        raw_reply, updated_tokens = self._invoke_with_budget_and_tokens(
            llm=llm,
            state=state,
            messages=messages,
            canary_index=canary_index,
            header_names=header_names,
        )
        reply_text = message_content_to_text(getattr(raw_reply, "content", raw_reply))
        code, used_template = assemble_template_code(reply_text, entrypoint=state["entrypoint"])
        return {
            "attempt": attempt,
            "generated_code": code,
            "used_template_mode": used_template,
            "cache_hit": False,
            "token_usage": updated_tokens,
        }

    @staticmethod
    def _uses_template_signature(code: str, entrypoint: str) -> bool:
        """Detect whether entrypoint uses the fixed `(rows, h)` template signature."""
        try:
            tree = ast.parse(code, mode="exec")
        except SyntaxError:
            return False
        for stmt in tree.body:
            if isinstance(stmt, ast.FunctionDef) and stmt.name == entrypoint:
                args = [*stmt.args.posonlyargs, *stmt.args.args]
                return len(args) == 2 and args[1].arg == "h"
        return False

    @staticmethod
    def _uses_batch_table_interface(code: str, entrypoint: str) -> bool:
        """Detect whether validated script expects columnar ``rows: list[dict]`` batch execution."""
        try:
            tree = ast.parse(code, mode="exec")
        except SyntaxError:
            return False

        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and (
                node.id == SANDBOX_HELPER_MODULE or node.id in SANDBOX_HELPER_FUNCTIONS
            ):
                return True

        for stmt in tree.body:
            if isinstance(stmt, ast.FunctionDef) and stmt.name == entrypoint:
                args = [*stmt.args.posonlyargs, *stmt.args.args]
                if len(args) >= 2 and args[1].arg == "h":
                    return True
                if args:
                    first_arg = args[0]
                    if first_arg.arg in {"rows", "records", "batch", "table"}:
                        return True
                    if first_arg.annotation is not None:
                        ann_src = ast.unparse(first_arg.annotation).lower()
                        if "list" in ann_src or "sequence" in ann_src:
                            return True
        return False

    def _verify_and_heal_batch(
        self,
        *,
        attempt: int,
        code: str,
        entrypoint: str,
        sample_rows: list[dict[str, Any]],
        target_schema: list[dict[str, Any]],
        mapping_plan: dict[str, Any] | None,
        structural_profile: dict[str, Any] | list[dict[str, Any]],
        required_targets: list[str],
        history: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Verify columnar helper-based batch execution inside one ephemeral container."""
        def _fail_state(
            stage: str,
            err_msg: str,
            *,
            failure_class: str | None = None,
            duration_ms: float | None = None,
            extra: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            history.append(
                VerificationAttemptRecord(
                    attempt=attempt,
                    stage=stage,
                    passed=False,
                    failure_class=failure_class or stage,
                    error_summary=err_msg,
                    duration_ms=duration_ms,
                ).model_dump()
            )
            payload_out: dict[str, Any] = {
                "verification_passed": False,
                "verification_status": "failed",
                "last_error_stage": stage,
                "last_error": err_msg,
                "attempt_history": history,
                "sample_outputs": [],
                "flags": [],
                "dropped_rows": [],
                "flagged_fraction": {},
            }
            if extra:
                payload_out.update(extra)
            return payload_out

        try:
            result = self.sandbox_runner.run_batch_in_sandbox(
                code,
                sample_rows,
                entrypoint=entrypoint,
                timeout_seconds=self.settings.sandbox_timeout_seconds,
            )
        except SandboxBusyError:
            raise
        except SandboxUnavailableError as exc:
            return {
                "verification_passed": False,
                "verification_status": "failed",
                "fatal_infra_error": str(exc),
                "attempt_history": history,
                "sample_outputs": [],
                "flags": [],
                "dropped_rows": [],
                "flagged_fraction": {},
            }
        except SandboxTimeoutError as exc:
            return _fail_state("sandbox_timeout", f"Batch sandbox execution: {exc}")
        except SandboxExecutionError as exc:
            return _fail_state("sandbox_execution", f"Batch sandbox execution: {exc}")

        if not result.success or result.output is None:
            canary_index = build_value_canary(sample_rows)
            err_msg = format_safe_sandbox_error(
                error_type=result.error_type or "RuntimeError",
                raw_error=result.error,
                code=code,
                error_line=result.error_line,
                error_code_line=result.error_code_line,
                canary_index=canary_index,
            )
            return _fail_state(
                "sandbox_execution",
                err_msg,
                failure_class=result.error_type or "sandbox_execution",
                duration_ms=result.duration_ms,
            )

        raw_out_rows = result.output.get("rows")
        if type(raw_out_rows) is not list:
            return _fail_state(
                "output_contract",
                f"Batch entrypoint '{entrypoint}' must return {{'rows': [...], 'flags': [...]}}.",
                duration_ms=result.duration_ms,
            )

        raw_flags = result.output.get("flags", [])
        if type(raw_flags) is not list:
            return _fail_state(
                "output_contract",
                "Batch entrypoint 'flags' must be a list of flag records.",
                duration_ms=result.duration_ms,
            )

        raw_dropped_rows = result.output.get("dropped_rows", [])
        if type(raw_dropped_rows) is not list:
            return _fail_state(
                "output_contract",
                "Batch entrypoint 'dropped_rows' must be a list of {row_index, reason_code} records.",
                duration_ms=result.duration_ms,
            )

        raw_summary_rows = result.output.get("summary_rows", [])
        if type(raw_summary_rows) is not list:
            return _fail_state(
                "output_contract",
                "Batch entrypoint 'summary_rows' must be a list of dicts.",
                duration_ms=result.duration_ms,
            )

        summary_rows: list[dict[str, Any]] = []
        for s_idx, s_row in enumerate(raw_summary_rows):
            if type(s_row) is not dict:
                return _fail_state(
                    "output_contract",
                    f"Batch summary row {s_idx} must be a JSON dict.",
                    duration_ms=result.duration_ms,
                )
            missing_req_s = [field for field in required_targets if field not in s_row]
            if missing_req_s:
                return _fail_state(
                    "output_contract",
                    f"Batch summary row {s_idx} missing required target field(s): {', '.join(missing_req_s)}",
                    duration_ms=result.duration_ms,
                )
            summary_rows.append(s_row)

        validated_flags: list[dict[str, Any]] = []
        try:
            for item in raw_flags:
                validated_flags.append(FlagRecord.model_validate(item).model_dump())
        except Exception as exc:
            canary_index = build_value_canary(sample_rows)
            err_msg = format_safe_sandbox_error(
                error_type="InvalidFlagRecord",
                raw_error=str(exc),
                code=code,
                canary_index=canary_index,
            )
            return _fail_state("output_contract", err_msg, duration_ms=result.duration_ms)

        outputs: list[dict[str, Any]] = []
        for idx, out_row in enumerate(raw_out_rows):
            if type(out_row) is not dict:
                return _fail_state(
                    "output_contract",
                    f"Batch output row {idx} must be a JSON dict.",
                    duration_ms=result.duration_ms,
                )
            missing_required = [field for field in required_targets if field not in out_row]
            if missing_required:
                return _fail_state(
                    "output_contract",
                    f"Batch output row {idx} missing required target field(s): {', '.join(missing_required)}",
                    duration_ms=result.duration_ms,
                )
            outputs.append(out_row)

        integrity = verify_data_integrity(
            input_rows=sample_rows,
            output_rows=outputs,
            flags=validated_flags,
            dropped_rows=raw_dropped_rows,
            target_schema=target_schema,
            mapping_plan=mapping_plan,
            structural_profile=structural_profile,
            summary_rows=summary_rows,
        )
        if not integrity.passed:
            return _fail_state(
                "data_integrity",
                integrity.feedback_summary or "Data-integrity invariant violation.",
                failure_class="data_integrity",
                duration_ms=result.duration_ms,
                extra={
                    "flags": integrity.flags,
                    "dropped_rows": integrity.dropped_rows,
                    "flagged_fraction": integrity.flagged_fraction,
                    "summary_rows": [],
                },
            )

        history.append(
            VerificationAttemptRecord(
                attempt=attempt,
                stage="passed",
                passed=True,
                failure_class=None,
                duration_ms=result.duration_ms,
            ).model_dump()
        )
        return {
            "verification_passed": True,
            "verification_status": integrity.status,
            "last_error_stage": None,
            "last_error": None,
            "attempt_history": history,
            "sample_outputs": outputs,
            "summary_rows": summary_rows,
            "flags": integrity.flags,
            "dropped_rows": integrity.dropped_rows,
            "flagged_fraction": integrity.flagged_fraction,
        }

    def _store_cache_if_verified(
        self,
        state: ConnectorSynthesisState,
        result_state: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist verified code + mapping plan into the fingerprint cache when verification passes."""
        if result_state.get("verification_passed"):
            fp = state.get("code_fingerprint")
            plan = state.get("mapping_plan")
            code = state.get("generated_code", "")
            if fp and isinstance(plan, dict) and code:
                self._cache.put(
                    fingerprint=fp,
                    mapping_plan=plan,
                    generated_code=code,
                )
        return result_state

    def _verify_and_heal_node(self, state: ConnectorSynthesisState) -> dict[str, Any]:
        """Verify synthesized code through preflight, ast_guard, live Docker sandbox, and invariants."""
        attempt = state["attempt"]
        code = state.get("generated_code", "")
        entrypoint = state["entrypoint"]
        history = list(state.get("attempt_history", []))
        required_targets = [
            f["name"] for f in state["target_schema"] if f.get("required", False)
        ]

        def _preflight_fail(err_detail: dict[str, Any], *, stage: str) -> dict[str, Any]:
            err_msg = json.dumps(err_detail, ensure_ascii=True)
            history.append(
                VerificationAttemptRecord(
                    attempt=attempt,
                    stage=stage,
                    passed=False,
                    failure_class=str(err_detail.get("code") or stage),
                    error_summary=err_msg,
                    error_detail=err_detail,
                ).model_dump()
            )
            return {
                "verification_passed": False,
                "verification_status": "failed",
                "last_error_stage": stage,
                "last_error": err_msg,
                "attempt_history": history,
                "sample_outputs": [],
                "flags": [],
                "dropped_rows": [],
                "flagged_fraction": {},
            }

        # Gate 0: Cheap compile() pre-flight (catches SyntaxError / IndentationError / TabError before Docker)
        try:
            run_compile_preflight(code, entrypoint=entrypoint)
        except PreflightError as exc:
            return _preflight_fail(exc.to_dict(), stage="preflight")

        # Gate 1: Static AST Security Verification (preserves `stage="ast_guard"` for security violations)
        try:
            validate_code(code, entrypoint=entrypoint)
        except (ASTSecurityError, SanitizationError) as exc:
            if isinstance(exc, ASTSecurityError):
                err_detail = exc.to_dict()
            else:
                err_detail = {"code": exc.reason, "line": None, "message": exc.message}
            return _preflight_fail(err_detail, stage="ast_guard")

        # Gate 1b: Pyflakes-style static pre-flight (catches template imports, missing_return, unbound_local, invalid h.*)
        template_mode = bool(state.get("used_template_mode")) or self._uses_template_signature(
            code, entrypoint
        )
        try:
            run_pyflakes_preflight(code, entrypoint=entrypoint, template_mode=template_mode)
        except PreflightError as exc:
            return _preflight_fail(exc.to_dict(), stage="preflight")

        # Columnar / sandbox_helpers mode runs all rows together in a single sandbox container.
        if self._uses_batch_table_interface(code, entrypoint):
            return self._store_cache_if_verified(
                state,
                self._verify_and_heal_batch(
                    attempt=attempt,
                    code=code,
                    entrypoint=entrypoint,
                    sample_rows=state["sample_rows"],
                    target_schema=state["target_schema"],
                    mapping_plan=state.get("mapping_plan"),
                    structural_profile=state.get("structural_profile", {}),
                    required_targets=required_targets,
                    history=history,
                ),
            )

        # Gate 2: Live Ephemeral Docker Sandbox Execution across every sample row
        outputs: list[dict[str, Any]] = []
        total_duration_ms = 0.0

        for idx, row in enumerate(state["sample_rows"]):
            try:
                result = self.sandbox_runner.run_in_sandbox(
                    code,
                    row,
                    entrypoint=entrypoint,
                    timeout_seconds=self.settings.sandbox_timeout_seconds,
                )
            except SandboxBusyError:
                raise
            except SandboxUnavailableError as exc:
                return {
                    "verification_passed": False,
                    "fatal_infra_error": str(exc),
                    "attempt_history": history,
                    "sample_outputs": [],
                }
            except SandboxTimeoutError as exc:
                err_msg = f"Sample row {idx}: {exc}"
                history.append(
                    VerificationAttemptRecord(
                        attempt=attempt,
                        stage="sandbox_timeout",
                        passed=False,
                        failure_class="sandbox_timeout",
                        error_summary=err_msg,
                    ).model_dump()
                )
                return {
                    "verification_passed": False,
                    "last_error_stage": "sandbox_timeout",
                    "last_error": err_msg,
                    "attempt_history": history,
                    "sample_outputs": [],
                }
            except SandboxExecutionError as exc:
                err_msg = f"Sample row {idx}: {exc}"
                history.append(
                    VerificationAttemptRecord(
                        attempt=attempt,
                        stage="sandbox_execution",
                        passed=False,
                        failure_class="sandbox_execution",
                        error_summary=err_msg,
                    ).model_dump()
                )
                return {
                    "verification_passed": False,
                    "last_error_stage": "sandbox_execution",
                    "last_error": err_msg,
                    "attempt_history": history,
                    "sample_outputs": [],
                }

            total_duration_ms += result.duration_ms
            if not result.success or result.output is None:
                canary_index = build_value_canary(state["sample_rows"])
                err_msg = format_safe_sandbox_error(
                    error_type=result.error_type or "RuntimeError",
                    raw_error=result.error,
                    code=code,
                    error_line=result.error_line,
                    error_code_line=result.error_code_line,
                    canary_index=canary_index,
                )
                history.append(
                    VerificationAttemptRecord(
                        attempt=attempt,
                        stage="sandbox_execution",
                        passed=False,
                        failure_class=result.error_type or "sandbox_execution",
                        error_summary=err_msg,
                        duration_ms=round(total_duration_ms, 2),
                    ).model_dump()
                )
                return {
                    "verification_passed": False,
                    "last_error_stage": "sandbox_execution",
                    "last_error": err_msg,
                    "attempt_history": history,
                    "sample_outputs": [],
                }

            missing_required = [field for field in required_targets if field not in result.output]
            if missing_required:
                err_msg = (
                    f"Sample row {idx} output missing required target field(s): "
                    f"{', '.join(missing_required)}"
                )
                history.append(
                    VerificationAttemptRecord(
                        attempt=attempt,
                        stage="output_contract",
                        passed=False,
                        failure_class="output_contract",
                        error_summary=err_msg,
                        duration_ms=round(total_duration_ms, 2),
                    ).model_dump()
                )
                return {
                    "verification_passed": False,
                    "last_error_stage": "output_contract",
                    "last_error": err_msg,
                    "attempt_history": history,
                    "sample_outputs": [],
                }

            outputs.append(result.output)

        integrity = verify_data_integrity(
            input_rows=state["sample_rows"],
            output_rows=outputs,
            flags=[],
            dropped_rows=[],
            target_schema=state["target_schema"],
            mapping_plan=state.get("mapping_plan"),
            structural_profile=state.get("structural_profile", {}),
        )
        if not integrity.passed:
            err_msg = integrity.feedback_summary or "Data-integrity invariant violation."
            history.append(
                VerificationAttemptRecord(
                    attempt=attempt,
                    stage="data_integrity",
                    passed=False,
                    failure_class="data_integrity",
                    error_summary=err_msg,
                    duration_ms=round(total_duration_ms, 2),
                ).model_dump()
            )
            return {
                "verification_passed": False,
                "verification_status": "failed",
                "last_error_stage": "data_integrity",
                "last_error": err_msg,
                "attempt_history": history,
                "sample_outputs": [],
                "flags": integrity.flags,
                "dropped_rows": integrity.dropped_rows,
                "flagged_fraction": integrity.flagged_fraction,
            }

        history.append(
            VerificationAttemptRecord(
                attempt=attempt,
                stage="passed",
                passed=True,
                failure_class=None,
                duration_ms=round(total_duration_ms, 2),
            ).model_dump()
        )
        return self._store_cache_if_verified(
            state,
            {
                "verification_passed": True,
                "verification_status": integrity.status,
                "last_error_stage": None,
                "last_error": None,
                "attempt_history": history,
                "sample_outputs": outputs,
                "flags": integrity.flags,
                "dropped_rows": integrity.dropped_rows,
                "flagged_fraction": integrity.flagged_fraction,
            },
        )

    def run(self, request: ConnectorGenerateRequest) -> ConnectorGenerateResponse:
        """Execute the full LangGraph pipeline and return a typed API response."""
        started_at = time.perf_counter()
        self._spend_guard.assert_within_budget()
        max_attempts = min(3, max(1, int(self.settings.max_synthesis_retries)))
        initial_state: ConnectorSynthesisState = {
            "tenant_id": request.tenant_id,
            "source_name": request.source_name,
            "target_name": request.target_name,
            "entrypoint": request.entrypoint,
            "source_schema": [item.model_dump() for item in request.source_schema],
            "target_schema": [item.model_dump() for item in request.target_schema],
            "sample_rows": request.sample_rows,
            "max_attempts": max_attempts,
        }

        final_state: ConnectorSynthesisState = self._graph.invoke(initial_state)

        san_err = final_state.get("sanitization_error")
        if san_err:
            raise SanitizationError(
                san_err["message"],
                field=san_err.get("field", "input"),
                reason=san_err.get("reason", "invalid_input"),
            )

        infra_err = final_state.get("fatal_infra_error")
        if infra_err:
            raise SandboxUnavailableError(infra_err)

        raw_plan = final_state.get("mapping_plan")
        plan = SchemaMappingPlan.model_validate(raw_plan) if raw_plan else None
        history = [
            VerificationAttemptRecord.model_validate(item)
            for item in final_state.get("attempt_history", [])
        ]
        flags = [
            FlagRecord.model_validate(item)
            for item in final_state.get("flags", [])
        ]
        dropped_rows = [
            DroppedRowRecord.model_validate(item)
            for item in final_state.get("dropped_rows", [])
        ]
        passed = bool(final_state.get("verification_passed", False))
        resp_status = final_state.get("verification_status")
        if resp_status not in ("verified", "verified_with_flags", "failed"):
            resp_status = ("verified_with_flags" if flags else "verified") if passed else "failed"

        elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 2)
        raw_tokens = final_state.get("token_usage") or {}
        cache_hit = bool(final_state.get("cache_hit", False))
        attempts_count = int(final_state.get("attempt", 0))
        failure_classes = [
            ("none" if rec.passed else (rec.failure_class or rec.stage))
            for rec in history
        ]
        prompt_toks = int(raw_tokens.get("prompt_tokens", 0))
        completion_toks = int(raw_tokens.get("completion_tokens", 0))
        total_toks = int(raw_tokens.get("total_tokens", 0))
        metrics = RunMetrics(
            attempts=attempts_count,
            failure_classes_per_attempt=failure_classes,
            tokens=TokenUsageMetrics(
                prompt_tokens=prompt_toks,
                completion_tokens=completion_toks,
                total_tokens=total_toks,
            ),
            latency_ms=elapsed_ms,
            cache_hit=cache_hit,
        )

        cache_stats = self._cache.get_stats()
        estimated_run_cost = self._spend_guard.estimate_call_cost_usd(
            prompt_tokens=prompt_toks,
            completion_tokens=completion_toks,
            model_name=self.settings.gemini_model,
        )
        try:
            daily_spend_usd = self._spend_guard.get_daily_spend_usd()
        except Exception:
            daily_spend_usd = estimated_run_cost
        emit_telemetry_event(
            "connector.generate.completed",
            attributes={
                "tenant_id": final_state["tenant_id"],
                "status": resp_status,
                "attempts": attempts_count,
                "cache_hit": cache_hit,
                "cache_hit_rate": cache_stats["hit_rate"],
                "cache_hits_total": cache_stats["hits"],
                "cache_misses_total": cache_stats["misses"],
                "cache_entries": cache_stats["entries"],
                "prompt_tokens": prompt_toks,
                "completion_tokens": completion_toks,
                "total_tokens": total_toks,
                "estimated_run_cost_usd": str(estimated_run_cost),
                "daily_spend_usd": str(daily_spend_usd),
                "daily_spend_cap_usd": str(self.settings.daily_spend_cap_usd),
                "latency_ms": elapsed_ms,
            },
        )

        schema_fingerprint = str(final_state.get("code_fingerprint") or "") or None
        generated_code_out = final_state.get("generated_code", "")
        connector_token: str | None = None
        if (
            passed
            and resp_status in ("verified", "verified_with_flags")
            and generated_code_out
            and schema_fingerprint
            and self.settings.has_valid_connector_token_secret()
            and self.settings.connector_token_secret is not None
        ):
            connector_token = issue_connector_token(
                code=generated_code_out,
                entrypoint=final_state["entrypoint"],
                schema_fingerprint=schema_fingerprint,
                secret=self.settings.connector_token_secret.get_secret_value(),
                ttl_seconds=self.settings.connector_token_ttl_seconds,
            )

        return ConnectorGenerateResponse(
            status=resp_status,
            tenant_id=final_state["tenant_id"],
            source_name=final_state["source_name"],
            target_name=final_state["target_name"],
            entrypoint=final_state["entrypoint"],
            attempts=attempts_count,
            mapping_plan=plan,
            generated_code=generated_code_out,
            sample_outputs=final_state.get("sample_outputs", []),
            summary_rows=final_state.get("summary_rows", []),
            flags=flags,
            dropped_rows=dropped_rows,
            flagged_fraction=dict(final_state.get("flagged_fraction", {})),
            attempt_history=history,
            schema_fingerprint=schema_fingerprint,
            connector_token=connector_token,
            cache_hit=cache_hit,
            metrics=metrics,
            error=None if passed else final_state.get("last_error"),
        )
