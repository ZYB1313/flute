"""Alembic migration environment.

The database URL comes from the ``DATABASE_URL`` environment variable
rather than from ``alembic.ini``. That is not laziness: the URL contains
the database password, and ``alembic.ini`` is committed to version control.

Two drivers are in play and they must be handled differently:

* **online mode** -- ``postgresql+asyncpg://``. The project's engine is
  async, so migrations run through an ``async_engine`` and a synchronous
  connection handed to ``run_sync``.
* **offline mode** (``alembic upgrade head --sql``) -- no connection is
  made at all; SQL is emitted instead. ``asyncpg`` cannot be used here
  because there is no engine, and more importantly the emitted SQL is then
  fed to ``psql``. So the ``+asyncpg`` marker is stripped for offline use.
"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool
from sqlalchemy.engine import Connection

from alembic import context

# Make `app` importable when alembic is invoked from the backend directory
# or from anywhere else (e.g. `docker compose exec app alembic ...`).
BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

# Importing the models package registers every mapped class on
# Base.metadata. Without this, autogenerate would see an empty schema and
# emit a migration that drops all tables -- the single most dangerous
# Alembic footgun.
import app.models  # noqa: E402,F401  (side-effect import, deliberately unused)
from app.db.base import Base  # noqa: E402  (needs the sys.path fix above)

# Alembic Config object; gives access to values in alembic.ini.
config = context.config

# Configure Python logging from the ini file so `alembic` logs are visible.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# The schema autogenerate compares against.
target_metadata = Base.metadata


def _database_url() -> str:
    """Resolve the database URL from the environment.

    ``DATABASE_URL`` wins when set (this is what ``dev.ps1 migrate`` and the
    batch-4 validator pass explicitly). When it is empty -- which is exactly
    how docker compose runs the app: it injects the discrete ``POSTGRES_*``
    variables and an empty ``DATABASE_URL`` -- we fall back to the
    application's own :class:`~app.core.config.Settings`, which builds the
    URL from ``POSTGRES_*``.

    Reusing Settings rather than re-implementing the formula here is
    deliberate: the app connects through ``Settings.sqlalchemy_url``, so if
    Alembic built its URL differently the two could drift and migrations
    would target a different database than the running app. One source of
    truth means that cannot happen.

    Returns:
        An SQLAlchemy URL string. ``postgresql+asyncpg://`` for online use.

    Raises:
        RuntimeError: if neither ``DATABASE_URL`` nor enough ``POSTGRES_*``
            variables are present to build a URL. Failing loudly here is
            better than Alembic silently using the empty value from
            ``alembic.ini`` and reporting "no tables found".
    """
    url = os.environ.get("DATABASE_URL", "").strip()
    if url:
        return url

    from app.core.config import get_settings

    try:
        built = get_settings().sqlalchemy_url.strip()
    except Exception as exc:
        raise RuntimeError(
            "DATABASE_URL is unset and could not be derived from POSTGRES_*: "
            f"{exc}"
        ) from exc
    if not built:
        raise RuntimeError(
            "DATABASE_URL is not set and no POSTGRES_* fallback produced a URL. "
            "Alembic reads the connection string from the environment, never "
            "from alembic.ini, because that file is committed and the URL "
            "contains the database password."
        )
    return built


def _sync_url(url: str) -> str:
    """Convert an async driver URL into its synchronous equivalent.

    Offline mode and a few Alembic internals cannot use ``asyncpg``; they
    need either a plain ``postgresql://`` URL or a sync driver such as
    ``psycopg2``. Only the driver marker is touched -- user, password, host
    and database are passed through untouched.

    Args:
        url: The URL as configured, e.g. ``postgresql+asyncpg://u:p@h/db``.

    Returns:
        The URL with ``+asyncpg`` removed.
    """
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    Emits SQL to stdout instead of connecting. This is what
    ``alembic upgrade head --sql`` uses, and it is how a DBA can review a
    migration before it touches a production database.
    """
    url = _sync_url(_database_url())
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        # Emit CREATE/DROP INDEX CONCURRENTLY-safe output and keep the
        # migration reviewable by a human.
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """Configure and run migrations against an established connection.

    Split out because the async path needs to hand a sync connection into
    ``run_sync``, and both paths must configure ``context`` identically.
    """
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # compare_type catches VARCHAR(32) -> VARCHAR(64) style changes that
        # a name-only comparison misses.
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Create an async engine and run migrations inside it."""
    # Imported here rather than at module scope so that offline mode -- which
    # never needs an async engine or the asyncpg driver -- still works.
    from sqlalchemy.ext.asyncio import async_engine_from_config

    configuration = config.get_section(config.config_ini_section) or {}
    configuration["sqlalchemy.url"] = _database_url()

    connectable = async_engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode against a live database."""
    url = _database_url()

    if "+asyncpg" in url:
        # The project runs on an async driver; drive migrations through an
        # async engine.
        import asyncio

        asyncio.run(run_async_migrations())
        return

    # A sync URL (psycopg2) was supplied -- e.g. by a DBA running migrations
    # from a maintenance shell. Honour it without forcing an async engine.
    configuration = config.get_section(config.config_ini_section) or {}
    configuration["sqlalchemy.url"] = url
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        do_run_migrations(connection)

    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
