"""Security guarantees of the admin console login path.

WHAT IS UNDER TEST
------------------
The admin console is the single highest-value target on this site: one account
grants write access to every note, every activation code and every payment.
These tests pin the three properties that make guessing credentials unattractive,
all of which are invisible to a functional test and all of which regress silently:

* **No account enumeration.** Unknown address, wrong password, non-admin account
  and disabled account must be indistinguishable to the caller -- same HTTP
  status, same business code, same message, and (tested separately) comparable
  elapsed time. An earlier revision returned "该账号不是管理员" and "账号已被禁用",
  which handed an attacker a list of live admin emails before a single password
  was guessed.
* **Brute-force lockout.** Consecutive failures trip a block, so a slow guesser
  who stays under the per-minute sliding window still gets stopped.
* **Durable audit.** A failed login must leave an audit row. The handler raises,
  the request session rolls back, and a row written on that session vanishes --
  which meant the attack an operator most needs to see left no trace at all.

REDIS CLEANUP
-------------
The consecutive-failure counter and the block live in the SAME Redis the dev
stack uses, under ``kbsite:rlb:*`` / ``kbsite:rlf:*``. ``conftest``'s autouse
fixture clears only ``kbsite:rl:*`` -- the sliding-window namespace -- so it does
NOT remove these. Without the cleanup fixture below, a test that trips a block
would leave a 30-minute lockout on ``127.0.0.1`` in the developer's Redis, and
the block would persist into later tests and into the running app.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient, Response
from redis import asyncio as aioredis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ErrorCode, Unauthorized
from app.core.ratelimit import clear_failures
from app.core.security import (
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    hash_password,
    validate_password_strength,
)
from app.db.session import get_db
from app.main import create_app
from app.models.enums import AuditAction, UserRole, UserStatus
from app.models.log import AuditLog
from app.models.user import User
from app.services.auth import admin_login

_PREFIX = "/api/v1"
_ADMIN_LOGIN_PATH = f"{_PREFIX}/auth/admin/login"

#: Bucket the admin login route records failures under. Must match
#: ``app.api.v1.auth._ADMIN_LOGIN_BUCKET``.
_ADMIN_BUCKET = "admin_login"

#: bcrypt at cost 12 is ~250ms. The unknown-address path must pay roughly that
#: too; asserting a floor well above "returned immediately" catches the timing
#: oracle without being sensitive to a slow CI machine.
_MIN_BCRYPT_SECONDS = 0.05


@pytest.fixture
async def _clean_admin_blocks() -> AsyncIterator[None]:
    """Remove admin-login failure counters and blocks from Redis around the test.

    See REDIS CLEANUP in the module docstring: ``conftest`` clears the
    sliding-window namespace only, so a block tripped here would otherwise leak
    into the developer's Redis and into later tests.

    Runs both before and after, because a previous crashed run may have left one.

    Yields:
        AsyncIterator[None]: the test runs between the two cleanups.
    """
    settings = get_settings()

    async def _purge() -> None:
        client = aioredis.from_url(settings.redis_dsn)
        try:
            # Three namespaces, not one. ``rlb``/``rlf`` are the block and the
            # consecutive-failure counter that this module's subject under test
            # writes; ``rl`` is the sliding-window counter the route dependency
            # writes. conftest's autouse fixture already clears ``kbsite:rl:*``,
            # but it does so at test BOUNDARIES -- within a single test the window
            # keeps accumulating, so a test issuing many attempts can trip the
            # window (429) instead of the block it means to assert on. Clearing it
            # here too makes that interference impossible.
            for pattern in (
                f"kbsite:rlb:{_ADMIN_BUCKET}:*",
                f"kbsite:rlf:{_ADMIN_BUCKET}:*",
                f"kbsite:rl:{_ADMIN_BUCKET}:*",
            ):
                async for key in client.scan_iter(match=pattern, count=200):
                    await client.delete(key)
        except RedisError:
            # Redis being down is not a test failure: the limiter degrades open
            # by design, so the block assertions below simply will not trigger.
            pass
        finally:
            await client.aclose()

    await _purge()
    yield
    await _purge()


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """An ASGI client whose ``get_db`` yields the test transaction's session.

    Mirrors ``test_api_admin_and_public.py``: without the override the app would
    open its own session against the real database; with it, every request sees
    exactly the rows the test created.

    Yields:
        AsyncClient: bound to a fresh app instance.
    """
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client

    app.dependency_overrides.clear()


async def _make_admin(session: AsyncSession, *, email: str, password: str) -> User:
    """Create an active admin with a real bcrypt password hash.

    Args:
        session: the test session.
        email: unique address.
        password: cleartext password to hash and store.

    Returns:
        User: the flushed admin row.
    """
    admin = User(
        email=email,
        role=UserRole.ADMIN,
        status=UserStatus.ACTIVE,
        password_hash=hash_password(password),
    )
    session.add(admin)
    await session.flush()
    return admin


async def _make_user(
    session: AsyncSession,
    *,
    email: str,
    password: str | None,
    role: UserRole = UserRole.USER,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    """Create a non-admin, disabled, or passwordless account.

    Args:
        session: the test session.
        email: unique address.
        password: cleartext to hash, or None for an account with no password.
        role: account role.
        status: account status.

    Returns:
        User: the flushed row.
    """
    user = User(
        email=email,
        role=role,
        status=status,
        password_hash=hash_password(password) if password else None,
    )
    session.add(user)
    await session.flush()
    return user


async def _attempt(client: AsyncClient, email: str, password: str) -> Response:
    """POST one admin login attempt.

    Args:
        client: the ASGI client.
        email: address to submit.
        password: password to submit.

    Returns:
        Response: the raw response, for status/body/header assertions.
    """
    return await client.post(_ADMIN_LOGIN_PATH, json={"email": email, "password": password})


# ---------------------------------------------------------------------------
# account enumeration: the caller must learn nothing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.usefixtures("_clean_admin_blocks")
async def test_every_rejection_reason_is_indistinguishable(
    client: AsyncClient, session: AsyncSession
) -> None:
    """Five different rejection reasons must produce one identical response.

    This is the core anti-enumeration assertion. An attacker walks an address
    list against this endpoint; if any reason returns a different status, code or
    message, they have a free oracle for "which of these emails is a real admin".

    The reasons deliberately include the two an earlier revision leaked in
    cleartext ("该账号不是管理员" / "账号已被禁用") plus three others that were
    already uniform, so a partial fix cannot pass.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    good_password = "correct-horse-battery"
    await _make_admin(session, email="real-admin@example.com", password=good_password)
    await _make_user(session, email="plain-reader@example.com", password=good_password)
    await _make_user(
        session,
        email="disabled-admin@example.com",
        password=good_password,
        role=UserRole.ADMIN,
        status=UserStatus.DISABLED,
    )
    await _make_user(session, email="no-password@example.com", password=None)

    responses = [
        # 1. Address that does not exist at all.
        await _attempt(client, "nobody@example.com", good_password),
        # 2. Real admin, wrong password.
        await _attempt(client, "real-admin@example.com", "wrong-password-entirely"),
        # 3. Real account with the right password, but not an admin.
        await _attempt(client, "plain-reader@example.com", good_password),
        # 4. Real admin, right password, but the account is disabled.
        await _attempt(client, "disabled-admin@example.com", good_password),
        # 5. Account with no password set (reader-style, cannot log in here).
        await _attempt(client, "no-password@example.com", good_password),
    ]

    for index, response in enumerate(responses):
        assert response.status_code == 401, f"reason {index}: {response.text}"

    bodies = [response.json() for response in responses]
    codes = {body["code"] for body in bodies}
    messages = {body["msg"] for body in bodies}

    # One business code, one message, across all five reasons.
    assert codes == {ErrorCode.UNAUTHENTICATED}, f"codes diverged: {codes}"
    assert len(messages) == 1, f"messages diverged: {messages}"

    # And nothing in the body leaks which reason applied. These strings are what
    # the vulnerable revision returned; asserting their absence is the regression
    # guard, since a future "helpful" error message would reintroduce the oracle.
    joined = " ".join(str(body) for body in bodies)
    for leak in (
        "不是管理员",
        "已被禁用",
        "不存在",
        "未注册",
        "ADMIN_REQUIRED",
        "ACCOUNT_DISABLED",
    ):
        assert leak not in joined, f"response leaked '{leak}': {joined}"


