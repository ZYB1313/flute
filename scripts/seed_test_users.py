"""Seed throwaway reader accounts for AI-chain and isolation testing (B6).

Creates 3-5 accounts with the fixed ``test_`` prefix, each holding an unlimited
licence, so the AI gateway and the H-group isolation tests have real principals to
run against. Without them every test would have to build its own accounts, and the
isolation cases -- which are about one user not seeing another's data -- need at
least two independent readers to mean anything.

NO BACK DOOR BY CONSTRUCTION
----------------------------
B6 forbids "any loggable back door or hard-coded password". Rather than generating
a password and printing it, these accounts have NO password at all:

* Readers authenticate with an emailed verification code (``login_with_code``),
  never a password -- that is the existing production flow, not a shortcut. In dev
  mail mode the code is returned to the caller and logged, so the account is
  usable without any credential being stored.
* ``password_hash`` stays NULL, so there is nothing to leak and nothing to guess.
  A database dump of these rows yields no credential.

The ``test_`` accounts are also ``role=user`` and the script never accepts a role
argument, so it cannot be used to mint an administrator. I7 requires admin
accounts to come only from ``create_admin.py`` or first-deployment init; this
script is deliberately incapable of that.

THE PLACEHOLDER CODES ARE BORN CONSUMED
---------------------------------------
B6 asks for "obvious placeholder activation codes". An obvious code that could be
REDEEMED would itself be a back door: anyone who guessed the pattern would get a
licence. So each placeholder row is created already spent --
``status=used``, ``seats_used=seats``, ``used_at`` set, ``used_by_user_id`` pointing
at its own account. It exists as an audit trail ("this test account came from this
placeholder"), and ``is_redeemable`` is False for it forever.

ENVIRONMENT GATE
----------------
``APP_ENV=production`` exits non-zero before any database connection is opened. The
gate reads the environment variable directly rather than the parsed settings, for
two reasons: it must fire even when the production config would itself be rejected
as unsafe (which raises first and would mask this clearer message), and it must not
need a working ``SECRET_KEY`` to refuse to run.

Run from the repository root::

    python scripts/seed_test_users.py
    python scripts/seed_test_users.py --count 3
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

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
from app.core.security import hash_activation_code  # noqa: E402
from app.models.activation import ActivationCode, License  # noqa: E402
from app.models.enums import (  # noqa: E402
    ActivationCodeStatus,
    CodeKind,
    LicenseStatus,
    UserRole,
    UserStatus,
)
from app.models.user import User  # noqa: E402
from app.models.user_activation import UserActivation  # noqa: E402

#: B6's fixed prefix. Every account and every placeholder code carries it, so the
#: whole set is identifiable -- and removable -- by one LIKE pattern.
TEST_PREFIX = "test_"

#: Batch label for the placeholder codes. Distinct from the ``hupijiao`` prefix the
#: payment pool allocates from, so ``acquire_code`` can never sell a test code to a
#: paying buyer even if its status were somehow reset.
PLACEHOLDER_BATCH = "test_seed_placeholder"

#: Environments the script will run in. Anything else is refused outright -- the
#: allow-list is safer than a deny-list because an unset or misspelled ``APP_ENV``
#: fails closed rather than open.
ALLOWED_ENVS = frozenset({"development", "dev", "test", "testing"})

#: Maps the aliases the gate accepts onto the value ``Settings`` will accept.
#:
#: ``Settings.app_env`` is ``Literal["development", "staging", "production"]``,
#: so ``dev`` / ``test`` / ``testing`` passed :func:`environment_gate` and then
#: crashed inside ``get_settings()`` with a pydantic ValidationError -- a
#: traceback, not a refusal, and one that reads like a broken install rather than
#: a naming mismatch. ``seed_demo_vault.py`` already carried this mapping; this
#: script was the one left behind (recorded in HANDOFF_P0-3 §4, never fixed).
ENV_ALIASES: Final[dict[str, str]] = {
    "dev": "development",
    "test": "development",
    "testing": "development",
}

#: Reserved domain, so these accounts can never collide with a real mailbox and can
#: never receive a verification code that someone actually reads.
EMAIL_DOMAIN = "example.test"

#: B6 asks for 3-5 accounts. The ceiling keeps a careless ``--count 10000`` from
#: writing ten thousand licences in one transaction.
_MIN_COUNT = 1
_MAX_COUNT = 5

_DEFAULT_COUNT = 5


@dataclass(slots=True)
class SeedResult:
    """What one seeding run did.

    Attributes:
        created: accounts created by this run.
        existing: accounts that already existed and were left untouched.
        emails: every test account now present, in creation order.
    """

    created: int = 0
    existing: int = 0
    emails: list[str] = field(default_factory=list)


def _now() -> datetime:
    """Timezone-aware current UTC time."""
    return datetime.now(UTC)


def environment_gate(app_env: str | None = None) -> str | None:
    """Decide whether the script may run in this environment.

    Reads ``APP_ENV`` directly rather than the parsed settings object. That is
    deliberate and load-bearing: under ``APP_ENV=production`` with development
    credentials, ``get_settings()`` raises "production config rejected" first, and
    the operator would see a configuration error instead of the clear statement
    that this script refuses to run in production. It also means the gate cannot
    be defeated by a broken config, and never needs a valid ``SECRET_KEY``.

    Args:
        app_env: environment name; defaults to the ``APP_ENV`` variable.

    Returns:
        str | None: a refusal message, or None when the environment is allowed.
    """
    resolved = (app_env if app_env is not None else os.environ.get("APP_ENV", "")).strip().lower()
    if resolved in ALLOWED_ENVS:
        return None
    return (
        f"seed_test_users 拒绝在 APP_ENV={resolved or '(未设置)'} 下执行。\n"
        "  测试账号只允许在 development / test 环境创建；生产环境（production）\n"
        "  直接报错退出，不写入任何账号。若确需在其它环境使用，请显式设置\n"
        "  APP_ENV=development 或 APP_ENV=test 后重试。"
    )


def normalize_app_env() -> str:
    """Rewrite an accepted ``APP_ENV`` alias to the value Settings will take.

    Returns:
        str: the canonical value now in the environment.

    Called **after** :func:`environment_gate`, never before it, so the gate still
    judges the name the operator actually set and the refusal message still
    quotes it. Normalising first would make the gate's own allow-list untestable
    and would silently rewrite a misspelled name into something that runs.
    """
    current = os.environ.get("APP_ENV", "").strip().lower()
    canonical = ENV_ALIASES.get(current, current)
    if canonical and canonical != current:
        os.environ["APP_ENV"] = canonical
    return canonical


def _placeholder_code(index: int) -> str:
    """Build the obvious placeholder code text for account ``index``.

    Deterministic on purpose: idempotency depends on the same run producing the
    same code text, so a second execution finds the existing row instead of
    inserting a duplicate and tripping the ``code_hash`` unique constraint.

    Args:
        index: 1-based account number.

    Returns:
        str: a code that is visibly a placeholder, not a guessable secret.
    """
    return f"{TEST_PREFIX.upper()}PLACEHOLDER-{index:02d}"


async def seed_test_users(
    session: AsyncSession, *, count: int = _DEFAULT_COUNT
) -> SeedResult:
    """Create the test accounts if they are missing, and never overwrite them.

    Idempotent: an account that already exists is counted as ``existing`` and left
    exactly as it is -- its licence, its consumed placeholder code and its ledger
    row are all preserved. That is what makes a repeated run safe to put in a
    container entrypoint or a test fixture without silently resetting state.

    Nothing here can produce an administrator. The role is hard-coded to ``user``
    and is not a parameter, so there is no argument to pass that would escalate --
    the same floor B4 sets for the redemption path and I7 pins with a test.

    Args:
        session: database session. The caller owns the commit boundary, which is
            what lets the test suite roll a run back.
        count: how many accounts to ensure exist, 1 to 5.

    Returns:
        SeedResult: created/existing counts and the account addresses.

    Raises:
        ValueError: ``count`` is outside the allowed range.
    """
    if count < _MIN_COUNT or count > _MAX_COUNT:
        raise ValueError(f"count 必须在 {_MIN_COUNT} 到 {_MAX_COUNT} 之间，收到 {count}")

    result = SeedResult()
    now = _now()

    for index in range(1, count + 1):
        email = f"{TEST_PREFIX}{index}@{EMAIL_DOMAIN}"
        existing_user = (
            await session.execute(select(User).where(User.email == email))
        ).scalar_one_or_none()
        if existing_user is not None:
            result.existing += 1
            result.emails.append(email)
            continue

        # role=user, status=active, password_hash left NULL. See the module
        # docstring: a passwordless account has no credential to leak, and readers
        # sign in with an emailed verification code anyway.
        user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
        session.add(user)
        await session.flush()

        plaintext = _placeholder_code(index)
        code = ActivationCode(
            code_hash=hash_activation_code(plaintext),
            code_prefix=plaintext[:8],
            batch=PLACEHOLDER_BATCH,
            kind=CodeKind.INTERNAL,
            seats=1,
            # BORN CONSUMED. A placeholder code anyone could guess must not be
            # redeemable, so it is recorded as already spent by its own account.
            seats_used=1,
            status=ActivationCodeStatus.USED,
            used_at=now,
            used_by_user_id=user.id,
            note="seed_test_users 占位码，创建即消耗，不可兑换",
        )
        session.add(code)
        await session.flush()

        # An unlimited licence so the accounts can actually read content; without
        # it every content route answers with the A6 expiry notice and the AI chain
        # tests would exercise the refusal path instead of the real one.
        session.add(
            License(
                user_id=user.id,
                code_id=code.id,
                start_at=now,
                expire_at=now + timedelta(days=3650),
                status=LicenseStatus.ACTIVE,
                # None means "every licensed space", so the isolation tests can
                # narrow per request instead of per seeded account.
                space_ids=None,
                allow_download=False,
            )
        )
        # The redemption ledger row, matching what a real redemption writes (B4
        # step 3), so the test accounts are shaped exactly like production ones.
        session.add(
            UserActivation(
                user_id=user.id,
                code_id=code.id,
                space_id=None,
                activated_at=now,
            )
        )
        await session.flush()

        result.created += 1
        result.emails.append(email)

    return result


def _parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse command-line arguments.

    Args:
        argv: arguments after the program name.

    Returns:
        argparse.Namespace: the requested account count.
    """
    parser = argparse.ArgumentParser(
        description="Seed test_ reader accounts for AI-chain and isolation testing.",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=_DEFAULT_COUNT,
        help=f"how many accounts to ensure exist (1-{_MAX_COUNT}, default {_DEFAULT_COUNT})",
    )
    return parser.parse_args(argv)


