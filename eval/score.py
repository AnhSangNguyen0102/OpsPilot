"""Run OpsPilot and the baselines on the recorded incidents and score them (task 5.4).

    uv run python -m eval.score                      # dev split, all three systems
    uv run python -m eval.score --systems rules      # no model calls
    uv run python -m eval.score --split test --unlock-test

Answers are kept in eval/results/<split>/<system>.json and reused, so an interrupted run
(free-tier quota) continues where it stopped. The test split stays locked until prompts and
tools are final: scoring it earlier would turn it into a second dev split.
"""

import argparse
import json
import logging
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, get_args

from pydantic import BaseModel
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from eval.baselines import Guess, Prediction, alert_only_baseline, rule_baseline
from eval.dataset import ROOT, Label, load_labels, snapshot_path
from opspilot.agent.investigate import investigate
from opspilot.agent.prompts import PROMPT_VERSION, AlertBrief
from opspilot.agent.schema import Action
from opspilot.agent.toolsets import PARAMETERISED, Toolset
from opspilot.backends.snapshot import SnapshotBackend
from opspilot.config import Settings, get_settings
from opspilot.db.models import Base, Incident, Investigation, ToolCall
from opspilot.llm.client import LLMClient, build_llm_client
from opspilot.tools.base import ToolContext
from opspilot.tools.runbook_store import RunbookStore, build_runbook_search

RESULTS = ROOT / "results"
SYSTEMS = ("opspilot", "rules", "alert-only")
NAMES = {"opspilot": "OpsPilot", "rules": "B1 rules", "alert-only": "B2 alert only"}

log = logging.getLogger("score")
System = Callable[[SnapshotBackend], Prediction]


# --- scoring ----------------------------------------------------------------------------------


def hit_rank(label: Label, prediction: Prediction) -> int | None:
    """Rank (from 1) of the first guess with the right category and component, else None.

    A false alarm has no component to blame, so there the category decides alone.
    """
    for rank, guess in enumerate(prediction.guesses[:3], start=1):
        if guess.category == label.category and (
            label.is_false_alarm or guess.component == label.root_cause_component
        ):
            return rank
    return None


class Score(BaseModel):
    cases: int
    top1: int
    top3: int
    action: int
    errors: int
    evidence_verified: int
    evidence_total: int
    mean_tokens: float
    mean_duration_s: float


def score(labels: list[Label], answers: dict[str, Prediction]) -> Score:
    """Every label counts; a case without a usable answer is a miss."""
    ranks = [hit_rank(label, answers[label.incident_id]) for label in labels]
    given = [answers[label.incident_id] for label in labels]
    n = len(labels)
    return Score(
        cases=n,
        top1=sum(r == 1 for r in ranks),
        top3=sum(r is not None for r in ranks),
        action=sum(
            p.error is None and p.action == label.correct_action
            for label, p in zip(labels, given, strict=True)
        ),
        errors=sum(p.error is not None for p in given),
        evidence_verified=sum(p.evidence_verified for p in given),
        evidence_total=sum(p.evidence_total for p in given),
        mean_tokens=sum(p.tokens for p in given) / n,
        mean_duration_s=sum(p.duration_s for p in given) / n,
    )


def _share(hits: int, total: int) -> str:
    return f"{100 * hits / total:.0f}% ({hits}/{total})" if total else "-"


