"""Initial schema: incidents, incident_alerts, tool_calls, approvals, audit_logs.

Revision ID: 0001
Revises:
Create Date: 2026-12-22
"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Written out instead of imported from opspilot.db.models, so this migration keeps
# producing the same schema when the models change later.
JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def ts(name: str, nullable: bool = False) -> "sa.Column[datetime]":
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def incident_fk(nullable: bool = False) -> "sa.Column[str]":
    return sa.Column(
        "incident_id", sa.String(40), sa.ForeignKey("incidents.id"), nullable=nullable, index=True
    )


def upgrade() -> None:
    op.create_table(
        "incidents",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False, index=True),
        sa.Column("alertname", sa.String(200), nullable=False),
        sa.Column("service", sa.String(100)),
        sa.Column("severity", sa.String(20)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("alert_status", sa.String(20), nullable=False),
        sa.Column("labels", JSON, nullable=False),
        sa.Column("annotations", JSON, nullable=False),
        ts("started_at"),
        ts("first_seen_at"),
        ts("last_seen_at"),
        ts("resolved_at", nullable=True),
        sa.Column("alert_count", sa.Integer(), nullable=False),
    )
    op.create_table(
        "incident_alerts",
        sa.Column("dedupe_key", sa.String(64), primary_key=True),
        incident_fk(),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        ts("starts_at"),
        ts("received_at"),
    )
    op.create_table(
        "tool_calls",
        sa.Column("id", sa.String(40), primary_key=True),
        incident_fk(),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("arguments", JSON, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("result", JSON),
        sa.Column("error", sa.Text()),
        ts("started_at"),
        sa.Column("duration_ms", sa.Double(), nullable=False),
    )
    op.create_table(
        "approvals",
        sa.Column("id", sa.String(40), primary_key=True),
        incident_fk(),
        sa.Column("action", sa.String(50), nullable=False),
        sa.Column("target_deployment", sa.String(100)),
        sa.Column("params", JSON, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        ts("requested_at"),
        ts("expires_at"),
        ts("decided_at", nullable=True),
        sa.Column("approver_id", sa.String(100)),
        sa.Column("reason", sa.Text()),
    )
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        incident_fk(nullable=True),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("detail", JSON, nullable=False),
        ts("created_at"),
    )


def downgrade() -> None:
    for table in ("audit_logs", "approvals", "tool_calls", "incident_alerts", "incidents"):
        op.drop_table(table)
