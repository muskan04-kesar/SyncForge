"""Fail-closed data-integrity invariants verifier (I1-I4) with zero-PII LLM feedback."""

from __future__ import annotations

from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation
import json
import math
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agents.state import DroppedRowRecord, FlagRecord
from app.sandbox.sandbox_helpers import (
    _ISO_DATE_RE,
    _collapse_unicode_spaces,
    _is_null_value,
    NULL_TOKENS,
)

_ISO_DT_FULL_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$"
)
_STRICT_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DECIMAL_2DP_STR_RE = re.compile(r"^-?\d+\.\d{2}$")

_DATE_FIELD_NAME_TOKENS = ("date", "dob", "birth", "signup")
_MONEY_FIELD_NAME_TOKENS = (
    "mrr",
    "arr",
    "amount",
    "price",
    "total",
    "revenue",
    "spend",
    "cost",
    "fee",
    "tax",
    "subtotal",
    "balance",
)
_ID_FIELD_NAME_TOKENS = ("id", "customer_id", "account_id", "user_id")
_NESTED_SUBKEY_ALIASES: dict[str, tuple[str, ...]] = {
    "full_name": ("full_name", "name", "first", "last"),
    "email": ("email", "emails", "e_mail", "mail"),
    "phone": ("phone", "tel", "mobile", "telephone"),
    "signup_date": ("signup_date", "signup", "created_at", "created", "date"),
    "mrr": ("mrr", "amount", "value", "revenue", "price", "total"),
    "plan": ("plan", "tier", "plan_name"),
    "active": ("active", "is_active", "status", "enabled"),
    "country": ("country", "nation", "land"),
    "customer_id": ("customer_id", "id", "account_id"),
}


class InvariantViolation(BaseModel):
    """Structured zero-PII data-integrity violation for verifier failure reporting."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    invariant_id: Literal["I1", "I2", "I3", "I4"]
    column: str = ""
    reason_code: str
    input_count: int | None = None
    output_count: int | None = None
    flagged_count: int | None = None
    missing_or_invalid_count: int = Field(ge=0)


class IntegrityVerificationResult(BaseModel):
    """Outcome of I1-I4 checks including status taxonomy and per-column flagged fractions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    passed: bool
    status: Literal["verified", "verified_with_flags", "failed"]
    violations: list[InvariantViolation] = Field(default_factory=list)
    flags: list[dict[str, Any]] = Field(default_factory=list)
    dropped_rows: list[dict[str, Any]] = Field(default_factory=list)
    flagged_fraction: dict[str, float] = Field(default_factory=dict)
    feedback_summary: str | None = None


def _is_leaked_null_token_string(value: Any) -> bool:
    if isinstance(value, str):
        return _collapse_unicode_spaces(value).lower() in NULL_TOKENS
    return False


