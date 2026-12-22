"""Database access: async engine, session factory, FastAPI session dependency, health check.

Tables arrive in later modules (M3/M5); Alembic reads Base.metadata from here.
"""

import asyncio
from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models (app/models/)."""


@lru_cache
def get_engine() -> AsyncEngine:
    # Created lazily (not at import) so importing the app never needs a database,
    # and tests can swap DATABASE_URL before first use.
    return create_async_engine(
        get_settings().database_url,
        pool_pre_ping=True,  # Neon closes idle connections; ping avoids "connection closed" errors.
        pool_size=5,
        max_overflow=5,
    )


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: objects stay readable after commit in async code
    # (otherwise attribute access would trigger implicit IO, which async forbids).
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request, always closed."""
    async with get_sessionmaker()() as session:
        yield session


async def check_db() -> bool:
    """True if SELECT 1 succeeds within 3s. Used by /healthz; overridable in tests."""
    try:
        async with asyncio.timeout(3):
            async with get_engine().connect() as conn:
                await conn.execute(text("SELECT 1"))
        return True
    except Exception:  # any failure (DNS, auth, timeout) means "db down" for health purposes
        return False


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """FastAPI dependency returning the session FACTORY (not a session).

    Ingestion opens one short transaction per NDR, so handlers need the factory. Tests override
    this one dependency to point everything at the test database.
    """
    return get_sessionmaker()
