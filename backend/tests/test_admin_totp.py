"""TOTP two-step verification: the properties that make it a control.

The happy path is the least interesting thing in this file. What matters is the
set of ways the second factor could silently stop being one, and each test below
pins exactly one of them.

WHAT WOULD MAKE 2FA WORTHLESS
-----------------------------
1. **Purpose confusion.** A LOGIN challenge proves only "the password was right".
   An ENROLMENT challenge proves that AND authorises binding a fresh
   authenticator. If the enrol endpoint accepted a login challenge, an attacker
   holding only the password would bind their OWN authenticator and walk in --
   the second factor would protect the account against everyone except the one
   person it exists to stop.
   :func:`test_a_login_challenge_cannot_be_spent_at_the_enrol_endpoint` and its
   mirror pin this.

2. **No replay guard.** ``pyotp`` accepts a ~90-second window, so one code could
   be replayed. :func:`test_a_used_code_is_rejected_on_replay`.

3. **Recovery codes that are not single-use.** They are the weakest link: no
   clock, no device, printed on paper.
   :func:`test_a_recovery_code_cannot_be_spent_twice`.

4. **Failing open.** An undecryptable secret must DENY. Treating it as "no second
   factor configured" would silently downgrade an enrolled admin to
   password-only. :func:`test_an_undecryptable_secret_fails_closed`.

5. **A downgrade that needs no proof of ownership.** Turning 2FA off from a
   stolen session or an unattended browser tab.
   :func:`test_disable_requires_the_password`.

6. **Secrets in plaintext at rest.** :func:`test_the_secret_is_stored_encrypted`
   and :func:`test_recovery_codes_are_stored_as_digests`.

ORDERING CONSTRAINT THE TESTS HAVE TO RESPECT
---------------------------------------------
Once an admin has a live second factor, a password login returns a CHALLENGE,
not a session. So any test that needs both a console session and an enrolled
account must take the session FIRST and enrol afterwards -- the reverse order
has no password-only path left to authenticate with. That is not a test
limitation; it is the feature working.

REDIS CLEANUP
-------------
The TOTP endpoints share the ``admin_login`` failure bucket with the password
step (deliberately -- see the route). conftest's autouse fixture clears the
sliding-window namespace only, not the block or the consecutive-failure counter,
so the purge fixture below handles those the same way
``test_admin_login_security`` does.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pyotp
import pytest
from cryptography.fernet import InvalidToken
from httpx import ASGITransport, AsyncClient
from redis import asyncio as aioredis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Conflict, ErrorCode, Unauthorized
from app.core.security import (
    TOTP_CHALLENGE_ENROL,
    TOTP_CHALLENGE_LOGIN,
    create_totp_challenge,
    decrypt_secret,
    derive_fernet_key,
    derive_totp_fernet_key,
    encrypt_secret,
    hash_password,
    hash_recovery_code,
    verify_totp_challenge,
)
from app.db.session import get_db
from app.main import create_app
from app.models.enums import AuditAction, UserRole, UserStatus
from app.models.log import AuditLog
from app.models.user import User
from app.schemas.auth import TotpChallengeOut
from app.services.auth import admin_login, complete_admin_login, enrol_and_login
from app.services.totp_service import (
    begin_enrolment,
    confirm_enrolment,
    disable_totp,
    needs_second_factor,
    totp_status,
    verify_login_code,
)

_PREFIX = "/api/v1"
_ADMIN_LOGIN_PATH = f"{_PREFIX}/auth/admin/login"
_TOTP_PATH = f"{_PREFIX}/auth/admin/login/totp"
_ENROL_PATH = f"{_PREFIX}/auth/admin/login/enrol"
_ENROL_SETUP_PATH = f"{_PREFIX}/auth/admin/login/enrol/setup"
_SECURITY_PATH = f"{_PREFIX}/admin/security/totp"

#: Bucket the TOTP routes share with the password step. Must match
#: ``app.api.v1.auth._ADMIN_LOGIN_BUCKET``.
_ADMIN_BUCKET = "admin_login"

#: A single known secret for the whole module, so tests can compute valid codes
#: without decrypting anything. Generated fresh per run; never asserted on as a
#: value, only used as input to pyotp.
_SECRET = pyotp.random_base32()

#: A recovery code with a fixed, known shape, so tests can assert on spending it.
_RECOVERY_CODE = "ABCD-EFGH-JKMN-PQRT"

#: The password every admin in this module is created with. Long enough to
#: satisfy the password policy.
_PASSWORD = "correct-horse-battery"


def _now() -> datetime:
    """Timezone-aware current UTC time.

    Returns:
        datetime: now, with tzinfo set.
    """
    return datetime.now(UTC)


def _current_code(at: datetime | None = None) -> str:
    """The TOTP code the authenticator would show.

    Args:
        at: reference instant, for testing the drift window.

    Returns:
        str: the 6-digit code.
    """
    return str(pyotp.TOTP(_SECRET).at(at or _now()))


def _wrong_code(reference: str) -> str:
    """A 6-digit code that cannot collide with ``reference``.

    Args:
        reference: the code to avoid.

    Returns:
        str: a different 6-digit code.
    """
    return str((int(reference) + 123456) % 1000000).zfill(6)


@pytest.fixture
async def _clean_admin_blocks() -> AsyncIterator[None]:
    """Purge admin-login failure counters and blocks from Redis around the test.

    Runs before AND after: a crashed earlier run could have left one, and a
    block tripped here would otherwise leak into later tests and the
    developer's Redis.

    Yields:
        AsyncIterator[None]: the test runs between the two cleanups.
    """
    settings = get_settings()

    async def _purge() -> None:
        client = aioredis.from_url(settings.redis_dsn)
        try:
            for pattern in (
                f"kbsite:rlb:{_ADMIN_BUCKET}:*",
                f"kbsite:rlf:{_ADMIN_BUCKET}:*",
                f"kbsite:rl:{_ADMIN_BUCKET}:*",
            ):
                async for key in client.scan_iter(match=pattern, count=200):
                    await client.delete(key)
        except RedisError:
            # Redis being unreachable is not a test failure: the limiter degrades
            # open by design, so the routes still run.
            pass
        finally:
            await client.aclose()

    await _purge()
    yield
    await _purge()


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """An ASGI client whose ``get_db`` yields the test transaction's session.

    Without the override the app would open its own session against the real
    database; with it, every request sees exactly the rows the test created.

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


