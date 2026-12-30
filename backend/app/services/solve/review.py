"""v4.5.0 错题本：两种改错怎么串起来、怎么按遗忘规律重做.

学习设计（为什么这样排）：

* **改自己的错是主线**。错题来自学生自己的作答：交卷时还错着的步骤，和写错后当场改对的步骤
  （``self_fixed``）。订正完不算完：隔 1 天、3 天、7 天各重做一次（三台阶从头来），三轮都
  自己做对才算掌握。靠「AI 填写」订正的那一轮不算数，一天后再来。当场改对的错第一次就排在
  一天后，免得当天错题本被刷满。
* **找 AI 造的错用来练辨别**。学生自己的错能认出类别时（``classify_own_error``），找茬题优先
  造同一类错：自己栽过的坑，换一道题再认一次，能不能一眼看出来。认不出类别时按固定顺序出。
* 找茬题本身不排复习：它是练眼力的，记忆靠自己的错题来巩固。

零模型调用；只读写 ``solve_error_items`` 的四个新列（0058）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import SolveErrorSource
from app.models.solve import SolveErrorItem
from app.services.solve.concept_perturb import RULE_LABELS

__all__ = [
    "REVIEW_INTERVALS",
    "REVIEW_ROUNDS",
    "on_corrected",
    "review_projection",
    "review_summary",
    "weak_rules",
]

#: 第 n 轮复习距上一次订正的天数。
REVIEW_INTERVALS: Final[tuple[int, ...]] = (1, 3, 7)
#: 满几轮算掌握。
REVIEW_ROUNDS: Final[int] = len(REVIEW_INTERVALS)


def _now() -> datetime:
    return datetime.now(UTC)


def on_corrected(item: SolveErrorItem, *, assisted: bool, now: datetime | None = None) -> None:
    """订正通过之后排下一次重做（只排学生自己的错）.

    * 第一次订正：一天后复习；
    * 复习时自己做对：轮数 +1，排下一档；满 3 轮掌握，不再排；
    * 复习时靠 AI 填写：轮数不变，一天后再来。
    """
    if item.source != SolveErrorSource.ATTEMPT:
        return
    now = now or _now()
    first_time = item.review_due_at is None and item.review_round == 0
    if first_time:
        item.review_due_at = now + timedelta(days=REVIEW_INTERVALS[0])
        return
    if item.review_round >= REVIEW_ROUNDS:
        item.review_due_at = None
        return
    if item.review_due_at is not None and item.review_due_at > now:
        # 还没到复习时间就重做：多练不扣分，但不算一轮，原定的复习时间不变。
        return
    if assisted:
        item.review_due_at = now + timedelta(days=REVIEW_INTERVALS[0])
        return
    item.review_round += 1
    if item.review_round >= REVIEW_ROUNDS:
        item.review_due_at = None
    else:
        item.review_due_at = now + timedelta(days=REVIEW_INTERVALS[item.review_round])


def review_projection(item: SolveErrorItem, *, now: datetime | None = None) -> dict[str, Any]:
    """学生端看到的复习信息（不含任何判定依据，V-F3 不变）."""
    now = now or _now()
    due = item.review_due_at
    return {
        "error_rule": item.error_rule,
        "error_label": RULE_LABELS.get(item.error_rule or "", None),
        "self_fixed": bool(item.self_fixed),
        "review_round": int(item.review_round or 0),
        "review_rounds": REVIEW_ROUNDS,
        "review_due_at": due.isoformat() if due is not None else None,
        "review_due": due is not None and due <= now,
        "mastered": item.source == SolveErrorSource.ATTEMPT
        and int(item.review_round or 0) >= REVIEW_ROUNDS,
    }


async def weak_rules(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID | None = None,
    limit: int = 5,
) -> list[tuple[str, int]]:
    """学生自己还没掌握的错，按类别计数，多的在前."""
    stmt = (
        select(SolveErrorItem.error_rule, func.count())
        .where(
            SolveErrorItem.user_id == user_id,
            SolveErrorItem.deleted_at.is_(None),
            SolveErrorItem.source == SolveErrorSource.ATTEMPT,
            SolveErrorItem.error_rule.is_not(None),
            SolveErrorItem.review_round < REVIEW_ROUNDS,
        )
        .group_by(SolveErrorItem.error_rule)
        .order_by(func.count().desc(), SolveErrorItem.error_rule)
        .limit(limit)
    )
    if space_id is not None:
        stmt = stmt.where(SolveErrorItem.space_id == space_id)
    rows = (await session.execute(stmt)).all()
    return [(str(rule), int(count)) for rule, count in rows]


async def review_summary(
    session: AsyncSession, *, user_id: uuid.UUID, space_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """错题本顶部的一行：今天该重做几道、已掌握几道、常犯的错."""
    now = _now()
    base = [
        SolveErrorItem.user_id == user_id,
        SolveErrorItem.deleted_at.is_(None),
        SolveErrorItem.source == SolveErrorSource.ATTEMPT,
    ]
    if space_id is not None:
        base.append(SolveErrorItem.space_id == space_id)
    due = await session.scalar(
        select(func.count()).where(
            *base, SolveErrorItem.review_due_at.is_not(None), SolveErrorItem.review_due_at <= now
        )
    )
    mastered = await session.scalar(
        select(func.count()).where(*base, SolveErrorItem.review_round >= REVIEW_ROUNDS)
    )
    total = await session.scalar(select(func.count()).where(*base))
    weak = await weak_rules(session, user_id=user_id, space_id=space_id)
    return {
        "due": int(due or 0),
        "mastered": int(mastered or 0),
        "own_total": int(total or 0),
        "weak": [
            {"rule": rule, "label": RULE_LABELS.get(rule, rule), "count": count}
            for rule, count in weak
        ],
    }
