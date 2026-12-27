"""Text embeddings (task 4.4), with the same cache-and-log discipline as LLMClient."""

import hashlib
import json
import math
import sqlite3
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Protocol

import httpx
from google import genai
from google.genai import errors, types

from opspilot.config import Settings
from opspilot.db.models import EMBEDDING_DIM
from opspilot.llm.gemini import MIN_TIMEOUT_S, TRANSIENT_CODES
from opspilot.llm.retry import RetryPolicy, call_with_retries
from opspilot.llm.schemas import LLMError, LLMTransientError, TokenUsage
from opspilot.llm.usage import UsageLog, UsageRecord, connect, estimate_cost

_SCHEMA = """
CREATE TABLE IF NOT EXISTS embedding_cache (
    cache_key TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    vector_json TEXT NOT NULL
)
"""


class Embedder(Protocol):
    """What the runbook store needs."""

    @property
    def model(self) -> str: ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One unit-length vector per text, in order."""
        ...


class EmbeddingProvider(Protocol):
    @property
    def name(self) -> str: ...

    def embed(
        self, model: str, texts: Sequence[str], timeout_s: float
    ) -> tuple[list[list[float]], int]:
        """Vectors and the number of input tokens."""
        ...


def query_text(query: str) -> str:
    """gemini-embedding-2 takes the task in the text instead of a task_type field."""
    return f"task: search result | query: {query}"


def document_text(title: str, text: str) -> str:
    return f"title: {title} | text: {text}"


class GeminiEmbeddingProvider:
    def __init__(self, client: genai.Client) -> None:
        self._client = client

    @property
    def name(self) -> str:
        return "gemini"

    def embed(
        self, model: str, texts: Sequence[str], timeout_s: float
    ) -> tuple[list[list[float]], int]:
        # One Content per text: plain strings in one list would give one merged vector.
        contents: types.ContentListUnion = [
            types.Content(role="user", parts=[types.Part(text=t)]) for t in texts
        ]
        config = types.EmbedContentConfig(
            output_dimensionality=EMBEDDING_DIM,
            http_options=types.HttpOptions(timeout=int(max(timeout_s, MIN_TIMEOUT_S) * 1000)),
        )
        try:
            response = self._client.models.embed_content(
                model=model, contents=contents, config=config
            )
        except errors.APIError as exc:
            if exc.code in TRANSIENT_CODES:
                raise LLMTransientError(str(exc)) from exc
            raise
        except httpx.TransportError as exc:
            raise LLMTransientError(f"{type(exc).__name__}: {exc}") from exc
        vectors = [e.values or [] for e in response.embeddings or []]
        if len(vectors) != len(texts):
            raise LLMError(f"asked for {len(texts)} embeddings, got {len(vectors)}")
        meta = response.usage_metadata
        return vectors, (meta.prompt_token_count or 0) if meta else 0


def _normalised(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0:
        raise LLMError("the provider returned an empty embedding")
    return [v / norm for v in vector]


class EmbeddingClient:
    def __init__(
        self,
        provider: EmbeddingProvider,
        model: str,
        conn: sqlite3.Connection,
        retry: RetryPolicy | None = None,
    ) -> None:
        self._provider = provider
        self._model = model
        self._conn = conn
        self._log = UsageLog(conn)
        self._retry = retry or RetryPolicy()
        with conn:
            conn.execute(_SCHEMA)

    @property
    def model(self) -> str:
        return self._model

    def _key(self, text: str) -> str:
        payload = json.dumps([self._provider.name, self._model, EMBEDDING_DIM, text])
        return hashlib.sha256(payload.encode()).hexdigest()

    def _cached(self, key: str) -> list[float] | None:
        row = self._conn.execute(
            "SELECT vector_json FROM embedding_cache WHERE cache_key = ?", (key,)
        ).fetchone()
        return None if row is None else [float(v) for v in json.loads(row[0])]

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        keys = [self._key(t) for t in texts]
        known = {k: v for k in keys if (v := self._cached(k)) is not None}
        missing = {k: t for k, t in zip(keys, texts, strict=True) if k not in known}
        if missing:
            vectors = self._call(list(missing.values()))
            known |= dict(zip(missing, vectors, strict=True))
            with self._conn:
                self._conn.executemany(
                    "INSERT OR REPLACE INTO embedding_cache VALUES (?, ?, ?)",
                    [(k, self._model, json.dumps(known[k])) for k in missing],
                )
        return [known[k] for k in keys]

    def _call(self, texts: list[str]) -> list[list[float]]:
        key = self._key("\n".join(texts))

        def record(latency_ms: float, tokens: int = 0, error: str | None = None) -> None:
            usage = TokenUsage(input_tokens=tokens)
            self._log.record(
                UsageRecord(
                    timestamp=datetime.now(UTC),
                    provider=self._provider.name,
                    model=self._model,
                    cache_key=key,
                    cached=False,
                    status="ok" if error is None else "error",
                    input_tokens=tokens,
                    cost_usd=estimate_cost(self._model, usage) if error is None else None,
                    latency_ms=latency_ms,
                    error=error,
                )
            )

        (vectors, tokens), latency_ms = call_with_retries(
            lambda seconds: self._provider.embed(self._model, texts, seconds),
            name=f"{self._provider.name} embedding",
            policy=self._retry,
            timer=time.perf_counter,
            on_error=lambda message, ms: record(ms, error=message),
        )
        record(latency_ms, tokens)
        return [_normalised(v) for v in vectors]


def build_embedding_client(settings: Settings) -> EmbeddingClient:
    if settings.GEMINI_API_KEY is None:
        raise LLMError("GEMINI_API_KEY is not set")
    client = genai.Client(api_key=settings.GEMINI_API_KEY.get_secret_value())
    return EmbeddingClient(
        GeminiEmbeddingProvider(client), settings.EMBEDDING_MODEL, connect(settings.LLM_DB_PATH)
    )
