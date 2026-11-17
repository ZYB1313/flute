"""Tests for the afdian (爱发电) integration.

Contract facts these tests encode come from the official developer guide
(guide.afdian.com/creator/developer), and one of them shapes the whole design:

**The order object carries no buyer email.** It has ``out_trade_no``,
``user_id``, ``user_private_id``, ``remark`` (the buyer's order note),
``total_amount``, ``status``. So the buyer's address must arrive through the
``remark`` field -- the buyer types it into the order note when purchasing.
That is a real constraint, not an implementation shortcut, which is why
"no email found in the remark" is a first-class outcome (the order parks as
``pending_email`` for an admin to bind by hand) rather than an exception.

Other invariants pinned here:

* the signature string is exactly ``md5(token + "params"+p + "ts"+t +
  "user_id"+u)``, verified against the guide's worked example;
* ``status == 2`` is the only paid state;
* a repeated webhook for one order must not mint a second code (the guide
  explicitly warns that delivery may repeat and asks for idempotency).
"""

from __future__ import annotations

import hashlib

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, Conflict, ErrorCode, NotFound, Unauthorized
from app.services import afdian_service

# ---------------------------------------------------------------------------
# signature
# ---------------------------------------------------------------------------


def test_signature_matches_the_official_worked_example() -> None:
    """The guide publishes an input/output pair; reproducing it proves the
    concatenation order, which is the one thing that cannot be guessed."""
    sign = afdian_service.build_sign(
        token="123",
        params='{"a":333}',
        ts="1624339905",
        user_id="abc",
    )
    expected = hashlib.md5(  # noqa: S324 - the platform specifies MD5 here
        b'123params{"a":333}ts1624339905user_idabc'
    ).hexdigest()

    assert sign == expected == "a4acc28b81598b7e5d84ebdc3e91710c"


def test_signature_is_lowercase_hex_of_32_chars() -> None:
    sign = afdian_service.build_sign(token="t", params="{}", ts="1", user_id="u")
    assert len(sign) == 32
    assert sign == sign.lower()


def test_payload_omits_the_token_and_carries_params_as_a_string() -> None:
    """``token`` participates in the signature but is never transmitted, and
    ``params`` must be a JSON *string*, not a nested object."""
    payload = afdian_service.build_payload(
        token="secret-token",
        user_id="abc",
        params={"page": 1},
        ts=1624339905,
    )

    assert set(payload) == {"user_id", "params", "ts", "sign"}
    assert "secret-token" not in str(payload)
    assert isinstance(payload["params"], str)
    assert payload["params"] == '{"page":1}'
    assert payload["ts"] == 1624339905


# ---------------------------------------------------------------------------
# email extraction from a whole order object
# ---------------------------------------------------------------------------
#
# The platform's public docs do NOT name the field that carries a creator's
# "自定义收集信息" (custom collected info), so extraction cannot rely on one
# hard-coded key. `extract_buyer_email` therefore probes several places in
# priority order and the field name is admin-configurable. These tests pin
# each probe path so a future field rename degrades to the next path instead
# of silently returning None.


def test_extract_email_from_free_text() -> None:
    """The lowest-level primitive: pull an address out of arbitrary text."""
    assert afdian_service.extract_email("邮箱：buyer@example.com 谢谢") == "buyer@example.com"
    assert afdian_service.extract_email("没有邮箱") is None


@pytest.mark.parametrize(
    ("remark", "expected"),
    [
        ("buyer@example.com", "buyer@example.com"),
        ("邮箱：buyer@example.com", "buyer@example.com"),
        ("请发到 buyer@example.com 谢谢", "buyer@example.com"),
        ("EMAIL = Buyer@Example.COM", "buyer@example.com"),
        ("  buyer@example.com  ", "buyer@example.com"),
        ("账号buyer@example.com,备注无", "buyer@example.com"),
    ],
)
def test_extract_email_finds_the_address_in_a_free_text_remark(
    remark: str, expected: str
) -> None:
    assert afdian_service.extract_email(remark) == expected


@pytest.mark.parametrize(
    "remark",
    ["", "没有邮箱", "buyer@", "@example.com", "buyer@@example.com", "请给我激活码"],
)
def test_extract_email_returns_none_when_there_is_no_usable_address(remark: str) -> None:
    assert afdian_service.extract_email(remark) is None


def test_buyer_email_from_a_named_custom_field() -> None:
    """The primary path once the admin has told us the field name."""
    order = {
        "remark": "",
        "custom_order_info": {"邮箱": "form@example.com", "备注": "无"},
    }
    assert (
        afdian_service.extract_buyer_email(order, email_field="邮箱") == "form@example.com"
    )


def test_buyer_email_from_custom_field_without_an_explicit_name() -> None:
    """A structured custom-info block is scanned even when unnamed."""
    order = {"remark": "", "custom_order_info": {"contact": "form@example.com"}}
    assert afdian_service.extract_buyer_email(order) == "form@example.com"


