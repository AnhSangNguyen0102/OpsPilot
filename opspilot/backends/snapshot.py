"""TelemetryBackend over one recorded incident, with the clock frozen at the alert (ADR 0004).

A snapshot is a SQLite file holding state, not answers: raw metric samples, warning and
error log lines, Kubernetes events and the deploy history. Tools may therefore ask questions
nobody asked while recording. Reading one opens no network connection.
"""

import json
import re
import sqlite3
import zlib
from array import array
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from opspilot.backends.base import BackendError, DeployEvent, K8sEvent, LogLine, Series
from opspilot.backends.promql import NAME, Engine, PromqlError, Samples

FORMAT_VERSION = 1

_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE series (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, labels TEXT NOT NULL,
    ts BLOB NOT NULL, vals BLOB NOT NULL
);
CREATE TABLE logs (ts TEXT NOT NULL, labels TEXT NOT NULL, line BLOB NOT NULL);
CREATE TABLE k8s_events (body TEXT NOT NULL);
CREATE TABLE deploys (body TEXT NOT NULL);
"""


class SnapshotAlert(BaseModel):
    """The alert the incident starts from, as Alertmanager reported it."""

    model_config = ConfigDict(frozen=True)

    labels: dict[str, str]
    annotations: dict[str, str]
    starts_at: datetime
    fingerprint: str


class SnapshotMeta(BaseModel):
    model_config = ConfigDict(frozen=True)

    format_version: int = FORMAT_VERSION
    incident_id: str
    namespace: str
    # Data starts here: the moment the system was healthy again after the previous case.
    recorded_from: datetime
    # The frozen clock: startsAt of the alert.
    alert_at: datetime
    alert: SnapshotAlert
    # Every alert that was firing when the snapshot was taken, the first one included.
    firing: list[SnapshotAlert] = []


def _pack(values: "array[Any]") -> bytes:
    return zlib.compress(values.tobytes(), 9)


def _unpack(kind: str, blob: bytes) -> "array[Any]":
    values: array[Any] = array(kind)
    values.frombytes(zlib.decompress(blob))
    return values


def write_snapshot(
    path: Path,
    meta: SnapshotMeta,
    series: Iterable[Series],
    logs: Iterable[LogLine],
    events: Iterable[K8sEvent],
    deploys: Iterable[DeployEvent],
) -> None:
    """Write a complete file or none: the data goes to a temporary name first."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    conn = sqlite3.connect(partial)
    try:
        with conn:
            conn.executescript(_SCHEMA)
            conn.execute("INSERT INTO meta VALUES ('snapshot', ?)", (meta.model_dump_json(),))
            conn.executemany(
                "INSERT INTO series (name, labels, ts, vals) VALUES (?, ?, ?, ?)",
                (
                    (
                        s.labels.get(NAME, ""),
                        json.dumps(s.labels, sort_keys=True),
                        _pack(array("q", (round(t.timestamp() * 1000) for t, _ in s.points))),
                        _pack(array("d", (v for _, v in s.points))),
                    )
                    for s in series
                ),
            )
            conn.executemany(
                "INSERT INTO logs VALUES (?, ?, ?)",
                (
                    (
                        line.ts.isoformat(),
                        json.dumps(line.labels, sort_keys=True),
                        zlib.compress(line.line.encode()),
                    )
                    for line in logs
                ),
            )
            conn.executemany(
                "INSERT INTO k8s_events VALUES (?)", ((e.model_dump_json(),) for e in events)
            )
            conn.executemany(
                "INSERT INTO deploys VALUES (?)", ((d.model_dump_json(),) for d in deploys)
            )
        conn.execute("VACUUM")
    finally:
        conn.close()
    partial.replace(path)


_LOGQL = re.compile(r"\s*\{(?P<selector>[^}]*)\}(?P<pipeline>.*)", re.DOTALL)
_LABEL = re.compile(r'\s*(\w+)\s*(=~|!~|!=|=)\s*"((?:\\.|[^"\\])*)"\s*(?:,|$)')
_STAGE = re.compile(
    r"""\s*(?:
      (?P<filter>\|=|!=|\|~|!~)\s*(?P<text>"(?:\\.|[^"\\])*"|`[^`]*`)
    | \|\s*(?P<json>json)\b
    | \|\s*(?P<field>\w+)\s*(?P<op>=~|!~|!=|=)\s*"(?P<value>(?:\\.|[^"\\])*)"
    )""",
    re.VERBOSE,
)


def _compare(op: str, actual: str, wanted: str) -> bool:
    same = actual == wanted if op in {"=", "!="} else re.fullmatch(wanted, actual) is not None
    return same if op in {"=", "=~"} else not same


