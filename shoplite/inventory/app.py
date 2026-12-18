from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from redis.asyncio import Redis

from shoplite.common.config import ShopliteSettings
from shoplite.common.db import Database
from shoplite.common.observability import instrument
from shoplite.inventory.cache import CatalogCache, RedisCatalogCache
from shoplite.inventory.repo import (
    CatalogEntry,
    InsufficientStockError,
    InventoryRepo,
    PostgresInventoryRepo,
)


class ProductOut(BaseModel):
    sku: str
    name: str
    price_cents: int
    stock: int


class ReservationIn(BaseModel):
    sku: str
    quantity: int = Field(ge=1, le=100)


class ReservationOut(BaseModel):
    sku: str
    quantity: int
    unit_price_cents: int


@dataclass
class InventoryDeps:
    repo: InventoryRepo
    cache: CatalogCache


def get_deps(request: Request) -> InventoryDeps:
    deps: InventoryDeps = request.app.state.deps
    return deps


Deps = Annotated[InventoryDeps, Depends(get_deps)]


async def _catalog_entry(deps: InventoryDeps, sku: str) -> CatalogEntry:
    """Read-through cache: Redis first, then Postgres. Raises 404 for an unknown SKU."""
    entry = await deps.cache.get(sku)
    if entry is None:
        entry = await deps.repo.get_catalog_entry(sku)
        if entry is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown sku {sku}")
        await deps.cache.set(entry)
    return entry


def create_app(deps: InventoryDeps | None = None) -> FastAPI:
    """Build the inventory app. Tests pass fakes; otherwise real backends open at startup."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            if deps is not None:
                app.state.deps = deps
            else:
                settings = ShopliteSettings()
                db = Database(settings.DATABASE_URL, "inventory")
                stack.push_async_callback(db.dispose)
                app.state.faults.add_listener(db.apply_faults)
                await db.apply_faults(app.state.faults.config)
                repo = PostgresInventoryRepo(db)
                await repo.init_schema()
                redis = Redis.from_url(
                    settings.REDIS_URL,
                    socket_timeout=settings.REDIS_TIMEOUT_S,
                    socket_connect_timeout=settings.REDIS_TIMEOUT_S,
                )
                stack.push_async_callback(redis.aclose)
                cache = RedisCatalogCache(redis, settings.CATALOG_CACHE_TTL_S, "inventory")
                app.state.deps = InventoryDeps(repo=repo, cache=cache)
            yield

    app = FastAPI(title="ShopLite inventory", lifespan=lifespan)
    config = ShopliteSettings()
    instrument(app, "inventory", config.LOG_LEVEL, config.FAULTS_ENABLED, config.FAULTS_STATE_FILE)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/products/{sku}")
    async def get_product(sku: str, deps: Deps) -> ProductOut:
        entry = await _catalog_entry(deps, sku)
        stock = await deps.repo.get_stock(sku)
        if stock is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown sku {sku}")
        return ProductOut(
            sku=entry.sku, name=entry.name, price_cents=entry.price_cents, stock=stock
        )

    @app.post("/reservations", status_code=status.HTTP_201_CREATED)
    async def reserve(body: ReservationIn, deps: Deps) -> ReservationOut:
        entry = await _catalog_entry(deps, body.sku)
        try:
            await deps.repo.reserve(body.sku, body.quantity)
        except InsufficientStockError:
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"not enough stock for {body.sku}"
            ) from None
        return ReservationOut(
            sku=body.sku, quantity=body.quantity, unit_price_cents=entry.price_cents
        )

    @app.post("/reservations/release", status_code=status.HTTP_204_NO_CONTENT)
    async def release(body: ReservationIn, deps: Deps) -> Response:
        await _catalog_entry(deps, body.sku)
        await deps.repo.release(body.sku, body.quantity)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return app


app = create_app()
