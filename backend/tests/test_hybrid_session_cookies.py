"""Hybrid session cookies: the refresh token lives in a cookie, not the body.

WHAT CHANGED, AND WHAT COULD SILENTLY BREAK
-------------------------------------------
Both front-ends used to keep the refresh token in ``localStorage``. Any script on
the page could read it, so one XSS became a seven-day renewable credential rather
than a one-session problem. The refresh token now travels as an HttpOnly cookie and
the response body carries only the access token.

That is a change to a CONTRACT, and contract changes of this shape fail quietly:

* Putting ``refresh_token`` back in the body would break nothing functionally. The
  site would keep working, every existing test would keep passing, and the XSS
  exposure would simply be back. Only an assertion on the body's KEYS catches it.
* Setting the cookie for the wrong audience would still "work" in a single-session
  browser. It breaks only for an operator who is also a reader -- the two sessions
  would overwrite one cookie, so signing into the console would sign out of the
  reading site.
* Hardcoding ``Secure`` would break every deployment without a certificate, and
  this project serves plain HTTP until an operator installs one. The failure is
  "signed in, then immediately signed out", which points nowhere near its cause.

So these tests assert the shape of the response and the attributes of the cookie,
not merely that a login succeeded.

AUDIENCE SELECTION IS THE SUBTLE PART
-------------------------------------
``/auth/refresh`` serves both audiences, and one browser can legitimately hold
both cookies. The endpoint therefore requires the caller to name the audience, and
refuses an unknown one rather than guessing: guessing would hand the reader client
an admin-audience access token, which every content route then rejects -- a
mysterious sign-out on the reading site with nothing in the logs to explain it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import hash_password
from app.db.session import get_db
from app.main import create_app
from app.models.enums import TokenAudience, UserRole, UserStatus
from app.models.user import User
from app.services.auth import get_user_by_email

_PREFIX = "/api/v1"

#: The admin password used throughout. Long enough for the password policy.
_PASSWORD = "correct-horse-battery"

_USER_AUD = TokenAudience.USER.value
_ADMIN_AUD = TokenAudience.ADMIN.value


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """An ASGI client whose ``get_db`` yields the test transaction's session.

    httpx keeps a cookie jar, so a cookie set by one response is sent on the next
    request to a matching path -- which is what makes the refresh and logout tests
    below exercise the real browser behaviour rather than a hand-assembled header.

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


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


async def _make_reader(session: AsyncSession, email: str) -> User:
    """Create an active reader account.

    Args:
        session: the test session.
        email: unique address.

    Returns:
        User: the row, re-fetched the way production does so relationships are
        loaded.
    """
    session.add(User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE))
    await session.flush()
    user = await get_user_by_email(session, email)
    assert user is not None
    return user


async def _make_admin(session: AsyncSession, email: str) -> User:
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


async def _reader_login(
    client: AsyncClient,
    session: AsyncSession,
    email: str,
    headers: dict[str, str] | None = None,
) -> Response:
    """Sign a reader in over HTTP: request a code, then log in with it.

    The dev mail backend echoes the code in ``dev_code``, which is the only reason
    this can drive the real endpoints instead of minting a token directly. Driving
    the endpoints matters here: the cookie is set BY the route, so a test that
    bypassed the route would not test anything.

    Args:
        client: the ASGI client.
        session: the test session.
        email: address to sign in.
        headers: extra request headers (e.g. X-Forwarded-Proto) for the login call.

    Returns:
        Response: the login response.
    """
    await _make_reader(session, email)

    sent = await client.post(
        f"{_PREFIX}/auth/send-code", json={"email": email, "purpose": "login"}
    )
    assert sent.status_code == 200, sent.text
    code = sent.json()["data"]["dev_code"]
    assert code, "dev mail mode must echo the code"

    return await client.post(
        f"{_PREFIX}/auth/login", json={"email": email, "code": code}, headers=headers
    )


