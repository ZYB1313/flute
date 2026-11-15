"""HTTP-layer tests for the new public, webhook and admin routes.

The service-layer tests prove the business logic; these prove the *wiring* --
the part that is invisible to a unit test and is exactly where a security
control gets lost:

* **the admin audience gate (E1).** An anonymous caller and a *reader* token
  must both be refused on every ``/admin/*`` route, and only an admin token
  admitted. This is the red line the whole admin surface rests on, so it is
  tested against the real dependency stack over ASGI, not mocked.
* **public config leaks nothing.** ``/site/config`` is unauthenticated, so the
  assertion is negative: no SMTP password, no afdian token, no AI key, in any
  form, in the body.
* **the webhook acknowledges with the platform's envelope** (``{"ec":200}``),
  not ours, and a forged order mints no code.
* **buyer code retrieval is rate-limited** and returns an empty list -- not a
  404 -- for an unknown address, so it cannot enumerate buyers.

Database access is redirected onto the test transaction via a
``dependency_overrides`` entry for ``get_db``; tokens are minted with the real
``create_session_pair`` rather than hand-forged, so an audience change in the
JWT layer would break these tests rather than slip through.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.main import create_app
from app.models.enums import UserRole, UserStatus
from app.models.user import User
from app.services.auth import create_session_pair

_PREFIX = "/api/v1"


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """An ASGI client whose ``get_db`` yields the test transaction's session.

    Without the override the app would open its own session against the real
    database; with it, every request sees exactly the rows the test created and
    rolls back with the test.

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


async def _make_user(session: AsyncSession, *, role: UserRole, email: str) -> User:
    """Create a user of the given role, returned the way production returns one.

    The row is created, then re-fetched through ``get_user_by_email`` rather than
    handed back straight from ``session.add``. That re-fetch is not ceremony: it
    eager-loads the ``entitlement`` relationship, which is exactly what the real
    login path does before it calls ``create_session_pair``. A freshly flushed
    user has that relationship unloaded, and reading it later (``user_to_out``
    does) triggers a synchronous lazy load -- which raises ``MissingGreenlet``
    outside an async context. Mirroring production keeps the test honest and
    incidentally exercises the lookup helper.

    Args:
        session: the test session.
        role: ``user`` or ``admin``.
        email: unique address.

    Returns:
        User: the row, with ``entitlement`` loaded.
    """
    from app.services.auth import get_user_by_email

    session.add(User(email=email, role=role, status=UserStatus.ACTIVE))
    await session.flush()
    user = await get_user_by_email(session, email)
    assert user is not None
    return user


async def _admin_token(session: AsyncSession) -> str:
    """Mint a real admin-audience access token.

    Args:
        session: the test session.

    Returns:
        str: the access token.
    """
    admin = await _make_user(session, role=UserRole.ADMIN, email="admin-api@example.com")
    pair = await create_session_pair(
        session,
        user=admin,
        audience="kb-site-admin",
        request_ip="127.0.0.1",
    )
    return pair.access_token


async def _user_token(session: AsyncSession) -> str:
    """Mint a real *reader*-audience access token.

    Args:
        session: the test session.

    Returns:
        str: the access token. Deliberately a user token: the point is that it
        must NOT reach the admin routes.
    """
    reader = await _make_user(session, role=UserRole.USER, email="reader-api@example.com")
    pair = await create_session_pair(
        session,
        user=reader,
        audience="kb-site-user",
        request_ip="127.0.0.1",
    )
    return pair.access_token


def _auth(token: str) -> dict[str, str]:
    """Build an Authorization header.

    Args:
        token: bearer token.

    Returns:
        dict[str, str]: the header.
    """
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# E1: the admin audience gate
# ---------------------------------------------------------------------------


_ADMIN_ROUTES = [
    ("get", "/admin/config"),
    ("get", "/admin/afdian/orders"),
    ("post", "/admin/afdian/test-connection"),
]


@pytest.mark.parametrize(("method", "path"), _ADMIN_ROUTES)
async def test_admin_route_refuses_anonymous(
    client: AsyncClient, method: str, path: str
) -> None:
    """No token at all is a 401, never a 200 and never a 500."""
    response = await getattr(client, method)(f"{_PREFIX}{path}")
    assert response.status_code == 401, response.text


