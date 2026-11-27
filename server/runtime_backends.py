"""Scalable runtime backends for rate limiting and remote WebSocket relay."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from fastapi import HTTPException, WebSocket

logger = logging.getLogger(__name__)


class RateLimitBackend(Protocol):
    """Protocol for request sliding-window rate limiting backends."""

    @property
    def buckets(self) -> dict[str, list[float]]: ...

    def allow(self, key: str, limit: int, window_s: float) -> tuple[bool, int]:
        """Return ``(allowed, retry_after_seconds)``."""
        ...

    def clear(self) -> None: ...


class InMemoryRateLimitBackend:
    """Thread-safe in-memory sliding-window rate limiter (single-worker default)."""

    MAX_BUCKETS = 4096

    def __init__(self, max_buckets: int = MAX_BUCKETS) -> None:
        self._lock = threading.Lock()
        self._max_buckets = max(1, int(max_buckets))
        self.buckets: dict[str, list[float]] = {}

    def allow(self, key: str, limit: int, window_s: float) -> tuple[bool, int]:
        now = time.time()
        cutoff = now - window_s
        with self._lock:
            q = self.buckets.pop(key, None)
            if q is None:
                q = []
            else:
                drop = 0
                for t in q:
                    if t >= cutoff:
                        break
                    drop += 1
                if drop:
                    del q[:drop]
            if len(q) >= limit:
                self.buckets[key] = q
                retry_after = int(window_s - (now - q[0])) + 1 if q else int(window_s)
                return False, max(1, retry_after)
            q.append(now)
            self.buckets[key] = q
            stale = now - max(window_s, 3600.0)
            for _ in range(4):
                if not self.buckets:
                    break
                oldest_key = next(iter(self.buckets))
                if oldest_key == key:
                    break
                oldest_q = self.buckets[oldest_key]
                if not oldest_q or oldest_q[-1] < stale:
                    self.buckets.pop(oldest_key, None)
                else:
                    break
            while len(self.buckets) > self._max_buckets:
                oldest_key = next(iter(self.buckets))
                self.buckets.pop(oldest_key, None)
            return True, 0

    def clear(self) -> None:
        with self._lock:
            self.buckets.clear()


_REDIS_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local cutoff = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])
local member = ARGV[5]
redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
local current = redis.call('ZCARD', key)
if current >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local oldest_score = oldest[2] and tonumber(oldest[2]) or now
    return {0, tostring(oldest_score)}
end
redis.call('ZADD', key, now, member)
redis.call('EXPIRE', key, ttl)
return {1, '0'}
"""


class RedisRateLimitBackend:
    """Optional multi-worker Redis sliding-window backend (lazy ``redis`` import)."""

    def __init__(self, redis_url: str, key_prefix: str = "octo:rl:") -> None:
        import redis  # type: ignore[import-not-found]

        self._client = redis.Redis.from_url(redis_url, decode_responses=True)
        self._prefix = key_prefix
        self.buckets: dict[str, list[float]] = {}

    def allow(self, key: str, limit: int, window_s: float) -> tuple[bool, int]:
        now = time.time()
        cutoff = now - window_s
        rkey = f"{self._prefix}{key}"
        member = f"{now}:{time.monotonic_ns()}"
        ttl = max(1, int(window_s) + 5)
        eval_fn = getattr(self._client, "eval", None)
        if callable(eval_fn):
            try:
                res = eval_fn(
                    _REDIS_SLIDING_WINDOW_LUA,
                    1,
                    rkey,
                    str(now),
                    str(cutoff),
                    str(int(limit)),
                    str(ttl),
                    member,
                )
                if isinstance(res, (list, tuple)) and len(res) >= 2:
                    if int(res[0]) == 1:
                        return True, 0
                    oldest_ts = float(res[1])
                    retry_after = int(window_s - (now - oldest_ts)) + 1
                    return False, max(1, retry_after)
            except (AttributeError, NotImplementedError):
                pass
        pipe = self._client.pipeline()
        pipe.zremrangebyscore(rkey, "-inf", cutoff)
        pipe.zcard(rkey)
        _, current = pipe.execute()
        if int(current) >= limit:
            oldest = self._client.zrange(rkey, 0, 0, withscores=True)
            if oldest:
                retry_after = int(window_s - (now - float(oldest[0][1]))) + 1
            else:
                retry_after = int(window_s)
            return False, max(1, retry_after)
        pipe = self._client.pipeline()
        pipe.zadd(rkey, {member: now})
        pipe.expire(rkey, ttl)
        pipe.execute()
        return True, 0

    def clear(self) -> None:
        self.buckets.clear()
        for k in self._client.scan_iter(match=f"{self._prefix}*"):
            self._client.delete(k)


def create_rate_limit_backend() -> RateLimitBackend:
    """Select the configured rate limit backend (defaulting to in-memory)."""
    backend = os.environ.get("RATE_LIMIT_BACKEND", "memory").strip().lower()
    if backend == "redis":
        redis_url = os.environ.get("REDIS_URL", "").strip()
        if not redis_url:
            raise RuntimeError("RATE_LIMIT_BACKEND=redis requires REDIS_URL to be set")
        try:
            return RedisRateLimitBackend(redis_url)
        except ImportError:
            logger.warning("RATE_LIMIT_BACKEND=redis requested without redis package; falling back to memory")
    return InMemoryRateLimitBackend()


