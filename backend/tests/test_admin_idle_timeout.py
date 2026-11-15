"""The admin session idle timeout.

WHAT THIS GUARDS
----------------
A console left open on an unattended machine must stop working. Before this
control existed, ``LoginSession.last_used_at`` was written on every authenticated
request and read nowhere -- a dead column -- so an admin session stayed usable for
the full 7 days of its refresh token no matter how long nobody touched it.

The two properties worth pinning are easy to get wrong and fail silently:

* **The refresh path is covered.** This is the whole control. Enforcing the idle
  budget only on the access-token path is cosmetic: the access token lives 15
  minutes, so a client can wait for it to lapse and call ``/auth/refresh``, which
  mints a brand-new session with ``last_used_at = now``. The budget would then
  never elapse, forever, no matter how long the machine sat idle. A test that only
  exercises the access path cannot see this at all.
* **Rejection does not reset the clock.** ``last_used_at`` is bumped only after the
  check passes. If the order were reversed, every refused request would extend the
  deadline and the session could never time out. The lockout is self-sustaining
  precisely because a rejected request leaves the timestamp untouched.

Readers are exempt on purpose, and that exemption is asserted here too: forcing a
reader to re-authenticate hourly would be hostile UX for an account that can only
read content and was itself established by an emailed code.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import ErrorCode, Unauthorized
from app.models.enums import TokenAudience, UserRole, UserStatus
from app.models.session import LoginSession
from app.models.user import User
from app.services.auth import (
    _enforce_idle_timeout,
    _idle_since,
    create_session_pair,
    refresh_session,
    resolve_session_by_access,
)

#: Idle budget used by most tests: long enough to be realistic, short enough that
#: "past the budget" is a small, unambiguous offset.
_BUDGET_MINUTES = 60

#: Comfortably past the budget. Not a boundary value -- the boundary is tested
#: separately, where being off by a second would matter.
_PAST_BUDGET = timedelta(minutes=_BUDGET_MINUTES + 5)


@pytest.fixture
def idle_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Settings with a known 60-minute admin idle budget.

    ``resolve_session_by_access`` and ``refresh_session`` both take an explicit
    ``settings`` argument, so patching the cached singleton is enough -- no
    database or environment change is involved.

    Args:
        monkeypatch: restores the original value after the test.

    Returns:
        Settings: the patched settings object.
    """
    cfg = get_settings()
    monkeypatch.setattr(cfg, "admin_session_idle_minutes", _BUDGET_MINUTES)
    return cfg


async def _make_user(session: AsyncSession, *, email: str, role: UserRole = UserRole.ADMIN) -> User:
    """Create an active account of the given role.

    The row is re-fetched through ``get_user_by_email`` rather than returned from
    ``session.add``. That is not ceremony: ``create_session_pair`` builds a
    ``TokenPair`` whose ``user`` projection reads ``user.entitlement``, and on a
    freshly flushed row that relationship is still lazy. Touching it outside an
    await raises ``MissingGreenlet`` -- the same trap documented in
    ``test_api_admin_and_public.py``, which eager-loads for the same reason.

    Args:
        session: the test session.
        email: unique address.
        role: admin by default, since the timeout only applies to admins.

    Returns:
        User: the row, with ``entitlement`` loaded.
    """
    from app.services.auth import get_user_by_email

    session.add(User(email=email, role=role, status=UserStatus.ACTIVE))
    await session.flush()
    user = await get_user_by_email(session, email)
    assert user is not None
    return user


async def _session_row(session: AsyncSession, *, token_pair: object) -> LoginSession:
    """Load the LoginSession row a token pair belongs to.

    The pair carries no session id, so the row is found by its refresh token hash
    -- the same unique key the production refresh path uses.

    Args:
        session: the test session.
        token_pair: a TokenPair from :func:`create_session_pair`.

    Returns:
        LoginSession: the backing row.
    """
    from app.core.security import hash_token

    digest = hash_token(token_pair.refresh_token)  # type: ignore[attr-defined]
    row = (
        await session.execute(select(LoginSession).where(LoginSession.refresh_token_hash == digest))
    ).scalar_one()
    return row


