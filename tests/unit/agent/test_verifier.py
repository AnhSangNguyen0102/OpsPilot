"""Task 4.3. The four acceptance cases come first."""

from typing import Any

import pytest

from opspilot.agent.schema import EvidenceItem, Hypothesis, IncidentReport
from opspilot.agent.verifier import EvidenceCheck, RecordedCall, check_evidence, verify_report

SIGNALS = {
    "service": "orders",
    "window_min": 15,
    "requests": 4210,
    "rps_avg": 4.68,
    "error_rate_pct": 15.0,
    "p95_ms": 4096.25,
    "baseline_p95_ms": None,
}
RESOURCES = {"mem_used_mib": 512.0, "restarts": 3, "oom_killed": True, "cpu_avg_millicores": 250.0}
EVENTS = {
    "total": 2,
    "events": [
        {"reason": "OOMKilled", "count": 3, "message": "container killed, exit code 137"},
        {"reason": "BackOff", "count": 7, "message": "restarting failed container"},
    ],
    "rollouts": [],
}
CALLS = {
    "signals": RecordedCall("ok", SIGNALS),
    "resources": RecordedCall("ok", RESOURCES),
    "events": RecordedCall("ok", EVENTS),
    "failed": RecordedCall("timeout", {"error": "timed out"}),
}


def check(call: str, field: str, value: float | str, unit: str = "") -> EvidenceCheck:
    item = EvidenceItem(
        tool_call_id=call, metric_or_field=field, claimed_value=value, unit=unit, summary="s"
    )
    return check_evidence(item, 1, CALLS)


def verdict(call: str, field: str, value: float | str, unit: str = "") -> str:
    return check(call, field, value, unit).verdict


def test_exact_value() -> None:
    assert verdict("signals", "error_rate_pct", 15.0, "%") == "VERIFIED"


@pytest.mark.parametrize("value", [14.85, 15.0, 15.15])
def test_within_one_percent(value: float) -> None:
    assert verdict("signals", "error_rate_pct", value, "%") == "VERIFIED"


@pytest.mark.parametrize(
    ("call", "field", "value", "unit"),
    [
        ("signals", "p95_ms", 4.1, "s"),
        ("signals", "p95_ms", 4096.25, "ms"),
        ("signals", "p95_ms", 4096.25, "_ms"),
        ("resources", "mem_used_mib", 512, "_mib"),
        ("signals", "error_rate_pct", 0.15, "ratio"),
        ("signals", "rps_avg", 280.8, "req/min"),
        ("resources", "mem_used_mib", 0.5, "GiB"),
        ("resources", "mem_used_mib", 536870912, "bytes"),
        ("resources", "cpu_avg_millicores", 0.25, "cores"),
        ("signals", "p95_ms", "4.1 s", ""),
    ],
)
def test_valid_unit_conversion(call: str, field: str, value: float | str, unit: str) -> None:
    assert verdict(call, field, value, unit) == "VERIFIED"


@pytest.mark.parametrize(
    ("call", "field", "value", "unit"),
    [
        ("signals", "error_rate_pct", 42.0, "%"),
        ("signals", "error_rate_pct", 14.8, "%"),
        ("signals", "error_rate_pct", 0.15, "%"),
        ("signals", "p95_ms", 4.1, "ms"),
        ("signals", "baseline_p95_ms", 180, "ms"),
        ("events", "events[0].reason", "ImagePullBackOff", ""),
    ],
)
def test_made_up_value_is_a_mismatch(call: str, field: str, value: float | str, unit: str) -> None:
    result = check(call, field, value, unit)

    assert result.verdict == "MISMATCH"
    assert result.reason


def test_counts_must_match_exactly() -> None:
    assert verdict("resources", "restarts", 3, "count") == "VERIFIED"
    assert verdict("resources", "restarts", 4, "restarts") == "MISMATCH"
    # Within 1 %, but still a different count.
    assert verdict("signals", "requests", 4211, "count") == "MISMATCH"


def test_unit_of_another_kind_is_a_mismatch() -> None:
    assert "does not fit" in check("signals", "p95_ms", 4096.25, "%").reason
    assert verdict("resources", "restarts", 3, "ms") == "MISMATCH"


def test_nothing_to_compare_with_is_unverified() -> None:
    assert verdict("tc_unknown", "p95_ms", 1, "ms") == "UNVERIFIED"
    assert verdict("signals", "disk_pct", 90, "%") == "UNVERIFIED"
    assert verdict("events", "events[5].count", 3, "count") == "UNVERIFIED"
    assert verdict("failed", "error", "timed out") == "UNVERIFIED"
    assert verdict("signals", "p95_ms", 4096.25, "parsecs") == "UNVERIFIED"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("events[1].count", 7),
        ("events.1.count", 7),
        ("events.count", 7),
        ("count", 7),
        ("events[0].reason", "oomkilled"),
        ("message", "exit code 137"),
        ("rollouts", 0),
        ("events", 2),
    ],
)
def test_fields_inside_lists(field: str, value: float | str) -> None:
    assert verdict("events", field, value) == "VERIFIED"


def test_an_index_is_taken_literally() -> None:
    assert verdict("events", "events[0].count", 7, "count") == "MISMATCH"


@pytest.mark.parametrize("value", ["true", "True", 1])
def test_flags(value: float | str) -> None:
    assert verdict("resources", "oom_killed", value) == "VERIFIED"
    assert verdict("resources", "oom_killed", "false") == "MISMATCH"


def _report(*evidence: tuple[str, str, Any, str]) -> IncidentReport:
    items = [
        EvidenceItem(tool_call_id=c, metric_or_field=f, claimed_value=v, unit=u, summary="s")
        for c, f, v, u in evidence
    ]
    hypothesis = Hypothesis(
        rank=1,
        category="app_bug",
        component="orders",
        root_cause="r",
        confidence=0.8,
        evidence=items,
    )
    return IncidentReport(
        incident_id="inc_test",
        is_false_alarm=False,
        hypotheses=[hypothesis],
        recommended_action="no_action_monitor",
    )


def test_a_mismatch_lowers_the_confidence_and_warns() -> None:
    report, verification = verify_report(
        _report(("signals", "error_rate_pct", 15, "%"), ("signals", "p95_ms", 9000, "ms")), CALLS
    )

    assert report.hypotheses[0].confidence == 0.4
    assert verification.verified_count == 1
    [warning] = verification.warnings
    assert warning.startswith("H1 MISMATCH: p95_ms claimed 9000.0 ms, recorded 4096.25")


def test_verified_evidence_keeps_the_confidence() -> None:
    report, verification = verify_report(_report(("signals", "error_rate_pct", 15, "%")), CALLS)

    assert report.hypotheses[0].confidence == 0.8
    assert verification.warnings == []
