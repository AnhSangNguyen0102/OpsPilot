from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from opspilot.api.main import app
from opspilot.config import Settings, get_settings


@pytest.fixture
def client() -> Iterator[TestClient]:
    # Ignore any local .env file so tests depend only on the environment they set.
    app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None)
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_healthz_returns_ok_and_default_env(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ENV", raising=False)
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "env": "local"}


def test_healthz_reflects_env_override(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "staging")
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "env": "staging"}
