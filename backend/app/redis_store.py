"""Redis-backed distributed rate limits, daily free quotas, and global LLM spend controls."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import logging
import math
import time
from typing import Any
from uuid import uuid4

import redis
from redis.exceptions import RedisError, ResponseError, WatchError

from app.config import Settings, get_settings
from app.observability import emit_telemetry_event, hash_client_identifier

_NANO_PER_USD = Decimal("1000000000")
_USD_QUANT = Decimal("0.000000001")

# Atomic Lua scripts run in Redis (and fakeredis with lupa) with WATCH/MULTI fallbacks below.
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local cutoff = now - window

redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
local count = redis.call('ZCARD', key)
if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_after = 1
    if oldest[2] then
        retry_after = math.max(1, math.ceil((tonumber(oldest[2]) + window) - now))
    end
    return {0, retry_after}
end

redis.call('ZADD', key, now, member)
local ttl_ms = math.max(1000, math.ceil((window + 1) * 1000))
redis.call('PEXPIRE', key, ttl_ms)
return {1, 0}
"""

_DAILY_QUOTA_LUA = """
local key = KEYS[1]
local hits_key = KEYS[2]
local blocked_key = KEYS[3]
local limit = tonumber(ARGV[1])
local ttl = tonumber(ARGV[2])

local current = tonumber(redis.call('GET', key) or '0')
if current >= limit then
    if redis.call('TTL', key) < 0 and current > 0 then
        redis.call('EXPIRE', key, ttl)
    end
    local blocked = redis.call('INCR', blocked_key)
    local hits = tonumber(redis.call('GET', hits_key) or '0')
    return {0, 0, hits, blocked}
end

local updated = redis.call('INCR', key)
if updated == 1 or redis.call('TTL', key) < 0 then
    redis.call('EXPIRE', key, ttl)
end
local hits = redis.call('INCR', hits_key)
local blocked = tonumber(redis.call('GET', blocked_key) or '0')
return {1, math.max(0, limit - updated), hits, blocked}
"""

_RECORD_SPEND_LUA = """
local key = KEYS[1]
local delta = tonumber(ARGV[1])
local ttl = tonumber(ARGV[2])
local total = redis.call('INCRBY', key, delta)
if redis.call('TTL', key) < 0 then
    redis.call('EXPIRE', key, ttl)
end
return total
"""

_CONCURRENCY_ACQUIRE_LUA = """
local client_key = KEYS[1]
local global_key = KEYS[2]
local now = tonumber(ARGV[1])
local expires_at = tonumber(ARGV[2])
local client_cap = tonumber(ARGV[3])
local global_cap = tonumber(ARGV[4])
local lease_id = ARGV[5]
local ttl_ms = tonumber(ARGV[6])

redis.call('ZREMRANGEBYSCORE', client_key, '-inf', now)
redis.call('ZREMRANGEBYSCORE', global_key, '-inf', now)

if redis.call('ZCARD', client_key) >= client_cap then
    return {0, 'client_concurrency'}
end

if redis.call('ZCARD', global_key) >= global_cap then
    return {0, 'global_concurrency'}
end

redis.call('ZADD', client_key, expires_at, lease_id)
redis.call('PEXPIRE', client_key, ttl_ms)
redis.call('ZADD', global_key, expires_at, lease_id)
redis.call('PEXPIRE', global_key, ttl_ms)
return {1, 'ok'}
"""

_CONCURRENCY_RELEASE_LUA = """
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('ZREM', KEYS[2], ARGV[1])
return 1
"""


class RedisUnavailableError(RuntimeError):
    """Raised fail-closed when Redis is unreachable for security/quota/budget controls."""


class GenerationDisabledError(RuntimeError):
    """Raised when connector generation is paused by GENERATION_ENABLED=false."""


class DailySpendCapExceededError(RuntimeError):
    """Raised when global UTC-day LLM spend reaches or exceeds DAILY_SPEND_CAP_USD."""

    def __init__(self, message: str, *, daily_spend_usd: Decimal, cap_usd: Decimal) -> None:
        self.daily_spend_usd = daily_spend_usd
        self.cap_usd = cap_usd
        super().__init__(message)


