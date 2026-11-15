"""Tests for encrypted activation-code storage and email self-service lookup.

The requirement is that a buyer sees *their* code at the top of the site by
entering the email they used on afdian. That forces a reversal of the usual
activation-code model: an offline-issued code is stored as a SHA-256 digest
only, precisely so a database leak cannot reveal unused codes -- but a digest
cannot be looked up by email and shown, because hashing is one-way.

So codes minted through the afdian channel are stored **encrypted** (Fernet,
key derived from SECRET_KEY) alongside their digest. That keeps the leak
property -- a stolen database yields ciphertext, not usable codes -- while
making the email lookup possible. Offline-issued codes are untouched: they
still store a digest only, because nothing ever needs to display them.

These tests pin the properties that matter:

* round-trip correctness, and that the wrong key cannot decrypt;
* ciphertext is non-deterministic (Fernet embeds a timestamp and random IV),
  so two identical codes do not produce identical columns;
* ``find_codes_by_email`` returns only ISSUED, unredeemed codes for that exact
  address -- never another buyer's, never a used one, never an unpaid order;
* the plaintext is never what gets stored.
"""

from __future__ import annotations

import pytest
from cryptography.fernet import InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import security
from app.services import afdian_service

# ---------------------------------------------------------------------------
# symmetric encryption primitive
# ---------------------------------------------------------------------------


def test_encrypt_decrypt_round_trips() -> None:
    key = security.derive_fernet_key("a-secret-key-of-sufficient-length-1234")
    blob = security.encrypt_secret("KB-ABCD-EFGH-JKMN-PQRS", key)
    assert security.decrypt_secret(blob, key) == "KB-ABCD-EFGH-JKMN-PQRS"


def test_ciphertext_is_not_the_plaintext() -> None:
    """The whole point: the stored column must not contain the code."""
    key = security.derive_fernet_key("a-secret-key-of-sufficient-length-1234")
    blob = security.encrypt_secret("KB-ABCD-EFGH-JKMN-PQRS", key)
    assert "KB-ABCD-EFGH-JKMN-PQRS" not in blob
    assert blob != "KB-ABCD-EFGH-JKMN-PQRS"


def test_ciphertext_is_non_deterministic() -> None:
    """Fernet embeds a timestamp + random IV, so equal inputs differ.

    This matters: a deterministic column would let an observer tell that two
    orders got the same code without decrypting anything.
    """
    key = security.derive_fernet_key("a-secret-key-of-sufficient-length-1234")
    a = security.encrypt_secret("SAME-CODE", key)
    b = security.encrypt_secret("SAME-CODE", key)
    assert a != b
    assert security.decrypt_secret(a, key) == security.decrypt_secret(b, key) == "SAME-CODE"


def test_wrong_key_cannot_decrypt() -> None:
    key = security.derive_fernet_key("a-secret-key-of-sufficient-length-1234")
    other = security.derive_fernet_key("a-different-secret-key-also-long-5678")
    blob = security.encrypt_secret("KB-ABCD-EFGH-JKMN-PQRS", key)
    with pytest.raises(InvalidToken):
        security.decrypt_secret(blob, other)


def test_tampered_ciphertext_cannot_decrypt() -> None:
    """Fernet is authenticated; flipping a byte must fail, not yield garbage."""
    key = security.derive_fernet_key("a-secret-key-of-sufficient-length-1234")
    blob = security.encrypt_secret("KB-ABCD-EFGH-JKMN-PQRS", key)
    tampered = ("A" if blob[10] != "A" else "B").join([blob[:10], blob[11:]])
    with pytest.raises(InvalidToken):
        security.decrypt_secret(tampered, key)


def test_derive_fernet_key_is_stable_for_a_secret() -> None:
    """The same SECRET_KEY must always derive the same Fernet key.

    Otherwise codes encrypted before a restart could not be decrypted after
    it -- every buyer's code would silently become unreadable.
    """
    a = security.derive_fernet_key("a-secret-key-of-sufficient-length-1234")
    b = security.derive_fernet_key("a-secret-key-of-sufficient-length-1234")
    assert a == b


