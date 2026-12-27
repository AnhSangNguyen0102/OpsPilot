"""Embedding search over runbook_chunks. SQLite here; PostgreSQL in tests/integration."""

from collections.abc import Sequence

import pytest
from sqlalchemy.orm import Session

from opspilot.backends.base import BackendError
from opspilot.config import Settings
from opspilot.db.models import EMBEDDING_DIM
from opspilot.db.session import session_factory
from opspilot.llm.schemas import LLMError
from opspilot.tools.runbook_index import (
    RUNBOOK_DIR,
    Chunk,
    RunbookIndex,
    default_index,
    load_chunks,
)
from opspilot.tools.runbook_store import RunbookStore, build_runbook_search, sync_runbooks
from opspilot.tools.runbooks import SNIPPET_CHARS

WORDS = ["redis", "memory", "image"]


class WordEmbedder:
    """One axis per known word: enough to rank by meaning in a test."""

    model = "words"

    def __init__(self) -> None:
        self.embedded: list[str] = []

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.embedded += texts
        vectors = []
        for text in texts:
            vector = [float(w in text.lower()) for w in WORDS] + [0.01] * (EMBEDDING_DIM - 3)
            norm = sum(v * v for v in vector) ** 0.5
            vectors.append([v / norm for v in vector])
        return vectors


CHUNKS = [
    Chunk("Slow Redis", "Symptoms", "redis answers late"),
    Chunk("OOM", "Symptoms", "memory at the limit"),
    Chunk("Bad tag", "Action", "image not found"),
]


def test_search_ranks_by_similarity(session: Session, db_url: str) -> None:
    embedder = WordEmbedder()
    store = RunbookStore(session_factory(db_url), embedder)
    assert store.is_filled() is False

    assert sync_runbooks(session, embedder, CHUNKS) == (3, 0)

    assert store.is_filled() is True
    hits = store.search("why is redis slow", 2)
    assert len(hits) == 2
    assert hits[0][0] == CHUNKS[0]
    assert hits[0][1] == pytest.approx(1, abs=0.1)
    assert hits[0][1] > hits[1][1]


def test_sync_embeds_only_what_changed(session: Session) -> None:
    embedder = WordEmbedder()
    sync_runbooks(session, embedder, CHUNKS)
    embedder.embedded.clear()
    edited = [*CHUNKS[:2], Chunk("Bad tag", "Action", "image tag is wrong")]

    assert sync_runbooks(session, embedder, edited) == (1, 1)
    assert len(embedder.embedded) == 1
    assert sync_runbooks(session, embedder, edited) == (0, 0)


def test_embedding_failure_is_a_backend_error(db_url: str) -> None:
    class Down(WordEmbedder):
        def embed(self, texts: Sequence[str]) -> list[list[float]]:
            raise LLMError("503")

    with pytest.raises(BackendError, match="runbook search is unavailable"):
        RunbookStore(session_factory(db_url), Down()).search("redis", 3)


def test_keyword_index_without_an_api_key() -> None:
    settings = Settings(_env_file=None, GEMINI_API_KEY=None)  # type: ignore[call-arg]

    assert build_runbook_search(settings) is default_index()


def test_every_runbook_section_fits_a_search_result() -> None:
    chunks = load_chunks(RUNBOOK_DIR)

    assert 8 <= len({c.doc_title for c in chunks}) <= 10
    too_long = [(c.doc_title, c.section) for c in chunks if len(c.text) > SNIPPET_CHARS]
    assert too_long == []


# Also asked with real embeddings in tests/integration/test_runbook_search.py.
QUESTIONS = [
    ("pod restarts with exit code 137", "Container killed for memory (OOMKilled)"),
    ("QueuePool limit reached connection timed out", "Database connection pool exhausted"),
    ("ErrImagePull manifest unknown", "New pods cannot pull their image (ImagePullBackOff)"),
    ("inventory slow, redis p95 high", "Slow or unreachable Redis cache"),
    ("traffic spike no errors", "Short traffic spike without a fault (false alarm)"),
]


@pytest.mark.parametrize(("question", "title"), QUESTIONS)
def test_keyword_search_finds_the_runbook(question: str, title: str) -> None:
    hits = RunbookIndex(load_chunks(RUNBOOK_DIR)).search(question, 3)

    assert title in {chunk.doc_title for chunk, _ in hits}