@pytest.mark.parametrize(("method", "path"), _ADMIN_ROUTES)
async def test_admin_route_refuses_a_reader_token(
    client: AsyncClient, session: AsyncSession, method: str, path: str
) -> None:
    """A valid *reader* token must not reach admin routes (E1).

    This is the isolation that matters: the token is well-formed and signed, so
    a route that checked only "is there a session" would let it through.
    """
    token = await _user_token(session)
    response = await getattr(client, method)(f"{_PREFIX}{path}", headers=_auth(token))
    assert response.status_code in (401, 403), response.text


@pytest.mark.parametrize(("method", "path"), _ADMIN_ROUTES)
async def test_admin_route_admits_an_admin_token(
    client: AsyncClient, session: AsyncSession, method: str, path: str
) -> None:
    """An admin token gets past the audience gate.

    Asserted as "not refused by auth" rather than as a list of expected success
    codes. What this test owns is the gate; whatever the handler does afterwards
    is that handler's business and is covered by its own tests. Enumerating
    business codes here is what made this test brittle: ``test-connection``
    answers 400 when the platform credentials are not configured, which is a
    correct and useful answer -- and it still proves the gate let an admin
    through, because a reader token on the same route gets 401/403 instead.
    """
    token = await _admin_token(session)
    response = await getattr(client, method)(f"{_PREFIX}{path}", headers=_auth(token))
    assert response.status_code not in (401, 403), response.text


# ---------------------------------------------------------------------------
# public site config
# ---------------------------------------------------------------------------


async def test_public_config_is_reachable_without_auth(client: AsyncClient) -> None:
    response = await client.get(f"{_PREFIX}/site/config")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0
    assert "notice_board" in body["data"]


async def test_public_config_never_leaks_a_secret(
    client: AsyncClient, session: AsyncSession
) -> None:
    """The strongest assertion here is negative: no credential in any form."""
    from app.services import config_service

    await config_service.set_many(
        session,
        {
            "site_name": "测试站",
            "smtp_password": "smtp-super-secret",
            "afdian_token": "afdian-token-secret",
            "afdian_webhook_secret": "webhook-secret-value",
            "ai_api_key": "sk-ai-secret-key",
        },
    )

    response = await client.get(f"{_PREFIX}/site/config")
    body_text = response.text

    for secret in (
        "smtp-super-secret",
        "afdian-token-secret",
        "webhook-secret-value",
        "sk-ai-secret-key",
    ):
        assert secret not in body_text
    # Nor even the key names of the secret-bearing groups.
    assert "smtp_password" not in body_text
    assert "ai_api_key" not in body_text


async def test_notice_board_sanitises_a_javascript_link(
    client: AsyncClient, session: AsyncSession
) -> None:
    """A stored javascript: URL must not reach the login page intact."""
    from app.services import config_service

    await config_service.set_config(
        session,
        "login_notice",
        {"enabled": True, "title": "t", "body": "b", "link_url": "javascript:alert(1)"},
    )
    response = await client.get(f"{_PREFIX}/site/notice")
    board = response.json()["data"]
    assert board["link_url"] == ""


# ---------------------------------------------------------------------------
# buyer code retrieval
# ---------------------------------------------------------------------------


