"""Credits for the two paid PBL events: worked example and path review.

一切走 ``credit_service``，零新账本组件。两条纪律：

* **扣费与下发同事务**：示范解锁在一个事务里完成「锁钱包 → 查免费次数 → 判余额 →
  扣费 → 写解锁行」，提交之后才返回内容。任一步失败整体回滚，不存在「扣了没给」。
* **并发收敛**：先 ``SELECT … FOR UPDATE`` 锁住钱包行。双击、两个标签页同时点，
  第二个请求等到锁之后会看见已经存在的解锁行，直接免费返回。

学习闭环本身（预判、理思路、落子、提示、教练、交付、重做、复习）永不进入本模块。
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, Conflict, PblTrialLimit
from app.models.credit import CreditAccount, CreditTransaction
from app.models.pbl import PblL4Unlock, PblMicro, PblPath, PblPathReview
from app.models.user import User
from app.services import credit_service
from app.services.config_service import get_config

__all__ = [
    "DEFAULT_PRICES",
    "REVIEW_CAP",
    "charge_feature",
    "demo_offer",
    "feature_price",
    "finish_review",
    "free_demo_quota",
    "open_review",
    "prices",
    "unlock_demo",
]

logger = logging.getLogger("kbsite.pbl.billing")

DEFAULT_PRICES: Final[dict[str, int]] = {
    "start": 0,
    "predict": 0,
    "thread_check": 0,
    "step_check": 0,
    "hint": 0,
    "coach": 0,
    "step_answer": 0,
    "delivery": 0,
    "retry": 0,
    "l4_demo": 3,
    "path_review": 12,
    "card_draft": 8,
}
DEFAULT_FREE_DEMOS: Final[int] = 2
#: 同一路径最多评审几次（防滥用硬顶）。
REVIEW_CAP: Final[int] = 3
#: 生成中断超过这个时间的评审视为失败，下次进入时自动退款。
_REVIEW_STALE: Final[timedelta] = timedelta(minutes=10)


async def prices(session: AsyncSession) -> dict[str, int]:
    """The effective price list; bad values fall back per key, not wholesale."""
    raw = await get_config(session, "pbl_credit_prices", default=None)
    table = dict(DEFAULT_PRICES)
    if isinstance(raw, dict):
        for key in table:
            value = raw.get(key)
            if isinstance(value, int | float) and not isinstance(value, bool) and value >= 0:
                table[key] = min(int(value), 10_000)
    return table


async def feature_price(session: AsyncSession, feature: str) -> int:
    """Effective price for one PBL feature; unknown features are free."""
    return int((await prices(session)).get(feature, 0))


async def free_demo_quota(session: AsyncSession) -> int:
    """How many distinct micros an account may unlock for free."""
    raw = await get_config(session, "pbl_free_demos", default=DEFAULT_FREE_DEMOS)
    try:
        return max(0, min(1000, int(raw)))
    except (TypeError, ValueError):
        return DEFAULT_FREE_DEMOS


async def _free_used(session: AsyncSession, user_id: uuid.UUID) -> int:
    """Distinct micros already unlocked for free (rows are never purged)."""
    return int(
        await session.scalar(
            select(func.count())
            .select_from(PblL4Unlock)
            .where(PblL4Unlock.user_id == user_id, PblL4Unlock.free.is_(True))
        )
        or 0
    )


async def _existing_unlock(
    session: AsyncSession, user_id: uuid.UUID, micro_id: uuid.UUID
) -> PblL4Unlock | None:
    return (
        await session.execute(
            select(PblL4Unlock).where(
                PblL4Unlock.user_id == user_id, PblL4Unlock.micro_id == micro_id
            )
        )
    ).scalar_one_or_none()


async def demo_offer(
    session: AsyncSession, *, user_id: uuid.UUID, micro: PblMicro
) -> dict[str, Any]:
    """What the unlock button should say, without moving any money."""
    if await _existing_unlock(session, user_id, micro.id) is not None:
        return {"unlocked": True, "price": 0, "free_left": 0}
    price = (await prices(session))["l4_demo"]
    left = max(0, await free_demo_quota(session) - await _free_used(session, user_id))
    return {"unlocked": False, "price": price, "free_left": left}


async def _lock_wallet(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Serialise every paid PBL action of one account."""
    await credit_service.get_or_create_account(session, user_id=user_id)
    await session.execute(
        select(CreditAccount)
        .where(CreditAccount.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def _charge(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    amount: int,
    reason: str,
    ref_key: str,
    detail: dict[str, Any],
    what: str,
) -> None:
    """Check affordability and spend; insufficient funds become 40314."""
    if amount <= 0:
        return
    try:
        await credit_service.can_afford(session, user_id=user_id, amount=amount)
    except BadRequest as exc:
        info = exc.detail if isinstance(exc.detail, dict) else {}
        monthly = info.get("reason") == "monthly_exhausted"
        why = "本月 Credits 用量已达上限" if monthly else f"余额 {info.get('balance', 0)}"
        raise PblTrialLimit(
            f"{what}需要 {amount} Credits，{why}。"
            "补充 Credits 后可继续，已提交的学习进度不会丢失。",
            detail=info,
        ) from exc
    moved = await credit_service.spend(
        session, user_id=user_id, amount=amount, reason=reason, ref_key=ref_key, detail=detail
    )
    if not moved:
        # 同一 ref_key 已经扣过却没有对应的解锁/评审行：只可能是并发竞态，重试即可。
        raise Conflict("刚才的请求还在处理，请再点一次")


async def charge_feature(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    feature: str,
    ref_key: str,
    detail: dict[str, Any] | None = None,
    what: str | None = None,
) -> int:
    """Charge one PBL action at the operator-configured price.

    Zero-priced actions are a no-op. A stable ``ref_key`` makes repeat calls
    idempotent, so a double click or reload never charges twice for the same
    step/reveal.
    """
    amount = await feature_price(session, feature)
    if amount <= 0:
        return 0
    await _lock_wallet(session, user_id)
    existing = await session.scalar(
        select(CreditTransaction.id).where(
            CreditTransaction.user_id == user_id,
            CreditTransaction.ref_key == ref_key,
        )
    )
    if existing is not None:
        return 0
    await _charge(
        session,
        user_id=user_id,
        amount=amount,
        reason=f"pbl_{feature}",
        ref_key=ref_key,
        detail={"feature": feature, **(detail or {})},
        what=what or f"这一步（{feature}）",
    )
    return amount


async def unlock_demo(session: AsyncSession, *, user: User, micro: PblMicro) -> PblL4Unlock:
    """Unlock the similar-problem walkthrough, charging at most once.

    The caller commits; nothing may be returned to the client before that.

    Raises:
        PblTrialLimit: free quota used up and the wallet cannot pay.
    """
    await _lock_wallet(session, user.id)
    existing = await _existing_unlock(session, user.id, micro.id)
    if existing is not None:
        return existing
    price = (await prices(session))["l4_demo"]
    free = price > 0 and await _free_used(session, user.id) < await free_demo_quota(session)
    cost = 0 if free else price
    await _charge(
        session,
        user_id=user.id,
        amount=cost,
        reason="pbl_l4_demo",
        ref_key=f"pbl:{user.id}:{micro.id}:l4:1",
        detail={"micro": micro.code, "title": micro.title},
        what="这道相似题的完整示范",
    )
    row = PblL4Unlock(user_id=user.id, micro_id=micro.id, free=free, credits=cost)
    session.add(row)
    await session.flush()
    return row


async def _refund(session: AsyncSession, row: PblPathReview) -> None:
    """Give back what one failed review actually cost (idempotent)."""
    if row.credits > 0:
        await credit_service.grant(
            session,
            user_id=row.user_id,
            amount=row.credits,
            reason="refund",
            ref_key=f"pbl:{row.user_id}:{row.path_id}:review:{row.seq}:refund",
            detail={"kind": "pbl_path_review"},
        )
    row.status = "failed"
    await session.flush()


async def open_review(session: AsyncSession, *, user: User, path: PblPath) -> PblPathReview:
    """Charge for one path review and reserve its row (先扣后发).

    The caller commits before calling the model, then settles the row through
    :func:`finish_review`. A worker that dies in between leaves a ``pending`` row;
    the next visit refunds it here.

    Raises:
        Conflict: another review of this path is still being written.
        BadRequest: the per-path ceiling is reached.
        PblTrialLimit: the wallet cannot pay.
    """
    await _lock_wallet(session, user.id)
    rows = (
        (
            await session.execute(
                select(PblPathReview)
                .where(PblPathReview.user_id == user.id, PblPathReview.path_id == path.id)
                .order_by(PblPathReview.seq)
            )
        )
        .scalars()
        .all()
    )
    now = datetime.now(UTC)
    for row in rows:
        if row.status != "pending":
            continue
        if now - row.created_at < _REVIEW_STALE:
            raise Conflict("这条路径的评审正在生成，请稍等片刻")
        await _refund(session, row)
    if sum(1 for row in rows if row.status == "done") >= REVIEW_CAP:
        raise BadRequest(f"每条路径最多评审 {REVIEW_CAP} 次，之前的评审都可以随时回看")
    cost = (await prices(session))["path_review"]
    seq = max((row.seq for row in rows), default=0) + 1
    await _charge(
        session,
        user_id=user.id,
        amount=cost,
        reason="pbl_path_review",
        ref_key=f"pbl:{user.id}:{path.id}:review:{seq}",
        detail={"path": path.code, "title": path.title},
        what="路径结项评审",
    )
    review = PblPathReview(user_id=user.id, path_id=path.id, seq=seq, credits=cost)
    session.add(review)
    await session.flush()
    return review


async def finish_review(session: AsyncSession, review: PblPathReview, content_md: str) -> bool:
    """Settle a reserved review: store the text, or refund when it is empty."""
    if content_md:
        review.content_md = content_md
        review.status = "done"
        await session.flush()
        return True
    await _refund(session, review)
    return False
