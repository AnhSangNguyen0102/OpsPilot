"""Task 4.1: the loop stops at every limit and still returns the best report it can get."""

from collections.abc import Iterator

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from opspilot.agent.loop import Investigation, Limits, LoopResult
from opspilot.agent.prompts import AlertBrief
from opspilot.db.models import ToolCall
from opspilot.tools.base import ToolContext
from opspilot.tools.catalog import load_catalog
from opspilot.tools.runner import ToolRunner
from tests.conftest import T0
from tests.unit.agent.fakes import Clock, ScriptedModel, answer, client, draft, tool_turn
from tests.unit.tools.fakes import FakeBackend, series

BRIEF = AlertBrief("ShopLiteHighErrorRate", "orders", "critical", {"summary": "5xx"}, T0, T0)


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend(metrics=[(('status=~"5.."',), series(13.0))])


@pytest.fixture
def runner(session: Session, incident_id: str, backend: FakeBackend) -> Iterator[ToolRunner]:
    with ToolRunner(ToolContext(backend), session, incident_id) as r:
        yield r


def run(
    model: ScriptedModel,
    runner: ToolRunner,
    clock: Clock | None = None,
    limits: Limits | None = None,
) -> LoopResult:
    clock = clock or Clock()
    loop = Investigation(client(model), runner, load_catalog(), "fake", limits, timer=clock)
    return loop.run("inc_test", BRIEF)


def _calls(session: Session) -> list[ToolCall]:
    return list(session.scalars(select(ToolCall).order_by(ToolCall.started_at)))


def test_tools_then_report(runner: ToolRunner, session: Session) -> None:
    model = ScriptedModel(tool_turn(2), answer(draft()))

    result = run(model, runner)

    assert (result.stop_reason, result.error) == ("completed", None)
    assert result.tool_calls == 2
    assert result.total_tokens == 2_200
    # The model cited T1; the report carries the id of the stored call.
    assert result.report.hypotheses[0].evidence[0].tool_call_id == _calls(session)[0].id
    results = model.requests[1].messages[-1].results
    assert [r.id for r in results] == ["c0", "c1"]
    assert [r.payload["tool_call_id"] for r in results] == ["T1", "T2"]
    assert results[0].payload["result"]["error_rate_pct"] == 13.0


def test_a_replay_sends_identical_requests(runner: ToolRunner) -> None:
    """Database ids are random; if they reached the prompt, no replay would hit the cache."""
    keys = []
    for _ in range(2):
        model = ScriptedModel(tool_turn(2), answer(draft()))
        run(model, runner)
        keys.append([r.cache_key("fake") for r in model.requests])

    assert keys[0] == keys[1]


def test_stops_at_the_tool_limit(runner: ToolRunner, session: Session) -> None:
    model = ScriptedModel(tool_turn(5), on_final=answer(draft()))

    result = run(model, runner, limits=Limits(max_tokens=1_000_000))

    assert result.stop_reason == "tool_limit"
    assert result.error is None
    assert result.report.hypotheses
    assert result.tool_calls == len(_calls(session)) == 12
    refused = model.requests[-1].messages[-2].results[-1]
    assert "budget" in refused.payload["error"]
    assert model.requests[-1].tool_mode == "none"


def test_stops_at_the_time_limit(runner: ToolRunner) -> None:
    clock = Clock()
    model = ScriptedModel(tool_turn(), clock=clock, seconds=12, on_final=answer(draft()))

    result = run(model, runner, clock, Limits(max_tokens=1_000_000))

    assert result.stop_reason == "time_limit"
    assert result.report.hypotheses
    assert result.duration_s <= 60
    # No call was given more time than the investigation had left.
    assert all(t is not None and t <= 15 for t in model.timeouts)


def test_stops_at_the_token_limit(runner: ToolRunner) -> None:
    model = ScriptedModel(tool_turn(tokens=5_000), on_final=answer(draft(), tokens=5_500))

    result = run(model, runner)

    assert result.stop_reason == "token_limit"
    assert result.report.hypotheses
    assert result.total_tokens <= 25_000


def test_a_failing_tool_is_data_for_the_model(runner: ToolRunner) -> None:
    model = ScriptedModel(
        tool_turn(name="query_promql_raw"), tool_turn(), answer(draft(tool_call_id="T2"))
    )

    result = run(model, runner)

    shown = model.requests[1].messages[-1].results[0].payload
    assert shown["tool_call_id"] == "T1"
    assert "unknown tool" in shown["result"]["error"]
    assert result.error is None


def test_an_invalid_report_is_sent_back(runner: ToolRunner) -> None:
    model = ScriptedModel(
        tool_turn(), answer("Redis is slow."), answer(draft(tool_call_id="T7")), answer(draft())
    )

    result = run(model, runner)

    assert result.error is None
    assert "Invalid JSON" in model.requests[2].messages[-1].text
    assert "tool_call_id 'T7'" in model.requests[3].messages[-1].text


def test_gives_up_after_two_repairs(runner: ToolRunner) -> None:
    model = ScriptedModel(tool_turn(), answer("no"), answer("no"), answer("no"), answer(draft()))

    result = run(model, runner)

    assert len(model.requests) == 4
    assert result.error is not None
    assert result.error.startswith("invalid report")
    assert result.report.hypotheses == []
    assert result.report.recommended_action == "no_action_monitor"


def test_a_misfit_category_is_sent_back_but_kept_as_a_last_resort(runner: ToolRunner) -> None:
    misfit = draft()
    misfit["hypotheses"][0]["category"] = "dependency_latency"
    model = ScriptedModel(tool_turn(), answer(misfit))

    result = run(model, runner)

    assert "the category is app_bug" in model.requests[2].messages[-1].text
    assert len(model.requests) == 4
    assert result.error is None
    assert result.report.hypotheses[0].category == "dependency_latency"


def test_a_report_without_any_tool_call_is_refused(runner: ToolRunner) -> None:
    model = ScriptedModel(answer(draft()), tool_turn(), answer(draft()))

    result = run(model, runner)

    assert "call a tool first" in model.requests[1].messages[-1].text
    assert result.error is None
    assert result.tool_calls == 1


def test_model_failure_after_some_data_still_asks_for_a_report(runner: ToolRunner) -> None:
    model = ScriptedModel(tool_turn(), RuntimeError("503"), on_final=answer(draft()))

    result = run(model, runner)

    assert result.stop_reason == "llm_error"
    assert result.report.hypotheses


def test_model_down_from_the_start(runner: ToolRunner) -> None:
    result = run(ScriptedModel(RuntimeError("503")), runner)

    assert result.stop_reason == "llm_error"
    assert "503" in (result.error or "")
    assert result.report.hypotheses == []


def test_calls_against_tool_mode_none_do_not_run(runner: ToolRunner, session: Session) -> None:
    model = ScriptedModel(tool_turn())  # keeps asking for tools whatever the mode

    result = run(model, runner, limits=Limits(max_tool_calls=1, max_tokens=1_000_000))

    assert result.stop_reason == "tool_limit"
    assert "no more tools" in (result.error or "")
    assert len(_calls(session)) == 1


def test_runbooks_the_agent_never_saw_are_dropped(runner: ToolRunner) -> None:
    model = ScriptedModel(tool_turn(), answer(draft() | {"runbook_refs": ["Made-up runbook"]}))

    assert run(model, runner).report.runbook_refs == []