async def test_my_codes_returns_empty_for_an_unknown_email(client: AsyncClient) -> None:
    """An unknown address gets an empty list and a 200 -- not a 404.

    A 404 would tell a prober "this address is not a buyer", turning the
    endpoint into an enumeration oracle.
    """
    response = await client.post(
        f"{_PREFIX}/site/my-codes", json={"email": "nobody@example.com"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["codes"] == []


async def test_my_codes_returns_the_buyers_own_code(
    client: AsyncClient, session: AsyncSession
) -> None:
    from app.services import afdian_service

    result = await afdian_service.intake_order(
        session,
        {
            "out_trade_no": "HTTP-ORDER-1",
            "status": 2,
            "total_amount": "5.00",
            "remark": "httpbuyer@example.com",
        },
    )
    assert result.code

    response = await client.post(
        f"{_PREFIX}/site/my-codes", json={"email": "httpbuyer@example.com"}
    )
    codes = response.json()["data"]["codes"]
    assert len(codes) == 1
    assert codes[0]["code"] == result.code


async def test_my_codes_rejects_a_malformed_email(client: AsyncClient) -> None:
    response = await client.post(f"{_PREFIX}/site/my-codes", json={"email": "not-an-email"})
    # This project flattens Pydantic request errors into the shared envelope as
    # 400 + VALIDATION_FAILED (40001), not FastAPI's default 422 -- asserted
    # against the real contract rather than the framework default.
    assert response.status_code == 400, response.text
    assert response.json()["code"] == 40001


# ---------------------------------------------------------------------------
# webhook
# ---------------------------------------------------------------------------


async def test_webhook_acks_with_the_platform_envelope(
    client: AsyncClient, session: AsyncSession
) -> None:
    """A wrong secret still gets {"ec":200} -- anything else loops redelivery."""
    from app.services import config_service

    await config_service.set_config(session, "afdian_webhook_secret", "whsec-correct-token")

    response = await client.post(
        f"{_PREFIX}/afdian/webhook/whsec-WRONG",
        json={"ec": 200, "em": "ok", "data": {"type": "order", "order": {"out_trade_no": "X"}}},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {"ec": 200, "em": ""}


async def test_webhook_with_correct_secret_but_no_verification_mints_nothing(
    client: AsyncClient, session: AsyncSession
) -> None:
    """Correct secret, but no platform credentials to verify with -> no code.

    Fails closed: without a client the handler cannot confirm the order, so it
    must not mint. ``trust_webhook`` is off by default.
    """
    from app.services import afdian_service, config_service

    await config_service.set_config(session, "afdian_webhook_secret", "whsec-token-abc")

    response = await client.post(
        f"{_PREFIX}/afdian/webhook/whsec-token-abc",
        json={
            "ec": 200,
            "em": "ok",
            "data": {
                "type": "order",
                "order": {
                    "out_trade_no": "FORGED-1",
                    "status": 2,
                    "total_amount": "5.00",
                    "remark": "forger@example.com",
                },
            },
        },
    )
    assert response.status_code == 200
    assert response.json() == {"ec": 200, "em": ""}

    # Nothing was stored: the forged order produced no code and no row.
    assert await afdian_service.list_orders(session) == []


async def test_webhook_trust_mode_mints_when_explicitly_enabled(
    client: AsyncClient, session: AsyncSession
) -> None:
    """The opt-in fast path: with trust on, the body is taken at face value."""
    from app.services import afdian_service, config_service

    await config_service.set_many(
        session,
        {"afdian_webhook_secret": "whsec-token-xyz", "afdian_trust_webhook": True},
    )

    response = await client.post(
        f"{_PREFIX}/afdian/webhook/whsec-token-xyz",
        json={
            "ec": 200,
            "em": "ok",
            "data": {
                "type": "order",
                "order": {
                    "out_trade_no": "TRUSTED-HTTP",
                    "status": 2,
                    "total_amount": "9.90",
                    "remark": "trusted@example.com",
                },
            },
        },
    )
    assert response.status_code == 200

    orders = await afdian_service.list_orders(session)
    assert len(orders) == 1
    assert orders[0]["out_trade_no"] == "TRUSTED-HTTP"
    assert orders[0]["status"] == "issued"


# ---------------------------------------------------------------------------
# admin config round trip
# ---------------------------------------------------------------------------


async def test_admin_config_round_trips_and_masks(
    client: AsyncClient, session: AsyncSession
) -> None:
    token = await _admin_token(session)

    put = await client.put(
        f"{_PREFIX}/admin/config",
        headers=_auth(token),
        json={
            "values": {
                "site_name": "管理员设置的名字",
                "afdian_token": "a-real-token",
            }
        },
    )
    assert put.status_code == 200, put.text

    get = await client.get(f"{_PREFIX}/admin/config", headers=_auth(token))
    items: list[dict[str, Any]] = get.json()["data"]["items"]
    by_key = {row["key"]: row for row in items}

    assert by_key["site_name"]["value"] == "管理员设置的名字"
    # The secret is masked, and flagged so the form disables reveal.
    assert by_key["afdian_token"]["value"] == "***set***"
    assert by_key["afdian_token"]["is_secret"] is True


async def test_admin_config_rejects_an_unknown_key(
    client: AsyncClient, session: AsyncSession
) -> None:
    token = await _admin_token(session)
    response = await client.put(
        f"{_PREFIX}/admin/config",
        headers=_auth(token),
        json={"values": {"definitely_not_a_key": "x"}},
    )
    assert response.status_code == 400, response.text
