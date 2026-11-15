"""Batch-5 validation: the auth stack against a live PostgreSQL.

Batch 5 ships email delivery, the auth service (codes, registration, login,
sessions, audience isolation) and the /auth routes. Static checks prove the
code parses; this proves it *works* -- registration really consumes a code,
a user token really cannot reach an admin route, an expired licence really
stops granting content, and so on.

The checks are split across three modules so no single file grows past the
size one Write can land reliably:

  * ``_b5_support`` -- fixtures: FakeCache, settings factory, seed helpers,
    scratch-DB plumbing.
  * ``_b5_service`` -- calls app.services.auth directly with injected
    settings (no HTTP, no Redis). The permission red-line lives here.
  * ``_b5_http``    -- drives the real FastAPI app over an ASGI transport.

Flow: create a throwaway database, migrate it to head, run service checks
then HTTP checks, then drop the database. A dedicated scratch DB (not the
compose ``kbsite`` one) means this can run while the dev stack is up.

Requires a running PostgreSQL on the given DSN. Point --dsn elsewhere to
target a different cluster.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
# The service/HTTP checks import `app.*` in-process (batch 4 only shelled out
# to alembic), so the backend package root must be importable from here.
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(ROOT / "scripts"))

import _b5_http  # noqa: E402
import _b5_service  # noqa: E402
from _b5_support import (  # noqa: E402
    DEFAULT_DSN,
    check,
    psql,
    run_alembic,
    section,
    split_dsn,
    summary,
)


async def _amain(dsn: str, scratch: str, scratch_dsn: str, secret: str) -> int:
    """Create the scratch DB, migrate, run both check layers, report.

    Args:
        dsn: DSN of an existing database used to issue CREATE/DROP DATABASE.
        scratch: name of the throwaway database.
        scratch_dsn: DSN pointing at the scratch database.
        secret: SECRET_KEY for the HTTP layer's token signing.

    Returns:
        int: process exit code (0 when every check passed).
    """
    scheme, user, password, host, port, base_db = split_dsn(dsn)

    print("=" * 72)
    print("kb-site batch 5 validation (auth on live PostgreSQL)")
    print("=" * 72)

    section("0. create + migrate the scratch database")
    code, out = psql(dsn, f'CREATE DATABASE "{scratch}"', db_override=base_db)
    check(code == 0, f"created {scratch}" if code == 0 else f"create failed: {out.strip()}")
    if code != 0:
        return summary()
    for ext in ("pg_trgm", "unaccent"):
        code, _ = psql(dsn, f"CREATE EXTENSION IF NOT EXISTS {ext}", db_override=scratch)
        check(code == 0, f"extension {ext} installed")

    try:
        code, out = run_alembic(scratch_dsn, ["upgrade", "head"])
        check(code == 0, f"alembic upgrade head exit={code}")
        if code != 0:
            for line in out.splitlines()[-20:]:
                print(f"    {line}")
            return summary()

        # Build an isolated engine/session for the SERVICE layer. The HTTP
        # layer builds its own from the environment inside _b5_http.run.
        os.environ["DATABASE_URL"] = scratch_dsn
        os.environ["SECRET_KEY"] = secret
        os.environ["APP_ENV"] = "development"
        os.environ["MAIL_BACKEND"] = "dev"

        from app.core.config import reset_settings_cache
        from app.db.session import dispose_engine, get_session_factory
        from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession
        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlalchemy.pool import NullPool

        reset_settings_cache()
        from _b5_support import make_settings

        settings = make_settings(secret_key=secret)

        engine = create_async_engine(scratch_dsn, poolclass=NullPool, future=True)
        factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
        )

        section("1. service layer (app.services.auth)")
        await _b5_service.run(factory, settings)

        await engine.dispose()

        section("2. HTTP layer (real FastAPI app over ASGI)")
        await _b5_http.run(scratch_dsn, secret)

    finally:
        section("9. drop the scratch database")
        # Drop our engine first so no connection holds the DB open.
        try:
            from app.db.session import dispose_engine as _dispose

            await _dispose()
        except Exception:  # noqa: BLE001 - best effort on teardown
            pass
        code, out = psql(dsn, f'DROP DATABASE IF EXISTS "{scratch}"', db_override=base_db)
        check(code == 0, f"dropped {scratch}" if code == 0 else f"drop failed: {out.strip()}")

    return summary()


def main() -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    args = parser.parse_args()

    _scheme, _user, _password, host, port, base_db = split_dsn(args.dsn)
    scratch = f"kbsite_b5_{uuid.uuid4().hex[:10]}"
    scheme = "postgresql+asyncpg"
    user = _user
    password = _password
    scratch_dsn = f"{scheme}://{user}:{password}@{host}:{port}/{scratch}"
    secret = "batch5-validation-secret-0123456789abcdef0123456789abcdef"

    return asyncio.run(_amain(args.dsn, scratch, scratch_dsn, secret))


if __name__ == "__main__":
    raise SystemExit(main())
