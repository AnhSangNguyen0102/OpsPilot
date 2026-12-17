import json
import uuid
from collections.abc import Callable

import httpx
from fastapi.testclient import TestClient

from shoplite.orders.app import OrdersDeps, create_app
from shoplite.orders.repo import OrderRecord

Handler = Callable[[httpx.Request], httpx.Response]


class FakeRepo:
    def __init__(self) -> None:
        self.orders: dict[uuid.UUID, OrderRecord] = {}

    async def save(self, order: OrderRecord) -> None:
        self.orders[order.id] = order

    async def get(self, order_id: uuid.UUID) -> OrderRecord | None:
        return self.orders.get(order_id)


class Downstream:
    """Records calls to inventory and payments and answers them with the given handlers."""

    def __init__(self, inventory: Handler, payments: Handler) -> None:
        self.calls: list[tuple[str, str, dict[str, object]]] = []
        self._inventory = inventory
        self._payments = payments

    def client(self, name: str) -> httpx.AsyncClient:
        handler = self._inventory if name == "inventory" else self._payments

        def record(request: httpx.Request) -> httpx.Response:
            self.calls.append((name, request.url.path, json.loads(request.content)))
            return handler(request)

        return httpx.AsyncClient(base_url=f"http://{name}", transport=httpx.MockTransport(record))

    def paths(self) -> list[str]:
        return [f"{name}{path}" for name, path, _ in self.calls]


def reserve_ok(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/reservations/release":
        return httpx.Response(204)
    body = json.loads(request.content)
    return httpx.Response(
        201, json={"sku": body["sku"], "quantity": body["quantity"], "unit_price_cents": 2500}
    )


def pay_ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(201, json={"payment_id": "ch_42", "status": "approved"})


def _app(downstream: Downstream, repo: FakeRepo) -> TestClient:
    deps = OrdersDeps(
        repo=repo, inventory=downstream.client("inventory"), payments=downstream.client("payments")
    )
    return TestClient(create_app(deps))


def test_create_order_reserves_pays_saves_and_returns_201() -> None:
    downstream, repo = Downstream(reserve_ok, pay_ok), FakeRepo()

    with _app(downstream, repo) as client:
        resp = client.post("/orders", json={"sku": "SKU-001", "quantity": 2})

    assert resp.status_code == 201
    body = resp.json()
    assert body["amount_cents"] == 5000
    assert body["status"] == "confirmed"
    assert body["payment_id"] == "ch_42"
    assert downstream.paths() == ["inventory/reservations", "payments/payments"]
    # The order id sent to payments is the id of the stored order.
    assert downstream.calls[1][2] == {"order_id": body["id"], "amount_cents": 5000}
    assert uuid.UUID(body["id"]) in repo.orders


def test_created_order_can_be_read_back() -> None:
    with _app(Downstream(reserve_ok, pay_ok), FakeRepo()) as client:
        order_id = client.post("/orders", json={"sku": "SKU-001", "quantity": 1}).json()["id"]
        resp = client.get(f"/orders/{order_id}")

    assert resp.status_code == 200
    assert resp.json()["id"] == order_id


def test_unknown_order_is_404() -> None:
    with _app(Downstream(reserve_ok, pay_ok), FakeRepo()) as client:
        assert client.get(f"/orders/{uuid.uuid4()}").status_code == 404


def test_out_of_stock_passes_409_through_and_never_charges() -> None:
    def no_stock(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"detail": "not enough stock for SKU-001"})

    downstream, repo = Downstream(no_stock, pay_ok), FakeRepo()
    with _app(downstream, repo) as client:
        resp = client.post("/orders", json={"sku": "SKU-001", "quantity": 2})

    assert resp.status_code == 409
    assert downstream.paths() == ["inventory/reservations"]
    assert repo.orders == {}


def test_declined_payment_releases_stock_and_returns_402() -> None:
    def declined(request: httpx.Request) -> httpx.Response:
        return httpx.Response(402, json={"detail": "payment declined"})

    downstream, repo = Downstream(reserve_ok, declined), FakeRepo()
    with _app(downstream, repo) as client:
        resp = client.post("/orders", json={"sku": "SKU-001", "quantity": 2})

    assert resp.status_code == 402
    assert downstream.paths() == [
        "inventory/reservations",
        "payments/payments",
        "inventory/reservations/release",
    ]
    assert downstream.calls[2][2] == {"sku": "SKU-001", "quantity": 2}
    assert repo.orders == {}


def test_payments_timeout_releases_stock_and_returns_504() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    downstream, repo = Downstream(reserve_ok, timeout), FakeRepo()
    with _app(downstream, repo) as client:
        resp = client.post("/orders", json={"sku": "SKU-001", "quantity": 1})

    assert resp.status_code == 504
    assert downstream.paths()[-1] == "inventory/reservations/release"
    assert repo.orders == {}


def test_inventory_unreachable_is_502() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with _app(Downstream(down, pay_ok), FakeRepo()) as client:
        resp = client.post("/orders", json={"sku": "SKU-001", "quantity": 1})

    assert resp.status_code == 502


def test_invalid_quantity_is_422_without_downstream_calls() -> None:
    downstream = Downstream(reserve_ok, pay_ok)
    with _app(downstream, FakeRepo()) as client:
        resp = client.post("/orders", json={"sku": "SKU-001", "quantity": 0})

    assert resp.status_code == 422
    assert downstream.calls == []
