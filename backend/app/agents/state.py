"""LangGraph workflow state and strict Pydantic API contracts for Day 2."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.security.sanitizer import FieldType, _reject_unsafe_chars


class SourceFieldSpec(BaseModel):
    """Customer source schema column descriptor."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=64)
    inferred_type: str = Field(default="string", min_length=1, max_length=32)
    sample_values: list[Any] = Field(default_factory=list, max_length=10)
    description: str = Field(default="", max_length=256)


class TargetFieldSpec(BaseModel):
    """B2B SaaS target schema field specification."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=64)
    field_type: FieldType
    required: bool = False
    primary_key: bool = False
    description: str = Field(default="", max_length=256)


class FieldMappingDecision(BaseModel):
    """Individual target field mapping produced by the schema-mapper agent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    target_field: str = Field(min_length=1, max_length=64)
    source_fields: list[str] = Field(default_factory=list, max_length=32)
    transformation_rule: str = Field(min_length=1, max_length=512)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    strategy: Literal["direct", "coalesce", "combine", "select"] | None = Field(default=None)
    select_by: str | None = Field(default=None, max_length=64)

    @field_validator("source_fields", mode="before")
    @classmethod
    def _validate_source_fields(cls, v: Any) -> list[str]:
        if v is None:
            return []
        if not isinstance(v, list):
            raise ValueError("source_fields must be a list of source column or path strings.")
        cleaned: list[str] = []
        for idx, item in enumerate(v):
            if type(item) is not str or not item.strip():
                raise ValueError(f"source_fields[{idx}] must be a non-empty string.")
            if len(item) > 256:
                raise ValueError(f"source_fields[{idx}] exceeds max path length of 256.")
            _reject_unsafe_chars(
                item,
                field_name=f"source_fields[{idx}]",
                allow_whitespace=True,
                allow_newlines=False,
            )
            cleaned.append(item.strip())
        return cleaned


class SchemaMappingPlan(BaseModel):
    """Structured mapping specification generated before Python code synthesis."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mappings: list[FieldMappingDecision] = Field(min_length=1, max_length=200)
    unmapped_source_fields: list[str] = Field(default_factory=list, max_length=200)
    records_path: str | None = Field(default=None, max_length=256)
    notes: str = Field(default="", max_length=1000)

    @field_validator("records_path", mode="before")
    @classmethod
    def _validate_records_path(cls, v: Any) -> str | None:
        if v is None:
            return None
        if type(v) is not str:
            raise ValueError("records_path must be a string or null.")
        stripped = v.strip()
        if not stripped:
            return None
        if len(stripped) > 256:
            raise ValueError("records_path exceeds max length of 256.")
        _reject_unsafe_chars(stripped, field_name="records_path", allow_whitespace=False, allow_newlines=False)
        return stripped


class CodeSynthesisPayload(BaseModel):
    """Structured JSON output payload returned by code synthesis LLM calls."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    body: str = Field(min_length=1, max_length=32_768)


# Lightweight JSON Schemas for Gemini constrained decoding without grammar-state explosion bounds.
# Pydantic models above enforce all string lengths, array sizes, and numeric ranges post-parse.
MAPPING_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "records_path": {"type": ["string", "null"]},
        "mappings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "target_field": {"type": "string"},
                    "source_fields": {"type": "array", "items": {"type": "string"}},
                    "transformation_rule": {"type": "string"},
                    "confidence": {"type": "number"},
                    "strategy": {
                        "type": ["string", "null"],
                        "enum": ["direct", "coalesce", "combine", "select", None],
                    },
                    "select_by": {"type": ["string", "null"]},
                },
                "required": [
                    "target_field",
                    "source_fields",
                    "transformation_rule",
                    "confidence",
                    "strategy",
                    "select_by",
                ],
            },
        },
        "unmapped_source_fields": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "string"},
    },
    "required": ["records_path", "mappings", "unmapped_source_fields", "notes"],
}

CODE_SYNTHESIS_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "body": {"type": "string"},
    },
    "required": ["body"],
}


class FlagRecord(BaseModel):
    """Structured per-cell quality or parse flag emitted inside the sandbox (no raw values)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    row_index: int = Field(ge=0)
    column: str = Field(default="", max_length=128)
    reason_code: str = Field(min_length=1, max_length=64)


class DroppedRowRecord(BaseModel):
    """Audited dropped input row emitted inside the sandbox (row index + reason code)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    row_index: int = Field(ge=0)
    reason_code: Literal[
        "PREAMBLE",
        "REPEATED_HEADER",
        "FOOTER_TOTAL",
        "BLANK",
        "DUPLICATE_KEY",
    ]


