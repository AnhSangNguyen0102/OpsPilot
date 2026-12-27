"""Builds small snapshots of an imaginary incident."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from opspilot.backends.base import DeployEvent, K8sEvent, LogLine, Series
from opspilot.backends.promql import NAME
from opspilot.backends.snapshot import SnapshotAlert, SnapshotMeta, write_snapshot

ALERT_AT = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
START = ALERT_AT - timedelta(minutes=20)


def counter(name: str, before: float, after: float, since_min: int = 3, **labels: str) -> Series:
    """Scraped every 15 s; grows by `before` per scrape, by `after` in the last minutes."""
    points, value = [], 0.0
    for i in range(81):
        ts = START + timedelta(seconds=15 * i)
        points.append((ts, value))
        value += after if ts >= ALERT_AT - timedelta(minutes=since_min) else before
    return Series(labels={NAME: name, "namespace": "shoplite", **labels}, points=points)


def requests(service: str, errors_after: float = 0.0, slow_after: bool = False) -> list[Series]:
    def bucket(le: str, after: float) -> Series:
        return counter("http_request_duration_seconds_bucket", 10, after, service=service, le=le)

    return [
        counter("http_requests_total", 10, 10 - errors_after, service=service, status="200"),
        counter("http_requests_total", 0, errors_after, service=service, status="500"),
        bucket("0.1", 0 if slow_after else 10),
        bucket("2.5", 10),
        bucket("+Inf", 10),
    ]


def deploy(service: str, **changes: object) -> DeployEvent:
    values: dict[str, object] = {
        "ts": ALERT_AT - timedelta(days=1),
        "deployment": service,
        "revision": 1,
        "image": "shoplite:v1",
        "env": {},
        "memory_limit": "192Mi",
        "previous_revision": None,
        "previous_image": None,
        "previous_env": None,
        "previous_memory_limit": None,
        "replicas": 1,
        "desired_replicas": 1,
        "current": True,
    }
    return DeployEvent.model_validate(values | changes)


def write(
    path: Path,
    series: list[Series],
    logs: list[LogLine] | None = None,
    events: list[K8sEvent] | None = None,
    deploys: list[DeployEvent] | None = None,
) -> Path:
    alert = SnapshotAlert(
        labels={"alertname": "ShopLiteHighErrorRate", "service": "orders", "severity": "critical"},
        annotations={"summary": "orders fails"},
        starts_at=ALERT_AT,
        fingerprint="fp",
    )
    write_snapshot(
        path,
        SnapshotMeta(
            incident_id=path.stem,
            namespace="shoplite",
            recorded_from=START,
            alert_at=ALERT_AT,
            alert=alert,
            firing=[alert],
        ),
        series,
        logs or [],
        events or [],
        deploys if deploys is not None else [deploy(s) for s in ("orders", "inventory")],
    )
    return path
