"""Every tool against the k3d cluster (task 3.3). Run with OPSPILOT_LIVE_TESTS=1."""

import os
from typing import Any

import pytest

from opspilot.backends.live import LiveBackend
from opspilot.config import Settings
from opspilot.tools.base import ToolContext
from opspilot.tools.registry import REGISTRY

pytestmark = pytest.mark.skipif(
    os.environ.get("OPSPILOT_LIVE_TESTS") != "1", reason="needs the k3d cluster"
)

CALLS: list[tuple[str, dict[str, Any]]] = [
    ("get_service_golden_signals", {"service": "orders"}),
    ("get_pod_resources", {"service": "inventory"}),
    ("get_dependency_metrics", {"service": "inventory", "target": "redis"}),
    ("search_error_logs", {"service": "orders", "window_min": 60}),
    ("get_k8s_events", {"window_min": 60}),
    ("get_recent_deploys", {"window_min": 1440}),
    ("search_runbooks", {"query": "redis latency"}),
]


@pytest.fixture(scope="module")
def ctx() -> ToolContext:
    return ToolContext(LiveBackend.from_settings(Settings(_env_file=None)))  # type: ignore[call-arg]


@pytest.mark.parametrize(("name", "arguments"), CALLS, ids=[name for name, _ in CALLS])
def test_tool_runs_on_the_cluster(ctx: ToolContext, name: str, arguments: dict[str, Any]) -> None:
    tool = REGISTRY[name]

    result = tool.run(ctx, tool.args.model_validate(arguments))

    assert "error" not in result


def test_background_load_shows_in_golden_signals(ctx: ToolContext) -> None:
    tool = REGISTRY["get_service_golden_signals"]

    result = tool.run(ctx, tool.args.model_validate({"service": "orders", "window_min": 5}))

    assert result["requests"] > 0
    assert result["p95_ms"] is not None
