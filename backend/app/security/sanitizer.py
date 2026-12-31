"""Strict identifier, schema, and untrusted JSON payload sanitizer.

This module forms Layer 1 of SyncForge's zero-trust defense-in-depth pipeline.
All identifiers, tenant slugs, schema definitions, and input payloads are
normalized, bounded, and validated fail-closed before AST analysis or sandbox
execution.
"""

from __future__ import annotations

import builtins
import json
import keyword
import math
import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_IDENTIFIER_LENGTH = 64
MAX_SLUG_LENGTH = 64
MAX_DESCRIPTION_LENGTH = 256
MAX_KEY_LENGTH = 128
MAX_PAYLOAD_BYTES = 262_144  # 256 KiB
MAX_PAYLOAD_DEPTH = 16
MAX_PAYLOAD_NODES = 10_000
MAX_CONTAINER_ITEMS = 1_000
MAX_SCHEMA_FIELDS = 200

IDENTIFIER_PATTERN = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")
SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}[a-z0-9]$")

# Bidi override and formatting characters commonly used in Trojan Source attacks.
BIDI_CONTROL_CHARS = frozenset(
    {
        "\u202a",
        "\u202b",
        "\u202c",
        "\u202d",
        "\u202e",
        "\u2066",
        "\u2067",
        "\u2068",
        "\u2069",
        "\u200e",
        "\u200f",
    }
)

ALL_BUILTIN_NAMES = frozenset(dir(builtins))

# Dangerous builtins/globals that must never be used even as customer schema field names.
DANGEROUS_BUILTIN_NAMES = frozenset(
    {
        "__builtins__",
        "__import__",
        "__loader__",
        "__name__",
        "__package__",
        "__spec__",
        "breakpoint",
        "classmethod",
        "compile",
        "delattr",
        "dir",
        "eval",
        "exec",
        "exit",
        "getattr",
        "globals",
        "hasattr",
        "help",
        "input",
        "locals",
        "memoryview",
        "object",
        "open",
        "property",
        "quit",
        "setattr",
        "staticmethod",
        "super",
        "type",
        "vars",
    }
)

# Prototype pollution, Python dunder, and NoSQL operator injection keys.
FORBIDDEN_KEYS = frozenset(
    {
        "__proto__",
        "constructor",
        "prototype",
        "__class__",
        "__dict__",
        "__bases__",
        "__subclasses__",
        "__mro__",
        "__globals__",
        "__builtins__",
        "__import__",
        "__reduce__",
        "__reduce_ex__",
        "__getattribute__",
        "$where",
        "$ne",
        "$gt",
        "$gte",
        "$lt",
        "$lte",
        "$regex",
        "$expr",
        "$function",
        "$accumulator",
    }
)

FieldType = Literal[
    "string",
    "integer",
    "number",
    "boolean",
    "array",
    "object",
    "datetime",
    "decimal",
    "null",
]


class SanitizationError(ValueError):
    """Raised when input data, identifiers, or schemas fail security sanitization."""

    def __init__(self, message: str, *, field: str = "input", reason: str = "invalid_input") -> None:
        super().__init__(message)
        self.message = message
        self.field = field
        self.reason = reason


def _reject_unsafe_chars(
    value: str,
    *,
    field_name: str,
    allow_whitespace: bool = False,
    allow_newlines: bool = False,
) -> None:
    """Validate that a string contains no null bytes, bidi overrides, or unsafe control chars."""
    if "\x00" in value:
        raise SanitizationError(
            f"Null byte detected in '{field_name}'.",
            field=field_name,
            reason="null_byte",
        )

    for ch in value:
        if ch in BIDI_CONTROL_CHARS:
            raise SanitizationError(
                f"Bidirectional control character detected in '{field_name}'.",
                field=field_name,
                reason="bidi_control_char",
            )
        cat = unicodedata.category(ch)
        if cat == "Cs":
            raise SanitizationError(
                f"Surrogate character detected in '{field_name}'.",
                field=field_name,
                reason="surrogate_char",
            )
        if cat == "Cf":
            raise SanitizationError(
                f"Invisible format character detected in '{field_name}'.",
                field=field_name,
                reason="invisible_format_char",
            )
        if cat == "Cc":
            if allow_newlines and ch in ("\n", "\r", "\t"):
                continue
            raise SanitizationError(
                f"Control character detected in '{field_name}'.",
                field=field_name,
                reason="control_char",
            )
        if not allow_whitespace and ch.isspace():
            raise SanitizationError(
                f"Whitespace is not permitted in '{field_name}'.",
                field=field_name,
                reason="whitespace_not_allowed",
            )


