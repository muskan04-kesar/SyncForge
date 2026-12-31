"""Redis-backed verified transformation cache keyed by normalized profile and target schema."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
import time
from typing import Any

from redis.exceptions import RedisError, ResponseError

from app.observability import emit_telemetry_event

DEFAULT_CACHE_SCHEMA_VERSION = "v1"
_FORBIDDEN_RAW_KEYS = frozenset(
    {"sample_rows", "sample_values", "sample_outputs", "raw_rows", "rows", "payload"}
)

_CACHE_PUT_LUA = """
local entry_key = KEYS[1]
local lru_key = KEYS[2]
local payload = ARGV[1]
local fp = ARGV[2]
local now = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])
local max_entries = tonumber(ARGV[5])
local entry_prefix = ARGV[6]

redis.call('SET', entry_key, payload, 'EX', ttl)
redis.call('ZADD', lru_key, now, fp)
redis.call('EXPIRE', lru_key, ttl + 60)

local size = redis.call('ZCARD', lru_key)
if size > max_entries then
    local excess = size - max_entries
    local evicted = redis.call('ZPOPMIN', lru_key, excess)
    for i = 1, #evicted, 2 do
        redis.call('DEL', entry_prefix .. evicted[i])
    end
end
return redis.call('ZCARD', lru_key)
"""


@dataclass(frozen=True)
class CachedVerifiedConnector:
    """Cached verified mapping plan and synthesized transform code for a schema fingerprint."""

    fingerprint: str
    mapping_plan: dict[str, Any]
    generated_code: str
    created_at: float
    schema_version: str = DEFAULT_CACHE_SCHEMA_VERSION


def normalize_profile_for_fingerprint(
    structural_profile: dict[str, Any] | list[dict[str, Any]],
) -> dict[str, Any]:
    """Normalize structural profile metadata independent of total sample row counts."""
    if not isinstance(structural_profile, dict):
        return {"legacy": structural_profile}

    norm_clusters = sorted(
        {
            tuple(sorted(str(k) for k in c.get("keys", [])))
            for c in (structural_profile.get("clusters") or [])
        }
    )
    norm_dups = sorted(
        (
            str(d.get("normalized_header", "")),
            int(d.get("occurrences", 0)),
        )
        for d in (structural_profile.get("duplicate_headers") or [])
    )
    norm_flagged = sorted(
        (
            int(f.get("index", -1)),
            str(f.get("reason_code", "")),
        )
        for f in (structural_profile.get("flagged_headers") or [])
    )
    norm_paths = []
    for p in structural_profile.get("paths") or []:
        if not isinstance(p, dict):
            continue
        raw_types = p.get("types") or {}
        observed_types = sorted(
            t for t, cnt in raw_types.items() if t != "null" and int(cnt) > 0
        )
        norm_paths.append(
            {
                "path": str(p.get("path", "")),
                "observed_types": observed_types,
                "nullable": int(raw_types.get("null", 0)) > 0,
                "has_array": p.get("array_length") is not None,
                "pattern_class": p.get("pattern_class"),
                "selectable_by": p.get("selectable_by"),
            }
        )
    norm_paths.sort(key=lambda item: item["path"])

    return {
        "records_path": structural_profile.get("records_path"),
        "clusters": [list(c) for c in norm_clusters],
        "duplicate_headers": norm_dups,
        "flagged_headers": norm_flagged,
        "paths": norm_paths,
    }


def compute_pipeline_fingerprint(
    structural_profile: dict[str, Any] | list[dict[str, Any]],
    target_schema: list[dict[str, Any]],
    entrypoint: str = "transform",
) -> str:
    """Compute a deterministic SHA-256 fingerprint over normalized profile and target schema."""
    norm_target = [
        {
            "name": str(f.get("name", "")),
            "field_type": str(f.get("field_type", "")),
            "required": bool(f.get("required", False)),
            "primary_key": bool(f.get("primary_key", False)),
            "description": str(f.get("description", "")),
        }
        for f in target_schema
    ]
    payload = {
        "entrypoint": entrypoint,
        "profile": normalize_profile_for_fingerprint(structural_profile),
        "target_schema": norm_target,
    }
    encoded = json.dumps(
        payload, sort_keys=True, ensure_ascii=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _assert_no_raw_data_keys(mapping_plan: dict[str, Any]) -> None:
    """Reject accidental inclusion of raw customer sample containers in cache entries."""
    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if str(k) in _FORBIDDEN_RAW_KEYS:
                    raise ValueError(f"Refusing to cache forbidden raw-data key '{k}'.")
                _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(mapping_plan)


class VerifiedCodeCache:
    """Redis-backed bounded TTL cache storing verified connectors without raw customer data."""

    def __init__(
        self,
        *,
        redis_client: Any = None,
        max_entries: int = 512,
        ttl_seconds: int = 86_400,
        schema_version: str = DEFAULT_CACHE_SCHEMA_VERSION,
        key_prefix: str = "syncforge:vcache",
    ) -> None:
        self._redis = redis_client
        self.max_entries = max(1, int(max_entries))
        self.ttl_seconds = max(1, int(ttl_seconds))
        self.schema_version = schema_version.strip() or DEFAULT_CACHE_SCHEMA_VERSION
        self.key_prefix = key_prefix
        self._put_script = (
            redis_client.register_script(_CACHE_PUT_LUA)
            if redis_client is not None and hasattr(redis_client, "register_script")
            else None
        )

    def _entry_prefix(self) -> str:
        return f"{self.key_prefix}:{self.schema_version}:entry:"

    def _entry_key(self, fingerprint: str) -> str:
        return f"{self._entry_prefix()}{fingerprint}"

    def _lru_key(self) -> str:
        return f"{self.key_prefix}:{self.schema_version}:lru"

    def _metrics_keys(self) -> tuple[str, str]:
        return (
            f"{self.key_prefix}:metrics:hits",
            f"{self.key_prefix}:metrics:misses",
        )

    def _prune_expired_lru(self) -> int:
        if self._redis is None:
            return 0
        lru_key = self._lru_key()
        fps = list(self._redis.zrange(lru_key, 0, -1))
        if not fps:
            return 0
        alive = 0
        stale: list[str] = []
        for fp in fps:
            if self._redis.exists(self._entry_key(fp)):
                alive += 1
            else:
                stale.append(fp)
        if stale:
            self._redis.zrem(lru_key, *stale)
        return alive

    def _record_lookup_telemetry(self, *, hit: bool, size: int) -> None:
        hits_key, misses_key = self._metrics_keys()
        if hit:
            hits = int(self._redis.incr(hits_key))
            misses = int(self._redis.get(misses_key) or 0)
        else:
            misses = int(self._redis.incr(misses_key))
            hits = int(self._redis.get(hits_key) or 0)
        total = hits + misses
        hit_rate = round(hits / total, 4) if total else 0.0
        emit_telemetry_event(
            "cache.lookup",
            attributes={
                "cache_hit": hit,
                "cache_hits_total": hits,
                "cache_misses_total": misses,
                "cache_hit_rate": hit_rate,
                "cache_entries": size,
                "schema_version": self.schema_version,
            },
        )

    def get(self, fingerprint: str) -> CachedVerifiedConnector | None:
        """Fetch a cached connector by fingerprint and schema version, returning None on miss."""
        if self._redis is None:
            return None

        entry_key = self._entry_key(fingerprint)
        lru_key = self._lru_key()
        try:
            raw = self._redis.get(entry_key)
            if raw is None:
                self._redis.zrem(lru_key, fingerprint)
                self._record_lookup_telemetry(hit=False, size=self._prune_expired_lru())
                return None

            data = json.loads(raw)
            if (
                not isinstance(data, dict)
                or data.get("schema_version") != self.schema_version
                or data.get("fingerprint") != fingerprint
            ):
                self._redis.delete(entry_key)
                self._redis.zrem(lru_key, fingerprint)
                self._record_lookup_telemetry(hit=False, size=self._prune_expired_lru())
                return None

            now_ts = time.time()
            self._redis.zadd(lru_key, {fingerprint: now_ts})
            size = int(self._redis.zcard(lru_key))
            self._record_lookup_telemetry(hit=True, size=size)
            return CachedVerifiedConnector(
                fingerprint=fingerprint,
                mapping_plan=data["mapping_plan"],
                generated_code=data["generated_code"],
                created_at=float(data.get("created_at", now_ts)),
                schema_version=str(data["schema_version"]),
            )
        except (RedisError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            emit_telemetry_event(
                "cache.redis_error",
                level=logging.WARNING,
                attributes={"op": "get", "error_type": type(exc).__name__},
            )
            return None

    def put(
        self,
        *,
        fingerprint: str,
        mapping_plan: dict[str, Any],
        generated_code: str,
    ) -> CachedVerifiedConnector:
        """Store verified mapping plan + code with TTL and max-entries LRU eviction (no raw data)."""
        clean_plan = json.loads(json.dumps(mapping_plan))
        _assert_no_raw_data_keys(clean_plan)
        created_at = time.time()
        entry = CachedVerifiedConnector(
            fingerprint=fingerprint,
            mapping_plan=clean_plan,
            generated_code=generated_code,
            created_at=created_at,
            schema_version=self.schema_version,
        )
        if self._redis is None:
            return entry

        serialized = json.dumps(
            {
                "schema_version": self.schema_version,
                "fingerprint": fingerprint,
                "mapping_plan": clean_plan,
                "generated_code": generated_code,
                "created_at": created_at,
            },
            sort_keys=True,
            ensure_ascii=True,
        )
        entry_key = self._entry_key(fingerprint)
        lru_key = self._lru_key()

        try:
            self._prune_expired_lru()
            if self._put_script is not None:
                try:
                    self._put_script(
                        keys=[entry_key, lru_key],
                        args=[
                            serialized,
                            fingerprint,
                            str(created_at),
                            str(self.ttl_seconds),
                            str(self.max_entries),
                            self._entry_prefix(),
                        ],
                    )
                except ResponseError as exc:
                    if "unknown command" not in str(exc).lower() or "eval" not in str(exc).lower():
                        raise
                    self._put_fallback(entry_key, lru_key, serialized, fingerprint, created_at)
            else:
                self._put_fallback(entry_key, lru_key, serialized, fingerprint, created_at)
        except RedisError as exc:
            emit_telemetry_event(
                "cache.redis_error",
                level=logging.WARNING,
                attributes={"op": "put", "error_type": type(exc).__name__},
            )
        return entry

    def _put_fallback(
        self,
        entry_key: str,
        lru_key: str,
        serialized: str,
        fingerprint: str,
        created_at: float,
    ) -> None:
        self._redis.set(entry_key, serialized, ex=self.ttl_seconds)
        self._redis.zadd(lru_key, {fingerprint: created_at})
        self._redis.expire(lru_key, self.ttl_seconds + 60)
        size = int(self._redis.zcard(lru_key))
        if size > self.max_entries:
            excess = size - self.max_entries
            evicted = self._redis.zpopmin(lru_key, excess)
            for old_fp, _score in evicted:
                self._redis.delete(self._entry_key(str(old_fp)))

    def get_stats(self) -> dict[str, Any]:
        """Return cache hits, misses, hit rate, active entry count, and schema version."""
        if self._redis is None:
            return {
                "hits": 0,
                "misses": 0,
                "hit_rate": 0.0,
                "entries": 0,
                "schema_version": self.schema_version,
            }
        hits_key, misses_key = self._metrics_keys()
        try:
            hits = int(self._redis.get(hits_key) or 0)
            misses = int(self._redis.get(misses_key) or 0)
            entries = self._prune_expired_lru()
        except RedisError:
            return {
                "hits": 0,
                "misses": 0,
                "hit_rate": 0.0,
                "entries": 0,
                "schema_version": self.schema_version,
            }
        total = hits + misses
        return {
            "hits": hits,
            "misses": misses,
            "hit_rate": round(hits / total, 4) if total else 0.0,
            "entries": entries,
            "schema_version": self.schema_version,
        }

    def __len__(self) -> int:
        if self._redis is None:
            return 0
        try:
            return self._prune_expired_lru()
        except RedisError:
            return 0
