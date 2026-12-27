"""TelemetryBackend over the running cluster: Prometheus, Loki and the Kubernetes API (task 3.2).

Prometheus and Loki are reached at PROMETHEUS_URL / LOKI_URL when set (in the cluster),
otherwise through the API server's service proxy with the current kubeconfig (OpsPilot on
the host next to k3d), so no port-forward is needed.
"""

import json
import math
import re
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import urllib3
from kubernetes import client as k8s
from kubernetes.client.exceptions import ApiException

from opspilot.backends.base import (
    BackendError,
    BackendTimeout,
    DeployEvent,
    K8sEvent,
    LogLine,
    Series,
)
from opspilot.config import Settings
from opspilot.kube import is_timeout, load_api_client, service_client

REVISION_ANNOTATION = "deployment.kubernetes.io/revision"
# Set on a ReplicaSet that the Deployment reused for a later revision (a rollback, or the
# same bad release applied again): its creationTimestamp is then the first rollout's.
REVISION_HISTORY_ANNOTATION = "deployment.kubernetes.io/revision-history"
# Loki passes results between its components as one gRPC message of at most 4 MiB, and a
# larger one hangs the query instead of failing it. ShopLite tracebacks reach 15 KB a line:
# 200 of them stay below the limit, 500 do not.
LOG_PAGE_LINES = 200
SCALED_UP = re.compile(r"Scaled up replica set (\S+)")
# Container states that mean a pod cannot run, worth reporting even without an Event.
FAILING_WAIT_REASONS = frozenset(
    {
        "CrashLoopBackOff",
        "ImagePullBackOff",
        "ErrImagePull",
        "CreateContainerConfigError",
        "CreateContainerError",
        "InvalidImageName",
    }
)


def _utc(ts: datetime) -> datetime:
    return ts.astimezone(UTC) if ts.tzinfo else ts.replace(tzinfo=UTC)


def _service_target(spec: str) -> tuple[str, str, int]:
    """'namespace/service:port' -> (namespace, service, port)."""
    namespace, rest = spec.split("/", 1)
    service, port = rest.rsplit(":", 1)
    return namespace, service, int(port)


