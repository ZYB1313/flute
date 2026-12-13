"""Schema-drift guard: migrations must produce the schema the models declare.

WHY THIS FILE EXISTS
--------------------
A real defect shipped in this batch and the whole suite passed. Four members
were added to ``AuditAction``; ``audit_logs.action`` is a ``str_enum`` column,
which renders as VARCHAR + CHECK with the allowed values **baked into the
constraint at CREATE TABLE time**. Migration 0001 therefore still carries the
old 29-value list, so on a migrated database every audit write for the new
actions violated the constraint — the afdian flow failed with a 409 while all
138 tests stayed green.

The reason the tests missed it is structural, and it is the whole point of this
file: ``conftest.py`` builds the test schema with ``Base.metadata.create_all``,
which reads the CURRENT models and so always emits the up-to-date constraint.
The real database is built by the MIGRATIONS, which are frozen text. Those two
paths can disagree, and nothing else in the suite compares them.

So this module builds a second scratch database by actually running
``alembic upgrade head``, then asserts that for every enum-backed column the
constraint in the migrated database allows exactly the members the model
declares. Any future enum addition without a matching migration fails here
immediately, at the commit that caused it, instead of at the first request that
tries to write an audit row.

Driver note: only ``asyncpg`` is installed (there is no psycopg2 in this image),
so everything here is async. The fixture is synchronous and drives the async
setup through ``asyncio.run`` so the migrations run exactly once per module
rather than once per test.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from sqlalchemy import Enum as SAEnum
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

#: Backend root: this file lives at ``backend/tests/``.
_BACKEND_DIR = Path(__file__).resolve().parent.parent

#: Matches the quoted literals inside a CHECK constraint definition, e.g.
#: ``ARRAY['login'::character varying, 'logout'::character varying]``.
_LITERAL_RE = re.compile(r"'([^']*)'::character varying")


def _swap_database(url: str, dbname: str) -> str:
    """Return ``url`` with its database component replaced.

    Args:
        url: a SQLAlchemy URL.
        dbname: the database name to substitute.

    Returns:
        str: the rewritten URL, driver and credentials untouched.
    """
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{dbname}", parts.query, parts.fragment))


def _sync_url(url: str) -> str:
    """Strip the asyncpg marker for tools that need a plain URL.

    Args:
        url: a ``postgresql+asyncpg://`` URL.

    Returns:
        str: the plain ``postgresql://`` form. Alembic's env.py re-adds the async
        engine itself when it sees the ``+asyncpg`` marker, so the scratch
        database is created with the async URL and this helper exists only for
        logging parity with the rest of the suite.
    """
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def _create_scratch(admin_url: str, scratch: str) -> None:
    """Create the scratch database.

    Args:
        admin_url: URL of the maintenance database (``postgres``).
        scratch: name of the database to create.
    """
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{scratch}"'))
    finally:
        await engine.dispose()


async def _drop_scratch(admin_url: str, scratch: str) -> None:
    """Terminate stray connections and drop the scratch database.

    Args:
        admin_url: URL of the maintenance database.
        scratch: name of the database to drop.
    """
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            # A connection left open by a failed test would make the DROP hang
            # or fail and leak the database, so terminate first.
            await conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :db AND pid <> pg_backend_pid()"
                ),
                {"db": scratch},
            )
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{scratch}"'))
    finally:
        await engine.dispose()


@pytest.fixture(scope="module")
def migrated_url() -> Iterator[str]:
    """Build a scratch database by running the real migrations, then drop it.

    Yields:
        Iterator[str]: an async SQLAlchemy URL for the fully-migrated database.
    """
    from app.core.config import get_settings, reset_settings_cache

    reset_settings_cache()
    settings = get_settings()
    base_url = settings.sqlalchemy_url
    admin_url = _swap_database(
        base_url, os.environ.get("POSTGRES_MAINT_DB", "postgres")
    )
    scratch = f"kbsite_mig_{uuid.uuid4().hex[:10]}"
    scratch_url = _swap_database(base_url, scratch)

    asyncio.run(_create_scratch(admin_url, scratch))

    env = {**os.environ, "DATABASE_URL": scratch_url}
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv, no shell, no user input
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=str(_BACKEND_DIR),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
        )
        assert result.returncode == 0, (
            f"alembic upgrade head failed:\n{result.stdout}\n{result.stderr}"
        )
        yield scratch_url
    finally:
        asyncio.run(_drop_scratch(admin_url, scratch))


def _enum_columns() -> list[tuple[str, str, set[str]]]:
    """Collect every enum-backed column and the values the models declare.

    Returns:
        list[tuple[str, str, set[str]]]: ``(table, column, allowed_values)`` for
        each ``str_enum`` column in the mapped metadata.
    """
    import app.models  # noqa: F401 - registers every mapper on Base.metadata
    from app.db.base import Base

    out: list[tuple[str, str, set[str]]] = []
    for table in Base.metadata.tables.values():
        for column in table.columns:
            col_type = column.type
            if isinstance(col_type, SAEnum) and col_type.native_enum is False:
                # `enums` holds exactly what SQLAlchemy emits into the CHECK
                # constraint, because str_enum pins values_callable to member
                # VALUES. Comparing against it is the model's own claim.
                out.append((table.name, column.name, set(col_type.enums)))
    return out


async def _read_constraint(
    url: str, table: str, column: str
) -> set[str] | None:
    """Read the allowed literals from a column's CHECK constraint.

    Args:
        url: the migrated database URL.
        table: table name.
        column: column name.

    Returns:
        set[str] | None: the literals in the constraint, or None when the column
        has no value-bearing CHECK constraint — itself a drift signal, reported
        by the caller rather than silently treated as "anything goes".
    """
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        """
                        SELECT pg_get_constraintdef(c.oid) AS def
                        FROM pg_constraint c
                        JOIN pg_attribute a
                          ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
                        WHERE c.conrelid = CAST(:tbl AS regclass)
                          AND c.contype = 'c'
                          AND a.attname = :col
                        """
                    ),
                    {"tbl": table, "col": column},
                )
            ).fetchall()
    finally:
        await engine.dispose()

    allowed: set[str] = set()
    found = False
    for (definition,) in rows:
        literals = _LITERAL_RE.findall(definition)
        if literals:
            found = True
            allowed.update(literals)
    return allowed if found else None


async def test_migrations_exist_and_reach_head(migrated_url: str) -> None:
    """Sanity check the fixture: the scratch database really was migrated."""
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            version = (
                await conn.execute(text("SELECT version_num FROM alembic_version"))
            ).scalar()
            has_audit = (
                await conn.execute(
                    text(
                        "SELECT to_regclass('public.audit_logs') IS NOT NULL"
                    )
                )
            ).scalar()
    finally:
        await engine.dispose()

    assert version, "alembic_version is empty after upgrade head"
    assert has_audit, "audit_logs missing after migration"


async def test_every_enum_constraint_matches_the_model(migrated_url: str) -> None:
    """The migrated CHECK constraint must allow exactly the model's members.

    This is the assertion that would have caught the AuditAction drift. It is
    written as one test over every enum column rather than one test per enum, so
    a NEW enum column is covered automatically without anyone remembering to add
    a case.
    """
    columns = _enum_columns()
    assert columns, "no enum columns found -- the collector is broken, not the schema"

    drift: list[str] = []
    for table, column, declared in columns:
        allowed = await _read_constraint(migrated_url, table, column)
        if allowed is None:
            drift.append(
                f"{table}.{column}: 迁移后没有 CHECK 约束（模型声明了 {len(declared)} 个取值）"
            )
            continue
        missing = declared - allowed
        extra = allowed - declared
        if missing or extra:
            parts = [f"{table}.{column}:"]
            if missing:
                parts.append(f"迁移缺少 {sorted(missing)}")
            if extra:
                parts.append(f"迁移多出 {sorted(extra)}")
            drift.append(" ".join(parts))

    assert not drift, (
        "迁移与模型的枚举取值不一致（新增枚举成员必须配一个迁移去替换 CHECK 约束）：\n  "
        + "\n  ".join(drift)
    )


async def test_audit_action_values_are_writable(migrated_url: str) -> None:
    """Behavioural proof: every AuditAction member can actually be inserted.

    The constraint comparison above is precise about WHAT drifted; this one
    proves the consequence is gone by doing what the application does. If a
    member were rejected here, ``write_audit`` would raise in production — which
    is exactly how the original defect surfaced.
    """
    from app.models.enums import AuditAction

    engine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            for action in AuditAction:
                await conn.execute(
                    text("INSERT INTO audit_logs (action, ts) VALUES (:action, now())"),
                    {"action": action.value},
                )
    finally:
        await engine.dispose()