def create_redis_client(redis_url: str) -> Any:
    """Create a pooled UTF-8 Redis client with bounded connect and socket timeouts."""
    return redis.Redis.from_url(
        redis_url,
        decode_responses=True,
        socket_connect_timeout=1.5,
        socket_timeout=1.5,
        health_check_interval=30,
    )


def seconds_until_next_utc_midnight(now_utc: datetime | None = None) -> int:
    """Compute whole seconds until the next 00:00:00 UTC boundary."""
    current = now_utc or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    else:
        current = current.astimezone(timezone.utc)
    next_midnight = current.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return max(1, math.ceil((next_midnight - current).total_seconds()))


def _is_eval_unsupported(exc: ResponseError) -> bool:
    return "unknown command" in str(exc).lower() and "eval" in str(exc).lower()


class SlidingWindowRateLimiter:
    """Redis-backed atomic sliding-window rate limiter keyed by client IP."""

    def __init__(
        self,
        *,
        max_requests: int,
        window_seconds: int,
        redis_client: Any = None,
        fail_closed: bool = True,
        key_prefix: str = "syncforge:ratelimit",
        clock: Callable[[], float] = time.time,
    ) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be >= 1.")
        if window_seconds < 1:
            raise ValueError("window_seconds must be >= 1.")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._redis = redis_client
        self.fail_closed = fail_closed
        self.key_prefix = key_prefix
        self._clock = clock
        self._script = (
            redis_client.register_script(_SLIDING_WINDOW_LUA)
            if redis_client is not None and hasattr(redis_client, "register_script")
            else None
        )

    def _redis_key(self, client_key: str) -> str:
        return f"{self.key_prefix}:{client_key}"

    def _handle_redis_failure(self, client_key: str, exc: Exception | None) -> tuple[bool, int]:
        emit_telemetry_event(
            "ratelimit.redis_error",
            level=logging.WARNING,
            attributes={
                "client_id_hash": hash_client_identifier(client_key),
                "fail_closed": self.fail_closed,
                "error_type": type(exc).__name__ if exc is not None else "MissingRedisClient",
            },
        )
        if self.fail_closed:
            raise RedisUnavailableError("Rate limiting backing store is unavailable.") from exc
        return True, 0

    def _check_with_watch(self, key: str, now: float) -> tuple[bool, int]:
        cutoff = now - self.window_seconds
        member = f"{now:.6f}:{uuid4().hex}"
        for _ in range(64):
            try:
                with self._redis.pipeline() as pipe:
                    pipe.watch(key)
                    # Read-only inspection under WATCH before MULTI avoids self-invalidation.
                    active = pipe.zrangebyscore(key, f"({cutoff}", "+inf", withscores=True)
                    if len(active) >= self.max_requests:
                        pipe.unwatch()
                        oldest_ts = float(active[0][1])
                        retry_after = max(1, math.ceil((oldest_ts + self.window_seconds) - now))
                        return False, retry_after
                    pipe.multi()
                    pipe.zremrangebyscore(key, "-inf", cutoff)
                    pipe.zadd(key, {member: now})
                    pipe.pexpire(key, max(1000, math.ceil((self.window_seconds + 1) * 1000)))
                    pipe.execute()
                    return True, 0
            except WatchError:
                continue
        raise RedisUnavailableError("Rate limiter failed to commit atomically under contention.")

    def check(self, client_key: str) -> tuple[bool, int]:
        """Record a request atomically if within window limit; return ``(allowed, retry_after)``."""
        if self._redis is None:
            return self._handle_redis_failure(client_key, None)

        now = float(self._clock())
        key = self._redis_key(client_key)
        member = f"{now:.6f}:{uuid4().hex}"

        try:
            if self._script is not None:
                try:
                    allowed_flag, retry_after = self._script(
                        keys=[key],
                        args=[str(now), str(self.window_seconds), str(self.max_requests), member],
                    )
                    allowed = int(allowed_flag) == 1
                    retry = int(retry_after)
                except ResponseError as exc:
                    if not _is_eval_unsupported(exc):
                        raise
                    allowed, retry = self._check_with_watch(key, now)
            else:
                allowed, retry = self._check_with_watch(key, now)
        except RedisError as exc:
            return self._handle_redis_failure(client_key, exc)

        if not allowed:
            emit_telemetry_event(
                "ratelimit.blocked",
                level=logging.WARNING,
                attributes={
                    "client_id_hash": hash_client_identifier(client_key),
                    "rate_limit_allowed": False,
                    "rate_limit_retry_after": retry,
                    "max_requests": self.max_requests,
                    "window_seconds": self.window_seconds,
                },
            )
        return allowed, retry