VerificationStage = Literal[
    "llm_output",
    "preflight",
    "ast_guard",
    "sandbox_timeout",
    "sandbox_execution",
    "output_contract",
    "data_integrity",
    "passed",
]


class ASTErrorDetail(BaseModel):
    """Machine-readable static AST error payload containing zero raw customer data."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str = Field(min_length=1, max_length=64)
    line: int | None = None
    message: str = Field(min_length=1, max_length=256)


class VerificationAttemptRecord(BaseModel):
    """Telemetry for a single synthesis and sandbox verification iteration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attempt: int = Field(ge=1)
    stage: VerificationStage
    passed: bool
    failure_class: str | None = None
    error_summary: str | None = None
    error_detail: ASTErrorDetail | None = None
    duration_ms: float | None = None


class TokenUsageMetrics(BaseModel):
    """Aggregated token usage across LLM calls in a synthesis run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)


class RunMetrics(BaseModel):
    """Per-run execution telemetry for mapping, synthesis, and verification."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attempts: int = Field(default=0, ge=0)
    failure_classes_per_attempt: list[str] = Field(default_factory=list)
    tokens: TokenUsageMetrics = Field(default_factory=TokenUsageMetrics)
    latency_ms: float = Field(default=0.0, ge=0.0)
    cache_hit: bool = False


class ConnectorGenerateRequest(BaseModel):
    """API request payload for autonomous schema mapping and script synthesis."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str = Field(min_length=3, max_length=64)
    source_name: str = Field(min_length=3, max_length=64)
    target_name: str = Field(min_length=3, max_length=64)
    source_schema: list[SourceFieldSpec] = Field(min_length=1, max_length=200)
    target_schema: list[TargetFieldSpec] = Field(min_length=1, max_length=200)
    sample_rows: list[dict[str, Any]] = Field(min_length=1, max_length=200)
    entrypoint: str = Field(default="transform", min_length=1, max_length=64)


class ConnectorGenerateResponse(BaseModel):
    """API response containing verified transformation code and execution telemetry."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["verified", "verified_with_flags", "failed"]
    tenant_id: str
    source_name: str
    target_name: str
    entrypoint: str
    attempts: int = Field(ge=0)
    mapping_plan: SchemaMappingPlan | None = None
    generated_code: str = ""
    sample_outputs: list[dict[str, Any]] = Field(default_factory=list)
    summary_rows: list[dict[str, Any]] = Field(default_factory=list)
    flags: list[FlagRecord] = Field(default_factory=list)
    dropped_rows: list[DroppedRowRecord] = Field(default_factory=list)
    flagged_fraction: dict[str, float] = Field(default_factory=dict)
    attempt_history: list[VerificationAttemptRecord] = Field(default_factory=list)
    schema_fingerprint: str | None = None
    connector_token: str | None = None
    cache_hit: bool = False
    metrics: RunMetrics = Field(default_factory=RunMetrics)
    error: str | None = None


class ConnectorSynthesisState(TypedDict, total=False):
    """Mutable state carried across LangGraph nodes."""

    # Sanitized inputs
    tenant_id: str
    source_name: str
    target_name: str
    entrypoint: str
    source_schema: list[dict[str, Any]]
    source_schema_metadata: list[dict[str, Any]]
    target_schema: list[dict[str, Any]]
    sample_rows: list[dict[str, Any]]
    structural_profile: dict[str, Any]
    code_fingerprint: str
    cache_hit: bool
    used_template_mode: bool
    token_usage: dict[str, int]
    max_attempts: int

    # Pipeline outputs & control flags
    attempt: int
    mapping_plan: dict[str, Any] | None
    generated_code: str
    verification_passed: bool
    verification_status: str
    fatal_infra_error: str | None
    llm_output_error: str | None
    sanitization_error: dict[str, str] | None
    last_error_stage: str | None
    last_error: str | None
    sample_outputs: list[dict[str, Any]]
    summary_rows: list[dict[str, Any]]
    flags: list[dict[str, Any]]
    dropped_rows: list[dict[str, Any]]
    flagged_fraction: dict[str, float]
    attempt_history: list[dict[str, Any]]
