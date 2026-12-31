"""Tabular and header ingestion utilities for SyncForge."""

from app.ingestion.headers import (
    HeaderColumn,
    ParsedCSVTable,
    deduplicate_headers,
    find_duplicate_header_groups,
    find_sensitive_headers,
    normalize_header,
    parse_csv_with_headers,
    strip_dedup_suffix,
)

__all__ = [
    "HeaderColumn",
    "ParsedCSVTable",
    "deduplicate_headers",
    "find_duplicate_header_groups",
    "find_sensitive_headers",
    "normalize_header",
    "parse_csv_with_headers",
    "strip_dedup_suffix",
]
