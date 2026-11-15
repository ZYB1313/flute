"""Shared helpers for tests that need a REAL migrated database.

``conftest.py`` builds its scratch database with ``Base.metadata.create_all``.
That is the right choice for most tests, but it silently omits everything the
project expresses only in migration SQL:

* the ``kb_is_cjk`` / ``kb_bigram_tokenize`` / ``kb_search_vector`` functions
  (migration 0002), and
* ``node_contents.search_vector`` as a GENERATED STORED column.

Probed, not assumed: on a ``create_all`` database
``SELECT count(*) FROM pg_proc WHERE proname LIKE 'kb_%'`` returns **0** and
``search_vector`` reports ``is_generated = 'NEVER'``. Any test that exercises
full-text search therefore has to run against a database Alembic actually
built, or it is testing a schema that does not ship.

``tests/test_stage_p1_1_tables.py`` established this pattern for SQL assertions.
These helpers expose the same machinery to tests that need ORM sessions on top
of it -- which is what the H5 isolation cases require, since they assert on
search results, graph vertices and tag counts.

The scratch database is dropped in a ``finally`` block, so an interrupted run
cannot accumulate databases.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

_BACKEND_DIR = Path(__file__).resolve().parent.parent


def swap_database(url: str, dbname: str) -> str:
    """Return ``url`` with its database component replaced.

    Args:
        url: a SQLAlchemy URL.
        dbname: the database name to use instead.

    Returns:
        str: the rewritten URL, driver and credentials untouched.
    """
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{dbname}", parts.query, parts.fragment))


def admin_url() -> str:
    """URL of the maintenance database (``postgres`` by default).

    Returns:
        str: an async URL pointing at a database that always exists, which is the
        only place another database can be created from.
    """
    from app.core.config import get_settings, reset_settings_cache

    reset_settings_cache()
    maintenance = os.environ.get("POSTGRES_MAINT_DB", "postgres")
    return swap_database(get_settings().sqlalchemy_url, maintenance)


def run_alembic(dsn: str, *args: str) -> tuple[int, str]:
    """Run one alembic subcommand under ``backend/``.

    ``encoding='utf-8'`` + ``errors='replace'`` are required: alembic logs each
    revision's docstring first line, and the Windows locale codec (GBK) raises
    UnicodeDecodeError in the reader thread otherwise.

    Args:
        dsn: database URL, injected as ``DATABASE_URL``.
        *args: alembic subcommand and arguments.

    Returns:
        tuple[int, str]: exit code and combined stdout/stderr.
    """
    env = {**os.environ, "DATABASE_URL": dsn, "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no external input
        [sys.executable, "-m", "alembic", *args],
        cwd=str(_BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
        check=False,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


async def create_database(admin: str, name: str) -> None:
    """Create a scratch database, terminating stray backends first.

    Args:
        admin: maintenance-database URL.
        name: database name to create.
    """
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(admin, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await engine.dispose()


async def drop_database(admin: str, name: str) -> None:
    """Drop a scratch database, terminating backends that would block it.

    Args:
        admin: maintenance-database URL.
        name: database name to drop.
    """
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(admin, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :db AND pid <> pg_backend_pid()"
                ),
                {"db": name},
            )
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
    finally:
        await engine.dispose()


def new_scratch_name(prefix: str) -> str:
    """Build a collision-proof scratch database name.

    Args:
        prefix: identifies the owning test module in ``pg_stat_activity``.

    Returns:
        str: a unique database name.
    """
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def build_migrated_url(prefix: str) -> tuple[str, str, str]:
    """Reserve a scratch name and return everything needed to build it.

    Args:
        prefix: scratch-name prefix.

    Returns:
        tuple[str, str, str]: ``(admin_url, scratch_name, scratch_url)``.
    """
    admin = admin_url()
    name = new_scratch_name(prefix)
    return (admin, name, swap_database(admin, name))


def migrate_blocking(scratch_url: str) -> None:
    """Run ``alembic upgrade head`` from synchronous fixture code.

    A module-scoped fixture cannot be async under this project's pytest-asyncio
    configuration, so the migration runs on its own loop -- the same approach
    ``test_stage_p1_1_tables.py`` uses.

    Args:
        scratch_url: the database to migrate.

    Raises:
        AssertionError: the migration failed; the message carries alembic's tail.
    """
    code, out = run_alembic(scratch_url, "upgrade", "head")
    assert code == 0, f"alembic upgrade head failed:\n{out[-3000:]}"


__all__ = [
    "admin_url",
    "build_migrated_url",
    "create_database",
    "drop_database",
    "migrate_blocking",
    "new_scratch_name",
    "run_alembic",
    "swap_database",
]
