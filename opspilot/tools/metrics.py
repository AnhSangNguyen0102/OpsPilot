"""Metric tools: golden signals, pod resources, dependency calls (plan section 3.5).

Each tool fills fixed PromQL templates with checked arguments, so the model never writes
PromQL (ADR 0003) and every number it cites comes from a recorded tool result.
"""

from datetime import datetime, timedelta

from pydantic import Field

from opspilot.tools.base import JsonObject, Tool, ToolArgs, ToolContext, round2

MIB = 1024 * 1024


def _step(window_min: int) -> str:
    """About 60 points per range query, never finer than the 15 s scrape interval."""
    return f"{max(15, window_min)}s"


def _values(
    ctx: ToolContext, promql: str, start: datetime, end: datetime, step: str
) -> list[float]:
    """Samples of a query that returns one series (an aggregate); [] when there is no data."""
    series = ctx.backend.query_range(promql, start, end, step)
    return [value for _, value in series[0].points] if series else []


def _instant(ctx: ToolContext, promql: str, at: datetime) -> float | None:
    values = _values(ctx, promql, at, at, "15s")
    return values[-1] if values else None


def _avg(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _max(values: list[float]) -> float | None:
    return max(values) if values else None


def _count(value: float | None) -> int:
    """Counter increases are extrapolated (2.97 for 3 restarts): round to whole events."""
    return round(value) if value is not None else 0


def _state_now(p95_ms: float | None, baseline_ms: float | None, error_pct: float | None) -> str:
    """The last two minutes against the baseline, in words.

    Small models misread a list of latencies: they quote p95_now_ms 9737 and call the problem
    over. The thresholds are far from the noise of a healthy ShopLite.
    """
    if p95_ms is None and error_pct is None:
        return "no traffic"
    problems = []
    if error_pct is not None and error_pct > 1:
        problems.append("failing")
    if p95_ms is not None and p95_ms > max(100.0, 3 * (baseline_ms or 0.0)):
        problems.append("slow")
    return " and ".join(problems) or "normal"


class GoldenSignalsArgs(ToolArgs):
    service: str = Field(description="ShopLite service, from the catalog.")
    window_min: int = Field(default=15, ge=1, le=180, description="Minutes before now.")


def get_service_golden_signals(ctx: ToolContext, args: GoldenSignalsArgs) -> JsonObject:
    ctx.check_service(args.service)
    end = ctx.now()
    start = end - timedelta(minutes=args.window_min)
    sel = f'service="{args.service}"'
    w = f"{args.window_min}m"
    step = _step(args.window_min)

    def p95(rate_window: str) -> str:
        return (
            "1000 * histogram_quantile(0.95, sum by (le) "
            f"(rate(http_request_duration_seconds_bucket{{{sel}}}[{rate_window}])))"
        )

    rps = _values(ctx, f"sum(rate(http_requests_total{{{sel}}}[2m]))", start, end, step)
    total = _instant(ctx, f"sum(increase(http_requests_total{{{sel}}}[{w}]))", end)

    def errors(window: str) -> str:
        return (
            f'100 * (sum(increase(http_requests_total{{{sel},status=~"5.."}}[{window}]))'
            f" or vector(0)) / sum(increase(http_requests_total{{{sel}}}[{window}]))"
        )

    errors_pct = _instant(ctx, errors(w), end)
    baseline = _instant(ctx, p95("60m"), start)
    p95_now, errors_now = _instant(ctx, p95("2m"), end), _instant(ctx, errors("2m"), end)
    result: JsonObject = {
        "service": args.service,
        "window_min": args.window_min,
        "state_now": _state_now(p95_now, baseline, errors_now),
        "requests": _count(total),
        "rps_avg": round2(_avg(rps)),
        "rps_peak": round2(_max(rps)),
        "error_rate_pct": round2(errors_pct),
        # The last two minutes. A fault that began just before the alert hardly moves the
        # window's own figures, and a blip that is over still shows in its peak.
        "rps_now": round2(rps[-1]) if rps else None,
        "error_rate_now_pct": round2(errors_now),
        "p95_now_ms": round2(p95_now),
        "p95_ms": round2(_instant(ctx, p95(w), end)),
        "p95_peak_ms": round2(_max(_values(ctx, p95("2m"), start, end, step))),
        # The hour before the window: what "normal" looked like.
        "baseline_p95_ms": round2(baseline),
    }
    if not total:
        result["note"] = "no requests recorded for this service in the window"
    return result


class PodResourcesArgs(ToolArgs):
    service: str = Field(description="ShopLite service, from the catalog.")
    window_min: int = Field(default=15, ge=1, le=180, description="Minutes before now.")


def get_pod_resources(ctx: ToolContext, args: PodResourcesArgs) -> JsonObject:
    ctx.check_service(args.service)
    end = ctx.now()
    start = end - timedelta(minutes=args.window_min)
    c = f'namespace="{ctx.catalog.namespaces[0]}",container="{args.service}"'
    w = f"{args.window_min}m"
    step = _step(args.window_min)

    mem = _values(ctx, f"max(container_memory_working_set_bytes{{{c}}})", start, end, step)
    mem_limit = _instant(
        ctx, f'max(kube_pod_container_resource_limits{{{c},resource="memory"}})', end
    )
    cpu = _values(ctx, f"sum(rate(container_cpu_usage_seconds_total{{{c}}}[2m]))", start, end, step)
    cpu_limit = _instant(ctx, f'sum(kube_pod_container_resource_limits{{{c},resource="cpu"}})', end)
    restarts = _instant(
        ctx, f"sum(increase(kube_pod_container_status_restarts_total{{{c}}}[{w}]))", end
    )
    restart_count = _instant(ctx, f"max(kube_pod_container_status_restarts_total{{{c}}})", end)
    oom = _instant(
        ctx,
        "max(max_over_time(kube_pod_container_status_last_terminated_reason"
        f'{{{c},reason="OOMKilled"}}[{w}]))',
        end,
    )
    ready = _instant(ctx, f"sum(kube_pod_container_status_ready{{{c}}})", end)

    mem_peak = _max(mem)
    cpu_avg = _avg(cpu)
    return {
        "service": args.service,
        "window_min": args.window_min,
        "mem_used_mib": round2(mem[-1] / MIB) if mem else None,
        "mem_peak_mib": round2(mem_peak / MIB) if mem_peak is not None else None,
        "mem_limit_mib": round2(mem_limit / MIB) if mem_limit else None,
        "mem_pct": round2(100 * mem_peak / mem_limit) if mem_peak and mem_limit else None,
        "cpu_avg_millicores": round2(1000 * cpu_avg) if cpu_avg is not None else None,
        "cpu_pct": round2(100 * cpu_avg / cpu_limit) if cpu_avg is not None and cpu_limit else None,
        "restarts": _count(restarts),
        "restart_count": _count(restart_count),
        "oom_killed": bool(oom),
        "ready_containers": _count(ready),
    }


class DependencyArgs(ToolArgs):
    service: str = Field(description="Calling ShopLite service, from the catalog.")
    target: str = Field(description="One of the service's dependencies listed in the catalog.")
    window_min: int = Field(default=15, ge=1, le=180, description="Minutes before now.")


def get_dependency_metrics(ctx: ToolContext, args: DependencyArgs) -> JsonObject:
    ctx.check_dependency(args.service, args.target)
    end = ctx.now()
    start = end - timedelta(minutes=args.window_min)
    sel = f'service="{args.service}",target="{args.target}"'
    w = f"{args.window_min}m"
    step = _step(args.window_min)

    def outcome_count(outcome: str) -> int:
        value = _instant(
            ctx,
            f'sum(increase(dependency_requests_total{{{sel},outcome="{outcome}"}}[{w}]))'
            " or vector(0)",
            end,
        )
        return _count(value)

    def p95(rate_window: str) -> str:
        return (
            "1000 * histogram_quantile(0.95, sum by (le) "
            f"(rate(dependency_request_duration_seconds_bucket{{{sel}}}[{rate_window}])))"
        )

    rate = _values(ctx, f"sum(rate(dependency_requests_total{{{sel}}}[2m]))", start, end, step)
    calls = _instant(ctx, f"sum(increase(dependency_requests_total{{{sel}}}[{w}]))", end)

    def errors(window: str) -> str:
        return (
            f'100 * (sum(increase(dependency_requests_total{{{sel},outcome!="ok"}}[{window}]))'
            f" or vector(0)) / sum(increase(dependency_requests_total{{{sel}}}[{window}]))"
        )

    error_pct = _instant(ctx, errors(w), end)
    baseline = _instant(ctx, p95("60m"), start)
    p95_now, errors_now = _instant(ctx, p95("2m"), end), _instant(ctx, errors("2m"), end)
    result: JsonObject = {
        "service": args.service,
        "target": args.target,
        "window_min": args.window_min,
        "state_now": _state_now(p95_now, baseline, errors_now),
        "calls": _count(calls),
        "call_rate": round2(_avg(rate)),
        "error_pct": round2(error_pct),
        "error_now_pct": round2(errors_now),
        "p95_now_ms": round2(p95_now),
        "p95_ms": round2(_instant(ctx, p95(w), end)),
        "p95_peak_ms": round2(_max(_values(ctx, p95("2m"), start, end, step))),
        "baseline_p95_ms": round2(baseline),
        "timeout_count": outcome_count("timeout"),
        # Waits for a pooled DB connection that timed out (outcome pool_timeout).
        "pool_exhausted_count": outcome_count("pool_timeout"),
    }
    if not calls:
        result["note"] = "no calls recorded from this service to this target in the window"
    return result


TOOLS = [
    Tool(
        name="get_service_golden_signals",
        description=(
            "Traffic, 5xx error rate and p95 latency of one service over the last window_min "
            'minutes, with the p95 of the hour before as a baseline. Fields with "now" cover '
            "the last 2 minutes."
        ),
        args=GoldenSignalsArgs,
        run=get_service_golden_signals,
    ),
    Tool(
        name="get_pod_resources",
        description=(
            "Memory (against its limit), CPU, restarts and OOM kills of a service's containers "
            "over the last window_min minutes."
        ),
        args=PodResourcesArgs,
        run=get_pod_resources,
    ),
    Tool(
        name="get_dependency_metrics",
        description=(
            "Calls from a service to one dependency (postgres, redis, another service, the "
            "payment provider): rate, failure share, p95 latency, timeouts and DB pool waits "
            'that timed out. Fields with "now" cover the last 2 minutes.'
        ),
        args=DependencyArgs,
        run=get_dependency_metrics,
    ),
]
