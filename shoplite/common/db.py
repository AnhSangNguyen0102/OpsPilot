from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def make_engine(database_url: str) -> AsyncEngine:
    """Create the async engine a service uses for its whole lifetime."""
    # pool_pre_ping drops connections Postgres closed while the service sat idle.
    return create_async_engine(database_url, pool_size=5, max_overflow=5, pool_pre_ping=True)