def test_buyer_email_from_a_list_shaped_custom_field() -> None:
    """Some plans return collected info as a list of {name, value} pairs."""
    order = {
        "remark": "",
        "custom_order_info": [
            {"name": "收货人", "value": "张三"},
            {"name": "邮箱", "value": "list@example.com"},
        ],
    }
    assert afdian_service.extract_buyer_email(order, email_field="邮箱") == "list@example.com"


def test_buyer_email_falls_back_to_remark_when_no_custom_field() -> None:
    order = {"remark": "备注里写 remark@example.com", "custom_order_info": {}}
    assert afdian_service.extract_buyer_email(order) == "remark@example.com"


def test_custom_field_wins_over_remark() -> None:
    """A structured form answer is more reliable than free text."""
    order = {
        "remark": "wrong@example.com",
        "custom_order_info": {"邮箱": "right@example.com"},
    }
    assert afdian_service.extract_buyer_email(order, email_field="邮箱") == "right@example.com"


def test_buyer_email_last_resort_scans_the_whole_payload() -> None:
    """An address buried in an unexpected field is still recoverable."""
    order = {"remark": "", "some_future_field": {"nested": "deep@example.com"}}
    assert afdian_service.extract_buyer_email(order) == "deep@example.com"


def test_extract_buyer_email_returns_none_when_nothing_resembles_an_address() -> None:
    order = {"remark": "帮我开个码", "custom_order_info": {"备注": "尽快"}}
    assert afdian_service.extract_buyer_email(order) is None


# ---------------------------------------------------------------------------
# order status
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [0, 1, 3, 9])
def test_only_status_two_counts_as_paid(status: int) -> None:
    assert afdian_service.is_paid(status) is False


def test_status_two_is_paid() -> None:
    assert afdian_service.is_paid(2) is True


# ---------------------------------------------------------------------------
# order intake (webhook + manual query share this path)
# ---------------------------------------------------------------------------


def _order(out_trade_no: str = "202106232138371083454010626", **over: object) -> dict:
    """A realistic order payload, with fields overridable per test."""
    base: dict = {
        "out_trade_no": out_trade_no,
        "user_id": "adf397fe8374811eaacee52540025c377",
        "user_private_id": "private-id-1",
        "plan_id": "a45353328af911eb973052540025c377",
        "month": 1,
        "total_amount": "5.00",
        "show_amount": "5.00",
        "status": 2,
        "remark": "buyer@example.com",
        "redeem_id": "",
        "product_type": 0,
        "discount": "0.00",
        "sku_detail": [],
    }
    base.update(over)
    return base


@pytest.mark.asyncio
async def test_paid_order_with_email_mints_a_code(session: AsyncSession) -> None:
    result = await afdian_service.intake_order(session, _order())

    assert result.status == "issued"
    assert result.email == "buyer@example.com"
    # The plaintext exists exactly once, here, for display to the buyer.
    assert result.code and result.code.startswith("KB-")


@pytest.mark.asyncio
async def test_minted_code_is_stored_as_a_digest_only(session: AsyncSession) -> None:
    result = await afdian_service.intake_order(session, _order())

    row = await afdian_service.get_order(session, result.order_id)
    assert row["code_plaintext"] is None
    assert row["code_prefix"]
    # The prefix identifies a code from a screenshot without being usable.
    assert result.code.startswith(row["code_prefix"])


@pytest.mark.asyncio
async def test_paid_order_without_email_parks_for_manual_binding(
    session: AsyncSession,
) -> None:
    result = await afdian_service.intake_order(session, _order(remark="帮我开个码"))

    assert result.status == "pending_email"
    assert result.email is None
    assert result.code is None


@pytest.mark.asyncio
async def test_unpaid_order_is_recorded_but_mints_nothing(session: AsyncSession) -> None:
    result = await afdian_service.intake_order(session, _order(status=1))

    assert result.status == "unpaid"
    assert result.code is None


@pytest.mark.asyncio
async def test_replayed_webhook_does_not_mint_a_second_code(session: AsyncSession) -> None:
    """The guide warns delivery may repeat; a second code per order would let
    one payment unlock two accounts."""
    first = await afdian_service.intake_order(session, _order())
    second = await afdian_service.intake_order(session, _order())

    assert second.status == "duplicate"
    assert second.code is None
    assert second.order_id == first.order_id

    orders = await afdian_service.list_orders(session)
    assert len([o for o in orders if o["out_trade_no"] == first.out_trade_no]) == 1


@pytest.mark.asyncio
async def test_a_parked_order_can_be_bound_to_an_email_later(session: AsyncSession) -> None:
    parked = await afdian_service.intake_order(session, _order(remark="没写邮箱"))
    assert parked.status == "pending_email"

    bound = await afdian_service.bind_email(
        session, order_id=parked.order_id, email="late@example.com"
    )

    assert bound.status == "issued"
    assert bound.email == "late@example.com"
    assert bound.code