async def _admin_login(client: AsyncClient, session: AsyncSession, email: str) -> Response:
    """Sign an admin in over HTTP with a password.

    Args:
        client: the ASGI client.
        session: the test session.
        email: address to sign in.

    Returns:
        Response: the login response.
    """
    await _make_admin(session, email)
    return await client.post(
        f"{_PREFIX}/auth/admin/login", json={"email": email, "password": _PASSWORD}
    )


def _set_cookie_headers(response: Response) -> list[str]:
    """Every raw ``Set-Cookie`` header on a response.

    Args:
        response: the response to inspect.

    Returns:
        list[str]: raw header values, attributes included. Raw rather than parsed,
        because HttpOnly / Secure / SameSite are attributes that httpx's cookie jar
        deliberately does not expose to callers -- and they are exactly what these
        tests need to assert.
    """
    return response.headers.get_list("set-cookie")


def _cookie_header(response: Response, name: str) -> str | None:
    """The raw ``Set-Cookie`` header for one cookie name.

    Args:
        response: the response to inspect.
        name: the cookie name.

    Returns:
        str | None: the header value, or None when that cookie was not set.
    """
    for raw in _set_cookie_headers(response):
        if raw.startswith(f"{name}="):
            return raw
    return None


def _cookie_value(response: Response, name: str) -> str | None:
    """The value of one cookie as set by a response.

    Args:
        response: the response to inspect.
        name: the cookie name.

    Returns:
        str | None: the value, or None when the cookie was not set. An empty
        string means it was set to nothing, which is how a deletion looks.

    Notes:
        Per RFC 6265 a cookie value MAY be wrapped in one pair of double quotes,
        and Starlette does exactly that for an empty value -- a deletion is sent
        as ``name=""``. Stripping one layer of surrounding quotes here is what
        makes ``== ""`` mean "empty" rather than "the two-character string
        ``""``". A refresh token is url-safe base64 and never quoted, so this does
        not alter a real value.
    """
    header = _cookie_header(response, name)
    if header is None:
        return None
    raw = header.split(";", 1)[0].split("=", 1)[1]
    if len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
        return raw[1:-1]
    return raw


# ---------------------------------------------------------------------------
# login: the token moves out of the body and into a cookie
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reader_login_puts_the_refresh_token_in_a_cookie_not_the_body(
    client: AsyncClient, session: AsyncSession
) -> None:
    """The body carries an access token; the refresh token only ever rides a cookie.

    This is THE assertion the whole change exists for. Removing ``refresh_token``
    from the body would not break any other test in the suite, because nothing else
    inspects the body's key set -- and putting it back would restore the XSS
    exposure without a single failure.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    cfg = get_settings()
    response = await _reader_login(client, session, "reader@example.com")
    assert response.status_code == 200, response.text

    data = response.json()["data"]
    assert data.get("access_token"), "the body must still carry the access token"
    assert data.get("expires_in"), "the client needs the lifetime to schedule a refresh"
    assert "refresh_token" not in data, (
        "the refresh token leaked into the response body; it must travel only as an "
        "HttpOnly cookie"
    )

    token = _cookie_value(response, cfg.session_cookie_user)
    assert token, f"the reader cookie {cfg.session_cookie_user!r} was not set"
    assert len(token) > 32, "the cookie does not look like a refresh token"


@pytest.mark.asyncio
async def test_the_cookie_is_httponly_scoped_and_samesite(
    client: AsyncClient, session: AsyncSession
) -> None:
    """Each cookie attribute is load-bearing, so each is asserted separately.

    * ``HttpOnly`` is the entire point -- without it, script on the page reads the
      token and the change bought nothing.
    * ``Path`` limits which requests carry it. The default ``/`` would attach a
      refresh credential to every static asset request.
    * ``SameSite`` is what stands in for a CSRF token here, so its absence would
      leave every state-changing POST open to a cross-site form.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    cfg = get_settings()
    response = await _reader_login(client, session, "attrs@example.com")
    header = _cookie_header(response, cfg.session_cookie_user)
    assert header is not None

    lowered = header.lower()
    assert "httponly" in lowered, f"cookie is not HttpOnly: {header}"
    assert f"path={cfg.session_cookie_path}".lower() in lowered, (
        f"cookie path is not scoped to {cfg.session_cookie_path}: {header}"
    )
    assert f"samesite={cfg.session_cookie_samesite_user}".lower() in lowered, (
        f"cookie is missing SameSite={cfg.session_cookie_samesite_user}: {header}"
    )


