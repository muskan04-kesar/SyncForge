"""HMAC-SHA256 signed connector tokens binding verified code, entrypoint, schema, and expiry."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import json
import time

DEFAULT_CONNECTOR_TOKEN_TTL_SECONDS = 7200  # 2 hours
MAX_CONNECTOR_TOKEN_LENGTH = 2048
_TOKEN_VERSION = 1


class ConnectorTokenError(ValueError):
    """Raised fail-closed when a /test-sandbox connector token is missing, invalid, or expired."""

    def __init__(self, message: str, *, reason: str = "invalid_token") -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason


@dataclass(frozen=True)
class ConnectorTokenClaims:
    """Verified claims extracted from a SyncForge signed connector token."""

    code_sha256: str
    entrypoint: str
    schema_fingerprint: str
    exp: int


def compute_code_sha256(code: str) -> str:
    """Compute the lowercase hex SHA-256 digest of Python source code."""
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    if not isinstance(segment, str) or not segment:
        raise ValueError("Empty base64url segment.")
    padded = segment + ("=" * (-len(segment) % 4))
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def issue_connector_token(
    *,
    code: str,
    entrypoint: str,
    schema_fingerprint: str,
    secret: str,
    ttl_seconds: int = DEFAULT_CONNECTOR_TOKEN_TTL_SECONDS,
    now: float | None = None,
) -> str:
    """Sign a compact HMAC-SHA256 token over sha256(code), entrypoint, schema_fingerprint, and exp."""
    cleaned_secret = secret.strip() if isinstance(secret, str) else ""
    if not cleaned_secret:
        raise ValueError("CONNECTOR_TOKEN_SECRET must be non-empty.")
    if not isinstance(code, str) or not code:
        raise ValueError("code must be a non-empty string.")
    if not isinstance(entrypoint, str) or not entrypoint.strip():
        raise ValueError("entrypoint must be a non-empty string.")
    if not isinstance(schema_fingerprint, str) or not schema_fingerprint.strip():
        raise ValueError("schema_fingerprint must be a non-empty string.")
    if ttl_seconds < 1:
        raise ValueError("ttl_seconds must be >= 1.")

    issued_now = int(time.time() if now is None else now)
    payload = {
        "code_sha256": compute_code_sha256(code),
        "entrypoint": entrypoint.strip(),
        "exp": issued_now + int(ttl_seconds),
        "schema_fingerprint": schema_fingerprint.strip(),
        "v": _TOKEN_VERSION,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
        "utf-8"
    )
    payload_b64 = _b64url_encode(canonical)
    sig = hmac.new(
        cleaned_secret.encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{payload_b64}.{_b64url_encode(sig)}"


def verify_connector_token(
    *,
    token: str | None,
    code: str,
    entrypoint: str,
    secret: str | None,
    expected_schema_fingerprint: str | None = None,
    now: float | None = None,
) -> ConnectorTokenClaims:
    """Verify HMAC-SHA256 signature (constant-time), expiry, entrypoint, and SHA-256(code)."""
    cleaned_secret = secret.strip() if isinstance(secret, str) else ""
    if not cleaned_secret:
        raise ConnectorTokenError(
            "Connector execution is unavailable because CONNECTOR_TOKEN_SECRET is not configured.",
            reason="secret_unconfigured",
        )

    if token is None or not isinstance(token, str) or not token.strip():
        raise ConnectorTokenError(
            "Missing signed connector_token.",
            reason="missing_token",
        )

    raw_token = token.strip()
    if len(raw_token) > MAX_CONNECTOR_TOKEN_LENGTH or raw_token.count(".") != 1:
        raise ConnectorTokenError(
            "Malformed connector_token format.",
            reason="malformed_token",
        )

    payload_b64, sig_b64 = raw_token.split(".", 1)
    try:
        actual_sig = _b64url_decode(sig_b64)
        payload_bytes = _b64url_decode(payload_b64)
    except Exception as exc:
        raise ConnectorTokenError(
            "Malformed connector_token encoding.",
            reason="malformed_token",
        ) from exc

    expected_sig = hmac.new(
        cleaned_secret.encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()

    if len(actual_sig) != len(expected_sig) or not hmac.compare_digest(actual_sig, expected_sig):
        raise ConnectorTokenError(
            "Invalid connector_token signature.",
            reason="invalid_signature",
        )

    try:
        claims_raw = json.loads(payload_bytes.decode("utf-8"))
    except Exception as exc:
        raise ConnectorTokenError(
            "Malformed connector_token payload.",
            reason="malformed_token",
        ) from exc

    if not isinstance(claims_raw, dict):
        raise ConnectorTokenError("Malformed connector_token claims.", reason="malformed_token")

    if claims_raw.get("v") != _TOKEN_VERSION:
        raise ConnectorTokenError("Unsupported connector_token version.", reason="malformed_token")

    code_sha256 = claims_raw.get("code_sha256")
    tok_entrypoint = claims_raw.get("entrypoint")
    schema_fingerprint = claims_raw.get("schema_fingerprint")
    exp_val = claims_raw.get("exp")

    if (
        not isinstance(code_sha256, str)
        or len(code_sha256) != 64
        or not isinstance(tok_entrypoint, str)
        or not tok_entrypoint
        or not isinstance(schema_fingerprint, str)
        or not schema_fingerprint
        or isinstance(exp_val, bool)
        or not isinstance(exp_val, int)
    ):
        raise ConnectorTokenError("Incomplete connector_token claims.", reason="malformed_token")

    current_ts = time.time() if now is None else float(now)
    if current_ts >= float(exp_val):
        raise ConnectorTokenError(
            "Signed connector_token has expired; re-synthesize the connector to continue.",
            reason="token_expired",
        )

    if not hmac.compare_digest(tok_entrypoint, entrypoint):
        raise ConnectorTokenError(
            "Connector entrypoint does not match signed token.",
            reason="entrypoint_mismatch",
        )

    if expected_schema_fingerprint is not None and not hmac.compare_digest(
        schema_fingerprint, expected_schema_fingerprint
    ):
        raise ConnectorTokenError(
            "Connector schema fingerprint does not match signed token.",
            reason="schema_mismatch",
        )

    actual_code_sha256 = compute_code_sha256(code)
    if not hmac.compare_digest(actual_code_sha256, code_sha256):
        raise ConnectorTokenError(
            "Submitted code does not match the verified connector signature.",
            reason="code_hash_mismatch",
        )

    return ConnectorTokenClaims(
        code_sha256=code_sha256,
        entrypoint=tok_entrypoint,
        schema_fingerprint=schema_fingerprint,
        exp=exp_val,
    )


__all__ = [
    "ConnectorTokenClaims",
    "ConnectorTokenError",
    "DEFAULT_CONNECTOR_TOKEN_TTL_SECONDS",
    "compute_code_sha256",
    "issue_connector_token",
    "verify_connector_token",
]