def test_derive_fernet_key_differs_for_different_secrets() -> None:
    a = security.derive_fernet_key("a-secret-key-of-sufficient-length-1234")
    b = security.derive_fernet_key("another-secret-key-of-length-567890ab")
    assert a != b


# ---------------------------------------------------------------------------
# email lookup over stored orders
# ---------------------------------------------------------------------------


def _order(out_trade_no: str, remark: str, **over: object) -> dict:
    base: dict = {
        "out_trade_no": out_trade_no,
        "user_id": "platform-user-1",
        "user_private_id": "private-1",
        "plan_id": "plan-1",
        "month": 1,
        "total_amount": "5.00",
        "show_amount": "5.00",
        "status": 2,
        "remark": remark,
        "product_type": 0,
        "sku_detail": [],
    }
    base.update(over)
    return base


@pytest.mark.asyncio
async def test_intake_stores_an_encrypted_code_not_plaintext(session: AsyncSession) -> None:
    result = await afdian_service.intake_order(session, _order("ORD-1", "buyer@example.com"))
    assert result.code

    row = await afdian_service.get_order(session, result.order_id)
    # The projection never exposes plaintext...
    assert row["code_plaintext"] is None
    # ...and the stored column is ciphertext that decrypts back to the code.
    from sqlalchemy import select

    from app.core.config import get_settings
    from app.models.afdian import AfdianOrder

    stored = (
        await session.execute(select(AfdianOrder).where(AfdianOrder.id == result.order_id))
    ).scalar_one()
    assert stored.code_encrypted is not None
    assert result.code not in stored.code_encrypted
    key = security.derive_fernet_key(get_settings().secret_key)
    assert security.decrypt_secret(stored.code_encrypted, key) == result.code


@pytest.mark.asyncio
async def test_find_codes_by_email_returns_the_issued_code(session: AsyncSession) -> None:
    result = await afdian_service.intake_order(session, _order("ORD-2", "buyer@example.com"))

    codes = await afdian_service.find_codes_by_email(session, "buyer@example.com")

    assert len(codes) == 1
    assert codes[0]["code"] == result.code
    assert codes[0]["out_trade_no"] == "ORD-2"


@pytest.mark.asyncio
async def test_find_codes_by_email_is_case_insensitive(session: AsyncSession) -> None:
    await afdian_service.intake_order(session, _order("ORD-3", "Buyer@Example.COM"))
    codes = await afdian_service.find_codes_by_email(session, "buyer@example.com")
    assert len(codes) == 1


@pytest.mark.asyncio
async def test_find_codes_by_email_does_not_leak_another_buyer(session: AsyncSession) -> None:
    await afdian_service.intake_order(session, _order("ORD-4", "alice@example.com"))
    codes = await afdian_service.find_codes_by_email(session, "bob@example.com")
    assert codes == []


@pytest.mark.asyncio
async def test_find_codes_by_email_skips_unpaid_orders(session: AsyncSession) -> None:
    await afdian_service.intake_order(session, _order("ORD-5", "buyer@example.com", status=1))
    codes = await afdian_service.find_codes_by_email(session, "buyer@example.com")
    assert codes == []


@pytest.mark.asyncio
async def test_find_codes_by_email_skips_pending_email_orders(session: AsyncSession) -> None:
    """A paid order with no parsed address has no code yet, so nothing to show."""
    await afdian_service.intake_order(session, _order("ORD-6", "没写邮箱"))
    # Even if we later learn the address by hand, until then nothing shows.
    codes = await afdian_service.find_codes_by_email(session, "buyer@example.com")
    assert codes == []


