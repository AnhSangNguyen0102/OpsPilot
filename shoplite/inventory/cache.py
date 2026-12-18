import json
from typing import Protocol

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from shoplite.common.dependencies import track_dependency
from shoplite.inventory.repo import CatalogEntry

log = structlog.get_logger()


class CatalogCache(Protocol):
    async def get(self, sku: str) -> CatalogEntry | None: ...

    async def set(self, entry: CatalogEntry) -> None: ...


class RedisCatalogCache:
    """Caches catalog entries (name, price) in Redis. Stock is never cached.

    Redis is an optimisation, not a dependency requests must have: when it fails or times
    out the error is logged and the caller falls back to Postgres.
    """

    def __init__(self, redis: Redis, ttl_s: int, service: str) -> None:
        self._redis = redis
        self._ttl_s = ttl_s
        self._service = service

    @staticmethod
    def _key(sku: str) -> str:
        return f"catalog:{sku}"

    async def get(self, sku: str) -> CatalogEntry | None:
        try:
            async with track_dependency(self._service, "redis"):
                raw = await self._redis.get(self._key(sku))
        except (RedisError, OSError) as exc:
            log.error("cache read failed", target="redis", error=repr(exc))
            return None
        if raw is None:
            return None
        data = json.loads(raw)
        return CatalogEntry(sku=data["sku"], name=data["name"], price_cents=data["price_cents"])

    async def set(self, entry: CatalogEntry) -> None:
        payload = json.dumps(
            {"sku": entry.sku, "name": entry.name, "price_cents": entry.price_cents}
        )
        try:
            async with track_dependency(self._service, "redis"):
                await self._redis.set(self._key(entry.sku), payload, ex=self._ttl_s)
        except (RedisError, OSError) as exc:
            log.error("cache write failed", target="redis", error=repr(exc))
