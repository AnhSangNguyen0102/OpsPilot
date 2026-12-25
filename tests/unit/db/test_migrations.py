from datetime import UTC, datetime, timedelta, timezone

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from opspilot.db.models import Base, Incident, new_id
from opspilot.db.session import get_engine
from tests.conftest import alembic_config

TABLES = {"incidents", "incident_alerts", "tool_calls", "approvals", "audit_logs"}


def test_upgrade_creates_every_table(db_url: str) -> None:
    assert set(inspect(get_engine(db_url)).get_table_names()) >= TABLES


def test_migrations_match_the_models(db_url: str) -> None:
    with get_engine(db_url).connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)

    assert diff == []


def test_downgrade_removes_every_table(db_url: str) -> None:
    command.downgrade(alembic_config(db_url), "base")

    assert not TABLES & set(inspect(get_engine(db_url)).get_table_names())


def _incident(started_at: datetime) -> Incident:
    return Incident(
        id=new_id("inc"),
        fingerprint="fp",
        alertname="ShopLiteHighErrorRate",
        alert_status="firing",
        labels={},
        annotations={},
        started_at=started_at,
        first_seen_at=started_at,
        last_seen_at=started_at,
    )


def test_timestamps_come_back_in_utc(session: Session) -> None:
    ict = timezone(timedelta(hours=7))
    incident = _incident(datetime(2026, 12, 22, 15, 0, tzinfo=ict))
    session.add(incident)
    session.commit()
    session.expire_all()

    stored = session.get(Incident, incident.id)

    assert stored is not None
    assert stored.started_at == datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
    assert stored.started_at.tzinfo is UTC


def test_naive_timestamps_are_refused(session: Session) -> None:
    session.add(_incident(datetime(2026, 12, 22, 8, 0)))

    with pytest.raises(Exception, match="naive datetime"):
        session.commit()