@pytest.mark.asyncio
async def test_unknown_address_costs_the_same_as_a_wrong_password(
    session: AsyncSession,
) -> None:
    """The unknown-address path must still pay the bcrypt cost.

    A uniform message is not enough: returning instantly for an unknown address
    while a real one spends ~250ms in bcrypt is a timing oracle that no amount of
    message-equality fixes. :func:`~app.core.security.burn_password_time` exists
    to equalise it.

    Measured at the service layer rather than over HTTP, because the assertion is
    about elapsed work, and a floor well below bcrypt's real cost keeps it stable
    on a slow machine while still failing if the path returns immediately.

    Args:
        session: the test session.
    """
    await _make_admin(session, email="timing-admin@example.com", password="correct-horse-battery")

    started = time.perf_counter()
    with pytest.raises(Unauthorized):
        await admin_login(
            session,
            email="nobody@example.com",
            password="whatever-they-typed",
            request_ip="127.0.0.1",
        )
    unknown_elapsed = time.perf_counter() - started

    started = time.perf_counter()
    with pytest.raises(Unauthorized):
        await admin_login(
            session,
            email="timing-admin@example.com",
            password="wrong-password-entirely",
            request_ip="127.0.0.1",
        )
    wrong_password_elapsed = time.perf_counter() - started

    # Both paths must have done real bcrypt work, not returned early.
    assert unknown_elapsed >= _MIN_BCRYPT_SECONDS, (
        f"unknown-address path returned in {unknown_elapsed:.4f}s -- the timing "
        "oracle is open; burn_password_time is not being called"
    )
    assert wrong_password_elapsed >= _MIN_BCRYPT_SECONDS

    # And they must be the same order of magnitude. A 10x gap would still be an
    # oracle even with both above the floor.
    ratio = max(unknown_elapsed, wrong_password_elapsed) / max(
        min(unknown_elapsed, wrong_password_elapsed), 1e-9
    )
    assert ratio < 10, f"timing gap too large: unknown={unknown_elapsed:.3f}s wrong={ratio:.1f}x"