@pytest.mark.asyncio
async def test_cookie_max_age_matches_the_refresh_token_lifetime(
    client: AsyncClient, session: AsyncSession
) -> None:
    """The cookie must not outlive the token it carries, nor expire before it.

    A cookie that outlives the token is dead weight the browser keeps sending. One
    that expires first signs the user out early while the server still considers
    the session valid -- which presents as an unexplained logout.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    cfg = get_settings()
    response = await _reader_login(client, session, "maxage@example.com")
    header = _cookie_header(response, cfg.session_cookie_user)
    assert header is not None

    expected = cfg.refresh_token_ttl_days * 86_400
    assert f"max-age={expected}" in header.lower(), (
        f"cookie Max-Age does not match the refresh TTL of {expected}s: {header}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("forwarded_proto", "expect_secure"),
    [("http", False), ("https", True)],
)
async def test_the_secure_flag_follows_the_browser_scheme(
    client: AsyncClient,
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    forwarded_proto: str,
    expect_secure: bool,
) -> None:
    """``Secure`` follows the browser's real scheme, never APP_ENV alone.

    A Secure cookie is not sent over plain HTTP. This project serves HTTP until an
    operator installs a certificate, so the old "production => Secure" rule broke
    login on every HTTPS-less production deployment: the browser dropped the
    cookie and the next reload signed the reader out ("刷新就登出"). The flag must
    therefore track X-Forwarded-Proto -- https behind a TLS proxy, http without
    one -- in BOTH app environments. Both directions are asserted, because getting
    either one wrong is a real bug: insecure on a TLS hop leaks the token over
    plaintext, secure on an HTTP hop breaks the site.

    Args:
        client: the ASGI client.
        session: the test session.
        monkeypatch: flips the environment for this test only.
        forwarded_proto: the scheme nginx reports for the browser hop.
        expect_secure: whether the Secure attribute must be present.
    """
    cfg = get_settings()
    monkeypatch.setattr(cfg, "session_cookie_secure", None)
    assert cfg.cookie_secure_for(forwarded_proto) is expect_secure

    for app_env in ("development", "production"):
        monkeypatch.setattr(cfg, "app_env", app_env)
        response = await _reader_login(
            client,
            session,
            f"secure-{app_env}-{forwarded_proto}@example.com",
            headers={"X-Forwarded-Proto": forwarded_proto},
        )
        header = _cookie_header(response, cfg.session_cookie_user)
        assert header is not None
        assert ("secure" in header.lower()) is expect_secure, (
            f"proto={forwarded_proto} env={app_env}: Secure should be {expect_secure}: {header}"
        )


@pytest.mark.asyncio
async def test_explicit_cookie_secure_overrides_the_auto_rule(
    client: AsyncClient,
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicit SESSION_COOKIE_SECURE wins over the scheme-based auto rule.

    Args:
        client: the ASGI client.
        session: the test session.
        monkeypatch: pins the explicit setting for this test only.
    """
    cfg = get_settings()
    monkeypatch.setattr(cfg, "session_cookie_secure", True)
    assert cfg.cookie_secure_for("http") is True

    response = await _reader_login(
        client,
        session,
        "forced-secure@example.com",
        headers={"X-Forwarded-Proto": "http"},
    )
    header = _cookie_header(response, cfg.session_cookie_user)
    assert header is not None
    assert "secure" in header.lower(), f"explicit Secure was ignored: {header}"


