from collections.abc import Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from shoplite.payment_mock.app import DECLINE_ABOVE_CENTS
from shoplite.payment_mock.app import create_app as create_mock_app
from shoplite.payments.app import create_app

Handler = Callable[[httpx.Request], httpx.Response]


def _client(handler: Handler) -> TestClient:
    provider = httpx.AsyncClient(base_url="http://provider", transport=httpx.MockTransport(handler))
    return TestClient(create_app(provider))


def test_approved_charge_returns_201_with_payment_id() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={"charge_id": "ch_1", "status": "approved"})

    with _client(handler) as client:
        resp = client.post("/payments", json={"order_id": "o-1", "amount_cents": 500})

    assert resp.status_code == 201
    assert resp.json() == {"payment_id": "ch_1", "status": "approved"}
    assert seen[0].url.path == "/charges"


def test_declined_charge_returns_402() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"charge_id": "ch_1", "status": "declined"})

    with _client(handler) as client:
        resp = client.post("/payments", json={"order_id": "o-1", "amount_cents": 500})

    assert resp.status_code == 402


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (httpx.ReadTimeout("slow"), 504),
        (httpx.ConnectError("down"), 502),
    ],
)
def test_provider_network_errors_map_to_gateway_errors(
    error: httpx.HTTPError, expected: int
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    with _client(handler) as client:
        resp = client.post("/payments", json={"order_id": "o-1", "amount_cents": 500})

    assert resp.status_code == expected


def test_provider_server_error_is_502() -> None:
    with _client(lambda request: httpx.Response(500)) as client:
        resp = client.post("/payments", json={"order_id": "o-1", "amount_cents": 500})

    assert resp.status_code == 502


def test_mock_provider_declines_only_large_amounts() -> None:
    with TestClient(create_mock_app()) as client:
        small = client.post("/charges", json={"reference": "o", "amount_cents": 100})
        large = client.post(
            "/charges", json={"reference": "o", "amount_cents": DECLINE_ABOVE_CENTS + 1}
        )

    assert small.status_code == 201
    assert small.json()["status"] == "approved"
    assert small.json()["charge_id"].startswith("ch_")
    assert large.json()["status"] == "declined"
