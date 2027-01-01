import pytest

from opspilot.tools.base import ToolContext, ToolInputError
from opspilot.tools.metrics import (
    DependencyArgs,
    GoldenSignalsArgs,
    PodResourcesArgs,
    _state_now,
    get_dependency_metrics,
    get_pod_resources,
    get_service_golden_signals,
)
from tests.unit.tools.fakes import FakeBackend, series

MIB = 1024 * 1024


def test_golden_signals_of_a_failing_service() -> None:
    backend = FakeBackend(
        metrics=[
            (('status=~"5.."', "[2m]"), series(48.0)),
            (('status=~"5.."',), series(13.456)),
            (("bucket", "[60m]"), series(105.0)),
            (("bucket", "[2m]"), series(300.0, 2400.0, 1900.0)),
            (("bucket",), series(1530.0)),
            (("increase(http_requests_total",), series(4321.4)),
            (("rate(http_requests_total",), series(4.0, 6.0, 5.0)),
        ]
    )

    result = get_service_golden_signals(ToolContext(backend), GoldenSignalsArgs(service="orders"))

    assert result == {
        "service": "orders",
        "window_min": 15,
        "state_now": "failing and slow",
        "requests": 4321,
        "rps_avg": 5.0,
        "rps_peak": 6.0,
        "error_rate_pct": 13.46,
        "rps_now": 5.0,
        "error_rate_now_pct": 48.0,
        "p95_now_ms": 1900.0,
        "p95_ms": 1530.0,
        "p95_peak_ms": 2400.0,
        "baseline_p95_ms": 105.0,
    }
    assert all('service="orders"' in q for q in backend.queries)


def test_golden_signals_without_data_say_so() -> None:
    result = get_service_golden_signals(
        ToolContext(FakeBackend()), GoldenSignalsArgs(service="payments", window_min=5)
    )

    assert result["requests"] == 0
    assert result["state_now"] == "no traffic"
    assert result["rps_avg"] is None
    assert result["p95_ms"] is None
    assert result["note"] == "no requests recorded for this service in the window"


def test_unknown_service_lists_the_valid_ones() -> None:
    with pytest.raises(ToolInputError, match="unknown service 'checkout'; valid services: orders"):
        get_service_golden_signals(
            ToolContext(FakeBackend()), GoldenSignalsArgs(service="checkout")
        )


def test_pod_resources_of_an_oom_killed_container() -> None:
    backend = FakeBackend(
        metrics=[
            (("container_memory_working_set_bytes",), series(30 * MIB, 47.5 * MIB, 12 * MIB)),
            (('resource="memory"',), series(48 * MIB)),
            (("container_cpu_usage_seconds_total",), series(0.02, 0.04)),
            (('resource="cpu"',), series(0.5)),
            (("increase(kube_pod_container_status_restarts_total",), series(2.97)),
            (("kube_pod_container_status_restarts_total",), series(5.0)),
            (('reason="OOMKilled"',), series(1.0)),
            (("kube_pod_container_status_ready",), series(0.0)),
        ]
    )

    result = get_pod_resources(ToolContext(backend), PodResourcesArgs(service="inventory"))

    assert result == {
        "service": "inventory",
        "window_min": 15,
        "mem_used_mib": 12.0,
        "mem_peak_mib": 47.5,
        "mem_limit_mib": 48.0,
        "mem_pct": 98.96,
        "cpu_avg_millicores": 30.0,
        "cpu_pct": 6.0,
        "restarts": 3,
        "restart_count": 5,
        "oom_killed": True,
        "ready_containers": 0,
    }
    assert all('namespace="shoplite",container="inventory"' in q for q in backend.queries)


def test_pod_resources_without_data() -> None:
    result = get_pod_resources(ToolContext(FakeBackend()), PodResourcesArgs(service="orders"))

    assert result["mem_used_mib"] is None
    assert result["mem_pct"] is None
    assert result["cpu_pct"] is None
    assert (result["restarts"], result["oom_killed"]) == (0, False)


def test_dependency_metrics_of_a_slow_redis() -> None:
    backend = FakeBackend(
        metrics=[
            (('outcome="timeout"',), series(12.2)),
            (('outcome="pool_timeout"',), series(0.0)),
            (('outcome!="ok"', "[2m]"), series(0.0)),
            (('outcome!="ok"',), series(2.5)),
            (("bucket", "[60m]"), series(1.2)),
            (("bucket", "[2m]"), series(1010.0, 1020.0)),
            (("bucket",), series(1005.0)),
            (("increase(dependency_requests_total",), series(480.0)),
            (("rate(dependency_requests_total",), series(0.5, 0.6)),
        ]
    )

    result = get_dependency_metrics(
        ToolContext(backend), DependencyArgs(service="inventory", target="redis")
    )

    assert result == {
        "service": "inventory",
        "target": "redis",
        "window_min": 15,
        "state_now": "slow",
        "calls": 480,
        "call_rate": 0.55,
        "error_pct": 2.5,
        "error_now_pct": 0.0,
        "p95_now_ms": 1020.0,
        "p95_ms": 1005.0,
        "p95_peak_ms": 1020.0,
        "baseline_p95_ms": 1.2,
        "timeout_count": 12,
        "pool_exhausted_count": 0,
    }
    assert all('service="inventory",target="redis"' in q for q in backend.queries)


def test_dependency_must_belong_to_the_service() -> None:
    with pytest.raises(ToolInputError, match="orders has no dependency 'redis'; its dependencies"):
        get_dependency_metrics(
            ToolContext(FakeBackend()), DependencyArgs(service="orders", target="redis")
        )


def test_dependency_without_calls_says_so() -> None:
    result = get_dependency_metrics(
        ToolContext(FakeBackend()), DependencyArgs(service="orders", target="postgres")
    )

    assert result["calls"] == 0
    assert "note" in result


@pytest.mark.parametrize(
    ("p95", "baseline", "errors", "expected"),
    [
        (9737.0, 48.0, 0.0, "slow"),
        (48.0, 58.0, 0.0, "normal"),  # a blip that is over
        (90.0, 5.0, 0.4, "normal"),
        (20.0, 20.0, 30.0, "failing"),
        (500.0, None, 5.0, "failing and slow"),
        (None, 20.0, None, "no traffic"),
    ],
)
def test_the_state_of_the_last_minutes(
    p95: float | None, baseline: float | None, errors: float | None, expected: str
) -> None:
    assert _state_now(p95, baseline, errors) == expected
