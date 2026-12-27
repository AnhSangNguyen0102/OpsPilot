"""Tables of OpsPilot's database.

The schema is written once for both engines: SQLite (local runs and tests) and PostgreSQL
(the cluster, with the pgvector extension). JSON columns become JSONB on PostgreSQL, embeddings
become vector columns. Every timestamp is stored and returned in UTC.

Change a table here, then add a migration: `uv run alembic revision --autogenerate -m "..."`.
"""

import uuid
from datetime import UTC, datetime
from typing import Any, ClassVar

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, DateTime, Dialect, ForeignKey, Integer, String, Text, TypeDecorator
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

JsonObject = dict[str, Any]
# Length of runbook_chunks.embedding; changing it needs a migration.
EMBEDDING_DIM = 768


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetime on every engine.

    SQLite has no timezone type: SQLAlchemy writes the value as text and reads it back
    naive. Values are converted to UTC on the way in and marked UTC on the way out.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime; pass a timezone-aware value")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def new_id(prefix: str, hex_chars: int = 16) -> str:
    """Readable random id, such as inc_3f2a9c0d1b7e4a55.

    Tool call ids are short on purpose: the model copies them into its report as evidence.
    """
    return f"{prefix}_{uuid.uuid4().hex[:hex_chars]}"


class Base(DeclarativeBase):
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        datetime: UTCDateTime(),
        JsonObject: JSON().with_variant(JSONB(), "postgresql"),
    }


class Incident(Base):
    """One problem under investigation, opened by the first firing alert of its kind."""

    __tablename__ = "incidents"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    alertname: Mapped[str] = mapped_column(String(200))
    service: Mapped[str | None] = mapped_column(String(100))
    severity: Mapped[str | None] = mapped_column(String(20))
    # Workflow state: open → investigating → reported (or failed) → closed.
    status: Mapped[str] = mapped_column(String(20), default="open")
    # State of the alert itself, as Alertmanager last reported it: firing or resolved.
    alert_status: Mapped[str] = mapped_column(String(20))
    labels: Mapped[JsonObject]
    annotations: Mapped[JsonObject]
    # startsAt of the first alert: the moment the agent's clock is frozen at in replay.
    started_at: Mapped[datetime]
    first_seen_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]
    resolved_at: Mapped[datetime | None]
    # Webhook deliveries folded into this incident, the first one included.
    alert_count: Mapped[int] = mapped_column(Integer, default=1)

    alerts: Mapped[list["IncidentAlert"]] = relationship(back_populates="incident")
    tool_calls: Mapped[list["ToolCall"]] = relationship(
        back_populates="incident", order_by="ToolCall.started_at"
    )


class IncidentAlert(Base):
    """One alert episode (fingerprint + startsAt) and the incident it was folded into.

    The primary key makes deduplication safe when Alertmanager delivers the same alert
    twice at once: the second insert fails instead of opening a second incident.
    """

    __tablename__ = "incident_alerts"

    dedupe_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    starts_at: Mapped[datetime]
    received_at: Mapped[datetime]

    incident: Mapped[Incident] = relationship(back_populates="alerts")


class ToolCall(Base):
    """One call the agent made to a read-only tool, with the exact payload it got back.

    The verifier (task 4.3) checks every number in a report against `result`.
    """

    __tablename__ = "tool_calls"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    arguments: Mapped[JsonObject]
    # ok, error or timeout. On error, `result` holds what the model was shown.
    status: Mapped[str] = mapped_column(String(20))
    result: Mapped[JsonObject | None]
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime]
    duration_ms: Mapped[float]

    incident: Mapped[Incident] = relationship(back_populates="tool_calls")


class Investigation(Base):
    """One run of the agent on an incident: its verified report and what it cost."""

    __tablename__ = "investigations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id"), index=True)
    # completed, tool_limit, time_limit, token_limit or llm_error (agent/loop.py).
    stop_reason: Mapped[str] = mapped_column(String(20))
    # Why the report has no hypotheses; None for a usable report.
    error: Mapped[str | None] = mapped_column(Text)
    # IncidentReport after verification, and the verdict on every piece of evidence.
    report: Mapped[JsonObject]
    verification: Mapped[JsonObject]
    model: Mapped[str] = mapped_column(String(100))
    prompt_version: Mapped[str] = mapped_column(String(20))
    tool_call_count: Mapped[int]
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cost_usd: Mapped[float | None]
    started_at: Mapped[datetime]
    duration_s: Mapped[float]


class RunbookChunk(Base):
    """One section of a runbook and its embedding (tools/runbook_store.py)."""

    __tablename__ = "runbook_chunks"

    # Hash of model, title, section and text: edited text becomes a new row.
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    doc_title: Mapped[str] = mapped_column(String(200))
    section: Mapped[str] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(Text)
    embedding_model: Mapped[str] = mapped_column(String(100))
    embedding: Mapped[list[float]] = mapped_column(
        JSON().with_variant(Vector(EMBEDDING_DIM), "postgresql")
    )


class Approval(Base):
    """A proposed action waiting for a human decision (used from task 7.x)."""

    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    incident_id: Mapped[str] = mapped_column(ForeignKey("incidents.id"), index=True)
    action: Mapped[str] = mapped_column(String(50))
    target_deployment: Mapped[str | None] = mapped_column(String(100))
    params: Mapped[JsonObject]
    # pending, approved, rejected or expired.
    status: Mapped[str] = mapped_column(String(20), default="pending")
    requested_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    decided_at: Mapped[datetime | None]
    approver_id: Mapped[str | None] = mapped_column(String(100))
    reason: Mapped[str | None] = mapped_column(Text)


class AuditLog(Base):
    """Append-only record of decisions and of every action the executor runs."""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[str | None] = mapped_column(ForeignKey("incidents.id"), index=True)
    actor: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(100))
    detail: Mapped[JsonObject]
    created_at: Mapped[datetime]