async def _make_admin(session: AsyncSession, *, email: str) -> User:
    """Create an active admin with a real bcrypt password hash.

    Args:
        session: the test session.
        email: unique address.

    Returns:
        User: the flushed admin row.
    """
    admin = User(
        email=email,
        role=UserRole.ADMIN,
        status=UserStatus.ACTIVE,
        password_hash=hash_password(_PASSWORD),
    )
    session.add(admin)
    await session.flush()
    return admin


async def _enroll(
    session: AsyncSession,
    admin: User,
    *,
    enabled: bool = True,
    recovery: tuple[str, ...] = (_RECOVERY_CODE,),
    secret: str | None = _SECRET,
) -> None:
    """Put an admin into a known second-factor state.

    Writes the columns directly rather than driving the enrolment flow, because
    the flow is what OTHER tests here exercise -- a helper that used it would
    make every test downstream depend on it passing.

    Args:
        session: the test session.
        admin: the account.
        enabled: whether the second factor is live. False with a stored secret is
            the "pending" state -- a QR was generated but never confirmed.
        recovery: recovery codes to install as digests. Empty for none.
        secret: the plaintext secret to encrypt and store. Pass something the
            test cannot compute codes for to simulate an unusable secret.
    """
    cfg = get_settings()
    admin.totp_secret_enc = (
        encrypt_secret(secret, derive_totp_fernet_key(cfg.secret_key)) if secret else None
    )
    admin.totp_enabled = enabled
    admin.totp_enabled_at = _now() if enabled else None
    admin.totp_recovery_hashes = [hash_recovery_code(c) for c in recovery]
    admin.totp_last_used_at = None
    await session.flush()


async def _login(client: AsyncClient, email: str) -> dict[str, Any]:
    """POST a correct-password admin login and return the envelope's data.

    Args:
        client: the ASGI client.
        email: the admin's address.

    Returns:
        dict[str, Any]: the ``data`` payload -- either a token pair or a
        challenge. Callers branch on ``status``.

    Raises:
        AssertionError: the login did not return 200.
    """
    response = await client.post(
        _ADMIN_LOGIN_PATH, json={"email": email, "password": _PASSWORD}
    )
    assert response.status_code == 200, response.text
    data = response.json().get("data") or {}
    assert isinstance(data, dict)
    return data


async def _session_headers(client: AsyncClient, email: str) -> dict[str, str]:
    """Log an admin in with a password and return their bearer header.

    Only works for an account WITHOUT a live second factor -- an enrolled one
    returns a challenge instead of a token. Callers that need both take the
    session first and enrol afterwards.

    Args:
        client: the ASGI client.
        email: the admin's address.

    Returns:
        dict[str, str]: an ``Authorization`` header for the console endpoints.
    """
    data = await _login(client, email)
    token = data.get("access_token")
    assert token, f"expected a session for {email}, got {data}"
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# the login flow now has three outcomes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_unenrolled_admin_still_gets_a_session(
    session: AsyncSession, client: AsyncClient
) -> None:
    """With the shipped defaults, a password is still enough.

    ``admin_totp_required`` defaults to False precisely because turning it on
    before everyone has enrolled would strand the admins outside the console they
    run. If that default regressed, every deployment would lock itself out on
    upgrade -- so this is the highest-consequence assertion in the file.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    settings = get_settings()
    assert settings.admin_totp_required is False, (
        "the shipped default must not require TOTP, or an upgrade strands every "
        "unenrolled admin outside the console"
    )

    admin = await _make_admin(session, email="plain-admin@example.com")
    data = await _login(client, "plain-admin@example.com")

    assert "access_token" in data, f"expected a session, got {data}"
    assert data.get("status") != "totp_required"
    assert admin.totp_enabled is False


@pytest.mark.asyncio
async def test_an_enrolled_admin_gets_a_challenge_instead_of_a_session(
    session: AsyncSession, client: AsyncClient
) -> None:
    """A correct password must NOT be sufficient once a second factor exists.

    This is the whole point of the feature, and the regression it guards is the
    quiet kind: a condition inverted somewhere in the chain would hand out a
    session to anyone with the password while every test of the enrolment flow
    still passed.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    admin = await _make_admin(session, email="enrolled-admin@example.com")
    await _enroll(session, admin)

    data = await _login(client, "enrolled-admin@example.com")

    assert data.get("status") == "totp_required", f"expected a challenge, got {data}"
    assert data.get("enrolment_required") is False
    assert "access_token" not in data, "a challenge must never carry a session token"
    assert "refresh_token" not in data
    assert data.get("challenge"), "a challenge token must be issued"
    assert isinstance(data.get("expires_in"), int)


@pytest.mark.asyncio
async def test_the_master_switch_overrides_an_enrolled_admin(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Turning the feature off must let enrolled admins in with a password.

    ``admin_totp_enabled=False`` is the documented escape hatch for "every admin
    lost their authenticator at once". It would be useless if enrolled accounts
    still demanded a code -- the operator would have no way to reach the console
    in exactly the emergency the switch exists for.

    Args:
        session: the test session.
        client: the ASGI client.
        monkeypatch: flips the master switch for this test only.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "admin_totp_enabled", False)

    admin = await _make_admin(session, email="switched-off@example.com")
    await _enroll(session, admin)

    assert needs_second_factor(admin, settings=settings) is False
    data = await _login(client, "switched-off@example.com")
    assert "access_token" in data, f"expected a session, got {data}"