@pytest.mark.asyncio
async def test_find_codes_by_email_hides_a_redeemed_code(session: AsyncSession) -> None:
    """Once a code has been used to register, it must stop being displayed.

    Otherwise the buyer could keep re-reading a consumed code, and the "copy
    your code" surface would show something that no longer works.
    """
    from sqlalchemy import select

    from app.models.afdian import AfdianOrder
    from app.models.enums import AfdianOrderStatus

    result = await afdian_service.intake_order(session, _order("ORD-7", "buyer@example.com"))
    assert await afdian_service.find_codes_by_email(session, "buyer@example.com")

    # Simulate redemption.
    row = (
        await session.execute(select(AfdianOrder).where(AfdianOrder.id == result.order_id))
    ).scalar_one()
    row.status = AfdianOrderStatus.REDEEMED
    await session.flush()

    assert await afdian_service.find_codes_by_email(session, "buyer@example.com") == []


@pytest.mark.asyncio
async def test_find_codes_by_email_returns_multiple_orders_for_one_buyer(
    session: AsyncSession,
) -> None:
    """A repeat buyer with two live codes sees both."""
    await afdian_service.intake_order(session, _order("ORD-8", "buyer@example.com"))
    await afdian_service.intake_order(session, _order("ORD-9", "buyer@example.com"))
    codes = await afdian_service.find_codes_by_email(session, "buyer@example.com")
    assert len(codes) == 2
    assert len({c["code"] for c in codes}) == 2


@pytest.mark.asyncio
async def test_find_codes_by_email_rejects_a_malformed_address(session: AsyncSession) -> None:
    from app.core.errors import BadRequest

    with pytest.raises(BadRequest):
        await afdian_service.find_codes_by_email(session, "not-an-email")


# ---------------------------------------------------------------------------
# manual orders (offline payment) share the same retrieval path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_manual_order_mints_a_code(session: AsyncSession) -> None:
    result = await afdian_service.create_manual_order(
        session, out_trade_no="MANUAL-001", email="offline@example.com", total_amount="99.00"
    )
    assert result.status == "manual"
    assert result.code and result.code.startswith("KB-")


@pytest.mark.asyncio
async def test_manual_order_code_is_retrievable_by_email(session: AsyncSession) -> None:
    """A hand-entered sale must show up in the buyer's lookup exactly like a
    platform order -- there is one kind of code, not two."""
    result = await afdian_service.create_manual_order(
        session, out_trade_no="MANUAL-002", email="offline@example.com"
    )
    codes = await afdian_service.find_codes_by_email(session, "offline@example.com")
    assert [c["code"] for c in codes] == [result.code]


@pytest.mark.asyncio
async def test_manual_order_rejects_a_duplicate_reference(session: AsyncSession) -> None:
    from app.core.errors import Conflict

    await afdian_service.create_manual_order(
        session, out_trade_no="MANUAL-003", email="a@example.com"
    )
    with pytest.raises(Conflict):
        await afdian_service.create_manual_order(
            session, out_trade_no="MANUAL-003", email="b@example.com"
        )


@pytest.mark.asyncio
async def test_manual_order_rejects_a_malformed_email(session: AsyncSession) -> None:
    from app.core.errors import BadRequest

    with pytest.raises(BadRequest):
        await afdian_service.create_manual_order(
            session, out_trade_no="MANUAL-004", email="not-an-email"
        )


@pytest.mark.asyncio
async def test_manual_order_code_is_redeemable(session: AsyncSession) -> None:
    """End-to-end: an offline-sold code works in the A2 registration path."""
    from app.models.enums import LicenseStatus, UserRole, UserStatus
    from app.models.user import User
    from app.services.auth import redeem_activation_code

    result = await afdian_service.create_manual_order(
        session, out_trade_no="MANUAL-005", email="offline5@example.com"
    )
    user = User(email="offline5@example.com", role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()

    licence = await redeem_activation_code(
        session, raw_code=result.code, user=user, request_ip="127.0.0.1"
    )
    assert licence.status == LicenseStatus.ACTIVE
