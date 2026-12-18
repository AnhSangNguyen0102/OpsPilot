import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any

import httpx
import structlog
from fastapi import Depends, FastAPI, HTTPException, Request, status
from pydantic import BaseModel, Field

from shoplite.common.config import ShopliteSettings
from shoplite.common.db import Database
from shoplite.common.observability import instrument, make_client
from shoplite.orders.repo import OrderRecord, OrderRepo, PostgresOrderRepo

log = structlog.get_logger()


class OrderIn(BaseModel):
    sku: str
    quantity: int = Field(ge=1, le=100)


class OrderOut(BaseModel):
    id: uuid.UUID
    sku: str
    quantity: int
    amount_cents: int
    status: str
    payment_id: str
    created_at: datetime

    @classmethod
    def from_record(cls, record: OrderRecord) -> "OrderOut":
        return cls(**record.__dict__)


@dataclass
class OrdersDeps:
    repo: OrderRepo
    inventory: httpx.AsyncClient
    payments: httpx.AsyncClient


def get_deps(request: Request) -> OrdersDeps:
    deps: OrdersDeps = request.app.state.deps
    return deps


Deps = Annotated[OrdersDeps, Depends(get_deps)]


async def _post(client: httpx.AsyncClient, service: str, path: str, body: Any) -> httpx.Response:
    """POST to a downstream service, turning network failures into 502/504."""
    try:
        return await client.post(path, json=body)
    except httpx.TimeoutException:
        log.error("downstream timeout", target=service, path=path)
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, f"{service} timed out") from None
    except httpx.HTTPError as exc:
        log.error("downstream unreachable", target=service, path=path, error=repr(exc))
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"{service} unreachable") from None


def _downstream_error(service: str, resp: httpx.Response) -> HTTPException:
    log.error("downstream error", target=service, status=resp.status_code)
    return HTTPException(status.HTTP_502_BAD_GATEWAY, f"{service} returned {resp.status_code}")


async def _release(inventory: httpx.AsyncClient, body: OrderIn) -> None:
    """Best effort: give reserved stock back after the payment step failed."""
    try:
        await inventory.post("/reservations/release", json=body.model_dump())
    except httpx.HTTPError as exc:
        log.error("release failed, stock stays reserved", sku=body.sku, error=repr(exc))


def create_app(deps: OrdersDeps | None = None) -> FastAPI:
    """Build the orders app. Tests pass fakes; otherwise real backends open at startup."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            if deps is not None:
                app.state.deps = deps
            else:
                settings = ShopliteSettings()
                db = Database(settings.DATABASE_URL, "orders")
                stack.push_async_callback(db.dispose)
                app.state.faults.add_listener(db.apply_faults)
                await db.apply_faults(app.state.faults.config)
                repo = PostgresOrderRepo(db)
                await repo.init_schema()
                inventory = await stack.enter_async_context(
                    make_client(
                        settings.INVENTORY_URL, settings.HTTP_TIMEOUT_S, "orders", "inventory"
                    )
                )
                payments = await stack.enter_async_context(
                    make_client(
                        settings.PAYMENTS_URL, settings.HTTP_TIMEOUT_S, "orders", "payments"
                    )
                )
                app.state.deps = OrdersDeps(repo=repo, inventory=inventory, payments=payments)
            yield

    app = FastAPI(title="ShopLite orders", lifespan=lifespan)
    config = ShopliteSettings()
    instrument(app, "orders", config.LOG_LEVEL, config.FAULTS_ENABLED, config.FAULTS_STATE_FILE)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/orders", status_code=status.HTTP_201_CREATED)
    async def create_order(body: OrderIn, deps: Deps) -> OrderOut:
        order_id = uuid.uuid4()

        # 1. Reserve stock. 404 and 409 are the caller's problem and pass through unchanged.
        resp = await _post(deps.inventory, "inventory", "/reservations", body.model_dump())
        if resp.status_code in (status.HTTP_404_NOT_FOUND, status.HTTP_409_CONFLICT):
            raise HTTPException(resp.status_code, resp.json().get("detail"))
        if resp.status_code != status.HTTP_201_CREATED:
            raise _downstream_error("inventory", resp)
        amount_cents = resp.json()["unit_price_cents"] * body.quantity

        # 2. Charge. On any failure the reservation is released before the error is returned.
        try:
            resp = await _post(
                deps.payments,
                "payments",
                "/payments",
                {"order_id": str(order_id), "amount_cents": amount_cents},
            )
        except HTTPException:
            await _release(deps.inventory, body)
            raise
        if resp.status_code != status.HTTP_201_CREATED:
            await _release(deps.inventory, body)
            if resp.status_code == status.HTTP_402_PAYMENT_REQUIRED:
                raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, "payment declined")
            raise _downstream_error("payments", resp)

        # 3. Persist.
        record = OrderRecord(
            id=order_id,
            sku=body.sku,
            quantity=body.quantity,
            amount_cents=amount_cents,
            status="confirmed",
            payment_id=resp.json()["payment_id"],
            created_at=datetime.now(UTC),
        )
        await deps.repo.save(record)
        return OrderOut.from_record(record)

    @app.get("/orders/{order_id}")
    async def get_order(order_id: uuid.UUID, deps: Deps) -> OrderOut:
        record = await deps.repo.get(order_id)
        if record is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "order not found")
        return OrderOut.from_record(record)

    return app


app = create_app()