@pytest.mark.asyncio
async def test_a_pending_enrolment_does_not_lock_the_admin_out(
    session: AsyncSession, client: AsyncClient
) -> None:
    """A QR generated but never confirmed must not activate the second factor.

    If a half-finished enrolment counted as live, an admin who loaded the setup
    screen and then closed the tab would be locked out by a secret that only ever
    existed in a browser they no longer have.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    admin = await _make_admin(session, email="pending-admin@example.com")
    await _enroll(session, admin, enabled=False)

    status = totp_status(admin)
    assert status["pending"] is True
    assert status["enabled"] is False

    data = await _login(client, "pending-admin@example.com")
    assert "access_token" in data, f"expected a session, got {data}"


# ---------------------------------------------------------------------------
# completing the second step
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_correct_code_completes_the_login(
    session: AsyncSession, client: AsyncClient
) -> None:
    """The second step issues a real admin session, and only then counts a login.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    admin = await _make_admin(session, email="success@example.com")
    await _enroll(session, admin)

    challenge = str((await _login(client, "success@example.com"))["challenge"])

    response = await client.post(
        _TOTP_PATH, json={"challenge": challenge, "code": _current_code()}
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]

    assert data.get("access_token"), "the completed login must issue an access token"
    # The refresh token must NOT be in the body. It travels only as an HttpOnly
    # cookie, which is the whole point of the hybrid-session change: script on the
    # page cannot read it, so an XSS cannot exfiltrate a seven-day renewable
    # credential. This assertion is what fails if that regresses.
    assert "refresh_token" not in data, "the refresh token leaked into the response body"
    # And the cookie must be the ADMIN one, not just any cookie: the audience picks
    # the name, and a wrong-audience cookie would silently break console refresh.
    admin_cookie = get_settings().session_cookie_admin
    assert admin_cookie in response.cookies, (
        f"expected the admin refresh cookie {admin_cookie!r}, got {list(response.cookies)}"
    )
    assert data["user"]["email"] == "success@example.com"
    assert data["user"]["role"] == "admin"

    # The login is only counted once it actually completed. A challenge handed
    # out and abandoned must not show up in last_login_at -- that column is what
    # an operator reads when reconstructing a compromise.
    await session.refresh(admin)
    assert admin.login_count == 1
    assert admin.last_login_at is not None


@pytest.mark.asyncio
async def test_a_wrong_code_is_rejected(
    session: AsyncSession, client: AsyncClient
) -> None:
    """A code that does not match must not produce a session.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    admin = await _make_admin(session, email="wrongcode@example.com")
    await _enroll(session, admin)

    challenge = str((await _login(client, "wrongcode@example.com"))["challenge"])
    response = await client.post(
        _TOTP_PATH,
        json={"challenge": challenge, "code": _wrong_code(_current_code())},
    )
    assert response.status_code == 401, response.text
    assert "access_token" not in response.text

    # The counters must not have been bumped: this login never completed.
    await session.refresh(admin)
    assert (admin.login_count or 0) == 0
    assert admin.last_login_at is None


@pytest.mark.asyncio
async def test_a_used_code_is_rejected_on_replay(session: AsyncSession) -> None:
    """One code, one login -- even inside the drift window.

    ``pyotp`` accepts t-1, t and t+1 to tolerate clock skew, which also means a
    captured code stays valid for up to ~90 seconds. Without the
    ``totp_last_used_at`` guard, that window is a replay window: an attacker who
    observes one code (shoulder-surfing, a proxy log, a phishing page) could log
    in with it repeatedly.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="replay@example.com")
    await _enroll(session, admin, recovery=())

    code = _current_code()
    accepted, method = await verify_login_code(session, user=admin, code=code)
    assert accepted is True
    assert method == "totp"

    # The same code, the same instant. The guard records the accepted step, so
    # this must fail -- and there are no recovery codes to fall back on.
    accepted_again, _ = await verify_login_code(session, user=admin, code=code)
    assert accepted_again is False, "a code was accepted twice: replay guard is not working"


@pytest.mark.asyncio
async def test_a_code_from_the_previous_window_is_also_spent(session: AsyncSession) -> None:
    """Using t-1 after t must be refused.

    The guard compares with ``<=`` rather than ``<`` for a specific reason this
    test pins: with a window of 1, a code from the PREVIOUS step still validates
    at step t. If the guard only rejected the exact step, an attacker holding the
    t-1 code would get a second chance during the t window.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="drift@example.com")
    await _enroll(session, admin, recovery=())

    now = _now()
    older = str(pyotp.TOTP(_SECRET).at(now - timedelta(seconds=30)))
    newer = _current_code(now)

    # Log in with the current code, which records step t.
    accepted, _ = await verify_login_code(session, user=admin, code=newer, now=now)
    assert accepted is True

    # Now present the older code. It is still inside pyotp's acceptance window,
    # so only the replay guard can stop it.
    accepted_older, _ = await verify_login_code(session, user=admin, code=older, now=now)
    assert accepted_older is False, (
        "an older code was accepted after a newer one: the guard must refuse "
        "steps at or before the last accepted step"
    )


@pytest.mark.asyncio
async def test_a_malformed_code_is_rejected(session: AsyncSession) -> None:
    """Non-digit input must never match.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="malformed@example.com")
    await _enroll(session, admin, recovery=())

    for bad in ("", "abcdef", "12345", "1234567", "  ", "12 34 56", "0x123456"):
        accepted, _ = await verify_login_code(session, user=admin, code=bad)
        assert accepted is False, f"{bad!r} was accepted"


@pytest.mark.asyncio
@pytest.mark.usefixtures("_clean_admin_blocks")
async def test_repeated_wrong_codes_trip_the_brute_force_block(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guessing codes must be blocked, not merely rejected.

    TOTP is 10^6 per window -- brute-forceable in principle. The block is what
    makes it infeasible, and it must be SHARED with the password step: an
    attacker holding a valid challenge (because they know the password) should
    not get a fresh budget for code guessing.

    The window is widened so the test asserts on the consecutive-failure block
    rather than tripping the sliding-window rate limit first, which would answer
    429 for a different reason.

    Args:
        session: the test session.
        client: the ASGI client.
        monkeypatch: widens the request window for this test only.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "rate_limit_admin_login", "1000/minute")
    threshold = settings.admin_login_max_failures

    admin = await _make_admin(session, email="guessed@example.com")
    await _enroll(session, admin)

    challenge = str((await _login(client, "guessed@example.com"))["challenge"])

    # The challenge is not single-use, so one can serve every guess -- which is
    # exactly why the failure counter has to do the work.
    for _ in range(threshold):
        response = await client.post(
            _TOTP_PATH, json={"challenge": challenge, "code": "000000"}
        )
        assert response.status_code == 401, response.text

    blocked = await client.post(_TOTP_PATH, json={"challenge": challenge, "code": "000000"})
    assert blocked.status_code == 429, blocked.text
    assert int(blocked.headers.get("Retry-After", "0")) > 0

    await session.refresh(admin)
    assert (admin.login_count or 0) == 0