class DailyFreeQuotaGuard:
    """Redis-backed per-client UTC daily quota counter with TTL to next UTC midnight."""

    def __init__(
        self,
        *,
        daily_limit: int,
        redis_client: Any = None,
        fail_closed: bool = True,
        key_prefix: str = "syncforge:quota",
        today_fn: Callable[[], date] | None = None,
        now_utc_fn: Callable[[], datetime] | None = None,
    ) -> None:
        if daily_limit < 1:
            raise ValueError("daily_limit must be >= 1.")
        self.daily_limit = daily_limit
        self._redis = redis_client
        self.fail_closed = fail_closed
        self.key_prefix = key_prefix
        self._now_utc_fn = now_utc_fn or (lambda: datetime.now(timezone.utc))
        self._today_fn = today_fn or (lambda: self._now_utc_fn().date())
        self._script = (
            redis_client.register_script(_DAILY_QUOTA_LUA)
            if redis_client is not None and hasattr(redis_client, "register_script")
            else None
        )

    def _keys(self, client_key: str, today: date) -> tuple[str, str, str]:
        day_iso = today.isoformat()
        return (
            f"{self.key_prefix}:{client_key}:{day_iso}",
            f"{self.key_prefix}:metrics:hits:{day_iso}",
            f"{self.key_prefix}:metrics:blocked:{day_iso}",
        )

    def key_for(self, client_key: str, day: date | None = None) -> str:
        """Return the Redis key used for a client on the given (or current UTC) date."""
        active_day = day or self._today_fn()
        return self._keys(client_key, active_day)[0]

    def _handle_redis_failure(self, client_key: str, exc: Exception | None) -> tuple[bool, int]:
        emit_telemetry_event(
            "quota.redis_error",
            level=logging.WARNING,
            attributes={
                "client_id_hash": hash_client_identifier(client_key),
                "fail_closed": self.fail_closed,
                "error_type": type(exc).__name__ if exc is not None else "MissingRedisClient",
            },
        )
        if self.fail_closed:
            raise RedisUnavailableError("Daily quota backing store is unavailable.") from exc
        return True, self.daily_limit

    def _consume_with_watch(
        self,
        key: str,
        hits_key: str,
        blocked_key: str,
        ttl_seconds: int,
    ) -> tuple[bool, int, int, int]:
        for _ in range(64):
            try:
                with self._redis.pipeline() as pipe:
                    pipe.watch(key)
                    current = int(pipe.get(key) or 0)
                    if current >= self.daily_limit:
                        pipe.unwatch()
                        blocked = int(self._redis.incr(blocked_key))
                        hits = int(self._redis.get(hits_key) or 0)
                        return False, 0, hits, blocked
                    pipe.multi()
                    pipe.incr(key)
                    if current == 0:
                        pipe.expire(key, ttl_seconds)
                    pipe.incr(hits_key)
                    results = pipe.execute()
                    updated = int(results[0])
                    hits = int(results[-1])
                    blocked = int(self._redis.get(blocked_key) or 0)
                    return True, max(0, self.daily_limit - updated), hits, blocked
            except WatchError:
                continue
        raise RedisUnavailableError("Daily quota guard failed to commit atomically under contention.")

    def consume(self, client_key: str) -> tuple[bool, int]:
        """Atomically consume 1 daily quota unit if under limit; return ``(allowed, remaining)``."""
        if self._redis is None:
            return self._handle_redis_failure(client_key, None)

        now_utc = self._now_utc_fn()
        today = self._today_fn()
        ttl_seconds = seconds_until_next_utc_midnight(now_utc)
        key, hits_key, blocked_key = self._keys(client_key, today)

        try:
            if self._script is not None:
                try:
                    allowed_flag, rem, hits, blocked = self._script(
                        keys=[key, hits_key, blocked_key],
                        args=[str(self.daily_limit), str(ttl_seconds)],
                    )
                    allowed = int(allowed_flag) == 1
                    remaining = int(rem)
                    hits_total = int(hits)
                    blocked_total = int(blocked)
                except ResponseError as exc:
                    if not _is_eval_unsupported(exc):
                        raise
                    allowed, remaining, hits_total, blocked_total = self._consume_with_watch(
                        key, hits_key, blocked_key, ttl_seconds
                    )
            else:
                allowed, remaining, hits_total, blocked_total = self._consume_with_watch(
                    key, hits_key, blocked_key, ttl_seconds
                )
        except RedisError as exc:
            return self._handle_redis_failure(client_key, exc)

        emit_telemetry_event(
            "quota.check",
            level=logging.INFO if allowed else logging.WARNING,
            attributes={
                "client_id_hash": hash_client_identifier(client_key),
                "quota_allowed": allowed,
                "quota_remaining": remaining,
                "quota_daily_limit": self.daily_limit,
                "quota_hits_total": hits_total,
                "quota_blocked_total": blocked_total,
                "utc_day": today.isoformat(),
            },
        )
        return allowed, remaining


