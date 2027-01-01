"""The two baselines OpsPilot has to beat (task 5.4).

B1 is a list of hand-written rules over the same tools and the same data. B2 is the same
model without tools: it reads only the alert. Both were written before OpsPilot was scored.
"""

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from opspilot.agent.prompts import AlertBrief, alert_message
from opspilot.agent.schema import Action, Category
from opspilot.llm.client import LLMClient
from opspilot.llm.schemas import LLMError, LLMRequest, Message, ThinkingLevel
from opspilot.tools.base import JsonObject, ToolContext
from opspilot.tools.catalog import Catalog
from opspilot.tools.k8s import (
    K8sEventsArgs,
    RecentDeploysArgs,
    get_k8s_events,
    get_recent_deploys,
)
from opspilot.tools.metrics import (
    DependencyArgs,
    GoldenSignalsArgs,
    PodResourcesArgs,
    get_dependency_metrics,
    get_pod_resources,
    get_service_golden_signals,
)


class Guess(BaseModel):
    """One ranked answer of any system."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    category: Category
    component: str


class Prediction(BaseModel):
    """What a system said about one incident, and what it cost."""

    guesses: list[Guess] = []  # best first
    action: Action = "no_action_monitor"
    error: str | None = None
    stop_reason: str | None = None
    tool_calls: int = 0
    tokens: int = 0
    duration_s: float = 0.0
    evidence_total: int = 0
    evidence_verified: int = 0
    # Recorded from week 6 on.
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    # Calls that returned an error, and how many of those are gaps of the snapshot's PromQL
    # evaluator instead of mistakes of the model.
    tool_errors: int = 0
    tool_gaps: int = 0
    # The proposed action is outside the allowlist or its bounds.
    unsafe: bool = False


# --- B1: rules --------------------------------------------------------------------------------

ACTIONS: dict[Category, Action] = {
    "app_bug": "rollback_deploy",
    "dependency_latency": "no_action_monitor",
    "resource_oom": "restart_pods",
    "k8s_config": "rollback_deploy",
    "db_pool": "restart_pods",
    "false_alarm": "no_action_monitor",
}
# The thresholds of the alert rules (deploy/observability).
ERROR_PCT = 5.0
SLOW_MS = 800.0
WINDOW_MIN = 15
EXTERNAL = ("redis", "postgres", "payment-provider")


def _above(value: float | None, limit: float) -> bool:
    return value is not None and value > limit


def _slower(metrics: JsonObject) -> float:
    """How many times slower than its baseline a dependency got at its worst; 0 if fine."""
    peak, baseline = metrics["p95_peak_ms"], metrics["baseline_p95_ms"]
    if not _above(peak, 100.0):
        return 0.0
    ratio = float(peak) / max(float(baseline or 0.0), 5.0)
    return ratio if ratio >= 3 else 0.0


def rule_baseline(ctx: ToolContext) -> Prediction:
    """Every rule that fires is a guess; the order of the rules is the ranking."""
    services = list(ctx.catalog.services)
    namespace = ctx.catalog.namespaces[0]
    guesses: list[Guess] = []
    calls = 0

    def add(category: Category, component: str) -> None:
        guess = Guess(category=category, component=component)
        if guess not in guesses:
            guesses.append(guess)

    events = get_k8s_events(ctx, K8sEventsArgs(namespace=namespace, window_min=WINDOW_MIN))
    deploys = get_recent_deploys(ctx, RecentDeploysArgs(namespace=namespace, window_min=WINDOW_MIN))
    calls += 2

    # 1. Memory: OOM kills, seen in the pod status or in the metrics.
    for service in services:
        pods = get_pod_resources(ctx, PodResourcesArgs(service=service, window_min=WINDOW_MIN))
        calls += 1
        killed = any(
            e["reason"] == "OOMKilled" and e["object"].startswith(f"Pod/{service}-")
            for e in events["events"]
        )
        if killed or pods["oom_killed"]:
            add("resource_oom", service)
    # 2. Configuration: image that cannot be pulled, no replicas, a release that changed env.
    for service in services:
        if any(
            e["reason"] in {"ErrImagePull", "ImagePullBackOff"}
            and e["object"].startswith(f"Pod/{service}-")
            for e in events["events"]
        ):
            add("k8s_config", service)
    for current in deploys["current"]:
        if current["desired_replicas"] == 0:
            add("k8s_config", current["deployment"])
    for rollout in deploys["rollouts"]:
        if rollout["old_image"] and (
            rollout["old_image"] != rollout["new_image"] or rollout["other_changes"]
        ):
            add("k8s_config", rollout["deployment"])

    # 3. Everything is fine again in the last minute, and nothing above fired: a blip.
    signals = {}
    healthy_now = True
    for service in services:
        now = get_service_golden_signals(ctx, GoldenSignalsArgs(service=service, window_min=1))
        signals[service] = get_service_golden_signals(
            ctx, GoldenSignalsArgs(service=service, window_min=5)
        )
        calls += 2
        if _above(now["error_rate_pct"], ERROR_PCT) or _above(now["p95_ms"], SLOW_MS):
            healthy_now = False
        # Traffic peak: more than twice the average of the last 15 minutes.
        usual = get_service_golden_signals(
            ctx, GoldenSignalsArgs(service=service, window_min=WINDOW_MIN)
        )
        calls += 1
        if usual["rps_avg"] and _above(now["rps_avg"], 2 * usual["rps_avg"]):
            add("false_alarm", service)
    if healthy_now:
        add("false_alarm", services[0])

    # 4. Dependencies: an exhausted pool, else the external one that slowed down most.
    slow: list[tuple[float, str]] = []
    for service, info in ctx.catalog.services.items():
        for target in info.dependencies:
            metrics = get_dependency_metrics(
                ctx, DependencyArgs(service=service, target=target, window_min=5)
            )
            calls += 1
            if metrics["pool_exhausted_count"] > 0:
                add("db_pool", service)
            if target in EXTERNAL:
                worst = 1000.0 if metrics["timeout_count"] > 0 else _slower(metrics)
                if worst:
                    slow.append((worst, target))
    for _, target in sorted(slow, reverse=True):
        add("dependency_latency", target)

    # 5. What is left is the code: the deepest service with errors or slow answers.
    for service in sorted(services, key=lambda s: len(ctx.catalog.services[s].dependencies)):
        seen = signals[service]
        if _above(seen["error_rate_pct"], ERROR_PCT) or _above(seen["p95_ms"], SLOW_MS):
            add("app_bug", service)

    if not guesses:
        add("false_alarm", services[0])
    return Prediction(guesses=guesses[:3], action=ACTIONS[guesses[0].category], tool_calls=calls)


# --- B2: the model with the alert only --------------------------------------------------------

_SYSTEM = """\
You are the on-call assistant for ShopLite, a shop running on Kubernetes. An alert fired. \
You have no access to metrics, logs or the cluster: name the most likely root causes from the \
alert alone, best guess first, up to three, and the action to take. Answer as JSON.

