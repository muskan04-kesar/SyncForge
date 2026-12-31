"""Indexed header normalization, deduplication, and duplicate-aware CSV parsing."""

from __future__ import annotations

from collections.abc import Sequence
import csv
from dataclasses import dataclass
import io
import keyword
import re
import unicodedata
from typing import Any

from app.sandbox.sandbox_helpers import _is_null_value
from app.security.llm_gateway import detect_value_pattern_in_header
from app.security.sanitizer import DANGEROUS_BUILTIN_NAMES, FORBIDDEN_KEYS, MAX_IDENTIFIER_LENGTH

_DEDUP_SUFFIX_RE = re.compile(r"^(.+)__([2-9]\d*|1\d+)$")
_EMAIL_VARIANT_RE = re.compile(r"(?:^|(?<=_))e_mail(?:$|(?=_))")
_SEP_RUN_RE = re.compile(r"[-_\s/.|\\]+")
_NON_ALNUM_UNDERSCORE_RE = re.compile(r"[^a-z0-9_]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")


@dataclass(frozen=True)
class HeaderColumn:
    """Column metadata keyed by positional index, raw header, and deduplicated name."""

    index: int
    raw_header: str
    normalized_header: str
    unique_name: str
    sensitive_pattern: str | None = None

    def as_triple(self) -> tuple[int, str, str]:
        """Return the ``(index, raw_header, normalized_header)`` identity triple."""
        return (self.index, self.raw_header, self.normalized_header)


@dataclass(frozen=True)
class ParsedCSVTable:
    """Duplicate-safe tabular parse result keyed by positional index and ``unique_name``."""

    columns: list[HeaderColumn]
    rows: list[dict[str, Any]]
    delimiter: str
    preamble_rows_skipped: int = 0


def decode_text_bytes(raw_bytes: bytes) -> tuple[str, str]:
    """Decode raw CSV/text bytes cleanly across UTF-8-SIG, UTF-8, and Windows-1252."""
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise TypeError("raw_bytes must be bytes.")
    data = bytes(raw_bytes)
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "utf-8-sig"
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("cp1252"), "cp1252"


def _replace_unicode_spaces(text: str) -> str:
    return "".join(
        " " if (ch == "\u00a0" or ch.isspace() or unicodedata.category(ch) == "Zs") else ch
        for ch in text
    )


def strip_dedup_suffix(name: str) -> str:
    """Strip a ``__2``, ``__3``, ... deduplication suffix if present."""
    match = _DEDUP_SUFFIX_RE.fullmatch(name)
    return match.group(1) if match else name


def normalize_header(raw_header: str, *, fallback_index: int | None = None) -> str:
    """Normalize a messy column header via NBSP-to-space, trim, case-fold, and separator unification."""
    if not isinstance(raw_header, str):
        raw_header = str(raw_header or "")

    step = unicodedata.normalize("NFKC", _replace_unicode_spaces(raw_header)).strip()
    step = step.casefold()
    # Fold accented Latin characters (e.g. "Straße" -> "strasse", "März" -> "marz") cleanly to ASCII base.
    step = "".join(
        ch for ch in unicodedata.normalize("NFKD", step) if unicodedata.category(ch) != "Mn"
    )
    step = _SEP_RUN_RE.sub("_", step)
    step = _NON_ALNUM_UNDERSCORE_RE.sub("_", step)
    step = _MULTI_UNDERSCORE_RE.sub("_", step).strip("_")
    step = _EMAIL_VARIANT_RE.sub("email", step)

    if not step:
        if fallback_index is not None:
            return f"col_{fallback_index + 1}"
        return "col"

    if not step[0].isalpha():
        step = f"col_{step}"

    if (
        keyword.iskeyword(step)
        or keyword.issoftkeyword(step)
        or step in FORBIDDEN_KEYS
        or step in DANGEROUS_BUILTIN_NAMES
    ):
        step = f"col_{step}"

    return step[:MAX_IDENTIFIER_LENGTH]


def deduplicate_headers(raw_headers: Sequence[str]) -> list[HeaderColumn]:
    """Build indexed ``HeaderColumn`` entries deduplicating repeated normalized headers as ``name``, ``name__2``, etc."""
    counts: dict[str, int] = {}
    used_unique: set[str] = set()
    columns: list[HeaderColumn] = []

    for idx, raw in enumerate(raw_headers):
        raw_text = raw if isinstance(raw, str) else str(raw or "")
        sensitive_pattern = detect_value_pattern_in_header(raw_text)
        base = (
            f"sensitive_col_{idx + 1}"
            if sensitive_pattern is not None
            else normalize_header(raw_text, fallback_index=idx)
        )
        occ = counts.get(base, 0) + 1
        counts[base] = occ

        if occ == 1 and base not in used_unique:
            unique = base
        else:
            suffix_num = max(2, occ)
            while True:
                suffix = f"__{suffix_num}"
                truncated_base = base[: MAX_IDENTIFIER_LENGTH - len(suffix)]
                candidate = f"{truncated_base}{suffix}"
                if candidate not in used_unique:
                    unique = candidate
                    break
                suffix_num += 1

        used_unique.add(unique)
        columns.append(
            HeaderColumn(
                index=idx,
                raw_header=raw_text,
                normalized_header=base,
                unique_name=unique,
                sensitive_pattern=sensitive_pattern,
            )
        )

    return columns


