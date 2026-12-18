import uuid
from typing import Literal

from fastapi import FastAPI, status
from pydantic import BaseModel, Field

from shoplite.common.config import ShopliteSettings
from shoplite.common.observability import instrument

# Charges above this amount are declined, so the decline path can be exercised on demand.
DECLINE_ABOVE_CENTS = 500_000


class ChargeIn(BaseModel):
    reference: str
    amount_cents: int = Field(gt=0)


class ChargeOut(BaseModel):
    charge_id: str
    status: Literal["approved", "declined"]


def create_app() -> FastAPI:
    app = FastAPI(title="ShopLite payment provider mock")
    config = ShopliteSettings()
    instrument(
        app, "payment-mock", config.LOG_LEVEL, config.FAULTS_ENABLED, config.FAULTS_STATE_FILE
    )

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/charges", status_code=status.HTTP_201_CREATED)
    async def charge(body: ChargeIn) -> ChargeOut:
        outcome: Literal["approved", "declined"] = (
            "declined" if body.amount_cents > DECLINE_ABOVE_CENTS else "approved"
        )
        return ChargeOut(charge_id=f"ch_{uuid.uuid4().hex}", status=outcome)

    return app


app = create_app()
