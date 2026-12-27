"""Labels and snapshots of the evaluation set (task 5.3), and the check that they match.

A label is written before any agent sees the incident and is not changed afterwards. The
snapshot of label `<id>` is eval/snapshots/<id>.sqlite; those files stay out of git.

    uv run python -m eval.dataset          # integrity check
"""

import sys
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict

from faults.catalog import Action, Category, load_catalog
from opspilot.backends.snapshot import SnapshotBackend
from opspilot.tools.catalog import load_catalog as load_tool_catalog

ROOT = Path(__file__).parent
LABELS = ROOT / "labels"
SNAPSHOTS = ROOT / "snapshots"

Split = Literal["dev", "test"]


class Label(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    incident_id: str
    split: Split
    # Entry of faults/catalog.yaml that produces the incident.
    scenario: str
    category: Category
    # The component to blame. For a false alarm there is none.
    root_cause_component: str | None
    root_cause_reason: str
    is_false_alarm: bool
    correct_action: Action


def load_labels(directory: Path = LABELS, split: Split | None = None) -> list[Label]:
    labels = [
        Label.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        for path in sorted(directory.glob("*.yaml"))
    ]
    return [label for label in labels if split is None or label.split == split]


def snapshot_path(incident_id: str, directory: Path = SNAPSHOTS) -> Path:
    return directory / f"{incident_id}.sqlite"


def label_problems(directory: Path = LABELS) -> list[str]:
    """Labels that contradict themselves or the fault catalog."""
    problems = []
    scenarios = load_catalog()
    tools = load_tool_catalog()
    components = {*tools.services, *tools.dependencies}
    seen: dict[str, str] = {}
    for path in sorted(directory.glob("*.yaml")):
        label = Label.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        name = path.stem
        if label.incident_id != name:
            problems.append(f"{name}: incident_id is {label.incident_id!r}")
        if label.scenario in seen:
            problems.append(f"{name}: same scenario as {seen[label.scenario]}")
        seen[label.scenario] = name
        scenario = scenarios.get(label.scenario)
        if scenario is None:
            problems.append(f"{name}: unknown scenario {label.scenario!r}")
        elif (scenario.category, scenario.expected_action) != (
            label.category,
            label.correct_action,
        ):
            problems.append(f"{name}: category or action differs from the scenario")
        if label.is_false_alarm != (label.category == "false_alarm"):
            problems.append(f"{name}: is_false_alarm contradicts the category")
        if label.is_false_alarm != (label.root_cause_component is None):
            problems.append(f"{name}: only a false alarm has no root_cause_component")
        elif label.root_cause_component and label.root_cause_component not in components:
            problems.append(f"{name}: unknown component {label.root_cause_component!r}")
    return problems


def snapshot_problems(labels: Path = LABELS, snapshots: Path = SNAPSHOTS) -> list[str]:
    """Labels without a snapshot, snapshots without a label, snapshots that lack data."""
    wanted = {path.stem for path in labels.glob("*.yaml")}
    present = {path.stem for path in snapshots.glob("*.sqlite")}
    problems = [f"{name}: no snapshot" for name in sorted(wanted - present)]
    problems += [f"{name}: snapshot without a label" for name in sorted(present - wanted)]
    for name in sorted(wanted & present):
        backend = SnapshotBackend(snapshot_path(name, snapshots))
        if backend.meta.incident_id != name:
            problems.append(f"{name}: recorded as {backend.meta.incident_id}")
        names = {s.labels.get("__name__") for s in backend.series if len(s.ts)}
        missing = {"http_requests_total", "container_memory_working_set_bytes"} - names
        if missing:
            problems.append(f"{name}: no samples of {', '.join(sorted(missing))}")
        if not any(d.current for d in backend.deploys):
            problems.append(f"{name}: no deploy history")
    return problems


def main() -> None:
    labels = load_labels()
    problems = [*label_problems(), *snapshot_problems()]
    for problem in problems:
        print(problem)
    dev = sum(label.split == "dev" for label in labels)
    print(f"{len(labels)} labels ({dev} dev, {len(labels) - dev} test), {len(problems)} problems")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