def _require_strict_ascii_token(
    value: Any,
    *,
    field_name: str,
    max_length: int,
) -> str:
    """Validate that a token is a non-empty, NFKC-invariant ASCII string."""
    if type(value) is not str:
        raise SanitizationError(
            f"'{field_name}' must be a plain string.",
            field=field_name,
            reason="invalid_type",
        )
    if not value:
        raise SanitizationError(
            f"'{field_name}' must not be empty.",
            field=field_name,
            reason="empty_value",
        )
    if len(value) > max_length:
        raise SanitizationError(
            f"'{field_name}' exceeds maximum length of {max_length}.",
            field=field_name,
            reason="max_length_exceeded",
        )
    _reject_unsafe_chars(value, field_name=field_name, allow_whitespace=False, allow_newlines=False)

    if unicodedata.normalize("NFKC", value) != value:
        raise SanitizationError(
            f"'{field_name}' failed NFKC normalization invariance check.",
            field=field_name,
            reason="homoglyph_or_non_canonical_unicode",
        )
    if not value.isascii():
        raise SanitizationError(
            f"'{field_name}' must contain only ASCII characters.",
            field=field_name,
            reason="non_ascii",
        )
    return value


def _validate_python_identifier_base(
    value: Any,
    *,
    field_name: str,
    block_all_builtins: bool,
) -> str:
    """Shared validation for strict ASCII identifiers and schema field names."""
    token = _require_strict_ascii_token(
        value,
        field_name=field_name,
        max_length=MAX_IDENTIFIER_LENGTH,
    )
    if not IDENTIFIER_PATTERN.fullmatch(token):
        raise SanitizationError(
            f"'{field_name}' must start with [a-zA-Z] and contain only [a-zA-Z0-9_].",
            field=field_name,
            reason="invalid_identifier_format",
        )
    if keyword.iskeyword(token) or keyword.issoftkeyword(token):
        raise SanitizationError(
            f"'{field_name}' cannot be a Python keyword ('{token}').",
            field=field_name,
            reason="reserved_keyword",
        )
    if token in FORBIDDEN_KEYS or token in DANGEROUS_BUILTIN_NAMES:
        raise SanitizationError(
            f"'{field_name}' uses a forbidden or dangerous name ('{token}').",
            field=field_name,
            reason="forbidden_identifier",
        )
    if block_all_builtins and token in ALL_BUILTIN_NAMES:
        raise SanitizationError(
            f"'{field_name}' cannot shadow a Python builtin ('{token}').",
            field=field_name,
            reason="builtin_shadowing",
        )
    return token


def sanitize_identifier(value: Any, *, field_name: str = "identifier") -> str:
    """Validate a strict Python symbol identifier (e.g. entrypoint or variable name).

    Blocks leading underscores, dunders, non-ASCII/NFKC homoglyphs, keywords,
    and all Python builtin names.
    """
    return _validate_python_identifier_base(
        value,
        field_name=field_name,
        block_all_builtins=True,
    )


def sanitize_field_name(value: Any, *, field_name: str = "field_name") -> str:
    """Validate a customer data-schema field name.

    Enforces strict ASCII identifier rules and blocks keywords/dangerous builtins,
    while allowing benign data column names such as ``id`` or ``status``.
    """
    return _validate_python_identifier_base(
        value,
        field_name=field_name,
        block_all_builtins=False,
    )


def sanitize_slug(value: Any, *, field_name: str = "slug") -> str:
    """Validate a safe tenant, connector, or job slug (prevents path traversal)."""
    token = _require_strict_ascii_token(
        value,
        field_name=field_name,
        max_length=MAX_SLUG_LENGTH,
    )
    if ".." in token or "/" in token or "\\" in token:
        raise SanitizationError(
            f"Path traversal sequence detected in '{field_name}'.",
            field=field_name,
            reason="path_traversal",
        )
    if not SLUG_PATTERN.fullmatch(token):
        raise SanitizationError(
            f"'{field_name}' must be 3-64 lowercase alphanumeric chars with internal '-' or '_'.",
            field=field_name,
            reason="invalid_slug_format",
        )
    return token