@dataclass(frozen=True)
class SpendRecord:
    """Cost accounting summary returned after a single LLM call."""

    estimated_cost_usd: Decimal
    daily_spend_usd: Decimal
    daily_spend_cap_usd: Decimal
    spend_exceeded: bool
    model_name: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class GlobalSpendGuard:
    """Redis-backed global UTC-day LLM spend cap and kill-switch guard."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        redis_client: Any = None,
        fail_closed: bool | None = None,
        key_prefix: str = "syncforge:spend",
        now_utc_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._redis = redis_client
        self.fail_closed = (
            self.settings.redis_fail_closed if fail_closed is None else fail_closed
        )
        self.key_prefix = key_prefix
        self._now_utc_fn = now_utc_fn or (lambda: datetime.now(timezone.utc))
        self._script = (
            redis_client.register_script(_RECORD_SPEND_LUA)
            if redis_client is not None and hasattr(redis_client, "register_script")
            else None
        )

    def _spend_key(self, day: date) -> str:
        return f"{self.key_prefix}:{day.isoformat()}"

    def estimate_call_cost_usd(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        model_name: str | None = None,
    ) -> Decimal:
        """Compute estimated USD cost using Decimal arithmetic and per-model pricing config."""
        in_per_1m, out_per_1m = self.settings.get_model_pricing(model_name)
        in_cost = (Decimal(max(0, prompt_tokens)) * in_per_1m) / Decimal("1000000")
        out_cost = (Decimal(max(0, completion_tokens)) * out_per_1m) / Decimal("1000000")
        return (in_cost + out_cost).quantize(_USD_QUANT, rounding=ROUND_HALF_UP)

    def _read_spend_nano(self, day: date) -> int:
        if self._redis is None:
            if self.fail_closed:
                raise RedisUnavailableError("Spend guard backing store is unavailable.")
            return 0
        try:
            raw = self._redis.get(self._spend_key(day))
            return int(raw or 0)
        except RedisError as exc:
            emit_telemetry_event(
                "budget.redis_error",
                level=logging.WARNING,
                attributes={"fail_closed": self.fail_closed, "error_type": type(exc).__name__},
            )
            if self.fail_closed:
                raise RedisUnavailableError("Spend guard backing store is unavailable.") from exc
            return 0

    def get_daily_spend_usd(self, day: date | None = None) -> Decimal:
        """Return cumulative recorded UTC-day LLM spend in USD."""
        active_day = day or self._now_utc_fn().date()
        nano = self._read_spend_nano(active_day)
        return (Decimal(nano) / _NANO_PER_USD).quantize(_USD_QUANT, rounding=ROUND_HALF_UP)

    def assert_within_budget(self) -> Decimal:
        """Verify kill-switch and UTC-day global spend cap; raise friendly domain errors if blocked."""
        if not self.settings.generation_enabled:
            emit_telemetry_event(
                "budget.blocked",
                level=logging.WARNING,
                attributes={"reason": "generation_disabled", "generation_enabled": False},
            )
            raise GenerationDisabledError(
                "Connector generation is currently paused by an administrator. Please try again later."
            )

        cap_usd = Decimal(str(self.settings.daily_spend_cap_usd))
        current_usd = self.get_daily_spend_usd()
        if current_usd >= cap_usd:
            emit_telemetry_event(
                "budget.blocked",
                level=logging.WARNING,
                attributes={
                    "reason": "daily_spend_cap_exceeded",
                    "daily_spend_usd": str(current_usd),
                    "daily_spend_cap_usd": str(cap_usd),
                },
            )
            raise DailySpendCapExceededError(
                "SyncForge has reached today's global AI budget limit and will reset at 00:00 UTC.",
                daily_spend_usd=current_usd,
                cap_usd=cap_usd,
            )
        return current_usd

    def record_spend(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int | None = None,
        model_name: str | None = None,
        tenant_id: str | None = None,
    ) -> SpendRecord:
        """Add estimated token cost to today's UTC Redis counter and emit structured spend telemetry."""
        active_model = (model_name or self.settings.gemini_model).strip()
        cost_usd = self.estimate_call_cost_usd(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            model_name=active_model,
        )
        delta_nano = int((cost_usd * _NANO_PER_USD).to_integral_value(rounding=ROUND_HALF_UP))
        now_utc = self._now_utc_fn()
        day = now_utc.date()
        key = self._spend_key(day)
        ttl_seconds = seconds_until_next_utc_midnight(now_utc)
        cap_usd = Decimal(str(self.settings.daily_spend_cap_usd))

        new_nano = delta_nano
        if self._redis is None:
            if self.fail_closed:
                raise RedisUnavailableError("Spend guard backing store is unavailable.")
        else:
            try:
                if self._script is not None and delta_nano > 0:
                    try:
                        new_nano = int(
                            self._script(keys=[key], args=[str(delta_nano), str(ttl_seconds)])
                        )
                    except ResponseError as exc:
                        if not _is_eval_unsupported(exc):
                            raise
                        new_nano = int(self._redis.incrby(key, delta_nano))
                        if self._redis.ttl(key) < 0:
                            self._redis.expire(key, ttl_seconds)
                elif delta_nano > 0:
                    new_nano = int(self._redis.incrby(key, delta_nano))
                    if self._redis.ttl(key) < 0:
                        self._redis.expire(key, ttl_seconds)
                else:
                    new_nano = int(self._redis.get(key) or 0)
            except RedisError as exc:
                emit_telemetry_event(
                    "budget.redis_error",
                    level=logging.WARNING,
                    attributes={"fail_closed": self.fail_closed, "error_type": type(exc).__name__},
                )
                if self.fail_closed:
                    raise RedisUnavailableError("Spend guard backing store is unavailable.") from exc

        daily_spend_usd = (Decimal(new_nano) / _NANO_PER_USD).quantize(
            _USD_QUANT, rounding=ROUND_HALF_UP
        )
        exceeded = daily_spend_usd >= cap_usd
        utilization = (
            float((daily_spend_usd / cap_usd) * Decimal("100")) if cap_usd > 0 else 100.0
        )
        resolved_total = (
            int(total_tokens) if total_tokens is not None else int(prompt_tokens + completion_tokens)
        )

        emit_telemetry_event(
            "llm.call.cost",
            level=logging.WARNING if exceeded else logging.INFO,
            attributes={
                "tenant_id": tenant_id or "unknown",
                "llm_model": active_model,
                "prompt_tokens": int(prompt_tokens),
                "completion_tokens": int(completion_tokens),
                "total_tokens": resolved_total,
                "estimated_cost_usd": str(cost_usd),
                "daily_spend_usd": str(daily_spend_usd),
                "daily_spend_cap_usd": str(cap_usd),
                "spend_utilization_pct": round(utilization, 2),
                "spend_exceeded": exceeded,
                "utc_day": day.isoformat(),
            },
        )
        return SpendRecord(
            estimated_cost_usd=cost_usd,
            daily_spend_usd=daily_spend_usd,
            daily_spend_cap_usd=cap_usd,
            spend_exceeded=exceeded,
            model_name=active_model,
            prompt_tokens=int(prompt_tokens),
            completion_tokens=int(completion_tokens),
            total_tokens=resolved_total,
        )


