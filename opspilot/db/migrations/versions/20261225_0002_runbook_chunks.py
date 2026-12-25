"""runbook_chunks (a pgvector column on PostgreSQL).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        # Needs the pgvector package on the server (image pgvector/pgvector:pg17) and the
        # right to create extensions.
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "runbook_chunks",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("doc_title", sa.String(200), nullable=False),
        sa.Column("section", sa.String(200), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding_model", sa.String(100), nullable=False),
        sa.Column("embedding", sa.JSON().with_variant(Vector(768), "postgresql"), nullable=False),
    )


def downgrade() -> None:
    # The extension stays: other schemas of the database may use it.
    op.drop_table("runbook_chunks")
