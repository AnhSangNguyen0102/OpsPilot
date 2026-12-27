"""A snapshot must answer like the cluster it was taken from (ADR 0004).

Copies the last 80 minutes into a snapshot, then runs every tool on both backends with the
clock at the same instant. OPSPILOT_LIVE_TESTS=1, with the k3d cluster running.
"""

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from eval.record import LOG_LEVELS, MAX_LOG_LINES, METRICS
from opspilot.backends.live import LiveBackend
from opspilot.backends.snapshot import SnapshotAlert, SnapshotBackend, SnapshotMeta, write_snapshot
from opspilot.config import Settings
from opspilot.tools.base import ToolContext
from opspilot.tools.registry import REGISTRY

pytestmark = pytest.mark.skipif(
    os.environ.get("OPSPILOT_LIVE_TESTS") != "1", reason="needs the k3d cluster"
)

SERVICES = ("orders", "inventory", "payments")
CALLS: list[tuple[str, dict[str, Any]]] = [
    *(
        (tool, {"service": s, "window_min": w})
        for tool in ("get_service_golden_signals", "get_pod_resources", "search_error_logs")
        for s in SERVICES
        for w in (5, 15)
    ),
    *(
        ("get_dependency_metrics", {"service": s, "target": t})
        for s, t in [
            ("orders", "postgres"),
            ("orders", "payments"),
            ("orders", "inventory"),
            ("inventory", "redis"),
            ("inventory", "postgres"),
            ("payments", "payment-provider"),
        ]
    ),
]


class FrozenLive(LiveBackend):
    at: datetime

    def now(self) -> datetime:
        return self.at


@pytest.fixture(scope="module")
def backends(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[LiveBackend, SnapshotBackend]]:
    live = FrozenLive.from_settings(Settings(_env_file=None))  # type: ignore[call-arg]
    assert isinstance(live, FrozenLive)
    # A minute ago: everything up to then has been scraped and shipped.
    live.at = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=1)
    start = live.at - timedelta(minutes=80)
    path = tmp_path_factory.mktemp("snapshot") / "live.sqlite"
    alert = SnapshotAlert(labels={}, annotations={}, starts_at=live.at, fingerprint="none")
    write_snapshot(
        path,
        SnapshotMeta(
            incident_id="live",
            namespace="shoplite",
            recorded_from=start,
            alert_at=live.at,
            alert=alert,
        ),
        live.raw_samples(f'{{__name__=~"{METRICS}",namespace="shoplite"}}', start, live.at),
        live.query_logs(
            f'{{namespace="shoplite"}} |~ `{LOG_LEVELS}`', start, live.at, MAX_LOG_LINES
        ),
        [],
        [],
    )
    yield live, SnapshotBackend(path)


def _differences(live: Any, replayed: Any, where: str = "") -> list[str]:
    if isinstance(live, dict) and isinstance(replayed, dict):
        return [
            d
            for k in live.keys() | replayed.keys()
            for d in _differences(live.get(k), replayed.get(k), f"{where}.{k}")
        ]
    if isinstance(live, float) and isinstance(replayed, float):
        # Two decimals are left after rounding in the tools.
        same = abs(live - replayed) <= max(0.011, 0.001 * abs(live))
        return [] if same else [f"{where}: {live} != {replayed}"]
    return [] if live == replayed else [f"{where}: {live} != {replayed}"]


@pytest.mark.parametrize(("name", "arguments"), CALLS, ids=str)
def test_tools_answer_the_same(
    backends: tuple[LiveBackend, SnapshotBackend], name: str, arguments: dict[str, Any]
) -> None:
    tool = REGISTRY[name]
    args = tool.args.model_validate(arguments)

    live, replayed = (tool.run(ToolContext(b), args) for b in backends)

    assert _differences(live, replayed) == []