class _LogQuery:
    """The LogQL the tools write: a selector, line filters, `| json` and field filters."""

    def __init__(self, logql: str) -> None:
        match = _LOGQL.fullmatch(logql)
        if match is None:
            raise BackendError(f"LogQL not supported on snapshots: {logql}")
        self._labels: list[tuple[str, ...]] = _LABEL.findall(match["selector"])
        self._lines: list[tuple[str, str]] = []
        self._fields: list[tuple[str, str, str]] = []
        rest = match["pipeline"]
        while rest.strip():
            stage = _STAGE.match(rest)
            if stage is None:
                raise BackendError(f"LogQL not supported on snapshots: {rest.strip()}")
            if stage["filter"]:
                text = stage["text"]
                text = str(json.loads(text)) if text[0] == '"' else text[1:-1]
                self._lines.append((stage["filter"], text))
            elif stage["field"]:
                self._fields.append((stage["field"], stage["op"], stage["value"]))
            rest = rest[stage.end() :]

    def matches(self, line: LogLine) -> bool:
        if not all(_compare(op, line.labels.get(k, ""), v) for k, op, v in self._labels):
            return False
        for op, text in self._lines:
            found = text in line.line if op in {"|=", "!="} else bool(re.search(text, line.line))
            if found is not op.startswith("|"):
                return False
        if not self._fields:
            return True
        try:
            record = json.loads(line.line)
        except ValueError:
            record = {}
        fields = {**line.labels, **(record if isinstance(record, dict) else {})}
        return all(_compare(op, str(fields.get(k, "")), v) for k, op, v in self._fields)


class SnapshotBackend:
    def __init__(self, path: Path) -> None:
        if not path.is_file():
            raise FileNotFoundError(path)
        # Read everything at once: tools run in worker threads, and nothing changes later.
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            [raw] = conn.execute("SELECT value FROM meta WHERE key = 'snapshot'").fetchone()
            self.meta = SnapshotMeta.model_validate_json(raw)
            if self.meta.format_version != FORMAT_VERSION:
                raise ValueError(
                    f"{path}: format {self.meta.format_version}, expected {FORMAT_VERSION}"
                )
            self.series = [
                Samples(json.loads(labels), _unpack("q", ts), _unpack("d", values))
                for labels, ts, values in conn.execute("SELECT labels, ts, vals FROM series")
            ]
            self.logs = [
                LogLine(
                    ts=datetime.fromisoformat(ts),
                    labels=json.loads(labels),
                    line=zlib.decompress(line).decode(),
                )
                for ts, labels, line in conn.execute("SELECT * FROM logs")
            ]
            self.logs.sort(key=lambda entry: entry.ts, reverse=True)
            self.events = [
                K8sEvent.model_validate_json(body)
                for (body,) in conn.execute("SELECT body FROM k8s_events")
            ]
            self.deploys = [
                DeployEvent.model_validate_json(body)
                for (body,) in conn.execute("SELECT body FROM deploys")
            ]
        finally:
            conn.close()
        self._engine = Engine(self.series)

    def now(self) -> datetime:
        return self.meta.alert_at

    def query_range(
        self, promql: str, start: datetime, end: datetime, step: str = "15s"
    ) -> list[Series]:
        match = re.fullmatch(r"(\d+(?:\.\d+)?)s?", step)
        if match is None:
            raise BackendError(f"invalid step {step!r}")
        end = min(end, self.now())
        try:
            found = self._engine.query_range(
                promql,
                round(start.timestamp() * 1000),
                round(end.timestamp() * 1000),
                round(float(match[1]) * 1000),
            )
        except PromqlError as exc:
            raise BackendError(f"Prometheus returned 400: {exc}") from exc
        return [
            Series(
                labels=labels,
                points=[
                    (datetime.fromtimestamp(ts / 1000, UTC), v)
                    for ts, v in points
                    if v - v == 0  # drops NaN and infinities, like LiveBackend
                ],
            )
            for labels, points in found
        ]

    def query_logs(
        self, logql: str, start: datetime, end: datetime, limit: int = 100
    ) -> list[LogLine]:
        query = _LogQuery(logql)
        end = min(end, self.now())
        found = (line for line in self.logs if start <= line.ts < end and query.matches(line))
        return [line for line, _ in zip(found, range(limit), strict=False)]

    def k8s_events(self, namespace: str, since: datetime) -> list[K8sEvent]:
        if namespace != self.meta.namespace:
            return []
        return [e for e in self.events if e.ts >= since]

    def deploy_history(self, namespace: str, since: datetime) -> list[DeployEvent]:
        if namespace != self.meta.namespace:
            return []
        return [d for d in self.deploys if d.current or d.ts >= since]