@pytest.mark.asyncio
async def test_a_wrong_code_is_audited_despite_the_rollback(session: AsyncSession) -> None:
    """A rejected second factor must leave a durable audit row.

    A wrong code after a CORRECT password is the single most diagnostic event
    this feature produces: it means someone holds the password and is working on
    the second factor. The handler raises, ``get_db`` rolls the request session
    back, so a row written the ordinary way would vanish -- taking the evidence
    with it.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="audited-totp@example.com")
    await _enroll(session, admin)

    challenge, _ = create_totp_challenge(
        str(admin.id), purpose=TOTP_CHALLENGE_LOGIN, ttl_seconds=300
    )

    with pytest.raises(Unauthorized):
        await complete_admin_login(
            session, challenge=challenge, code="000000", request_ip="203.0.113.9"
        )

    rows = (
        (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.ADMIN_TOTP_FAILED)
            )
        )
        .scalars()
        .all()
    )
    assert rows, "a rejected second factor left no audit row"
    row = rows[-1]
    assert row.ip == "203.0.113.9"
    assert str(row.actor_user_id) == str(admin.id)
    detail: dict[str, Any] = row.detail_json or {}
    assert detail.get("surface") == "admin_console"
    # The submitted code must never be recorded, even on failure.
    assert "000000" not in str(detail)


# ---------------------------------------------------------------------------
# recovery codes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_recovery_code_completes_the_login(
    session: AsyncSession, client: AsyncClient
) -> None:
    """A dead phone must not mean a dead account.

    Recovery codes go through the SAME input box as a TOTP code; the two are
    distinguished by shape. If they needed a separate endpoint, an admin holding
    a printed sheet and no phone would be stuck looking for a form that is not on
    the screen in front of them.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    admin = await _make_admin(session, email="recovery-login@example.com")
    await _enroll(session, admin)

    challenge = str((await _login(client, "recovery-login@example.com"))["challenge"])
    response = await client.post(
        _TOTP_PATH, json={"challenge": challenge, "code": _RECOVERY_CODE}
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"].get("access_token")


@pytest.mark.asyncio
async def test_a_recovery_code_cannot_be_spent_twice(session: AsyncSession) -> None:
    """Recovery codes are one-shot, and the removal is the control.

    They have no clock and no device behind them, so single-use is the only thing
    limiting what a leaked sheet is worth. The implementation REBUILDS the list
    rather than mutating it in place: SQLAlchemy tracks JSON columns by identity,
    so ``list.remove()`` would leave the change undetected and the code would stay
    valid forever -- a silent, permanent hole.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="recovery-reuse@example.com")
    await _enroll(session, admin)

    accepted, method = await verify_login_code(session, user=admin, code=_RECOVERY_CODE)
    assert accepted is True
    assert method == "recovery"

    remaining = admin.totp_recovery_hashes or []
    assert hash_recovery_code(_RECOVERY_CODE) not in remaining, (
        "the spent code was not removed from the pool"
    )

    accepted_again, _ = await verify_login_code(session, user=admin, code=_RECOVERY_CODE)
    assert accepted_again is False, "a recovery code was accepted twice"


@pytest.mark.asyncio
async def test_a_recovery_code_ignores_formatting(session: AsyncSession) -> None:
    """Codes are typed off paper, so hyphens, spaces and case must not matter.

    Normalisation lives inside the hash function rather than at call sites. If a
    caller had to normalise first, one call site that forgot would produce a
    digest that can never match -- the admin would be locked out of their own
    recovery path with no error pointing at the cause.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="recovery-format@example.com")
    await _enroll(session, admin)

    for variant in (
        _RECOVERY_CODE,
        _RECOVERY_CODE.lower(),
        _RECOVERY_CODE.replace("-", ""),
        f"  {_RECOVERY_CODE}  ",
        _RECOVERY_CODE.lower().replace("-", " "),
    ):
        # Reinstall the code each time, since a match consumes it.
        admin.totp_recovery_hashes = [hash_recovery_code(_RECOVERY_CODE)]
        await session.flush()
        accepted, method = await verify_login_code(session, user=admin, code=variant)
        assert accepted is True, f"variant {variant!r} was rejected"
        assert method == "recovery"


