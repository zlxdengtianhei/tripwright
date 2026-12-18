"""Fixed-window quotas and atomic daily spend reservations (UTC day keys)."""
from __future__ import annotations

import math
import os
import re
import threading
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    remaining: int
    limit: int
    reset_after_seconds: int
    backend: str


class RateLimiterPort(Protocol):
    def check_and_consume(self, key: str, *, limit: int, window_seconds: int, cost: int = 1) -> RateLimitResult: ...
    def record_daily_spend(self, day_key: str, usd_delta: float, *, daily_cap_usd: float) -> tuple[bool, float]: ...
    def health(self) -> dict[str, Any]: ...


def _validate(limit, window, cost):
    if any(type(n) is not int or n <= 0 for n in (limit, window, cost)):
        raise ValueError("Expected positive integer quota parameters")


def _amounts(delta, cap):
    if not all(math.isfinite(n) and n >= 0 for n in (delta, cap)):
        raise ValueError("Expected finite nonnegative USD amounts")


class InMemoryRateLimiter:
    def __init__(self):
        self._lock = threading.Lock()
        self._entries = {}
        self._cleanup_at = 0

    def _current(self, key, ttl):
        now = time.monotonic()
        if now >= self._cleanup_at:
            self._entries = {k: v for k, v in self._entries.items() if v[1] > now}
            self._cleanup_at = now + 60
        value, end = self._entries.get(key, (0, 0))
        return (value, end) if end > now else (0, now + ttl)

    def check_and_consume(self, key, *, limit, window_seconds, cost=1):
        _validate(limit, window_seconds, cost)
        with self._lock:
            key = ("count", key)
            used, end = self._current(key, window_seconds)
            allowed = used + cost <= limit
            if allowed:
                used += cost
                self._entries[key] = used, end
            return RateLimitResult(allowed, max(0, limit - used), limit,
                                   max(1, math.ceil(end - time.monotonic())), "memory")

    def record_daily_spend(self, day_key, usd_delta, *, daily_cap_usd):
        _amounts(usd_delta, daily_cap_usd)
        with self._lock:
            key = ("spend", day_key)
            total, end = self._current(key, 86400)
            updated = total + Decimal(str(usd_delta))
            if updated > Decimal(str(daily_cap_usd)):
                return False, float(total)
            self._entries[key] = updated, end
            return True, float(updated)

    def refund_daily_spend(self, day_key, amount):
        _amounts(amount, 0)
        with self._lock:
            key = ("spend", day_key)
            total, end = self._current(key, 86400)
            self._entries[key] = max(0, total - Decimal(str(amount))), end

    def health(self):
        return dict(backend="memory", ok=True, latency_ms=0, server_version="local")


_COUNT = """
local used = tonumber(redis.call('GET', KEYS[1]) or '0')
local limit, window, cost = tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3])
local ttl = redis.call('TTL', KEYS[1])
if used + cost > limit then
    return {0, math.max(0, limit - used), ttl < 0 and window or ttl}
end
used = redis.call('INCRBY', KEYS[1], cost)
if ttl < 0 then
    redis.call('EXPIRE', KEYS[1], window)
    ttl = window
end
return {1, limit - used, ttl}
"""

_SPEND = """
local old = redis.call('GET', KEYS[1])
local new = redis.call('INCRBYFLOAT', KEYS[1], ARGV[1])
if tonumber(new) > tonumber(ARGV[2]) then
    if old then redis.call('SET', KEYS[1], old, 'KEEPTTL') else redis.call('DEL', KEYS[1]) end
    return {0, old or '0'}
end
if redis.call('TTL', KEYS[1]) < 0 then redis.call('EXPIRE', KEYS[1], 86400) end
return {1, new}
"""


_REFUND = """
local total = redis.call('GET', KEYS[1])
if not total then return '0' end
return redis.call('INCRBYFLOAT', KEYS[1], -math.min(tonumber(total), tonumber(ARGV[1])))
"""


class ValkeyRateLimiter:
    def __init__(self, redis_url: str, *, key_prefix: str = "tw:rl:"):
        import redis

        self._prefix = key_prefix
        try:
            self._client = redis.Redis.from_url(redis_url, socket_connect_timeout=3, socket_timeout=3)
        except Exception:
            raise ValueError("Invalid Valkey configuration") from None

    def _eval(self, script, key, *args):
        try:
            return self._client.eval(script, 1, self._prefix + key, *args)
        except Exception:
            # Never silently replace a shared quota with a per-process quota on failure.
            raise RuntimeError("Quota service unavailable") from None

    def check_and_consume(self, key, *, limit, window_seconds, cost=1):
        _validate(limit, window_seconds, cost)
        ok, remaining, ttl = self._eval(_COUNT, "count:" + key, limit, window_seconds, cost)
        return RateLimitResult(bool(int(ok)), int(remaining), limit, max(1, int(ttl)), "valkey")

    def record_daily_spend(self, day_key, usd_delta, *, daily_cap_usd):
        _amounts(usd_delta, daily_cap_usd)
        ok, total = self._eval(_SPEND, "spend:" + day_key, usd_delta, daily_cap_usd)
        return bool(int(ok)), float(total)

    def refund_daily_spend(self, day_key, amount):
        _amounts(amount, 0)
        self._eval(_REFUND, "spend:" + day_key, amount)

    def health(self):
        start = time.monotonic()
        version = None
        try:
            ok = bool(self._client.ping())
            info = self._client.info("server")
            raw = info.get("valkey_version") or info.get("redis_version")
            if re.fullmatch(r"[0-9]+(?:[.][0-9]+){1,3}", str(raw)):
                version = raw
        except Exception:
            ok = False
        return dict(backend="valkey", ok=ok, server_version=version,
                    latency_ms=round((time.monotonic() - start) * 1000, 3))

    def close(self):
        self._client.close()


def create_rate_limiter(valkey_url: str | None = None) -> RateLimiterPort:
    url = os.getenv("TRIPWRIGHT_VALKEY_URL") if valkey_url is None else valkey_url
    return ValkeyRateLimiter(url) if url else InMemoryRateLimiter()
