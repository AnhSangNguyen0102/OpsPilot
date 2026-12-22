from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from opspilot.db.models import Incident, IncidentAlert
from opspilot.incidents import dedupe_key, ingest_alert

T0 = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)


@dataclass(frozen=True)
class FakeAlert:
    fingerprint: str = "1a2b3c"
    starts_at: datetime = T0
    status: Literal["firing", "resolved"] = "firing"
    ends_at: datetime | None = None
    labels: dict[str, str] = field(
        default_factory=lambda: {
            "alertname": "ShopLiteHighErrorRate",
            "service": "orders",
            "severity": "critical",
        }
    )
    annotations: dict[str, str] = field(default_factory=dict)


def _count(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(Incident)) or 0


def test_first_firing_alert_opens_an_incident(session: Session) -> None:
    result = ingest_alert(session, FakeAlert(), now=T0)

    assert result.outcome == "created"
    incident = session.get(Incident, result.incident_id)
    assert incident is not None
    assert (incident.alertname, incident.service, incident.severity) == (
        "ShopLiteHighErrorRate",
        "orders",
        "critical",
    )
    assert incident.status == "open"
    assert incident.started_at == T0


def test_same_alert_five_times_makes_one_incident(session: Session) -> None:
    results = [ingest_alert(session, FakeAlert(), now=T0 + timedelta(minutes=i)) for i in range(5)]

    assert [r.outcome for r in results] == ["created"] + ["deduplicated"] * 4
    assert {r.incident_id for r in results} == {results[0].incident_id}
    assert _count(session) == 1
    incident = session.get(Incident, results[0].incident_id)
    assert incident is not None
    assert incident.alert_count == 5
    assert incident.last_seen_at == T0 + timedelta(minutes=4)


def test_same_episode_is_folded_even_after_the_window(session: Session) -> None:
    first = ingest_alert(session, FakeAlert(), now=T0)
    # Alertmanager's repeat_interval (4 h by default) re-sends a still-firing alert.
    again = ingest_alert(session, FakeAlert(), now=T0 + timedelta(hours=4))

    assert again.outcome == "deduplicated"
    assert again.incident_id == first.incident_id


def test_flapping_alert_within_the_window_joins_the_open_incident(session: Session) -> None:
    first = ingest_alert(session, FakeAlert(), now=T0)
    later = T0 + timedelta(minutes=10)
    flap = ingest_alert(session, FakeAlert(starts_at=later), now=later)

    assert flap.outcome == "deduplicated"
    assert flap.incident_id == first.incident_id
    assert session.scalar(select(func.count()).select_from(IncidentAlert)) == 2


def test_new_episode_after_the_window_opens_a_new_incident(session: Session) -> None:
    first = ingest_alert(session, FakeAlert(), now=T0)
    later = T0 + timedelta(minutes=16)
    second = ingest_alert(session, FakeAlert(starts_at=later), now=later)

    assert second.outcome == "created"
    assert second.incident_id != first.incident_id


def test_other_fingerprint_opens_its_own_incident(session: Session) -> None:
    ingest_alert(session, FakeAlert(), now=T0)
    other = ingest_alert(session, FakeAlert(fingerprint="ffff"), now=T0)

    assert other.outcome == "created"
    assert _count(session) == 2


def test_closed_incident_is_not_reopened_by_a_new_episode(session: Session) -> None:
    first = ingest_alert(session, FakeAlert(), now=T0)
    incident = session.get(Incident, first.incident_id)
    assert incident is not None
    incident.status = "closed"
    session.commit()

    later = T0 + timedelta(minutes=5)
    second = ingest_alert(session, FakeAlert(starts_at=later), now=later)

    assert second.outcome == "created"


def test_resolved_alert_marks_its_incident(session: Session) -> None:
    first = ingest_alert(session, FakeAlert(), now=T0)
    ended = T0 + timedelta(minutes=6)
    resolved = FakeAlert(status="resolved", ends_at=ended)

    result = ingest_alert(session, resolved, now=ended)

    assert (result.outcome, result.incident_id) == ("deduplicated", first.incident_id)
    incident = session.get(Incident, first.incident_id)
    assert incident is not None
    assert (incident.alert_status, incident.resolved_at) == ("resolved", ended)

    # The alert fires again: the incident is firing once more.
    refire = replace(FakeAlert(), starts_at=T0 + timedelta(minutes=8))
    ingest_alert(session, refire, now=T0 + timedelta(minutes=8))
    session.refresh(incident)
    assert (incident.alert_status, incident.resolved_at) == ("firing", None)


def test_resolved_alert_without_an_incident_is_ignored(session: Session) -> None:
    result = ingest_alert(session, FakeAlert(status="resolved", ends_at=T0), now=T0)

    assert (result.outcome, result.incident_id) == ("ignored", None)
    assert _count(session) == 0


def test_dedupe_key_ignores_the_timezone_of_starts_at() -> None:
    from datetime import timezone

    ict = T0.astimezone(timezone(timedelta(hours=7)))

    assert dedupe_key("fp", T0) == dedupe_key("fp", ict)
    assert dedupe_key("fp", T0) != dedupe_key("fp", T0 + timedelta(seconds=1))
