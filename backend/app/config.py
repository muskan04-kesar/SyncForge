"""Application configuration loaded via Pydantic BaseSettings."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import ipaddress
import json
from pathlib import Path
import re
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[1]

DEFAULT_SANDBOX_IMAGE_DIGEST = (
    "syncforge-sandbox@sha256:d35cff2b012953b1a156d9f5a84e4149df3a8dbd69bbea0c28517ae1f01bce8b"
)
_DIGEST_PINNED_IMAGE_RE = re.compile(r"(?:^sha256:[a-f0-9]{64}$|@sha256:[a-f0-9]{64}$)")
_SANDBOX_RUNTIME_RE = re.compile(r"^[a-zA-Z0-9_-]{0,32}$")

DEFAULT_MODEL_PRICING_JSON = json.dumps(
    {
        "gemini-2.5-flash": {"input_per_1m_usd": "0.30", "output_per_1m_usd": "2.50"},
        "gemini-2.5-pro": {"input_per_1m_usd": "1.25", "output_per_1m_usd": "10.00"},
        "gemini-2.0-flash": {"input_per_1m_usd": "0.10", "output_per_1m_usd": "0.40"},
        "default": {"input_per_1m_usd": "0.30", "output_per_1m_usd": "2.50"},
    }
)


class Settings(BaseSettings):
    """Runtime settings for SyncForge API, LLM synthesis, quotas, and CORS."""

    model_config = SettingsConfigDict(
        env_file=(str(BACKEND_DIR / ".env"), ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_env: Literal["production", "development", "dev", "prod", "test"] = Field(
        default="production",
        alias="APP_ENV",
    )
    gemini_api_key: SecretStr | None = Field(default=None, alias="GEMINI_API_KEY")
    llm_mode: Literal["gemini", "deterministic"] = Field(
        default="gemini",
        alias="LLM_MODE",
    )
    gemini_model: str = Field(default="gemini-2.5-flash", alias="GEMINI_MODEL")
    llm_temperature: float = Field(default=0.0, ge=0.0, le=1.0, alias="LLM_TEMPERATURE")
    max_synthesis_retries: int = Field(
        default=3,
        ge=1,
        le=3,
        alias="MAX_SYNTHESIS_RETRIES",
    )
    sandbox_timeout_seconds: float = Field(
        default=5.0,
        ge=0.1,
        le=15.0,
        alias="SANDBOX_TIMEOUT_SECONDS",
    )
    sandbox_image: str = Field(
        default=DEFAULT_SANDBOX_IMAGE_DIGEST,
        alias="SANDBOX_IMAGE",
    )
    sandbox_require_digest: bool = Field(
        default=False,
        alias="SANDBOX_REQUIRE_DIGEST",
    )
    sandbox_runtime: str = Field(
        default="",
        alias="SANDBOX_RUNTIME",
    )
    sandbox_mount_helpers: bool = Field(
        default=True,
        alias="SANDBOX_MOUNT_HELPERS",
    )
    sandbox_runner_url: str = Field(
        default="",
        alias="SANDBOX_RUNNER_URL",
    )
    sandbox_runner_token: SecretStr | None = Field(
        default=None,
        alias="SANDBOX_RUNNER_TOKEN",
    )
    runner_max_concurrency: int = Field(
        default=2,
        ge=1,
        le=64,
        alias="RUNNER_MAX_CONCURRENCY",
    )
    runner_queue_timeout_seconds: float = Field(
        default=0.0,
        ge=0.0,
        le=30.0,
        alias="RUNNER_QUEUE_TIMEOUT_SECONDS",
    )
    test_sandbox_enabled: bool = Field(
        default=False,
        alias="TEST_SANDBOX_ENABLED",
    )
    connector_token_secret: SecretStr | None = Field(
        default=None,
        alias="CONNECTOR_TOKEN_SECRET",
    )
    connector_token_ttl_seconds: int = Field(
        default=7200,
        ge=60,
        le=86_400,
        alias="CONNECTOR_TOKEN_TTL_SECONDS",
    )
    test_sandbox_rate_limit_max_requests: int = Field(
        default=5,
        ge=1,
        le=1000,
        alias="TEST_SANDBOX_RATE_LIMIT_MAX_REQUESTS",
    )
    test_sandbox_rate_limit_window_seconds: int = Field(
        default=60,
        ge=1,
        le=3600,
        alias="TEST_SANDBOX_RATE_LIMIT_WINDOW_SECONDS",
    )
    test_sandbox_max_concurrency: int = Field(
        default=2,
        ge=1,
        le=64,
        alias="TEST_SANDBOX_MAX_CONCURRENCY",
    )
    test_sandbox_max_client_concurrency: int = Field(
        default=1,
        ge=1,
        le=16,
        alias="TEST_SANDBOX_MAX_CLIENT_CONCURRENCY",
    )
    test_sandbox_max_body_bytes: int = Field(
        default=65_536,
        ge=1024,
        le=1_048_576,
        alias="TEST_SANDBOX_MAX_BODY_BYTES",
    )
    test_sandbox_max_rows: int = Field(
        default=20,
        ge=1,
        le=500,
        alias="TEST_SANDBOX_MAX_ROWS",
    )
    runner_max_request_bytes: int = Field(
        default=1_048_576,
        ge=1024,
        le=10_485_760,
        alias="RUNNER_MAX_REQUEST_BYTES",
    )
    orphan_reaper_interval_seconds: int = Field(
        default=60,
        ge=5,
        le=3600,
        alias="ORPHAN_REAPER_INTERVAL_SECONDS",
    )
    orphan_max_age_seconds: int = Field(
        default=30,
        ge=1,
        le=3600,
        alias="ORPHAN_MAX_AGE_SECONDS",
    )
    rate_limit_max_requests: int = Field(
        default=10,
        ge=1,
        le=1000,
        alias="RATE_LIMIT_MAX_REQUESTS",
    )
    rate_limit_window_seconds: int = Field(
        default=60,
        ge=1,
        le=3600,
        alias="RATE_LIMIT_WINDOW_SECONDS",
    )
    free_daily_generation_limit: int = Field(
        default=5,
        ge=1,
        le=100_000,
        alias="FREE_DAILY_GENERATION_LIMIT",
    )
    upgrade_checkout_url: str = Field(
        default="https://checkout.dodopayments.com/syncforge-pro",
        alias="UPGRADE_CHECKOUT_URL",
    )
    cors_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173",
        alias="CORS_ORIGINS",
    )
    trusted_proxy_ips: str = Field(
        default="",
        alias="TRUSTED_PROXY_IPS",
    )
    redis_url: str = Field(
        default="",
        alias="REDIS_URL",
    )
    redis_fail_closed: bool = Field(
        default=True,
        alias="REDIS_FAIL_CLOSED",
    )
    generation_enabled: bool = Field(
        default=True,
        alias="GENERATION_ENABLED",
    )
    daily_spend_cap_usd: float = Field(
        default=5.0,
        ge=0.0,
        le=100_000.0,
        alias="DAILY_SPEND_CAP_USD",
    )
    model_pricing_json: str = Field(
        default=DEFAULT_MODEL_PRICING_JSON,
        alias="MODEL_PRICING_JSON",
    )
    max_tokens_per_request: int = Field(
        default=32_000,
        ge=100,
        le=1_000_000,
        alias="MAX_TOKENS_PER_REQUEST",
    )
    max_output_tokens: int = Field(
        default=4_096,
        ge=64,
        le=65_536,
        alias="MAX_OUTPUT_TOKENS",
    )
    max_tokens_per_run: int = Field(
        default=64_000,
        ge=100,
        le=2_000_000,
        alias="MAX_TOKENS_PER_RUN",
    )
    cache_ttl_seconds: int = Field(
        default=86_400,
        ge=1,
        le=2_592_000,
        alias="CACHE_TTL_SECONDS",
    )
    cache_max_entries: int = Field(
        default=512,
        ge=1,
        le=100_000,
        alias="CACHE_MAX_ENTRIES",
    )
    cache_schema_version: str = Field(
        default="v1",
        min_length=1,
        max_length=32,
        alias="CACHE_SCHEMA_VERSION",
    )

    @field_validator("upgrade_checkout_url")
    @classmethod
    def _validate_checkout_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not (cleaned.startswith("https://") or cleaned.startswith("http://")):
            raise ValueError("UPGRADE_CHECKOUT_URL must start with https:// or http://.")
        if any(ch.isspace() for ch in cleaned):
            raise ValueError("UPGRADE_CHECKOUT_URL must not contain whitespace.")
        return cleaned

    @field_validator("trusted_proxy_ips")
    @classmethod
    def _validate_trusted_proxy_ips(cls, value: str) -> str:
        parse_trusted_proxy_networks(value)
        return value

    @field_validator("model_pricing_json")
    @classmethod
    def _validate_model_pricing_json(cls, value: str) -> str:
        parse_model_pricing(value)
        return value

    @field_validator("sandbox_runtime")
    @classmethod
    def _validate_sandbox_runtime(cls, value: str) -> str:
        cleaned = value.strip()
        if not _SANDBOX_RUNTIME_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid SANDBOX_RUNTIME '{value}': only alphanumeric, '-', and '_' allowed."
            )
        return cleaned

    @field_validator("sandbox_runner_url")
    @classmethod
    def _validate_sandbox_runner_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned:
            return ""
        if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
            raise ValueError("SANDBOX_RUNNER_URL must start with http:// or https://.")
        if any(ch.isspace() for ch in cleaned):
            raise ValueError("SANDBOX_RUNNER_URL must not contain whitespace.")
        return cleaned

    @model_validator(mode="after")
    def _validate_digest_pinning_requirement(self) -> Settings:
        if "test_sandbox_enabled" not in self.model_fields_set:
            object.__setattr__(
                self,
                "test_sandbox_enabled",
                self.app_env in ("development", "dev"),
            )
        if self.sandbox_require_digest and not is_digest_pinned_image(self.sandbox_image):
            raise ValueError(
                f"SANDBOX_IMAGE '{self.sandbox_image}' must be pinned by @sha256 digest when SANDBOX_REQUIRE_DIGEST=true."
            )
        return self

    def has_valid_connector_token_secret(self) -> bool:
        """Return True if a non-empty non-placeholder CONNECTOR_TOKEN_SECRET is configured."""
        if self.connector_token_secret is None:
            return False
        raw = self.connector_token_secret.get_secret_value().strip()
        if not raw or raw == "your_secret_here" or raw.startswith("changeme"):
            return False
        return True

    def has_valid_runner_token(self) -> bool:
        """Return True if a non-empty non-placeholder SANDBOX_RUNNER_TOKEN secret is configured."""
        if self.sandbox_runner_token is None:
            return False
        raw = self.sandbox_runner_token.get_secret_value().strip()
        if not raw or raw in {"your_token_here", "your_secret_here"} or raw.lower().startswith("changeme"):
            return False
        return True

    def get_model_pricing(self, model_name: str | None = None) -> tuple[Decimal, Decimal]:
        """Return ``(input_per_1m_usd, output_per_1m_usd)`` Decimal pricing for a model."""
        table = parse_model_pricing(self.model_pricing_json)
        target = (model_name or self.gemini_model).strip()
        if target in table:
            return table[target]
        if "default" in table:
            return table["default"]
        return Decimal("0.30"), Decimal("2.50")

    def get_trusted_proxy_hosts(self) -> list[str]:
        """Return normalized list of configured trusted proxy IP/CIDR strings."""
        return [str(net) for net in parse_trusted_proxy_networks(self.trusted_proxy_ips)]

    def get_trusted_proxy_networks(
        self,
    ) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
        """Parse TRUSTED_PROXY_IPS comma list / CIDRs into immutable network objects."""
        return parse_trusted_proxy_networks(self.trusted_proxy_ips)

    def get_cors_origins_list(self) -> list[str]:
        """Parse comma-separated or JSON-array CORS_ORIGINS without allowing '*'."""
        raw = self.cors_origins.strip()
        if not raw:
            return []

        if raw.startswith("["):
            parsed = json.loads(raw)
            if not isinstance(parsed, list):
                raise ValueError("JSON CORS_ORIGINS must be a list of origin URLs.")
            candidates = [str(item) for item in parsed]
        else:
            candidates = raw.split(",")

        origins: list[str] = []
        for item in candidates:
            origin = item.strip().rstrip("/")
            if not origin:
                continue
            if origin == "*":
                raise ValueError("Wildcard '*' is forbidden in CORS_ORIGINS.")
            if not (origin.startswith("https://") or origin.startswith("http://")):
                raise ValueError(f"Invalid CORS origin '{origin}': must use http:// or https://.")
            if origin not in origins:
                origins.append(origin)
        return origins

    def has_valid_gemini_api_key(self) -> bool:
        """Return True if a non-placeholder Gemini API key is configured."""
        if self.gemini_api_key is None:
            return False
        raw = self.gemini_api_key.get_secret_value().strip()
        return bool(raw) and raw != "your_key_here"


def is_digest_pinned_image(image_name: str) -> bool:
    """Return True when an image reference pins an immutable SHA-256 digest."""
    return bool(_DIGEST_PINNED_IMAGE_RE.search(image_name.strip()))


def parse_model_pricing(raw: str) -> dict[str, tuple[Decimal, Decimal]]:
    """Parse per-model USD prices per 1M input/output tokens from JSON."""
    try:
        parsed = json.loads(raw)
    except Exception as exc:
        raise ValueError(f"MODEL_PRICING_JSON must be valid JSON: {exc}") from exc
    if not isinstance(parsed, dict) or not parsed:
        raise ValueError("MODEL_PRICING_JSON must be a non-empty JSON object.")

    pricing: dict[str, tuple[Decimal, Decimal]] = {}
    for model_key, rates in parsed.items():
        if not isinstance(model_key, str) or not model_key.strip():
            raise ValueError("MODEL_PRICING_JSON keys must be non-empty model names.")
        if not isinstance(rates, dict):
            raise ValueError(f"Pricing for '{model_key}' must be an object.")
        try:
            in_price = Decimal(str(rates["input_per_1m_usd"]))
            out_price = Decimal(str(rates["output_per_1m_usd"]))
        except (KeyError, InvalidOperation) as exc:
            raise ValueError(
                f"Pricing for '{model_key}' requires numeric 'input_per_1m_usd' and 'output_per_1m_usd'."
            ) from exc
        if in_price < 0 or out_price < 0:
            raise ValueError(f"Pricing for '{model_key}' must be non-negative.")
        pricing[model_key.strip()] = (in_price, out_price)
    return pricing


def parse_trusted_proxy_networks(
    raw: str,
) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """Parse a comma-separated list of IPs or CIDRs, strictly forbidding wildcards."""
    cleaned = raw.strip()
    if not cleaned:
        return ()

    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for part in cleaned.split(","):
        token = part.strip()
        if not token:
            continue
        if token == "*":
            raise ValueError("Wildcard '*' is forbidden in TRUSTED_PROXY_IPS.")
        try:
            net = ipaddress.ip_network(token, strict=False)
        except ValueError as exc:
            raise ValueError(
                f"Invalid TRUSTED_PROXY_IPS entry '{token}': must be an IP address or CIDR."
            ) from exc
        if net not in networks:
            networks.append(net)
    return tuple(networks)


def get_settings() -> Settings:
    """Instantiate Settings from environment variables and optional .env files."""
    return Settings()
