import asyncio
import random
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from shoplite.common.faults import FaultConfig, FaultController
from shoplite.common.observability import instrument

SERVICE = "faulty-svc"


def _count(status: str) -> float:
    value = REGISTRY.get_sample_value(
        "http_requests_total",
        {"service": SERVICE, "method": "GET", "route": "/items/{item_id}", "status": status},
    )
    return value or 0.0


def _app(faults_enabled: bool = True) -> FastAPI:
    app = FastAPI()
    instrument(app, SERVICE, faults_enabled=faults_enabled)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/items/{item_id}")
    async def item(item_id: int) -> dict[str, int]:
        return {"id": item_id}

    return app


@pytest.fixture
def client() -> TestClient:
    return TestClient(_app(), raise_server_exceptions=False)


def test_starts_healthy(client: TestClient) -> None:
    resp = client.get("/admin/faults")

    assert resp.status_code == 200
    assert FaultConfig.model_validate(resp.json()).is_healthy()


def test_error_rate_one_fails_every_request_under_its_route(client: TestClient) -> None:
    before_500, before_200 = _count("500"), _count("200")

    client.put("/admin/faults", json={"error_rate": 1.0})
    statuses = [client.get("/items/1").status_code for _ in range(3)]

    assert statuses == [500, 500, 500]
    # Counted under the real route template, not "unmatched": the metrics show it at once.
    assert _count("500") == before_500 + 3
    assert _count("200") == before_200


def test_clearing_faults_restores_success(client: TestClient) -> None:
    client.put("/admin/faults", json={"error_rate": 1.0})

    assert client.delete("/admin/faults").status_code == 204
    assert client.get("/items/1").status_code == 200


def test_put_replaces_the_whole_config(client: TestClient) -> None:
    client.put("/admin/faults", json={"error_rate": 1.0, "latency_ms": 5})

    body = client.put("/admin/faults", json={"latency_ms": 5}).json()

    assert body["error_rate"] == 0.0
    assert body["latency_ms"] == 5


def test_probes_metrics_and_admin_are_never_faulted(client: TestClient) -> None:
    client.put("/admin/faults", json={"error_rate": 1.0})

    assert client.get("/healthz").status_code == 200
    assert client.get("/metrics").status_code == 200
    assert client.get("/admin/faults").status_code == 200


def test_latency_is_added_before_the_handler(client: TestClient) -> None:
    client.put("/admin/faults", json={"latency_ms": 200})

    start = time.perf_counter()
    client.get("/items/1")

    assert time.perf_counter() - start >= 0.2


@pytest.mark.parametrize(
    "body",
    [
        {"error_rate": 1.5},
        {"latency_ms": -1},
        {"db_pool_size": 0},
        {"unknown_fault": True},
    ],
)
def test_invalid_config_is_rejected(client: TestClient, body: dict[str, object]) -> None:
    assert client.put("/admin/faults", json=body).status_code == 422


def test_admin_endpoint_is_absent_unless_enabled() -> None:
    client = TestClient(_app(faults_enabled=False))

    assert client.get("/admin/faults").status_code == 404
    assert client.get("/items/1").status_code == 200


def test_leak_grows_per_request_and_is_freed_on_clear() -> None:
    controller = FaultController()
    asyncio.run(controller.apply(FaultConfig(leak_kib_per_request=64)))

    for _ in range(3):
        asyncio.run(controller.before_request())

    assert controller.leaked_bytes == 3 * 64 * 1024
    asyncio.run(controller.apply(FaultConfig()))
    assert controller.leaked_bytes == 0


def test_error_rate_is_a_share_of_requests() -> None:
    controller = FaultController(rng=random.Random(7))
    asyncio.run(controller.apply(FaultConfig(error_rate=0.25)))

    async def run() -> int:
        failures = 0
        for _ in range(2000):
            try:
                await controller.before_request()
            except ZeroDivisionError:
                failures += 1
        return failures

    failures = asyncio.run(run())

    assert 0.2 < failures / 2000 < 0.3


def test_listeners_receive_every_new_config() -> None:
    controller = FaultController()
    seen: list[FaultConfig] = []

    async def listener(config: FaultConfig) -> None:
        seen.append(config)

    controller.add_listener(listener)
    asyncio.run(controller.apply(FaultConfig(db_pool_size=2, db_hold_ms=500)))
    asyncio.run(controller.apply(FaultConfig()))

    assert [c.db_pool_size for c in seen] == [2, None]


def test_state_file_keeps_the_config_across_a_restart(tmp_path: Path) -> None:
    state = tmp_path / "faults.json"
    first = FaultController(state_file=state)
    asyncio.run(first.apply(FaultConfig(leak_kib_per_request=5120)))

    restarted = FaultController(state_file=state)
    assert restarted.config.leak_kib_per_request == 5120

    asyncio.run(restarted.apply(FaultConfig()))
    assert FaultController(state_file=state).config.is_healthy()
