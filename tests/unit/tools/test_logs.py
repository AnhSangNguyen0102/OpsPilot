import json
from datetime import timedelta
from typing import Any

from opspilot.backends.base import LogLine
from opspilot.tools.base import ToolContext
from opspilot.tools.logs import ErrorLogArgs, logql, mask, pattern_of, search_error_logs
from tests.unit.tools.fakes import NOW, FakeBackend


def _line(minutes_ago: int, pod: str = "orders-1", **record: Any) -> LogLine:
    return LogLine(
        ts=NOW - timedelta(minutes=minutes_ago),
        labels={"app": "orders", "pod": pod},
        line=json.dumps(record),
    )


def test_logql_selects_error_lines_of_the_service() -> None:
    assert logql("shoplite", "orders", "") == (
        '{namespace="shoplite", app="orders"} | json | level=~"error|critical"'
    )


def test_logql_keyword_is_a_case_insensitive_literal() -> None:
    assert logql("shoplite", "orders", "QueuePool (x`)") == (
        '{namespace="shoplite", app="orders"} |~ `(?i)QueuePool\\ \\(x\\)`'
        ' | json | level=~"error|critical"'
    )


def test_pattern_of_an_access_line() -> None:
    record = {"event": "request", "method": "POST", "route": "/orders", "status": 500}

    assert pattern_of(record) == "POST /orders -> 500"


def test_pattern_of_an_exception_masks_numbers() -> None:
    record = {
        "event": "unhandled exception",
        "exception": [
            {
                "exc_type": "TimeoutError",
                "exc_value": "QueuePool limit of size 2 overflow 0 reached, timeout 30.00",
            }
        ],
    }

    assert pattern_of(record) == (
        "unhandled exception error=TimeoutError: QueuePool limit of size <n> overflow <n> "
        "reached, timeout <n>"
    )


def test_mask_hides_ids_and_addresses() -> None:
    assert mask("dial tcp 10.43.110.199:5432 req 1934abca3b13491fbfc6d35f644502ad") == (
        "dial tcp <ip> req <hex>"
    )


def test_search_groups_lines_into_patterns() -> None:
    backend = FakeBackend(
        logs=[
            _line(1, event="request", method="POST", route="/orders", status=502, request_id="r3"),
            _line(
                1,
                event="downstream unreachable",
                target="inventory",
                path="/reservations",
                error="ConnectError('All connection attempts failed')",
                request_id="r3",
            ),
            _line(
                2,
                pod="orders-2",
                event="request",
                method="POST",
                route="/orders",
                status=502,
                request_id="r2",
            ),
            _line(3, event="request", method="POST", route="/orders", status=502, request_id="r1"),
        ]
    )

    result = search_error_logs(ToolContext(backend), ErrorLogArgs(service="orders"))

    assert result["error_lines"] == 4
    assert result["distinct_patterns"] == 2
    first, second = result["patterns"]
    assert first == {
        "pattern": "POST /orders -> 502",
        "count": 3,
        "last_ts": (NOW - timedelta(minutes=1)).isoformat(),
        "pod": "orders-1",
        "request_id": "r3",
    }
    assert second["pattern"] == (
        "downstream unreachable target=inventory path=/reservations "
        "error=ConnectError('All connection attempts failed')"
    )
    assert "note" not in result


def test_search_keeps_the_most_frequent_patterns() -> None:
    backend = FakeBackend(
        logs=[_line(1, event=f"error {letter}") for letter in "aab"]
        + [_line(2, event="plain text, not json")]
    )

    result = search_error_logs(ToolContext(backend), ErrorLogArgs(service="orders", limit=1))

    assert [(p["pattern"], p["count"]) for p in result["patterns"]] == [("error a", 2)]
    assert result["distinct_patterns"] == 3


def test_non_json_lines_are_kept_as_text() -> None:
    backend = FakeBackend(
        logs=[LogLine(ts=NOW, labels={}, line="Traceback (most recent call last):")]
    )

    result = search_error_logs(ToolContext(backend), ErrorLogArgs(service="orders"))

    assert result["patterns"][0]["pattern"] == "Traceback (most recent call last):"


def test_no_error_lines() -> None:
    result = search_error_logs(ToolContext(FakeBackend()), ErrorLogArgs(service="payments"))

    assert (result["error_lines"], result["patterns"]) == (0, [])
    assert result["note"] == "no error lines for this service in the window"