class LiveBackend:
    def __init__(
        self,
        prometheus: httpx.Client,
        loki: httpx.Client,
        api: k8s.ApiClient,
        timeout_s: float = 10.0,
    ) -> None:
        self._prometheus = prometheus
        self._loki = loki
        self._core = k8s.CoreV1Api(api)
        self._apps = k8s.AppsV1Api(api)
        self._timeout_s = timeout_s

    @classmethod
    def from_settings(cls, settings: Settings) -> "LiveBackend":
        api = load_api_client()
        timeout = settings.TELEMETRY_TIMEOUT_S

        def http(url: str | None, service: str) -> httpx.Client:
            if url:
                return httpx.Client(base_url=url, timeout=timeout)
            return service_client(api, *_service_target(service), timeout_s=timeout)

        return cls(
            prometheus=http(settings.PROMETHEUS_URL, settings.PROMETHEUS_SERVICE),
            loki=http(settings.LOKI_URL, settings.LOKI_SERVICE),
            api=api,
            timeout_s=timeout,
        )

    def now(self) -> datetime:
        return datetime.now(UTC)

    # --- HTTP sources -------------------------------------------------------------------

    def _get(self, client: httpx.Client, source: str, path: str, params: dict[str, Any]) -> Any:
        try:
            resp = client.get(path, params=params)
        except httpx.TimeoutException as exc:
            raise BackendTimeout(f"{source} did not answer within {self._timeout_s:g} s") from exc
        except httpx.HTTPError as exc:
            raise BackendError(f"{source} unreachable: {exc}") from exc
        try:
            body = resp.json()
        except ValueError:
            body = None
        if resp.status_code != 200 or not isinstance(body, dict) or body.get("status") != "success":
            detail = body.get("error") if isinstance(body, dict) else resp.text[:200]
            raise BackendError(f"{source} returned {resp.status_code}: {detail}")
        return body["data"]

    def query_range(
        self, promql: str, start: datetime, end: datetime, step: str = "15s"
    ) -> list[Series]:
        data = self._get(
            self._prometheus,
            "Prometheus",
            "/api/v1/query_range",
            {"query": promql, "start": start.timestamp(), "end": end.timestamp(), "step": step},
        )
        series = []
        for item in data.get("result", []):
            points = [
                (datetime.fromtimestamp(float(ts), UTC), float(value))
                for ts, value in item.get("values", [])
            ]
            series.append(
                Series(
                    labels=item.get("metric", {}),
                    points=[(ts, v) for ts, v in points if math.isfinite(v)],
                )
            )
        return series

    def raw_samples(self, selector: str, start: datetime, end: datetime) -> list[Series]:
        """Samples as scraped, with their own timestamps (for eval/record.py)."""
        seconds = max(1, math.ceil((end - start).total_seconds()))
        data = self._get(
            self._prometheus,
            "Prometheus",
            "/api/v1/query",
            {"query": f"{selector}[{seconds}s]", "time": end.timestamp()},
        )
        return [
            Series(
                labels=item["metric"],
                points=[
                    (datetime.fromtimestamp(float(ts), UTC), float(v))
                    for ts, v in item.get("values", [])
                    if math.isfinite(float(v)) and float(ts) >= start.timestamp()
                ],
            )
            for item in data.get("result", [])
        ]

    def query_logs(
        self, logql: str, start: datetime, end: datetime, limit: int = 100
    ) -> list[LogLine]:
        """Read newest first, in pages of LOG_PAGE_LINES (see there), without duplicates."""
        lines: list[LogLine] = []
        seen: set[tuple[str, str, str]] = set()
        start_ns, end_ns = int(start.timestamp() * 1e9), int(end.timestamp() * 1e9)
        while len(lines) < limit:
            page_size = min(LOG_PAGE_LINES, limit)
            data = self._get(
                self._loki,
                "Loki",
                "/loki/api/v1/query_range",
                {
                    "query": logql,
                    "start": start_ns,
                    "end": end_ns,
                    "limit": page_size,
                    "direction": "backward",
                },
            )
            page = [
                (ns, stream.get("stream", {}), line)
                for stream in data.get("result", [])
                for ns, line in stream.get("values", [])
            ]
            fresh = 0
            for ns, labels, line in page:
                key = (ns, json.dumps(labels, sort_keys=True), line)
                if key in seen:
                    continue
                seen.add(key)
                fresh += 1
                ts = datetime.fromtimestamp(int(ns) / 1e9, UTC)
                lines.append(LogLine(ts=ts, labels=labels, line=line))
            if len(page) < page_size or not fresh:
                break
            # `end` is exclusive: +1 ns reads the oldest timestamp again, so that lines
            # sharing it are not lost at the page border; `seen` drops the repeats.
            end_ns = min(int(ns) for ns, _, _ in page) + 1
        lines.sort(key=lambda entry: entry.ts, reverse=True)
        return lines[:limit]

    # --- Kubernetes API -----------------------------------------------------------------

    def _k8s(self, what: str, call: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Call the Kubernetes client; its objects are handled as Any (optional fields)."""
        try:
            return call(*args, _request_timeout=self._timeout_s, **kwargs)
        except ApiException as exc:
            raise BackendError(f"Kubernetes API, {what}: {exc.status} {exc.reason}") from exc
        except urllib3.exceptions.HTTPError as exc:
            if is_timeout(exc):
                raise BackendTimeout(f"Kubernetes API, {what}: no answer in time") from exc
            raise BackendError(f"Kubernetes API unreachable: {exc}") from exc

    def k8s_events(self, namespace: str, since: datetime) -> list[K8sEvent]:
        events = self._k8s(
            "events",
            self._core.list_namespaced_event,
            namespace,
            field_selector="type=Warning",
        )
        found = []
        for ev in events.items:
            ts = ev.last_timestamp or ev.event_time or ev.metadata.creation_timestamp
            if ts is None or _utc(ts) < since:
                continue
            found.append(
                K8sEvent(
                    ts=_utc(ts),
                    kind=ev.involved_object.kind or "",
                    name=ev.involved_object.name or "",
                    reason=ev.reason or "",
                    message=(ev.message or "").strip(),
                    type="Warning",
                    count=ev.count or 1,
                    source="event",
                )
            )
        pods = self._k8s("pods", self._core.list_namespaced_pod, namespace)
        for pod in pods.items:
            found.extend(self._container_failures(pod, since))
        found.sort(key=lambda e: e.ts, reverse=True)
        return found

    def _container_failures(self, pod: Any, since: datetime) -> list[K8sEvent]:
        failures = []
        for status in pod.status.container_statuses or []:
            restarts = status.restart_count or 0
            last = status.last_state.terminated if status.last_state else None
            if (
                last is not None
                and last.reason != "Completed"
                and last.finished_at
                and _utc(last.finished_at) >= since
            ):
                failures.append(
                    K8sEvent(
                        ts=_utc(last.finished_at),
                        kind="Pod",
                        name=pod.metadata.name,
                        reason=last.reason or "Error",
                        message=(
                            f"container {status.name} terminated with exit code "
                            f"{last.exit_code}; {restarts} restarts so far"
                        ),
                        type="Warning",
                        count=1,
                        source="pod_status",
                    )
                )
            waiting = status.state.waiting if status.state else None
            if waiting is not None and waiting.reason in FAILING_WAIT_REASONS:
                failures.append(
                    K8sEvent(
                        # A waiting state has no timestamp: it holds now.
                        ts=self.now(),
                        kind="Pod",
                        name=pod.metadata.name,
                        reason=waiting.reason,
                        message=f"container {status.name}: {(waiting.message or '').strip()}",
                        type="Warning",
                        count=1,
                        source="pod_status",
                    )
                )
        return failures

    def deploy_history(self, namespace: str, since: datetime) -> list[DeployEvent]:
        deployments = {
            d.metadata.name: d
            for d in self._k8s(
                "deployments", self._apps.list_namespaced_deployment, namespace
            ).items
        }
        rolled_out = self._scale_up_times(namespace)
        by_deployment: dict[str, list[Any]] = defaultdict(list)
        for rs in self._k8s("replicasets", self._apps.list_namespaced_replica_set, namespace).items:
            owner = next(
                (o.name for o in rs.metadata.owner_references or [] if o.kind == "Deployment"),
                None,
            )
            annotations = rs.metadata.annotations or {}
            if owner is not None and REVISION_ANNOTATION in annotations:
                by_deployment[owner].append(rs)

        history = []
        for name, replica_sets in by_deployment.items():
            replica_sets.sort(key=lambda rs: int(rs.metadata.annotations[REVISION_ANNOTATION]))
            deployment = deployments.get(name)
            current_revision = None
            if deployment is not None:
                current_revision = (deployment.metadata.annotations or {}).get(REVISION_ANNOTATION)
            # Every revision each ReplicaSet has served, not only the latest: a rollback
            # renumbers the good ReplicaSet (18 becomes 20), which must still be found as
            # what ran before revision 19.
            served = {number: rs for rs in replica_sets for number in _revisions(rs)}
            for rs in replica_sets:
                revision = int(rs.metadata.annotations[REVISION_ANNOTATION])
                image, env, memory_limit = _release(rs, name)
                before = max((n for n in served if n < revision), default=None)
                old_image, old_env, old_memory_limit = (
                    _release(served[before], name) if before is not None else (None, None, None)
                )
                current = str(revision) == current_revision
                event = DeployEvent(
                    ts=_rollout_time(rs, rolled_out),
                    deployment=name,
                    revision=revision,
                    image=image,
                    env=env,
                    memory_limit=memory_limit,
                    previous_revision=before,
                    previous_image=old_image,
                    previous_env=old_env,
                    previous_memory_limit=old_memory_limit,
                    replicas=rs.status.replicas or 0,
                    desired_replicas=(
                        deployment.spec.replicas if current and deployment is not None else None
                    ),
                    current=current,
                )
                if current or event.ts >= since:
                    history.append(event)
        history.sort(key=lambda e: (e.ts, e.revision), reverse=True)
        return history

    def _scale_up_times(self, namespace: str) -> dict[str, datetime]:
        """Latest "Scaled up replica set X" event time per ReplicaSet name.

        Events live one hour by default, which covers the windows the agent asks about.
        """
        events = self._k8s(
            "events",
            self._core.list_namespaced_event,
            namespace,
            field_selector="reason=ScalingReplicaSet",
        )
        times: dict[str, datetime] = {}
        for ev in events.items:
            match = SCALED_UP.match(ev.message or "")
            ts = ev.last_timestamp or ev.event_time or ev.metadata.creation_timestamp
            if match and ts is not None:
                name = match.group(1)
                times[name] = max(times.get(name, _utc(ts)), _utc(ts))
        return times


def _rollout_time(rs: Any, scaled_up: dict[str, datetime]) -> datetime:
    """When the Deployment last rolled out to this ReplicaSet.

    creationTimestamp is right for a ReplicaSet used once. A reused one keeps its old
    creationTimestamp: take its latest scale-up event, else the last time the controller
    changed it (managedFields; that may be a later scale-down, but never too early).
    """
    created = _utc(rs.metadata.creation_timestamp)
    if rs.metadata.name in scaled_up:
        return max(created, scaled_up[rs.metadata.name])
    if REVISION_HISTORY_ANNOTATION not in (rs.metadata.annotations or {}):
        return created
    touched = [
        _utc(m.time)
        for m in rs.metadata.managed_fields or []
        if m.time is not None and m.subresource != "status"
    ]
    return max([created, *touched])


def _revisions(rs: Any) -> list[int]:
    """The ReplicaSet's current revision and the earlier ones it was reused from."""
    annotations = rs.metadata.annotations
    earlier = (annotations.get(REVISION_HISTORY_ANNOTATION) or "").split(",")
    return [int(annotations[REVISION_ANNOTATION]), *(int(n) for n in earlier if n.strip())]


def _release(rs: Any, deployment: str) -> tuple[str, dict[str, str], str | None]:
    """Image, literal env values and memory limit a ReplicaSet runs."""
    container = _main_container(rs.spec.template.spec.containers, deployment)
    limits = (container.resources.limits or {}) if container.resources else {}
    env = {e.name: e.value for e in container.env or [] if e.value is not None}
    return container.image, env, limits.get("memory")


def _main_container(containers: list[Any], deployment: str) -> Any:
    """The container named like its Deployment (ShopLite chart), else the first one."""
    return next((c for c in containers if c.name == deployment), containers[0])