@pytest.mark.asyncio
async def test_an_unknown_recovery_code_is_rejected(session: AsyncSession) -> None:
    """A code that was never issued must not validate.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="recovery-unknown@example.com")
    await _enroll(session, admin)

    accepted, _ = await verify_login_code(session, user=admin, code="ZZZZ-ZZZZ-ZZZZ-ZZZZ")
    assert accepted is False


# ---------------------------------------------------------------------------
# challenge purpose separation: the privilege-escalation guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_login_challenge_cannot_be_spent_at_the_enrol_endpoint(
    session: AsyncSession,
) -> None:
    """THE most important assertion in this file.

    Scenario: an attacker has the admin's PASSWORD but not their phone -- the
    leaked-credentials case 2FA exists for. On a ``admin_totp_required``
    deployment an un-enrolled admin receives an ENROLMENT challenge, one that can
    bind a fresh authenticator. If the enrol endpoint also accepted a LOGIN
    challenge, the attacker would bind their OWN authenticator and walk in. The
    second factor would then protect the account against everyone except the
    person holding its password -- which is to say, against nobody who matters.

    Args:
        session: the test session.
    """
    settings = get_settings()
    admin = await _make_admin(session, email="escalation@example.com")

    login_challenge, _ = create_totp_challenge(
        str(admin.id),
        purpose=TOTP_CHALLENGE_LOGIN,
        ttl_seconds=settings.admin_totp_challenge_ttl_seconds,
        settings=settings,
    )

    # The attacker can compute a valid code for a secret of their own choosing;
    # what they must NOT be able to do is install it.
    with pytest.raises(Unauthorized) as excinfo:
        await enrol_and_login(
            session,
            challenge=login_challenge,
            code=_current_code(),
            request_ip="203.0.113.66",
        )
    assert excinfo.value.code == ErrorCode.TOKEN_INVALID
    assert admin.totp_enabled is False, "the attacker bound an authenticator"


@pytest.mark.asyncio
async def test_an_enrolment_challenge_cannot_be_spent_at_the_login_endpoint(
    session: AsyncSession,
) -> None:
    """The mirror image: an enrolment challenge must not complete a login.

    Less catastrophic than the direction above -- an enrolment challenge already
    implies the account has NO second factor -- but the same rule. Two challenge
    kinds that are interchangeable are two names for one challenge, and the
    separation stops being a property anyone can rely on.

    Args:
        session: the test session.
    """
    settings = get_settings()
    admin = await _make_admin(session, email="mirror@example.com")
    await _enroll(session, admin, enabled=False)

    enrol_challenge, _ = create_totp_challenge(
        str(admin.id),
        purpose=TOTP_CHALLENGE_ENROL,
        ttl_seconds=settings.admin_totp_challenge_ttl_seconds,
        settings=settings,
    )

    with pytest.raises(Unauthorized) as excinfo:
        await complete_admin_login(
            session,
            challenge=enrol_challenge,
            code=_current_code(),
            request_ip="203.0.113.67",
        )
    assert excinfo.value.code == ErrorCode.TOKEN_INVALID


@pytest.mark.asyncio
async def test_a_challenge_is_bound_to_one_account(session: AsyncSession) -> None:
    """Admin A's challenge must not complete admin B's login.

    The user id is inside the signed material, so re-pointing a challenge at
    another account invalidates the signature. Without that binding, one
    challenge would be a bearer token for whoever the attacker chose.

    Args:
        session: the test session.
    """
    victim = await _make_admin(session, email="victim@example.com")
    attacker = await _make_admin(session, email="attacker@example.com")
    await _enroll(session, attacker)

    challenge, _ = create_totp_challenge(
        str(attacker.id), purpose=TOTP_CHALLENGE_LOGIN, ttl_seconds=300
    )

    # Rewrite the subject to the victim, leaving the signature untouched.
    forged = challenge.replace(str(attacker.id), str(victim.id))
    assert forged != challenge

    with pytest.raises(Unauthorized):
        await complete_admin_login(
            session, challenge=forged, code=_current_code(), request_ip="203.0.113.68"
        )


@pytest.mark.asyncio
async def test_a_tampered_challenge_is_rejected(session: AsyncSession) -> None:
    """Any edit to the challenge must invalidate it.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="tampered@example.com")
    await _enroll(session, admin)

    challenge, _ = create_totp_challenge(
        str(admin.id), purpose=TOTP_CHALLENGE_LOGIN, ttl_seconds=300
    )

    parts = challenge.split(".")
    assert len(parts) == 5, "the challenge format changed; update this test"

    variants = [
        # Truncated signature.
        ".".join([*parts[:4], parts[4][:-4]]),
        # Wrong purpose field, signature left as-is.
        ".".join([parts[0], TOTP_CHALLENGE_ENROL, *parts[2:]]),
        # Pushed-out expiry.
        ".".join([parts[0], parts[1], str(int(parts[2]) + 999999), *parts[3:]]),
        "",
        "nonsense",
        challenge + ".",
        challenge[:-1],
    ]

    for forged in variants:
        with pytest.raises(Unauthorized):
            await complete_admin_login(
                session, challenge=forged, code=_current_code(), request_ip="203.0.113.69"
            )


