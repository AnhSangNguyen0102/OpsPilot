from typing import Annotated

from fastapi import Depends, FastAPI

from opspilot.api import alerts
from opspilot.config import Settings, get_settings

app = FastAPI(title="OpsPilot")
app.include_router(alerts.router)


@app.get("/healthz")
def healthz(settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, str]:
    """Return service health status and active environment."""
    return {"status": "ok", "env": settings.ENV}
