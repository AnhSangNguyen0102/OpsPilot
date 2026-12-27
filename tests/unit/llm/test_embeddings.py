import sqlite3
from collections.abc import Iterator, Sequence

import pytest

from opspilot.llm.embeddings import EmbeddingClient
from opspilot.llm.retry import RetryPolicy
from opspilot.llm.schemas import LLMTransientError
from opspilot.llm.usage import UsageLog, connect


class FakeEmbeddings:
    def __init__(self, failures: int = 0) -> None:
        self.batches: list[list[str]] = []
        self._failures = failures

    @property
    def name(self) -> str:
        return "fake"

    def embed(
        self, model: str, texts: Sequence[str], timeout_s: float
    ) -> tuple[list[list[float]], int]:
        if self._failures:
            self._failures -= 1
            raise LLMTransientError("503")
        self.batches.append(list(texts))
        return [[3.0, 4.0 * len(t)] for t in texts], 10 * len(texts)


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    c = connect(":memory:")
    yield c
    c.close()


def test_vectors_have_unit_length_and_keep_the_order(conn: sqlite3.Connection) -> None:
    client = EmbeddingClient(FakeEmbeddings(), "gemini-embedding-2", conn)

    a, b = client.embed(["a", "bb"])

    assert a == pytest.approx([0.6, 0.8])
    assert b[0] ** 2 + b[1] ** 2 == pytest.approx(1)
    assert a != b


def test_only_unknown_texts_are_sent_and_paid_for(conn: sqlite3.Connection) -> None:
    provider = FakeEmbeddings()
    client = EmbeddingClient(provider, "gemini-embedding-2", conn)

    first = client.embed(["a", "bb"])
    again = client.embed(["bb", "ccc", "a"])

    assert provider.batches == [["a", "bb"], ["ccc"]]
    assert (again[2], again[0]) == (first[0], first[1])
    records = UsageLog(conn).records()
    assert [r.input_tokens for r in records] == [20, 10]
    assert records[0].cost_usd == pytest.approx(20 * 0.20 / 1e6)


def test_overload_is_retried(conn: sqlite3.Connection) -> None:
    client = EmbeddingClient(
        FakeEmbeddings(failures=1), "m", conn, RetryPolicy(sleep=lambda _: None)
    )

    assert len(client.embed(["a"])) == 1
    assert [r.status for r in UsageLog(conn).records()] == ["error", "ok"]