@pytest.mark.asyncio
async def test_an_expired_challenge_is_rejected(session: AsyncSession) -> None:
    """A challenge must stop working once its window closes.

    Tested against the verification UNIT with an injected instant rather than by
    rewinding a private clock or sleeping. Expiry is an inequality against a
    moving clock, so without the injectable ``now`` the exact boundary -- "still
    valid at expires-1, dead at expires+1" -- could not be asserted at all; a
    ``time.sleep`` would only prove the coarse case and make this the slowest test
    in the suite.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="expired@example.com")
    await _enroll(session, admin)

    issue = _now()
    challenge, _ = create_totp_challenge(
        str(admin.id), purpose=TOTP_CHALLENGE_LOGIN, ttl_seconds=300, settings=get_settings()
    )

    # Just inside the window: valid. The signature is intact throughout, so these
    # three assertions isolate the clock check from the tamper check above.
    inside = verify_totp_challenge(
        challenge, purpose=TOTP_CHALLENGE_LOGIN, now=issue + timedelta(seconds=299)
    )
    assert inside == str(admin.id), "a challenge was rejected inside its own window"

    # One second past the 300-second expiry: dead.
    outside = verify_totp_challenge(
        challenge, purpose=TOTP_CHALLENGE_LOGIN, now=issue + timedelta(seconds=301)
    )
    assert outside is None, "an expired challenge still validated"

    # Deliberately no assertion through complete_admin_login here. That path reads
    # the real clock, and this challenge was issued moments ago with a 300-second
    # window, so it is genuinely still valid end-to-end -- exercising it would
    # only re-test the happy path. The injected-``now`` unit assertions above are
    # what actually pin the expiry boundary.


# ---------------------------------------------------------------------------
# forced enrolment: the lockout escape hatch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_required_deployment_demands_enrolment_not_a_dead_end(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``admin_totp_required`` must not strand an un-enrolled admin.

    If turning that switch on produced an unanswerable challenge, every
    un-enrolled admin -- including any created afterwards -- would be locked out
    of the console they administer, with no way back except a database edit. The
    challenge must be an ENROLMENT one, and spending it must both bind the factor
    and complete the login in one motion.

    Args:
        session: the test session.
        client: the ASGI client.
        monkeypatch: turns on the requirement for this test only.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "admin_totp_required", True)

    admin = await _make_admin(session, email="forced@example.com")
    data = await _login(client, "forced@example.com")

    assert data.get("status") == "totp_required", f"expected a challenge, got {data}"
    assert data.get("enrolment_required") is True, (
        "an un-enrolled admin on a required deployment must be told to enrol, "
        "not sent to a code box that can never accept anything"
    )

    # The console's own setup endpoint is unreachable here by design: it needs a
    # session, and this admin cannot get one until the second factor exists. The
    # forced-enrolment QR endpoint exists precisely to close that gap, so drive it
    # over HTTP rather than calling the service directly -- calling the service
    # would leave the endpoint, and the whole reason it exists, untested.
    challenge = str(data["challenge"])
    setup = await client.post(_ENROL_SETUP_PATH, json={"challenge": challenge, "code": "000000"})
    assert setup.status_code == 200, setup.text
    enrol_body = setup.json()["data"]

    secret = enrol_body["secret"]
    uri = enrol_body["provisioning_uri"]
    qr = enrol_body["qr_png"]
    assert secret, "no secret was returned for scanning"
    assert uri.startswith("otpauth://totp/"), uri
    assert secret in uri, "the provisioning URI must carry the secret"
    assert qr.startswith("data:image/png;base64,"), "the QR must be an inline PNG"

    # Now scan (simulated by computing the code) and complete the login.
    response = await client.post(
        _ENROL_PATH,
        json={"challenge": challenge, "code": pyotp.TOTP(secret).now()},
    )
    assert response.status_code == 200, response.text
    body = response.json()["data"]

    assert body.get("access_token"), "forced enrolment must land the admin in the console"
    assert body.get("recovery_codes"), "recovery codes must be returned exactly once"
    assert len(body["recovery_codes"]) == settings.admin_totp_recovery_codes

    await session.refresh(admin)
    assert admin.totp_enabled is True


@pytest.mark.asyncio
async def test_the_enrol_qr_endpoint_refuses_a_login_challenge(
    session: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The QR endpoint must accept ONLY an enrolment challenge.

    Same privilege-escalation guard as the enrol endpoint itself, on the step
    before it. A LOGIN challenge proves nothing but "the password was right", so
    if this endpoint accepted one, a password-only attacker could mint a QR for
    their OWN authenticator, bind it at ``/enrol``, and walk in -- the second
    factor protecting the account against everyone except the person holding its
    password.

    Args:
        session: the test session.
        client: the ASGI client.
        monkeypatch: turns on the requirement so an enrolled admin still exists to
            issue a login challenge against.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "admin_totp_required", True)

    admin = await _make_admin(session, email="qr-guard@example.com")
    await _enroll(session, admin)

    # An ENROLLED admin gets a LOGIN challenge, not an enrolment one.
    login_data = await _login(client, "qr-guard@example.com")
    assert login_data.get("status") == "totp_required"
    assert login_data.get("enrolment_required") is False

    response = await client.post(
        _ENROL_SETUP_PATH, json={"challenge": login_data["challenge"], "code": "000000"}
    )
    assert response.status_code == 401, response.text
    # The specific business code, not just "some 401": a login challenge must be
    # rejected as an invalid token, which is the same verdict the enrol endpoint
    # gives it. Anything else would mean this endpoint checked the challenge by a
    # different rule than its sibling, and the two could drift.
    assert response.json()["code"] == ErrorCode.TOKEN_INVALID, response.text


@pytest.mark.asyncio
async def test_forced_enrolment_refuses_an_already_enrolled_account(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The enrol path must not rotate a live secret.

    An enrolled admin gets a LOGIN challenge, so this cannot be reached through
    the normal flow -- which means reaching it implies a challenge that predates a
    binding that has since happened. Letting it through would replace the live
    secret and discard the recovery codes, silently locking out whoever holds the
    authenticator that was just bound.

    Args:
        session: the test session.
        monkeypatch: turns on the requirement so an enrol challenge can be issued.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "admin_totp_required", True)

    admin = await _make_admin(session, email="already-enrolled@example.com")

    # Issue the challenge BEFORE enrolling, then enrol -- recreating the stale
    # challenge situation rather than assuming it can happen.
    challenge, _ = create_totp_challenge(
        str(admin.id), purpose=TOTP_CHALLENGE_ENROL, ttl_seconds=300, settings=settings
    )
    await _enroll(session, admin)
    original_secret_enc = admin.totp_secret_enc
    original_hashes = list(admin.totp_recovery_hashes or [])

    with pytest.raises(Conflict):
        await enrol_and_login(
            session, challenge=challenge, code=_current_code(), request_ip="203.0.113.71"
        )

    assert admin.totp_secret_enc == original_secret_enc, "the live secret was rotated"
    assert list(admin.totp_recovery_hashes or []) == original_hashes, (
        "the recovery codes were discarded"
    )


# ---------------------------------------------------------------------------
# enrolment and disable, driven through the console
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_enrolment_flow_activates_only_after_a_real_code(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Setup alone must not enable anything; confirmation must require a valid code.

    A scan can fail silently and manual entry can be mistyped. If setup enabled
    the second factor immediately, either would lock the admin out of an account
    the server believes is protected.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    admin = await _make_admin(session, email="flow@example.com")
    headers = await _session_headers(client, "flow@example.com")

    setup = await client.post(f"{_SECURITY_PATH}/setup", headers=headers)
    assert setup.status_code == 200, setup.text
    body = setup.json()["data"]

    secret = body["secret"]
    assert secret
    assert body["provisioning_uri"].startswith("otpauth://totp/")
    assert secret in body["provisioning_uri"]
    assert body["qr_png"].startswith("data:image/png;base64,")

    await session.refresh(admin)
    assert admin.totp_enabled is False, "setup alone must not activate the second factor"

    # A wrong code must not activate it either.
    bad = await client.post(
        f"{_SECURITY_PATH}/confirm",
        json={"code": _wrong_code(pyotp.TOTP(secret).now())},
        headers=headers,
    )
    assert bad.status_code == 401, bad.text
    await session.refresh(admin)
    assert admin.totp_enabled is False

    # The right code activates it and returns recovery codes exactly once.
    good = await client.post(
        f"{_SECURITY_PATH}/confirm",
        json={"code": pyotp.TOTP(secret).now()},
        headers=headers,
    )
    assert good.status_code == 200, good.text
    codes = good.json()["data"]["recovery_codes"]
    assert len(codes) == get_settings().admin_totp_recovery_codes
    assert all(isinstance(c, str) and len(c) > 8 for c in codes)

    await session.refresh(admin)
    assert admin.totp_enabled is True
    assert admin.totp_enabled_at is not None


@pytest.mark.asyncio
async def test_confirming_without_a_pending_secret_is_a_conflict(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Confirmation with nothing to confirm must fail loudly, not silently enable.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    await _make_admin(session, email="nopending@example.com")
    headers = await _session_headers(client, "nopending@example.com")

    response = await client.post(
        f"{_SECURITY_PATH}/confirm", json={"code": "123456"}, headers=headers
    )
    assert response.status_code == 409, response.text


@pytest.mark.asyncio
async def test_disable_requires_the_password(
    session: AsyncSession, client: AsyncClient
) -> None:
    """A valid session must not be enough to remove the second factor.

    The threat is not a remote attacker forging a request -- ``CurrentAdmin``
    already stops that. It is an UNATTENDED CONSOLE: a browser left open on a
    desk, or a session cookie lifted from a machine that also holds the cookie
    jar. Either reaches every other admin endpoint. If disabling 2FA needed
    nothing more, stealing a session would be a one-step path to permanently
    stripping the account's second factor.

    Note the ordering: the session is taken BEFORE enrolment, because an enrolled
    admin can no longer get one with a password alone.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    admin = await _make_admin(session, email="disable-me@example.com")
    headers = await _session_headers(client, "disable-me@example.com")
    await _enroll(session, admin)

    wrong = await client.post(
        f"{_SECURITY_PATH}/disable",
        json={"password": "not-the-password"},
        headers=headers,
    )
    assert wrong.status_code == 401, wrong.text
    await session.refresh(admin)
    assert admin.totp_enabled is True, "a wrong password disabled the second factor"

    right = await client.post(
        f"{_SECURITY_PATH}/disable", json={"password": _PASSWORD}, headers=headers
    )
    assert right.status_code == 200, right.text
    assert right.json()["data"]["disabled"] is True

    await session.refresh(admin)
    assert admin.totp_enabled is False
    assert admin.totp_secret_enc is None
    assert not admin.totp_recovery_hashes


