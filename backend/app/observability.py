"""Structured JSON telemetry helpers preparing metrics for OpenTelemetry export.

All records are emitted as single-line JSON on ``syncforge.telemetry`` and must
never include raw customer cell values, raw prompt text, or unhashed client IPs.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
from typing import Any

TELEMETRY_LOGGER = logging.getLogger("syncforge.telemetry")


def hash_client_identifier(client_ip: str | None) -> str:
    """Return a non-reversible short digest for client-keyed logs."""
    raw = (client_ip or "unknown").strip() or "unknown"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def emit_telemetry_event(
    event: str,
    *,
    level: int = logging.INFO,
    attributes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Emit a structured JSON log record shaped cleanly for OTel attribute mapping."""
    record: dict[str, Any] = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "event": event,
        "attributes": dict(attributes or {}),
    }
    TELEMETRY_LOGGER.log(level, json.dumps(record, sort_keys=True, ensure_ascii=True, default=str))
    return record


__all__ = [
    "TELEMETRY_LOGGER",
    "emit_telemetry_event",
    "hash_client_identifier",
]
