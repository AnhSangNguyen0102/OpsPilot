"""Kubernetes tools: Warning events and deploy history (plan section 3.5)."""

from datetime import timedelta

from pydantic import Field

from opspilot.tools.base import JsonObject, Tool, ToolArgs, ToolContext

MAX_EVENTS = 30
MAX_MESSAGE_CHARS = 300


def _belongs_to(object_name: str, service: str) -> bool:
    """Deployment `orders`, ReplicaSet `orders-57bb8fcb5f`, Pod `orders-57bb8fcb5f-7wh7g`."""
    return object_name == service or object_name.startswith(f"{service}-")


class K8sEventsArgs(ToolArgs):
    namespace: str = Field(default="shoplite", description="Namespace, from the catalog.")
    service: str | None = Field(
        default=None, description="Only objects of this service; all when omitted."
    )
    window_min: int = Field(default=30, ge=1, le=360, description="Minutes before now.")


def get_k8s_events(ctx: ToolContext, args: K8sEventsArgs) -> JsonObject:
    ctx.check_namespace(args.namespace)
    if args.service is not None:
        ctx.check_service(args.service)
    since = ctx.now() - timedelta(minutes=args.window_min)
    everything = events = ctx.backend.k8s_events(args.namespace, since)
    if args.service is not None:
        service = args.service
        events = [e for e in events if _belongs_to(e.name, service)]
    shown = events[:MAX_EVENTS]
    result: JsonObject = {
        "namespace": args.namespace,
        "service": args.service,
        "window_min": args.window_min,
        "total": len(events),
        "events": [
            {
                "ts": e.ts.isoformat(),
                "object": f"{e.kind}/{e.name}",
                "reason": e.reason,
                "message": e.message[:MAX_MESSAGE_CHARS],
                "count": e.count,
                "source": e.source,
            }
            for e in shown
        ],
    }
    hidden = len(everything) - len(events)
    if hidden:
        result["note"] = f"{hidden} more events of other services; omit service to see them"
    return result


class RecentDeploysArgs(ToolArgs):
    namespace: str = Field(default="shoplite", description="Namespace, from the catalog.")
    window_min: int = Field(default=60, ge=1, le=1440, description="Minutes before now.")


def _changes(
    env: dict[str, str],
    previous_env: dict[str, str] | None,
    memory: str | None,
    previous_memory: str | None,
) -> list[str]:
    if previous_env is None:
        return []
    changed = []
    for name in sorted(env.keys() | previous_env.keys()):
        old, new = previous_env.get(name), env.get(name)
        if old != new:
            changed.append(f"env {name}: {old!r} -> {new!r}")
    if memory != previous_memory:
        changed.append(f"memory limit: {previous_memory} -> {memory}")
    return changed


def get_recent_deploys(ctx: ToolContext, args: RecentDeploysArgs) -> JsonObject:
    ctx.check_namespace(args.namespace)
    since = ctx.now() - timedelta(minutes=args.window_min)
    history = ctx.backend.deploy_history(args.namespace, since)
    rollouts = [
        {
            "ts": d.ts.isoformat(),
            "deployment": d.deployment,
            "revision": d.revision,
            "old_image": d.previous_image,
            "new_image": d.image,
            "other_changes": _changes(
                d.env, d.previous_env, d.memory_limit, d.previous_memory_limit
            ),
        }
        for d in history
        if d.ts >= since
    ]
    current = [
        {
            "deployment": d.deployment,
            "revision": d.revision,
            "image": d.image,
            "desired_replicas": d.desired_replicas,
            "pods": d.replicas,
        }
        for d in sorted(history, key=lambda d: d.deployment)
        if d.current
    ]
    result: JsonObject = {
        "namespace": args.namespace,
        "window_min": args.window_min,
        "rollouts": rollouts,
        "current": current,
    }
    notes = [] if rollouts else ["no new revision of any Deployment in the window"]
    stopped = [c["deployment"] for c in current if c["desired_replicas"] == 0]
    if stopped:
        notes.append(f"desired_replicas is 0, so nothing runs: {', '.join(map(str, stopped))}")
    if notes:
        result["note"] = "; ".join(notes)
    return result


TOOLS = [
    Tool(
        name="get_k8s_events",
        description=(
            "Kubernetes Warning events (BackOff, Failed, Unhealthy, FailedScheduling...) and "
            "container failures read from pod status (OOMKilled, CrashLoopBackOff, "
            "ImagePullBackOff), newest first, optionally for one service."
        ),
        args=K8sEventsArgs,
        run=get_k8s_events,
    ),
    Tool(
        name="get_recent_deploys",
        description=(
            "Deployment rollouts in the window (old and new image, changed env vars and memory "
            "limit) and the current revision, desired replicas and pod count of every "
            "Deployment."
        ),
        args=RecentDeploysArgs,
        run=get_recent_deploys,
    ),
]