@pytest.mark.asyncio
async def test_a_failed_disable_attempt_is_audited_despite_the_rollback(
    session: AsyncSession, client: AsyncClient
) -> None:
    """An attempt to downgrade an account must survive the rollback.

    Someone trying to turn off 2FA and failing to prove they own the account is
    exactly the event an operator needs afterwards -- especially if it repeats.
    The handler raises, so a row on the request session would vanish with it.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    admin = await _make_admin(session, email="disable-audit@example.com")
    headers = await _session_headers(client, "disable-audit@example.com")
    await _enroll(session, admin)

    response = await client.post(
        f"{_SECURITY_PATH}/disable",
        json={"password": "not-the-password"},
        headers=headers,
    )
    assert response.status_code == 401, response.text

    rows = (
        (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.ADMIN_TOTP_DISABLED)
            )
        )
        .scalars()
        .all()
    )
    assert rows, "a failed downgrade attempt left no audit row"
    detail: dict[str, Any] = rows[-1].detail_json or {}
    assert detail.get("outcome") == "password_recheck_failed"
    # The submitted password must never be recorded.
    assert "not-the-password" not in str(detail)


@pytest.mark.asyncio
async def test_disable_is_idempotent(session: AsyncSession, client: AsyncClient) -> None:
    """Disabling twice must not error.

    A double-click on a settings button is not a security event, and reporting
    one would train admins to ignore the real ones.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    admin = await _make_admin(session, email="twice@example.com")
    headers = await _session_headers(client, "twice@example.com")
    await _enroll(session, admin)

    first = await client.post(
        f"{_SECURITY_PATH}/disable", json={"password": _PASSWORD}, headers=headers
    )
    assert first.json()["data"]["disabled"] is True

    second = await client.post(
        f"{_SECURITY_PATH}/disable", json={"password": _PASSWORD}, headers=headers
    )
    assert second.status_code == 200, second.text
    assert second.json()["data"]["disabled"] is False


@pytest.mark.asyncio
async def test_the_status_endpoint_reports_the_count_not_the_codes(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Recovery codes are shown once; the status endpoint reports how many remain.

    They exist only as digests, so there is nothing to return even in principle.
    What the console needs is a number, to warn an admin whose pool is nearly
    empty.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    admin = await _make_admin(session, email="status@example.com")
    headers = await _session_headers(client, "status@example.com")
    await _enroll(session, admin, recovery=(_RECOVERY_CODE, "WXYZ-2346-789A-BCDE"))

    response = await client.get(_SECURITY_PATH, headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]

    assert data["enabled"] is True
    assert data["recovery_codes_left"] == 2
    assert _RECOVERY_CODE not in response.text
    assert admin.totp_secret_enc not in response.text

    # Spending one must be reflected in the count.
    await verify_login_code(session, user=admin, code=_RECOVERY_CODE)
    after = await client.get(_SECURITY_PATH, headers=headers)
    assert after.json()["data"]["recovery_codes_left"] == 1


@pytest.mark.asyncio
async def test_the_security_endpoints_reject_an_unauthenticated_caller(
    client: AsyncClient,
) -> None:
    """No second-factor endpoint may be reachable without a session.

    Args:
        client: the ASGI client.
    """
    attempts = [
        ("get", _SECURITY_PATH),
        ("post", f"{_SECURITY_PATH}/setup"),
        ("post", f"{_SECURITY_PATH}/confirm"),
        ("post", f"{_SECURITY_PATH}/disable"),
    ]
    for method, path in attempts:
        if method == "get":
            response = await client.get(path)
        else:
            response = await client.post(path, json={})
        assert response.status_code == 401, f"{path} answered {response.status_code}"


# ---------------------------------------------------------------------------
# fail closed
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_undecryptable_secret_fails_closed(session: AsyncSession) -> None:
    """A secret that cannot be decrypted must DENY, not fall back to password-only.

    This happens after a ``SECRET_KEY`` rotation without re-encryption. The
    tempting implementation -- "no usable secret, so no second factor" -- would
    silently downgrade an enrolled admin to a password, which is the one outcome
    worse than locking them out, because nobody would notice.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="rotated-key@example.com")
    await _enroll(session, admin, recovery=(_RECOVERY_CODE,))

    # Simulate a key rotation by re-encrypting under a different secret.
    foreign_key = derive_totp_fernet_key("a-completely-different-secret-key")
    admin.totp_secret_enc = encrypt_secret(_SECRET, foreign_key)
    await session.flush()

    assert needs_second_factor(admin) is True, (
        "the account is still flagged as protected, so it must not fall through"
    )

    accepted, _ = await verify_login_code(session, user=admin, code=_current_code())
    assert accepted is False, "an undecryptable secret was treated as 'no second factor'"

    # Recovery codes are digests and need no decryption, so they still work --
    # the intended escape hatch for exactly this situation.
    admin.totp_recovery_hashes = [hash_recovery_code(_RECOVERY_CODE)]
    await session.flush()
    accepted_recovery, method = await verify_login_code(
        session, user=admin, code=_RECOVERY_CODE
    )
    assert accepted_recovery is True
    assert method == "recovery"


@pytest.mark.asyncio
async def test_disabling_clears_every_trace_of_the_factor(session: AsyncSession) -> None:
    """A disabled account must hold no residual second-factor material.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="cleared@example.com")
    await _enroll(session, admin)

    removed = await disable_totp(session, user=admin, request_ip="203.0.113.72")
    assert removed is True

    assert admin.totp_secret_enc is None
    assert admin.totp_recovery_hashes is None
    assert admin.totp_last_used_at is None
    assert admin.totp_enabled_at is None
    assert admin.totp_enabled is False

    # And disabling again reports that there was nothing to remove.
    assert await disable_totp(session, user=admin, request_ip="203.0.113.72") is False