def enforce_rate_limit(backend: RateLimitBackend, key: str, limit: int, window_s: float) -> None:
    """Check ``backend.allow`` and raise HTTP 429 with ``Retry-After`` on limit breach."""
    allowed, retry_after = backend.allow(key, limit, window_s)
    if not allowed:
        exc = HTTPException(status_code=429, detail="请求过于频繁,请稍后再试")
        exc.headers = {"Retry-After": str(max(1, retry_after))}
        raise exc


class RemoteRelayHub:
    """In-memory WebSocket switchboard with optional cross-worker pubsub forwarding."""

    def __init__(
        self,
        pubsub_hook: Callable[[str, str, dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self._lock = asyncio.Lock()
        self._devices: dict[str, WebSocket] = {}
        self._consoles: dict[str, set[WebSocket]] = {}
        self._device_info: dict[str, dict[str, str]] = {}
        self._http_pending: dict[str, tuple[str, "asyncio.Future[dict[str, Any]]"]] = {}
        self._pubsub_hook = pubsub_hook

    async def attach_device(self, device_id: str, ws: WebSocket) -> None:
        to_close: WebSocket | None = None
        async with self._lock:
            old = self._devices.get(device_id)
            if old is not None and old is not ws:
                to_close = old
            self._devices[device_id] = ws
            consoles = list(self._consoles.get(device_id, set()))
        if to_close is not None:
            try:
                await to_close.close(code=4001, reason="replaced")
            except Exception:
                pass
        await self._broadcast(consoles, {"type": "device_status", "deviceId": device_id, "online": True})

    async def detach_device(self, device_id: str, ws: WebSocket) -> None:
        async with self._lock:
            if self._devices.get(device_id) is ws:
                self._devices.pop(device_id, None)
                self._device_info.pop(device_id, None)
            consoles = list(self._consoles.get(device_id, set()))
        await self._broadcast(consoles, {"type": "device_status", "deviceId": device_id, "online": False})

    async def close_device(self, device_id: str, code: int = 4003, reason: str = "revoked") -> None:
        async with self._lock:
            targets: list[WebSocket] = []
            dev = self._devices.pop(device_id, None)
            if dev is not None:
                targets.append(dev)
            self._device_info.pop(device_id, None)
            targets.extend(self._consoles.pop(device_id, set()))
        for target in targets:
            try:
                await target.close(code=code, reason=reason)
            except Exception:
                pass

    async def update_device_info(self, device_id: str, info: dict[str, Any]) -> None:
        lan_base_url = str(info.get("lanBaseUrl") or "").strip()
        lan_auth_token = str(info.get("lanAuthToken") or "").strip()
        lan_console_url = str(info.get("lanConsoleUrl") or "").strip()
        safe_info = {
            "lanBaseUrl": lan_base_url if lan_base_url.startswith("http://") else "",
            "lanAuthToken": lan_auth_token[:256],
            "lanConsoleUrl": lan_console_url if lan_console_url.startswith("http://") else "",
        }
        async with self._lock:
            self._device_info[device_id] = safe_info
            targets = list(self._consoles.get(device_id, set()))
        await self._broadcast(
            targets,
            {"type": "device_status", "deviceId": device_id, "online": True, **safe_info},
        )

    async def attach_console(self, device_id: str, ws: WebSocket) -> bool:
        async with self._lock:
            self._consoles.setdefault(device_id, set()).add(ws)
            online = device_id in self._devices
        return online

    async def detach_console(self, device_id: str, ws: WebSocket) -> None:
        async with self._lock:
            bucket = self._consoles.get(device_id)
            if bucket is not None:
                bucket.discard(ws)
                if not bucket:
                    self._consoles.pop(device_id, None)

    async def send_to_device(self, device_id: str, message: dict[str, Any]) -> bool:
        async with self._lock:
            ws = self._devices.get(device_id)
        if ws is None:
            if self._pubsub_hook is not None:
                await self._pubsub_hook("device", device_id, message)
            return False
        await ws.send_json(message)
        return True

    async def send_to_consoles(self, device_id: str, message: dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._consoles.get(device_id, set()))
        await self._broadcast(targets, message)
        if self._pubsub_hook is not None:
            await self._pubsub_hook("consoles", device_id, message)

    async def open_http_request(
        self, req_id: str, device_id: str = ""
    ) -> "asyncio.Future[dict[str, Any]]":
        fut: "asyncio.Future[dict[str, Any]]" = asyncio.get_running_loop().create_future()
        async with self._lock:
            self._http_pending[req_id] = (device_id, fut)
        return fut

    async def resolve_http_response(
        self, req_id: str, payload: dict[str, Any], device_id: str = ""
    ) -> bool:
        async with self._lock:
            entry = self._http_pending.get(req_id)
            if entry is None:
                return False
            expected_device_id, fut = entry
            if expected_device_id and expected_device_id != device_id:
                return False
            self._http_pending.pop(req_id, None)
        if fut.done():
            return False
        fut.set_result(payload)
        return True

    async def cancel_http_request(self, req_id: str) -> None:
        async with self._lock:
            self._http_pending.pop(req_id, None)

    async def is_online(self, device_id: str) -> bool:
        async with self._lock:
            return device_id in self._devices

    async def device_info(self, device_id: str) -> dict[str, str]:
        async with self._lock:
            return dict(self._device_info.get(device_id, {}))

    async def _broadcast(self, targets: list[WebSocket], message: dict[str, Any]) -> None:
        for target in targets:
            try:
                await target.send_json(message)
            except Exception:
                pass
