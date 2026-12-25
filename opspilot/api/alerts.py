"""Alertmanager webhook receiver.

Each alert of a delivery is folded into an incident (opspilot.incidents, task 3.1); a new
incident is handed to the investigation queue. The answer is 202 straight away.
Payload format: https://prometheus.io/docs/alerting/latest/configuration/#webhook_config
"""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from opspilot.config import Settings, get_settings
from opspilot.db.session import get_session
from opspilot.incidents import ingest_alert
from opspilot.queue import InvestigationQueue, get_queue

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/alerts")


class Alert(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    status: Literal["firing", "resolved"]
    labels: dict[str, str]
    annotations: dict[str, str] = Field(default_factory=dict)
    starts_at: datetime = Field(alias="startsAt")
    # Alertmanager sends 0001-01-01T00:00:00Z while an alert is still firing.
    ends_at: datetime | None = Field(default=None, alias="endsAt")
    generator_url: str = Field(default="", alias="generatorURL")
    fingerprint: str


class AlertmanagerPayload(BaseModel):
    """Body of one Alertmanager webhook call: one group of alerts."""

    model_config = ConfigDict(populate_by_name=True)

    version: str
    group_key: str = Field(alias="groupKey")
    truncated_alerts: int = Field(default=0, alias="truncatedAlerts")
    status: Literal["firing", "resolved"]
    receiver: str
    group_labels: dict[str, str] = Field(alias="groupLabels")
    common_labels: dict[str, str] = Field(alias="commonLabels")
    common_annotations: dict[str, str] = Field(default_factory=dict, alias="commonAnnotations")
    external_url: str = Field(default="", alias="externalURL")
    alerts: list[Alert]


class WebhookAck(BaseModel):
    received: int
    created: list[str] = Field(description="Incidents opened by this delivery.")
    deduplicated: list[str] = Field(description="Existing incidents the alerts were folded into.")


def _capture(directory: Path, raw: str, payload: AlertmanagerPayload) -> Path:
    """Write the payload (Alertmanager field names), one file per call, for test fixtures."""
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    name = payload.common_labels.get("alertname", "group")
    path = directory / f"{stamp}-{name}-{payload.status}.json"
    path.write_text(raw, encoding="utf-8")
    return path


@router.post("/webhook", status_code=status.HTTP_202_ACCEPTED)
def receive_alerts(
    payload: AlertmanagerPayload,
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[Session, Depends(get_session)],
    queue: Annotated[InvestigationQueue, Depends(get_queue)],
) -> WebhookAck:
    if settings.ALERT_CAPTURE_DIR is not None:
        raw = payload.model_dump_json(by_alias=True, indent=2)
        _capture(settings.ALERT_CAPTURE_DIR, raw, payload)

    now = datetime.now(UTC)
    window = timedelta(minutes=settings.DEDUPE_WINDOW_MIN)
    ack = WebhookAck(received=len(payload.alerts), created=[], deduplicated=[])
    for alert in payload.alerts:
        result = ingest_alert(session, alert, now, window)
        log.info(
            "alert %s %s service=%s fingerprint=%s -> %s %s",
            alert.labels.get("alertname"),
            alert.status,
            alert.labels.get("service"),
            alert.fingerprint,
            result.outcome,
            result.incident_id,
        )
        if result.incident_id is None:
            continue
        if result.outcome == "created":
            ack.created.append(result.incident_id)
            queue.enqueue(result.incident_id)
        else:
            ack.deduplicated.append(result.incident_id)
    return ack