# ---------------------------------------------------------------------------
# at-rest protection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_secret_is_stored_encrypted(session: AsyncSession) -> None:
    """The column must hold ciphertext, and under the TOTP-specific key.

    A database-only leak -- a stolen dump, an escaped backup, a read replica --
    must not yield working second factors. The key is derived with its own HKDF
    domain so it does not share material with the activation-code cipher: one
    leak should not take both.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="atrest@example.com")
    secret, uri, _ = await begin_enrolment(session, user=admin)

    stored = admin.totp_secret_enc
    assert stored, "no secret was persisted"
    assert secret not in stored, "the secret is stored in plaintext"
    assert secret in uri, "the provisioning URI must carry the secret for scanning"

    cfg = get_settings()
    assert decrypt_secret(stored, derive_totp_fernet_key(cfg.secret_key)) == secret

    # The activation-code key must NOT open it -- the two HKDF domains are
    # separate, which is the whole reason there are two.
    with pytest.raises(InvalidToken):
        decrypt_secret(stored, derive_fernet_key(cfg.secret_key))


@pytest.mark.asyncio
async def test_recovery_codes_are_stored_as_digests(session: AsyncSession) -> None:
    """Recovery codes are compared, never recomputed, so they are hashed.

    They are the weakest link in the scheme -- no clock, no device, printed on
    paper that may sit in a drawer for years -- so a database leak must not hand
    them over.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="digests@example.com")
    await _enroll(session, admin, recovery=(_RECOVERY_CODE,))

    stored = [str(entry) for entry in (admin.totp_recovery_hashes or [])]
    assert len(stored) == 1
    assert _RECOVERY_CODE not in stored
    assert stored[0] == hash_recovery_code(_RECOVERY_CODE)
    assert len(stored[0]) == 64, "expected a hex SHA-256 digest"


@pytest.mark.asyncio
async def test_no_code_or_secret_reaches_the_audit_trail(session: AsyncSession) -> None:
    """Neither the secret nor any submitted code may be logged.

    The audit trail is readable by every admin and exportable as CSV. A code in
    it would be a replayable credential sitting in a report; a secret would be
    worse.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="clean-audit@example.com")
    secret, _, _ = await begin_enrolment(session, user=admin)
    code = pyotp.TOTP(secret).now()

    await confirm_enrolment(session, user=admin, code=code, request_ip="203.0.113.73")

    rows = (
        (
            await session.execute(
                select(AuditLog).where(AuditLog.action == AuditAction.ADMIN_TOTP_ENABLED)
            )
        )
        .scalars()
        .all()
    )
    assert rows, "enrolment left no audit row"

    for row in rows:
        blob = str(row.detail_json or {}) + str(row.target_id or "")
        assert code not in blob, "the submitted code was audited"
        assert secret not in blob, "the TOTP secret was audited"


# ---------------------------------------------------------------------------
# a password-only login must not leak which admins are enrolled
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_wrong_password_is_still_uniform_for_an_enrolled_admin(
    session: AsyncSession, client: AsyncClient
) -> None:
    """Adding a second factor must not create a new enumeration channel.

    Before this feature, a wrong password and an unknown address were
    indistinguishable. Enrolled admins must not become distinguishable either: if
    a wrong password on an enrolled account answered differently from one on an
    un-enrolled account, the response itself would list which admins have 2FA --
    a useful map for anyone planning to attack the console.

    Args:
        session: the test session.
        client: the ASGI client.
    """
    enrolled = await _make_admin(session, email="enrolled-probe@example.com")
    await _enroll(session, enrolled)
    await _make_admin(session, email="plain-probe@example.com")

    responses = []
    for address in (
        "enrolled-probe@example.com",
        "plain-probe@example.com",
        "nobody-at-all@example.com",
    ):
        response = await client.post(
            _ADMIN_LOGIN_PATH, json={"email": address, "password": "wrong-password-entirely"}
        )
        responses.append(response)

    statuses = {r.status_code for r in responses}
    assert statuses == {401}, f"statuses diverged: {statuses}"

    # Compare the parsed code/msg, not the raw text: every error body carries a
    # per-request ``trace_id``, so raw-text equality could never hold. This is the
    # same discipline ``test_admin_login_security`` uses -- the uniform-response
    # property is about the business code and message, not the trace id.
    bodies = [r.json() for r in responses]
    codes = {body["code"] for body in bodies}
    messages = {body["msg"] for body in bodies}
    assert codes == {ErrorCode.UNAUTHENTICATED}, f"codes diverged: {codes}"
    assert len(messages) == 1, f"messages diverged: {messages}"

    # And nothing leaks that one of these addresses is an enrolled admin. The
    # enrolled account is the interesting case: if the response hinted at its
    # second factor, an attacker would get a free map of which admins have 2FA --
    # worth having before choosing a target.
    joined = " ".join(str(body) for body in bodies)
    for leak in ("totp_required", "challenge", "enrolment", "两步"):
        assert leak not in joined, f"response leaked '{leak}': {joined}"


@pytest.mark.asyncio
async def test_admin_login_never_returns_a_session_without_the_second_factor(
    session: AsyncSession,
) -> None:
    """The service layer itself must withhold the session, not just the route.

    Guards against a future refactor that moves the check into a route wrapper:
    any caller of ``admin_login`` -- a CLI, a script, a new endpoint -- would then
    silently skip it.

    Args:
        session: the test session.
    """
    admin = await _make_admin(session, email="service-level@example.com")
    await _enroll(session, admin)

    result = await admin_login(
        session,
        email="service-level@example.com",
        password=_PASSWORD,
        request_ip="203.0.113.74",
    )
    # The return type is the assertion: a session would be a TokenPair, which has
    # access_token and no challenge. Asserting on the real type rather than a
    # duck-typed stand-in means a refactor that swaps the union order still has to
    # produce an actual challenge object to pass.
    assert isinstance(result, TotpChallengeOut), (
        f"expected a TotpChallengeOut, got {type(result).__name__}"
    )
    assert result.challenge, "the challenge carries no token"
    assert result.enrolment_required is False
    assert not hasattr(result, "access_token"), "a challenge must not carry a session"
