"""Pure-stdlib column-level parsing and normalization helpers for the SyncForge sandbox.

SECURITY & RUNTIME INVARIANTS:
- Pure Python standard library only (zero external dependencies).
- NEVER calls ``datetime.strptime`` or ``time.strptime`` (which trigger dynamic ``_strptime`` imports).
- Every helper operates on a full column (``Sequence[Any]``) and returns ``(parsed_values, flags)``.
- Every flag strictly follows ``{"row_index": int, "column": str, "reason_code": str}`` with zero raw cell values.
- Unparseable non-null values return ``None`` AND record an explicit flag (never silently blanked).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import math
import re
import unicodedata
from typing import Any

NULL_TOKENS: frozenset[str] = frozenset(
    {
        "",
        "n/a",
        "na",
        "null",
        "none",
        "nan",
        "nil",
        "missing",
        "-",
        "--",
        "?",
        "#n/a",
        "#null!",
    }
)

_TRUE_TOKENS: frozenset[str] = frozenset(
    {"true", "t", "yes", "y", "1", "on", "active", "ja"}
)
_FALSE_TOKENS: frozenset[str] = frozenset(
    {"false", "f", "no", "n", "0", "off", "inactive", "nein"}
)

_MONTH_MAP: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "januar": 1,
    "feb": 2,
    "february": 2,
    "februar": 2,
    "mar": 3,
    "march": 3,
    "mär": 3,
    "märz": 3,
    "maerz": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "mai": 5,
    "jun": 6,
    "june": 6,
    "juni": 6,
    "jul": 7,
    "july": 7,
    "juli": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "okt": 10,
    "oktober": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
    "dez": 12,
    "dezember": 12,
}

_ISO_DATE_RE = re.compile(
    r"^(\d{4})-(0?[1-9]|1[0-2])-(0?[1-9]|[12]\d|3[01])"
    r"(?:[T ](?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)
_YMD_DELIM_RE = re.compile(r"^(\d{4})([/.-])(\d{1,2})\2(\d{1,2})$")
_AB_YYYY_RE = re.compile(r"^(\d{1,2})([/.-])(\d{1,2})\2(\d{4})$")
_DMY_MONTH_NAME_RE = re.compile(
    r"^(\d{1,2})(?:st|nd|rd|th)?[\s,.-]+([A-Za-zÀ-ÿ]+)[\s,.-]+(\d{2}|\d{4})$"
)
_MDY_MONTH_NAME_RE = re.compile(
    r"^([A-Za-zÀ-ÿ]+)[\s.-]+(\d{1,2})(?:st|nd|rd|th)?(?:\s*,\s*|\s+)(\d{2}|\d{4})$"
)
_WHOLE_INT_STR_RE = re.compile(r"^[+-]?\d+$")
_EXCEL_FLOAT_STR_RE = re.compile(r"^\d+\.0+$")

_SCI_NOTATION_RE = re.compile(r"^[+-]?\d+(?:[.,]\d+)?[eE][+-]?\d+$")
_CURRENCY_CODE_RE = re.compile(r"\b(?:USD|EUR|GBP|INR|CAD|AUD|CHF|JPY)\b", re.IGNORECASE)
_CURRENCY_SYMBOL_RE = re.compile(r"[$€£¥₹]")
_DIGITS_ONLY_RE = re.compile(r"^\d+$")
_ZERO_PADDED_RE = re.compile(r"^0\d+$")

_PHONE_ALLOWED_CHARS_RE = re.compile(r"^[+\d\s().-]+$")
_US_THOUSANDS_RE = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_US_PLAIN_RE = re.compile(r"^\d+(?:\.\d+)?$")
_EU_THOUSANDS_RE = re.compile(r"^\d{1,3}(?:\.\d{3})+(?:,\d+)?$")
_EU_PLAIN_RE = re.compile(r"^\d+(?:,\d+)?$")
_SPACE_THOUSANDS_RE = re.compile(r"^\d{1,3}(?: \d{3})+(?:[.,]\d+)?$")

_UNIX_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)
_EXCEL_EPOCH = date(1899, 12, 30)
_TWO_DP = Decimal("0.01")


def _make_flag(row_index: int, column: str, reason_code: str) -> dict[str, Any]:
    return {
        "row_index": int(row_index),
        "column": str(column),
        "reason_code": str(reason_code),
    }


def _collapse_unicode_spaces(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", text)
    normalized_chars = [
        " " if (ch.isspace() or unicodedata.category(ch) == "Zs") else ch for ch in nfkc
    ]
    return re.sub(r" +", " ", "".join(normalized_chars)).strip()


def _is_null_value(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, float):
        return not math.isfinite(value) and math.isnan(value)
    if isinstance(value, str):
        return _collapse_unicode_spaces(value).lower() in NULL_TOKENS
    return False


def _expand_two_digit_year(raw_year: str) -> int | None:
    if len(raw_year) == 4:
        return int(raw_year)
    if len(raw_year) == 2:
        yy = int(raw_year)
        return (2000 + yy) if yy <= 69 else (1900 + yy)
    return None


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _classify_numeric_epoch_or_excel(value: Any) -> tuple[str, int | float | None]:
    """Return ('excel', int_serial), ('epoch_s', float_ts), ('epoch_ms', float_ts), or ('none', None)."""
    if isinstance(value, bool):
        return "none", None

    num_val: float | int | None = None
    is_whole_int = False

    if isinstance(value, int):
        num_val = value
        is_whole_int = True
    elif isinstance(value, float):
        if not math.isfinite(value):
            return "none", None
        num_val = value
        is_whole_int = value.is_integer()
    elif isinstance(value, str):
        cleaned = _collapse_unicode_spaces(value)
        if not cleaned:
            return "none", None
        if _WHOLE_INT_STR_RE.fullmatch(cleaned):
            # Reject zero-padded strings like '05018159083' from numeric epoch/Excel interpretation.
            if len(cleaned) > 1 and cleaned.lstrip("+-").startswith("0"):
                return "none", None
            num_val = int(cleaned)
            is_whole_int = True
        elif _EXCEL_FLOAT_STR_RE.fullmatch(cleaned):
            num_val = int(cleaned.split(".", 1)[0])
            is_whole_int = True

    if num_val is None:
        return "none", None

    if is_whole_int and 20_000 <= int(num_val) <= 60_000:
        return "excel", int(num_val)
    if 100_000_000 <= num_val < 10_000_000_000:
        return "epoch_s", num_val
    if 100_000_000_000 <= num_val < 100_000_000_000_000:
        return "epoch_ms", num_val
    return "none", None


def parse_dates(
    values: Sequence[Any],
    *,
    column: str = "",
) -> tuple[list[date | None], list[dict[str, Any]]]:
    """Parse mixed dates (ISO, delimited a/b/YYYY via column evidence, named months, epochs, Excel serials) into datetime.date objects and flags."""
    items = list(values)
    flags: list[dict[str, Any]] = []

    non_null_count = 0
    numeric_candidate_count = 0
    dmy_evidence = 0
    mdy_evidence = 0

    for val in items:
        if _is_null_value(val):
            continue
        non_null_count += 1
        kind, _ = _classify_numeric_epoch_or_excel(val)
        if kind in ("excel", "epoch_s", "epoch_ms"):
            numeric_candidate_count += 1
        elif isinstance(val, str):
            text = _collapse_unicode_spaces(val)
            ab_match = _AB_YYYY_RE.fullmatch(text)
            if ab_match:
                first_part = int(ab_match.group(1))
                second_part = int(ab_match.group(3))
                if first_part > 12 and 1 <= second_part <= 12:
                    dmy_evidence += 1
                elif second_part > 12 and 1 <= first_part <= 12:
                    mdy_evidence += 1

    mostly_numeric = non_null_count > 0 and (numeric_candidate_count / non_null_count) >= 0.5
    if dmy_evidence > 0 and mdy_evidence == 0:
        inferred_ab_order: str | None = "DMY"
    elif mdy_evidence > 0 and dmy_evidence == 0:
        inferred_ab_order = "MDY"
    else:
        inferred_ab_order = None

    parsed: list[date | None] = []
    for idx, val in enumerate(items):
        if _is_null_value(val):
            parsed.append(None)
            continue

        if isinstance(val, bool):
            parsed.append(None)
            flags.append(_make_flag(idx, column, "INVALID_DATE"))
            continue

        if isinstance(val, datetime):
            parsed.append(val.date())
            continue

        if isinstance(val, date):
            parsed.append(val)
            continue

        num_kind, num_val = _classify_numeric_epoch_or_excel(val)
        if num_kind == "excel" and num_val is not None:
            if mostly_numeric:
                parsed.append(_EXCEL_EPOCH + timedelta(days=int(num_val)))
            else:
                parsed.append(None)
                flags.append(_make_flag(idx, column, "INVALID_DATE"))
            continue

        if num_kind == "epoch_s" and num_val is not None:
            try:
                parsed.append((_UNIX_EPOCH_UTC + timedelta(seconds=float(num_val))).date())
            except (OverflowError, OSError, ValueError):
                parsed.append(None)
                flags.append(_make_flag(idx, column, "INVALID_DATE"))
            continue

        if num_kind == "epoch_ms" and num_val is not None:
            try:
                secs = Decimal(str(num_val)) / Decimal("1000")
                parsed.append((_UNIX_EPOCH_UTC + timedelta(seconds=float(secs))).date())
            except (OverflowError, OSError, ValueError, InvalidOperation):
                parsed.append(None)
                flags.append(_make_flag(idx, column, "INVALID_DATE"))
            continue

        if not isinstance(val, str):
            parsed.append(None)
            flags.append(_make_flag(idx, column, "INVALID_DATE"))
            continue

        text = _collapse_unicode_spaces(val)

        iso_match = _ISO_DATE_RE.fullmatch(text)
        if iso_match:
            dt = _safe_date(int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3)))
            if dt is not None:
                parsed.append(dt)
            else:
                parsed.append(None)
                flags.append(_make_flag(idx, column, "INVALID_DATE"))
            continue

        ymd_match = _YMD_DELIM_RE.fullmatch(text)
        if ymd_match:
            dt = _safe_date(int(ymd_match.group(1)), int(ymd_match.group(3)), int(ymd_match.group(4)))
            if dt is not None:
                parsed.append(dt)
            else:
                parsed.append(None)
                flags.append(_make_flag(idx, column, "INVALID_DATE"))
            continue

        dmy_name_match = _DMY_MONTH_NAME_RE.fullmatch(text)
        if dmy_name_match:
            month_num = _MONTH_MAP.get(dmy_name_match.group(2).lower())
            year_num = _expand_two_digit_year(dmy_name_match.group(3))
            if month_num is not None and year_num is not None:
                dt = _safe_date(year_num, month_num, int(dmy_name_match.group(1)))
                if dt is not None:
                    parsed.append(dt)
                    continue

        mdy_name_match = _MDY_MONTH_NAME_RE.fullmatch(text)
        if mdy_name_match:
            month_num = _MONTH_MAP.get(mdy_name_match.group(1).lower())
            year_num = _expand_two_digit_year(mdy_name_match.group(3))
            if month_num is not None and year_num is not None:
                dt = _safe_date(year_num, month_num, int(mdy_name_match.group(2)))
                if dt is not None:
                    parsed.append(dt)
                    continue

        ab_match = _AB_YYYY_RE.fullmatch(text)
        if ab_match:
            a = int(ab_match.group(1))
            b = int(ab_match.group(3))
            y = int(ab_match.group(4))

            if a > 12 and 1 <= b <= 12:
                dt = _safe_date(y, b, a)
                if dt is not None:
                    parsed.append(dt)
                else:
                    parsed.append(None)
                    flags.append(_make_flag(idx, column, "INVALID_DATE"))
                continue

            if b > 12 and 1 <= a <= 12:
                dt = _safe_date(y, a, b)
                if dt is not None:
                    parsed.append(dt)
                else:
                    parsed.append(None)
                    flags.append(_make_flag(idx, column, "INVALID_DATE"))
                continue

            if a <= 12 and b <= 12:
                if inferred_ab_order == "DMY":
                    dt = _safe_date(y, b, a)
                    if dt is not None:
                        parsed.append(dt)
                    else:
                        parsed.append(None)
                        flags.append(_make_flag(idx, column, "INVALID_DATE"))
                elif inferred_ab_order == "MDY":
                    dt = _safe_date(y, a, b)
                    if dt is not None:
                        parsed.append(dt)
                    else:
                        parsed.append(None)
                        flags.append(_make_flag(idx, column, "INVALID_DATE"))
                else:
                    parsed.append(None)
                    flags.append(_make_flag(idx, column, "AMBIGUOUS_DATE"))
                continue

        parsed.append(None)
        flags.append(_make_flag(idx, column, "INVALID_DATE"))

    return parsed, flags


def _prepare_money_token(
    raw: str,
    default_currency: str | None,
) -> tuple[str | None, bool, str | None]:
    """Return (core_numeric_str, is_negative, currency_hint) or (None, False, None) if malformed."""
    text = _collapse_unicode_spaces(raw)
    if not text:
        return None, False, None

    currency_hint: str | None = None
    if "$" in text or re.search(r"\bUSD\b", text, re.IGNORECASE):
        currency_hint = "US"
    elif "€" in text or re.search(r"\bEUR\b", text, re.IGNORECASE):
        currency_hint = "EU"

    if default_currency:
        escaped = re.escape(default_currency.strip())
        if escaped:
            text = re.sub(rf"(?i)\b{escaped}\b", "", text)

    text = _CURRENCY_CODE_RE.sub("", text)
    text = _CURRENCY_SYMBOL_RE.sub("", text).strip()

    negative = False
    if text.startswith("(") and text.endswith(")"):
        inner = text[1:-1].strip()
        if not inner or inner.startswith("-") or inner.endswith("-") or "(" in inner or ")" in inner:
            return None, False, None
        negative = True
        text = inner
    elif "(" in text or ")" in text:
        return None, False, None

    if text.endswith("-"):
        if negative or text.startswith("-"):
            return None, False, None
        negative = True
        text = text[:-1].strip()
    elif text.startswith("-"):
        if negative:
            return None, False, None
        negative = True
        text = text[1:].strip()
    elif text.startswith("+"):
        text = text[1:].strip()

    if not text:
        return None, False, None

    return text, negative, currency_hint


def _classify_money_style_vote(core: str) -> str | None:
    """Return 'US', 'EU', or None for a pre-cleaned unsigned money core string."""
    if _SCI_NOTATION_RE.fullmatch(core):
        if "," in core and "." not in core:
            return "EU"
        return "US"

    if " " in core:
        if "," in core and "." not in core:
            return "EU"
        if "." in core and "," not in core:
            return "US"
        return None

    has_dot = "." in core
    has_comma = "," in core

    if has_dot and has_comma:
        return "US" if core.rfind(".") > core.rfind(",") else "EU"

    if has_dot:
        dot_count = core.count(".")
        if dot_count > 1:
            return "EU"
        frac = core.split(".", 1)[1]
        if len(frac) != 3:
            return "US"
        return None

    if has_comma:
        comma_count = core.count(",")
        if comma_count > 1:
            return "US"
        frac = core.split(",", 1)[1]
        if len(frac) != 3:
            return "EU"
        return None

    return None


def _parse_money_core_with_style(core: str, negative: bool, style: str) -> Decimal | None:
    if _SCI_NOTATION_RE.fullmatch(core):
        normalized_sci = core.replace(",", ".") if style == "EU" and "," in core else core
        if "," in normalized_sci:
            return None
        try:
            d = Decimal(normalized_sci)
        except InvalidOperation:
            return None
        return -d if negative else d

    if " " in core:
        if not _SPACE_THOUSANDS_RE.fullmatch(core):
            return None
        compact = core.replace(" ", "")
        if "," in compact and "." not in compact:
            if style != "EU":
                return None
            compact = compact.replace(",", ".")
        elif "." in compact and "," not in compact:
            if style != "US":
                return None
        else:
            return None
        try:
            d = Decimal(compact)
        except InvalidOperation:
            return None
        return -d if negative else d

    if style == "US":
        if not (_US_PLAIN_RE.fullmatch(core) or _US_THOUSANDS_RE.fullmatch(core)):
            return None
        normalized = core.replace(",", "")
    else:
        if not (_EU_PLAIN_RE.fullmatch(core) or _EU_THOUSANDS_RE.fullmatch(core)):
            return None
        normalized = core.replace(".", "").replace(",", ".")

    try:
        d = Decimal(normalized)
    except InvalidOperation:
        return None
    return -d if negative else d


def parse_money(
    values: Sequence[Any],
    default_currency: str | None = None,
    *,
    quantize_2dp: bool = False,
    column: str = "",
) -> tuple[list[Decimal | None], list[dict[str, Any]]]:
    """Parse monetary strings or numbers into Decimal using column-level decimal separator inference and optional ROUND_HALF_UP 2dp quantization."""
    items = list(values)
    flags: list[dict[str, Any]] = []

    us_votes = 0
    eu_votes = 0
    currency_us_hints = 0
    currency_eu_hints = 0
    has_comma_only_3dp = False

    prepared: list[tuple[str, Any]] = []
    for val in items:
        if _is_null_value(val):
            prepared.append(("null", None))
            continue
        if isinstance(val, bool):
            prepared.append(("invalid", None))
            continue
        if isinstance(val, (int, float, Decimal)):
            if isinstance(val, Decimal):
                if not val.is_finite():
                    prepared.append(("invalid", None))
                else:
                    prepared.append(("decimal", val))
            elif isinstance(val, float) and not math.isfinite(val):
                prepared.append(("invalid", None))
            else:
                prepared.append(("decimal", Decimal(str(val))))
            continue
        if not isinstance(val, str):
            prepared.append(("invalid", None))
            continue

        core, neg, cur_hint = _prepare_money_token(val, default_currency)
        if core is None:
            prepared.append(("invalid", None))
            continue
        prepared.append(("str", (core, neg, cur_hint)))

        vote = _classify_money_style_vote(core)
        if vote == "US":
            us_votes += 1
        elif vote == "EU":
            eu_votes += 1
        elif "," in core and "." not in core:
            has_comma_only_3dp = True

        if cur_hint == "US":
            currency_us_hints += 1
        elif cur_hint == "EU":
            currency_eu_hints += 1

    if us_votes > 0 and eu_votes == 0:
        column_style: str | None = "US"
    elif eu_votes > 0 and us_votes == 0:
        column_style = "EU"
    elif us_votes == 0 and eu_votes == 0:
        if default_currency and default_currency.strip().upper() == "EUR":
            column_style = "EU"
        elif currency_eu_hints > 0 and currency_us_hints == 0:
            column_style = "EU"
        elif currency_us_hints > 0 and currency_eu_hints == 0:
            column_style = "US"
        elif has_comma_only_3dp:
            column_style = None
        else:
            column_style = "US"
    else:
        column_style = None

    parsed: list[Decimal | None] = []
    for idx, (kind, payload) in enumerate(prepared):
        if kind == "null":
            parsed.append(None)
            continue
        if kind == "invalid":
            parsed.append(None)
            flags.append(_make_flag(idx, column, "INVALID_MONEY"))
            continue
        if kind == "decimal":
            dec_val = payload.quantize(_TWO_DP, rounding=ROUND_HALF_UP) if quantize_2dp else payload
            parsed.append(dec_val)
            continue

        core, neg, cur_hint = payload
        item_vote = _classify_money_style_vote(core)
        effective_style = item_vote or column_style or cur_hint
        if effective_style is None:
            parsed.append(None)
            flags.append(_make_flag(idx, column, "INVALID_MONEY"))
            continue

        dec_val = _parse_money_core_with_style(core, neg, effective_style)
        if dec_val is None or not dec_val.is_finite():
            parsed.append(None)
            flags.append(_make_flag(idx, column, "INVALID_MONEY"))
            continue

        if quantize_2dp:
            dec_val = dec_val.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
        parsed.append(dec_val)

    return parsed, flags


def normalize_nulls(
    values: Sequence[Any],
    *,
    column: str = "",
) -> tuple[list[Any], list[dict[str, Any]]]:
    """Convert empty, whitespace-only, and standard null-token variants to None while preserving non-null values."""
    del column
    out = [None if _is_null_value(val) else val for val in values]
    return out, []


def parse_bool(
    values: Sequence[Any],
    *,
    column: str = "",
) -> tuple[list[bool | None], list[dict[str, Any]]]:
    """Parse boolean spellings (true/false, t/f, yes/no, y/n, 1/0, on/off, active/inactive, ja/nein) into bool or None with UNKNOWN_BOOL flags."""
    out: list[bool | None] = []
    flags: list[dict[str, Any]] = []

    for idx, val in enumerate(values):
        if _is_null_value(val):
            out.append(None)
            continue
        if isinstance(val, bool):
            out.append(val)
            continue
        if isinstance(val, int):
            if val == 1:
                out.append(True)
            elif val == 0:
                out.append(False)
            else:
                out.append(None)
                flags.append(_make_flag(idx, column, "UNKNOWN_BOOL"))
            continue
        if isinstance(val, float):
            if val == 1.0:
                out.append(True)
            elif val == 0.0:
                out.append(False)
            else:
                out.append(None)
                flags.append(_make_flag(idx, column, "UNKNOWN_BOOL"))
            continue
        if isinstance(val, str):
            token = _collapse_unicode_spaces(val).lower()
            if token in _TRUE_TOKENS:
                out.append(True)
            elif token in _FALSE_TOKENS:
                out.append(False)
            else:
                out.append(None)
                flags.append(_make_flag(idx, column, "UNKNOWN_BOOL"))
            continue

        out.append(None)
        flags.append(_make_flag(idx, column, "UNKNOWN_BOOL"))

    return out, flags


def normalize_text(
    values: Sequence[Any],
    *,
    column: str = "",
) -> tuple[list[str | None], list[dict[str, Any]]]:
    """Apply NFKC normalization, convert NBSP and unicode spaces to ASCII space, collapse space runs, and strip."""
    out: list[str | None] = []
    flags: list[dict[str, Any]] = []

    for idx, val in enumerate(values):
        if val is None:
            out.append(None)
            continue
        if isinstance(val, str):
            out.append(_collapse_unicode_spaces(val))
            continue
        if isinstance(val, (int, float, Decimal)) and not isinstance(val, bool):
            if isinstance(val, float) and not math.isfinite(val):
                out.append(None)
                flags.append(_make_flag(idx, column, "INVALID_TEXT"))
            else:
                out.append(str(val))
            continue
        if isinstance(val, bool):
            out.append("true" if val else "false")
            continue

        out.append(None)
        flags.append(_make_flag(idx, column, "INVALID_TEXT"))

    return out, flags


def normalize_phone(
    values: Sequence[Any],
    default_country_code: str = "91",
    *,
    column: str = "",
) -> tuple[list[str | None], list[dict[str, Any]]]:
    """Normalize phones to E.164 strings (+<cc><digits>) and flag lossy scientific-notation or invalid values without inventing digits."""
    cc = re.sub(r"\D", "", str(default_country_code or "91")) or "91"
    out: list[str | None] = []
    flags: list[dict[str, Any]] = []

    for idx, val in enumerate(values):
        if _is_null_value(val):
            out.append(None)
            continue
        if isinstance(val, bool):
            out.append(None)
            flags.append(_make_flag(idx, column, "INVALID_PHONE"))
            continue
        if isinstance(val, float):
            text_repr = str(val)
            if (
                not math.isfinite(val)
                or "e" in text_repr.lower()
                or (abs(val) >= 1e10 and int(val) % 100_000 == 0)
                or not val.is_integer()
            ):
                out.append(None)
                flags.append(_make_flag(idx, column, "LOSSY_SCI_NOTATION"))
                continue
            raw_str = str(int(val))
        elif isinstance(val, int):
            if val < 0:
                out.append(None)
                flags.append(_make_flag(idx, column, "INVALID_PHONE"))
                continue
            raw_str = str(val)
        elif isinstance(val, str):
            raw_str = _collapse_unicode_spaces(val)
        else:
            out.append(None)
            flags.append(_make_flag(idx, column, "INVALID_PHONE"))
            continue

        if _SCI_NOTATION_RE.fullmatch(raw_str):
            out.append(None)
            flags.append(_make_flag(idx, column, "LOSSY_SCI_NOTATION"))
            continue

        if not _PHONE_ALLOWED_CHARS_RE.fullmatch(raw_str):
            out.append(None)
            flags.append(_make_flag(idx, column, "INVALID_PHONE"))
            continue

        has_plus = raw_str.startswith("+")
        if "+" in raw_str[1:]:
            out.append(None)
            flags.append(_make_flag(idx, column, "INVALID_PHONE"))
            continue

        digits = re.sub(r"\D", "", raw_str)
        if not digits:
            out.append(None)
            flags.append(_make_flag(idx, column, "INVALID_PHONE"))
            continue

        if has_plus:
            if digits.startswith("0") or not (8 <= len(digits) <= 15):
                out.append(None)
                flags.append(_make_flag(idx, column, "INVALID_PHONE"))
                continue
            out.append(f"+{digits}")
            continue

        if len(digits) == 11 and digits.startswith("0"):
            e164_digits = f"{cc}{digits[1:]}"
            if 8 <= len(e164_digits) <= 15:
                out.append(f"+{e164_digits}")
            else:
                out.append(None)
                flags.append(_make_flag(idx, column, "INVALID_PHONE"))
            continue

        if len(digits) == 10 and not digits.startswith("0"):
            e164_digits = f"{cc}{digits}"
            if 8 <= len(e164_digits) <= 15:
                out.append(f"+{e164_digits}")
            else:
                out.append(None)
                flags.append(_make_flag(idx, column, "INVALID_PHONE"))
            continue

        if digits.startswith(cc) and len(digits) == len(cc) + 10 and 8 <= len(digits) <= 15:
            out.append(f"+{digits}")
            continue

        out.append(None)
        flags.append(_make_flag(idx, column, "INVALID_PHONE"))

    return out, flags


def restore_id_padding(
    values: Sequence[Any],
    *,
    column: str = "",
) -> tuple[list[Any], list[dict[str, Any]]]:
    """Left-pad shorter all-digit IDs to length L only if >=30% of values are zero-padded strings of length L, otherwise flag PADDING_UNKNOWN."""
    items = list(values)
    flags: list[dict[str, Any]] = []

    non_null_count = 0
    zero_padded_counts: Counter[int] = Counter()
    all_digit_lengths: list[int] = []
    parsed_digits: list[str | None] = []

    for val in items:
        if _is_null_value(val):
            parsed_digits.append(None)
            continue
        non_null_count += 1
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            digit_str = str(val)
            parsed_digits.append(digit_str)
            all_digit_lengths.append(len(digit_str))
        elif isinstance(val, str):
            text = _collapse_unicode_spaces(val)
            if _DIGITS_ONLY_RE.fullmatch(text):
                parsed_digits.append(text)
                all_digit_lengths.append(len(text))
                if len(text) >= 2 and _ZERO_PADDED_RE.fullmatch(text):
                    zero_padded_counts[len(text)] += 1
            else:
                parsed_digits.append(None)
        else:
            parsed_digits.append(None)

    if non_null_count == 0:
        return [None if _is_null_value(v) else v for v in items], []

    target_length: int | None = None
    best_count = 0
    for width, count in zero_padded_counts.items():
        if (count / non_null_count) >= 0.30 and (
            count > best_count or (count == best_count and (target_length is None or width > target_length))
        ):
            target_length = width
            best_count = count

    if target_length is not None:
        out: list[Any] = []
        for idx, val in enumerate(items):
            if _is_null_value(val):
                out.append(None)
                continue
            dstr = parsed_digits[idx]
            if dstr is not None and len(dstr) <= target_length:
                out.append(dstr.zfill(target_length))
            else:
                out.append(_collapse_unicode_spaces(val) if isinstance(val, str) else val)
        return out, []

    if all_digit_lengths:
        min_len = min(all_digit_lengths)
        max_len = max(all_digit_lengths)
        if min_len < max_len:
            out_unchanged: list[Any] = []
            for idx, val in enumerate(items):
                if _is_null_value(val):
                    out_unchanged.append(None)
                    continue
                dstr = parsed_digits[idx]
                if dstr is not None and len(dstr) < max_len:
                    flags.append(_make_flag(idx, column, "PADDING_UNKNOWN"))
                out_unchanged.append(_collapse_unicode_spaces(val) if isinstance(val, str) else val)
            return out_unchanged, flags

    return [
        None if _is_null_value(val) else (_collapse_unicode_spaces(val) if isinstance(val, str) else val)
        for val in items
    ], []


def coalesce(
    *columns: Sequence[Any],
    column: str = "",
) -> tuple[list[Any], list[dict[str, Any]]]:
    """Return the first non-null value per row across columns and flag COALESCE_CONFLICT when multiple columns hold differing non-null values."""
    if not columns:
        return [], []

    cols = [list(c) for c in columns]
    expected_len = len(cols[0])
    for col in cols[1:]:
        if len(col) != expected_len:
            raise ValueError("All columns passed to coalesce() must have equal length.")

    out: list[Any] = []
    flags: list[dict[str, Any]] = []

    for idx in range(expected_len):
        chosen: Any = None
        chosen_is_set = False
        has_conflict = False

        for col in cols:
            candidate = col[idx]
            if _is_null_value(candidate):
                continue
            if not chosen_is_set:
                chosen = candidate
                chosen_is_set = True
            elif not has_conflict:
                bool_mismatch = isinstance(candidate, bool) != isinstance(chosen, bool)
                if bool_mismatch or candidate != chosen:
                    has_conflict = True
                    flags.append(_make_flag(idx, column, "COALESCE_CONFLICT"))

        out.append(chosen)

    return out, flags


__all__ = [
    "coalesce",
    "normalize_nulls",
    "normalize_phone",
    "normalize_text",
    "parse_bool",
    "parse_dates",
    "parse_money",
    "restore_id_padding",
]
