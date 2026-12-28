from pathlib import Path

from eval.baselines import Guess, Prediction
from eval.dataset import Label
from eval.replay import run_path, save_run
from eval.report import Share, complete_runs, difference, document, draw, hits

RIGHT = Prediction(
    guesses=[Guess(category="app_bug", component="orders")],
    action="rollback_deploy",
    stop_reason="completed",
    tool_calls=4,
    tool_errors=1,
    tokens=1000,
    cost_usd=0.001,
    evidence_total=2,
    evidence_verified=2,
)
WRONG = RIGHT.model_copy(update={"guesses": [Guess(category="db_pool", component="orders")]})


def _labels(n: int) -> list[Label]:
    return [
        Label(
            incident_id=f"case-{i}",
            split="dev",
            scenario=f"s{i}",
            category="app_bug",
            root_cause_component="orders",
            root_cause_reason="because",
            is_false_alarm=False,
            correct_action="rollback_deploy",
        )
        for i in range(n)
    ]


def _run(*answers: Prediction) -> dict[str, Prediction]:
    return {f"case-{i}": answer for i, answer in enumerate(answers)}


def test_a_share_shows_mean_deviation_and_counts() -> None:
    assert str(Share([1, 3], [4, 4])) == "50.0 ± 35.4% (4/8)"
    assert str(Share([1], [4])) == "25.0% (1/4)"
    assert str(Share([0], [0])) == "-"


def test_runs_cut_short_are_left_out(tmp_path: Path) -> None:
    save_run(run_path("dev", "a", 1, tmp_path), _run(RIGHT, WRONG))
    save_run(run_path("dev", "a", 2, tmp_path), _run(RIGHT))

    runs = complete_runs("dev", "a", _labels(2), tmp_path)

    assert len(runs) == 1
    assert hits(_labels(2), runs).hits == [1]


def test_the_interval_of_a_difference() -> None:
    labels = _labels(4)
    always, never = [_run(*[RIGHT] * 4)], [_run(*[WRONG] * 4)]
    half = [_run(RIGHT, RIGHT, WRONG, WRONG)]

    assert difference(labels, always, never) == (100, 100, 100)
    gap, low, high = difference(labels, always, half)
    assert (gap, low, high) == (50, 0, 100)


def test_the_document_and_its_charts(tmp_path: Path) -> None:
    labels = _labels(2)
    results = {"b1": [_run(RIGHT, RIGHT)], "a": [_run(RIGHT, WRONG), _run(RIGHT, RIGHT)]}

    text = document("dev", labels, results)
    files = draw("dev", labels, results, tmp_path)

    assert "| A OpsPilot | gemini-3.5-flash-lite | 75.0 ± 35.4% (3/4)" in text
    assert "| A OpsPilot - B1 rules | -25.0 points |" in text
    assert "25.0 ± 0.0% (4/16)" in text  # tool errors
    assert "$0.0010" in text
    assert all((tmp_path / name).stat().st_size > 1000 for name in files)
