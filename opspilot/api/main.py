from fastapi import FastAPI

from opspilot.config import get_settings

app = FastAPI(title="OpsPilot")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Return service health status and active environment."""
    settings = get_settings()
    return {"status": "ok", "env": settings.ENV}
