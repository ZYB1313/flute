"""Create (or reset) the administrator account.

This is the smallest thing that makes the admin console usable: an account with
``role=admin`` and a password, which is what ``POST /auth/admin/login`` checks.
Readers never get a password (they sign in with email codes), so this script is
the only supported way to create the first administrator.

WHY NOT JUST USE ``seed_demo.py``
---------------------------------
That script writes a whole demo library -- a space, folders, notes, tags, two
activation codes -- and creates its admin as a side effect. Fine for a local
sandbox, wrong for production, where you want an admin and nothing else. This
script touches exactly one row.

It also reads the REAL configuration (``get_settings()``, i.e. your ``.env``),
so ``SEED_ADMIN_EMAIL`` / ``SEED_ADMIN_PASSWORD`` are honoured and the account
is created against the database the app actually uses. ``seed_demo`` pins
localhost dev credentials instead.

BEHAVIOUR
---------
* Idempotent by default: if the address already exists and is already an admin,
  nothing changes and the exit code is 0. Re-running is safe.
* If the address exists but is NOT an admin, the script refuses rather than
  silently promoting it -- promoting an existing reader to admin is a privilege
  change that should be deliberate. Pass ``--promote`` to do it on purpose.
* ``--reset-password`` sets a new password on an existing admin, for a lost
  credential. Without it, an existing admin is left untouched.
* A password is required: from ``--password``, else ``SEED_ADMIN_PASSWORD``. The
  script never invents one silently and prints it -- a password nobody asked for
  and nobody recorded is a locked-out admin later. (Pass ``--generate`` to have
  it create and print one, when you genuinely want that.)

Run it inside the backend container::

    docker exec -it kbsite-app python -m scripts.create_admin
    # or via the task wrappers:  make admin   /   .\\scripts\\dev.ps1 admin

Options::

    python -m scripts.create_admin --email me@example.com --password '...'
    python -m scripts.create_admin --reset-password --password '...'
    python -m scripts.create_admin --generate
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.security import hash_password, validate_password_strength  # noqa: E402
from app.models.enums import UserRole, UserStatus  # noqa: E402
from app.models.user import User  # noqa: E402


def _generate_password() -> str:
    """Generate a strong URL-safe password.

    Returns:
        str: 24 random url-safe characters (~143 bits of entropy), enough to
        resist offline cracking of the bcrypt hash even if the database leaks.
    """
    return secrets.token_urlsafe(18)


def _reject_weak_password(password: str, *, generated: bool) -> bool:
    """Check a human-supplied password against the policy before it is written.

    Called only where a password is ABOUT TO BE WRITTEN, not unconditionally up
    front. That placement matters: this script is documented and used as an
    idempotent no-op ("admin already exists; nothing was changed"), and
    ``dev.ps1 admin`` runs it with ``-MustSucceed``. Validating before the
    database lookup would make that path fail on any deployment whose
    ``SEED_ADMIN_PASSWORD`` is a placeholder, aborting a run that was never going
    to touch a password at all.

    Generated passwords are exempt: they come from the OS CSPRNG with ~143 bits of
    entropy, far beyond what the policy asks for, and the weak-substring check
    could reject one on a false positive.

    Args:
        password: the password about to be hashed and stored.
        generated: whether it came from ``--generate`` rather than a human.

    Returns:
        bool: True when the password was rejected and the caller must abort.
    """
    if generated:
        return False
    weakness = validate_password_strength(password)
    if weakness is None:
        return False
    print(f"[error] password rejected: {weakness}")
    print("        use --generate for a strong password printed once")
    return True


def _parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse command-line arguments.

    Args:
        argv: arguments after the program name.

    Returns:
        argparse.Namespace: ``email``, ``password``, ``generate``,
        ``reset_password`` and ``promote``.
    """
    parser = argparse.ArgumentParser(
        description="Create or reset the administrator account.",
    )
    parser.add_argument(
        "--email",
        default=None,
        help="admin address (default: SEED_ADMIN_EMAIL from .env)",
    )
    parser.add_argument(
        "--password",
        default=None,
        help="admin password (default: SEED_ADMIN_PASSWORD from .env)",
    )
    parser.add_argument(
        "--generate",
        action="store_true",
        help="generate a strong password and print it once (overrides --password)",
    )
    parser.add_argument(
        "--reset-password",
        action="store_true",
        help="set a new password on an existing admin (for a lost credential)",
    )
    parser.add_argument(
        "--promote",
        action="store_true",
        help="promote an existing non-admin account to admin (deliberate act)",
    )
    return parser.parse_args(argv)


