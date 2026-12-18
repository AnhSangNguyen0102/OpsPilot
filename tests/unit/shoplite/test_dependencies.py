import asyncio
from typing import Any

import httpx
import pytest
from prometheus_client import REGISTRY
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from shoplite.common.dependencies import TrackedTransport, track_dependency
from shoplite.inventory.cache import RedisCatalogCache
from shoplite.inventory.repo import CatalogEntry

SERVICE = "dep-test"


def _calls(target: str, outcome: str) -> float:
    value = REGISTRY.get_sample_value(
        "dependency_requests_total",
        {"service": SERVICE, "target": target, "outcome": outcome},
    )
    return value or 0.0


def _observed(target: str) -> float:
    value = REGISTRY.get_sample_value(
        "dependency_request_duration_seconds_count", {"service": SERVICE, "target": target}
    )
    return value or 0.0


async def _raise_in_block(target: str, exc: BaseException) -> None:
    async with track_dependency(SERVICE, target):
        raise exc


@pytest.mark.parametrize(
    ("exc", "outcome"),
    [
        (PoolTimeoutError("QueuePool limit of size 2 overflow 0 reached"), "pool_timeout"),
        (TimeoutError(), "timeout"),
        (httpx.ReadTimeout("slow"), "timeout"),
        (RedisTimeoutError(), "timeout"),
        (ConnectionRefusedError(), "error"),
    ],
)
def test_exceptions_are_classified_and_reraised(exc: BaseException, outcome: str) -> None:
    target = f"t-{outcome}-{type(exc).__module__}.{type(exc).__name__}"

    with pytest.raises(type(exc)):
        asyncio.run(_raise_in_block(target, exc))

    assert _calls(target, outcome) == 1
    assert _observed(target) == 1


def test_successful_block_counts_as_ok() -> None:
    async def run() -> None:
        async with track_dependency(SERVICE, "ok-target"):
            pass

    asyncio.run(run())

    assert _calls("ok-target", "ok") == 1


def test_tracked_transport_counts_5xx_as_error_and_4xx_as_ok() -> None:
    statuses = iter([200, 404, 503])
    inner = httpx.MockTransport(lambda _: httpx.Response(next(statuses)))

    async def run() -> None:
        async with httpx.AsyncClient(
            base_url="http://x", transport=TrackedTransport(SERVICE, "http-target", inner)
        ) as client:
            for _ in range(3):
                await client.get("/")

    asyncio.run(run())

    assert _calls("http-target", "ok") == 2
    assert _calls("http-target", "error") == 1


class FailingRedis:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def get(self, key: str) -> Any:
        raise self.exc

    async def set(self, key: str, value: str, ex: int) -> Any:
        raise self.exc


@pytest.mark.parametrize("exc", [RedisTimeoutError("timed out"), RedisConnectionError("down")])
def test_cache_failure_falls_back_instead_of_failing_the_request(exc: Exception) -> None:
    cache = RedisCatalogCache(FailingRedis(exc), ttl_s=60, service=SERVICE)  # type: ignore[arg-type]

    async def run() -> CatalogEntry | None:
        await cache.set(CatalogEntry("SKU-001", "Keyboard", 8900))
        return await cache.get("SKU-001")

    assert asyncio.run(run()) is None
    assert _calls("redis", "timeout") + _calls("redis", "error") >= 2
