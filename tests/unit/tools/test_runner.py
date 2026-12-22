from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from opspilot.backends.base import BackendError, BackendTimeout
from opspilot.db.models import Incident, ToolCall
from opspilot.tools.base import ToolContext
from opspilot.tools.runner import ToolRunner
from tests.unit.tools.fakes import FakeBackend, series

T0 = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)


@pytest.fixture
def incident_id(session: Session) -> str:
    incident = Incident(
        id="inc_test",
        fingerprint="fp",
        alertname="ShopLiteHighErrorRate",
        alert_status="firing",
        labels={},
        annotations={},
        started_at=T0,
        first_seen_at=T0,
        last_seen_at=T0,
    )
    session.add(incident)
    session.commit()
    return incident.id


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend(metrics=[(('status=~"5.."',), series(13.0))])


@pytest.fixture
def runner(session: Session, incident_id: str, backend: FakeBackend) -> Iterator[ToolRunner]:
    with ToolRunner(ToolContext(backend), session, incident_id, timeout_s=0.5) as r:
        yield r


def _rows(session: Session) -> list[ToolCall]:
    return list(session.scalars(select(ToolCall).order_by(ToolCall.started_at)))


def test_a_call_is_recorded_with_its_payload(runner: ToolRunner, session: Session) -> None:
    result = runner.call("get_service_golden_signals", {"service": "orders", "window_min": 10})

    assert result.status == "ok"
    assert result.tool_call_id.startswith("tc_")
    assert result.payload["error_rate_pct"] == 13.0
    [row] = _rows(session)
    assert row.id == result.tool_call_id
    assert row.incident_id == "inc_test"
    assert row.name == "get_service_golden_signals"
    assert row.arguments == {"service": "orders", "window_min": 10}
    assert row.result == result.payload
    assert (row.status, row.error) == ("ok", None)
    assert row.duration_ms >= 0
    assert row.started_at.tzinfo is UTC


def test_every_call_of_an_incident_is_traced(
    runner: ToolRunner, session: Session, incident_id: str
) -> None:
    """Acceptance test of task 3.4."""
    calls: list[tuple[str, dict[str, Any]]] = [
        ("get_service_golden_signals", {"service": "orders"}),
        ("get_pod_resources", {"service": "orders"}),
        ("get_dependency_metrics", {"service": "orders", "target": "postgres"}),
        ("search_error_logs", {"service": "orders", "keyword": "timeout"}),
        ("get_k8s_events", {"service": "orders"}),
        ("get_recent_deploys", {}),
        ("search_runbooks", {"query": "orders error rate"}),
    ]
    ids = [runner.call(name, args).tool_call_id for name, args in calls]

    incident = session.get(Incident, incident_id)
    assert incident is not None
    session.refresh(incident)
    assert [c.id for c in incident.tool_calls] == ids
    assert [c.name for c in incident.tool_calls] == [name for name, _ in calls]
    assert all(c.status == "ok" for c in incident.tool_calls)


def test_invalid_arguments_go_back_to_the_model(runner: ToolRunner, session: Session) -> None:
    result = runner.call("get_service_golden_signals", {"service": "orders", "window_min": 999})

    assert result.status == "error"
    assert result.payload == {
        "error": "invalid arguments: window_min: Input should be less than or equal to 180"
    }
    assert _rows(session)[0].error == result.payload["error"]


def test_unknown_argument_is_refused(runner: ToolRunner) -> None:
    result = runner.call("get_service_golden_signals", {"service": "orders", "promql": "up"})

    assert result.status == "error"
    assert "promql: Extra inputs are not permitted" in result.payload["error"]


def test_unknown_service_is_an_error_payload(runner: ToolRunner) -> None:
    result = runner.call("get_pod_resources", {"service": "checkout"})

    assert result.status == "error"
    assert result.payload["error"].startswith("unknown service 'checkout'")


def test_unknown_tool(runner: ToolRunner, session: Session) -> None:
    result = runner.call("query_promql_raw", {"promql": "up"})

    assert result.status == "error"
    assert result.payload["error"].startswith("unknown tool 'query_promql_raw'; available:")
    assert _rows(session)[0].name == "query_promql_raw"


def test_slow_tool_times_out(runner: ToolRunner, backend: FakeBackend, session: Session) -> None:
    backend.delay_s = 2.0

    result = runner.call("get_k8s_events", {})

    assert result.status == "timeout"
    assert result.payload == {"error": "get_k8s_events timed out: no result within 0.5 s"}
    [row] = _rows(session)
    assert row.status == "timeout"
    assert row.duration_ms < 1500


def test_backend_timeout(runner: ToolRunner, backend: FakeBackend) -> None:
    backend.error = BackendTimeout("Prometheus did not answer within 10 s")

    result = runner.call("get_service_golden_signals", {"service": "orders"})

    assert result.status == "timeout"
    assert result.payload["error"] == (
        "get_service_golden_signals timed out: Prometheus did not answer within 10 s"
    )


def test_backend_error(runner: ToolRunner, backend: FakeBackend) -> None:
    backend.error = BackendError("Loki returned 400: parse error")

    result = runner.call("search_error_logs", {"service": "orders"})

    assert (result.status, result.payload) == (
        "error",
        {"error": "Loki returned 400: parse error"},
    )


def test_unexpected_exception_is_contained(runner: ToolRunner, backend: FakeBackend) -> None:
    backend.error = ZeroDivisionError("division by zero")

    result = runner.call("get_recent_deploys", {})

    assert result.status == "error"
    assert result.payload["error"] == (
        "get_recent_deploys failed: ZeroDivisionError: division by zero"
    )
