"""Buyer cancellation for unpaid Credits top-ups (manual QR only).

The static collection QR cannot be revoked remotely, so cancellation is a
local state transition: stop polling, lock the order, spend one weekly chance
and make every later settlement path refuse the row. Already-transferred money
is not auto-credited; the confirmation says so and directs the buyer to support.

Afdian top-ups are intentionally excluded: the platform has no cancel-by-order
API and a late paid webhook has no reliable "this was the cancelled top-up"
identity. Limiting this first release to manual orders prevents that money from
being misissued as a licence code by the fallback intake path.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import BadRequest, Conflict, ErrorCode, NotFound, TooManyRequests
from app.models.enums import AuditAction, PaymentChannel, PaymentOrderStatus
from app.models.payment import PaymentOrder
from app.models.payment_cancel import PaymentCancelUsage
from app.services.audit import write_audit
from app.services.config_service import get_config

__all__ = [
    "DEFAULT_WEEKLY_LIMIT",
    "cancel_preview",
    "cancel_topup_order",
    "get_cancel_quota",
]

logger = logging.getLogger("kbsite.order_cancel")
DEFAULT_WEEKLY_LIMIT: Final[int] = 3


def _tz() -> ZoneInfo:
    try:
        return ZoneInfo(get_settings().timezone)
    except Exception:  # pragma: no cover - invalid deployment timezone fallback
        return ZoneInfo("Asia/Shanghai")


def _week_window(now: datetime | None = None) -> tuple[date, datetime, datetime]:
    """Return local Monday date, its UTC instant and next Monday's UTC instant."""
    tz = _tz()
    instant = (now or datetime.now(UTC)).astimezone(tz)
    monday = instant.date() - timedelta(days=instant.weekday())
    start_local = datetime.combine(monday, datetime.min.time(), tzinfo=tz)
    reset_local = start_local + timedelta(days=7)
    return monday, start_local.astimezone(UTC), reset_local.astimezone(UTC)


async def _quota_limit(session: AsyncSession) -> int:
    raw = await get_config(session, "payment_cancel_weekly_limit", default=DEFAULT_WEEKLY_LIMIT)
    try:
        return max(0, min(100, int(raw)))
    except (TypeError, ValueError):
        return DEFAULT_WEEKLY_LIMIT


def _quota_payload(
    *, limit: int, used: int, week_start: date, reset_at: datetime, tz: ZoneInfo
) -> dict[str, Any]:
    used = max(0, used)
    return {
        "limit": limit,
        "used": used,
        "remaining": max(0, limit - used),
        "week_start": week_start.isoformat(),
        "reset_at": reset_at.astimezone(tz).isoformat(),
        "timezone": tz.key,
    }


async def get_cancel_quota(
    session: AsyncSession, *, user_id: uuid.UUID, now: datetime | None = None
) -> dict[str, Any]:
    """Current Monday-to-Sunday allowance in the site's configured timezone.

    Args:
        session: database session.
        user_id: account whose allowance is read.
        now: injectable clock for boundary tests.

    Returns:
        dict[str, Any]: limit, used, remaining, week start and next reset.
    """
    tz = _tz()
    monday, _start, reset_at = _week_window(now)
    limit = await _quota_limit(session)
    used = int(
        await session.scalar(
            select(PaymentCancelUsage.used).where(
                PaymentCancelUsage.user_id == user_id,
                PaymentCancelUsage.week_start == monday,
            )
        )
        or 0
    )
    return _quota_payload(limit=limit, used=used, week_start=monday, reset_at=reset_at, tz=tz)


async def _load_owned_topup(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    out_trade_no: str,
    lock: bool = False,
) -> PaymentOrder:
    stmt = select(PaymentOrder).where(
        PaymentOrder.out_trade_no == out_trade_no,
        PaymentOrder.user_id == user_id,
        PaymentOrder.credits_amount > 0,
    )
    if lock:
        stmt = stmt.with_for_update()
    order = (await session.execute(stmt)).scalar_one_or_none()
    if order is None:
        raise NotFound("订单不存在", code=ErrorCode.NOT_FOUND)
    return order


def _blocked_reason(order: PaymentOrder, quota: dict[str, Any] | None) -> str | None:
    if order.status == PaymentOrderStatus.PAID:
        return "订单已支付，不能取消"
    if order.status == PaymentOrderStatus.CANCELLED:
        return None
    if order.channel != PaymentChannel.MANUAL:
        return "爱发电订单由平台支付流程处理，暂不支持自助取消"
    if order.status != PaymentOrderStatus.PENDING:
        return "当前订单状态不能取消"
    if quota is not None and quota["remaining"] <= 0:
        return "本周取消次数已用完，额度将在重置时间恢复"
    return None


