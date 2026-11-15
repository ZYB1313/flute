"""Shared harness for the batch-5 auth validation.

Kept separate from ``_validate_batch5.py`` so neither file grows past the
size where a single Write can land reliably, and so the HTTP and
service-layer checks share one set of fixtures.

Provides:
  * ``FakeCache``   -- in-memory stand-in for the Redis-backed Cache, with
    the two methods the auth service actually calls (``key``/``incr``).
  * ``make_settings``-- build an isolated Settings (dev mail, test secret).
  * ``scratch_dsn``  -- split/rebuild helpers for the throwaway database.
  * seed helpers for activation codes and the admin account.

Everything here is test scaffolding: it lives under ``scripts/`` (excluded
from mypy) and duck-types where that keeps it small.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
VERSIONS = BACKEND / "alembic" / "versions"
DEFAULT_DSN = "postgresql+asyncpg://kbsite:kbsite_dev_password@localhost:5432/kbsite"

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(cond: bool, label: str) -> None:
    """Record one assertion outcome."""
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        FAILURES.append(label)
        print(f"  FAIL  {label}")


def section(title: str) -> None:
    """Print a section banner."""
    print(f"\n[{title}]")


def summary() -> int:
    """Print totals and return a process exit code."""
    print("\n" + "=" * 72)
    print(f"checks run : {PASS + FAIL}")
    print(f"failures   : {FAIL}")
    if FAILURES:
        print("Failed checks:")
        for f in FAILURES:
            print(f"  - {f}")
    print("=" * 72)
    return 1 if FAIL else 0


class FakeCache:
    """In-memory cache exposing the surface the auth service uses.

    ``incr`` mirrors the real semantics that matter for the mail cap: the
    first call for a key returns 1, later calls increment, and the counter
    persists for the life of the fake (TTL is accepted but not enforced,
    since a test runs far inside any window).
    """

    def __init__(self) -> None:
        """Start empty."""
        self._data: dict[str, int] = {}

    @staticmethod
    def key(*parts: str) -> str:
        """Join key parts under a namespace, like the real Cache."""
        return ":".join(("kbsite-test", *parts))

    async def incr(self, key: str, ttl: int) -> int:  # noqa: ARG002 - ttl unused
        """Increment and return the new value."""
        self._data[key] = self._data.get(key, 0) + 1
        return self._data[key]

    async def get(self, key: str) -> str | None:
        """Return the counter as a string, or None."""
        v = self._data.get(key)
        return None if v is None else str(v)

    async def delete(self, *keys: str) -> int:
        """Delete keys, returning how many were present."""
        n = 0
        for k in keys:
            if k in self._data:
                del self._data[k]
                n += 1
        return n


def split_dsn(dsn: str) -> tuple[str, str, str, str, str, str]:
    """Break an asyncpg DSN into (scheme, user, password, host, port, db)."""
    rest = dsn.split("://", 1)[1]
    creds, location = rest.split("@", 1)
    user, password = creds.split(":", 1)
    hostport, db = location.split("/", 1)
    if ":" in hostport:
        host, port = hostport.split(":", 1)
    else:
        host, port = hostport, "5432"
    return "postgresql+asyncpg", user, password, host, port, db.split("?")[0]


def psql(dsn: str, sql: str, db_override: str | None = None) -> tuple[int, str]:
    """Run SQL through docker exec psql inside the postgres container."""
    _scheme, user, password, _host, _port, db = split_dsn(dsn)
    target_db = db_override or db
    container = os.environ.get("KBSITE_PG_CONTAINER", "kbsite-postgres")
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [
            "docker", "exec", "-e", f"PGPASSWORD={password}",
            container, "psql", "-U", user, "-d", target_db,
            "-t", "-A", "-v", "ON_ERROR_STOP=1", "-c", sql,
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def run_alembic(dsn: str, args: list[str]) -> tuple[int, str]:
    """Run an alembic subcommand against ``dsn``."""
    env = dict(os.environ)
    env["DATABASE_URL"] = dsn
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-m", "alembic", *args],
        cwd=str(BACKEND), env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def make_settings(**overrides: Any) -> Any:
    """Build an isolated Settings for auth tests.

    Defaults: dev mail (so codes are returned, never emailed), registration
    open, a fixed test secret, and a localhost Redis so the HTTP layer can
    reach the running cache. Callers override individual fields.
    """
    from app.core.config import Settings

    base: dict[str, Any] = {
        "app_env": "development",
        "dev_mode": True,
        "debug": False,
        "mail_backend": "dev",
        "secret_key": "batch5-test-secret-0123456789abcdef0123456789abcdef",
        "registration_enabled": True,
        # 127.0.0.1, NOT localhost: on this Windows host localhost resolves to
        # IPv6 ::1 first, but the compose Redis maps only IPv4 127.0.0.1:6379,
        # so a localhost DSN times out and every cache/ratelimit call silently
        # fails open. Pinning IPv4 makes the rate-limit path actually execute
        # instead of being bypassed by degradation.
        "redis_host": "127.0.0.1",
        "redis_port": 6379,
        "verify_code_ttl_seconds": 300,
        "verify_code_max_attempts": 3,
        "verify_code_resend_interval_seconds": 60,
        "max_active_sessions": 3,
        "access_token_ttl_minutes": 15,
        "refresh_token_ttl_days": 7,
    }
    base.update(overrides)
    return Settings(**base)


def uniq_email(domain: str = "example.com") -> str:
    """A unique address so tests never collide on the email unique index."""
    return f"u{uuid.uuid4().hex[:12]}@{domain}"


async def seed_activation_code(
    session: Any,
    *,
    raw: str,
    kind: str = "full",
    seats: int = 1,
    expire_in_days: int = 30,
    batch: str = "batch5-test",
) -> Any:
    """Insert an ActivationCode whose digest matches ``raw``."""
    from app.core.security import generate_activation_code, hash_activation_code
    from app.models.activation import ActivationCode
    from app.models.enums import CodeKind

    code = raw or generate_activation_code(16, "KB")
    row = ActivationCode(
        code_hash=hash_activation_code(code),
        code_prefix=code[:8],
        batch=batch,
        kind=CodeKind(kind),
        seats=seats,
        seats_used=0,
        expire_at=datetime.now(UTC) + timedelta(days=expire_in_days),
    )
    session.add(row)
    await session.flush()
    return code


async def seed_admin(session: Any, *, email: str, password: str) -> Any:
    """Insert an admin account with a bcrypt password hash."""
    from app.core.security import hash_password
    from app.models.enums import UserRole, UserStatus
    from app.models.user import User

    admin = User(
        email=email.strip().lower(),
        role=UserRole.ADMIN,
        status=UserStatus.ACTIVE,
        password_hash=hash_password(password),
    )
    session.add(admin)
    await session.flush()
    return admin
