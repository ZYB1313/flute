"""Async SQLAlchemy engine and session factory."""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import Settings, get_settings

__all__ = ["check_database", "dispose_engine", "get_db", "get_engine", "get_session_factory"]

logger = logging.getLogger("kbsite.db")

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine(settings: Settings | None = None, *, for_tests: bool = False) -> AsyncEngine:
    """Return the process-wide async engine, creating it on first use.

    Args:
        settings: configuration override.
        for_tests: use a NullPool so a test database can be dropped
            without lingering connections holding it open.

    Returns:
        AsyncEngine: shared engine.
    """
    global _engine
    if _engine is None:
        cfg = settings or get_settings()
        kwargs: dict[str, Any] = {
            "echo": cfg.db_echo,
            "future": True,
            "pool_pre_ping": True,
        }
        if for_tests:
            kwargs["poolclass"] = NullPool
        else:
            kwargs.update(
                pool_size=cfg.db_pool_size,
                max_overflow=cfg.db_max_overflow,
                pool_timeout=cfg.db_pool_timeout,
                pool_recycle=1800,  # drop connections before PG/ proxies do
            )
        _engine = create_async_engine(cfg.sqlalchemy_url, **kwargs)
        logger.info("database engine created (echo=%s)", cfg.db_echo)
    return _engine


def get_session_factory(settings: Settings | None = None) -> async_sessionmaker[AsyncSession]:
    """Return the process-wide session factory.

    Args:
        settings: configuration override.

    Returns:
        async_sessionmaker[AsyncSession]: session factory bound to the engine.
    """
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(settings),
            class_=AsyncSession,
            expire_on_commit=False,  # keep attributes readable after commit
            autoflush=False,
        )
    return _session_factory


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding a request-scoped session.

    Commits on success, rolls back on exception, and always closes. The
    caller never manages the transaction boundary.

    Yields:
        AsyncSession: an open session.
    """
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


async def check_database(settings: Settings | None = None) -> tuple[bool, str]:
    """Probe database connectivity for the health endpoint.

    Args:
        settings: configuration override.

    Returns:
        tuple[bool, str]: ``(ok, detail)``. ``detail`` is an error
        summary on failure and never contains credentials.
    """
    from sqlalchemy import text

    try:
        engine = get_engine(settings)
        async with engine.connect() as conn:
            result = await conn.execute(text("SELECT 1"))
            return (result.scalar() == 1), "ok"
    except Exception as exc:
        # str(exc) can embed the DSN; log it but return a generic reason.
        logger.error("database health check failed: %s", exc)
        return False, exc.__class__.__name__


async def dispose_engine() -> None:
    """Dispose the engine, releasing all pooled connections."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        logger.info("database engine disposed")
    _engine = None
    _session_factory = None