async def cancel_preview(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    out_trade_no: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only eligibility and live quota used by the second confirmation."""
    order = await _load_owned_topup(session, user_id=user_id, out_trade_no=out_trade_no)
    quota = await get_cancel_quota(session, user_id=user_id, now=now)
    blocked = _blocked_reason(order, quota)
    will_consume = (
        order.status == PaymentOrderStatus.PENDING and order.channel == PaymentChannel.MANUAL
    )
    return {
        "out_trade_no": order.out_trade_no,
        "status": order.status.value,
        "channel": order.channel.value,
        "credits": order.credits_amount,
        "amount": str(order.amount),
        "title": order.title,
        "can_cancel": blocked is None and will_consume,
        "already_cancelled": order.status == PaymentOrderStatus.CANCELLED,
        "blocked_reason": blocked,
        "will_consume_quota": will_consume,
        "requires_manual_review": order.channel == PaymentChannel.MANUAL,
        "cancel_quota": quota,
    }


async def cancel_topup_order(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    out_trade_no: str,
    ip: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Cancel one own unpaid manual top-up, consuming a weekly chance once.

    The order is locked first, then one atomic upsert advances the weekly
    counter only while ``used < limit``. The order lock makes a concurrent
    admin confirmation and this cancellation mutually exclusive: whichever gets
    the row first wins, and the loser sees a terminal state.
    """
    order = await _load_owned_topup(session, user_id=user_id, out_trade_no=out_trade_no, lock=True)
    tz = _tz()
    monday, _start, reset_at = _week_window(now)
    if order.status == PaymentOrderStatus.CANCELLED:
        quota = await get_cancel_quota(session, user_id=user_id, now=now)
        return {
            "out_trade_no": order.out_trade_no,
            "status": order.status.value,
            "cancelled_at": order.cancelled_at.isoformat() if order.cancelled_at else None,
            "already_cancelled": True,
            "cancel_quota": quota,
        }
    if order.status == PaymentOrderStatus.PAID:
        raise Conflict("订单已支付，不能取消", code=ErrorCode.CONFLICT)
    if order.channel != PaymentChannel.MANUAL:
        raise BadRequest(
            "爱发电订单由平台支付流程处理，暂不支持自助取消",
            code=ErrorCode.BAD_REQUEST,
        )
    if order.status != PaymentOrderStatus.PENDING:
        raise Conflict("当前订单状态不能取消", code=ErrorCode.CONFLICT)
    limit = await _quota_limit(session)
    if limit <= 0:
        raise TooManyRequests("本周取消次数已用完，请到重置时间后再试", code=ErrorCode.RATE_LIMITED)
    statement = (
        pg_insert(PaymentCancelUsage)
        .values(id=uuid.uuid4(), user_id=user_id, week_start=monday, used=1)
        .on_conflict_do_update(
            index_elements=[PaymentCancelUsage.user_id, PaymentCancelUsage.week_start],
            set_={"used": PaymentCancelUsage.used + 1, "updated_at": func.now()},
            where=PaymentCancelUsage.used < limit,
        )
        .returning(PaymentCancelUsage.used)
    )
    used_after = await session.scalar(statement)
    if used_after is None:
        reset_local = reset_at.astimezone(tz)
        raise TooManyRequests(
            "本周取消次数已用完，额度将在 " + reset_local.strftime("%m月%d日 %H:%M") + " 恢复",
            code=ErrorCode.RATE_LIMITED,
        )
    cancelled_at = now or datetime.now(UTC)
    order.status = PaymentOrderStatus.CANCELLED
    order.cancelled_at = cancelled_at
    await session.flush()
    quota = _quota_payload(
        limit=limit,
        used=int(used_after),
        week_start=monday,
        reset_at=reset_at,
        tz=tz,
    )
    await write_audit(
        session,
        action=AuditAction.PAYMENT_CANCELLED,
        actor_user_id=user_id,
        target_type="payment_order",
        target_id=order.out_trade_no,
        ip=ip,
        detail={
            "reason": "user_cancel",
            "channel": order.channel.value,
            "product_id": order.product_id,
            "credits": order.credits_amount,
            "week_start": monday.isoformat(),
            "weekly_limit": limit,
            "used_after": int(used_after),
            "remaining": quota["remaining"],
        },
    )
    logger.info(
        "topup cancelled by buyer: order=%s used=%s/%s",
        order.out_trade_no,
        used_after,
        limit,
    )
    return {
        "out_trade_no": order.out_trade_no,
        "status": order.status.value,
        "cancelled_at": cancelled_at.isoformat(),
        "already_cancelled": False,
        "cancel_quota": quota,
    }
