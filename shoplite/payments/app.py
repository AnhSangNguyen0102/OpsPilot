from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Annotated, Literal

import httpx
import structlog
from fastapi import Depends, FastAPI, HTTPException, Request, status
from pydantic import BaseModel, Field

from shoplite.common.config import ShopliteSettings
from shoplite.common.observability import instrument, make_client

log = structlog.get_logger()


class PaymentIn(BaseModel):
    order_id: str
    amount_cents: int = Field(gt=0)


class PaymentOut(BaseModel):
    payment_id: str
    status: Literal["approved"]


def get_provider(request: Request) -> httpx.AsyncClient:
    client: httpx.AsyncClient = request.app.state.provider
    return client


Provider = Annotated[httpx.AsyncClient, Depends(get_provider)]


def create_app(provider: httpx.AsyncClient | None = None) -> FastAPI:
    """Build the payments app. `provider` is an HTTP client whose base URL is the provider."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            if provider is not None:
                app.state.provider = provider
            else:
                settings = ShopliteSettings()
                app.state.provider = await stack.enter_async_context(
                    make_client(
                        settings.PAYMENT_PROVIDER_URL,
                        settings.HTTP_TIMEOUT_S,
                        "payments",
                        "payment-provider",
                    )
                )
            yield

    app = FastAPI(title="ShopLite payments", lifespan=lifespan)
    config = ShopliteSettings()
    instrument(app, "payments", config.LOG_LEVEL, config.FAULTS_ENABLED, config.FAULTS_STATE_FILE)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/payments", status_code=status.HTTP_201_CREATED)
    async def create_payment(body: PaymentIn, client: Provider) -> PaymentOut:
        try:
            resp = await client.post(
                "/charges", json={"reference": body.order_id, "amount_cents": body.amount_cents}
            )
        except httpx.TimeoutException:
            log.error("downstream timeout", target="payment-provider")
            raise HTTPException(
                status.HTTP_504_GATEWAY_TIMEOUT, "payment provider timed out"
            ) from None
        except httpx.HTTPError as exc:
            log.error("downstream unreachable", target="payment-provider", error=repr(exc))
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, "payment provider unreachable"
            ) from None
        if resp.status_code != status.HTTP_201_CREATED:
            log.error("downstream error", target="payment-provider", status=resp.status_code)
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, f"payment provider returned {resp.status_code}"
            )
        charge = resp.json()
        if charge["status"] != "approved":
            raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, "payment declined")
        return PaymentOut(payment_id=charge["charge_id"], status="approved")

    return app


app = create_app()