async def _run(args: argparse.Namespace) -> int:
    """Create, reset, promote or report on the admin account.

    Args:
        args: parsed arguments.

    Returns:
        int: process exit code. 0 on success or on a no-op; 1 when the script
        refused to act (missing password, or an existing non-admin without
        ``--promote``).
    """
    settings = get_settings()
    email = (args.email or settings.seed_admin_email).strip().lower()
    if not email:
        print("[error] no admin email: pass --email or set SEED_ADMIN_EMAIL")
        return 1

    if args.generate:
        password = _generate_password()
        generated = True
    else:
        password = args.password or settings.seed_admin_password
        generated = False
    if not password:
        print(
            "[error] no password: pass --password, set SEED_ADMIN_PASSWORD, "
            "or use --generate"
        )
        return 1

    engine = create_async_engine(settings.sqlalchemy_url, poolclass=NullPool)
    factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )
    try:
        async with factory() as session:
            existing = (
                await session.execute(select(User).where(User.email == email))
            ).scalar_one_or_none()

            if existing is None:
                if _reject_weak_password(password, generated=generated):
                    return 1
                admin = User(
                    email=email,
                    role=UserRole.ADMIN,
                    status=UserStatus.ACTIVE,
                    password_hash=hash_password(password),
                )
                session.add(admin)
                await session.commit()
                print(f"[ok] created admin {email}")
                if generated:
                    print(f"[ok] generated password: {password}")
                    print("     store it now -- it is not recoverable later")
                return 0

            if existing.role != UserRole.ADMIN and not args.promote:
                print(
                    f"[refused] {email} already exists and is NOT an admin.\n"
                    "          re-run with --promote to promote it deliberately."
                )
                return 1

            # Decide up front whether this run will write a password, because the
            # write condition below depends on ``changed`` -- which promote and
            # re-activate both set. Computing it first is what lets the policy
            # refusal happen BEFORE any field is mutated: otherwise the script
            # would print "[ok] promoted", then abort on a weak password and
            # leave the operator unsure what actually happened.
            promote_needed = existing.role != UserRole.ADMIN
            reactivate_needed = existing.status != UserStatus.ACTIVE
            will_write_password = (
                args.reset_password or generated or promote_needed or reactivate_needed
            )
            if will_write_password and _reject_weak_password(password, generated=generated):
                return 1

            changed = False
            if promote_needed:
                existing.role = UserRole.ADMIN
                changed = True
                print(f"[ok] promoted {email} to admin")
            if reactivate_needed:
                existing.status = UserStatus.ACTIVE
                changed = True
                print(f"[ok] re-activated {email}")
            if will_write_password:
                # Reset the password whenever one was explicitly requested, one
                # was generated, or the account was just promoted/activated --
                # in each of those cases the caller supplied a password and
                # expects it to take effect.
                existing.password_hash = hash_password(password)
                changed = True
                print(f"[ok] set password for {email}")
                if generated:
                    print(f"[ok] generated password: {password}")

            if changed:
                await session.commit()
            else:
                print(f"[skip] admin {email} already exists; nothing was changed.")
            return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: arguments after the program name; defaults to ``sys.argv[1:]``.

    Returns:
        int: process exit code.
    """
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