@pytest.mark.asyncio
async def test_admin_login_sets_the_admin_cookie_not_the_reader_one(
    client: AsyncClient, session: AsyncSession
) -> None:
    """The two audiences get two cookies, so one sign-in cannot evict the other.

    An operator who is also a reader holds both sessions in one browser. A single
    shared cookie name would make signing into the console overwrite the reading
    session -- the exact interference the two-audience split exists to prevent.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    cfg = get_settings()
    response = await _admin_login(client, session, "console@example.com")
    assert response.status_code == 200, response.text

    data = response.json()["data"]
    assert data.get("access_token")
    assert "refresh_token" not in data

    assert _cookie_value(response, cfg.session_cookie_admin), "no admin cookie was set"
    assert _cookie_header(response, cfg.session_cookie_user) is None, (
        "an admin login must not touch the reader cookie"
    )


@pytest.mark.asyncio
async def test_admin_login_cookie_is_samesite_strict(
    client: AsyncClient, session: AsyncSession
) -> None:
    """The console cookie is Strict; the reader one is deliberately Lax.

    Nobody arrives at the admin login from another site, so Strict costs nothing
    there and blocks the cross-site POST outright. Readers DO arrive from elsewhere
    -- share links are opened from chat apps -- and Strict would drop the cookie on
    that first top-level navigation, making a signed-in reader look signed out.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    cfg = get_settings()
    response = await _admin_login(client, session, "strict@example.com")
    header = _cookie_header(response, cfg.session_cookie_admin)
    assert header is not None
    assert "samesite=strict" in header.lower(), header