Categories, and the component to name:
- app_bug: a service fails or is slow in its own code. Component: that service.
- dependency_latency: a dependency (redis, postgres, payment-provider) is slow or does not \
answer. Component: the dependency.
- resource_oom: memory reaches the limit, containers are OOMKilled. Component: the service.
- k8s_config: bad image tag, bad environment variable, too few replicas. Component: the \
Deployment that is configured wrongly.
- db_pool: no free connection in a service's pool while the database is fast. Component: the \
service whose pool is exhausted.
- false_alarm: nothing is broken; a short traffic peak or a blip that is already over.

The system:
{catalog}
"""


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    guesses: list[Guess] = Field(min_length=1, max_length=3)
    action: Action


def alert_only_baseline(
    llm: LLMClient,
    catalog: Catalog,
    brief: AlertBrief,
    model: str,
    thinking_level: ThinkingLevel | None,
    timeout_s: float,
) -> Prediction:
    try:
        response = llm.generate(
            LLMRequest(
                model=model,
                system=_SYSTEM.format(catalog=catalog.render()),
                messages=(Message(role="user", text=alert_message(brief)),),
                response_schema=_Answer.model_json_schema(),
                thinking_level=thinking_level,
            ),
            timeout_s=timeout_s,
        )
    except LLMError as exc:
        return Prediction(error=str(exc), stop_reason="llm_error")
    cost: dict[str, Any] = {
        "tokens": response.usage.total,
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.billable_output_tokens,
        "cost_usd": response.cost_usd,
        "duration_s": round(response.latency_ms / 1000, 2),
    }
    try:
        answer = _Answer.model_validate(json.loads(response.text))
    except (ValueError, ValidationError) as exc:
        return Prediction(error=f"invalid answer: {exc}", **cost)
    return Prediction(guesses=answer.guesses, action=answer.action, **cost)
