import json
from typing import Protocol

from redis.asyncio import Redis

from shoplite.inventory.repo import CatalogEntry


class CatalogCache(Protocol):
    async def get(self, sku: str) -> CatalogEntry | None: ...

    async def set(self, entry: CatalogEntry) -> None: ...


class RedisCatalogCache:
    """Caches catalog entries (name, price) in Redis. Stock is never cached."""

    def __init__(self, redis: Redis, ttl_s: int) -> None:
        self._redis = redis
        self._ttl_s = ttl_s

    @staticmethod
    def _key(sku: str) -> str:
        return f"catalog:{sku}"

    async def get(self, sku: str) -> CatalogEntry | None:
        raw = await self._redis.get(self._key(sku))
        if raw is None:
            return None
        data = json.loads(raw)
        return CatalogEntry(sku=data["sku"], name=data["name"], price_cents=data["price_cents"])

    async def set(self, entry: CatalogEntry) -> None:
        payload = json.dumps(
            {"sku": entry.sku, "name": entry.name, "price_cents": entry.price_cents}
        )
        await self._redis.set(self._key(entry.sku), payload, ex=self._ttl_s)
