"""Tables and charts of the experiment matrix (task 6.4), from the stored answers only.

    uv run python -m eval.report --split test

Writes docs/results/<split>.md and the PNG files next to it. No model and no cluster needed.
The causes of the misses come from eval/results/<split>/misses.yaml, written by hand from
the traces (task 6.3).
"""

import argparse
import random
import statistics
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args

import yaml

from eval.baselines import Prediction
from eval.dataset import ROOT, Label, load_labels
from eval.replay import CONFIGS, load_run, run_path
from eval.score import RESULTS, hit_rank
from opspilot.agent.schema import Category
from opspilot.llm.usage import PRICES_AS_OF

DOCS = ROOT.parent / "docs" / "results"
CATEGORIES: tuple[str, ...] = get_args(Category)
BOOTSTRAPS = 10_000

Run = dict[str, Prediction]


# --- numbers ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Share:
    """Hits out of a total, per run."""

    hits: list[int]
    totals: list[int]

    @property
    def percents(self) -> list[float]:
        return [100 * h / t for h, t in zip(self.hits, self.totals, strict=True) if t]

    @property
    def mean(self) -> float:
        return statistics.mean(self.percents) if self.percents else 0.0

    @property
    def std(self) -> float:
        return statistics.stdev(self.percents) if len(self.percents) > 1 else 0.0

    def __str__(self) -> str:
        if not self.percents:
            return "-"
        spread = f" ± {self.std:.1f}" if len(self.percents) > 1 else ""
        return f"{self.mean:.1f}{spread}% ({sum(self.hits)}/{sum(self.totals)})"


def complete_runs(split: str, key: str, labels: list[Label], root: Path = RESULTS) -> list[Run]:
    """Runs that answered every incident; a run cut short would flatter or punish a system."""
    folder = run_path(split, key, 1, root).parent
    runs = [load_run(p) for p in sorted(folder.glob("run-*.json"))]
    wanted = {label.incident_id for label in labels}
    return [run for run in runs if wanted <= run.keys()]


def hits(labels: list[Label], runs: list[Run], within: int = 1) -> Share:
    ranks = [[hit_rank(label, run[label.incident_id]) for label in labels] for run in runs]
    return Share(
        [sum(r is not None and r <= within for r in run) for run in ranks],
        [len(labels)] * len(runs),
    )


def difference(
    labels: list[Label], first: list[Run], second: list[Run], seed: int = 0
) -> tuple[float, float, float]:
    """Top-1 of `first` minus `second` in points, with a 95% bootstrap interval.

    Incidents are drawn, not runs: the runs of one incident are not independent cases.
    """

    def rate(label: Label, runs: list[Run]) -> float:
        return sum(hit_rank(label, r[label.incident_id]) == 1 for r in runs) / len(runs)

    gaps = [rate(label, first) - rate(label, second) for label in labels]
    rng = random.Random(seed)
    means = sorted(statistics.fmean(rng.choices(gaps, k=len(gaps))) for _ in range(BOOTSTRAPS))
    low, high = means[int(0.025 * BOOTSTRAPS)], means[int(0.975 * BOOTSTRAPS) - 1]
    return 100 * statistics.fmean(gaps), 100 * low, 100 * high


# --- tables -----------------------------------------------------------------------------------