def _is_output_non_null(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    if isinstance(value, str):
        return not _is_leaked_null_token_string(value)
    if isinstance(value, (list, dict)):
        return len(value) > 0
    return True


def _has_nested_non_null_content(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, dict):
        return any(_has_nested_non_null_content(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_nested_non_null_content(item) for item in value)
    return not _is_null_value(value)


def _lookup_dotted_path(row: dict[str, Any], path: str) -> tuple[bool, Any]:
    """Resolve dotted and ``arr[].field`` array paths cleanly inside nested dicts."""
    if path in row:
        return True, row[path]

    def _walk(cur: Any, parts: list[str]) -> tuple[bool, Any]:
        if not parts:
            return True, cur
        part = parts[0]
        rest = parts[1:]

        if part.endswith("[]"):
            key = part[:-2]
            if key:
                if not isinstance(cur, dict) or key not in cur:
                    return False, None
                cur = cur[key]
            if not isinstance(cur, list):
                return False, None
            if not rest:
                return True, cur
            collected: list[Any] = []
            any_found = False
            for elem in cur:
                found, sub = _walk(elem, rest)
                if found:
                    any_found = True
                    collected.append(sub)
            return (True, collected) if any_found else (False, None)

        if isinstance(cur, dict) and part in cur:
            return _walk(cur[part], rest)
        return False, None

    return _walk(row, path.split("."))


def _unwrap_records_by_path(
    input_rows: list[dict[str, Any]],
    *,
    mapping_plan: dict[str, Any] | None,
    structural_profile: dict[str, Any] | list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Unwrap envelope ``records_path`` when ``input_rows`` holds raw envelope wrapper objects."""
    records_path = mapping_plan.get("records_path") if isinstance(mapping_plan, dict) else None
    if not records_path and isinstance(structural_profile, dict):
        records_path = structural_profile.get("records_path")
    if not isinstance(records_path, str) or not records_path.strip():
        return input_rows

    clean_path = records_path.strip()
    extracted: list[dict[str, Any]] = []
    matched_envelope = False
    for row in input_rows:
        found, val = _lookup_dotted_path(row, clean_path)
        if found and isinstance(val, list):
            dict_items = [item for item in val if isinstance(item, dict)]
            if dict_items:
                matched_envelope = True
                extracted.extend(dict_items)
    return extracted if matched_envelope else input_rows


def _infer_id_width_from_rows(
    input_rows: list[dict[str, Any]],
    src_cols: list[str],
) -> int | None:
    """Infer expected zero-padded fixed digit width directly from input ID values."""
    if not input_rows or not src_cols:
        return None
    non_null_count = 0
    digit_lengths: list[int] = []
    zero_padded_lengths: list[int] = []

    for row in input_rows:
        chosen = None
        for src in src_cols:
            found, cand = _lookup_dotted_path(row, src)
            if found and not _is_null_value(cand):
                chosen = cand
                break
        if chosen is None:
            continue
        non_null_count += 1
        if isinstance(chosen, int) and not isinstance(chosen, bool) and chosen >= 0:
            digit_lengths.append(len(str(chosen)))
        elif isinstance(chosen, str):
            s = chosen.strip()
            if s.isdigit() and s.isascii():
                digit_lengths.append(len(s))
                if len(s) >= 2 and s.startswith("0"):
                    zero_padded_lengths.append(len(s))

    if not digit_lengths or len(digit_lengths) != non_null_count:
        return None
    if len(set(digit_lengths)) == 1 and digit_lengths[0] >= 2:
        return digit_lengths[0]
    zp_counts = Counter(zero_padded_lengths).most_common(1)
    if zp_counts and (zp_counts[0][1] / non_null_count) >= 0.30:
        return zp_counts[0][0]
    dim_counts = Counter(digit_lengths).most_common(1)
    if dim_counts and dim_counts[0][0] >= 2 and (dim_counts[0][1] / non_null_count) >= 0.50:
        return dim_counts[0][0]
    return None


def _extract_nested_alias_value(container: Any, target_col: str) -> tuple[bool, Any]:
    """Find a matching subkey inside a nested dict (e.g. contact.phone) for I2 accuracy."""
    if not isinstance(container, dict):
        return False, None
    candidates = _NESTED_SUBKEY_ALIASES.get(target_col, (target_col,))
    for key in candidates:
        if key in container:
            return True, container[key]
    for val in container.values():
        if isinstance(val, dict):
            found, sub = _extract_nested_alias_value(val, target_col)
            if found:
                return True, sub
    return False, None


def _input_has_non_null_for_target(
    input_row: dict[str, Any],
    *,
    target_col: str,
    target_type: str,
    source_fields: list[str],
) -> bool:
    for src in source_fields:
        found, raw = _lookup_dotted_path(input_row, src)
        if not found:
            continue
        if isinstance(raw, dict) and target_type != "object":
            alias_found, alias_val = _extract_nested_alias_value(raw, target_col)
            if alias_found:
                if _has_nested_non_null_content(alias_val):
                    return True
                continue
        if _has_nested_non_null_content(raw):
            return True
    return False


def _is_date_target(field_spec: dict[str, Any]) -> tuple[bool, bool]:
    """Return (is_date_field, strict_date_only)."""
    name = str(field_spec.get("name", "")).lower()
    ftype = str(field_spec.get("field_type", ""))
    desc = str(field_spec.get("description", "")).lower()
    if ftype == "datetime":
        strict_only = "yyyy-mm-dd" in desc or "iso date" in desc or name.endswith("_date") or name == "date"
        return True, strict_only
    if ftype == "string":
        if name.endswith("_date") or name == "date" or any(tok in name for tok in _DATE_FIELD_NAME_TOKENS):
            if "month" not in name and "year" not in name:
                return True, True
        if "yyyy-mm-dd" in desc or "iso date" in desc:
            return True, True
    return False, False


def _is_money_target(field_spec: dict[str, Any]) -> bool:
    name = str(field_spec.get("name", "")).lower()
    ftype = str(field_spec.get("field_type", ""))
    desc = str(field_spec.get("description", "")).lower()
    if ftype == "decimal":
        return True
    if ftype == "integer" or "cents" in name or "minor unit" in desc:
        return False
    if ftype in ("string", "number"):
        if any(tok == name or f"_{tok}" in name or f"{tok}_" in name for tok in _MONEY_FIELD_NAME_TOKENS):
            return True
        if "2 decimal" in desc or "decimal string" in desc or "round_half_up" in desc:
            return True
    return False


def _is_id_target(field_spec: dict[str, Any]) -> bool:
    name = str(field_spec.get("name", "")).lower()
    desc = str(field_spec.get("description", "")).lower()
    return (
        name in _ID_FIELD_NAME_TOKENS
        or name.endswith("_id")
        or "zero-pad" in desc
        or "fixed-width" in desc
    )


def _is_valid_iso_date_value(value: Any, *, strict_date_only: bool) -> bool:
    if type(value) is not str:
        return False
    match = _STRICT_ISO_DATE_RE.fullmatch(value)
    if match:
        try:
            date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            return True
        except ValueError:
            return False
    if strict_date_only:
        return False
    dt_match = _ISO_DT_FULL_RE.fullmatch(value)
    if not dt_match:
        return False
    try:
        date(int(dt_match.group(1)), int(dt_match.group(2)), int(dt_match.group(3)))
        return True
    except ValueError:
        return False


def _is_valid_money_decimal_2dp(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, Decimal):
        if not value.is_finite():
            return False
        return value == value.quantize(Decimal("0.01"))
    if type(value) is not str:
        return False
    if not _DECIMAL_2DP_STR_RE.fullmatch(value):
        return False
    try:
        dec = Decimal(value)
        return dec.is_finite()
    except InvalidOperation:
        return False


def _looks_like_stringified_container(value: str) -> bool:
    stripped = value.strip()
    return (stripped.startswith("{") and stripped.endswith("}")) or (
        stripped.startswith("[") and stripped.endswith("]") and (":" in stripped or "'" in stripped)
    )


def _matches_expected_type(value: Any, field_type: str) -> bool:
    if field_type == "boolean":
        return type(value) is bool
    if field_type == "integer":
        return type(value) is int
    if field_type == "number":
        return type(value) in (int, float) and math.isfinite(value)
    if field_type == "string":
        return type(value) is str
    if field_type == "array":
        return type(value) is list
    if field_type == "object":
        return type(value) is dict
    if field_type == "null":
        return value is None
    return True


def _build_target_source_map(
    *,
    input_rows: list[dict[str, Any]],
    target_schema: list[dict[str, Any]],
    mapping_plan: dict[str, Any] | None,
) -> dict[str, list[str]]:
    mapped: dict[str, list[str]] = {}
    if isinstance(mapping_plan, dict):
        for item in mapping_plan.get("mappings", []) or []:
            tgt = item.get("target_field")
            if isinstance(tgt, str) and tgt:
                srcs = [str(s) for s in (item.get("source_fields") or []) if isinstance(s, str)]
                mapped[tgt] = srcs

    for field in target_schema:
        tname = field["name"]
        if tname not in mapped:
            if any(tname in row for row in input_rows):
                mapped[tname] = [tname]
            else:
                mapped[tname] = []
    return mapped


def verify_data_integrity(
    *,
    input_rows: list[dict[str, Any]],
    output_rows: list[dict[str, Any]],
    flags: list[dict[str, Any]],
    dropped_rows: list[dict[str, Any]],
    target_schema: list[dict[str, Any]],
    mapping_plan: dict[str, Any] | None,
    structural_profile: dict[str, Any] | list[dict[str, Any]],
    summary_rows: list[dict[str, Any]] | None = None,
) -> IntegrityVerificationResult:
    """Enforce data-integrity invariants I1-I4 and compute status + per-column flagged_fraction."""
    violations: list[InvariantViolation] = []
    effective_input_rows = _unwrap_records_by_path(
        input_rows,
        mapping_plan=mapping_plan,
        structural_profile=structural_profile,
    )

    # ------------------------------------------------------------------
    # I1: Row accounting (output_rows == input_data_rows - dropped_rows)
    # ------------------------------------------------------------------
    validated_dropped: list[dict[str, Any]] = []
    dropped_idx_set: set[int] = set()
    invalid_drop_count = 0

    for raw_drop in dropped_rows:
        try:
            rec = DroppedRowRecord.model_validate(raw_drop)
        except Exception:
            invalid_drop_count += 1
            continue
        if rec.row_index >= len(effective_input_rows) or rec.row_index in dropped_idx_set:
            invalid_drop_count += 1
            continue
        if rec.reason_code == "BLANK":
            row_vals = effective_input_rows[rec.row_index].values()
            if any(not _is_null_value(v) for v in row_vals):
                invalid_drop_count += 1
                continue
        dropped_idx_set.add(rec.row_index)
        validated_dropped.append(rec.model_dump())

    if invalid_drop_count > 0:
        violations.append(
            InvariantViolation(
                invariant_id="I1",
                column="",
                reason_code="INVALID_DROPPED_ROW_RECORD",
                input_count=len(effective_input_rows),
                output_count=len(output_rows),
                flagged_count=len(dropped_rows),
                missing_or_invalid_count=invalid_drop_count,
            )
        )

    expected_output_rows = len(effective_input_rows) - len(dropped_idx_set)
    if len(output_rows) != expected_output_rows and invalid_drop_count == 0:
        violations.append(
            InvariantViolation(
                invariant_id="I1",
                column="",
                reason_code="ROW_ACCOUNTING_MISMATCH",
                input_count=len(effective_input_rows),
                output_count=len(output_rows),
                flagged_count=len(dropped_idx_set),
                missing_or_invalid_count=abs(expected_output_rows - len(output_rows)),
            )
        )

    if violations:
        feedback = json.dumps([v.model_dump() for v in violations], ensure_ascii=True)
        return IntegrityVerificationResult(
            passed=False,
            status="failed",
            violations=violations,
            flags=[],
            dropped_rows=validated_dropped,
            flagged_fraction={},
            feedback_summary=feedback,
        )

    kept_orig_indices = [idx for idx in range(len(effective_input_rows)) if idx not in dropped_idx_set]
    kept_pairs = list(zip(kept_orig_indices, output_rows))

    # Validate & normalize flags cleanly (zero raw values allowed)
    validated_flags: list[dict[str, Any]] = []
    for raw_flag in flags:
        rec = FlagRecord.model_validate(raw_flag)
        validated_flags.append(rec.model_dump())

    target_by_name = {f["name"]: f for f in target_schema}
    if isinstance(structural_profile, dict):
        profile_by_name = {
            p["path"]: p
            for p in (structural_profile.get("paths") or [])
            if isinstance(p, dict) and "path" in p
        }
    else:
        profile_by_name = {
            p["field_name"]: p
            for p in structural_profile
            if isinstance(p, dict) and "field_name" in p
        }
    target_source_map = _build_target_source_map(
        input_rows=effective_input_rows,
        target_schema=target_schema,
        mapping_plan=mapping_plan,
    )

    def _matching_flags_for_column(col: str, src_cols: list[str]) -> list[dict[str, Any]]:
        accepted = {col, *src_cols}
        return [f for f in validated_flags if f["column"] in accepted]

    # ------------------------------------------------------------------
    # I2: No silent null (input non-null vs output non-null + flags)
    # ------------------------------------------------------------------
    for field_spec in target_schema:
        col = field_spec["name"]
        src_cols = target_source_map.get(col, [])
        if not src_cols:
            continue

        col_flags = _matching_flags_for_column(col, src_cols)
        flagged_indices = {f["row_index"] for f in col_flags}

        input_non_null = 0
        output_non_null = 0
        flagged_loss = 0
        unmatched_loss = 0

        for out_idx, (orig_idx, out_row) in enumerate(kept_pairs):
            in_row = effective_input_rows[orig_idx]
            has_in = _input_has_non_null_for_target(
                in_row,
                target_col=col,
                target_type=str(field_spec.get("field_type", "string")),
                source_fields=src_cols,
            )
            has_out = _is_output_non_null(out_row.get(col))
            if has_in:
                input_non_null += 1
            if has_out:
                output_non_null += 1
            if has_in and not has_out:
                is_flagged = (orig_idx in flagged_indices) or (out_idx in flagged_indices)
                if is_flagged:
                    flagged_loss += 1
                else:
                    unmatched_loss += 1

        aggregate_shortfall = max(0, input_non_null - output_non_null - flagged_loss)
        silent_loss = max(unmatched_loss, aggregate_shortfall)
        if silent_loss > 0:
            violations.append(
                InvariantViolation(
                    invariant_id="I2",
                    column=col,
                    reason_code=f"SILENT_DATA_LOSS({col}, {silent_loss})",
                    input_count=input_non_null,
                    output_count=output_non_null,
                    flagged_count=flagged_loss,
                    missing_or_invalid_count=silent_loss,
                )
            )

    # ------------------------------------------------------------------
    # I3: Type validity + no leftover null-token strings + inferred ID width
    # ------------------------------------------------------------------
    for field_spec in target_schema:
        col = field_spec["name"]
        ftype = str(field_spec.get("field_type", "string"))
        src_cols = target_source_map.get(col, [])
        col_flags = _matching_flags_for_column(col, src_cols)
        flagged_indices = {f["row_index"] for f in col_flags}

        is_date, strict_date_only = _is_date_target(field_spec)
        is_money = _is_money_target(field_spec)
        is_id = _is_id_target(field_spec)

        inferred_id_width: int | None = None
        if is_id:
            for src in src_cols:
                prof = profile_by_name.get(src)
                if prof and isinstance(prof.get("inferred_width"), int):
                    inferred_id_width = prof["inferred_width"]
                    break
            if inferred_id_width is None:
                kept_input_rows = [effective_input_rows[idx] for idx, _ in kept_pairs]
                inferred_id_width = _infer_id_width_from_rows(kept_input_rows, src_cols)

        has_nested_dict_or_list_source = False
        for orig_idx, _ in kept_pairs:
            for src in src_cols:
                found, raw_src = _lookup_dotted_path(effective_input_rows[orig_idx], src)
                if found and isinstance(raw_src, (dict, list)):
                    has_nested_dict_or_list_source = True
                    break
            if has_nested_dict_or_list_source:
                break

        null_token_leaks = 0
        invalid_type_counts: Counter[str] = Counter()

        for out_idx, (orig_idx, out_row) in enumerate(kept_pairs):
            val = out_row.get(col)
            if val is None:
                continue
            if _is_leaked_null_token_string(val):
                null_token_leaks += 1
                continue

            is_flagged = (orig_idx in flagged_indices) or (out_idx in flagged_indices)

            if is_date:
                if not _is_valid_iso_date_value(val, strict_date_only=strict_date_only):
                    invalid_type_counts["INVALID_ISO_DATE"] += 1
                continue

            if is_money:
                if not _is_valid_money_decimal_2dp(val):
                    invalid_type_counts["INVALID_DECIMAL_2DP"] += 1
                continue

            if ftype == "boolean":
                if not _matches_expected_type(val, "boolean"):
                    invalid_type_counts["INVALID_BOOLEAN"] += 1
                continue

            if not _matches_expected_type(val, ftype):
                invalid_type_counts[f"INVALID_{ftype.upper()}"] += 1
                continue

            if (
                ftype == "string"
                and has_nested_dict_or_list_source
                and isinstance(val, str)
                and _looks_like_stringified_container(val)
            ):
                invalid_type_counts["UNEXTRACTED_NESTED_VALUE"] += 1
                continue

            if is_id and inferred_id_width is not None and not is_flagged:
                if type(val) is not str or len(val) != inferred_id_width:
                    invalid_type_counts["INVALID_ID_WIDTH"] += 1

        if summary_rows:
            for s_row in summary_rows:
                s_val = s_row.get(col)
                if s_val is None:
                    continue
                if _is_leaked_null_token_string(s_val):
                    null_token_leaks += 1
                    continue
                if is_money and not _is_valid_money_decimal_2dp(s_val):
                    invalid_type_counts["INVALID_DECIMAL_2DP"] += 1
                elif ftype == "boolean" and not _matches_expected_type(s_val, "boolean"):
                    invalid_type_counts["INVALID_BOOLEAN"] += 1
                elif not is_money and ftype != "boolean" and not _matches_expected_type(s_val, ftype):
                    invalid_type_counts[f"INVALID_{ftype.upper()}"] += 1

        if null_token_leaks > 0:
            violations.append(
                InvariantViolation(
                    invariant_id="I3",
                    column=col,
                    reason_code="NULL_TOKEN_IN_OUTPUT",
                    input_count=len(kept_pairs),
                    output_count=len(kept_pairs),
                    flagged_count=len(flagged_indices),
                    missing_or_invalid_count=null_token_leaks,
                )
            )
        for reason, bad_count in sorted(invalid_type_counts.items()):
            violations.append(
                InvariantViolation(
                    invariant_id="I3",
                    column=col,
                    reason_code=reason,
                    input_count=len(kept_pairs),
                    output_count=len(kept_pairs),
                    flagged_count=len(flagged_indices),
                    missing_or_invalid_count=bad_count,
                )
            )

    # Also fail I3 if any extra emitted output columns contain raw null-token strings
    extra_cols = sorted(
        {
            k
            for _, out_row in kept_pairs
            for k in out_row.keys()
            if k not in target_by_name
        }
    )
    for col in extra_cols:
        leaked = sum(1 for _, out_row in kept_pairs if _is_leaked_null_token_string(out_row.get(col)))
        if leaked > 0:
            violations.append(
                InvariantViolation(
                    invariant_id="I3",
                    column=col,
                    reason_code="NULL_TOKEN_IN_OUTPUT",
                    input_count=len(kept_pairs),
                    output_count=len(kept_pairs),
                    flagged_count=0,
                    missing_or_invalid_count=leaked,
                )
            )

    # ------------------------------------------------------------------
    # I4: Primary key uniqueness where declared; duplicates get flagged
    # ------------------------------------------------------------------
    final_flags = list(validated_flags)
    existing_flag_tuples = {
        (f["row_index"], f["column"], f["reason_code"]) for f in final_flags
    }

    for field_spec in target_schema:
        if not field_spec.get("primary_key", False):
            continue
        pk_col = field_spec["name"]
        src_cols = target_source_map.get(pk_col, [])

        # Collect distinct input keys to distinguish genuine source duplicates vs key-destroying transforms
        input_keys: list[str] = []
        for orig_idx, _ in kept_pairs:
            in_row = effective_input_rows[orig_idx]
            val = None
            for src in src_cols:
                found, candidate = _lookup_dotted_path(in_row, src)
                if found and not _is_null_value(candidate):
                    val = candidate
                    break
            if val is not None:
                input_keys.append(f"{type(val).__name__}:{val}")
        source_had_unique_keys = len(input_keys) == len(kept_pairs) and len(set(input_keys)) == len(input_keys)

        missing_pk = 0
        key_positions: dict[str, list[int]] = {}
        for orig_idx, out_row in kept_pairs:
            val = out_row.get(pk_col)
            if not _is_output_non_null(val):
                col_flagged = any(
                    f["row_index"] == orig_idx and f["column"] in {pk_col, *src_cols}
                    for f in final_flags
                )
                if not col_flagged:
                    missing_pk += 1
                continue
            key_sig = json.dumps(val, sort_keys=True, ensure_ascii=True)
            key_positions.setdefault(key_sig, []).append(orig_idx)

        if missing_pk > 0:
            violations.append(
                InvariantViolation(
                    invariant_id="I4",
                    column=pk_col,
                    reason_code="MISSING_PRIMARY_KEY",
                    input_count=len(kept_pairs),
                    output_count=len(kept_pairs) - missing_pk,
                    flagged_count=0,
                    missing_or_invalid_count=missing_pk,
                )
            )

        dup_row_indices = [
            pos
            for positions in key_positions.values()
            if len(positions) > 1
            for pos in positions
        ]
        if dup_row_indices:
            if source_had_unique_keys:
                violations.append(
                    InvariantViolation(
                        invariant_id="I4",
                        column=pk_col,
                        reason_code="PRIMARY_KEY_COLLISION",
                        input_count=len(set(input_keys)),
                        output_count=len(key_positions),
                        flagged_count=0,
                        missing_or_invalid_count=len(dup_row_indices),
                    )
                )
            else:
                for pos in dup_row_indices:
                    tup = (pos, pk_col, "DUPLICATE_KEY")
                    if tup not in existing_flag_tuples:
                        existing_flag_tuples.add(tup)
                        final_flags.append(
                            {
                                "row_index": pos,
                                "column": pk_col,
                                "reason_code": "DUPLICATE_KEY",
                            }
                        )

    # ------------------------------------------------------------------
    # Status taxonomy & per-column flagged_fraction
    # ------------------------------------------------------------------
    row_denom = max(1, len(kept_pairs))
    all_flag_cols = list(target_by_name.keys())
    for fl in final_flags:
        if fl["column"] and fl["column"] not in all_flag_cols:
            all_flag_cols.append(fl["column"])

    flagged_fraction: dict[str, float] = {}
    for col in all_flag_cols:
        src_cols = target_source_map.get(col, [])
        accepted = {col, *src_cols}
        flagged_rows_for_col = {f["row_index"] for f in final_flags if f["column"] in accepted}
        flagged_fraction[col] = round(min(1.0, len(flagged_rows_for_col) / row_denom), 6)

    if violations:
        feedback = json.dumps([v.model_dump() for v in violations], ensure_ascii=True)
        return IntegrityVerificationResult(
            passed=False,
            status="failed",
            violations=violations,
            flags=final_flags,
            dropped_rows=validated_dropped,
            flagged_fraction=flagged_fraction,
            feedback_summary=feedback,
        )

    status: Literal["verified", "verified_with_flags"] = (
        "verified_with_flags" if final_flags else "verified"
    )
    return IntegrityVerificationResult(
        passed=True,
        status=status,
        violations=[],
        flags=final_flags,
        dropped_rows=validated_dropped,
        flagged_fraction=flagged_fraction,
        feedback_summary=None,
    )
