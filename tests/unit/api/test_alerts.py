import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from opspilot.api.alerts import AlertmanagerPayload
from opspilot.api.main import app
from opspilot.config import Settings, get_settings
from opspilot.db.models import Incident
from opspilot.queue import get_queue

# Payloads Alertmanager sent to the webhook on k3d (task 2.5), one per alert rule.
FIXTURES = Path(__file__).parents[2] / "fixtures" / "alertmanager"
WEBHOOK = "/api/v1/alerts/webhook"


def _fixture(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return data


@pytest.fixture
def capture_dir(tmp_path: Path) -> Path:
    return tmp_path / "alerts"


class RecordingQueue:
    def __init__(self) -> None:
        self.enqueued: list[str] = []

    def enqueue(self, incident_id: str) -> None:
        self.enqueued.append(incident_id)


@pytest.fixture
def queue() -> RecordingQueue:
    return RecordingQueue()


@pytest.fixture
def client(capture_dir: Path, db_url: str, queue: RecordingQueue) -> Iterator[TestClient]:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None, ALERT_CAPTURE_DIR=capture_dir, DATABASE_URL=db_url
    )
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_queue] = lambda: queue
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


def _incidents(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Incident)) or 0


def test_webhook_opens_an_incident_and_queues_it(
    client: TestClient, queue: RecordingQueue, session: Session
) -> None:
    resp = client.post(WEBHOOK, json=_fixture("high_error_rate-firing"))

    assert resp.status_code == 202
    body = resp.json()
    assert body["received"] == 1
    assert body["deduplicated"] == []
    [incident_id] = body["created"]
    assert queue.enqueued == [incident_id]
    incident = session.get(Incident, incident_id)
    assert incident is not None
    assert (incident.alertname, incident.service) == ("ShopLiteHighErrorRate", "orders")


def test_same_payload_five_times_makes_one_incident(
    client: TestClient, queue: RecordingQueue, session: Session
) -> None:
    """Acceptance test of task 3.1."""
    payload = _fixture("high_latency_p95-firing")

    bodies = [client.post(WEBHOOK, json=payload).json() for _ in range(5)]

    assert _incidents(session) == 1
    assert len(queue.enqueued) == 1
    assert [len(b["created"]) for b in bodies] == [1, 0, 0, 0, 0]
    assert all(b["deduplicated"] == queue.enqueued for b in bodies[1:])


def test_concurrent_deliveries_make_one_incident(
    client: TestClient, queue: RecordingQueue, session: Session
) -> None:
    payload = _fixture("pod_restarting-firing")

    with ThreadPoolExecutor(max_workers=5) as pool:
        statuses = list(
            pool.map(lambda _: client.post(WEBHOOK, json=payload).status_code, range(5))
        )

    assert statuses == [202] * 5
    assert _incidents(session) == 1
    assert len(queue.enqueued) == 1


def test_resolved_payload_updates_the_incident(client: TestClient, session: Session) -> None:
    [incident_id] = client.post(WEBHOOK, json=_fixture("high_error_rate-firing")).json()["created"]

    body = client.post(WEBHOOK, json=_fixture("high_error_rate-resolved")).json()

    assert body["created"] == []
    assert body["deduplicated"] == [incident_id]
    incident = session.get(Incident, incident_id)
    assert incident is not None
    assert incident.alert_status == "resolved"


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