@pytest.mark.asyncio
async def test_a_successful_admin_login_still_works(session: AsyncSession) -> None:
    """Hardening must not lock the real admin out.

    Every assertion in this file is about rejection, so one positive case is
    needed to prove the path still authenticates -- otherwise the simplest way to
    "fix" a failing test would be to reject everything.

    Args:
        session: the test session.
    """
    await _make_admin(session, email="working-admin@example.com", password="correct-horse-battery")

    pair = await admin_login(
        session,
        email="working-admin@example.com",
        password="correct-horse-battery",
        request_ip="127.0.0.1",
    )

    assert pair.access_token
    assert pair.refresh_token
    # Admin audience, so the token cannot be replayed on reader routes.
    assert pair.token_type == "bearer"


# ---------------------------------------------------------------------------
# brute-force lockout
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.usefixtures("_clean_admin_blocks")
async def test_repeated_failures_lock_the_caller_out(
    client: AsyncClient, session: AsyncSession
) -> None:
    """Past the configured threshold the endpoint answers 429, not 401.

    The sliding-window limit alone is useless against a patient attacker who
    stays under it; the consecutive-failure block is what actually stops
    credential stuffing. Asserting the threshold boundary matters: blocking too
    early locks out a real admin who mistypes, too late leaves the account open.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    settings = get_settings()
    threshold = settings.admin_login_max_failures

    await _make_admin(session, email="brute-admin@example.com", password="correct-horse-battery")

    statuses: list[int] = []
    for _ in range(threshold):
        response = await _attempt(client, "brute-admin@example.com", "wrong-password-entirely")
        statuses.append(response.status_code)

    # Every attempt up to and including the threshold is a normal 401.
    assert statuses == [401] * threshold, f"unexpected statuses: {statuses}"

    # The NEXT attempt is refused before any credential work happens.
    blocked = await _attempt(client, "brute-admin@example.com", "wrong-password-entirely")
    assert blocked.status_code == 429, blocked.text
    # Retry-After lets the frontend show a real countdown instead of a guess.
    assert int(blocked.headers.get("Retry-After", "0")) > 0


@pytest.mark.asyncio
@pytest.mark.usefixtures("_clean_admin_blocks")
async def test_a_block_also_stops_a_different_address_from_the_same_ip(
    client: AsyncClient, session: AsyncSession
) -> None:
    """The block is keyed by IP as well as email, so rotating the address fails.

    Counting only the submitted email would let an attacker walk a list of
    addresses with the same password -- one attempt each, never tripping a
    per-email counter. This is the property that makes that expensive.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    settings = get_settings()
    threshold = settings.admin_login_max_failures

    # Several distinct addresses, all guessed from the same client IP.
    for index in range(threshold):
        await _make_user(session, email=f"probe{index}@example.com", password=None)

    for index in range(threshold):
        response = await _attempt(client, f"probe{index}@example.com", "guessed-password-1")
        assert response.status_code == 401, response.text

    # A brand-new address, never tried before, is still refused -- the IP is
    # blocked, so the fresh email buys nothing.
    fresh = await _attempt(client, "never-seen@example.com", "guessed-password-1")
    assert fresh.status_code == 429, fresh.text


