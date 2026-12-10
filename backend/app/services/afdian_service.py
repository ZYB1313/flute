"""Afdian (爱发电) sales-channel integration.

v1.2.4 起可由后台启用（``afdian_enabled`` + ``afdian_entry_visible``，默认关闭，
可在「爱发电订单」页一键开启），与虎皮椒渠道并行。本模块的路由与服务**始终
可用**，否则历史订单的回调与查询会掉单。开放售卖只需在后台打开两个开关并配齐
user_id / token / 主页地址，无需改动代码。另一售卖渠道见
:mod:`app.services.payment_service` 与 :mod:`app.services.hupijiao_service`。

Turns a paid afdian order into a redeemable activation code, which is the one
sales flow this site supports: the operator sells codes on afdian, the
platform reports the order (webhook or a manual query), and we mint a code and
show it to the buyer.

Two facts from the official developer guide shape this module:

1. **The signature is MD5 over a specific concatenation.** The guide publishes
   a worked example -- ``md5('123params{"a":333}ts1624339905user_idabc')``
   equals ``a4acc28b81598b7e5d84ebdc3e91710c`` -- and :func:`build_sign`
   reproduces it exactly. MD5 here is the platform's protocol requirement, not
   a security choice we made; it authenticates a request to afdian, and the
   secret ``token`` never travels on the wire.

2. **The order object carries no dedicated buyer-email field.** It has
   ``remark`` (the buyer's free-text order note) and, for creators who enable
   "自定义收集信息", a structured block whose field name the public docs do not
   pin down. So :func:`extract_buyer_email` probes several places in priority
   order and the field name is admin-configurable. When nothing parses, the
   order parks as ``pending_email`` for manual binding -- a first-class
   outcome, not an exception.

Idempotency is structural, not best-effort: ``out_trade_no`` is a unique
column, so a replayed webhook cannot mint a second code. The guide explicitly
warns that delivery may repeat.

Money is handled as ``Decimal`` end to end. The platform sends amounts as
strings like ``"5.00"``; parsing them to ``float`` would accumulate drift across
a day of orders and make the revenue total disagree with the platform's own.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import BadRequest, Conflict, ErrorCode, NotFound
from app.core.security import (
    decrypt_secret,
    derive_fernet_key,
    encrypt_secret,
    generate_activation_code,
    hash_activation_code,
)
from app.models.activation import ActivationCode
from app.models.afdian import AfdianOrder
from app.models.enums import AfdianOrderStatus, AuditAction, CodeKind
from app.services import config_service
from app.services.audit import write_audit

__all__ = [
    "IntakeResult",
    "OrderQuerier",
    "WebhookOutcome",
    "bind_email",
    "build_payload",
    "build_sign",
    "count_orders",
    "create_manual_order",
    "extract_buyer_email",
    "extract_email",
    "extract_webhook_order",
    "find_codes_by_email",
    "get_order",
    "handle_webhook",
    "intake_order",
    "is_paid",
    "list_orders",
    "poll_settle_topup",
    "verify_webhook_token",
]

logger = logging.getLogger("kbsite.afdian")

#: The platform reports ``status == 2`` for a successfully paid order. Every
#: other value (pending, refunded, closed) is treated as not-yet-payable.
PAID_STATUS = 2

#: Field names probed for a structured "自定义收集信息" block, in the order the
#: platform's various plan types have been observed to use. Configurable
#: through the ``afdian_email_field`` site config, which takes priority.
_CUSTOM_INFO_KEYS = ("custom_order_info", "custom", "collect", "extra", "sku_detail")

#: A conservative email pattern. Deliberately anchored on structure rather
#: than permissiveness: it must not match a version string ("1.2.3") or a
#: filename, because a false positive becomes a code sent to a dead address.
_EMAIL_RE = re.compile(
    r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}",
)


# ---------------------------------------------------------------------------
# signature & request payload
# ---------------------------------------------------------------------------


def build_sign(*, token: str, params: str, ts: str | int, user_id: str) -> str:
    """Compute the afdian request signature.

    The concatenation order is fixed by the platform: keys sorted
    alphabetically (``params`` < ``ts`` < ``user_id``), each as ``key+value``,
    with the secret ``token`` prefixed. No separators.

    Args:
        token: the API token from the afdian developer console. Participates
            in the signature but is never transmitted.
        params: the interface arguments as a compact JSON string.
        ts: the request timestamp, in seconds.
        user_id: the creator's afdian user id.

    Returns:
        str: 32-character lowercase hex MD5 digest.
    """
    # S105 flags this as a possible hardcoded password. It is a protocol
    # digest over caller-supplied values, and MD5 is mandated by the platform.
    raw = f"{token}params{params}ts{ts}user_id{user_id}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def build_payload(
    *, token: str, user_id: str, params: dict[str, Any], ts: int | None = None
) -> dict[str, Any]:
    """Build a signed request body for an afdian open-API call.

    Args:
        token: API token, used for signing only.
        user_id: creator user id.
        params: interface arguments; serialised compactly (no spaces), because
            the signature covers the exact string that is transmitted.
        ts: timestamp override, for tests. Defaults to now.

    Returns:
        dict[str, Any]: ``{user_id, params, ts, sign}``. ``params`` is a JSON
        *string*, as the platform expects, not a nested object.
    """
    stamp = ts if ts is not None else int(datetime.now(UTC).timestamp())
    params_str = json.dumps(params, ensure_ascii=False, separators=(",", ":"))
    return {
        "user_id": user_id,
        "params": params_str,
        "ts": stamp,
        "sign": build_sign(token=token, params=params_str, ts=stamp, user_id=user_id),
    }


def is_paid(status: int | None) -> bool:
    """Whether a platform order status means the payment succeeded.

    Args:
        status: the order's ``status`` field.

    Returns:
        bool: True only for :data:`PAID_STATUS`.
    """
    return status == PAID_STATUS


# ---------------------------------------------------------------------------
# email extraction
# ---------------------------------------------------------------------------


def extract_email(text: str | None) -> str | None:
    """Pull the first well-formed email address out of free text.

    Args:
        text: arbitrary text -- an order remark, a note, anything.

    Returns:
        str | None: the lower-cased address, or None when there is none. The
        first match wins, which is deterministic when a buyer pastes several.
    """
    if not text:
        return None
    match = _EMAIL_RE.search(text)
    return match.group(0).lower() if match else None


def _walk_strings(value: Any) -> list[str]:
    """Flatten every string leaf out of a nested JSON-ish structure.

    Args:
        value: a dict, list, or scalar.

    Returns:
        list[str]: all strings found, in traversal order.
    """
    found: list[str] = []
    if isinstance(value, str):
        found.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            found.extend(_walk_strings(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_walk_strings(item))
    return found


def _value_for_field(block: Any, field: str) -> str | None:
    """Read a named field out of a dict, or a {name, value} list.

    Args:
        block: the custom-info structure.
        field: the field name to look for, matched case-insensitively and
            against both ``name`` and ``key`` spellings.

    Returns:
        str | None: the value as a string, or None when absent.
    """
    target = field.strip().lower()
    if not target:
        return None

    if isinstance(block, dict):
        for key, value in block.items():
            if str(key).strip().lower() == target:
                return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    elif isinstance(block, list):
        for item in block:
            if not isinstance(item, dict):
                continue
            # Several spellings occur across plan types; try each in turn.
            raw_name = item.get("name") or item.get("key") or item.get("label") or ""
            if str(raw_name).strip().lower() == target:
                value = item.get("value")
                return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return None


def extract_buyer_email(order: dict[str, Any], *, email_field: str | None = None) -> str | None:
    """Find the buyer's address in an order, probing several places.

    Priority order, best signal first:

    1. the admin-configured field name inside a custom-info block;
    2. any email-shaped value inside a known custom-info block (the field name
       is not pinned by the platform's public docs, so this covers the
       structured case even when unconfigured);
    3. the ``remark`` free-text note;
    4. the entire payload, as a last resort -- an address in some
       as-yet-unnamed field is still recoverable, and the raw payload is
       stored so an admin can see exactly where it came from.

    Args:
        order: the order object as reported by the platform.
        email_field: configured field name for the custom-info block, if any.

    Returns:
        str | None: the lower-cased address, or None when nothing parses. A
        None here is a normal outcome -- the order parks for manual binding.
    """
    # 1. explicit field name, if configured
    if email_field:
        for key in _CUSTOM_INFO_KEYS:
            if key in order:
                hit = _value_for_field(order[key], email_field)
                if hit:
                    found = extract_email(hit) or (hit.strip().lower() if "@" in hit else None)
                    if found:
                        return found

    # 2. any email inside a structured custom-info block
    for key in _CUSTOM_INFO_KEYS:
        if key in order:
            for candidate in _walk_strings(order[key]):
                found = extract_email(candidate)
                if found:
                    return found

    # 3. free-text remark
    found = extract_email(str(order.get("remark") or ""))
    if found:
        return found

    # 4. last resort: scan the whole payload
    for candidate in _walk_strings(order):
        found = extract_email(candidate)
        if found:
            return found

    return None


# ---------------------------------------------------------------------------
# intake result
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class IntakeResult:
    """What happened when an order was taken in.

    Attributes:
        order_id: the local order row's id.
        out_trade_no: the platform order number.
        status: the resulting :class:`AfdianOrderStatus` value.
        email: the bound address, or None when parked.
        code: the minted activation code in cleartext. Populated ONLY on the
            transition that creates it -- it is shown to the buyer once and
            never stored, so a later ``get_order`` returns None.
    """

    order_id: str
    out_trade_no: str
    status: str
    email: str | None
    code: str | None


def _to_decimal(value: Any) -> Decimal | None:
    """Parse a platform amount string into a Decimal.

    Args:
        value: e.g. ``"5.00"``, or None.

    Returns:
        Decimal | None: the amount, or None when absent or unparseable. An
        unparseable amount must not fail the whole intake -- the code matters
        more than the receipt -- so it degrades to None and is logged.
    """
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        logger.warning("afdian 订单金额无法解析，已忽略该字段: %r", value)
        return None


def _int_or_none(value: Any) -> int | None:
    """Read an optional integer field out of a platform payload.

    Args:
        value: the raw field, of unknown type.

    Returns:
        int | None: the value when it is an ``int``, else None. A ``bool`` is
        rejected explicitly because ``isinstance(True, int)`` is True in Python
        and a boolean in a numeric column would be silently wrong. Anything else
        degrades to None rather than raising: one odd field must not lose an
        entire paid order.
    """
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int) else None


async def _mint_code(
    session: AsyncSession,
    *,
    order: AfdianOrder,
    code_length: int,
    kind: CodeKind,
    expire_days: int | None,
) -> str:
    """Create an ActivationCode row for an order and link them.

    Args:
        session: database session.
        order: the order to link.
        code_length: random character count for the code.
        kind: entitlement tier.
        expire_days: redemption window in days, or None for no expiry.

    Returns:
        str: the code in cleartext, returned exactly once.
    """
    plaintext = generate_activation_code(length=code_length)
    expire_at = (
        datetime.now(UTC) + timedelta(days=expire_days) if expire_days and expire_days > 0 else None
    )

    code_row = ActivationCode(
        code_hash=hash_activation_code(plaintext),
        code_prefix=plaintext[:8],
        batch=f"afdian:{order.out_trade_no}",
        kind=kind,
        seats=1,
        seats_used=0,
        expire_at=expire_at,
        note=f"爱发电订单 {order.out_trade_no} → {order.buyer_email or '待绑定'}",
    )
    session.add(code_row)
    await session.flush()

    order.code_id = code_row.id
    # Store a reversible copy so the buyer can look the code up by email later.
    # The ActivationCode row above keeps only its digest; this is the single
    # place a code is recoverable, and it is ciphertext keyed off SECRET_KEY.
    order.code_encrypted = encrypt_secret(plaintext, _fernet_key())
    order.status = AfdianOrderStatus.ISSUED
    await session.flush()
    return plaintext


def _fernet_key() -> bytes:
    """Derive the Fernet key for code storage from the application secret.

    Returns:
        bytes: the key. Recomputed per call rather than cached at import time,
        because ``get_settings()`` is the single source of truth and a test may
        swap SECRET_KEY between cases.
    """
    from app.core.config import get_settings

    return derive_fernet_key(get_settings().secret_key)


async def intake_order(
    session: AsyncSession,
    order: dict[str, Any],
    *,
    code_length: int | None = None,
    code_kind: CodeKind | None = None,
    code_expire_days: int | None = None,
    email_field: str | None = None,
    actor_id: Any | None = None,
) -> IntakeResult:
    """Record a platform order and mint its code when possible.

    Idempotent on ``out_trade_no``: a repeat delivery returns a ``duplicate``
    result and mints nothing. This is the path both the webhook and the manual
    "query orders now" button go through, so the guarantee holds for both.

    Args:
        session: database session.
        order: the order object from the platform.
        code_length: override for the code's random length. Defaults to the
            ``afdian_code_length`` site config, else 16.
        code_kind: override for the entitlement tier.
        code_expire_days: override for the redemption window.
        email_field: override for the custom-info field name.
        actor_id: admin who triggered a manual query, for the audit trail.

    Returns:
        IntakeResult: what happened. ``code`` is populated only when this call
        minted it.

    Raises:
        BadRequest: the payload has no ``out_trade_no``.
    """
    out_trade_no = str(order.get("out_trade_no") or "").strip()
    if not out_trade_no:
        raise BadRequest("订单缺少 out_trade_no", code=ErrorCode.BAD_REQUEST)

    # Resolve settings once. Reading them through config_service means the
    # operator can change the code tier or length from the admin UI without a
    # redeploy -- but only when this call did not pass an explicit override.
    if code_length is None:
        configured = await config_service.get_config(session, "afdian_code_length")
        code_length = int(configured) if configured else 16
    if code_kind is None:
        configured_kind = await config_service.get_config(session, "afdian_code_kind")
        try:
            code_kind = CodeKind(configured_kind) if configured_kind else CodeKind.FULL
        except ValueError:
            code_kind = CodeKind.FULL
    if code_expire_days is None:
        configured_days = await config_service.get_config(session, "afdian_code_expire_days")
        code_expire_days = int(configured_days) if configured_days else None
    if email_field is None:
        configured_field = await config_service.get_config(session, "afdian_email_field")
        email_field = str(configured_field) if configured_field else None

    existing = (
        await session.execute(select(AfdianOrder).where(AfdianOrder.out_trade_no == out_trade_no))
    ).scalar_one_or_none()
    if existing is not None:
        await write_audit(
            session,
            action=AuditAction.AFDIAN_ORDER_RECEIVED,
            actor_user_id=actor_id,
            target_type="afdian_order",
            target_id=out_trade_no,
            detail={"duplicate": True, "status": existing.status.value},
        )
        return IntakeResult(
            order_id=str(existing.id),
            out_trade_no=out_trade_no,
            status="duplicate",
            email=existing.buyer_email,
            # Never re-disclose a code: it was shown once at creation and is
            # not stored in cleartext, so there is nothing to return.
            code=None,
        )

    paid = is_paid(order.get("status"))
    email = extract_buyer_email(order, email_field=email_field) if paid else None

    if paid and email:
        status = AfdianOrderStatus.ISSUED
    elif paid:
        status = AfdianOrderStatus.PENDING_EMAIL
    else:
        status = AfdianOrderStatus.UNPAID

    row = AfdianOrder(
        out_trade_no=out_trade_no,
        status=status,
        buyer_email=email,
        remark=str(order.get("remark") or "") or None,
        total_amount=_to_decimal(order.get("total_amount")),
        show_amount=_to_decimal(order.get("show_amount")),
        month_count=order.get("month") if isinstance(order.get("month"), int) else None,
        platform_user_id=str(order.get("user_id") or "") or None,
        platform_user_private_id=str(order.get("user_private_id") or "") or None,
        plan_id=str(order.get("plan_id") or "") or None,
        product_type=_int_or_none(order.get("product_type")),
        redeem_id=str(order.get("redeem_id") or "") or None,
        raw_payload=json.dumps(order, ensure_ascii=False),
        paid_at=datetime.now(UTC) if paid else None,
    )
    session.add(row)
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.AFDIAN_ORDER_RECEIVED,
        actor_user_id=actor_id,
        target_type="afdian_order",
        target_id=out_trade_no,
        detail={"paid": paid, "email_found": bool(email), "status": status.value},
    )

    code: str | None = None
    if status is AfdianOrderStatus.ISSUED:
        code = await _mint_code(
            session,
            order=row,
            code_length=code_length,
            kind=code_kind,
            expire_days=code_expire_days,
        )
        await write_audit(
            session,
            action=AuditAction.AFDIAN_CODE_ISSUED,
            actor_user_id=actor_id,
            target_type="afdian_order",
            target_id=out_trade_no,
            detail={"code_prefix": code[:8]},
        )

    return IntakeResult(
        order_id=str(row.id),
        out_trade_no=out_trade_no,
        status=status.value,
        email=row.buyer_email,
        code=code,
    )


async def bind_email(
    session: AsyncSession,
    *,
    order_id: str,
    email: str,
    actor_id: Any | None = None,
    code_length: int | None = None,
    code_kind: CodeKind | None = None,
    code_expire_days: int | None = None,
) -> IntakeResult:
    """Bind an email to a parked order and mint its code.

    This is the manual recovery path for an order the platform reported as
    paid but from which no address could be parsed.

    Args:
        session: database session.
        order_id: the local order row's id.
        email: the address to bind.
        actor_id: admin performing the binding, for the audit trail.
        code_length: override for the code's random length.
        code_kind: override for the entitlement tier.
        code_expire_days: override for the redemption window.

    Returns:
        IntakeResult: with ``status`` ``issued`` and the code in cleartext.

    Raises:
        NotFound: no such order.
        BadRequest: the email is malformed.
        Conflict: the order already has a code.
    """
    row = (
        await session.execute(
            select(AfdianOrder)
            .where(AfdianOrder.id == _parse_order_id(order_id))
            .options(selectinload(AfdianOrder.code))
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFound("订单不存在", detail={"order_id": order_id})

    address = extract_email(email)
    if not address:
        raise BadRequest("邮箱格式不正确", code=ErrorCode.VALIDATION_FAILED)

    if row.code_id is not None:
        raise Conflict("该订单已生成激活码", detail={"order_id": order_id})

    if not row.is_paid:
        raise BadRequest("该订单尚未支付，无法生成激活码", code=ErrorCode.BAD_REQUEST)

    row.buyer_email = address
    row.bound_by = actor_id
    row.bound_at = datetime.now(UTC)

    # v1.4: this paid order may be a Credits top-up that the webhook could not
    # auto-match (e.g. the buyer left no email at sponsor time). Now that an
    # operator has bound the address, try to settle it by email + amount before
    # falling back to minting a licence code. A match grants the balance and
    # returns; no code is minted for a top-up.
    from app.services.shop_service import match_afdian_topup

    matched = await match_afdian_topup(
        session,
        email=address,
        amount=row.total_amount,
        platform_order_no=row.out_trade_no,
        actor_id=actor_id,
    )
    if matched is not None:
        await write_audit(
            session,
            action=AuditAction.AFDIAN_EMAIL_BOUND,
            actor_user_id=actor_id,
            target_type="payment_order",
            target_id=matched.out_trade_no,
            detail={"email": address, "kind": "credits_topup", "credits": matched.credits_amount},
        )
        return IntakeResult(
            order_id=str(matched.id),
            out_trade_no=matched.out_trade_no,
            status=matched.status.value,
            email=matched.buyer_email,
            code=None,
        )

    if code_length is None:
        configured = await config_service.get_config(session, "afdian_code_length")
        code_length = int(configured) if configured else 16
    if code_kind is None:
        configured_kind = await config_service.get_config(session, "afdian_code_kind")
        try:
            code_kind = CodeKind(configured_kind) if configured_kind else CodeKind.FULL
        except ValueError:
            code_kind = CodeKind.FULL
    if code_expire_days is None:
        configured_days = await config_service.get_config(session, "afdian_code_expire_days")
        code_expire_days = int(configured_days) if configured_days else None

    code = await _mint_code(
        session, order=row, code_length=code_length, kind=code_kind, expire_days=code_expire_days
    )

    await write_audit(
        session,
        action=AuditAction.AFDIAN_EMAIL_BOUND,
        actor_user_id=actor_id,
        target_type="afdian_order",
        target_id=row.out_trade_no,
        detail={"email": address, "code_prefix": code[:8]},
    )

    return IntakeResult(
        order_id=str(row.id),
        out_trade_no=row.out_trade_no,
        status=row.status.value,
        email=row.buyer_email,
        code=code,
    )


# ---------------------------------------------------------------------------
# reads for the admin console
# ---------------------------------------------------------------------------


def _parse_order_id(order_id: str) -> Any:
    """Coerce an order id to a UUID, or signal "no such order".

    A caller passing a malformed id (``"no-such-order"``) must get the same
    ``NotFound`` as one passing a well-formed but absent id. Without this, the
    value reaches asyncpg, which raises a ``DBAPIError`` on the UUID cast --
    surfacing as a 500 for what is really a client error.

    Args:
        order_id: the id as received from the API.

    Returns:
        uuid.UUID: the parsed id.

    Raises:
        NotFound: the id is not a valid UUID.
    """
    try:
        return uuid.UUID(str(order_id))
    except (ValueError, AttributeError, TypeError):
        raise NotFound("订单不存在", detail={"order_id": order_id}) from None


async def get_order(
    session: AsyncSession, order_id: str, *, include_raw: bool = False
) -> dict[str, Any]:
    """Fetch one order for the admin detail view.

    The code plaintext is never returned -- it is not stored. The prefix is,
    so an operator can match a code from a buyer's screenshot.

    Args:
        session: database session.
        order_id: the local order row's id.
        include_raw: also return the raw platform payload. Off by default
        because it is verbose and only the detail view needs it -- and because
        it can contain whatever the platform chose to send, including an
        address or phone number on a physical-goods plan.

    Returns:
        dict[str, Any]: the order projection.

    Raises:
        NotFound: no such order.
    """
    stmt = (
        select(AfdianOrder)
        .where(AfdianOrder.id == _parse_order_id(order_id))
        .options(selectinload(AfdianOrder.code))
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise NotFound("订单不存在", detail={"order_id": order_id})
    return _project(row, include_raw=include_raw)


def _project(row: AfdianOrder, *, include_raw: bool = False) -> dict[str, Any]:
    """Render an order row for the admin API.

    Args:
        row: the order, with its ``code`` relationship eagerly loaded when a
        code exists.
        include_raw: include the stored platform payload.

    Returns:
        dict[str, Any]: the projection. ``code_plaintext`` is always None.
    """
    projected: dict[str, Any] = {
        "id": str(row.id),
        "out_trade_no": row.out_trade_no,
        "status": row.status.value,
        "buyer_email": row.buyer_email,
        "remark": row.remark,
        "total_amount": str(row.total_amount) if row.total_amount is not None else None,
        "show_amount": str(row.show_amount) if row.show_amount is not None else None,
        "plan_id": row.plan_id,
        "platform_user_id": row.platform_user_id,
        "paid_at": row.paid_at.isoformat() if row.paid_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        # Always None: the plaintext was shown once at mint time and is not
        # stored. The prefix below is enough to identify a code by screenshot.
        "code_plaintext": None,
        "code_prefix": row.code.code_prefix if row.code is not None else None,
        "code_id": str(row.code_id) if row.code_id else None,
    }
    if include_raw:
        projected["raw_payload"] = row.raw_payload
    return projected


async def count_orders(
    session: AsyncSession, *, status: AfdianOrderStatus | None = None
) -> int:
    """Count orders, optionally filtered by lifecycle state.

    Exists so the admin list can return a real total for pagination instead of
    the length of the current page, which would make a 200-order book look like
    it has 20.

    Args:
        session: database session.
        status: filter to one lifecycle state.

    Returns:
        int: matching row count.
    """
    stmt = select(func.count()).select_from(AfdianOrder)
    if status is not None:
        stmt = stmt.where(AfdianOrder.status == status)
    return int((await session.execute(stmt)).scalar_one())


async def list_orders(
    session: AsyncSession,
    *,
    status: AfdianOrderStatus | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """List orders for the admin console, newest first.

    Args:
        session: database session.
        status: filter to one lifecycle state, e.g. ``pending_email``.
        limit: page size.
        offset: rows to skip.

    Returns:
        list[dict[str, Any]]: order projections.
    """
    stmt = (
        select(AfdianOrder)
        .options(selectinload(AfdianOrder.code))
        .order_by(AfdianOrder.created_at.desc())
    )
    if status is not None:
        stmt = stmt.where(AfdianOrder.status == status)
    stmt = stmt.limit(limit).offset(offset)
    rows = (await session.execute(stmt)).scalars().all()
    return [_project(row) for row in rows]


# ---------------------------------------------------------------------------
# buyer self-service retrieval
# ---------------------------------------------------------------------------


async def find_codes_by_email(session: AsyncSession, email: str) -> list[dict[str, Any]]:
    """Return the live activation codes belonging to one buyer's email.

    This backs the "输入邮箱查看我的激活码" box at the top of the site. It is
    the only code path that decrypts a stored code, and it is deliberately
    narrow:

    * **exact owner match** -- only rows whose ``buyer_email`` equals the
      normalised address. One buyer never sees another's code.
    * **live codes only** -- an unpaid order has no code; a ``pending_email``
      order has no address to match on; a ``REDEEMED`` code has already been
      used and must stop being shown, so the "copy your code" surface never
      displays something that no longer works. Both ``ISSUED`` (platform order)
      and ``MANUAL`` (hand-entered sale) qualify.
    * **decrypt failures are skipped, not raised** -- a blob that will not
      decrypt (rotated SECRET_KEY, corruption) is logged and omitted. Failing
      the whole request would hide the buyer's *other* valid codes, and the
      error text means nothing to them.

    Args:
        session: database session.
        email: the address the buyer paid with.

    Returns:
        list[dict[str, Any]]: ``{out_trade_no, code, status, created_at}`` for
        each live code, newest first. Empty when the buyer has none.

    Raises:
        BadRequest: the address is malformed. Checked before any query so the
        endpoint cannot be used to probe which addresses exist.
    """
    address = extract_email(email)
    if not address:
        raise BadRequest("邮箱格式不正确", code=ErrorCode.VALIDATION_FAILED)

    stmt = (
        select(AfdianOrder)
        .where(
            AfdianOrder.buyer_email == address,
            # Both ISSUED (platform order) and MANUAL (hand-entered sale) carry
            # a live, unredeemed code the buyer should be able to retrieve.
            # REDEEMED is excluded: a consumed code must stop being shown.
            AfdianOrder.status.in_(
                [AfdianOrderStatus.ISSUED, AfdianOrderStatus.MANUAL]
            ),
            AfdianOrder.code_encrypted.is_not(None),
        )
        .order_by(AfdianOrder.created_at.desc())
    )
    rows = (await session.execute(stmt)).scalars().all()

    key = _fernet_key()
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            code = decrypt_secret(row.code_encrypted or "", key)
        except Exception:
            # InvalidToken (wrong key, tampered) or any decode failure. Logged
            # with the order number so an operator can re-mint; never surfaced.
            logger.error("激活码解密失败，已跳过: order=%s", row.out_trade_no)
            continue
        out.append(
            {
                "out_trade_no": row.out_trade_no,
                "code": code,
                "status": row.status.value,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
        )
    return out


async def create_manual_order(
    session: AsyncSession,
    *,
    out_trade_no: str,
    email: str,
    actor_id: Any | None = None,
    total_amount: str | None = None,
    code_length: int | None = None,
    code_kind: CodeKind | None = None,
    code_expire_days: int | None = None,
    note: str | None = None,
) -> IntakeResult:
    """Record a payment that arrived outside the platform and mint its code.

    For a bank transfer or an in-person sale: the operator enters the buyer's
    address and gets a code. It reuses the same minting and storage path as a
    real order, so the audit trail and the buyer's "look up my code by email"
    experience are identical -- there is one kind of code, not two.

    Args:
        session: database session.
        out_trade_no: a locally-meaningful reference, e.g. ``MANUAL-2026-001``.
            Unique, so a double-click cannot create two orders for one payment.
        email: the buyer's address; required, because a manual order exists to
            hand someone a code.
        actor_id: the admin creating the order, for the audit trail.
        total_amount: what was received, for the books.
        code_length: override for the code's random length.
        code_kind: override for the entitlement tier.
        code_expire_days: override for the redemption window.
        note: free-text context.

    Returns:
        IntakeResult: with ``status`` ``manual`` and the code in cleartext.

    Raises:
        Conflict: an order with this reference already exists.
        BadRequest: the email is malformed.
    """
    reference = str(out_trade_no or "").strip()
    if not reference:
        raise BadRequest("订单号不能为空", code=ErrorCode.BAD_REQUEST)

    address = extract_email(email)
    if not address:
        raise BadRequest("邮箱格式不正确", code=ErrorCode.VALIDATION_FAILED)

    existing = (
        await session.execute(select(AfdianOrder).where(AfdianOrder.out_trade_no == reference))
    ).scalar_one_or_none()
    if existing is not None:
        raise Conflict("订单号已存在", detail={"out_trade_no": reference})

    if code_length is None:
        configured = await config_service.get_config(session, "afdian_code_length")
        code_length = int(configured) if configured else 16
    if code_kind is None:
        configured_kind = await config_service.get_config(session, "afdian_code_kind")
        try:
            code_kind = CodeKind(configured_kind) if configured_kind else CodeKind.FULL
        except ValueError:
            code_kind = CodeKind.FULL
    if code_expire_days is None:
        configured_days = await config_service.get_config(session, "afdian_code_expire_days")
        code_expire_days = int(configured_days) if configured_days else None

    now = datetime.now(UTC)
    row = AfdianOrder(
        out_trade_no=reference,
        status=AfdianOrderStatus.MANUAL,
        buyer_email=address,
        remark=note,
        total_amount=_to_decimal(total_amount),
        paid_at=now,
        bound_by=actor_id,
        bound_at=now,
        raw_payload=json.dumps(
            {"source": "manual", "email": address, "note": note or ""}, ensure_ascii=False
        ),
    )
    session.add(row)
    await session.flush()

    # MANUAL is a paid state, so mint directly rather than routing through
    # intake_order (which keys off the platform's status field).
    code = await _mint_code(
        session, order=row, code_length=code_length, kind=code_kind, expire_days=code_expire_days
    )
    # _mint_code sets status to ISSUED; restore MANUAL so the admin list can
    # still tell a hand-entered order from a platform one.
    row.status = AfdianOrderStatus.MANUAL
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.AFDIAN_CODE_ISSUED,
        actor_user_id=actor_id,
        target_type="afdian_order",
        target_id=reference,
        detail={"source": "manual", "email": address, "code_prefix": code[:8]},
    )

    return IntakeResult(
        order_id=str(row.id),
        out_trade_no=reference,
        status=AfdianOrderStatus.MANUAL.value,
        email=address,
        code=code,
    )


# ---------------------------------------------------------------------------
# webhook handling
# ---------------------------------------------------------------------------
#
# The platform does not sign its webhook bodies. That single fact drives the
# whole design below: the webhook URL is a public endpoint that anyone can POST
# a fake "paid" order to, so the request body is treated as UNTRUSTED INPUT and
# never as proof of payment.
#
# Two independent controls, both required:
#
#   1. A path secret (long random token in the URL the operator pastes into the
#      afdian dashboard). Cheap, stops drive-by requests, fails closed when
#      unconfigured -- an empty secret must reject everything rather than accept
#      everything.
#   2. Re-verification through the signed query-order API. This is the control
#      that actually stops a forged order, and it has a second benefit: the data
#      that gets stored comes from the platform, so an attacker who knows a real
#      order number cannot rewrite its remark to redirect the code to their own
#      address, nor under-report the amount.
#
# `trust_webhook` disables control 2 for operators who want the faster path. It
# is opt-in and off by default, because with it enabled a leaked webhook URL is
# enough to mint unlimited codes.


class OrderQuerier(Protocol):
    """The one capability webhook handling needs from the platform client.

    Declared as a Protocol rather than importing
    :class:`~app.services.afdian_client.AfdianClient`, because that module
    imports this one for ``build_payload``. A concrete import here would be a
    cycle that breaks at first load; a Protocol needs no import at all and still
    gives mypy the shape check.
    """

    async def query_order(self, out_trade_no: str) -> dict[str, Any] | None:
        """Ask the platform whether an order exists and is paid.

        Args:
            out_trade_no: the platform order number.

        Returns:
            dict[str, Any] | None: the order as the platform reports it, or None
            when it has no such order.
        """
        ...


@dataclass(slots=True)
class WebhookOutcome:
    """What a webhook delivery resulted in.

    Attributes:
        accepted: whether the delivery was acted upon. Always True for a
            duplicate, because the platform needs its ``ec: 200``
            acknowledgement either way and will otherwise keep retrying.
        reason: machine-readable outcome for logs and the admin audit trail:
            ``invalid_token``, ``malformed_payload``, ``unverified``,
            ``verification_failed`` or ``processed``.
        result: the intake result when an order was recorded, else None.
    """

    accepted: bool
    reason: str
    result: IntakeResult | None = None


def verify_webhook_token(provided: str | None, expected: str | None) -> bool:
    """Check the webhook path secret.

    Fails closed: an unconfigured (empty or missing) secret rejects every
    request. The opposite behaviour would mean a site that never set the secret
    has an open code-minting endpoint, which is a much worse default than one
    that simply does not work until configured.

    Args:
        provided: the token from the request.
        expected: the configured secret.

    Returns:
        bool: True only when both are non-empty and equal.
    """
    if not expected or not provided:
        return False
    # Constant-time compare: the secret is in the URL, so it may appear in
    # access logs, and a timing oracle over it is worth closing.
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def extract_webhook_order(payload: Any) -> dict[str, Any] | None:
    """Pull the order object out of a webhook envelope.

    Args:
        payload: the decoded request body.

    Returns:
        dict[str, Any] | None: the order object, or None when the envelope is
        not a recognisable order notification. The platform also sends test
        pings through this URL, which is a normal thing to receive and decline.
    """
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    order = data.get("order")
    if not isinstance(order, dict):
        return None
    if not str(order.get("out_trade_no") or "").strip():
        return None
    return order


async def handle_webhook(
    session: AsyncSession,
    *,
    payload: Any,
    provided_token: str | None,
    expected_token: str | None,
    client: OrderQuerier | None,
    trust_webhook: bool = False,
    actor_id: Any | None = None,
) -> WebhookOutcome:
    """Process one webhook delivery.

    Args:
        session: database session.
        payload: the decoded request body.
        provided_token: the secret from the request path or header.
        expected_token: the configured webhook secret.
        client: platform client used to verify the order. Required unless
            ``trust_webhook`` is set.
        trust_webhook: skip platform verification and take the body at face
            value. Off by default; see the module-level note for why.
        actor_id: recorded on audit rows; normally None for a webhook.

    Returns:
        WebhookOutcome: whether the delivery was acted upon, and why not.
    """
    if not verify_webhook_token(provided_token, expected_token):
        await write_audit(
            session,
            action=AuditAction.AFDIAN_WEBHOOK_REJECTED,
            actor_user_id=actor_id,
            target_type="afdian_webhook",
            detail={"reason": "invalid_token"},
        )
        return WebhookOutcome(accepted=False, reason="invalid_token")

    order = extract_webhook_order(payload)
    if order is None:
        # Not an error worth alarming anyone about: the platform sends test
        # pings here, and those have no order to act on.
        return WebhookOutcome(accepted=False, reason="malformed_payload")

    out_trade_no = str(order["out_trade_no"]).strip()

    if not trust_webhook:
        if client is None:
            logger.error("afdian webhook 需要平台客户端以核实订单，但未配置")
            return WebhookOutcome(accepted=False, reason="verification_failed")
        try:
            verified = await client.query_order(out_trade_no)
        except Exception as exc:
            # Fail closed. Treating an unreachable platform as "probably fine"
            # would let an attacker mint codes by timing a request to coincide
            # with an upstream outage.
            logger.error("afdian 订单核实失败: %s", exc.__class__.__name__)
            await write_audit(
                session,
                action=AuditAction.AFDIAN_WEBHOOK_REJECTED,
                actor_user_id=actor_id,
                target_type="afdian_order",
                target_id=out_trade_no,
                detail={"reason": "verification_failed"},
            )
            return WebhookOutcome(accepted=False, reason="verification_failed")

        if verified is None or not is_paid(verified.get("status")):
            logger.warning("afdian webhook 未能核实订单，已拒绝: %s", out_trade_no)
            await write_audit(
                session,
                action=AuditAction.AFDIAN_WEBHOOK_REJECTED,
                actor_user_id=actor_id,
                target_type="afdian_order",
                target_id=out_trade_no,
                detail={
                    "reason": "unverified",
                    "found": verified is not None,
                    "claimed_status": order.get("status"),
                },
            )
            return WebhookOutcome(accepted=False, reason="unverified")

        # The platform's copy wins on every field. This is what stops an
        # attacker who knows a real order number from rewriting the remark to
        # redirect the code to their own address.
        order = verified

    # v1.4: a paid order may be a Credits top-up rather than a licence. Afdian
    # does not echo our order number, so a top-up is matched by email + exact
    # amount against the buyer's own pending orders. The fields here came from
    # the platform re-query above (or a trusted webhook), so the match cannot be
    # redirected by a forged remark. Only a paid order with a parsed email can
    # match; an unambiguous match grants the balance and skips code minting.
    if is_paid(order.get("status")):
        from app.services.shop_service import match_afdian_topup

        email_field = await config_service.get_config(session, "afdian_email_field")
        topup_email = extract_buyer_email(
            order, email_field=str(email_field) if email_field else None
        )
        matched = await match_afdian_topup(
            session,
            email=topup_email,
            amount=_to_decimal(order.get("total_amount")),
            platform_order_no=out_trade_no,
            actor_id=actor_id,
        )
        if matched is not None:
            return WebhookOutcome(
                accepted=True,
                reason="processed",
                result=IntakeResult(
                    order_id=str(matched.id),
                    out_trade_no=matched.out_trade_no,
                    status=matched.status.value,
                    email=matched.buyer_email,
                    code=None,
                ),
            )

    result = await intake_order(session, order, actor_id=actor_id)
    return WebhookOutcome(accepted=True, reason="processed", result=result)


async def poll_settle_topup(
    session: AsyncSession,
    *,
    user_id: Any,
    email: str,
    amount: Decimal,
) -> bool:
    """Settle a buyer's pending afdian top-up from the platform's order list.

    The webhook is the primary path; this is the polling fallback for a lost
    or delayed delivery, so the subscription page can show the purchase result
    without an operator syncing by hand. Only orders the **signed-in buyer**
    owns are considered (email + exact amount), and the money is confirmed by
    the signed platform query, never by a client-supplied claim.

    Args:
        session: database session.
        user_id: the signed-in account whose pending order may settle.
        email: that account's address, as stored on the order.
        amount: the frozen order amount to match.

    Returns:
        bool: True when a platform payment settled the pending order.
    """
    from app.services.afdian_client import AfdianClient, AfdianCredentials
    from app.services.shop_service import match_afdian_topup

    user_id_cfg = await config_service.get_config(session, "afdian_user_id", default="")
    token = await config_service.get_secret(session, "afdian_token")
    if not user_id_cfg or not token:
        return False
    client = AfdianClient(
        AfdianCredentials(user_id=str(user_id_cfg), token=str(token))
    )
    email_field = await config_service.get_config(session, "afdian_email_field")
    try:
        data = await client.query_orders(page=1)
    except Exception as exc:  # platform outage must not break the poll
        logger.warning("afdian 轮询拉单失败: %s", exc.__class__.__name__)
        return False
    items = data.get("list")
    if not isinstance(items, list):
        return False
    addr = (email or "").strip().lower()
    for item in items:
        if not isinstance(item, dict) or not is_paid(item.get("status")):
            continue
        buyer = extract_buyer_email(
            item, email_field=str(email_field) if email_field else None
        )
        if buyer != addr or _to_decimal(item.get("total_amount")) != amount:
            continue
        matched = await match_afdian_topup(
            session,
            email=buyer,
            amount=amount,
            platform_order_no=str(item.get("out_trade_no") or ""),
            actor_id=user_id,
        )
        if matched is not None and matched.user_id == user_id:
            return True
    return False