class SanitizedFieldDefinition(BaseModel):
    """Validated field contract in a source or target customer schema."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    field_type: FieldType
    required: bool = False
    primary_key: bool = False
    description: str = ""

    @field_validator("name", mode="before")
    @classmethod
    def _validate_name(cls, v: Any) -> str:
        return sanitize_field_name(v, field_name="field.name")

    @field_validator("description", mode="before")
    @classmethod
    def _validate_description(cls, v: Any) -> str:
        if v is None:
            return ""
        if type(v) is not str:
            raise SanitizationError(
                "Field description must be a plain string.",
                field="field.description",
                reason="invalid_type",
            )
        if len(v) > MAX_DESCRIPTION_LENGTH:
            raise SanitizationError(
                f"Field description exceeds {MAX_DESCRIPTION_LENGTH} characters.",
                field="field.description",
                reason="max_length_exceeded",
            )
        _reject_unsafe_chars(
            v,
            field_name="field.description",
            allow_whitespace=True,
            allow_newlines=False,
        )
        return v.strip()


class SanitizedMappingSchema(BaseModel):
    """Validated source-to-target schema contract for SyncForge onboarding mappings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    source_name: str
    target_name: str
    source_fields: list[SanitizedFieldDefinition] = Field(min_length=1, max_length=MAX_SCHEMA_FIELDS)
    target_fields: list[SanitizedFieldDefinition] = Field(min_length=1, max_length=MAX_SCHEMA_FIELDS)

    @field_validator("tenant_id", mode="before")
    @classmethod
    def _validate_tenant_id(cls, v: Any) -> str:
        return sanitize_slug(v, field_name="tenant_id")

    @field_validator("source_name", mode="before")
    @classmethod
    def _validate_source_name(cls, v: Any) -> str:
        return sanitize_slug(v, field_name="source_name")

    @field_validator("target_name", mode="before")
    @classmethod
    def _validate_target_name(cls, v: Any) -> str:
        return sanitize_slug(v, field_name="target_name")

    @model_validator(mode="after")
    def _validate_unique_fields(self) -> SanitizedMappingSchema:
        for group_name, fields in (
            ("source_fields", self.source_fields),
            ("target_fields", self.target_fields),
        ):
            seen: set[str] = set()
            for field_def in fields:
                if field_def.name in seen:
                    raise SanitizationError(
                        f"Duplicate field name '{field_def.name}' in '{group_name}'.",
                        field=group_name,
                        reason="duplicate_field",
                    )
                seen.add(field_def.name)
        return self


def _scan_raw_keys_for_forbidden(obj: Any, *, field_path: str = "schema") -> None:
    """Reject prototype pollution or dunder keys prior to Pydantic parsing."""
    if isinstance(obj, dict):
        if len(obj) > MAX_CONTAINER_ITEMS:
            raise SanitizationError(
                f"Container '{field_path}' exceeds maximum item count.",
                field=field_path,
                reason="max_items_exceeded",
            )
        for key, value in obj.items():
            if type(key) is not str:
                raise SanitizationError(
                    f"Non-string key encountered in '{field_path}'.",
                    field=field_path,
                    reason="invalid_key_type",
                )
            if key in FORBIDDEN_KEYS or key.startswith("__") or key.startswith("$"):
                raise SanitizationError(
                    f"Forbidden key '{key}' detected in '{field_path}'.",
                    field=field_path,
                    reason="forbidden_key",
                )
            _scan_raw_keys_for_forbidden(value, field_path=f"{field_path}.{key}")
    elif isinstance(obj, list):
        if len(obj) > MAX_CONTAINER_ITEMS:
            raise SanitizationError(
                f"List '{field_path}' exceeds maximum item count.",
                field=field_path,
                reason="max_items_exceeded",
            )
        for idx, item in enumerate(obj):
            _scan_raw_keys_for_forbidden(item, field_path=f"{field_path}[{idx}]")


def sanitize_schema(raw_schema: Any) -> SanitizedMappingSchema:
    """Validate and freeze an untrusted mapping schema dictionary."""
    if type(raw_schema) is not dict:
        raise SanitizationError(
            "Schema contract must be a JSON object.",
            field="schema",
            reason="invalid_type",
        )
    _scan_raw_keys_for_forbidden(raw_schema, field_path="schema")
    try:
        return SanitizedMappingSchema.model_validate(raw_schema)
    except SanitizationError:
        raise
    except Exception as exc:
        raise SanitizationError(
            f"Schema validation failed: {exc}",
            field="schema",
            reason="schema_validation_failed",
        ) from exc