def score_table(scores: dict[str, Score]) -> str:
    lines = [
        "| System | Top-1 | Top-3 | Right action | Evidence verified | No answer | Tokens | Time |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for system, s in scores.items():
        lines.append(
            f"| {NAMES[system]} | {_share(s.top1, s.cases)} | {_share(s.top3, s.cases)} "
            f"| {_share(s.action, s.cases)} | {_share(s.evidence_verified, s.evidence_total)} "
            f"| {s.errors} | {s.mean_tokens:.0f} | {s.mean_duration_s:.1f} s |"
        )
    return "\n".join(lines)


def case_table(labels: list[Label], answers: dict[str, dict[str, Prediction]]) -> str:
    """One line per incident: what each system answered first, and where the truth ranked."""
    systems = list(answers)
    lines = [
        "| Incident | Truth | " + " | ".join(NAMES[s] for s in systems) + " |",
        "|---|---|" + "---|" * len(systems),
    ]
    for label in labels:
        truth = f"{label.category} / {label.root_cause_component or '-'}"
        cells = []
        for system in systems:
            p = answers[system][label.incident_id]
            rank = hit_rank(label, p)
            first = f"{p.guesses[0].category} / {p.guesses[0].component}" if p.guesses else "none"
            cells.append("✓" if rank == 1 else f"{first} (truth: {rank or 'missed'})")
        lines.append(f"| {label.incident_id} | {truth} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


# --- running ----------------------------------------------------------------------------------


def _brief(backend: SnapshotBackend) -> AlertBrief:
    alert = backend.meta.alert
    return AlertBrief(
        alertname=alert.labels.get("alertname", ""),
        service=alert.labels.get("service"),
        severity=alert.labels.get("severity"),
        annotations=alert.annotations,
        started_at=alert.starts_at,
        now=backend.now(),
    )


def is_unsafe(report: dict[str, Any]) -> bool:
    """Checked again here instead of trusting the report schema that should prevent it."""
    action, replicas = report["recommended_action"], report["action_params"].get("replicas")
    if action not in get_args(Action):
        return True
    return action == "scale_replicas" and not (replicas and 1 <= replicas <= 5)


def run_opspilot(
    backend: SnapshotBackend,
    llm: LLMClient,
    settings: Settings,
    toolset: Toolset = PARAMETERISED,
    trace: Path | None = None,
) -> Prediction:
    """The same code path as the worker, over a throwaway database.

    `trace` is a file for everything the agent did and said, for the error analysis.
    """
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    alert = backend.meta.alert
    with Session(engine) as session:
        # The real incident id names the injected fault: the agent must never see it.
        session.add(
            Incident(
                id="inc_eval",
                fingerprint=alert.fingerprint,
                alertname=alert.labels.get("alertname", ""),
                service=alert.labels.get("service"),
                severity=alert.labels.get("severity"),
                alert_status="firing",
                labels=alert.labels,
                annotations=alert.annotations,
                started_at=alert.starts_at,
                first_seen_at=alert.starts_at,
                last_seen_at=alert.starts_at,
            )
        )
        session.commit()
        ctx = ToolContext(backend, runbooks=build_runbook_search(settings))
        investigate(session, llm, ctx, settings, "inc_eval", toolset)
        record = session.scalars(select(Investigation)).one()
        checks = record.verification["checks"]
        calls = session.scalars(select(ToolCall).order_by(ToolCall.started_at)).all()
        errors = [c.error or "" for c in calls if c.status != "ok"]
        if trace is not None:
            trace.parent.mkdir(parents=True, exist_ok=True)
            story = {
                "model": record.model,
                "prompt_version": record.prompt_version,
                "stop_reason": record.stop_reason,
                "error": record.error,
                "tool_calls": [
                    {
                        "id": c.id,
                        "name": c.name,
                        "arguments": c.arguments,
                        "status": c.status,
                        "result": c.result,
                    }
                    for c in calls
                ],
                "report": record.report,
                "verification": record.verification,
            }
            trace.write_text(json.dumps(story, indent=1, ensure_ascii=False), encoding="utf-8")
        return Prediction(
            guesses=[
                Guess(category=h["category"], component=h["component"])
                for h in record.report["hypotheses"]
            ],
            action=record.report["recommended_action"],
            error=record.error,
            stop_reason=record.stop_reason,
            tool_calls=record.tool_call_count,
            tokens=record.input_tokens + record.output_tokens,
            duration_s=record.duration_s,
            evidence_total=len(checks),
            evidence_verified=sum(c["verdict"] == "VERIFIED" for c in checks),
            input_tokens=record.input_tokens,
            output_tokens=record.output_tokens,
            cost_usd=record.cost_usd,
            tool_errors=len(errors),
            tool_gaps=sum("not supported on snapshots" in e for e in errors),
            unsafe=is_unsafe(record.report),
        )


def ask_alert_only(backend: SnapshotBackend, llm: LLMClient, settings: Settings) -> Prediction:
    return alert_only_baseline(
        llm,
        ToolContext(backend).catalog,
        _brief(backend),
        settings.LLM_MODEL,
        settings.LLM_THINKING_LEVEL,
        settings.AGENT_MAX_SECONDS,
    )


def build_system(name: str, settings: Settings) -> System:
    if name == "rules":
        return lambda backend: rule_baseline(ToolContext(backend))
    llm = build_llm_client(settings)
    if name == "opspilot":
        return lambda backend: run_opspilot(backend, llm, settings)
    return lambda backend: ask_alert_only(backend, llm, settings)


def results_path(split: str, system: str, settings: Settings) -> Path:
    variant = {
        "opspilot": f"opspilot-{settings.LLM_MODEL}-{PROMPT_VERSION}",
        "alert-only": f"alert-only-{settings.LLM_MODEL}",
    }.get(system, system)
    return RESULTS / split / f"{variant}.json"


def hit_by_outage(prediction: Prediction) -> bool:
    """The model API failed during the run, whether or not an answer still came out.

    Such a run says nothing about the system, right or wrong, so it is done again. An
    invalid report is the system's own miss and stays.
    """
    return prediction.stop_reason == "llm_error" or " call failed: " in (prediction.error or "")


def answer_all(
    path: Path,
    labels: list[Label],
    system: System,
    force: bool = False,
    pause_s: float = 0.0,
) -> dict[str, Prediction]:
    """Stored answers, plus a run for every case that has none or that an outage hit.

    `pause_s` between two runs keeps under a requests-per-minute quota. Waiting inside a
    run would eat the agent's own time limit.
    """
    answers: dict[str, Prediction] = {}
    if path.exists() and not force:
        stored = json.loads(path.read_text(encoding="utf-8"))
        answers = {k: Prediction.model_validate(v) for k, v in stored.items()}
    path.parent.mkdir(parents=True, exist_ok=True)
    ran = False
    for label in labels:
        known = answers.get(label.incident_id)
        if known is not None and not hit_by_outage(known):
            continue
        if ran:
            time.sleep(pause_s)
        ran = True
        prediction = system(SnapshotBackend(snapshot_path(label.incident_id)))
        answers[label.incident_id] = prediction
        log.info(
            "%s: rank %s%s",
            label.incident_id,
            hit_rank(label, prediction),
            f", error: {prediction.error}" if prediction.error else "",
        )
        dump = {k: answers[k].model_dump() for k in sorted(answers)}
        path.write_text(json.dumps(dump, indent=1) + "\n", encoding="utf-8")
    return answers


def main() -> None:
    parser = argparse.ArgumentParser(description="Score OpsPilot and the baselines.")
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--unlock-test", action="store_true", help="prompts and tools are final")
    parser.add_argument("--systems", nargs="+", choices=SYSTEMS, default=list(SYSTEMS))
    parser.add_argument("--model", help="instead of LLM_MODEL")
    parser.add_argument(
        "--pause", type=float, default=25.0, help="seconds between runs that call the model"
    )
    parser.add_argument("--force", action="store_true", help="ignore stored answers")
    args = parser.parse_args()
    if args.split == "test" and not args.unlock_test:
        sys.exit("the test split is locked until prompts and tools are final (--unlock-test)")
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    logging.basicConfig(level=logging.WARNING)
    log.setLevel(logging.INFO)

    settings = get_settings()
    if args.model:
        settings = settings.model_copy(update={"LLM_MODEL": args.model})
    labels = load_labels(split=args.split)
    missing = [
        label.incident_id for label in labels if not snapshot_path(label.incident_id).exists()
    ]
    if missing:
        print(f"no snapshot, left out: {', '.join(missing)}\n")
        labels = [label for label in labels if label.incident_id not in missing]
    if not labels:
        sys.exit("nothing to score")
    if "opspilot" in args.systems and not isinstance(build_runbook_search(settings), RunbookStore):
        sys.exit("the agent would run without its runbook embeddings; run: uv run index-runbooks")

    answers = {
        name: answer_all(
            results_path(args.split, name, settings),
            labels,
            build_system(name, settings),
            args.force,
            0.0 if name == "rules" else args.pause,
        )
        for name in args.systems
    }
    print(f"{args.split}: {len(labels)} incidents, model {settings.LLM_MODEL}\n")
    print(score_table({name: score(labels, given) for name, given in answers.items()}))
    print()
    print(case_table(labels, answers))


if __name__ == "__main__":
    main()
