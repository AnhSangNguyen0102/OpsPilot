"""Run the experiment matrix of week 6 over the recorded incidents (tasks 6.1 and 6.2).

    uv run python -m eval.replay --split dev --runs 1 --configs a
    uv run python -m eval.replay --split test --unlock-test             # the whole matrix
    uv run python -m eval.replay --split test --unlock-test --configs a2   # in a second shell

Every configuration runs `--runs` times over the split. Answers are stored per run in
eval/results/<split>/runs/, full traces (tool calls, report, verification) in eval/traces/
(local only). A stored answer is never asked for again, so an interrupted matrix continues
where it stopped. The LLM cache is off: repeated runs must be independent, and latency real.

Configurations of different models have separate quotas and can run in parallel processes.
"""

import argparse
import json
import logging
import sqlite3
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from eval.baselines import Prediction, rule_baseline
from eval.dataset import ROOT, Label, load_labels, snapshot_path
from eval.score import RESULTS, ask_alert_only, hit_by_outage, hit_rank, run_opspilot
from opspilot.agent.prompts import PROMPT_VERSION
from opspilot.agent.toolsets import PARAMETERISED, RAW_PROMQL, Toolset
from opspilot.backends.snapshot import SnapshotBackend
from opspilot.config import Settings, get_settings
from opspilot.llm.client import build_llm_client
from opspilot.llm.usage import connect
from opspilot.tools.base import ToolContext
from opspilot.tools.runbook_store import RunbookStore, build_runbook_search

TRACES = ROOT / "traces"
# One investigation makes about this many model calls; they must fit under the quota.
CALLS_PER_RUN = 5
MAX_OUTAGES = 3
PASSES = 3

log = logging.getLogger("replay")


@dataclass(frozen=True)
class Config:
    label: str
    model: str | None  # None: no model involved
    toolset: Toolset | None = None  # None: the model reads the alert only
    # Requests per minute the free tier allows.
    rpm: int = 15


LITE, OTHER, STRONG = "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-helium"
CONFIGS = {
    "b1": Config("B1 rules", None),
    "b2": Config("B2 alert only", LITE),
    "a": Config("A OpsPilot", LITE, PARAMETERISED),
    "a-raw": Config("A-raw free PromQL", LITE, RAW_PROMQL),
    "a2": Config("A2 second model", OTHER, PARAMETERISED),
    # Needs billing: the free tier allows 20 requests a day, about five investigations.
    "a-strong": Config("A-strong", STRONG, PARAMETERISED),
}
DEFAULT_CONFIGS = ["b1", "b2", "a", "a-raw", "a2"]


def run_name(key: str) -> str:
    """Folder of a configuration; the prompt version keeps old answers apart."""
    config = CONFIGS[key]
    parts = [key, config.model, PROMPT_VERSION if config.toolset else None]
    return "_".join(p for p in parts if p)


def run_path(split: str, key: str, run: int, root: Path = RESULTS) -> Path:
    return root / split / "runs" / run_name(key) / f"run-{run}.json"


def load_run(path: Path) -> dict[str, Prediction]:
    if not path.exists():
        return {}
    stored = json.loads(path.read_text(encoding="utf-8"))
    return {k: Prediction.model_validate(v) for k, v in stored.items()}


def save_run(path: Path, answers: dict[str, Prediction]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    dump = {k: answers[k].model_dump() for k in sorted(answers)}
    path.write_text(json.dumps(dump, indent=1) + "\n", encoding="utf-8")


def wait_for_quota(
    conn: sqlite3.Connection,
    model: str,
    rpm: int,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Start a run only when a whole one fits in the requests of the last minute.

    Waiting inside a run would eat the agent's own time limit.
    """
    while True:
        since = (now() - timedelta(seconds=61)).isoformat()
        [recent] = conn.execute(
            "SELECT COUNT(*) FROM llm_calls WHERE model = ? AND cached = 0 AND timestamp > ?",
            (model, since),
        ).fetchone()
        if recent + CALLS_PER_RUN <= rpm:
            return
        sleep(1.0)


def fill_run(
    path: Path,
    labels: list[Label],
    system: Callable[[SnapshotBackend, str], Prediction],
    before_each: Callable[[], None] = lambda: None,
) -> bool:
    """Answer every case that has no usable answer. False when the model API gave out."""
    answers = load_run(path)
    outages = 0
    for label in labels:
        known = answers.get(label.incident_id)
        if known is not None and not hit_by_outage(known):
            continue
        before_each()
        prediction = system(SnapshotBackend(snapshot_path(label.incident_id)), label.incident_id)
        answers[label.incident_id] = prediction
        save_run(path, answers)
        log.info(
            "%s %s: rank %s, %s%s",
            path.parent.name,
            label.incident_id,
            hit_rank(label, prediction),
            prediction.stop_reason,
            f", error: {prediction.error[:120]}" if prediction.error else "",
        )
        outages = outages + 1 if hit_by_outage(prediction) else 0
        if outages == MAX_OUTAGES:
            log.error("%d outages in a row, probably the daily quota: run again later", outages)
            return False
    return not any(hit_by_outage(answers[label.incident_id]) for label in labels)


def run_config(key: str, split: str, runs: int, labels: list[Label], settings: Settings) -> bool:
    config = CONFIGS[key]
    if config.model is None:  # deterministic: once is enough
        return fill_run(
            run_path(split, key, 1), labels, lambda backend, _: rule_baseline(ToolContext(backend))
        )
    model = config.model
    settings = settings.model_copy(update={"LLM_MODEL": model, "LLM_CACHE_ENABLED": False})
    llm = build_llm_client(settings)
    usage = connect(settings.LLM_DB_PATH)
    complete = True
    for run in range(1, runs + 1):
        traces = TRACES / split / run_name(key) / f"run-{run}"

        def system(backend: SnapshotBackend, name: str, traces: Path = traces) -> Prediction:
            if config.toolset is None:
                return ask_alert_only(backend, llm, settings)
            trace = traces / f"{name}.json"
            return run_opspilot(backend, llm, settings, config.toolset, trace)

        done = False
        for _ in range(PASSES):  # the later passes only repeat what an outage hit
            done = fill_run(
                run_path(split, key, run),
                labels,
                system,
                lambda: wait_for_quota(usage, model, config.rpm),
            )
            if done:
                break
        complete = complete and done
        if not done:
            break
    return complete


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the experiment matrix on snapshots.")
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--unlock-test", action="store_true", help="prompts and tools are final")
    parser.add_argument("--configs", nargs="+", choices=list(CONFIGS), default=DEFAULT_CONFIGS)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    if args.split == "test" and not args.unlock_test:
        sys.exit("the test split is locked until prompts and tools are final (--unlock-test)")
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s")
    log.setLevel(logging.INFO)

    settings = get_settings()
    labels = load_labels(split=args.split)
    missing = [i.incident_id for i in labels if not snapshot_path(i.incident_id).exists()]
    if missing:
        sys.exit(f"no snapshot for {', '.join(missing)}")
    if not isinstance(build_runbook_search(settings), RunbookStore):
        sys.exit("the agent would run without its runbook embeddings; run: uv run index-runbooks")
    incomplete = [
        key for key in args.configs if not run_config(key, args.split, args.runs, labels, settings)
    ]
    if incomplete:
        sys.exit(f"incomplete: {', '.join(incomplete)}")


if __name__ == "__main__":
    main()
