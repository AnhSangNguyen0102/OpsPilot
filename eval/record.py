"""Record incidents from the k3d cluster into snapshots (tasks 5.1 and 5.3).

    uv run python -m eval.record --split dev        # every label without a snapshot yet
    uv run python -m eval.record orders-errors-50   # one label
    uv run python -m eval.record --show orders-errors-50

One case: reset, new pods, wait until healthy, 14 quiet minutes, inject the fault, wait for
Alertmanager to report an alert, copy the telemetry, reset. Only data from the healthy point
on is copied, so nothing of the previous case leaks into this one (ADR 0004).
"""

import argparse
import logging
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from kubernetes import client as k8s

from eval.dataset import Label, load_labels, snapshot_path
from faults.catalog import load_catalog
from faults.cli import SERVICE_PORT, TOXIPROXY_PORT, Injector
from faults.k8s import K8sFaults
from faults.toxiproxy import Toxiproxy
from opspilot.backends.base import DeployEvent, K8sEvent
from opspilot.backends.live import LiveBackend
from opspilot.backends.snapshot import SnapshotAlert, SnapshotBackend, SnapshotMeta, write_snapshot
from opspilot.config import get_settings
from opspilot.kube import load_api_client, service_client

log = logging.getLogger("record")

NAMESPACE = "shoplite"
ALERTMANAGER = ("observability", "kps-kube-prometheus-stack-alertmanager", 9093)
APP_SERVICES = ("orders", "inventory", "payments", "payment-mock")

# The tools compare the last 15 minutes with the hour before them. An alert comes 2-5 minutes
# after the fault, so 14 quiet minutes leave at least one minute of baseline.
WARM_UP = timedelta(minutes=14)
ALERT_TIMEOUT = timedelta(minutes=9)
# Scrapes (15 s) and log shipping need a moment to bring in what happened before the alert.
SETTLE_S = 25
# Log lines per case; more would only repeat the same patterns.
MAX_LOG_LINES = 4000

METRICS = (
    "http_.*|dependency_.*|process_.*|up"
    "|container_(memory_working_set_bytes|memory_rss|cpu_usage_seconds_total"
    "|cpu_cfs_periods_total|cpu_cfs_throttled_periods_total)"
    "|kube_(pod|deployment|replicaset)_.*"
)
LOG_LEVELS = '"level": ?"(warning|error|critical)"'


class CaseFailed(RuntimeError):
    """This case gave no usable snapshot; the next one may."""


def keep_deploys(deploys: list[DeployEvent], recorded_from: datetime) -> list[DeployEvent]:
    """Hide the rollouts of earlier cases and of the reset between them.

    The current revision must stay: it carries image and replica count. If it was rolled out
    before the recording it becomes a day old, without a predecessor.
    """
    kept = []
    for d in deploys:
        if d.ts >= recorded_from:
            kept.append(d)
        elif d.current:
            kept.append(
                d.model_copy(
                    update={
                        "ts": recorded_from - timedelta(days=1),
                        "previous_revision": None,
                        "previous_image": None,
                        "previous_env": None,
                        "previous_memory_limit": None,
                    }
                )
            )
    return kept


def keep_events(
    events: list[K8sEvent], recorded_from: datetime, alert_at: datetime
) -> list[K8sEvent]:
    """Events of this case. The cluster is read a few seconds after the alert; a condition
    that holds then is dated at the alert."""
    return [
        e.model_copy(update={"ts": min(e.ts, alert_at)}) for e in events if e.ts >= recorded_from
    ]