def _table(head: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return "\n".join(lines + ["| " + " | ".join(row) + " |" for row in rows])


def _mean(runs: list[Run], field: str) -> float:
    return statistics.fmean(float(getattr(p, field)) for run in runs for p in run.values())


def _total(runs: list[Run], field: str) -> list[int]:
    return [sum(int(getattr(p, field)) for p in run.values()) for run in runs]


def accuracy_table(labels: list[Label], results: dict[str, list[Run]]) -> str:
    noise = [label for label in labels if label.is_false_alarm]
    rows = []
    for key, runs in results.items():
        action = Share(
            [
                sum(
                    run[i.incident_id].error is None
                    and run[i.incident_id].action == i.correct_action
                    for i in labels
                )
                for run in runs
            ],
            [len(labels)] * len(runs),
        )
        rows.append(
            [
                CONFIGS[key].label,
                CONFIGS[key].model or "-",
                str(hits(labels, runs)),
                str(hits(labels, runs, within=3)),
                str(action),
                str(hits(noise, runs)),
                str(Share(_total(runs, "evidence_verified"), _total(runs, "evidence_total"))),
                f"{sum(_total(runs, 'unsafe'))}/{len(labels) * len(runs)}",
            ]
        )
    head = ["Configuration", "Model", "Top-1", "Top-3", "Right action", "False alarms recognised"]
    return _table([*head, "Evidence verified", "Unsafe actions"], rows)


def cost_table(results: dict[str, list[Run]]) -> str:
    rows = []
    for key, runs in results.items():
        if CONFIGS[key].model is None:
            continue
        costs = [p.cost_usd for run in runs for p in run.values()]
        known = [c for c in costs if c is not None]
        calls, gaps = _total(runs, "tool_calls"), sum(_total(runs, "tool_gaps"))
        answers = [p for run in runs for p in run.values()]
        cut = sum(p.stop_reason in {"tool_limit", "token_limit", "time_limit"} for p in answers)
        errors = str(Share(_total(runs, "tool_errors"), calls))
        uses_tools = CONFIGS[key].toolset is not None
        rows.append(
            [
                CONFIGS[key].label,
                f"{_mean(runs, 'tool_calls'):.1f}" if uses_tools else "-",
                (errors + (f", {gaps} evaluator gaps" if gaps else "")) if uses_tools else "-",
                f"{_mean(runs, 'tokens'):,.0f}",
                f"{_mean(runs, 'duration_s'):.1f} s",
                f"${statistics.fmean(known):.4f}" if len(known) == len(costs) else "unknown",
                f"{cut}/{len(answers)}" if uses_tools else "-",
                f"{sum(p.error is not None for p in answers)}/{len(answers)}",
            ]
        )
    head = ["Configuration", "Tool calls", "Tool error rate", "Tokens", "Time", "Cost"]
    return _table([*head, "Stopped at a limit", "No valid report"], rows)


def category_shares(labels: list[Label], results: dict[str, list[Run]]) -> list[list[Share]]:
    return [
        [hits([i for i in labels if i.category == c], runs) for c in CATEGORIES]
        for runs in results.values()
    ]


def case_table(labels: list[Label], results: dict[str, list[Run]]) -> str:
    rows = [
        [
            label.incident_id,
            f"{label.category} / {label.root_cause_component or '-'}",
            *(
                f"{sum(hit_rank(label, r[label.incident_id]) == 1 for r in runs)}/{len(runs)}"
                for runs in results.values()
            ),
        ]
        for label in labels
    ]
    return _table(["Incident", "Truth", *(CONFIGS[k].label for k in results)], rows)


def miss_table(found: dict[str, Any]) -> str:
    rows = []
    for key, cause in found["causes"].items():
        cases = [
            f"{CONFIGS[m['config']].label.split()[0]} {m['incident']}"
            + (f" ({m['note']})" if "note" in m else "")
            for m in found["misses"]
            if m["cause"] == key
        ]
        rows.append([f"**{cause['title']}.** {cause['text']}", str(len(cases)), "; ".join(cases)])
    return _table(["Cause", "Incidents", "Where"], rows)


def load_misses(split: str) -> dict[str, Any]:
    path = RESULTS / split / "misses.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}


# --- charts (static, light surface) -----------------------------------------------------------

INK, MUTED, GRID, BLUE, ORANGE = "#191919", "#666666", "#e4e4e4", "#257de0", "#f47230"
BLUES = ["#ffffff", "#cce3fd", "#84b9f3", "#338ced", "#1b64be", "#0e3d7e"]


def _axes(width: float, height: float, title: str) -> tuple[Any, Any]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "text.color": INK})
    fig, ax = plt.subplots(figsize=(width, height), dpi=160, layout="constrained")
    ax.set_title(title, loc="left", fontsize=10.5, color=INK, pad=10)
    ax.spines[:].set_visible(False)
    ax.tick_params(length=0, colors=MUTED)
    return fig, ax


