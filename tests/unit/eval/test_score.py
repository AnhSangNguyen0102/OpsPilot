from datetime import timedelta
from pathlib import Path

import pytest

from eval.baselines import Guess, Prediction, alert_only_baseline, rule_baseline
from eval.dataset import Label
from eval.score import _brief, answer_all, hit_rank, run_opspilot, score
from opspilot.backends.snapshot import SnapshotBackend
from opspilot.config import Settings
from opspilot.tools.base import ToolContext
from tests.unit.agent.fakes import ScriptedModel, answer, client, draft, tool_turn
from tests.unit.eval.factory import ALERT_AT, deploy, requests, write

SETTINGS = Settings(_env_file=None)  # type: ignore[call-arg]


def _label(category: str = "app_bug", component: str | None = "orders") -> Label:
    return Label.model_validate(
        {
            "incident_id": "case",
            "split": "dev",
            "scenario": "orders_errors_50",
            "category": category,
            "root_cause_component": component,
            "root_cause_reason": "because",
            "is_false_alarm": category == "false_alarm",
            "correct_action": "rollback_deploy",
        }
    )


def _said(*guesses: tuple[str, str], **more: object) -> Prediction:
    found = [{"category": c, "component": s} for c, s in guesses]
    return Prediction.model_validate({"guesses": found, **more})


def test_a_hit_needs_category_and_component() -> None:
    label = _label()
    assert hit_rank(label, _said(("app_bug", "orders"))) == 1
    assert hit_rank(label, _said(("app_bug", "payments"), ("app_bug", "orders"))) == 2
    assert hit_rank(label, _said(("db_pool", "orders"))) is None
    assert hit_rank(_label("false_alarm", None), _said(("false_alarm", "payments"))) == 1


def test_a_case_without_an_answer_is_a_miss() -> None:
    result = score([_label()], {"case": Prediction(error="503", action="rollback_deploy")})

    assert (result.top1, result.top3, result.action, result.errors) == (0, 0, 0, 1)


def test_only_outages_are_run_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("eval.score.snapshot_path", lambda _: tmp_path / "case.sqlite")
    write(tmp_path / "case.sqlite", requests("orders"))
    replies = [
        Prediction(error="quota", stop_reason="llm_error"),
        Prediction(error="gemini call failed: 503", stop_reason="token_limit"),
        _said(("app_bug", "orders")).model_copy(update={"stop_reason": "llm_error"}),
        Prediction(error="invalid report", stop_reason="completed"),
        _said(("app_bug", "orders")),
    ]
    path = tmp_path / "results" / "x.json"

    outages = ("quota", "gemini call failed: 503", None)
    for expected in (*outages, "invalid report", "invalid report"):
        answers = answer_all(path, [_label()], lambda _: replies.pop(0))
        assert answers["case"].error == expected
    assert len(replies) == 1


@pytest.mark.parametrize(
    ("series", "expected"),
    [
        (
            [*requests("orders", errors_after=5), *requests("payments")],
            Guess(category="app_bug", component="orders"),
        ),
        (
            [*requests("orders", slow_after=True), *requests("payments", slow_after=True)],
            Guess(category="app_bug", component="payments"),
        ),
        ([*requests("orders")], Guess(category="false_alarm", component="orders")),
    ],
)
def test_the_rules_blame_the_deepest_service(
    tmp_path: Path, series: list[object], expected: Guess
) -> None:
    backend = SnapshotBackend(write(tmp_path / "x.sqlite", series))  # type: ignore[arg-type]

    assert rule_baseline(ToolContext(backend)).guesses[0] == expected


def test_the_rules_see_a_bad_release(tmp_path: Path) -> None:
    release = deploy(
        "orders",
        ts=ALERT_AT - timedelta(minutes=4),
        revision=2,
        previous_image="shoplite:v1",
        previous_env={"SHOPLITE_INVENTORY_URL": "http://inventory:8000"},
        previous_memory_limit="192Mi",
    )
    path = write(tmp_path / "x.sqlite", requests("orders", errors_after=5), deploys=[release])

    prediction = rule_baseline(ToolContext(SnapshotBackend(path)))

    assert prediction.guesses[0] == Guess(category="k8s_config", component="orders")
    assert prediction.action == "rollback_deploy"


def test_the_agent_never_sees_the_incident_id(tmp_path: Path) -> None:
    backend = SnapshotBackend(write(tmp_path / "secret-fault.sqlite", requests("orders")))
    model = ScriptedModel(tool_turn(), answer(draft()))

    prediction = run_opspilot(backend, client(model), SETTINGS)

    assert prediction.guesses == [Guess(category="app_bug", component="orders")]
    assert (prediction.evidence_total, prediction.tool_calls) == (1, 1)
    assert all("secret-fault" not in r.model_dump_json() for r in model.requests)


def test_the_alert_only_baseline(tmp_path: Path) -> None:
    backend = SnapshotBackend(write(tmp_path / "x.sqlite", requests("orders")))
    good = {"guesses": [{"category": "app_bug", "component": "orders"}], "action": "restart_pods"}

    def ask(reply: dict[str, object]) -> Prediction:
        llm = client(ScriptedModel(answer(reply)))
        catalog = ToolContext(backend).catalog
        return alert_only_baseline(llm, catalog, _brief(backend), "m", None, 5.0)

    assert ask(good).action == "restart_pods"
    assert "invalid answer" in (ask({"guesses": []}).error or "")
