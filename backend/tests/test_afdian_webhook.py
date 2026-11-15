"""Tests for afdian webhook handling.

The platform does NOT sign its webhook bodies -- the developer guide documents
the payload and the required ``{"ec":200}`` acknowledgement, and nothing else.
So a webhook URL is a public endpoint that anyone can POST a fake "paid" order
to. Two controls follow from that, and these tests pin both:

1. **A path secret.** The operator pastes a URL containing a long random token
   into the afdian dashboard; a request without it is rejected before any
   database work. Comparison is constant-time, and an *unconfigured* secret
   fails closed -- a webhook with no secret is worse than no webhook.

2. **Re-verification against the platform.** By default the webhook is treated
   as a *hint*, not as proof: we call the signed ``query-order`` API and use the
   platform's answer. ``afdian_trust_webhook`` exists for operators who want the
   faster path, and it defaults to off.

Control 2 is the one that actually stops a forged order, because it means the
data that mints a code came from a response authenticated with the operator's
API token -- not from the request body.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import afdian_service

_SECRET = "whsec-a-very-long-random-token-1234567890"


def _webhook_body(out_trade_no: str = "202106232138371083454010626", **over: Any) -> dict:
    """A webhook payload in the platform's documented envelope.

    Args:
        out_trade_no: order number.
        **over: fields to override on the inner order object.

    Returns:
        dict: the full ``{ec, em, data}`` body.
    """
    order: dict[str, Any] = {
        "out_trade_no": out_trade_no,
        "user_id": "adf397fe",
        "user_private_id": "private-1",
        "plan_id": "plan-1",
        "month": 1,
        "total_amount": "5.00",
        "show_amount": "5.00",
        "status": 2,
        "remark": "buyer@example.com",
        "product_type": 0,
        "sku_detail": [],
    }
    order.update(over)
    return {"ec": 200, "em": "ok", "data": {"type": "order", "order": order}}


class _StubClient:
    """Stands in for AfdianClient, recording what was asked of the platform."""

    def __init__(self, order: dict | None = None, *, calls: int = 0) -> None:
        self.order = order
        self.queried: list[str] = []
        self.call_count = calls

    async def query_order(self, out_trade_no: str) -> dict | None:
        self.queried.append(out_trade_no)
        return self.order


# ---------------------------------------------------------------------------
# path secret
# ---------------------------------------------------------------------------


def test_token_check_accepts_the_configured_secret() -> None:
    assert afdian_service.verify_webhook_token(_SECRET, _SECRET) is True


def test_token_check_rejects_a_wrong_secret() -> None:
    assert afdian_service.verify_webhook_token("whsec-wrong", _SECRET) is False


def test_token_check_fails_closed_when_no_secret_is_configured() -> None:
    """An empty configured secret must reject everything.

    The alternative -- accepting all requests when unconfigured -- would mean a
    site that never set the secret has an open code-minting endpoint.
    """
    assert afdian_service.verify_webhook_token("", "") is False
    assert afdian_service.verify_webhook_token("anything", "") is False


def test_token_check_rejects_an_empty_provided_secret() -> None:
    assert afdian_service.verify_webhook_token("", _SECRET) is False


# ---------------------------------------------------------------------------
# payload extraction
# ---------------------------------------------------------------------------


def test_order_is_extracted_from_the_documented_envelope() -> None:
    order = afdian_service.extract_webhook_order(_webhook_body())
    assert order is not None
    assert order["out_trade_no"] == "202106232138371083454010626"


def test_extraction_rejects_a_non_order_payload() -> None:
    assert afdian_service.extract_webhook_order({"ec": 200, "data": {"type": "ping"}}) is None


def test_extraction_rejects_a_malformed_envelope() -> None:
    assert afdian_service.extract_webhook_order({}) is None
    assert afdian_service.extract_webhook_order({"data": {}}) is None
    assert afdian_service.extract_webhook_order({"data": {"order": "not-a-dict"}}) is None


# ---------------------------------------------------------------------------
# handling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_wrong_secret_is_rejected_without_touching_the_database(
    session: AsyncSession,
) -> None:
    outcome = await afdian_service.handle_webhook(
        session,
        payload=_webhook_body(),
        provided_token="whsec-wrong",
        expected_token=_SECRET,
        client=_StubClient(),
    )
    assert outcome.accepted is False
    assert outcome.reason == "invalid_token"
    assert outcome.result is None


@pytest.mark.asyncio
async def test_a_forged_order_is_rejected_when_the_platform_denies_it(
    session: AsyncSession,
) -> None:
    """The core control: the body says paid, the platform says no such order."""
    stub = _StubClient(order=None)
    outcome = await afdian_service.handle_webhook(
        session,
        payload=_webhook_body(out_trade_no="FAKE-ORDER"),
        provided_token=_SECRET,
        expected_token=_SECRET,
        client=stub,
    )

    assert outcome.accepted is False
    assert outcome.reason == "unverified"
    assert stub.queried == ["FAKE-ORDER"]
    # Nothing was stored, so no code exists for the forged order.
    assert await afdian_service.list_orders(session) == []


@pytest.mark.asyncio
async def test_a_forged_unpaid_order_is_rejected(session: AsyncSession) -> None:
    """The platform knows the order but reports it unpaid."""
    stub = _StubClient(order={"out_trade_no": "REAL-UNPAID", "status": 1, "remark": "x@y.com"})
    outcome = await afdian_service.handle_webhook(
        session,
        payload=_webhook_body(out_trade_no="REAL-UNPAID", status=2),
        provided_token=_SECRET,
        expected_token=_SECRET,
        client=stub,
    )

    assert outcome.accepted is False
    assert outcome.reason == "unverified"
    assert outcome.result is None or outcome.result.code is None


@pytest.mark.asyncio
async def test_a_verified_order_mints_a_code(session: AsyncSession) -> None:
    platform_order = {
        "out_trade_no": "VERIFIED-1",
        "user_id": "platform-user",
        "status": 2,
        "total_amount": "9.90",
        "show_amount": "9.90",
        "remark": "verified@example.com",
        "product_type": 0,
    }
    stub = _StubClient(order=platform_order)

    outcome = await afdian_service.handle_webhook(
        session,
        payload=_webhook_body(out_trade_no="VERIFIED-1", remark="attacker@evil.com"),
        provided_token=_SECRET,
        expected_token=_SECRET,
        client=stub,
    )

    assert outcome.accepted is True
    assert outcome.result is not None
    assert outcome.result.code
    # The PLATFORM's email wins, not the webhook body's. This is what stops an
    # attacker who knows a real order number from redirecting its code to
    # their own address.
    assert outcome.result.email == "verified@example.com"


@pytest.mark.asyncio
async def test_the_platform_payload_is_what_gets_stored(session: AsyncSession) -> None:
    """Amounts and remark come from the platform, so the books are accurate."""
    platform_order = {
        "out_trade_no": "VERIFIED-2",
        "status": 2,
        "total_amount": "88.00",
        "show_amount": "99.00",
        "remark": "books@example.com",
        "plan_id": "plan-real",
    }
    outcome = await afdian_service.handle_webhook(
        session,
        payload=_webhook_body(
            out_trade_no="VERIFIED-2", total_amount="1.00", remark="books@example.com"
        ),
        provided_token=_SECRET,
        expected_token=_SECRET,
        client=_StubClient(order=platform_order),
    )

    assert outcome.accepted is True
    stored = await afdian_service.get_order(session, outcome.result.order_id)
    assert stored["total_amount"] == "88.00"
    assert stored["show_amount"] == "99.00"
    assert stored["plan_id"] == "plan-real"


@pytest.mark.asyncio
async def test_a_replayed_webhook_is_idempotent(session: AsyncSession) -> None:
    platform_order = {
        "out_trade_no": "REPLAY-1",
        "status": 2,
        "remark": "replay@example.com",
    }
    stub = _StubClient(order=platform_order)

    first = await afdian_service.handle_webhook(
        session,
        payload=_webhook_body(out_trade_no="REPLAY-1"),
        provided_token=_SECRET,
        expected_token=_SECRET,
        client=stub,
    )
    second = await afdian_service.handle_webhook(
        session,
        payload=_webhook_body(out_trade_no="REPLAY-1"),
        provided_token=_SECRET,
        expected_token=_SECRET,
        client=stub,
    )

    assert first.accepted is True and first.result.code
    assert second.accepted is True
    # A replay must not produce a second code.
    assert second.result.code is None
    assert second.result.status == "duplicate"

    orders = await afdian_service.list_orders(session)
    assert len(orders) == 1


@pytest.mark.asyncio
async def test_trust_webhook_skips_platform_verification(session: AsyncSession) -> None:
    """The opt-in fast path: the body is taken at face value."""
    stub = _StubClient(order=None)  # would reject if consulted

    outcome = await afdian_service.handle_webhook(
        session,
        payload=_webhook_body(out_trade_no="TRUSTED-1"),
        provided_token=_SECRET,
        expected_token=_SECRET,
        client=stub,
        trust_webhook=True,
    )

    assert outcome.accepted is True
    assert outcome.result.code
    # The platform was never asked.
    assert stub.queried == []


@pytest.mark.asyncio
async def test_an_unpaid_webhook_body_is_recorded_without_a_code(session: AsyncSession) -> None:
    """A non-paid notification is stored for visibility but mints nothing."""
    outcome = await afdian_service.handle_webhook(
        session,
        payload=_webhook_body(out_trade_no="PENDING-1", status=1),
        provided_token=_SECRET,
        expected_token=_SECRET,
        client=_StubClient(order={"out_trade_no": "PENDING-1", "status": 1, "remark": "p@e.com"}),
        trust_webhook=True,
    )

    assert outcome.accepted is True
    assert outcome.result.code is None
    assert outcome.result.status == "unpaid"


@pytest.mark.asyncio
async def test_a_payload_without_an_order_is_rejected(session: AsyncSession) -> None:
    outcome = await afdian_service.handle_webhook(
        session,
        payload={"ec": 200, "em": "ok", "data": {"type": "ping"}},
        provided_token=_SECRET,
        expected_token=_SECRET,
        client=_StubClient(),
    )
    assert outcome.accepted is False
    assert outcome.reason == "malformed_payload"


@pytest.mark.asyncio
async def test_verification_failure_is_reported_not_swallowed(session: AsyncSession) -> None:
    """If the platform cannot be reached, say so rather than minting blindly.

    Failing closed here is deliberate: the alternative (treating an unreachable
    platform as "probably fine") would let an attacker mint codes by timing a
    request for when the upstream is down.
    """

    class _FailingClient:
        async def query_order(self, out_trade_no: str) -> dict | None:
            from app.services.afdian_client import AfdianClientError

            raise AfdianClientError("无法连接爱发电平台")

    outcome = await afdian_service.handle_webhook(
        session,
        payload=_webhook_body(out_trade_no="UNREACHABLE-1"),
        provided_token=_SECRET,
        expected_token=_SECRET,
        client=_FailingClient(),
    )

    assert outcome.accepted is False
    assert outcome.reason == "verification_failed"
    assert await afdian_service.list_orders(session) == []
