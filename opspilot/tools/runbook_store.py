"""Runbook sections with their embeddings in OpsPilot's database (task 4.4).

PostgreSQL ranks with pgvector's cosine distance. SQLite stores the vectors as JSON and
they are compared in Python: a few dozen sections need no index on either engine.

Fill or refresh the table after editing docs/runbooks: `uv run index-runbooks`.
"""

import hashlib
import logging

from sqlalchemy import Float, select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from opspilot.backends.base import BackendError
from opspilot.config import Settings, get_settings
from opspilot.db.models import RunbookChunk
from opspilot.db.session import session_factory
from opspilot.llm.embeddings import Embedder, build_embedding_client, document_text, query_text
from opspilot.llm.schemas import LLMError
from opspilot.tools.runbook_index import (
    RUNBOOK_DIR,
    Chunk,
    RunbookSearch,
    default_index,
    load_chunks,
)

log = logging.getLogger(__name__)


def _chunk_id(chunk: Chunk, model: str) -> str:
    raw = "\x1f".join((model, chunk.doc_title, chunk.section, chunk.text))
    return hashlib.sha256(raw.encode()).hexdigest()


def sync_runbooks(session: Session, embedder: Embedder, chunks: list[Chunk]) -> tuple[int, int]:
    """Make the table match `chunks`; only new or changed text is embedded.

    Returns (added, removed).
    """
    wanted = {_chunk_id(c, embedder.model): c for c in chunks}
    stored = {row.id: row for row in session.scalars(select(RunbookChunk))}
    new = [(key, chunk) for key, chunk in wanted.items() if key not in stored]
    stale = [row for key, row in stored.items() if key not in wanted]

    texts = [document_text(f"{c.doc_title}: {c.section}", c.text) for _, c in new]
    vectors = embedder.embed(texts) if texts else []
    for (key, chunk), vector in zip(new, vectors, strict=True):
        session.add(
            RunbookChunk(
                id=key,
                doc_title=chunk.doc_title,
                section=chunk.section,
                text=chunk.text,
                embedding_model=embedder.model,
                embedding=vector,
            )
        )
    for row in stale:
        session.delete(row)
    session.commit()
    return len(new), len(stale)


class RunbookStore:
    """RunbookSearch over the runbook_chunks table."""

    def __init__(self, sessions: sessionmaker[Session], embedder: Embedder) -> None:
        self._sessions = sessions
        self._embedder = embedder

    def is_filled(self) -> bool:
        """Whether there are sections embedded with the current model."""
        query = select(RunbookChunk.id).where(RunbookChunk.embedding_model == self._embedder.model)
        with self._sessions() as session:
            try:
                return session.scalars(query.limit(1)).first() is not None
            except (OperationalError, ProgrammingError):  # migration 0002 not applied
                return False

    def search(self, query: str, top_k: int) -> list[tuple[Chunk, float]]:
        try:
            [vector] = self._embedder.embed([query_text(query)])
        except LLMError as exc:
            raise BackendError(f"runbook search is unavailable: {exc}") from exc
        # A session of its own: tools run in worker threads.
        with self._sessions() as session:
            rows = select(RunbookChunk).where(RunbookChunk.embedding_model == self._embedder.model)
            if session.get_bind().dialect.name == "postgresql":
                distance = RunbookChunk.embedding.op("<=>", return_type=Float())(vector)
                hits = session.execute(
                    rows.add_columns(distance).order_by(distance).limit(top_k)
                ).all()
                scored = [(row, 1 - float(d)) for row, d in hits]
            else:
                scored = [
                    (row, sum(a * b for a, b in zip(row.embedding, vector, strict=True)))
                    for row in session.scalars(rows)
                ]
                scored.sort(key=lambda item: item[1], reverse=True)
            return [(Chunk(r.doc_title, r.section, r.text), s) for r, s in scored[:top_k]]


def build_runbook_search(settings: Settings) -> RunbookSearch:
    """Embedding search when it is set up, otherwise the keyword index."""
    if settings.GEMINI_API_KEY is None:
        return default_index()
    store = RunbookStore(session_factory(settings.DATABASE_URL), build_embedding_client(settings))
    if not store.is_filled():
        log.warning("runbook_chunks is empty, using keyword search; run: uv run index-runbooks")
        return default_index()
    return store


def main() -> None:
    settings = get_settings()
    embedder = build_embedding_client(settings)
    with session_factory(settings.DATABASE_URL)() as session:
        added, removed = sync_runbooks(session, embedder, load_chunks(RUNBOOK_DIR))
    print(f"runbook_chunks: {added} added, {removed} removed ({embedder.model})")
