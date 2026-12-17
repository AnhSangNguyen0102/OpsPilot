import io
import json
import logging
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from shoplite.common.observability import REQUEST_ID_HEADER, instrument, propagate_request_id

SERVICE = "test-svc"


def _count(route: str, status: str, method: str = "GET") -> float:
    value = REGISTRY.get_sample_value(
        "http_requests_total",
        {"service": SERVICE, "method": method, "route": route, "status": status},
    )
    return value or 0.0


def _latency_count(route: str) -> float:
    value = REGISTRY.get_sample_value(
        "http_request_duration_seconds_count",
        {"service": SERVICE, "method": "GET", "route": route},
    )
    return value or 0.0


def _logs(stream: io.StringIO) -> list[dict[str, Any]]:
    """Every line the service wrote must be one valid JSON object."""
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


@pytest.fixture
def downstream_headers() -> list[httpx.Headers]:
    return []


@pytest.fixture
def client(downstream_headers: list[httpx.Headers]) -> TestClient:
    def record(request: httpx.Request) -> httpx.Response:
        downstream_headers.append(request.headers)
        return httpx.Response(200)

    downstream = httpx.AsyncClient(
        base_url="http://downstream",
        transport=httpx.MockTransport(record),
        event_hooks={"request": [propagate_request_id]},
    )
    app = FastAPI()
    instrument(app, SERVICE)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/items/{item_id}")
    async def item(item_id: int) -> dict[str, int]:
        return {"id": item_id}

    @app.get("/unavailable")
    async def unavailable() -> None:
        raise HTTPException(503, "down")

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("boom")

    @app.get("/calls-downstream")
    async def calls_downstream() -> dict[str, str]:
        await downstream.get("/x")
        return {"status": "ok"}

    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def log_stream(client: TestClient) -> io.StringIO:
    """Point the JSON handler that instrument() installed at a buffer the test can read."""
    stream = io.StringIO()
    handler = logging.getLogger().handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(stream)
    return stream


def test_metrics_endpoint_exposes_the_three_metrics(client: TestClient) -> None:
    client.get("/items/1")
    body = client.get("/metrics").text

    assert "http_requests_total{" in body
    assert "http_request_duration_seconds_bucket{" in body
    assert "http_requests_in_progress{" in body


def test_requests_are_counted_by_route_template(client: TestClient) -> None:
    before = _count("/items/{item_id}", "200")
    before_latency = _latency_count("/items/{item_id}")

    client.get("/items/1")
    client.get("/items/2")

    assert _count("/items/{item_id}", "200") == before + 2
    assert _latency_count("/items/{item_id}") == before_latency + 2


def test_unknown_paths_share_one_label(client: TestClient) -> None:
    before = _count("unmatched", "404")

    client.get("/no/such/path")

    assert _count("unmatched", "404") == before + 1


def test_probes_and_scrapes_are_not_counted(client: TestClient) -> None:
    before = (_count("/healthz", "200"), _count("/metrics", "200"))

    client.get("/healthz")
    client.get("/metrics")

    assert (_count("/healthz", "200"), _count("/metrics", "200")) == before


def test_incoming_request_id_is_echoed_and_logged(
    client: TestClient, log_stream: io.StringIO
) -> None:
    resp = client.get("/items/1", headers={REQUEST_ID_HEADER: "req-abc"})

    assert resp.headers[REQUEST_ID_HEADER] == "req-abc"
    access = [line for line in _logs(log_stream) if line["event"] == "request"]
    assert access == [
        {
            "event": "request",
            "request_id": "req-abc",
            "service": SERVICE,
            "level": "info",
            "logger": "shoplite.common.observability",
            "timestamp": access[0]["timestamp"],
            "method": "GET",
            "route": "/items/{item_id}",
            "status": 200,
            "duration_ms": access[0]["duration_ms"],
        }
    ]


def test_missing_request_id_is_generated(client: TestClient) -> None:
    first = client.get("/items/1").headers[REQUEST_ID_HEADER]
    second = client.get("/items/1").headers[REQUEST_ID_HEADER]

    assert len(first) == 32
    assert first != second


def test_request_id_is_forwarded_to_downstream_calls(
    client: TestClient, downstream_headers: list[httpx.Headers]
) -> None:
    client.get("/calls-downstream", headers={REQUEST_ID_HEADER: "req-xyz"})

    assert downstream_headers[0][REQUEST_ID_HEADER] == "req-xyz"


def test_5xx_response_is_logged_as_error(client: TestClient, log_stream: io.StringIO) -> None:
    client.get("/unavailable")

    access = [line for line in _logs(log_stream) if line["event"] == "request"]
    assert access[0]["level"] == "error"
    assert access[0]["status"] == 503


def test_unhandled_exception_counts_as_500_and_logs_traceback(
    client: TestClient, log_stream: io.StringIO
) -> None:
    before = _count("/boom", "500")

    resp = client.get("/boom")

    assert resp.status_code == 500
    assert _count("/boom", "500") == before + 1
    logs = _logs(log_stream)
    crash = next(line for line in logs if line["event"] == "unhandled exception")
    assert crash["level"] == "error"
    assert crash["exception"][0]["exc_type"] == "RuntimeError"
    assert crash["request_id"]
