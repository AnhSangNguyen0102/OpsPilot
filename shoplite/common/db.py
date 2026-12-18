from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from shoplite.common.dependencies import track_dependency
from shoplite.common.faults import FaultConfig

DEFAULT_POOL_SIZE = 5
DEFAULT_MAX_OVERFLOW = 5
# How long a request waits for a free pooled connection before SQLAlchemy raises
# "QueuePool limit of size N overflow M reached" (the db_pool fault relies on this).
POOL_TIMEOUT_S = 5.0


def make_engine(database_url: str, pool_size: int, max_overflow: int) -> AsyncEngine:
    # pool_pre_ping drops connections Postgres closed while the service sat idle.
    return create_async_engine(
        database_url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=POOL_TIMEOUT_S,
        pool_pre_ping=True,
    )


class Database:
    """The engine a service uses for its whole lifetime, swappable by the db_pool fault.

    Repositories call `connect()` / `begin()` instead of holding an AsyncEngine, so the
    fault can replace the pool while requests keep flowing. Each block counts as one call
    to the "postgres" dependency, time spent waiting for a pooled connection included.
    """

    def __init__(self, database_url: str, service: str) -> None:
        self._url = database_url
        self._service = service
        self._pool_size: int | None = None
        self._hold_s = 0.0
        self._engine = make_engine(database_url, DEFAULT_POOL_SIZE, DEFAULT_MAX_OVERFLOW)

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[AsyncConnection]:
        async with track_dependency(self._service, "postgres"), self._engine.connect() as conn:
            await self._hold(conn)
            yield conn

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[AsyncConnection]:
        async with track_dependency(self._service, "postgres"), self._engine.begin() as conn:
            await self._hold(conn)
            yield conn

    async def _hold(self, conn: AsyncConnection) -> None:
        if self._hold_s:
            # Server-side sleep: the connection stays checked out, as with a slow query.
            await conn.execute(text("SELECT pg_sleep(:s)"), {"s": self._hold_s})

    async def apply_faults(self, config: FaultConfig) -> None:
        """FaultController listener: shrink or restore the pool, set the per-query hold."""
        self._hold_s = config.db_hold_ms / 1000
        if config.db_pool_size == self._pool_size:
            return
        old = self._engine
        if config.db_pool_size is None:
            self._engine = make_engine(self._url, DEFAULT_POOL_SIZE, DEFAULT_MAX_OVERFLOW)
        else:
            self._engine = make_engine(self._url, config.db_pool_size, 0)
        self._pool_size = config.db_pool_size
        # Closes the idle connections of the old pool; checked-out ones finish their work
        # and are closed when returned.
        await old.dispose()

    async def dispose(self) -> None:
        await self._engine.dispose()
