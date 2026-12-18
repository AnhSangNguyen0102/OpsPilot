import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from opspilot.api.alerts import AlertmanagerPayload
from opspilot.api.main import app
from opspilot.config import Settings, get_settings

# Payloads Alertmanager sent to the webhook on k3d (task 2.5), one per alert rule.
FIXTURES = Path(__file__).parents[2] / "fixtures" / "alertmanager"
WEBHOOK = "/api/v1/alerts/webhook"


def _fixture(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return data


@pytest.fixture
def capture_dir(tmp_path: Path) -> Path:
    return tmp_path / "alerts"


@pytest.fixture
def client(capture_dir: Path) -> Iterator[TestClient]:
    settings = Settings(_env_file=None, ALERT_CAPTURE_DIR=capture_dir)  # type: ignore[call-arg]
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("path", sorted(FIXTURES.glob("*.json")), ids=lambda p: p.stem)
def test_every_recorded_payload_parses(path: Path) -> None:
    payload = AlertmanagerPayload.model_validate_json(path.read_text(encoding="utf-8"))

    assert payload.alerts
    for alert in payload.alerts:
        assert alert.labels["opspilot"] == "true"
        assert alert.labels["service"]
        assert alert.fingerprint


def test_webhook_accepts_a_firing_group(client: TestClient) -> None:
    resp = client.post(WEBHOOK, json=_fixture("high_error_rate-firing"))

    assert resp.status_code == 202
    assert resp.json() == {"received": 1}


def test_firing_and_resolved_share_the_fingerprint() -> None:
    firing = AlertmanagerPayload.model_validate(_fixture("high_error_rate-firing"))
    resolved = AlertmanagerPayload.model_validate(_fixture("high_error_rate-resolved"))

    assert resolved.status == "resolved"
    assert firing.alerts[0].fingerprint == resolved.alerts[0].fingerprint
    assert firing.alerts[0].starts_at == resolved.alerts[0].starts_at
    assert resolved.alerts[0].ends_at is not None
    assert resolved.alerts[0].ends_at > resolved.alerts[0].starts_at


def test_webhook_writes_the_payload_to_the_capture_dir(
    client: TestClient, capture_dir: Path
) -> None:
    client.post(WEBHOOK, json=_fixture("pod_restarting-firing"))

    [written] = capture_dir.iterdir()
    assert written.name.endswith("-ShopLitePodRestarting-firing.json")
    assert AlertmanagerPayload.model_validate_json(written.read_text(encoding="utf-8"))


def test_webhook_rejects_a_body_that_is_not_alertmanager(client: TestClient) -> None:
    assert client.post(WEBHOOK, json={"alerts": []}).status_code == 422