class Recorder:
    def __init__(self) -> None:
        api = load_api_client()
        self._core = k8s.CoreV1Api(api)
        self._k8s = K8sFaults(api, NAMESPACE)
        self._injector = Injector(
            service=lambda name: service_client(api, NAMESPACE, name, SERVICE_PORT),
            toxiproxy=Toxiproxy(client=service_client(api, NAMESPACE, "toxiproxy", TOXIPROXY_PORT)),
            k8s=self._k8s,
        )
        self._alertmanager = service_client(api, *ALERTMANAGER)
        self._backend = LiveBackend.from_settings(get_settings())

    # --- cluster state ------------------------------------------------------------------

    def _firing(self) -> list[SnapshotAlert]:
        resp = self._alertmanager.get("/api/v2/alerts", params={"active": "true"})
        resp.raise_for_status()
        alerts = [
            SnapshotAlert(
                labels=a["labels"],
                annotations=a["annotations"],
                starts_at=a["startsAt"],
                fingerprint=a["fingerprint"],
            )
            for a in resp.json()
            if a["labels"].get("opspilot") == "true"
        ]
        return sorted(alerts, key=lambda a: (a.starts_at, a.labels.get("alertname", "")))

    def _pending(self) -> int:
        """Alerts pending or firing in Prometheus, which knows before Alertmanager."""
        now = self._backend.now()
        found = self._backend.query_range('ALERTS{opspilot="true"}', now, now)
        return len(found)

    def _replace_pods(self) -> None:
        """New pods: no leaked memory, no restart count, no lastState of an earlier case."""
        for name in APP_SERVICES:
            self._core.delete_collection_namespaced_pod(NAMESPACE, label_selector=f"app={name}")
        time.sleep(5)
        self._k8s.wait_ready(list(APP_SERVICES))

    def _wait_healthy(self, timeout_s: float = 600) -> None:
        deadline = time.monotonic() + timeout_s
        while True:
            now = self._backend.now()
            errors = self._backend.query_range(
                'sum(rate(http_requests_total{status=~"5.."}[1m])) or vector(0)', now, now
            )
            traffic = self._backend.query_range(
                'sum(rate(http_requests_total{service="orders"}[1m]))', now, now
            )
            clean = bool(errors and errors[0].points and errors[0].points[-1][1] == 0)
            busy = bool(traffic and traffic[0].points and traffic[0].points[-1][1] > 1)
            if clean and busy and not self._firing() and not self._pending():
                return
            if time.monotonic() > deadline:
                raise CaseFailed("the cluster did not become healthy")
            time.sleep(10)

    def _wait_alert(self, injected_at: datetime) -> list[SnapshotAlert]:
        deadline = time.monotonic() + ALERT_TIMEOUT.total_seconds()
        while time.monotonic() < deadline:
            firing = [a for a in self._firing() if a.starts_at > injected_at]
            if firing:
                return firing
            time.sleep(5)
        raise CaseFailed(f"no alert within {ALERT_TIMEOUT}")

    # --- one case -----------------------------------------------------------------------

    def reset(self) -> None:
        self._injector.reset(wait=True)

    def record(self, label: Label, warm_up: timedelta = WARM_UP) -> Path:
        scenario = load_catalog().get(label.scenario)
        if scenario is None:
            raise CaseFailed(f"unknown scenario {label.scenario}")
        self.reset()
        self._replace_pods()
        self._wait_healthy()
        recorded_from = datetime.now(UTC)
        log.info("%s: healthy, waiting %s", label.incident_id, warm_up)
        time.sleep(warm_up.total_seconds())
        if self._firing() or self._pending():
            raise CaseFailed("an alert was active before the fault")

        injected_at = datetime.now(UTC)
        log.info("%s: %s", label.incident_id, self._injector.inject(scenario))
        if scenario.clear_after_s is not None:
            time.sleep(scenario.clear_after_s)
            self.reset()
            log.info("%s: fault cleared", label.incident_id)
        alerts = self._wait_alert(injected_at)
        alert = alerts[0]
        log.info(
            "%s: %s on %s after %.0f s",
            label.incident_id,
            alert.labels.get("alertname"),
            alert.labels.get("service"),
            (alert.starts_at - injected_at).total_seconds(),
        )
        # The Kubernetes API has no history: read it now, the rest after it has arrived.
        events = self._backend.k8s_events(NAMESPACE, recorded_from)
        deploys = self._backend.deploy_history(NAMESPACE, recorded_from)
        time.sleep(SETTLE_S)

        path = snapshot_path(label.incident_id)
        write_snapshot(
            path,
            SnapshotMeta(
                incident_id=label.incident_id,
                namespace=NAMESPACE,
                recorded_from=recorded_from,
                alert_at=alert.starts_at,
                alert=alert,
                firing=alerts,
            ),
            series=self._backend.raw_samples(
                f'{{__name__=~"{METRICS}",namespace="{NAMESPACE}"}}', recorded_from, alert.starts_at
            ),
            logs=self._backend.query_logs(
                f'{{namespace="{NAMESPACE}"}} |~ `{LOG_LEVELS}`',
                recorded_from,
                alert.starts_at,
                MAX_LOG_LINES,
            ),
            events=keep_events(events, recorded_from, alert.starts_at),
            deploys=keep_deploys(deploys, recorded_from),
        )
        return path


def show(path: Path) -> None:
    backend = SnapshotBackend(path)
    meta = backend.meta
    samples = sum(len(s.ts) for s in backend.series)
    print(f"{path.name}: {path.stat().st_size / 1e6:.1f} MB, format {meta.format_version}")
    print(f"data      {meta.recorded_from:%Y-%m-%d %H:%M:%S} to {meta.alert_at:%H:%M:%S} UTC")
    print(f"alert     {meta.alert.labels.get('alertname')} on {meta.alert.labels.get('service')}")
    print(f"firing    {len(meta.firing)}")
    print(f"metrics   {len(backend.series)} series, {samples} samples")
    levels = Counter(line.labels.get("app", "?") for line in backend.logs)
    print(f"logs      {len(backend.logs)} lines {dict(levels)}")
    print(f"events    {len(backend.events)} {dict(Counter(e.reason for e in backend.events))}")
    print(f"deploys   {len(backend.deploys)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Record incidents into eval/snapshots.")
    parser.add_argument("incident_id", nargs="*", help="labels to record")
    parser.add_argument("--split", choices=["dev", "test"])
    parser.add_argument("--force", action="store_true", help="record again if a snapshot exists")
    parser.add_argument("--show", action="store_true", help="describe snapshots, record nothing")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    labels = load_labels(split=args.split)
    if args.incident_id:
        unknown = set(args.incident_id) - {label.incident_id for label in labels}
        if unknown:
            sys.exit(f"no label for {', '.join(sorted(unknown))}")
        labels = [label for label in labels if label.incident_id in args.incident_id]
    if args.show:
        for label in labels:
            if snapshot_path(label.incident_id).exists():
                show(snapshot_path(label.incident_id))
        return

    recorder = Recorder()
    failed = []
    try:
        for label in labels:
            if snapshot_path(label.incident_id).exists() and not args.force:
                continue
            try:
                path = recorder.record(label)
                log.info("%s: saved, %.1f MB", label.incident_id, path.stat().st_size / 1e6)
            except (CaseFailed, RuntimeError, httpx.HTTPError) as exc:
                log.error("%s: FAILED: %s", label.incident_id, exc)
                failed.append(label.incident_id)
    finally:
        recorder.reset()
    if failed:
        sys.exit(f"no snapshot for: {', '.join(failed)}")


if __name__ == "__main__":
    main()