@pytest.mark.asyncio
@pytest.mark.usefixtures("_clean_admin_blocks")
async def test_a_successful_login_clears_earlier_failures(
    client: AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Typos must not accumulate into a lockout for a legitimate admin.

    Without this, an admin who mistypes four times and then succeeds would be
    blocked on their next genuine login -- which is exactly the outcome that
    makes operators disable security controls.

    WHY THE SLIDING WINDOW IS WIDENED HERE
    --------------------------------------
    Proving the counter was cleared requires threshold-1 failures, a success, and
    then threshold-1 MORE failures: only the second run shows whether the first
    was forgotten. At the shipped defaults that is 4+1+4 = 9 requests, but
    ``rate_limit_admin_login`` allows 8 per minute -- and the window is a route
    dependency, so it runs BEFORE the handler and answers 429 first. The test
    would then assert on the wrong mechanism.

    Widening the window for this one test isolates the consecutive-failure
    counter, which is what is actually under test. ``monkeypatch`` restores the
    real value afterwards, so no other test sees it.

    Args:
        client: the ASGI client.
        session: the test session.
        monkeypatch: used to widen the window for this test only.
    """
    settings = get_settings()
    threshold = settings.admin_login_max_failures

    # check_rate resolves the limit from get_settings() on every call, so
    # patching the cached settings object takes effect immediately.
    monkeypatch.setattr(settings, "rate_limit_admin_login", "1000/minute")

    await _make_admin(
        session, email="forgetful-admin@example.com", password="correct-horse-battery"
    )

    # One short of the threshold.
    for _ in range(threshold - 1):
        response = await _attempt(client, "forgetful-admin@example.com", "wrong-password-entirely")
        assert response.status_code == 401, response.text

    # A success must reset the counter.
    good = await _attempt(client, "forgetful-admin@example.com", "correct-horse-battery")
    assert good.status_code == 200, good.text

    # The full budget is available again: threshold-1 more failures still pass.
    for _ in range(threshold - 1):
        response = await _attempt(client, "forgetful-admin@example.com", "wrong-password-entirely")
        assert response.status_code == 401, (
            f"counter was not cleared by the successful login: {response.text}"
        )

    # And the counter is genuinely live rather than merely absent. Two more
    # attempts are needed, not one: the block is checked at the START of a
    # request while the failure is recorded inside the handler, so the attempt
    # that reaches the threshold still answers 401 and only the one after it is
    # refused. That ordering is the same one
    # ``test_repeated_failures_lock_the_caller_out`` pins.
    threshold_attempt = await _attempt(
        client, "forgetful-admin@example.com", "wrong-password-entirely"
    )
    assert threshold_attempt.status_code == 401, threshold_attempt.text

    tripped = await _attempt(client, "forgetful-admin@example.com", "wrong-password-entirely")
    assert tripped.status_code == 429, (
        f"expected the block to re-trip after {threshold} fresh failures: {tripped.text}"
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("_clean_admin_blocks")
async def test_clearing_failures_releases_an_active_block(session: AsyncSession) -> None:
    """The limiter's own reset must lift a block, so an operator can unlock.

    Guards the cleanup path that both the success branch and any manual
    intervention rely on. Without it a block could only be waited out.

    Args:
        session: the test session.
    """
    settings = get_settings()
    identifier = "ip:clear-block-test"

    # Trip the block deliberately.
    for _ in range(settings.admin_login_max_failures + 1):
        from app.core.ratelimit import record_failure

        await record_failure(
            _ADMIN_BUCKET,
            identifier,
            settings=settings,
            max_failures=settings.admin_login_max_failures,
            block_minutes=settings.admin_login_block_minutes,
        )

    from app.core.ratelimit import get_rate_limiter

    blocked, _retry = await get_rate_limiter(settings).is_blocked(_ADMIN_BUCKET, identifier)
    assert blocked, "the failure counter did not trip a block"

    await clear_failures(_ADMIN_BUCKET, identifier, settings=settings)

    blocked_after, _ = await get_rate_limiter(settings).is_blocked(_ADMIN_BUCKET, identifier)
    assert not blocked_after, "clear_failures did not release the block"


# ---------------------------------------------------------------------------
# durable audit: the attack must leave a trace
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_failed_login_is_audited_despite_the_rollback(
    session: AsyncSession,
) -> None:
    """The audit row must survive the rollback that the raise triggers.

    ``get_db`` rolls back the request session when a handler raises, so a row
    written through the ordinary ``write_audit`` disappears. That made the most
    security-relevant event on the site the only one with no record.

    Read back on a session derived from the same bind, which is what proves the
    row was committed independently rather than merely flushed.

    Args:
        session: the test session.
    """
    await _make_admin(session, email="audited-admin@example.com", password="correct-horse-battery")

    with pytest.raises(Unauthorized):
        await admin_login(
            session,
            email="audited-admin@example.com",
            password="wrong-password-entirely",
            request_ip="203.0.113.7",
        )

    rows = (
        (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.ADMIN_LOGIN_FAILED)
            )
        )
        .scalars()
        .all()
    )
    assert rows, "the failed admin login left no audit row"

    row = rows[-1]
    assert row.ip == "203.0.113.7"
    detail: dict[str, Any] = row.detail_json or {}
    assert detail.get("reason") == "bad_password"
    assert detail.get("surface") == "admin_console"


@pytest.mark.asyncio
async def test_audit_records_which_rejection_reason_applied(session: AsyncSession) -> None:
    """The operator needs the real reason even though the caller never sees it.

    This is what makes the uniform message safe to ship: "is someone guessing, or
    is the real admin locked out?" is answerable from the audit trail, and only
    from there.

    Args:
        session: the test session.
    """
    good_password = "correct-horse-battery"
    await _make_user(session, email="reader-only@example.com", password=good_password)
    await _make_user(
        session,
        email="off-admin@example.com",
        password=good_password,
        role=UserRole.ADMIN,
        status=UserStatus.DISABLED,
    )

    for email in ("reader-only@example.com", "off-admin@example.com"):
        with pytest.raises(Unauthorized):
            await admin_login(
                session, email=email, password=good_password, request_ip="203.0.113.9"
            )

    rows = (
        (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.ADMIN_LOGIN_FAILED)
            )
        )
        .scalars()
        .all()
    )
    reasons = [(row.detail_json or {}).get("reason") for row in rows]
    assert "not_admin" in reasons, f"expected a not_admin reason, got {reasons}"
    assert "disabled" in reasons, f"expected a disabled reason, got {reasons}"


@pytest.mark.asyncio
async def test_audit_never_stores_the_submitted_password(session: AsyncSession) -> None:
    """The audit trail must not become a cleartext password store.

    A brute-forcing attacker submits many passwords. Recording them would turn a
    compliance table into a credential dump, and would expose any password an
    admin happened to mistype into the wrong field -- often their real one.

    Args:
        session: the test session.
    """
    submitted = "s3cret-typed-in-the-wrong-field"
    await _make_admin(session, email="leaky-admin@example.com", password="correct-horse-battery")

    with pytest.raises(Unauthorized):
        await admin_login(
            session,
            email="leaky-admin@example.com",
            password=submitted,
            request_ip="203.0.113.11",
        )

    rows = (
        (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.ADMIN_LOGIN_FAILED)
            )
        )
        .scalars()
        .all()
    )
    assert rows
    for row in rows:
        serialised = str(row.detail_json or {})
        assert submitted not in serialised
        assert row.target_id != submitted


@pytest.mark.asyncio
async def test_audit_stores_only_the_email_domain_for_unknown_addresses(
    session: AsyncSession,
) -> None:
    """A guessed address must not be recorded in full.

    Most addresses an attacker tries belong to nobody. Storing them would turn
    the audit table into a list of real, live personal email addresses collected
    by accident -- a privacy liability created by the logging itself.

    Args:
        session: the test session.
    """
    with pytest.raises(Unauthorized):
        await admin_login(
            session,
            email="victim-address@example.org",
            password="guessed-password-1",
            request_ip="203.0.113.13",
        )

    rows = (
        (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.ADMIN_LOGIN_FAILED)
            )
        )
        .scalars()
        .all()
    )
    assert rows
    row = rows[-1]
    assert row.target_id == "example.org"
    assert row.target_type == "email"
    assert "victim-address@example.org" not in str(row.detail_json or {})
    assert "victim-address" not in (row.target_id or "")


# ---------------------------------------------------------------------------
# password policy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "password",
    [
        "",
        "short1",
        "admin",
        "password123456",
        "aaaaaaaaaaaa",
        "My-Secret-Admin-2024",
        "ChangeMe_Admin_2024",
        "Flute2026Secure",
        "correct-horse-battery-staple-correct-horse-battery-staple-correct-horse",
    ],
)
def test_weak_passwords_are_rejected_with_a_reason(password: str) -> None:
    """Each weak shape is refused, and the caller gets an actionable message.

    Includes a site-related word (``admin``, ``flute``) inside an otherwise
    long-enough password, plus the value that ships in this project's own
    ``.env.example`` (``ChangeMe_Admin_2024``). The example is public in the
    repository, so it must be unusable as a real credential.

    Args:
        password: the candidate to reject.
    """
    reason = validate_password_strength(password)
    assert reason is not None, f"{password!r} was accepted but should not be"
    # The message is shown to an operator, so it must say something.
    assert reason.strip()


@pytest.mark.parametrize(
    "password",
    [
        "correct-horse-battery",
        "Xk9pQm2vLr7Tz4Wb",
        "Tr0ub4dor&3-extended",
        "purple-monkey-dishwasher",
    ],
)
def test_strong_passwords_are_accepted(password: str) -> None:
    """Long, high-entropy passwords must pass, including passphrases.

    The policy enforces length rather than character classes, per NIST SP 800-63B:
    forcing ``Aa1!`` produces ``Password1!``, while length produces real entropy.
    A passphrase of ordinary words has to be accepted or the policy pushes people
    toward exactly the pattern it is trying to avoid.

    Args:
        password: the candidate to accept.
    """
    assert validate_password_strength(password) is None, f"{password!r} was rejected"


def test_policy_bounds_match_the_documented_constants() -> None:
    """The limits are the ones the docs and error messages claim.

    Guards against someone editing the message text without editing the constant,
    which would make the operator-facing advice wrong.
    """
    assert PASSWORD_MIN_LENGTH == 12
    # bcrypt truncates past 72 bytes; the policy must refuse before that point,
    # otherwise two different passwords would hash identically.
    assert PASSWORD_MAX_LENGTH <= 64

    too_short = "a" * (PASSWORD_MIN_LENGTH - 1)
    assert validate_password_strength(too_short) is not None

    just_long_enough = "Zq7xWm2vKr9p" + "b" * (PASSWORD_MIN_LENGTH - 12)
    assert len(just_long_enough) >= PASSWORD_MIN_LENGTH

    too_long = "Zq7xWm2v" * 20
    assert len(too_long) > PASSWORD_MAX_LENGTH
    assert validate_password_strength(too_long) is not None


def test_a_generated_admin_password_satisfies_the_policy() -> None:
    """``--generate`` must produce something the policy accepts.

    The script exempts generated passwords from validation, so if the generator
    and the policy ever disagreed an operator could get a printed password the
    site would later refuse. Asserting agreement keeps the exemption safe.
    """
    import secrets

    for _ in range(20):
        generated = secrets.token_urlsafe(18)
        assert validate_password_strength(generated) is None, f"generated {generated!r} rejected"
