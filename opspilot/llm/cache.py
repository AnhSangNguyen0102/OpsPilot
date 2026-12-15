"""Response cache keyed by the SHA-256 of the full request (see LLMRequest.cache_key)."""

import sqlite3
from datetime import datetime

from opspilot.llm.schemas import ProviderResponse

_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_cache (
    cache_key TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""


class ResponseCache:
    """SQLite-backed cache of provider responses.

    Identical requests (same provider, model, messages, system prompt and
    sampling settings) return the stored answer without calling the API, which
    makes replays and evals cheap and repeatable.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        with self._conn:
            self._conn.execute(_SCHEMA)

    def get(self, key: str) -> ProviderResponse | None:
        row = self._conn.execute(
            "SELECT response_json FROM llm_cache WHERE cache_key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        return ProviderResponse.model_validate_json(row[0])

    def put(self, key: str, model: str, response: ProviderResponse, now: datetime) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO llm_cache (cache_key, model, response_json, created_at) "
                "VALUES (?, ?, ?, ?)",
                (key, model, response.model_dump_json(), now.isoformat()),
            )

    def __len__(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM llm_cache").fetchone()
        return int(row[0])
