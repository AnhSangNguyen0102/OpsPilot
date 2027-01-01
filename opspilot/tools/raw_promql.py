"""query_promql_raw: the free-form query tool of the ablation (task 6.1, ADR 0003).

It replaces the three metric tools in one arm of the experiment and is not in the agent's
registry. The result is summarised per series instead of returned point by point, so the two
arms differ in who writes the query, not in how much text comes back.
"""

from datetime import timedelta

from pydantic import Field

from opspilot.backends.promql import NAME
from opspilot.tools.base import JsonObject, Tool, ToolArgs, ToolContext

MAX_SERIES = 20


class RawPromqlArgs(ToolArgs):
    promql: str = Field(min_length=1, max_length=1000, description="A PromQL expression.")
    window_min: int = Field(
        default=15, ge=1, le=180, description="Minutes before now to evaluate the query over."
    )


def _rounded(value: float) -> float:
    """Four significant digits below 1 (ratios, seconds), two decimals above."""
    return round(value, 2) if abs(value) >= 1 else float(f"{value:.4g}")


def query_promql_raw(ctx: ToolContext, args: RawPromqlArgs) -> JsonObject:
    end = ctx.now()
    found = ctx.backend.query_range(
        args.promql, end - timedelta(minutes=args.window_min), end, f"{max(15, args.window_min)}s"
    )
    found = [s for s in found if s.points]
    series = []
    for s in found[:MAX_SERIES]:
        values = [v for _, v in s.points]
        series.append(
            {
                "metric": {k: v for k, v in s.labels.items() if k != NAME},
                "last": _rounded(values[-1]),
                "min": _rounded(min(values)),
                "max": _rounded(max(values)),
                "avg": _rounded(sum(values) / len(values)),
            }
        )
    result: JsonObject = {
        "promql": args.promql,
        "window_min": args.window_min,
        "series_total": len(found),
        "series": series,
    }
    if not found:
        result["note"] = "the query returned no data"
    return result


RAW_PROMQL = Tool(
    name="query_promql_raw",
    description=(
        "Run any PromQL expression as a range query over the last window_min minutes. Returns "
        "the last, min, max and average value of every resulting series."
    ),
    args=RawPromqlArgs,
    run=query_promql_raw,
)