@pytest.mark.asyncio
async def test_binding_an_email_twice_does_not_mint_two_codes(session: AsyncSession) -> None:
    parked = await afdian_service.intake_order(session, _order(remark="没写邮箱"))
    await afdian_service.bind_email(session, order_id=parked.order_id, email="late@example.com")

    with pytest.raises(Conflict):
        await afdian_service.bind_email(
            session, order_id=parked.order_id, email="other@example.com"
        )


@pytest.mark.asyncio
async def test_binding_rejects_a_malformed_email(session: AsyncSession) -> None:
    parked = await afdian_service.intake_order(session, _order(remark="没写邮箱"))
    with pytest.raises(BadRequest):
        await afdian_service.bind_email(session, order_id=parked.order_id, email="not-an-email")


@pytest.mark.asyncio
async def test_binding_an_unknown_order_raises(session: AsyncSession) -> None:
    with pytest.raises(NotFound):
        await afdian_service.bind_email(session, order_id="no-such-order", email="a@b.com")


@pytest.mark.asyncio
async def test_two_different_orders_get_two_different_codes(session: AsyncSession) -> None:
    a = await afdian_service.intake_order(session, _order(out_trade_no="ORDER-A"))
    b = await afdian_service.intake_order(session, _order(out_trade_no="ORDER-B"))

    assert a.code != b.code


@pytest.mark.asyncio
async def test_codes_are_generated_from_a_configurable_length(session: AsyncSession) -> None:
    """The requirement says "一定位数的激活码" -- the digit count is operator-set."""
    result = await afdian_service.intake_order(session, _order(), code_length=20)
    # KB- prefix plus 20 random characters, grouped in fours.
    digits = result.code.replace("KB-", "").replace("-", "")
    assert len(digits) == 20


@pytest.mark.asyncio
async def test_the_minted_code_is_redeemable_through_the_existing_activation_path(
    session: AsyncSession,
) -> None:
    """End-to-end tie-in: an afdian code must work in the A2 registration flow.

    This is the assertion that matters most -- a code that stores fine but
    cannot be redeemed would pass every other test and still ship broken.

    It drives ``redeem_activation_code`` directly rather than
    ``register_user``: the latter also validates an email verification code,
    which would couple this test to the mail subsystem. Redeeming is the half
    that must interoperate -- it looks the code up by digest exactly as an
    offline-issued code is looked up, so an afdian code that were hashed
    differently would fail right here.
    """
    from app.models.enums import LicenseStatus, UserRole, UserStatus
    from app.models.user import User
    from app.services.auth import redeem_activation_code

    result = await afdian_service.intake_order(session, _order(remark="redeem@example.com"))
    assert result.code

    user = User(
        email="redeem@example.com",
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    await session.flush()

    licence = await redeem_activation_code(
        session, raw_code=result.code, user=user, request_ip="127.0.0.1"
    )

    assert licence.status == LicenseStatus.ACTIVE
    assert licence.user_id == user.id

    # The code is now consumed: a second account cannot reuse it (A2). The
    # expected error is the "already used" branch, not merely "some error" --
    # asserting the type is what distinguishes seat exhaustion from a bug.
    other = User(email="second@example.com", role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(other)
    await session.flush()
    with pytest.raises(Unauthorized) as exc_info:
        await redeem_activation_code(
            session, raw_code=result.code, user=other, request_ip="127.0.0.1"
        )
    assert exc_info.value.code == ErrorCode.ACTIVATION_CODE_USED


@pytest.mark.asyncio
async def test_redeeming_marks_the_order_redeemed_and_hides_the_code(
    session: AsyncSession,
) -> None:
    """注册兑换成功后，该邮箱的激活码必须从查码接口消失（站主要求）。

    会让这条测试失败的生产改动：redeem_activation_code 不回填
    afdian_orders.redeemed_at/status —— 那样浮窗会永远显示一个已用过的码，
    违反「注册登录成功进入网站后永不再显示」。
    """
    from sqlalchemy import select

    from app.models.afdian import AfdianOrder, AfdianOrderStatus
    from app.models.enums import UserRole, UserStatus
    from app.models.user import User
    from app.services.auth import redeem_activation_code

    result = await afdian_service.intake_order(session, _order(remark="hide@example.com"))
    assert result.code

    # 兑换前：查码接口能查到（浮窗据此显示）。
    before = await afdian_service.find_codes_by_email(session, "hide@example.com")
    assert len(before) == 1

    user = User(email="hide@example.com", role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    await redeem_activation_code(session, raw_code=result.code, user=user, request_ip="127.0.0.1")

    order = await session.scalar(
        select(AfdianOrder).where(AfdianOrder.out_trade_no == result.out_trade_no)
    )
    assert order is not None
    assert order.status == AfdianOrderStatus.REDEEMED
    assert order.redeemed_at is not None

    # 兑换后：查码接口不再返回（浮窗据此永不再显）。
    after = await afdian_service.find_codes_by_email(session, "hide@example.com")
    assert after == []
