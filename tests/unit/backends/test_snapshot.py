import json
import socket
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session

from opspilot.agent.investigate import investigate
from opspilot.backends.base import BackendError, LogLine
from opspilot.backends.snapshot import SnapshotBackend
from opspilot.config import Settings
from opspilot.tools.base import ToolContext
from opspilot.tools.logs import ErrorLogArgs, search_error_logs
from tests.unit.agent.fakes import ScriptedModel, answer, client, draft, tool_turn
from tests.unit.eval.factory import ALERT_AT, START, deploy, requests, write


def _line(minutes_before: int, level: str = "error", event: str = "boom") -> LogLine:
    return LogLine(
        ts=ALERT_AT - timedelta(minutes=minutes_before),
        labels={"namespace": "shoplite", "app": "orders"},
        line=json.dumps({"level": level, "event": event}),
    )


@pytest.fixture
def backend(tmp_path: Path) -> SnapshotBackend:
    logs = [_line(1), _line(2, "warning"), _line(3, event="other"), _line(9)]
    old = deploy("orders", ts=ALERT_AT - timedelta(hours=3), current=False)
    return SnapshotBackend(
        write(
            tmp_path / "case.sqlite",
            requests("orders", errors_after=5),
            logs=logs,
            deploys=[deploy("orders", revision=2), old],
        )
    )


def test_the_clock_is_frozen_at_the_alert(backend: SnapshotBackend) -> None:
    assert backend.now() == ALERT_AT
    later = backend.query_range("http_requests_total", START, ALERT_AT + timedelta(hours=1))
    assert max(ts for s in later for ts, _ in s.points) == ALERT_AT


def test_queries_nobody_asked_while_recording(backend: SnapshotBackend) -> None:
    [errors] = backend.query_range(
        'sum(increase(http_requests_total{status="500"}[2m]))', ALERT_AT, ALERT_AT
    )

    assert errors.points[0][1] == pytest.approx(40.0)
    with pytest.raises(BackendError, match="not supported"):
        backend.query_range("deriv(http_requests_total[5m])", START, ALERT_AT)


def test_log_queries(backend: SnapshotBackend) -> None:
    def search(query: str, limit: int = 100) -> list[Any]:
        found = backend.query_logs(query, ALERT_AT - timedelta(minutes=5), ALERT_AT, limit)
        return [(ALERT_AT - line.ts).seconds // 60 for line in found]

    errors = '{namespace="shoplite", app="orders"} | json | level=~"error|critical"'
    assert search(errors) == [1, 3]
    assert search(errors, limit=1) == [1]
    assert search('{app="orders"} |~ `(?i)BOOM`') == [1, 2]
    assert search('{app="payments"}') == []
    with pytest.raises(BackendError, match="LogQL"):
        search('{app="orders"} | logfmt')


def test_the_log_tool_works_on_a_snapshot(backend: SnapshotBackend) -> None:
    result = search_error_logs(ToolContext(backend), ErrorLogArgs(service="orders"))

    assert sum(p["count"] for p in result["patterns"]) == 3


def test_deploy_history_keeps_the_current_revision(backend: SnapshotBackend) -> None:
    recent = backend.deploy_history("shoplite", ALERT_AT - timedelta(minutes=30))
    assert [d.revision for d in recent] == [2]
    assert backend.deploy_history("default", START) == []


def test_an_investigation_opens_no_connection(
    backend: SnapshotBackend, session: Session, incident_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("replay must not use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    model = ScriptedModel(
        tool_turn(name="get_service_golden_signals"),
        tool_turn(name="search_error_logs"),
        tool_turn(name="get_pod_resources"),
        answer(draft()),
    )

    record = investigate(
        session,
        client(model),
        ToolContext(backend),
        Settings(_env_file=None),  # type: ignore[call-arg]
        incident_id,
    )

    assert (record.error, record.tool_call_count) == (None, 3)
    results = [r.payload["result"] for m in model.requests[-1].messages for r in m.results]
    assert all("error" not in r for r in results)
