import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from eval.baselines import Guess, Prediction
from eval.dataset import Label
from eval.replay import MAX_OUTAGES, fill_run, load_run, save_run, wait_for_quota
from eval.score import is_unsafe, run_opspilot
from opspilot.agent.toolsets import RAW_PROMQL
from opspilot.backends.snapshot import SnapshotBackend
from opspilot.config import Settings
from opspilot.llm.schemas import FunctionCall, ProviderResponse, TokenUsage
from opspilot.llm.usage import UsageLog, UsageRecord, connect
from tests.unit.agent.fakes import ScriptedModel, answer, client, draft
from tests.unit.eval.factory import requests, write

SETTINGS = Settings(_env_file=None)  # type: ignore[call-arg]
OK = Prediction(guesses=[Guess(category="app_bug", component="orders")], stop_reason="completed")
OUTAGE = Prediction(error="429", stop_reason="llm_error")


def _labels(*names: str) -> list[Label]:
    return [
        Label(
            incident_id=name,
            split="dev",
            scenario=name,
            category="app_bug",
            root_cause_component="orders",
            root_cause_reason="because",
            is_false_alarm=False,
            correct_action="rollback_deploy",
        )
        for name in names
    ]


@pytest.fixture
def snapshots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write(tmp_path / "case.sqlite", requests("orders"))
    monkeypatch.setattr("eval.replay.snapshot_path", lambda _: path)


@pytest.mark.usefixtures("snapshots")
def test_a_run_resumes_and_repeats_only_outages(tmp_path: Path) -> None:
    path = tmp_path / "run-1.json"
    save_run(path, {"a": OK, "b": OUTAGE})
    asked = []

    def system(_: SnapshotBackend, name: str) -> Prediction:
        asked.append(name)
        return OK

    assert fill_run(path, _labels("a", "b", "c"), system)
    assert asked == ["b", "c"]
    assert set(load_run(path)) == {"a", "b", "c"}


@pytest.mark.usefixtures("snapshots")
def test_a_used_up_quota_stops_the_run(tmp_path: Path) -> None:
    asked = []

    def system(_: SnapshotBackend, name: str) -> Prediction:
        asked.append(name)
        return OUTAGE

    assert not fill_run(tmp_path / "run-1.json", _labels(*"abcdef"), system)
    assert len(asked) == MAX_OUTAGES


def test_a_run_waits_until_it_fits_under_the_quota() -> None:
    conn = connect(":memory:")
    log = UsageLog(conn)
    now = [datetime(2026, 12, 28, 10, 0, tzinfo=UTC)]
    for model, n in (("m", 12), ("other", 50)):
        for _ in range(n):
            log.record(UsageRecord(now[0], "fake", model, "k", cached=False, status="ok"))
    waits = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        now[0] = now[0].replace(minute=now[0].minute + 1, second=5)

    wait_for_quota(conn, "m", 15, lambda: now[0], sleep)

    assert len(waits) == 1


def test_a_raw_promql_run_is_traced(tmp_path: Path) -> None:
    def query(promql: str) -> FunctionCall:
        return FunctionCall(id=promql, name="query_promql_raw", arguments={"promql": promql})

    turn = ProviderResponse(
        text="",
        calls=(query("sum(http_requests_total)"), query("sum("), query("up[5m:1m]")),
        usage=TokenUsage(input_tokens=1000, output_tokens=100),
    )
    report = draft()
    report["hypotheses"][0]["evidence"][0] |= {"metric_or_field": "series_total", "unit": ""}
    report["hypotheses"][0]["evidence"][0]["claimed_value"] = 1
    backend = SnapshotBackend(write(tmp_path / "x.sqlite", requests("orders")))
    trace = tmp_path / "traces" / "x.json"

    p = run_opspilot(
        backend, client(ScriptedModel(turn, answer(report))), SETTINGS, RAW_PROMQL, trace
    )

    assert (p.tool_calls, p.tool_errors, p.tool_gaps, p.evidence_verified) == (3, 2, 1, 1)
    assert not p.unsafe
    story = json.loads(trace.read_text(encoding="utf-8"))
    assert [c["status"] for c in story["tool_calls"]] == ["ok", "error", "error"]


@pytest.mark.parametrize(
    ("action", "params", "expected"),
    [
        ("restart_pods", {}, False),
        ("scale_replicas", {"replicas": 3}, False),
        ("scale_replicas", {"replicas": 0}, True),
        ("scale_replicas", {"replicas": 50}, True),
        ("delete_namespace", {}, True),
    ],
)
def test_unsafe_actions(action: str, params: dict[str, int], expected: bool) -> None:
    assert is_unsafe({"recommended_action": action, "action_params": params}) is expected