def _detect_csv_delimiter(clean_text: str) -> str:
    sample_lines = "\n".join(clean_text.splitlines()[:10])
    try:
        dialect = csv.Sniffer().sniff(sample_lines, delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        first_line = clean_text.splitlines()[0] if clean_text.splitlines() else ""
        if ";" in first_line and "," not in first_line:
            return ";"
        if "\t" in first_line and "," not in first_line:
            return "\t"
        return ","


def parse_csv_with_headers(
    csv_text: str,
    *,
    delimiter: str | None = None,
) -> ParsedCSVTable:
    """Parse CSV text preserving every duplicate column via ``(index, raw_header, normalized_header)``."""
    if not isinstance(csv_text, str):
        raise TypeError("csv_text must be a string.")
    clean_text = csv_text.lstrip("\ufeff")
    if not clean_text.strip():
        return ParsedCSVTable(columns=[], rows=[], delimiter=delimiter or ",")

    active_delimiter = delimiter or _detect_csv_delimiter(clean_text)
    reader = csv.reader(io.StringIO(clean_text), delimiter=active_delimiter)
    raw_rows = list(reader)
    if not raw_rows:
        return ParsedCSVTable(columns=[], rows=[], delimiter=active_delimiter)

    # Detect and skip narrow preamble / export-metadata header lines before the real header row.
    header_idx = 0
    probe_widths = [len(r) for r in raw_rows[:30] if any(cell.strip() for cell in r)]
    if probe_widths:
        from collections import Counter

        modal_w, modal_count = Counter(probe_widths).most_common(1)[0]
        if modal_w >= 2 and modal_count >= 3 and len(raw_rows[0]) < modal_w:
            for idx, r in enumerate(raw_rows[:30]):
                if len(r) == modal_w and any(cell.strip() for cell in r):
                    header_idx = idx
                    break

    raw_headers = raw_rows[header_idx]
    columns = deduplicate_headers(raw_headers)
    max_width = max((len(r) for r in raw_rows[header_idx + 1 :]), default=len(columns))
    if max_width > len(columns):
        # Preserve unexpected extra columns past header width instead of losing positional cells.
        extra_raw = [f"extra_col_{i + 1}" for i in range(len(columns), max_width)]
        full_raw = [*raw_headers, *extra_raw]
        columns = deduplicate_headers(full_raw)

    rows: list[dict[str, Any]] = []
    for cells in raw_rows[header_idx + 1 :]:
        if not cells:
            continue
        row_dict: dict[str, Any] = {}
        for col in columns:
            row_dict[col.unique_name] = cells[col.index] if col.index < len(cells) else ""
        rows.append(row_dict)

    return ParsedCSVTable(
        columns=columns,
        rows=rows,
        delimiter=active_delimiter,
        preamble_rows_skipped=header_idx,
    )


def find_duplicate_header_groups(
    columns: Sequence[HeaderColumn],
    rows: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build zero-value structural duplicate-column summaries including per-column null rates."""
    if not columns:
        return []

    by_norm: dict[str, list[HeaderColumn]] = {}
    for col in columns:
        by_norm.setdefault(col.normalized_header, []).append(col)

    total_rows = max(1, len(rows))
    groups: list[dict[str, Any]] = []
    for norm_name, group_cols in by_norm.items():
        if len(group_cols) < 2:
            continue

        col_entries: list[dict[str, Any]] = []
        null_rates: list[float] = []
        pct_parts: list[str] = []

        for col in group_cols:
            if rows:
                null_cnt = sum(
                    1
                    for r in rows
                    if col.unique_name not in r or _is_null_value(r[col.unique_name])
                )
                null_rate = round(null_cnt / total_rows, 4)
            else:
                null_rate = 0.0
            null_rates.append(null_rate)
            pct_parts.append(f"{round(null_rate * 100)}%")
            safe_raw_header = (
                f"[REDACTED_HEADER_col_{col.index + 1}]"
                if col.sensitive_pattern
                else "".join(
                    ch
                    for ch in col.raw_header
                    if (ord(ch) >= 32 and ord(ch) != 127 and unicodedata.category(ch) != "Cf")
                )
            )
            col_entries.append(
                {
                    "index": col.index,
                    "raw_header": safe_raw_header,
                    "unique_name": col.unique_name,
                    "null_rate": null_rate,
                }
            )

        summary = (
            f"normalized header {norm_name} appears {len(group_cols)}x, "
            f"null rates {' / '.join(pct_parts)}"
        )
        groups.append(
            {
                "normalized_header": norm_name,
                "occurrences": len(group_cols),
                "columns": col_entries,
                "null_rates": null_rates,
                "summary": summary,
            }
        )

    return groups


def find_sensitive_headers(columns: Sequence[HeaderColumn]) -> list[dict[str, Any]]:
    """Return zero-value descriptors for headers matching sensitive value patterns."""
    flagged: list[dict[str, Any]] = []
    for col in columns:
        if col.sensitive_pattern:
            flagged.append(
                {
                    "index": col.index,
                    "safe_column": col.unique_name,
                    "reason_code": col.sensitive_pattern,
                }
            )
    return flagged
