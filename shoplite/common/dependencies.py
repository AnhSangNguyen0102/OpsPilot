"""Metrics for calls a service makes to its dependencies (Postgres, Redis, other services).

They feed `get_dependency_metrics` (plan section 3.5): call rate, error share and p95 per
target, plus pool exhaustion. Without them a slow Redis and a slow handler look the same
from the outside.
"""

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from prometheus_client import Counter, Histogram
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

DEPENDENCY_REQUESTS = Counter(
    "dependency_requests_total",
    "Calls to a dependency, by outcome: ok, error, timeout or pool_timeout.",
    ["service", "target", "outcome"],
)
DEPENDENCY_LATENCY = Histogram(
    "dependency_request_duration_seconds",
    "Time spent on one call to a dependency, waiting for a pooled connection included.",
    ["service", "target"],
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 0.8, 1.0, 2.5, 5.0, 10.0),
)

_TIMEOUTS = (TimeoutError, httpx.TimeoutException, RedisTimeoutError)


def _outcome(exc: BaseException) -> str:
    # sqlalchemy's pool TimeoutError is not a builtin TimeoutError: check it first.
    if isinstance(exc, PoolTimeoutError):
        return "pool_timeout"
    if isinstance(exc, _TIMEOUTS):
        return "timeout"
    return "error"


@dataclass
class DependencyCall:
    outcome: str = "ok"

    def fail(self) -> None:
        """Mark a call that returned normally as failed (an HTTP 5xx, for example)."""
        self.outcome = "error"


@asynccontextmanager
async def track_dependency(service: str, target: str) -> AsyncIterator[DependencyCall]:
    """Time the block and count it under `target`; exceptions are classified and re-raised."""
    call = DependencyCall()
    start = time.perf_counter()
    try:
        yield call
    except BaseException as exc:
        call.outcome = _outcome(exc)
        raise
    finally:
        DEPENDENCY_LATENCY.labels(service, target).observe(time.perf_counter() - start)
        DEPENDENCY_REQUESTS.labels(service, target, call.outcome).inc()


class TrackedTransport(httpx.AsyncBaseTransport):
    """httpx transport that records every request as a call to `target`; 5xx counts as error."""

    def __init__(self, service: str, target: str, inner: httpx.AsyncBaseTransport) -> None:
        self._service = service
        self._target = target
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        async with track_dependency(self._service, self._target) as call:
            response = await self._inner.handle_async_request(request)
            if response.status_code >= 500:
                call.fail()
            return response

    async def aclose(self) -> None:
        await self._inner.aclose()
