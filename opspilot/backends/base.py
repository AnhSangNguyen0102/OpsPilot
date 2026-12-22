"""Where the agent's tools get their data from (plan section 3.4).

Tools depend only on `TelemetryBackend`. `LiveBackend` (backends/live.py) asks the real
cluster; `SnapshotBackend` (week 5) replays what was recorded, with the clock frozen at
the alert. Tools never call datetime.now(): they ask the backend.

The types below are the whole contract between the two: raw enough to record and replay
unchanged, already parsed so the tools need no knowledge of Prometheus or Loki formats.
"""

from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict


class BackendError(RuntimeError):
    """A data source answered with an error or could not be reached."""


class BackendTimeout(BackendError):
    """A data source did not answer in time."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class Series(_Frozen):
    """One Prometheus time series of a range query. NaN and infinite samples are dropped."""

    labels: dict[str, str]
    points: list[tuple[datetime, float]]


class LogLine(_Frozen):
    ts: datetime
    labels: dict[str, str]
    # The container's own output, unchanged (JSON for ShopLite).
    line: str


class K8sEvent(_Frozen):
    ts: datetime
    kind: str  # kind of the object the event is about: Pod, Deployment, ReplicaSet...
    name: str  # name of that object
    reason: str  # OOMKilled, BackOff, Failed, FailedScheduling, Unhealthy...
    message: str
    type: Literal["Warning", "Normal"]
    count: int
    # "event": a Kubernetes Event. "pod_status": read from a container status, because
    # the kubelet records no event for some failures (OOMKilled, plan section 0).
    source: Literal["event", "pod_status"]


class DeployEvent(_Frozen):
    """One revision of a Deployment (one ReplicaSet), next to the revision before it."""

    ts: datetime  # creation time of the ReplicaSet
    deployment: str
    revision: int
    image: str
    env: dict[str, str]  # literal values only; valueFrom entries are left out
    memory_limit: str | None
    previous_revision: int | None
    previous_image: str | None
    previous_env: dict[str, str] | None
    previous_memory_limit: str | None
    # Pods this revision runs now, and the Deployment's desired count (current revision).
    replicas: int
    desired_replicas: int | None
    current: bool  # True for the revision the Deployment runs now


class TelemetryBackend(Protocol):
    def now(self) -> datetime:
        """Current time (live) or the frozen alert timestamp (snapshot)."""
        ...

    def query_range(
        self, promql: str, start: datetime, end: datetime, step: str = "15s"
    ) -> list[Series]: ...

    def query_logs(
        self, logql: str, start: datetime, end: datetime, limit: int = 100
    ) -> list[LogLine]:
        """Matching lines, newest first."""
        ...

    def k8s_events(self, namespace: str, since: datetime) -> list[K8sEvent]:
        """Warning events and container failures seen since `since`, newest first."""
        ...

    def deploy_history(self, namespace: str, since: datetime) -> list[DeployEvent]:
        """Deployment revisions created since `since`, newest first.

        The current revision of every Deployment is always included, even when older:
        it carries the desired replica count, which changes without a new revision
        (`kubectl scale`).
        """
        ...
