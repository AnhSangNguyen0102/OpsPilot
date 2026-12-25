"""Turn Alertmanager alerts into incidents, without duplicates (task 3.1).

Alertmanager delivers the same alert many times: every `group_interval` while the group
changes, every `repeat_interval` while it keeps firing, and again if a delivery is retried.
Each delivery must not start a new investigation. Two rules fold deliveries together:

1. Same episode. An alert is identified by sha256(fingerprint | startsAt). A key seen
   before always lands in the incident it was first folded into.
2. Flapping. A new episode (same fingerprint, new startsAt) joins the open incident with
   that fingerprint if the incident was seen within the dedupe window (15 minutes).

Only a firing alert opens an incident. A resolved alert updates the incident it belongs to
and is otherwise ignored.
"""

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from opspilot.db.models import Incident, IncidentAlert, new_id

log = logging.getLogger(__name__)


class AlertLike(Protocol):
    """The fields of an Alertmanager alert this module reads (api.alerts.Alert has them)."""

    @property
    def status(self) -> Literal["firing", "resolved"]: ...
    @property
    def labels(self) -> dict[str, str]: ...
    @property
    def annotations(self) -> dict[str, str]: ...
    @property
    def starts_at(self) -> datetime: ...
    @property
    def ends_at(self) -> datetime | None: ...
    @property
    def fingerprint(self) -> str: ...


Outcome = Literal["created", "deduplicated", "ignored"]


@dataclass(frozen=True)
class IngestResult:
    outcome: Outcome
    incident_id: str | None


def dedupe_key(fingerprint: str, starts_at: datetime) -> str:
    stamp = starts_at.astimezone(UTC).isoformat()
    return hashlib.sha256(f"{fingerprint}|{stamp}".encode()).hexdigest()


def _open_incident_in_window(
    session: Session, fingerprint: str, since: datetime
) -> Incident | None:
    return session.scalars(
        select(Incident)
        .where(
            Incident.fingerprint == fingerprint,
            Incident.status != "closed",
            Incident.last_seen_at >= since,
        )
        .order_by(Incident.last_seen_at.desc())
        .limit(1)
    ).first()


def _update(incident: Incident, alert: AlertLike, now: datetime) -> None:
    incident.last_seen_at = now
    incident.alert_count += 1
    incident.alert_status = alert.status
    if alert.status == "resolved":
        incident.resolved_at = alert.ends_at or now
    else:
        incident.resolved_at = None


def _new_incident(alert: AlertLike, now: datetime) -> Incident:
    return Incident(
        id=new_id("inc"),
        fingerprint=alert.fingerprint,
        alertname=alert.labels.get("alertname", "unknown"),
        service=alert.labels.get("service"),
        severity=alert.labels.get("severity"),
        status="open",
        alert_status=alert.status,
        labels=dict(alert.labels),
        annotations=dict(alert.annotations),
        started_at=alert.starts_at,
        first_seen_at=now,
        last_seen_at=now,
        resolved_at=None,
        alert_count=1,
    )


def _ingest_once(
    session: Session, alert: AlertLike, now: datetime, window: timedelta
) -> IngestResult:
    key = dedupe_key(alert.fingerprint, alert.starts_at)

    known = session.get(IncidentAlert, key)
    if known is not None:
        _update(known.incident, alert, now)
        return IngestResult("deduplicated", known.incident_id)

    incident = _open_incident_in_window(session, alert.fingerprint, now - window)
    if incident is not None:
        _update(incident, alert, now)
        outcome: Outcome = "deduplicated"
    elif alert.status == "firing":
        incident = _new_incident(alert, now)
        session.add(incident)
        outcome = "created"
    else:
        log.info("resolved alert %s matches no open incident, ignored", alert.fingerprint)
        return IngestResult("ignored", None)

    session.add(
        IncidentAlert(
            dedupe_key=key,
            incident_id=incident.id,
            fingerprint=alert.fingerprint,
            starts_at=alert.starts_at,
            received_at=now,
        )
    )
    return IngestResult(outcome, incident.id)


def ingest_alert(
    session: Session,
    alert: AlertLike,
    now: datetime,
    window: timedelta = timedelta(minutes=15),
) -> IngestResult:
    """Fold one alert into an incident and commit. Safe to call concurrently."""
    try:
        result = _ingest_once(session, alert, now, window)
        session.commit()
    except IntegrityError:
        # Another request stored the same episode between our read and our insert:
        # read again, it is now a known episode.
        session.rollback()
        result = _ingest_once(session, alert, now, window)
        session.commit()
    return result
