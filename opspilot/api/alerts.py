"""Alertmanager webhook receiver.

Task 2.5 needs only to receive and keep sample payloads. Deduplication and the job queue
(plan section 3.1, step 1) build on this endpoint in week 3.
Payload format: https://prometheus.io/docs/alerting/latest/configuration/#webhook_config
"""

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field

from opspilot.config import Settings, get_settings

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
) -> WebhookAck:
    for alert in payload.alerts:
        log.info(
            "alert %s %s service=%s fingerprint=%s",
            alert.labels.get("alertname"),
            alert.status,
            alert.labels.get("service"),
            alert.fingerprint,
        )
    if settings.ALERT_CAPTURE_DIR is not None:
        raw = payload.model_dump_json(by_alias=True, indent=2)
        _capture(settings.ALERT_CAPTURE_DIR, raw, payload)
    return WebhookAck(received=len(payload.alerts))