@pytest.mark.asyncio
async def test_a_login_challenge_sets_no_cookie_at_all(
    client: AsyncClient,
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A correct password is NOT a session when a second factor is pending.

    This is the single most dangerous line in the login route. Setting a refresh
    cookie on the challenge branch would hand a renewable seven-day session to
    anyone who knows the password alone -- reopening, silently, the exact hole the
    two-step verification work closed. Nothing functional would break, so only this
    assertion stands between that regression and production.

    ``admin_totp_required`` is used to produce the challenge because it needs no
    fabricated TOTP state.

    Args:
        client: the ASGI client.
        session: the test session.
        monkeypatch: turns on the requirement for this test only.
    """
    cfg = get_settings()
    monkeypatch.setattr(cfg, "admin_totp_required", True)

    response = await _admin_login(client, session, "must-enrol@example.com")
    assert response.status_code == 200, response.text

    data = response.json()["data"]
    assert data.get("status") == "totp_required", f"expected a challenge, got {data}"
    assert "access_token" not in data

    assert _set_cookie_headers(response) == [], (
        "a login that stopped at the challenge set a session cookie: "
        f"{_set_cookie_headers(response)}"
    )


# ---------------------------------------------------------------------------
# refresh: the cookie is the primary channel, the body is a fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_refresh_reads_the_cookie_without_a_body(
    client: AsyncClient, session: AsyncSession
) -> None:
    """The new client sends nothing but the cookie and gets a fresh access token.

    Args:
        client: the ASGI client, whose jar now holds the login cookie.
        session: the test session.
    """
    login = await _reader_login(client, session, "refresh@example.com")
    assert login.status_code == 200, login.text

    response = await client.post(f"{_PREFIX}/auth/refresh", params={"audience": _USER_AUD})
    assert response.status_code == 200, response.text

    data = response.json()["data"]
    assert data.get("access_token"), "refresh issued no access token"
    assert "refresh_token" not in data, "refresh leaked the new token into the body"


@pytest.mark.asyncio
async def test_refresh_rotates_the_cookie(
    client: AsyncClient, session: AsyncSession
) -> None:
    """Each refresh must issue a DIFFERENT token, and re-set the cookie with it.

    Rotation is what makes a stolen refresh token self-reporting: the legitimate
    client's next refresh finds its session already revoked. Serving the same token
    again would keep a stolen one valid indefinitely.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    cfg = get_settings()
    login = await _reader_login(client, session, "rotate@example.com")
    first = _cookie_value(login, cfg.session_cookie_user)
    assert first

    response = await client.post(f"{_PREFIX}/auth/refresh", params={"audience": _USER_AUD})
    assert response.status_code == 200, response.text
    second = _cookie_value(response, cfg.session_cookie_user)

    assert second, "refresh did not re-set the cookie"
    assert second != first, "refresh re-issued the same token: rotation is not happening"


@pytest.mark.asyncio
async def test_refresh_still_accepts_a_body_token_for_migration(
    client: AsyncClient, session: AsyncSession
) -> None:
    """A browser signed in before this change must survive the deploy.

    Such a browser holds its token in localStorage and has no cookie. Refusing the
    body would sign every active user out at the moment of deployment -- a
    self-inflicted outage for a security improvement. The response sets the cookie,
    so the client migrates over on this very exchange.

    The token used here is read back out of the login cookie, which also proves the
    cookie carries a genuine refresh token rather than an opaque blob.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    cfg = get_settings()
    login = await _reader_login(client, session, "migrate@example.com")
    token = _cookie_value(login, cfg.session_cookie_user)
    assert token

    # Drop the jar so the cookie cannot be what authenticates this request.
    client.cookies.clear()

    response = await client.post(
        f"{_PREFIX}/auth/refresh",
        json={"refresh_token": token},
        params={"audience": _USER_AUD},
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"].get("access_token")
    assert _cookie_value(response, cfg.session_cookie_user), (
        "the body path must also set the cookie, or the client never migrates"
    )


@pytest.mark.asyncio
async def test_the_cookie_wins_when_both_channels_carry_a_token(
    client: AsyncClient, session: AsyncSession
) -> None:
    """The cookie takes precedence over the body when both are present.

    The body is the channel a script on the page can populate with an arbitrary
    value; the cookie is attached by the browser. Preferring the body would let
    injected script steer which session gets refreshed.

    Args:
        client: the ASGI client, holding a valid cookie.
        session: the test session.
    """
    login = await _reader_login(client, session, "precedence@example.com")
    assert login.status_code == 200, login.text

    # A well-formed but bogus token in the body. If the body won, this would 401.
    response = await client.post(
        f"{_PREFIX}/auth/refresh",
        json={"refresh_token": "x" * 40},
        params={"audience": _USER_AUD},
    )
    assert response.status_code == 200, (
        f"the body token was preferred over the cookie: {response.text}"
    )


@pytest.mark.asyncio
async def test_refresh_with_neither_channel_is_401(
    client: AsyncClient,
) -> None:
    """No cookie and no body token is an unauthenticated refresh, not a 500.

    Args:
        client: the ASGI client, with an empty cookie jar.
    """
    response = await client.post(f"{_PREFIX}/auth/refresh", params={"audience": _USER_AUD})
    assert response.status_code == 401, response.text
    assert "access_token" not in response.text


@pytest.mark.asyncio
async def test_an_unknown_audience_is_refused_rather_than_guessed(
    client: AsyncClient, session: AsyncSession
) -> None:
    """A caller must name a real audience; the endpoint must not pick one for it.

    Guessing would turn a client bug into a silently refreshed WRONG session. The
    failure would surface later as a token that every route rejects, with no error
    at the point where the mistake was made.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    login = await _reader_login(client, session, "audience@example.com")
    assert login.status_code == 200, login.text

    response = await client.post(f"{_PREFIX}/auth/refresh", params={"audience": "kb-site-root"})
    assert response.status_code == 401, response.text


@pytest.mark.asyncio
async def test_a_reader_cookie_cannot_refresh_an_admin_session(
    client: AsyncClient, session: AsyncSession
) -> None:
    """Naming the admin audience while holding only a reader cookie must fail.

    This is the isolation property that a single shared cookie would destroy. It
    also pins that the audience parameter selects WHICH cookie is read, rather than
    being decorative: if the endpoint read any cookie it found, this would succeed.

    Args:
        client: the ASGI client, holding a reader cookie.
        session: the test session.
    """
    login = await _reader_login(client, session, "cross@example.com")
    assert login.status_code == 200, login.text

    response = await client.post(f"{_PREFIX}/auth/refresh", params={"audience": _ADMIN_AUD})
    assert response.status_code == 401, (
        f"a reader cookie refreshed an admin session: {response.text}"
    )


@pytest.mark.asyncio
async def test_both_sessions_can_coexist_in_one_browser(
    client: AsyncClient, session: AsyncSession
) -> None:
    """An operator who is also a reader keeps both sessions, and refreshes each.

    The scenario the two cookie names exist for. Signing into the console must not
    disturb the reading session already in the jar.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    cfg = get_settings()

    reader_login = await _reader_login(client, session, "dual-reader@example.com")
    assert reader_login.status_code == 200, reader_login.text
    reader_cookie = _cookie_value(reader_login, cfg.session_cookie_user)
    assert reader_cookie

    admin_login = await _admin_login(client, session, "dual-admin@example.com")
    assert admin_login.status_code == 200, admin_login.text
    # The admin login must not have clobbered the reader cookie.
    assert _cookie_header(admin_login, cfg.session_cookie_user) is None

    for audience in (_USER_AUD, _ADMIN_AUD):
        response = await client.post(
            f"{_PREFIX}/auth/refresh", params={"audience": audience}
        )
        assert response.status_code == 200, f"{audience}: {response.text}"
        assert response.json()["data"].get("access_token"), audience


# ---------------------------------------------------------------------------
# logout: the cookie must actually be removed
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_logout_clears_the_reader_cookie(
    client: AsyncClient, session: AsyncSession
) -> None:
    """Signing out must delete the cookie, not merely revoke the row.

    Revoking the session row is not sufficient on its own: the browser would still
    hold a refresh token whose session is dead, so the next page load would attempt
    a refresh, fail, and land back on the login page. That works, but it presents
    as a broken session rather than a clean sign-out.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    cfg = get_settings()
    login = await _reader_login(client, session, "logout@example.com")
    access = login.json()["data"]["access_token"]

    response = await client.post(
        f"{_PREFIX}/auth/logout",
        json={},
        headers={"Authorization": f"Bearer {access}"},
    )
    assert response.status_code == 200, response.text

    header = _cookie_header(response, cfg.session_cookie_user)
    assert header is not None, "logout did not send a Set-Cookie for the reader session"
    assert _cookie_value(response, cfg.session_cookie_user) == "", (
        f"logout did not blank the cookie: {header}"
    )
    # An expiry in the past (or Max-Age=0) is what actually makes the browser drop
    # it. A blank value alone would leave an empty cookie in the jar.
    lowered = header.lower()
    assert "max-age=0" in lowered or "expires=" in lowered, (
        f"the deletion cookie carries no expiry, so the browser may keep it: {header}"
    )


@pytest.mark.asyncio
async def test_admin_logout_clears_only_the_admin_cookie(
    client: AsyncClient, session: AsyncSession
) -> None:
    """Console sign-out must leave a reader session in the same browser intact.

    Args:
        client: the ASGI client.
        session: the test session.
    """
    cfg = get_settings()
    login = await _admin_login(client, session, "admin-logout@example.com")
    access = login.json()["data"]["access_token"]

    response = await client.post(
        f"{_PREFIX}/auth/admin/logout",
        json={},
        headers={"Authorization": f"Bearer {access}"},
    )
    assert response.status_code == 200, response.text

    admin_header = _cookie_header(response, cfg.session_cookie_admin)
    assert admin_header is not None, "admin logout did not clear the admin cookie"
    assert _cookie_value(response, cfg.session_cookie_admin) == ""

    assert _cookie_header(response, cfg.session_cookie_user) is None, (
        "admin logout touched the reader cookie, evicting a separate session"
    )