@dataclass(frozen=True)
class ConcurrencyLeaseResult:
    """Outcome of a non-blocking per-client + global sandbox concurrency acquisition."""

    allowed: bool
    reason: str
    lease_id: str = ""
    retry_after: int = 1


class SandboxConcurrencyGuard:
    """Redis-backed atomic non-waiting per-client and global concurrency limiter using leased ZSETs."""

    def __init__(
        self,
        *,
        max_per_client: int = 1,
        max_global: int = 4,
        redis_client: Any = None,
        fail_closed: bool = True,
        key_prefix: str = "syncforge:test_sandbox:concurrency",
        clock: Callable[[], float] = time.time,
    ) -> None:
        if max_per_client < 1:
            raise ValueError("max_per_client must be >= 1.")
        if max_global < 1:
            raise ValueError("max_global must be >= 1.")
        self.max_per_client = max_per_client
        self.max_global = max_global
        self._redis = redis_client
        self.fail_closed = fail_closed
        self.key_prefix = key_prefix
        self._clock = clock
        self._acquire_script = (
            redis_client.register_script(_CONCURRENCY_ACQUIRE_LUA)
            if redis_client is not None and hasattr(redis_client, "register_script")
            else None
        )
        self._release_script = (
            redis_client.register_script(_CONCURRENCY_RELEASE_LUA)
            if redis_client is not None and hasattr(redis_client, "register_script")
            else None
        )

    def _keys(self, client_key: str) -> tuple[str, str]:
        return (
            f"{self.key_prefix}:client:{client_key}",
            f"{self.key_prefix}:global",
        )

    def _handle_redis_failure(self, client_key: str, exc: Exception | None) -> ConcurrencyLeaseResult:
        emit_telemetry_event(
            "concurrency.redis_error",
            level=logging.WARNING,
            attributes={
                "client_id_hash": hash_client_identifier(client_key),
                "fail_closed": self.fail_closed,
                "error_type": type(exc).__name__ if exc is not None else "MissingRedisClient",
            },
        )
        if self.fail_closed:
            raise RedisUnavailableError("Concurrency backing store is unavailable.") from exc
        return ConcurrencyLeaseResult(allowed=True, reason="redis_fail_open", lease_id="", retry_after=0)

    def _acquire_with_watch(
        self,
        client_key_name: str,
        global_key_name: str,
        *,
        now: float,
        expires_at: float,
        lease_id: str,
        ttl_ms: int,
    ) -> tuple[bool, str]:
        for _ in range(64):
            try:
                with self._redis.pipeline() as pipe:
                    pipe.watch(client_key_name, global_key_name)
                    active_client = pipe.zrangebyscore(client_key_name, f"({now}", "+inf")
                    if len(active_client) >= self.max_per_client:
                        pipe.unwatch()
                        return False, "client_concurrency"
                    active_global = pipe.zrangebyscore(global_key_name, f"({now}", "+inf")
                    if len(active_global) >= self.max_global:
                        pipe.unwatch()
                        return False, "global_concurrency"
                    pipe.multi()
                    pipe.zremrangebyscore(client_key_name, "-inf", now)
                    pipe.zremrangebyscore(global_key_name, "-inf", now)
                    pipe.zadd(client_key_name, {lease_id: expires_at})
                    pipe.pexpire(client_key_name, ttl_ms)
                    pipe.zadd(global_key_name, {lease_id: expires_at})
                    pipe.pexpire(global_key_name, ttl_ms)
                    pipe.execute()
                    return True, "ok"
            except WatchError:
                continue
        raise RedisUnavailableError("Concurrency guard failed to commit atomically under contention.")

    def acquire(self, client_key: str, *, lease_seconds: float = 30.0) -> ConcurrencyLeaseResult:
        """Attempt immediate non-waiting acquisition of both client and global execution slots."""
        if self._redis is None:
            return self._handle_redis_failure(client_key, None)

        now = float(self._clock())
        bounded_lease = max(5.0, float(lease_seconds))
        expires_at = now + bounded_lease
        lease_id = f"{now:.6f}:{uuid4().hex}"
        ttl_ms = max(5000, math.ceil((bounded_lease + 5.0) * 1000))
        client_k, global_k = self._keys(client_key)

        try:
            if self._acquire_script is not None:
                try:
                    raw_allowed, raw_reason = self._acquire_script(
                        keys=[client_k, global_k],
                        args=[
                            str(now),
                            str(expires_at),
                            str(self.max_per_client),
                            str(self.max_global),
                            lease_id,
                            str(ttl_ms),
                        ],
                    )
                    allowed = int(raw_allowed) == 1
                    reason = str(raw_reason)
                except ResponseError as exc:
                    if not _is_eval_unsupported(exc):
                        raise
                    allowed, reason = self._acquire_with_watch(
                        client_k,
                        global_k,
                        now=now,
                        expires_at=expires_at,
                        lease_id=lease_id,
                        ttl_ms=ttl_ms,
                    )
            else:
                allowed, reason = self._acquire_with_watch(
                    client_k,
                    global_k,
                    now=now,
                    expires_at=expires_at,
                    lease_id=lease_id,
                    ttl_ms=ttl_ms,
                )
        except RedisError as exc:
            return self._handle_redis_failure(client_key, exc)

        if not allowed:
            emit_telemetry_event(
                "concurrency.blocked",
                level=logging.WARNING,
                attributes={
                    "client_id_hash": hash_client_identifier(client_key),
                    "reason": reason,
                    "max_per_client": self.max_per_client,
                    "max_global": self.max_global,
                },
            )
            return ConcurrencyLeaseResult(allowed=False, reason=reason, lease_id="", retry_after=1)

        return ConcurrencyLeaseResult(allowed=True, reason="ok", lease_id=lease_id, retry_after=0)

    def release(self, client_key: str, lease_id: str) -> None:
        """Release a previously acquired lease cleanly (best-effort; TTL guards crash leaks)."""
        if self._redis is None or not lease_id:
            return
        client_k, global_k = self._keys(client_key)
        try:
            if self._release_script is not None:
                try:
                    self._release_script(keys=[client_k, global_k], args=[lease_id])
                    return
                except ResponseError as exc:
                    if not _is_eval_unsupported(exc):
                        raise
            with self._redis.pipeline() as pipe:
                pipe.zrem(client_k, lease_id)
                pipe.zrem(global_k, lease_id)
                pipe.execute()
        except RedisError:
            pass


__all__ = [
    "ConcurrencyLeaseResult",
    "DailyFreeQuotaGuard",
    "DailySpendCapExceededError",
    "GenerationDisabledError",
    "GlobalSpendGuard",
    "RedisUnavailableError",
    "SandboxConcurrencyGuard",
    "SlidingWindowRateLimiter",
    "SpendRecord",
    "create_redis_client",
    "seconds_until_next_utc_midnight",
]