def _sanitize_payload_key(key: Any, *, path: str) -> str:
    """Validate a JSON object key inside an untrusted payload."""
    if type(key) is not str:
        raise SanitizationError(
            f"Payload key at '{path}' must be a plain string.",
            field=path,
            reason="invalid_key_type",
        )
    if not key:
        raise SanitizationError(
            f"Empty payload key detected at '{path}'.",
            field=path,
            reason="empty_key",
        )
    if len(key) > MAX_KEY_LENGTH:
        raise SanitizationError(
            f"Payload key at '{path}' exceeds {MAX_KEY_LENGTH} characters.",
            field=path,
            reason="max_key_length_exceeded",
        )
    _reject_unsafe_chars(key, field_name=f"{path}.{key}", allow_whitespace=True, allow_newlines=False)
    lower_key = key.lower()
    if key in FORBIDDEN_KEYS or lower_key in FORBIDDEN_KEYS or key.startswith("__") or key.startswith("$"):
        raise SanitizationError(
            f"Forbidden payload key '{key}' at '{path}'.",
            field=f"{path}.{key}",
            reason="forbidden_key",
        )
    return str(key)


def sanitize_payload(
    payload: Any,
    *,
    max_bytes: int = MAX_PAYLOAD_BYTES,
    max_depth: int = MAX_PAYLOAD_DEPTH,
    max_nodes: int = MAX_PAYLOAD_NODES,
) -> dict[str, Any]:
    """Validate and copy an untrusted JSON payload into pure built-in types.

    Guards against deeply nested JSON bombs, non-finite floats (NaN/Infinity),
    oversized inputs, forbidden keys, unsafe control characters, and Python
    primitive subclasses.
    """
    if type(payload) is not dict:
        raise SanitizationError(
            "Input payload must be a plain JSON object (dict).",
            field="payload",
            reason="invalid_type",
        )

    node_count = 0

    def _walk(value: Any, *, depth: int, path: str) -> Any:
        nonlocal node_count
        node_count += 1
        if node_count > max_nodes:
            raise SanitizationError(
                f"Payload exceeds maximum node budget of {max_nodes}.",
                field=path,
                reason="max_nodes_exceeded",
            )
        if depth > max_depth:
            raise SanitizationError(
                f"Payload exceeds maximum nesting depth of {max_depth}.",
                field=path,
                reason="max_depth_exceeded",
            )

        val_type = type(value)
        if val_type is dict:
            if len(value) > MAX_CONTAINER_ITEMS:
                raise SanitizationError(
                    f"Dictionary at '{path}' exceeds {MAX_CONTAINER_ITEMS} entries.",
                    field=path,
                    reason="max_items_exceeded",
                )
            clean_dict: dict[str, Any] = {}
            for k, v in value.items():
                clean_key = _sanitize_payload_key(k, path=path)
                clean_dict[clean_key] = _walk(v, depth=depth + 1, path=f"{path}.{clean_key}")
            return clean_dict

        if val_type is list:
            if len(value) > MAX_CONTAINER_ITEMS:
                raise SanitizationError(
                    f"List at '{path}' exceeds {MAX_CONTAINER_ITEMS} items.",
                    field=path,
                    reason="max_items_exceeded",
                )
            return [
                _walk(item, depth=depth + 1, path=f"{path}[{idx}]")
                for idx, item in enumerate(value)
            ]

        if val_type is str:
            _reject_unsafe_chars(
                value,
                field_name=path,
                allow_whitespace=True,
                allow_newlines=True,
            )
            return str(value)

        if val_type is bool:
            return bool(value)

        if val_type is int:
            return int(value)

        if val_type is float:
            if not math.isfinite(value):
                raise SanitizationError(
                    f"Non-finite float detected at '{path}'.",
                    field=path,
                    reason="non_finite_float",
                )
            return float(value)

        if value is None:
            return None

        raise SanitizationError(
            f"Unsupported payload value type '{val_type.__name__}' at '{path}'.",
            field=path,
            reason="unsupported_value_type",
        )

    sanitized = _walk(payload, depth=1, path="payload")
    try:
        encoded = json.dumps(sanitized, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise SanitizationError(
            f"Payload is not strictly JSON-serializable: {exc}",
            field="payload",
            reason="non_json_serializable",
        ) from exc

    if len(encoded) > max_bytes:
        raise SanitizationError(
            f"Payload serialized size ({len(encoded)} bytes) exceeds limit of {max_bytes} bytes.",
            field="payload",
            reason="max_bytes_exceeded",
        )
    return sanitized
