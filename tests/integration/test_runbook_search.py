"""Runbook search with real embeddings (acceptance test of task 4.4).

Calls the Gemini API (a fraction of a cent, cached afterwards). Runs on SQLite, and on
PostgreSQL with pgvector when OPSPILOT_PG_URL names a server on which a scratch database
may be created. PowerShell:

    docker compose --profile opspilot up -d opspilot-postgres
    $env:OPSPILOT_LLM_TESTS = "1"
    $env:OPSPILOT_PG_URL = "postgresql+psycopg://opspilot:opspilot-local@127.0.0.1:5433/opspilot"
    uv run pytest tests/integration/test_runbook_search.py
"""

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command

from opspilot.config import get_settings
from opspilot.db.session import get_engine, session_factory
from opspilot.llm.embeddings import build_embedding_client
from opspilot.tools.runbook_index import RUNBOOK_DIR, load_chunks
from opspilot.tools.runbook_store import RunbookStore, sync_runbooks
from tests.conftest import alembic_config

pytestmark = pytest.mark.skipif(
    os.environ.get("OPSPILOT_LLM_TESTS") != "1", reason="calls the Gemini API"
)

# Worded as an engineer would ask, without the words of the runbook's title.
QUESTIONS = [
    ("container keeps dying, exit code 137", "Container killed for memory (OOMKilled)"),
    ("requests wait for a free DB session", "Database connection pool exhausted"),
    (
        "new version never starts because the tag does not exist",
        "New pods cannot pull their image (ImagePullBackOff)",
    ),
    ("cache answers very slowly", "Slow or unreachable Redis cache"),
    (
        "many more visitors for two minutes but nothing fails",
        "Short traffic spike without a fault (false alarm)",
    ),
]


@pytest.fixture(scope="module", params=["sqlite", "postgresql"])
def store(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[RunbookStore]:
    server = None
    if request.param == "sqlite":
        path: Path = tmp_path_factory.mktemp("db") / "opspilot.sqlite3"
        url = f"sqlite:///{path.as_posix()}"
    else:
        pg_url = os.environ.get("OPSPILOT_PG_URL")
        if not pg_url:
            pytest.skip("OPSPILOT_PG_URL is not set")
        name = f"test_{uuid.uuid4().hex[:12]}"
        server = sa.create_engine(pg_url, isolation_level="AUTOCOMMIT")
        with server.connect() as conn:
            conn.execute(sa.text(f"CREATE DATABASE {name}"))
        url = sa.make_url(pg_url).set(database=name).render_as_string(hide_password=False)
    try:
        command.upgrade(alembic_config(url), "head")
        embedder = build_embedding_client(get_settings())
        with session_factory(url)() as session:
            sync_runbooks(session, embedder, load_chunks(RUNBOOK_DIR))
        yield RunbookStore(session_factory(url), embedder)
    finally:
        get_engine(url).dispose()
        if server is not None:
            with server.connect() as conn:
                conn.execute(sa.text(f"DROP DATABASE {name}"))
            server.dispose()


@pytest.mark.parametrize(("question", "title"), QUESTIONS)
def test_the_right_runbook_is_in_the_top_three(
    store: RunbookStore, question: str, title: str
) -> None:
    hits = store.search(question, 3)

    assert title in {chunk.doc_title for chunk, _ in hits}
    assert all(0 < score <= 1 for _, score in hits)
