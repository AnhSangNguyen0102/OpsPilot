import logging
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from opspilot.config import Settings
from opspilot.db.models import Incident
from opspilot.queue import ArqQueue, LoggingQueue, get_queue
from opspilot.worker import SWEEP_WINDOW, open_incidents, sweep_open_incidents
from tests.conftest import T0


def _settings(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)


def test_redis_url_selects_the_queue() -> None:
    assert isinstance(get_queue(_settings(REDIS_URL=None)), LoggingQueue)
    assert isinstance(get_queue(_settings(REDIS_URL="redis://127.0.0.1:6380/0")), ArqQueue)


def test_redis_down_does_not_fail_the_webhook(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR):
        ArqQueue("redis://127.0.0.1:1/0").enqueue("inc_test")

    assert "could not queue inc_test" in caplog.text


class FakeRedis:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, str, str]] = []

    async def enqueue_job(self, name: str, incident_id: str, _job_id: str) -> object:
        self.jobs.append((name, incident_id, _job_id))
        return object()


def test_sweep_finds_recent_open_incidents(session: Session, incident_id: str, db_url: str) -> None:
    settings = _settings(DATABASE_URL=db_url)
    assert open_incidents(settings, T0 + timedelta(minutes=5)) == [incident_id]
    assert open_incidents(settings, T0 + SWEEP_WINDOW + timedelta(minutes=1)) == []

    incident = session.get(Incident, incident_id)
    assert incident is not None
    incident.status = "reported"
    session.commit()
    assert open_incidents(settings, T0 + timedelta(minutes=5)) == []


async def _sweep(redis: FakeRedis, settings: Settings) -> None:
    await sweep_open_incidents({"redis": redis, "settings": settings})


def test_sweep_uses_the_incident_as_job_id(
    session: Session, incident_id: str, db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    monkeypatch.setattr("opspilot.worker.open_incidents", lambda *_: [incident_id])
    redis = FakeRedis()

    asyncio.run(_sweep(redis, _settings(DATABASE_URL=db_url)))

    assert redis.jobs == [("investigate_incident", incident_id, incident_id)]
