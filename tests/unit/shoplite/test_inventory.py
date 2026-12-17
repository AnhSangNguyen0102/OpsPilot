from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from shoplite.inventory.app import InventoryDeps, create_app
from shoplite.inventory.repo import CatalogEntry, InsufficientStockError


class FakeRepo:
    def __init__(self) -> None:
        self.catalog = {"SKU-001": CatalogEntry("SKU-001", "Keyboard", 8900)}
        self.stock = {"SKU-001": 3}
        self.catalog_reads = 0

    async def get_catalog_entry(self, sku: str) -> CatalogEntry | None:
        self.catalog_reads += 1
        return self.catalog.get(sku)

    async def get_stock(self, sku: str) -> int | None:
        return self.stock.get(sku)

    async def reserve(self, sku: str, quantity: int) -> None:
        if self.stock[sku] < quantity:
            raise InsufficientStockError(sku)
        self.stock[sku] -= quantity

    async def release(self, sku: str, quantity: int) -> None:
        self.stock[sku] += quantity


class FakeCache:
    def __init__(self) -> None:
        self.entries: dict[str, CatalogEntry] = {}

    async def get(self, sku: str) -> CatalogEntry | None:
        return self.entries.get(sku)

    async def set(self, entry: CatalogEntry) -> None:
        self.entries[entry.sku] = entry


@pytest.fixture
def repo() -> FakeRepo:
    return FakeRepo()


@pytest.fixture
def cache() -> FakeCache:
    return FakeCache()


@pytest.fixture
def client(repo: FakeRepo, cache: FakeCache) -> Iterator[TestClient]:
    with TestClient(create_app(InventoryDeps(repo=repo, cache=cache))) as c:
        yield c


def test_get_product_returns_catalog_and_live_stock(client: TestClient) -> None:
    resp = client.get("/products/SKU-001")

    assert resp.status_code == 200
    assert resp.json() == {"sku": "SKU-001", "name": "Keyboard", "price_cents": 8900, "stock": 3}


def test_catalog_is_read_from_cache_after_first_lookup(
    client: TestClient, repo: FakeRepo, cache: FakeCache
) -> None:
    client.get("/products/SKU-001")
    client.get("/products/SKU-001")

    assert repo.catalog_reads == 1
    assert "SKU-001" in cache.entries


def test_unknown_sku_is_404(client: TestClient) -> None:
    assert client.get("/products/NOPE").status_code == 404
    assert client.post("/reservations", json={"sku": "NOPE", "quantity": 1}).status_code == 404


def test_reserve_takes_stock_and_returns_unit_price(client: TestClient, repo: FakeRepo) -> None:
    resp = client.post("/reservations", json={"sku": "SKU-001", "quantity": 2})

    assert resp.status_code == 201
    assert resp.json() == {"sku": "SKU-001", "quantity": 2, "unit_price_cents": 8900}
    assert repo.stock["SKU-001"] == 1


def test_reserve_more_than_stock_is_409_and_leaves_stock(
    client: TestClient, repo: FakeRepo
) -> None:
    resp = client.post("/reservations", json={"sku": "SKU-001", "quantity": 4})

    assert resp.status_code == 409
    assert repo.stock["SKU-001"] == 3


def test_reserve_rejects_non_positive_quantity(client: TestClient) -> None:
    resp = client.post("/reservations", json={"sku": "SKU-001", "quantity": 0})

    assert resp.status_code == 422


def test_release_puts_stock_back(client: TestClient, repo: FakeRepo) -> None:
    client.post("/reservations", json={"sku": "SKU-001", "quantity": 2})
    resp = client.post("/reservations/release", json={"sku": "SKU-001", "quantity": 2})

    assert resp.status_code == 204
    assert repo.stock["SKU-001"] == 3