async def _aged_admin_session(
    session: AsyncSession, *, idle_for: timedelta, email: str
) -> tuple[object, LoginSession, User]:
    """Create an admin session whose clock reads ``idle_for`` into the past.

    Rewrites ``last_used_at`` rather than sleeping, so the whole suite stays fast
    and deterministic. ``created_at`` is pushed back by the same amount to keep the
    row self-consistent -- a session cannot have been used before it was created.

    Args:
        session: the test session.
        idle_for: how long ago the session was last used.
        email: unique address.

    Returns:
        tuple: the token pair, the session row, and the owning user.
    """
    user = await _make_user(session, email=email)
    pair = await create_session_pair(
        session,
        user=user,
        audience=TokenAudience.ADMIN.value,
        request_ip="127.0.0.1",
    )
    row = await _session_row(session, token_pair=pair)
    backdated = datetime.now(UTC) - idle_for
    row.last_used_at = backdated
    row.created_at = backdated
    await session.flush()
    return pair, row, user


# ---------------------------------------------------------------------------
# the control itself
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_idle_admin_session_is_refused(
    session: AsyncSession, idle_settings: Settings
) -> None:
    """An admin console idle past the budget stops working.

    The whole point of the control. Asserted on the real resolution path rather
    than the helper, so a wiring mistake in ``resolve_session_by_access`` cannot
    slip through while the helper still looks correct.

    Args:
        session: the test session.
        idle_settings: settings with the 60-minute budget.
    """
    pair, _row, _user = await _aged_admin_session(
        session, idle_for=_PAST_BUDGET, email="idle-admin@example.com"
    )

    with pytest.raises(Unauthorized) as excinfo:
        await resolve_session_by_access(
            session,
            access_token=pair.access_token,  # type: ignore[attr-defined]
            audience=TokenAudience.ADMIN.value,
            settings=idle_settings,
        )

    assert excinfo.value.code == ErrorCode.SESSION_IDLE_TIMEOUT
    # A distinct code, not the generic one: the console says "长时间未操作" rather
    # than implying someone logged it out.
    assert excinfo.value.code != ErrorCode.SESSION_REVOKED


@pytest.mark.asyncio
async def test_a_session_within_the_budget_still_works(
    session: AsyncSession, idle_settings: Settings
) -> None:
    """An admin who was here a minute ago must not be signed out.

    Guards the other failure mode: a budget applied too eagerly would log admins
    out mid-task, which is how security controls get disabled in practice.

    Args:
        session: the test session.
        idle_settings: settings with the 60-minute budget.
    """
    pair, _row, user = await _aged_admin_session(
        session, idle_for=timedelta(minutes=1), email="active-admin@example.com"
    )

    ctx = await resolve_session_by_access(
        session,
        access_token=pair.access_token,  # type: ignore[attr-defined]
        audience=TokenAudience.ADMIN.value,
        settings=idle_settings,
    )

    assert ctx.user.id == user.id
    assert ctx.audience == TokenAudience.ADMIN.value


@pytest.mark.asyncio
async def test_a_reader_session_is_exempt(session: AsyncSession, idle_settings: Settings) -> None:
    """The timeout must not reach reader sessions.

    A reader can only read content and authenticated with an emailed code. Signing
    them out hourly buys nothing and would be the most visible way to make this
    control get reverted.

    Args:
        session: the test session.
        idle_settings: settings with the 60-minute budget.
    """
    user = await _make_user(session, email="idle-reader@example.com", role=UserRole.USER)
    pair = await create_session_pair(
        session,
        user=user,
        audience=TokenAudience.USER.value,
        request_ip="127.0.0.1",
    )
    row = await _session_row(session, token_pair=pair)
    backdated = datetime.now(UTC) - _PAST_BUDGET
    row.last_used_at = backdated
    row.created_at = backdated
    await session.flush()

    # Same age that just refused an admin.
    ctx = await resolve_session_by_access(
        session,
        access_token=pair.access_token,  # type: ignore[attr-defined]
        audience=TokenAudience.USER.value,
        settings=idle_settings,
    )
    assert ctx.user.id == user.id
    assert row.revoked_at is None


