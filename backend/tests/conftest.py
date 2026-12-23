"""Pytest fixtures: one disposable PostgreSQL database for the whole session.

Why a real database rather than SQLite in memory:

The project's models use ``jsonb``, partial indexes (``postgresql_where``) and
a ``tsvector`` generated column. SQLite silently drops or mis-renders all
three, so a green SQLite suite would prove nothing about the schema that
actually ships. The existing ``scripts/_validate_batch*.py`` checkers reached
the same conclusion and each build a scratch database; this fixture does the
same thing under pytest so the two can coexist.

Isolation model:

* **session-scoped database** -- creating and dropping a PostgreSQL database
  costs hundreds of milliseconds, which would dominate a fast suite. One
  database per run is the right trade.
* **function-scoped transaction rollback** -- each test runs inside a
  transaction that is rolled back at teardown, so tests cannot see each
  other's rows. This is what makes the suite order-independent.

The scratch database is named with a random suffix and dropped in a
``finally`` block, so an interrupted run cannot accumulate databases.
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from collections.abc import AsyncGenerator, Iterator
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest

# Windows 开发机 sympy 子进程冷启动实测 8-10s，8s 判定预算会把所有确定性
# 判定降级成 uncertain（连带模型裁决替身失配）。测试环境放宽到 30s；
# Linux 生产默认 8s 不变（symbolic.py 读取 SOLVE_CHECK_TIMEOUT）。
if sys.platform == "win32":
    os.environ.setdefault("SOLVE_CHECK_TIMEOUT", "30")

from redis import asyncio as aioredis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

# Importing the models package registers every mapper on Base.metadata.
# Without it, create_all would build an empty schema and every test would
# fail with "relation does not exist" -- a confusing place to start debugging.
import app.models  # noqa: F401
from app.core.cache import reset_cache
from app.core.config import Settings, get_settings, reset_settings_cache
from app.core.ratelimit import reset_rate_limiter
from app.db.base import Base

#: Host of the scratch database, created once per session.
_scratch_name: str | None = None


def _swap_database(url: str, dbname: str) -> str:
    """Return ``url`` with its database component replaced.

    Args:
        url: a SQLAlchemy URL.
        dbname: the database name to use instead.

    Returns:
        str: the rewritten URL, driver and credentials untouched.
    """
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{dbname}", parts.query, parts.fragment))


def _make_settings() -> Settings:
    """Build settings for tests.

    Returns:
        Settings: real configuration, with the two things a test must never
        inherit from the developer's environment forced to safe values --
        dev mail (so no test can send real email) and no SQL echo.
    """
    reset_settings_cache()
    settings = get_settings()
    # Never let a test dispatch real mail, and never echo SQL into the log.
    settings.mail_backend = "dev"
    settings.db_echo = False
    return settings


@pytest.fixture(scope="session")
def event_loop_policy() -> Any:
    """Use the default policy; declared so pytest-asyncio does not warn."""
    import asyncio

    return asyncio.DefaultEventLoopPolicy()


@pytest.fixture(scope="session")
async def engine() -> AsyncGenerator[AsyncEngine, None]:
    """Create the scratch database and yield an engine bound to it.

    Yields:
        AsyncEngine: connected to a database that exists only for this run.
    """
    global _scratch_name

    settings = _make_settings()
    base_url = settings.sqlalchemy_url
    # `postgres` is the maintenance database that always exists on a fresh
    # cluster; connecting there is the only way to CREATE another database.
    admin_url = _swap_database(base_url, os.environ.get("POSTGRES_MAINT_DB", "postgres"))
    _scratch_name = f"kbsite_test_{uuid.uuid4().hex[:10]}"

    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with admin_engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{_scratch_name}"'))
    finally:
        await admin_engine.dispose()

    test_engine = create_async_engine(
        _swap_database(base_url, _scratch_name), poolclass=NullPool, future=True
    )
    try:
        async with test_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield test_engine
    finally:
        await test_engine.dispose()
        drop_engine = create_async_engine(
            admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool
        )
        try:
            async with drop_engine.connect() as conn:
                # A connection left open by a crashed test would make the DROP
                # fail and leak the database, so terminate first.
                await conn.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = :db AND pid <> pg_backend_pid()"
                    ),
                    {"db": _scratch_name},
                )
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{_scratch_name}"'))
        finally:
            await drop_engine.dispose()


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncGenerator[AsyncSession, None]:
    """Yield a session whose work is rolled back after the test.

    The nested-transaction ("join an external transaction") pattern: the
    fixture opens an outer transaction, hands the test a session bound to it,
    and rolls the outer one back at teardown. Commits inside the test
    therefore persist for the test's own duration but never escape it.

    Yields:
        AsyncSession: a session safe to commit on.
    """
    async with engine.connect() as conn:
        trans = await conn.begin()
        factory = async_sessionmaker(
            bind=conn,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
            join_transaction_mode="create_savepoint",
        )
        async with factory() as test_session:
            yield test_session
        await trans.rollback()


async def _clear_rate_limit_keys() -> None:
    """Delete the rate-limit counters this test run may have incremented.

    Args:
        None.

    The counters live in the SAME Redis the dev stack uses, with a ~60 second
    TTL, and every test hits them from 127.0.0.1. Resetting the in-process
    limiter singleton (below) does not touch them: several tests calling one
    rate-limited route therefore accumulate a shared count, and a later test
    that expects a 400 gets a 429 instead -- order-dependent, and invisible when
    the file runs alone. This clears exactly the ``kbsite:rl:*`` namespace and
    nothing else, so rendered-doc caches and other keys are untouched.

    Redis being unreachable is not a failure: the limiter degrades open by
    design, so tests still exercise the route.
    """
    settings = _make_settings()
    client = aioredis.from_url(settings.redis_dsn)
    try:
        async for key in client.scan_iter(match="kbsite:rl:*", count=200):
            await client.delete(key)
    except RedisError:
        pass
    finally:
        await client.aclose()


def _discard_global_db_engine() -> None:
    """Drop pooled asyncpg connections created on an earlier test's event loop.

    Every test gets a fresh asyncio loop, while the app-level engine is a
    process singleton. Reusing one of its pooled connections on a later loop
    produces Windows proactor ``NoneType.send`` errors under the full suite.
    ``close=False`` only drops this process's references without awaiting on a
    closed loop; the engine is lazily rebuilt on the next use.
    """
    from app.db import session as db_session

    engine = db_session._engine
    if engine is not None:
        engine.sync_engine.dispose(close=False)
    db_session._engine = None
    db_session._session_factory = None


@pytest.fixture(autouse=True)
def _reset_process_singletons() -> Iterator[None]:
    """Reset rate-limit state around every test.

    Two separate things have to happen, and doing only the first is what made a
    test pass alone but fail in a full run:

    1. **Drop the cache and rate-limiter singletons.** Both hold a Redis client
       bound to the event loop they were created on. pytest-asyncio gives each
       test function a FRESH loop, so a client cached by an earlier test points
       at a closed loop and raises ``RuntimeError: Event loop is closed`` on
       teardown.
    2. **Clear the counter keys in Redis itself.** See
       :func:`_clear_rate_limit_keys` -- these outlive the singleton and are
       shared across tests.

    Yields:
        Iterator[None]: the test runs between the two resets.
    """
    _discard_global_db_engine()
    reset_cache()
    reset_rate_limiter()
    asyncio.run(_clear_rate_limit_keys())
    yield
    _discard_global_db_engine()
    reset_cache()
    reset_rate_limiter()
    asyncio.run(_clear_rate_limit_keys())


@pytest.fixture(autouse=True)
def _offline_mx() -> Iterator[None]:
    """Never query real DNS from a test; unknown MX means "let it through".

    不用共享的 ``monkeypatch``：那会让它先于单例重置夹具建立、晚于它撤销，改过的
    环境变量就会漏进收尾阶段。
    """

    async def _unknown(_domain: str) -> None:
        return None

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.services.email_reputation._lookup_mx", _unknown)
        yield


@pytest.fixture
def settings() -> Settings:
    """Provide test settings to code that takes an explicit override.

    Returns:
        Settings: same instance the engine fixture configured.
    """
    return _make_settings()


# NOTE: there is deliberately no autouse fixture blocking ``socket.socket``.
# An earlier revision had one, intending to prove that no test reaches the
# network. It broke the entire suite instead: asyncpg opens its PostgreSQL
# connection through exactly that constructor, so patching it globally meant
# every test failed at fixture setup with a misleading "connection refused".
# Outbound HTTP is contained the ordinary way -- the afdian tests inject an
# ``httpx.MockTransport`` -- which keeps the database working.
