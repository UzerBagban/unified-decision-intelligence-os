"""Cache abstraction with TTL-aware InMemoryCache and graceful-fallback RedisCache."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)


@runtime_checkable
class CacheBackend(Protocol):
    """Typed asynchronous cache contract for SHAP, Pareto, and aggregation payloads."""

    async def get(self, key: str) -> str | None: ...

    async def set(self, key: str, value: str, ttl_seconds: int | None = None) -> None: ...

    async def delete(self, key: str) -> None: ...

    async def get_json(self, key: str) -> Any | None: ...

    async def set_json(self, key: str, value: Any, ttl_seconds: int | None = None) -> None: ...


class InMemoryCache:
    """In-process TTL-aware cache suitable for tests and Redis fallback."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._store: dict[str, tuple[str, float | None]] = {}

    async def get(self, key: str) -> str | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        value, expires_at = entry
        if expires_at is not None and self._clock() >= expires_at:
            self._store.pop(key, None)
            return None
        return value

    async def set(self, key: str, value: str, ttl_seconds: int | None = None) -> None:
        if ttl_seconds is not None and ttl_seconds <= 0:
            self._store.pop(key, None)
            return
        expires_at = self._clock() + ttl_seconds if ttl_seconds is not None else None
        self._store[key] = (value, expires_at)

    async def delete(self, key: str) -> None:
        self._store.pop(key, None)

    async def get_json(self, key: str) -> Any | None:
        raw = await self.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            self._store.pop(key, None)
            return None

    async def set_json(self, key: str, value: Any, ttl_seconds: int | None = None) -> None:
        await self.set(key, json.dumps(value), ttl_seconds=ttl_seconds)

    def clear(self) -> None:
        """Remove all cached entries."""
        self._store.clear()


class RedisCache:
    """Async Redis cache with automatic fallback to an InMemoryCache on transport errors."""

    def __init__(
        self,
        redis_url: str,
        *,
        client: Redis | None = None,
        fallback: InMemoryCache | None = None,
    ) -> None:
        self._client: Redis = client or Redis.from_url(
            redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=2.0,
            socket_timeout=2.0,
        )
        self._fallback = fallback if fallback is not None else InMemoryCache()

    async def get(self, key: str) -> str | None:
        try:
            raw = await self._client.get(key)
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("Redis GET failed for key '%s'; falling back to memory: %s", key, exc)
            return await self._fallback.get(key)

        if raw is None:
            return None
        if isinstance(raw, bytes):
            return raw.decode("utf-8")
        return str(raw)

    async def set(self, key: str, value: str, ttl_seconds: int | None = None) -> None:
        if ttl_seconds is not None and ttl_seconds <= 0:
            await self.delete(key)
            return
        try:
            await self._client.set(key, value, ex=ttl_seconds)
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("Redis SET failed for key '%s'; falling back to memory: %s", key, exc)
            await self._fallback.set(key, value, ttl_seconds=ttl_seconds)

    async def delete(self, key: str) -> None:
        await self._fallback.delete(key)
        try:
            await self._client.delete(key)
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("Redis DELETE failed for key '%s'; deleted fallback only: %s", key, exc)

    async def get_json(self, key: str) -> Any | None:
        raw = await self.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            await self.delete(key)
            return None

    async def set_json(self, key: str, value: Any, ttl_seconds: int | None = None) -> None:
        await self.set(key, json.dumps(value), ttl_seconds=ttl_seconds)

    async def close(self) -> None:
        """Close the underlying Redis connection pool."""
        await self._client.aclose()


def create_cache(settings: Settings | None = None) -> CacheBackend:
    """Create the default cache backend from settings."""
    cfg = settings or get_settings()
    if cfg.app_env in {"test", "testing"}:
        return InMemoryCache()
    return RedisCache(cfg.redis_url)
