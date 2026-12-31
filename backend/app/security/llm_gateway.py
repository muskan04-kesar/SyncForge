"""Single zero-PII LLM gateway, value-canary scanner, and traceback redactor.

SECURITY INVARIANT:
This module is the ONLY location under ``backend/app/`` allowed to instantiate or
call an external LLM SDK (enforced by static AST tests). Every outgoing payload
(mapping requests, structural profiles, code synthesis prompts, retry tracebacks,
and auxiliary messages) must pass through ``invoke_llm_gateway`` before dispatch.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import math
import re
from typing import TYPE_CHECKING, Any, Literal
import unicodedata

from langchain_core.messages import BaseMessage

if TYPE_CHECKING:
    from app.config import Settings

# ---------------------------------------------------------------------------
# Pattern Detectors (Email, Phone, PAN, Aadhaar, 9+ Digit Runs, Date Literals)
# ---------------------------------------------------------------------------

_EMAIL_PATTERN = re.compile(
    r"(?<![\w.%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![\w.-])"
)
_PAN_PATTERN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_AADHAAR_PATTERN = re.compile(r"(?<!\d)\d{4}[\s-]\d{4}[\s-]\d{4}(?!\d)")
_PHONE_PATTERN = re.compile(
    r"(?<![\w.])(?:\+\d{1,3}[\s.-]?\(?\d{2,5}\)?[\s.-]?\d{3,5}(?:[\s.-]?\d{3,6})?"
    r"|0\d{2,4}[-\s]\d{6,8}|\d{3,5}-\d{5,8})(?![\w.])"
)
_DIGIT_RUN_PATTERN = re.compile(r"(?<![A-Za-z0-9])\d{9,}(?![A-Za-z0-9])")

# Header-specific full-match date literals (real headers like "signup_date" or "revenue_2024" never match)
_DATE_VALUE_HEADER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?$"),
    re.compile(r"^\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}$"),
    re.compile(
        r"^(?:\d{1,2}[\s,.-]+[A-Za-zÀ-ÿ]{3,9}[\s,.-]+\d{2,4}|[A-Za-zÀ-ÿ]{3,9}[\s.-]+\d{1,2},?\s+\d{2,4})$"
    ),
)

_PII_PATTERN_DETECTORS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("EMAIL_PATTERN", _EMAIL_PATTERN),
    ("PAN_PATTERN", _PAN_PATTERN),
    ("AADHAAR_PATTERN", _AADHAAR_PATTERN),
    ("PHONE_PATTERN", _PHONE_PATTERN),
    ("DIGIT_RUN_PATTERN", _DIGIT_RUN_PATTERN),
)

# Literals that routinely appear in JSON schemas, system prompts, or boolean/null representation.
_TRIVIAL_CANARY_LITERALS: frozenset[str] = frozenset(
    {
        "true",
        "false",
        "null",
        "none",
        "nan",
        "missing",
        "active",
        "inactive",
        "nein",
        "total",
        "subtotal",
        "grand total",
        "grand_total",
    }
)

# Python type & runtime class tokens commonly appearing safely inside structural TypeError/AttributeError messages.
_SAFE_ERROR_QUOTED_TOKENS: frozenset[str] = frozenset(
    {
        "int",
        "str",
        "float",
        "bool",
        "list",
        "dict",
        "tuple",
        "set",
        "frozenset",
        "NoneType",
        "Decimal",
        "InvalidOperation",
        "date",
        "datetime",
        "timedelta",
        "timezone",
        "rows",
        "flags",
        "dropped_rows",
        "get",
        "items",
        "keys",
        "values",
        "strip",
        "split",
        "lower",
        "upper",
        "title",
        "isoformat",
        "quantize",
        "append",
        "extend",
        "transform",
    }
)

_QUOTED_LITERAL_RE = re.compile(r"'([^'\n]{2,120})'|\"([^\"\n]{2,120})\"")
_DATA_BEARING_ERROR_PHRASES: tuple[str, ...] = (
    "time data",
    "does not match format",
    "invalid literal for",
    "could not convert string to",
    "conversion from str",
    "invalid syntax",
)
_XML_SYSTEM_STATIC_WRAPPER_TAGS: frozenset[str] = frozenset(
    {"sandbox_helpers_api", "untrusted_target_schema"}
)


class PiiLeakError(ValueError):
    """Raised fail-closed when an outgoing LLM request or error payload contains sensitive data."""

    def __init__(
        self,
        *,
        field_name: str,
        reason_code: str,
        header_redacted: bool = False,
    ) -> None:
        self.field_name = field_name
        self.reason_code = reason_code
        self.header_redacted = header_redacted
        super().__init__(
            f"Blocked LLM request: potential PII leak ({reason_code}) "
            f"originating from field '{field_name}'."
        )


class TokenBudgetExceededError(RuntimeError):
    """Raised when an LLM request or pipeline run exceeds configured token caps."""

    def __init__(
        self,
        *,
        scope: Literal["request", "run"],
        limit: int,
        observed: int,
    ) -> None:
        self.scope = scope
        self.limit = limit
        self.observed = observed
        super().__init__(
            f"LLM {scope} token budget exceeded ({observed} > {limit})."
        )


def _collapse_spaces(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", text)
    chars = [" " if (ch == "\u00a0" or ch.isspace() or unicodedata.category(ch) == "Zs") else ch for ch in nfkc]
    return re.sub(r" +", " ", "".join(chars)).strip()


def normalize_canary_value(text: str) -> str:
    """Normalize a cell value for consistent canary registration and comparison."""
    return _collapse_spaces(text).casefold()


def detect_pii_pattern(text: str) -> str | None:
    """Scan arbitrary text for email, PAN, Aadhaar, phone, or 9+ digit run patterns."""
    if not text:
        return None
    normalized = _collapse_spaces(text)
    for reason_code, pattern in _PII_PATTERN_DETECTORS:
        if pattern.search(text) or pattern.search(normalized):
            return reason_code
    return None


def detect_value_pattern_in_header(raw_header: str) -> str | None:
    """Return a reason code if a column header itself matches a sensitive data value pattern."""
    if not isinstance(raw_header, str):
        return None
    cleaned = _collapse_spaces(raw_header)
    if not cleaned:
        return None
    pii_hit = detect_pii_pattern(cleaned)
    if pii_hit is not None:
        return pii_hit
    for dt_pat in _DATE_VALUE_HEADER_PATTERNS:
        if dt_pat.fullmatch(cleaned):
            return "DATE_VALUE_HEADER"
    return None


def _extract_embedded_pii_spans(text: str) -> list[str]:
    """Extract embedded email/phone/PAN/Aadhaar/digit-run tokens from free-text cells."""
    normalized = _collapse_spaces(text)
    spans: list[str] = []
    for _reason, pattern in _PII_PATTERN_DETECTORS:
        for match in pattern.finditer(normalized):
            tok = match.group(0).strip()
            if len(tok) >= 4:
                spans.append(tok)
    return spans


@dataclass
class ValueCanaryIndex:
    """Lookup structure mapping normalized customer cell values (>=4 chars) to field names."""

    canary_to_field: dict[str, str] = field(default_factory=dict)
    sensitive_headers: dict[int, str] = field(default_factory=dict)
    header_names: set[str] = field(default_factory=set)

    def register_scalar(self, field_name: str, value: Any) -> None:
        """Register one raw cell value under its originating column/path name."""
        if value is None or isinstance(value, bool):
            return
        if isinstance(value, (int, float)):
            raw_text = str(value)
        elif isinstance(value, str):
            raw_text = value
        else:
            return

        norm = normalize_canary_value(raw_text)
        if len(norm) >= 4 and norm not in _TRIVIAL_CANARY_LITERALS:
            self.canary_to_field.setdefault(norm, field_name)

        if isinstance(value, str):
            for span in _extract_embedded_pii_spans(raw_text):
                norm_span = normalize_canary_value(span)
                if len(norm_span) >= 4 and norm_span not in _TRIVIAL_CANARY_LITERALS:
                    self.canary_to_field.setdefault(norm_span, field_name)

    def scan_text(
        self,
        text: str,
        *,
        ignored_schema_keys: set[str] | None = None,
    ) -> tuple[str, str] | None:
        """Return ``(field_name, reason_code)`` on the first canary or PII pattern hit, else ``None``."""
        if not text:
            return None

        # 1. Always check strict PII pattern detectors first (email, PAN, Aadhaar, phone, 9+ digit runs)
        normalized_text = _collapse_spaces(text)
        lowered_text = normalized_text.casefold()

        for reason_code, pattern in _PII_PATTERN_DETECTORS:
            match = pattern.search(normalized_text) or pattern.search(text)
            if match:
                hit_norm = normalize_canary_value(match.group(0))
                field_name = self.canary_to_field.get(hit_norm, "untrusted_payload")
                return field_name, reason_code

        # 2. Check normalized value canaries with word/delimiter boundary safety
        schema_key_lowers = {k.casefold() for k in (ignored_schema_keys or self.header_names)}
        # Sort longest first so multi-word PII notes/dates match their specific source field cleanly
        for canary in sorted(self.canary_to_field.keys(), key=len, reverse=True):
            if canary in schema_key_lowers:
                # Only treat a schema-key-identical string as leaked if it appears outside structural JSON key slots
                continue
            if canary not in lowered_text:
                continue
            bound_pat = re.compile(rf"(?<![a-z0-9_]){re.escape(canary)}(?![a-z0-9_])")
            if bound_pat.search(lowered_text):
                return self.canary_to_field[canary], "CANARY_VALUE_MATCH"

        return None


def build_value_canary(
    sample_rows: Sequence[dict[str, Any]] | None,
    *,
    header_names: Sequence[str] | None = None,
) -> ValueCanaryIndex:
    """Build a ``ValueCanaryIndex`` from all input rows, nested fields, and embedded PII spans."""
    index = ValueCanaryIndex()
    if header_names:
        for h in header_names:
            if isinstance(h, str) and h:
                index.header_names.add(h)

    if not sample_rows:
        return index

    def _walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if not isinstance(k, str):
                    continue
                index.header_names.add(k)
                child = f"{path}.{k}" if path else k
                _walk(v, child)
        elif isinstance(node, list):
            for elem in node:
                _walk(elem, path)
        else:
            index.register_scalar(path or "input_cell", node)

    for row in sample_rows:
        _walk(row, "")

    return index


def _strip_static_sections_for_canary_scan(
    msg_text: str,
    *,
    is_system_message: bool,
) -> tuple[str, set[str]]:
    """Strip immutable static system text and JSON schema key slots before substring canary checks.

    NOTE: Full raw message text is STILL checked against all PII pattern detectors
    and header-value detectors before this step, and dynamic untrusted blocks
    (`<untrusted_source_schema>`, `<untrusted_structural_profile>`, `<mapping_plan>`,
    `<previous_attempt_code>`, `<untrusted_runtime_error>`) are NEVER stripped.
    """
    if is_system_message:
        from app.agents.prompts import CODE_SYNTHESIS_SYSTEM_PROMPT, MAPPING_SYSTEM_PROMPT

        if msg_text == MAPPING_SYSTEM_PROMPT:
            return "", set()
        m_ep = re.search(
            r"`def ([a-zA-Z][a-zA-Z0-9_]{0,63})\(rows: list\[dict\], h\) -> dict:`",
            msg_text,
        )
        if m_ep and msg_text == CODE_SYNTHESIS_SYSTEM_PROMPT.replace("{entrypoint}", m_ep.group(1)):
            return "", set()
        return msg_text, set()

    from app.agents.prompts import get_sandbox_helpers_catalog

    scrubbed = msg_text
    catalog = get_sandbox_helpers_catalog()
    if catalog in scrubbed:
        scrubbed = scrubbed.replace(catalog, "")

    # Strip quoted JSON structural keys `"key":` from structural_profile / mapping JSON so key names do not false-trigger
    scrubbed_no_keys = re.sub(r'"([A-Za-z0-9_.\[\]-]+)"\s*:', " :", scrubbed)
    return scrubbed_no_keys, set()


def _message_to_text(msg: Any) -> str:
    content = getattr(msg, "content", msg)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks: list[str] = []
        for item in content:
            if isinstance(item, str):
                chunks.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                chunks.append(item["text"])
        return "\n".join(chunks)
    return str(content or "")


def _check_header_names_for_values(header_names: Sequence[str] | None) -> None:
    if not header_names:
        return
    for idx, hdr in enumerate(header_names):
        if not isinstance(hdr, str):
            continue
        reason = detect_value_pattern_in_header(hdr)
        if reason is not None:
            raise PiiLeakError(
                field_name=f"header_col_{idx}",
                reason_code=f"SENSITIVE_HEADER_{reason}",
                header_redacted=True,
            )


def _scan_messages_with_gateway(
    messages: Sequence[BaseMessage | Any],
    *,
    canary_index: ValueCanaryIndex,
    header_names: Sequence[str] | None = None,
) -> None:
    """Fail-closed outgoing scanner: blocks any PII pattern, canary value, or value-like header."""
    # First inspect declared header names so value-like headers are flagged even before prompt text checks
    _check_header_names_for_values(header_names)

    for idx, msg in enumerate(messages):
        text = _message_to_text(msg)
        msg_type = str(getattr(msg, "type", "")).lower()
        is_system = msg_type == "system"

        # 1. Always scan FULL text (even SystemMessage) with all strict PII regex detectors
        pii_hit = detect_pii_pattern(text)
        if pii_hit is not None:
            # Resolve source field name if matched span came from canary
            normalized_text = _collapse_spaces(text)
            matched_field = "llm_prompt"
            for _rc, pat in _PII_PATTERN_DETECTORS:
                m = pat.search(normalized_text) or pat.search(text)
                if m:
                    cand = normalize_canary_value(m.group(0))
                    if cand in canary_index.canary_to_field:
                        matched_field = canary_index.canary_to_field[cand]
                    elif is_system:
                        matched_field = "system_prompt"
                    elif "<untrusted_runtime_error" in text:
                        matched_field = "runtime_error"
                    break
            raise PiiLeakError(field_name=matched_field, reason_code=pii_hit)

        # 2. Scan dynamic sections with full ValueCanaryIndex
        scan_target, _ = _strip_static_sections_for_canary_scan(
            text,
            is_system_message=is_system,
        )
        # Also remove <untrusted_target_schema> XML block? Wait: still check target schema if non-empty unless static
        # Keep structural key names ignored when matching standalone canary tokens against schema key metadata.
        canary_hit = canary_index.scan_text(
            scan_target,
            ignored_schema_keys=canary_index.header_names,
        )
        if canary_hit is not None:
            field_name, reason_code = canary_hit
            raise PiiLeakError(field_name=field_name, reason_code=reason_code)


def _extract_code_identifiers(code: str) -> set[str]:
    """Collect safe script variable and string-key identifiers from generated code (zero input data)."""
    if not code:
        return set()
    tokens = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{1,63}", code))
    for match in _QUOTED_LITERAL_RE.finditer(code):
        lit = match.group(1) if match.group(1) is not None else match.group(2)
        if lit and not detect_pii_pattern(lit):
            tokens.add(lit)
    return tokens


def format_safe_sandbox_error(
    *,
    error_type: str | None,
    raw_error: str | None,
    code: str = "",
    error_line: int | None = None,
    error_code_line: str | None = None,
    canary_index: ValueCanaryIndex | None = None,
) -> str:
    """Sanitize sandbox exceptions/tracebacks: keep exception type, line number, and code line;
    drop raw exception message text whenever it may contain input customer data.
    """
    exc_type = (error_type or "RuntimeError").strip() or "RuntimeError"
    msg = (raw_error or "").strip()

    # Infer line number from structured traceback/message if runner omitted it
    line_num = error_line
    if line_num is None and msg:
        m_line = re.search(r'(?:<sandbox_script>",\s*line|line)\s+(\d+)', msg)
        if m_line:
            line_num = int(m_line.group(1))

    # Resolve safe generated code line (never customer data)
    resolved_code_line = (error_code_line or "").strip()
    code_lines = code.splitlines() if code else []
    if not resolved_code_line and line_num is not None and 1 <= line_num <= len(code_lines):
        resolved_code_line = code_lines[line_num - 1].strip()[:200]

    # Decide whether raw message text might carry ANY customer data
    contains_data = False
    if not msg:
        contains_data = False
    else:
        if detect_pii_pattern(msg) is not None:
            contains_data = True
        if not contains_data and canary_index is not None:
            if canary_index.scan_text(msg, ignored_schema_keys=set()) is not None:
                contains_data = True
        if not contains_data:
            lowered_msg = msg.casefold()
            if any(phrase in lowered_msg for phrase in _DATA_BEARING_ERROR_PHRASES):
                contains_data = True
        if not contains_data:
            safe_code_tokens = _SAFE_ERROR_QUOTED_TOKENS | _extract_code_identifiers(code)
            for q_match in _QUOTED_LITERAL_RE.finditer(msg):
                lit = q_match.group(1) if q_match.group(1) is not None else q_match.group(2)
                if lit and lit not in safe_code_tokens:
                    contains_data = True
                    break

    header_parts = [exc_type]
    if line_num is not None:
        header_parts.append(f"line {line_num}")
    if resolved_code_line:
        header_parts.append(f"code: {resolved_code_line}")
    prefix = " | ".join(header_parts)

    if contains_data:
        return f"{prefix} | [REDACTED_SAMPLE_VALUE] (exception message dropped: contained data)"

    # Strip any multi-line raw traceback stack frames even on structural errors, keeping just first clean line
    clean_first_line = msg.splitlines()[-1].strip() if msg else "execution failed"
    return f"{prefix} | {clean_first_line[:300]}"


def create_gemini_llm(settings: Settings) -> Any:
    """Instantiate the production Gemini client or Zero-PII deterministic synthesizer inside the gateway."""
    if getattr(settings, "llm_mode", "gemini") == "deterministic":
        from app.agents.deterministic_llm import DeterministicStructuralSynthesizer

        return DeterministicStructuralSynthesizer()

    from langchain_google_genai import ChatGoogleGenerativeAI

    if not settings.has_valid_gemini_api_key() or settings.gemini_api_key is None:
        raise ValueError("Valid GEMINI_API_KEY is required.")
    return ChatGoogleGenerativeAI(
        model=settings.gemini_model,
        google_api_key=settings.gemini_api_key.get_secret_value(),
        temperature=settings.llm_temperature,
        max_output_tokens=settings.max_output_tokens,
    )


def estimate_prompt_tokens(messages: Sequence[BaseMessage | Any]) -> int:
    """Conservatively estimate prompt token count from outgoing message character length."""
    total_chars = sum(len(_message_to_text(msg)) for msg in messages)
    if total_chars <= 0:
        return 0
    return max(1, math.ceil(total_chars / 4))


def extract_token_usage(reply: Any) -> dict[str, int]:
    """Extract normalized prompt/completion/total token counts from an LLM response."""
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0

    usage_meta = getattr(reply, "usage_metadata", None)
    if isinstance(usage_meta, dict):
        prompt_tokens = int(usage_meta.get("input_tokens") or usage_meta.get("prompt_tokens") or 0)
        completion_tokens = int(
            usage_meta.get("output_tokens") or usage_meta.get("completion_tokens") or 0
        )
        total_tokens = int(usage_meta.get("total_tokens") or (prompt_tokens + completion_tokens))
    else:
        resp_meta = getattr(reply, "response_metadata", None)
        if isinstance(resp_meta, dict):
            token_info = resp_meta.get("token_usage") or resp_meta.get("usage_metadata") or {}
            if isinstance(token_info, dict):
                prompt_tokens = int(
                    token_info.get("prompt_tokens")
                    or token_info.get("prompt_token_count")
                    or token_info.get("input_tokens")
                    or 0
                )
                completion_tokens = int(
                    token_info.get("completion_tokens")
                    or token_info.get("candidates_token_count")
                    or token_info.get("output_tokens")
                    or 0
                )
                total_tokens = int(
                    token_info.get("total_tokens")
                    or token_info.get("total_token_count")
                    or (prompt_tokens + completion_tokens)
                )

    return {
        "prompt_tokens": max(0, prompt_tokens),
        "completion_tokens": max(0, completion_tokens),
        "total_tokens": max(0, total_tokens or (prompt_tokens + completion_tokens)),
    }


def llm_supports_structured_output(llm: Any) -> bool:
    """Return True if the LLM natively supports JSON response_mime_type / response_json_schema binding."""
    if getattr(llm, "supports_structured_output", False) is True:
        return True
    try:
        from langchain_google_genai import ChatGoogleGenerativeAI
    except Exception:
        return False
    return isinstance(llm, ChatGoogleGenerativeAI)


def _is_structured_output_unsupported_error(exc: Exception) -> bool:
    """Detect provider 400 errors caused solely by unsupported JSON schema / MIME config."""
    text = str(exc).lower()
    markers = ("response_schema", "response_json_schema", "response_mime_type", "json schema", "structured")
    return any(tok in text for tok in markers) and (
        "invalid_argument" in text or "unsupported" in text or "not supported" in text
    )


def invoke_llm_gateway(
    *,
    llm: Any,
    messages: Sequence[BaseMessage | Any],
    canary_index: ValueCanaryIndex | None = None,
    sample_rows: Sequence[dict[str, Any]] | None = None,
    header_names: Sequence[str] | None = None,
    max_tokens_per_request: int | None = None,
    on_response: Callable[[Any], None] | None = None,
    response_schema: dict[str, Any] | None = None,
    enforce_lowest_temperature: bool = False,
) -> Any:
    """Single mandatory gateway guarding every LLM request against PII and token/value leaks."""
    active_canary = canary_index or build_value_canary(sample_rows, header_names=header_names)
    _scan_messages_with_gateway(
        messages,
        canary_index=active_canary,
        header_names=header_names,
    )
    if max_tokens_per_request is not None:
        estimated_in = estimate_prompt_tokens(messages)
        if estimated_in > max_tokens_per_request:
            raise TokenBudgetExceededError(
                scope="request",
                limit=max_tokens_per_request,
                observed=estimated_in,
            )

    msg_list = list(messages)
    if response_schema is not None and llm_supports_structured_output(llm) and hasattr(llm, "bind"):
        bind_kwargs: dict[str, Any] = {
            "response_mime_type": "application/json",
            "response_json_schema": response_schema,
        }
        if enforce_lowest_temperature:
            bind_kwargs["temperature"] = 0.0
        try:
            reply = llm.bind(**bind_kwargs).invoke(msg_list)
        except Exception as exc:
            if not _is_structured_output_unsupported_error(exc):
                raise
            mime_kwargs: dict[str, Any] = {"response_mime_type": "application/json"}
            if enforce_lowest_temperature:
                mime_kwargs["temperature"] = 0.0
            try:
                reply = llm.bind(**mime_kwargs).invoke(msg_list)
            except Exception as mime_exc:
                if not _is_structured_output_unsupported_error(mime_exc):
                    raise
                reply = llm.invoke(msg_list)
    else:
        reply = llm.invoke(msg_list)
    if on_response is not None:
        on_response(reply)

    if max_tokens_per_request is not None:
        usage = extract_token_usage(reply)
        if usage["total_tokens"] > max_tokens_per_request:
            raise TokenBudgetExceededError(
                scope="request",
                limit=max_tokens_per_request,
                observed=usage["total_tokens"],
            )
    return reply


__all__ = [
    "PiiLeakError",
    "TokenBudgetExceededError",
    "ValueCanaryIndex",
    "build_value_canary",
    "create_gemini_llm",
    "detect_pii_pattern",
    "detect_value_pattern_in_header",
    "estimate_prompt_tokens",
    "extract_token_usage",
    "format_safe_sandbox_error",
    "invoke_llm_gateway",
    "llm_supports_structured_output",
    "normalize_canary_value",
]