async def _run(args: argparse.Namespace) -> int:
    """Open a session, seed, and report.

    Args:
        args: parsed arguments.

    Returns:
        int: process exit code.
    """
    settings = get_settings()
    engine = create_async_engine(settings.sqlalchemy_url, poolclass=NullPool)
    factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )
    try:
        async with factory() as session:
            result = await seed_test_users(session, count=args.count)
            await session.commit()
    finally:
        await engine.dispose()

    print(f"[ok] created {result.created}, already present {result.existing}")
    for email in result.emails:
        print(f"     {email}  (role=user, password_hash=NULL)")
    # Deliberately does NOT print any credential: there is none. Sign-in is by
    # emailed verification code, generated at login time -- not stored here and not
    # knowable now, so printing a "password" line would be misleading.
    print("     sign in by verification code: POST /api/v1/auth/send-code then /auth/login")
    print("     (DEV_MODE=true makes the code appear in the app log at login time)")
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: arguments after the program name; defaults to ``sys.argv[1:]``.

    Returns:
        int: process exit code. 2 when the environment gate refused, else the run
        result. Distinct from 1 so a caller can tell "refused to run" from "ran and
        failed".
    """
    refused = environment_gate()
    if refused is not None:
        # Printed before argparse and before any database work: refusing to run
        # must not depend on the arguments being valid, and must not open a
        # connection it was told not to open.
        print(f"[refused] {refused}", file=sys.stderr)
        return 2

    # After the gate, so "allowed" also means "actually runs": dev/test/testing
    # are accepted above but rejected by Settings' Literal.
    normalize_app_env()

    args = _parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return asyncio.run(_run(args))
    except ValueError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