@pytest.mark.asyncio
async def test_a_zero_budget_disables_the_timeout(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``admin_session_idle_minutes = 0`` turns the control off cleanly.

    An operator who wants the old behaviour must be able to get it without a code
    change, and 0 must mean "off" rather than "expire immediately" -- the latter
    would lock every admin out.

    Args:
        session: the test session.
        monkeypatch: sets the budget to zero for this test only.
    """
    cfg = get_settings()
    monkeypatch.setattr(cfg, "admin_session_idle_minutes", 0)

    pair, _row, user = await _aged_admin_session(
        session, idle_for=timedelta(days=6), email="no-timeout@example.com"
    )

    ctx = await resolve_session_by_access(
        session,
        access_token=pair.access_token,  # type: ignore[attr-defined]
        audience=TokenAudience.ADMIN.value,
        settings=cfg,
    )
    assert ctx.user.id == user.id


@pytest.mark.asyncio
async def test_the_budget_boundary_is_inclusive(
    session: AsyncSession, idle_settings: Settings
) -> None:
    """Exactly at the budget is still allowed; the timeout is strictly "past".

    Pins the comparison operator. Off-by-one here means admins get signed out one
    request early, which is invisible in normal use and maddening to diagnose.

    The boundary is asserted against a FIXED clock rather than through the request
    path. ``_enforce_idle_timeout`` reads the current time itself, so a row set to
    exactly ``now - budget`` is already ``budget + ε`` old by the time the check
    runs -- ε being however long the test took to get there. That makes a true
    boundary untestable end-to-end, and a test that appears to cover it would be
    asserting on whatever the machine's speed happened to be.

    Args:
        session: the test session.
        idle_settings: settings with the 60-minute budget.
    """
    pair, row, _user = await _aged_admin_session(
        session,
        idle_for=timedelta(minutes=_BUDGET_MINUTES),
        email="boundary-admin@example.com",
    )

    # Pin the boundary by handing the check a FIXED instant. Reading the wall clock
    # instead would make "exactly 60 minutes" unmeasurable: by the time the check
    # ran, the row would be 60 minutes plus however long the test took to get
    # there, and the assertion would be measuring machine speed.
    last_used = row.last_used_at
    assert last_used is not None
    exactly_at_budget = last_used + timedelta(minutes=_BUDGET_MINUTES)
    assert _idle_since(row, exactly_at_budget) == timedelta(minutes=_BUDGET_MINUTES)

    # Exactly at the budget must NOT raise: the comparison is strictly "greater".
    _enforce_idle_timeout(row, settings=idle_settings, now=exactly_at_budget)

    # One microsecond past it must. This is the pair that pins `>` rather than
    # `>=` -- flipping the operator in the implementation breaks one of the two.
    just_past = exactly_at_budget + timedelta(microseconds=1)
    with pytest.raises(Unauthorized) as excinfo:
        _enforce_idle_timeout(row, settings=idle_settings, now=just_past)
    assert excinfo.value.code == ErrorCode.SESSION_IDLE_TIMEOUT

    # And end-to-end, a session comfortably inside the budget still resolves. The
    # margin is what keeps this deterministic despite real elapsed time.
    row.last_used_at = datetime.now(UTC) - timedelta(minutes=_BUDGET_MINUTES - 5)
    await session.flush()
    ctx = await resolve_session_by_access(
        session,
        access_token=pair.access_token,  # type: ignore[attr-defined]
        audience=TokenAudience.ADMIN.value,
        settings=idle_settings,
    )
    assert ctx.user is not None


# ---------------------------------------------------------------------------
# the bypass: refreshing must not beat the clock
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_idle_admin_cannot_renew_by_refreshing(
    session: AsyncSession, idle_settings: Settings
) -> None:
    """Refresh must enforce the budget too, or the control is decorative.

    This is the test that matters. A successful refresh creates a NEW session with
    ``last_used_at = now``, so if only the access path checked, a client could wait
    out each 15-minute access token and refresh forever -- the 7-day refresh token
    would outlive the idle budget every single time, and no test exercising only
    ``resolve_session_by_access`` would ever notice.

    Args:
        session: the test session.
        idle_settings: settings with the 60-minute budget.
    """
    pair, _row, _user = await _aged_admin_session(
        session, idle_for=_PAST_BUDGET, email="refresh-idle@example.com"
    )

    with pytest.raises(Unauthorized) as excinfo:
        await refresh_session(
            session,
            refresh_token=pair.refresh_token,  # type: ignore[attr-defined]
            request_ip="127.0.0.1",
            settings=idle_settings,
        )

    assert excinfo.value.code == ErrorCode.SESSION_IDLE_TIMEOUT


@pytest.mark.asyncio
async def test_a_refresh_inside_the_budget_still_rotates(
    session: AsyncSession, idle_settings: Settings
) -> None:
    """An active admin must keep being able to refresh.

    Guards against "fixing" the bypass by simply refusing all refreshes. Rotation
    is what makes a stolen refresh token useless, so it has to keep working.

    Args:
        session: the test session.
        idle_settings: settings with the 60-minute budget.
    """
    pair, old_row, _user = await _aged_admin_session(
        session, idle_for=timedelta(minutes=2), email="refresh-ok@example.com"
    )

    new_pair = await refresh_session(
        session,
        refresh_token=pair.refresh_token,  # type: ignore[attr-defined]
        request_ip="127.0.0.1",
        settings=idle_settings,
    )

    assert new_pair.access_token
    assert new_pair.refresh_token
    # Rotation: the presented session is revoked and replaced.
    await session.refresh(old_row)
    assert old_row.revoked_at is not None

    # The replacement session starts fresh, so it is inside the budget.
    new_row = await _session_row(session, token_pair=new_pair)
    assert new_row.id != old_row.id
    assert new_row.revoked_at is None
    assert _idle_since(new_row, datetime.now(UTC)) < timedelta(minutes=1)


@pytest.mark.asyncio
async def test_a_reader_can_still_refresh_while_idle(
    session: AsyncSession, idle_settings: Settings
) -> None:
    """The refresh path carries the same reader exemption as the access path.

    Enforcing on refresh only for admins is what keeps the two paths consistent;
    if the exemption were missing here, readers would be logged out hourly through
    a route the access-path test does not cover.

    Args:
        session: the test session.
        idle_settings: settings with the 60-minute budget.
    """
    user = await _make_user(session, email="reader-refresh@example.com", role=UserRole.USER)
    pair = await create_session_pair(
        session,
        user=user,
        audience=TokenAudience.USER.value,
        request_ip="127.0.0.1",
    )
    row = await _session_row(session, token_pair=pair)
    backdated = datetime.now(UTC) - _PAST_BUDGET
    row.last_used_at = backdated
    row.created_at = backdated
    await session.flush()

    new_pair = await refresh_session(
        session,
        refresh_token=pair.refresh_token,  # type: ignore[attr-defined]
        request_ip="127.0.0.1",
        settings=idle_settings,
    )
    assert new_pair.access_token


# ---------------------------------------------------------------------------
# the clock must not move on a refusal
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_refused_request_does_not_extend_the_deadline(
    session: AsyncSession, idle_settings: Settings
) -> None:
    """Retry after a timeout must be refused again, forever.

    ``last_used_at`` is bumped only AFTER the idle check passes. If that order were
    reversed, every refused request would push the deadline out and an attacker
    holding a stale token could keep the session alive indefinitely by hammering
    it. Asserting the timestamp is unchanged is what pins the ordering.

    Args:
        session: the test session.
        idle_settings: settings with the 60-minute budget.
    """
    pair, row, _user = await _aged_admin_session(
        session, idle_for=_PAST_BUDGET, email="retry-admin@example.com"
    )
    before = row.last_used_at

    for _ in range(3):
        with pytest.raises(Unauthorized):
            await resolve_session_by_access(
                session,
                access_token=pair.access_token,  # type: ignore[attr-defined]
                audience=TokenAudience.ADMIN.value,
                settings=idle_settings,
            )
        # Flush before refreshing. ``resolve_session_by_access`` assigns
        # ``last_used_at`` in memory without flushing, and this session runs with
        # autoflush=False, so a bare refresh would reload the OLD value from the
        # database and discard the pending change -- making this assertion pass
        # whether or not the refusal actually touched the clock. Flushing first is
        # what makes "nothing was written" observable.
        await session.flush()
        await session.refresh(row)
        assert row.last_used_at == before, "a refused request advanced the idle clock"

    # And the same holds on the refresh path, which is the one an attacker with a
    # long-lived token would actually use.
    with pytest.raises(Unauthorized):
        await refresh_session(
            session,
            refresh_token=pair.refresh_token,  # type: ignore[attr-defined]
            request_ip="127.0.0.1",
            settings=idle_settings,
        )
    await session.flush()
    await session.refresh(row)
    assert row.last_used_at == before


@pytest.mark.asyncio
async def test_a_successful_request_does_advance_the_clock(
    session: AsyncSession, idle_settings: Settings
) -> None:
    """The control must not fire on a genuinely active session.

    Without this, "the timestamp never moves" would also satisfy the test above
    while breaking normal use: an admin working continuously would still be signed
    out an hour after login.

    Args:
        session: the test session.
        idle_settings: settings with the 60-minute budget.
    """
    pair, row, _user = await _aged_admin_session(
        session, idle_for=timedelta(minutes=30), email="working-admin@example.com"
    )
    before = row.last_used_at

    await resolve_session_by_access(
        session,
        access_token=pair.access_token,  # type: ignore[attr-defined]
        audience=TokenAudience.ADMIN.value,
        settings=idle_settings,
    )
    # Flush first: see the note in
    # ``test_a_refused_request_does_not_extend_the_deadline``. Without it the
    # refresh below would reload the pre-request value and this assertion would
    # fail even though the clock did advance.
    await session.flush()
    await session.refresh(row)

    assert row.last_used_at is not None
    assert row.last_used_at > before, "an active session did not refresh its idle clock"


# ---------------------------------------------------------------------------
# the helper's own edge cases
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_session_with_no_last_used_falls_back_to_creation(
    session: AsyncSession,
) -> None:
    """A NULL ``last_used_at`` is measured from ``created_at``, never treated as 0.

    Only rows created before the column was seeded can be NULL. Reading them as
    "used just now" would hand a brand-new idle budget to an old session; measuring
    from creation is the safe reading, since it can never grant more time than the
    row has existed.

    Args:
        session: the test session.
    """
    user = await _make_user(session, email="legacy-admin@example.com")
    pair = await create_session_pair(
        session,
        user=user,
        audience=TokenAudience.ADMIN.value,
        request_ip="127.0.0.1",
    )
    row = await _session_row(session, token_pair=pair)
    row.last_used_at = None
    row.created_at = datetime.now(UTC) - timedelta(hours=3)
    await session.flush()

    idle = _idle_since(row, datetime.now(UTC))
    assert idle >= timedelta(hours=2, minutes=59)


def test_a_naive_timestamp_does_not_raise() -> None:
    """A timezone-naive ``last_used_at`` must not turn an idle check into a 500.

    asyncpg returns aware values for ``timestamptz``, so this is a guard rather
    than an expected path. Comparing naive against aware raises ``TypeError``, and
    that would surface as a 500 on every admin request -- a far worse outcome than
    the timeout it was protecting.
    """
    # A naive (no tzinfo) timestamp, built without the deprecated utcnow().
    naive_two_hours_ago = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2)
    row = LoginSession(
        user_id=uuid.uuid4(),
        audience=TokenAudience.ADMIN.value,
        refresh_token_hash="x" * 64,
        created_at=datetime.now(UTC) - timedelta(hours=2),
        last_used_at=naive_two_hours_ago,
        expired_at=datetime.now(UTC) + timedelta(days=7),
    )

    idle = _idle_since(row, datetime.now(UTC))
    assert idle >= timedelta(hours=1, minutes=59)


# ---------------------------------------------------------------------------
# configuration surface
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("admin_session_idle_minutes", 60),
        ("admin_login_max_failures", 5),
        ("admin_login_block_minutes", 30),
    ],
)
def test_hardening_defaults(name: str, expected: int) -> None:
    """The defaults must be the safe ones, not the permissive ones.

    A hardening control whose default is "off" is not deployed by anyone who does
    not read the changelog. Pinning the numbers here means loosening one is a
    deliberate, reviewed change rather than a silent edit.

    Args:
        name: the settings field.
        expected: the value the project ships with.
    """
    assert getattr(Settings(_env_file=None), name) == expected


def test_the_admin_login_window_is_tighter_than_the_reader_one() -> None:
    """The console gets a stricter budget than the reader-facing login.

    That asymmetry is the whole reason these are separate settings rather than one
    shared limit: there are a handful of admin accounts and one very large reader
    population.

    The parsed ``(limit, window)`` pair is asserted rather than the raw string, so
    a change to the spec's unit or shape is caught here too.
    """
    cfg = Settings(_env_file=None)
    assert cfg.rate("rate_limit_admin_login") == (8, 60)
    reader_limit, reader_window = cfg.rate("rate_limit_login")
    admin_limit, admin_window = cfg.rate("rate_limit_admin_login")
    assert admin_window == reader_window
    assert admin_limit < reader_limit


@pytest.mark.parametrize("minutes", [0, 1, 60, 1440])
def test_valid_idle_budgets_are_accepted(minutes: int) -> None:
    """The documented range is accepted, including 0 as an explicit "off".

    Args:
        minutes: the value to accept.
    """
    cfg = Settings(_env_file=None, admin_session_idle_minutes=minutes)
    assert cfg.admin_session_idle_minutes == minutes


@pytest.mark.parametrize("minutes", [-1, 1441])
def test_out_of_range_idle_budgets_are_rejected(minutes: int) -> None:
    """A nonsensical budget fails at startup, not silently at request time.

    A negative value would make every session permanently idle; a huge one would
    quietly disable the control while looking configured. Both should stop the
    process rather than run.

    Note these must be passed as FIELD NAMES. ``Settings`` uses
    ``extra="ignore"``, so an upper-case environment-style keyword argument is
    silently discarded and the assertion would test the default instead -- which
    is exactly how this check was first written wrong.

    Args:
        minutes: the value to reject.
    """
    import pydantic

    with pytest.raises(pydantic.ValidationError):
        Settings(_env_file=None, admin_session_idle_minutes=minutes)


def test_idle_budget_is_configurable_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The setting really is reachable from ``.env``, under its documented name.

    The README tells operators to set ``ADMIN_SESSION_IDLE_MINUTES``. This is what
    proves that name maps to the field -- a rename there would otherwise leave the
    documented knob inert while every test still passed.
    """
    from app.core.config import reset_settings_cache

    monkeypatch.setenv("ADMIN_SESSION_IDLE_MINUTES", "15")
    monkeypatch.setenv("ADMIN_LOGIN_MAX_FAILURES", "3")
    reset_settings_cache()
    try:
        cfg = Settings()
        assert cfg.admin_session_idle_minutes == 15
        assert cfg.admin_login_max_failures == 3
    finally:
        # The singleton is process-wide; leaving it patched would leak into every
        # later test in the run.
        reset_settings_cache()
