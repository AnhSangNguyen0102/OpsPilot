"""A TelemetryBackend that answers from canned data, for tool tests."""

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from opspilot.backends.base import DeployEvent, K8sEvent, LogLine, Series

NOW = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)


def series(*values: float, labels: dict[str, str] | None = None) -> list[Series]:
    """One series whose points end at NOW, 15 s apart."""
    start = NOW - timedelta(seconds=15 * (len(values) - 1))
    points = [(start + timedelta(seconds=15 * i), v) for i, v in enumerate(values)]
    return [Series(labels=labels or {}, points=points)]


@dataclass
class FakeBackend:
    # (substrings that must all appear in the PromQL, answer); the first match wins.
    metrics: list[tuple[tuple[str, ...], list[Series]]] = field(default_factory=list)
    logs: list[LogLine] = field(default_factory=list)
    events: list[K8sEvent] = field(default_factory=list)
    deploys: list[DeployEvent] = field(default_factory=list)
    delay_s: float = 0.0
    error: Exception | None = None
    queries: list[str] = field(default_factory=list)

    def now(self) -> datetime:
        return NOW

    def _maybe_fail(self) -> None:
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.error is not None:
            raise self.error

    def query_range(
        self, promql: str, start: datetime, end: datetime, step: str = "15s"
    ) -> list[Series]:
        self._maybe_fail()
        self.queries.append(promql)
        for needles, answer in self.metrics:
            if all(n in promql for n in needles):
                return answer
        return []

    def query_logs(
        self, logql: str, start: datetime, end: datetime, limit: int = 100
    ) -> list[LogLine]:
        self._maybe_fail()
        self.queries.append(logql)
        return self.logs[:limit]

    def k8s_events(self, namespace: str, since: datetime) -> list[K8sEvent]:
        self._maybe_fail()
        return [e for e in self.events if e.ts >= since]

    def deploy_history(self, namespace: str, since: datetime) -> list[DeployEvent]:
        self._maybe_fail()
        return [d for d in self.deploys if d.current or d.ts >= since]