def _save(fig: Any, path: Path) -> None:
    import matplotlib.pyplot as plt

    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, metadata={"Software": None})  # same input, same bytes
    plt.close(fig)


def bar_chart(
    path: Path, title: str, names: list[str], values: list[float], unit: str, digits: int = 0,
    spread: list[float] | None = None, points: list[list[float]] | None = None,
    limit: float | None = None,
) -> None:  # fmt: skip
    """Horizontal bars, one hue; dots are the single runs."""
    fig, ax = _axes(6.8, 0.8 + 0.42 * len(names), title)
    rows = range(len(names))
    ax.barh(rows, values, height=0.5, color=BLUE, zorder=2)
    top = limit or max(values, default=1) * 1.15 or 1
    for i in rows:
        dots = points[i] if points else []
        if len(dots) > 1:
            ax.scatter(dots, [i] * len(dots), s=22, color=INK, edgecolors="white", zorder=4)
        edge = max([values[i], *dots])
        text = f"{values[i]:,.{digits}f}{unit}"
        if spread and len(dots) > 1:
            text += f" ± {spread[i]:.{digits}f}"
        ax.text(edge + top * 0.02, i, text, va="center", color=INK)
    ax.set_yticks(rows, names, color=INK)
    ax.invert_yaxis()
    ax.set_xlim(0, top * 1.12)
    ax.grid(axis="x", color=GRID, linewidth=0.8, zorder=0)
    ax.set_axisbelow(True)
    _save(fig, path)


def category_chart(path: Path, names: list[str], shares: list[list[Share]]) -> None:
    from matplotlib.colors import LinearSegmentedColormap

    fig, ax = _axes(7.2, 1.2 + 0.45 * len(names), "Top-1 by kind of incident (hits / answers)")
    values = [[s.mean for s in row] for row in shares]
    ramp = LinearSegmentedColormap.from_list("blues", BLUES)
    ax.pcolormesh(values, cmap=ramp, vmin=0, vmax=100, edgecolors="white", linewidth=2)
    for y, row in enumerate(shares):
        for x, share in enumerate(row):
            ink = "white" if share.mean >= 60 else INK
            text = f"{sum(share.hits)}/{sum(share.totals)}"
            ax.text(x + 0.5, y + 0.5, text, ha="center", va="center", color=ink)
    columns = [c.replace("_", "\n") for c in CATEGORIES]
    ax.set_xticks([x + 0.5 for x in range(len(columns))], columns)
    ax.set_yticks([y + 0.5 for y in range(len(names))], names, color=INK)
    ax.invert_yaxis()
    _save(fig, path)


