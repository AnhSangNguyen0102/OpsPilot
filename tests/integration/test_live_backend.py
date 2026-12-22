"""LiveBackend against the k3d cluster (task 3.2).

Needs the cluster of deploy/k3d with ShopLite, the observability stack and the background
load of loadtest/ running. Run with: $env:OPSPILOT_LIVE_TESTS = "1"; uv run pytest tests/integration
"""

import json
import os
from datetime import timedelta

import pytest

from opspilot.backends.live import LiveBackend
from opspilot.config import Settings

pytestmark = pytest.mark.skipif(
    os.environ.get("OPSPILOT_LIVE_TESTS") != "1", reason="needs the k3d cluster"
)


@pytest.fixture(scope="module")
def backend() -> LiveBackend:
    return LiveBackend.from_settings(Settings(_env_file=None))  # type: ignore[call-arg]


def test_prometheus_has_shoplite_traffic(backend: LiveBackend) -> None:
    end = backend.now()
    series = backend.query_range(
        "sum by (service) (rate(http_requests_total[2m]))", end - timedelta(minutes=5), end, "30s"
    )

    services = {s.labels["service"] for s in series if s.points}
    assert {"orders", "inventory", "payments"} <= services


def test_loki_has_json_logs_of_orders(backend: LiveBackend) -> None:
    end = backend.now()
    lines = backend.query_logs(
        '{namespace="shoplite", app="orders"}', end - timedelta(minutes=10), end, limit=5
    )

    assert lines
    assert lines[0].labels["app"] == "orders"
    assert json.loads(lines[0].line)["service"] == "orders"


def test_kubernetes_events_and_deploy_history(backend: LiveBackend) -> None:
    since = backend.now() - timedelta(days=30)

    events = backend.k8s_events("shoplite", since)
    history = backend.deploy_history("shoplite", since)

    assert all(e.type == "Warning" for e in events)
    current = {d.deployment for d in history if d.current}
    assert {"orders", "inventory", "payments"} <= current
