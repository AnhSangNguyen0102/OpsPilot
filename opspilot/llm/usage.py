"""Token pricing and a SQLite log of every LLM call (tokens, cost, latency)."""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from opspilot.llm.schemas import TokenUsage


@dataclass(frozen=True)
class ModelPrice:
    """USD per one million tokens."""

    input_per_mtok: float
    output_per_mtok: float


# Source: https://aistudio.google.com/docs/pricing, checked 2026-12-25
# (gemini-3.5-flash-lite, gemini-3.1-flash-lite: checked 2026-12-28;
# gemini-2.5-flash-lite: checked 2026-12-14, closed to new API keys since).
# gemini-3.8-flash has an introductory $0.75/$3.75 rate until 2026-12-31; the
# standard rate is used so estimates do not undercount from 2027 on.
PRICES_AS_OF = "2026-12-28"
DEFAULT_PRICES: Mapping[str, ModelPrice] = {
    "gemini-helium": ModelPrice(input_per_mtok=1.50, output_per_mtok=7.50),
    "gemini-3.8-flash": ModelPrice(input_per_mtok=1.50, output_per_mtok=7.50),
    "gemini-3.5-flash-lite": ModelPrice(input_per_mtok=0.30, output_per_mtok=2.50),
    "gemini-3.1-flash-lite": ModelPrice(input_per_mtok=0.25, output_per_mtok=1.50),
    "gemini-2.5-flash-lite": ModelPrice(input_per_mtok=0.10, output_per_mtok=0.40),
    "gemini-embedding-2": ModelPrice(input_per_mtok=0.20, output_per_mtok=0.0),
}


def estimate_cost(
    model: str, usage: TokenUsage, prices: Mapping[str, ModelPrice] = DEFAULT_PRICES
) -> float | None:
    """Return the USD cost of one call, or None when the model has no known price."""
    price = prices.get(model.removeprefix("models/"))
    if price is None:
        return None
    return (
        usage.input_tokens * price.input_per_mtok
        + usage.billable_output_tokens * price.output_per_mtok
    ) / 1_000_000


Status = Literal["ok", "error"]


@dataclass(frozen=True)
class UsageRecord:
    """One row of the usage log. Prompts are not stored, only their hash."""

    timestamp: datetime
    provider: str
    model: str
    cache_key: str
    cached: bool
    status: Status
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    cost_usd: float | None = None
    latency_ms: float = 0.0
    error: str | None = None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    cache_key TEXT NOT NULL,
    cached INTEGER NOT NULL,
    status TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    thinking_tokens INTEGER NOT NULL,
    cost_usd REAL,
    latency_ms REAL NOT NULL,
    error TEXT
)
"""

_COLUMNS = (
    "timestamp, provider, model, cache_key, cached, status, input_tokens, "
    "output_tokens, thinking_tokens, cost_usd, latency_ms, error"
)


def connect(path: str | Path) -> sqlite3.Connection:
    """Open a SQLite database, creating its folder if needed (":memory:" allowed)."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(str(path), check_same_thread=False)


class UsageLog:
    """Append-only log of LLM calls in SQLite."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        with self._conn:
            self._conn.execute(_SCHEMA)

    def record(self, rec: UsageRecord) -> None:
        with self._conn:
            self._conn.execute(
                f"INSERT INTO llm_calls ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rec.timestamp.isoformat(),
                    rec.provider,
                    rec.model,
                    rec.cache_key,
                    int(rec.cached),
                    rec.status,
                    rec.input_tokens,
                    rec.output_tokens,
                    rec.thinking_tokens,
                    rec.cost_usd,
                    rec.latency_ms,
                    rec.error,
                ),
            )

    def records(self) -> list[UsageRecord]:
        rows = self._conn.execute(f"SELECT {_COLUMNS} FROM llm_calls ORDER BY id").fetchall()
        return [
            UsageRecord(
                timestamp=datetime.fromisoformat(r[0]),
                provider=r[1],
                model=r[2],
                cache_key=r[3],
                cached=bool(r[4]),
                status=r[5],
                input_tokens=r[6],
                output_tokens=r[7],
                thinking_tokens=r[8],
                cost_usd=r[9],
                latency_ms=r[10],
                error=r[11],
            )
            for r in rows
        ]

    def total_cost_usd(self) -> float:
        """Sum of known costs; calls with unknown prices count as 0."""
        row = self._conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM llm_calls").fetchone()
        return float(row[0])