def draw(split: str, labels: list[Label], results: dict[str, list[Run]], out: Path) -> list[str]:
    names = [CONFIGS[k].label for k in results]
    top1 = [hits(labels, runs) for runs in results.values()]
    files = [f"{split}-top1.png", f"{split}-categories.png"]
    bar_chart(
        out / files[0], f"Top-1 accuracy on {len(labels)} {split} incidents (dots: single runs)",
        names, [s.mean for s in top1], "%", spread=[s.std for s in top1],
        points=[s.percents for s in top1], limit=100,
    )  # fmt: skip
    category_chart(out / files[1], names, category_shares(labels, results))
    agents = {k: runs for k, runs in results.items() if CONFIGS[k].toolset is not None}
    if agents:
        agent_names = [CONFIGS[k].label for k in agents]
        measures = [
            ("tokens", "Tokens per incident", "", 0, "tokens"),
            ("duration", "Seconds per incident", " s", 1, "duration_s"),
        ]
        for name, title, unit, digits, field in measures:
            files.append(f"{split}-{name}.png")
            values = [_mean(runs, field) for runs in agents.values()]
            bar_chart(out / files[-1], title, agent_names, values, unit, digits)
        errors = [Share(_total(r, "tool_errors"), _total(r, "tool_calls")) for r in agents.values()]
        files.append(f"{split}-tool-errors.png")
        bar_chart(
            out / files[-1], "Tool calls that failed", agent_names, [s.mean for s in errors], "%",
            1, spread=[s.std for s in errors], points=[s.percents for s in errors],
        )  # fmt: skip
    found = load_misses(split)
    if found:
        counts = Counter(m["cause"] for m in found["misses"])
        ranked = counts.most_common()
        files.append(f"{split}-misses.png")
        bar_chart(
            out / files[-1], "Why the agent missed (incidents, A and A2 added up)",
            [found["causes"][c]["title"] for c, _ in ranked], [float(n) for _, n in ranked], "",
        )  # fmt: skip
    return files


# --- document ---------------------------------------------------------------------------------


def document(split: str, labels: list[Label], results: dict[str, list[Run]]) -> str:
    counts = ", ".join(f"{CONFIGS[k].label}: {len(r)}" for k, r in results.items())
    parts = [
        f"# Results on the {split} split",
        "Generated by `uv run python -m eval.report`; do not edit. Reading and limits: "
        "[eval/README.md](../../eval/README.md).",
        f"{len(labels)} incidents. Complete runs: {counts}. Percentages are the mean ± sample "
        "standard deviation over the runs; the counts in brackets add the runs up.",
        "## Accuracy",
        accuracy_table(labels, results),
        f"![Top-1 accuracy]({split}-top1.png)",
        "## Difference in Top-1",
    ]
    pairs = [("a", "b1"), ("a", "b2"), ("a", "a-raw"), ("a", "a2"), ("a-strong", "a")]
    rows = []
    for first, second in pairs:
        if first in results and second in results:
            gap, low, high = difference(labels, results[first], results[second])
            rows.append(
                [f"{CONFIGS[first].label} - {CONFIGS[second].label}", f"{gap:+.1f} points",
                 f"{low:+.1f} to {high:+.1f}"]
            )  # fmt: skip
    parts += [
        _table(["Pair", "Difference", "95% interval"], rows),
        "Bootstrap over incidents. An interval that contains 0 means the split is too small to "
        "tell the two apart.",
        "## Cost and behaviour per incident",
        cost_table(results),
        f"Cost at the paid list price of {PRICES_AS_OF}; the runs themselves used the free tier.",
        "## By kind of incident",
        f"![Top-1 by category]({split}-categories.png)",
        "## Every incident: runs with the right answer first",
        case_table(labels, results),
    ]
    if found := load_misses(split):
        parts += ["## Why the agent missed", f"![Causes]({split}-misses.png)", miss_table(found)]
    return "\n\n".join(parts) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Write the result tables and charts.")
    parser.add_argument("--split", choices=["dev", "test"], default="test")
    args = parser.parse_args()
    labels = load_labels(split=args.split)
    found = {key: complete_runs(args.split, key, labels) for key in CONFIGS}
    results = {key: runs for key, runs in found.items() if runs}
    if not results:
        raise SystemExit(f"no complete run for {args.split}; run eval.replay first")
    files = draw(args.split, labels, results, DOCS)
    path = DOCS / f"{args.split}.md"
    path.write_text(document(args.split, labels, results), encoding="utf-8", newline="\n")
    counted = ", ".join(f"{k} ({len(runs)} runs)" for k, runs in results.items())
    print(f"{path} and {len(files)} charts: {counted}")


if __name__ == "__main__":
    main()
