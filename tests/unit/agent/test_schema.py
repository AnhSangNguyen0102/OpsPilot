"""Task 4.2: malformed reports and unknown tool_call_ids are refused with clear messages."""

import json
from typing import Any

import pytest

from opspilot.agent.schema import ReportError, parse_draft
from opspilot.tools.catalog import load_catalog
from tests.unit.agent.fakes import draft

CATALOG = load_catalog()


def problems(data: dict[str, Any] | str, ids: tuple[str, ...] = ("T1",)) -> str:
    text = data if isinstance(data, str) else json.dumps(data)
    with pytest.raises(ReportError) as info:
        parse_draft(text, ids, CATALOG)
    return "\n".join(info.value.problems)


def test_a_valid_report_parses() -> None:
    report = parse_draft(json.dumps(draft()), ["T1"], CATALOG)

    assert report.hypotheses[0].evidence[0].claimed_value == 13.0


def test_not_json() -> None:
    assert "Invalid JSON" in problems("The root cause is Redis.")


def test_wrong_type_names_the_field() -> None:
    data = draft()
    data["hypotheses"][0]["confidence"] = "high"

    assert "hypotheses.0.confidence: Input should be a valid number" in problems(data)


def test_evidence_needs_a_tool_call_id() -> None:
    data = draft()
    del data["hypotheses"][0]["evidence"][0]["tool_call_id"]

    assert "hypotheses.0.evidence.0.tool_call_id: Field required" in problems(data)


def test_evidence_must_cite_a_call_of_this_investigation() -> None:
    message = problems(draft(tool_call_id="T9"), ("T1", "T2"))

    assert "tool_call_id 'T9' is not a successful call" in message
    assert "valid: T1, T2" in message


def test_a_hypothesis_needs_evidence() -> None:
    data = draft()
    data["hypotheses"][0]["evidence"] = []

    assert "hypotheses.0.evidence: List should have at least 1 item" in problems(data)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"recommended_action": "delete_namespace"}, "recommended_action: Input should be"),
        ({"target_deployment": None}, "rollback_deploy needs target_deployment"),
        ({"target_deployment": "checkout"}, "unknown target_deployment 'checkout'"),
        ({"recommended_action": "scale_replicas"}, "scale_replicas needs action_params.replicas"),
        (
            {"recommended_action": "scale_replicas", "action_params": {"replicas": 50}},
            "action_params.replicas: Input should be less than or equal to 5",
        ),
        ({"is_false_alarm": True}, "is_false_alarm must be true exactly when"),
        ({"hypotheses": []}, "hypotheses: List should have at least 1 item"),
    ],
)
def test_rules_of_the_report(changes: dict[str, Any], message: str) -> None:
    assert message in problems(draft() | changes)


def test_unknown_component() -> None:
    data = draft()
    data["hypotheses"][0]["component"] = "checkout"

    assert "unknown component 'checkout'" in problems(data)


def test_ranks_follow_the_order() -> None:
    data = draft()
    data["hypotheses"] = [data["hypotheses"][0] | {"rank": 2}]

    assert "ranks 1, 2, 3; got [2]" in problems(data)


def test_a_false_alarm_changes_nothing() -> None:
    data = draft() | {"is_false_alarm": True}
    data["hypotheses"][0]["category"] = "false_alarm"

    assert "a false alarm needs recommended_action no_action_monitor" in problems(data)


@pytest.mark.parametrize(
    ("category", "component", "message"),
    [
        ("dependency_latency", "inventory", "the category is app_bug"),
        ("db_pool", "postgres", "db_pool needs a service as component"),
    ],
)
def test_the_category_must_fit_the_component(category: str, component: str, message: str) -> None:
    data = draft()
    data["hypotheses"][0] |= {"category": category, "component": component}

    assert message in problems(data)


def test_an_external_dependency_may_be_slow() -> None:
    data = draft()
    data["hypotheses"][0] |= {"category": "dependency_latency", "component": "payment-provider"}

    assert parse_draft(json.dumps(data), ["T1"], CATALOG).hypotheses[0].category
