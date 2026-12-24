"""Credits: balance, idempotent ledger writes, and feature pricing (v1.4).

The contract every feature must use
-----------------------------------
* :func:`grant` to add Credits (signup, purchase, admin promo).
* :func:`spend` to consume them, with a ``ref_key`` that makes a repeated call a
  no-op rather than a second charge.
* :func:`price_for` to ask what a feature costs, instead of hard-coding numbers.

Nothing else should touch ``CreditAccount.balance`` directly. The balance is a
cache of the append-only ledger; a direct write would silently break the
reconciliation invariant that makes disputes answerable.

Why spending is refused rather than allowed to overdraw
------------------------------------------------------
A negative balance would mean the platform did work it cannot bill for, and the
user would see a debt they never agreed to. Callers check affordability first
(:func:`can_afford`) and get a plain-language refusal; the ledger never goes
below zero.

Monthly ceiling in Credits, not pages
-------------------------------------
v1.3's anti-congestion cap counted pages. Expressing it in Credits means the same
ceiling automatically governs every future paid feature, which is the whole point
of having a currency.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, ErrorCode
from app.models.credit import (
    DEFAULT_CREDITS_PER_PAGE,
    DEFAULT_SIGNUP_CREDITS,
    CreditAccount,
    CreditTransaction,
)
from app.services.config_service import get_config

__all__ = [
    "DEFAULT_AI_CHART_PRICE",
    "DEFAULT_SOLVE_CORRECTION_PRICE",
    "DEFAULT_SOLVE_PRACTICE_PRICE",
    "FEATURE_AI_CHART",
    "FEATURE_INTERACTIVE",
    "FEATURE_PARSE_PAGE",
    "FEATURE_SOLVE_CORRECTION",
    "FEATURE_SOLVE_PRACTICE",
    "CreditView",
    "can_afford",
    "credit_view",
    "get_or_create_account",
    "grant",
    "list_transactions",
    "pages_affordable",
    "price_for",
    "rate_table",
    "refund_job_parse",
    "spend",
]

#: Feature identifiers. Prices are config-driven so a new feature needs no code
#: change to be priced — only a config key and a row in the rate table.
FEATURE_PARSE_PAGE: Final[str] = "parse_page"
#: One generated interactive learning diagram (v2.4.0). Priced high enough for
#: two capped structured-output attempts; failures are refunded in full.
FEATURE_AI_CHART: Final[str] = "ai_chart"

#: V3.6.0 笔记里的可交互 HTML 模块；默认价按最坏成本与目标毛利算出（见 ai_chart_service）。
FEATURE_INTERACTIVE: Final[str] = "interactive_html"
DEFAULT_INTERACTIVE_PRICE: Final[int] = 140
DEFAULT_AI_CHART_PRICE: Final[int] = 70
#: One newly generated solve problem (v3.2.0). Prices cover the complete
#: generation pipeline (sampling, composition, validation, repair and pool
#: failover); the conservative cost guardrail is in ``solve.billing``.
FEATURE_SOLVE_PRACTICE: Final[str] = "solve_practice_generate"
FEATURE_SOLVE_CORRECTION: Final[str] = "solve_correction_generate"
FEATURE_SOLVE_INK: Final[str] = "solve_ink"
DEFAULT_SOLVE_PRACTICE_PRICE: Final[int] = 170
DEFAULT_SOLVE_CORRECTION_PRICE: Final[int] = 130

#: Default monthly ceiling in Credits: 500 pages x 10 = the v1.3 monthly cap.
DEFAULT_MONTHLY_CREDITS: Final[int] = 5000


def _month_key() -> str:
    """Current month as ``YYYY-MM`` (the ceiling's bucket)."""
    return datetime.now(UTC).strftime("%Y-%m")


@dataclass(frozen=True, slots=True)
class CreditView:
    """What the UI shows about a wallet.

    Attributes:
        balance: Credits available now.
        granted_total: Credits ever granted.
        spent_total: Credits ever spent.
        month_spent: Credits spent this month.
        month_cap: monthly ceiling in Credits.
        month_remaining: usable this month (min of balance and ceiling headroom).
        credits_per_page: exchange rate, so the UI can show pages too.
        pages_remaining: balance expressed in whole pages.
        pages_month_remaining: this month's headroom in whole pages.
    """

    balance: int
    granted_total: int
    spent_total: int
    month_spent: int
    month_cap: int
    month_remaining: int
    credits_per_page: int
    pages_remaining: int
    pages_month_remaining: int

    def as_dict(self) -> dict[str, int]:
        """Wire shape."""
        return {
            "balance": self.balance,
            "granted_total": self.granted_total,
            "spent_total": self.spent_total,
            "month_spent": self.month_spent,
            "month_cap": self.month_cap,
            "month_remaining": self.month_remaining,
            "credits_per_page": self.credits_per_page,
            "pages_remaining": self.pages_remaining,
            "pages_month_remaining": self.pages_month_remaining,
        }


async def credits_per_page(session: AsyncSession) -> int:
    """The configured page→Credit rate (always at least 1)."""
    raw = await get_config(
        session, "credits_per_page", default=DEFAULT_CREDITS_PER_PAGE
    )
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_CREDITS_PER_PAGE


async def monthly_cap(session: AsyncSession) -> int:
    """The configured monthly ceiling in Credits."""
    raw = await get_config(
        session, "credits_monthly_cap", default=DEFAULT_MONTHLY_CREDITS
    )
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_MONTHLY_CREDITS


async def get_or_create_account(
    session: AsyncSession, *, user_id: uuid.UUID
) -> CreditAccount:
    """Fetch the wallet, granting the signup allowance on first use.

    The grant is snapshotted at creation: raising the config default later must
    not silently rewrite what existing users were promised.

    Args:
        session: database session.
        user_id: owner.

    Returns:
        CreditAccount: the row, flushed but not committed.
    """
    row = (
        await session.execute(
            select(CreditAccount).where(CreditAccount.user_id == user_id)
        )
    ).scalar_one_or_none()
    if row is not None:
        return row
    raw = await get_config(
        session, "credits_signup_grant", default=DEFAULT_SIGNUP_CREDITS
    )
    try:
        signup = max(0, int(raw))
    except (TypeError, ValueError):
        signup = DEFAULT_SIGNUP_CREDITS
    row = CreditAccount(
        user_id=user_id,
        balance=0,
        granted_total=0,
        spent_total=0,
        month_spent=0,
        month_key=_month_key(),
    )
    session.add(row)
    await session.flush()
    if signup:
        await grant(
            session,
            user_id=user_id,
            amount=signup,
            reason="signup_grant",
            ref_key="signup",
            detail={"credits": signup},
        )
    return row


def _roll_month(row: CreditAccount) -> None:
    """Reset the monthly counter when the stored month is stale."""
    current = _month_key()
    if row.month_key != current:
        row.month_key = current
        row.month_spent = 0


async def credit_view(session: AsyncSession, *, user_id: uuid.UUID) -> CreditView:
    """Compute the wallet view, including the page equivalents.

    Args:
        session: database session.
        user_id: owner.

    Returns:
        CreditView: balance, ceiling and both page conversions.
    """
    row = await get_or_create_account(session, user_id=user_id)
    _roll_month(row)
    rate = await credits_per_page(session)
    cap = await monthly_cap(session)
    month_left = max(0, cap - row.month_spent)
    usable = min(row.balance, month_left)
    return CreditView(
        balance=row.balance,
        granted_total=row.granted_total,
        spent_total=row.spent_total,
        month_spent=row.month_spent,
        month_cap=cap,
        month_remaining=usable,
        credits_per_page=rate,
        pages_remaining=row.balance // rate,
        pages_month_remaining=usable // rate,
    )


async def grant(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    amount: int,
    reason: str,
    ref_key: str,
    detail: dict[str, Any] | None = None,
) -> bool:
    """Add Credits, idempotently.

    Args:
        session: database session.
        user_id: owner.
        amount: positive Credits to add.
        reason: machine code for the ledger.
        ref_key: idempotency key (order number, ``signup``, admin action id…).
        detail: context stored on the ledger row.

    Returns:
        bool: True when this call moved money, False when ``ref_key`` was already
        applied. A payment callback delivered twice therefore grants once.
    """
    if amount <= 0:
        return False
    row = await get_or_create_account(session, user_id=user_id)
    _roll_month(row)
    existing = await session.scalar(
        select(CreditTransaction.id).where(
            CreditTransaction.user_id == user_id,
            CreditTransaction.ref_key == ref_key,
        )
    )
    if existing is not None:
        return False
    row.balance += amount
    row.granted_total += amount
    session.add(
        CreditTransaction(
            user_id=user_id,
            delta=amount,
            balance_after=row.balance,
            reason=reason,
            ref_key=ref_key,
            detail=detail or {},
        )
    )
    try:
        await session.flush()
    except IntegrityError:
        # A concurrent delivery won the race; the unique constraint is the real
        # guarantee, the SELECT above is only an optimisation.
        await session.rollback()
        return False
    return True


async def can_afford(
    session: AsyncSession, *, user_id: uuid.UUID, amount: int
) -> CreditView:
    """Refuse a spend that would overdraw or breach the monthly ceiling.

    Args:
        session: database session.
        user_id: owner.
        amount: Credits required.

    Returns:
        CreditView: the wallet at check time.

    Raises:
        BadRequest: insufficient balance or monthly headroom. The two cases are
        distinguished because the remedies differ (buy more vs wait for next month).
    """
    view = await credit_view(session, user_id=user_id)
    if amount <= 0:
        return view
    rate = view.credits_per_page
    if view.balance < amount:
        raise BadRequest(
            f"Credits 不足：本次需要 {amount} Credits，余额 {view.balance}。"
            "已建好的书籍仍可正常使用，可在「订阅」中补充 Credits。",
            code=ErrorCode.BAD_REQUEST,
            detail={"reason": "credits_exhausted", **view.as_dict()},
        )
    if view.month_remaining < amount:
        raise BadRequest(
            f"本月用量已达上限：本次需要 {amount} Credits（约 {amount // rate} 页），"
            f"本月还可用 {view.month_remaining}。可下月再试，或先处理页数较少的文档。",
            code=ErrorCode.BAD_REQUEST,
            detail={"reason": "monthly_exhausted", **view.as_dict()},
        )
    return view


async def spend(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    amount: int,
    reason: str,
    ref_key: str,
    detail: dict[str, Any] | None = None,
) -> bool:
    """Consume Credits, idempotently.

    Callers must check :func:`can_afford` first; this function does not re-check
    affordability so that a retry of an already-charged unit stays a no-op even
    after the balance has since dropped. The balance clamps to zero and the
    ledger row records the ACTUAL deduction (like :func:`adjust`), keeping the
    "balance == sum(delta)" invariant true even for a clamped spend.

    Args:
        session: database session.
        user_id: owner.
        amount: positive Credits to consume.
        reason: machine code for the ledger.
        ref_key: idempotency key — for parsing, ``job:{job_id}:part:{index}``, so
            a retry never charges the same part twice.
        detail: context stored on the ledger row.

    Returns:
        bool: True when this call moved money, False when already applied.
    """
    if amount <= 0:
        return False
    row = await get_or_create_account(session, user_id=user_id)
    _roll_month(row)
    existing = await session.scalar(
        select(CreditTransaction.id).where(
            CreditTransaction.user_id == user_id,
            CreditTransaction.ref_key == ref_key,
        )
    )
    if existing is not None:
        return False
    # Clamp to zero, but record the ACTUAL deduction in the ledger (not the
    # nominal amount) so the "balance == sum(delta)" invariant survives a
    # mid-spend clamp — the same discipline :func:`adjust` already follows.
    # ``spent_total``/``month_spent`` keep counting the nominal request, since
    # they are usage counters, not the append-only ledger.
    new_balance = max(0, row.balance - amount)
    applied = row.balance - new_balance
    row.balance = new_balance
    row.spent_total += amount
    row.month_spent += amount
    session.add(
        CreditTransaction(
            user_id=user_id,
            delta=-applied,
            balance_after=row.balance,
            reason=reason,
            ref_key=ref_key,
            detail=detail or {},
        )
    )
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        return False
    return True


async def adjust(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    delta: int,
    reason: str,
    ref_key: str,
    detail: dict[str, Any] | None = None,
) -> bool:
    """Admin adjustment of a wallet, positive or negative (v1.6 需求11).

    与 :func:`grant` / :func:`spend` 同一幂等纪律，但**不**把扣减计入
    ``month_spent``（人工调整不是用量，不该挤占月上限）。负向调整夹到 0，
    流水 ``delta`` 记真实变动量，保证「余额 == 流水之和」不变量。

    Args:
        session: database session.
        user_id: owner.
        delta: signed Credits change; 0 is a no-op.
        reason: machine code for the ledger.
        ref_key: idempotency key.
        detail: context stored on the ledger row.

    Returns:
        bool: True when this call moved money, False when no-op or already applied.
    """
    if delta == 0:
        return False
    row = await get_or_create_account(session, user_id=user_id)
    _roll_month(row)
    existing = await session.scalar(
        select(CreditTransaction.id).where(
            CreditTransaction.user_id == user_id,
            CreditTransaction.ref_key == ref_key,
        )
    )
    if existing is not None:
        return False
    new_balance = max(0, row.balance + delta)
    applied = new_balance - row.balance
    if applied == 0:
        return False
    row.balance = new_balance
    if applied > 0:
        row.granted_total += applied
    session.add(
        CreditTransaction(
            user_id=user_id,
            delta=applied,
            balance_after=row.balance,
            reason=reason,
            ref_key=ref_key,
            detail=detail or {},
        )
    )
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        return False
    return True


async def refund_job_parse(
    session: AsyncSession, *, user_id: uuid.UUID, job_id: uuid.UUID, epoch: int = 0
) -> bool:
    """Refund the Credits actually deducted for one self-build job, idempotently.

    The "失败不扣" promise: when a build fails after its pages were parsed and
    charged, give those Credits back. The refund is the NET amount the ledger
    moved — the sum of this job's ``parse_spend`` rows (whose ``delta`` records
    the ACTUAL deduction, so a mid-spend clamp-to-zero is honoured) minus every
    refund already issued for the job. v2.0.0: retry epochs re-charge finished
    parts under ``r{n}`` keys, so a second failure refunds only what the retry
    actually charged — never the earlier, already-refunded attempt. Each epoch
    gets its own ``refund`` ledger row, keeping repeated triggers (task failure
    + watchdog + crash handler) within one epoch a no-op.

    Args:
        session: database session.
        user_id: owner.
        job_id: the job whose parse charges are refunded.
        epoch: retry round of the failing attempt (0 = first run / legacy key).

    Returns:
        bool: True when this call moved money, False when nothing was charged or
        the job was already refunded.
    """
    prefix = f"job:{job_id}:"
    refund_key = f"{prefix}refund" if epoch <= 0 else f"{prefix}r{epoch}:refund"
    row = await get_or_create_account(session, user_id=user_id)
    _roll_month(row)
    existing = await session.scalar(
        select(CreditTransaction.id).where(
            CreditTransaction.user_id == user_id,
            CreditTransaction.ref_key == refund_key,
        )
    )
    if existing is not None:
        return False
    # Every ``spend`` row records its ACTUAL (clamp-aware) deduction in ``delta``
    # (see :func:`spend`), so the refundable amount is the sum of this job's
    # parse charges minus refunds already issued — never a clamped spend's
    # nominal amount, and never money given back twice across retry epochs.
    spent = int(
        await session.scalar(
            select(func.coalesce(func.sum(-CreditTransaction.delta), 0)).where(
                CreditTransaction.user_id == user_id,
                CreditTransaction.reason == "parse_spend",
                CreditTransaction.ref_key.startswith(prefix),
            )
        )
        or 0
    )
    refunded_before = int(
        await session.scalar(
            select(func.coalesce(func.sum(CreditTransaction.delta), 0)).where(
                CreditTransaction.user_id == user_id,
                CreditTransaction.reason == "refund",
                CreditTransaction.ref_key.startswith(prefix),
            )
        )
        or 0
    )
    total = spent - refunded_before
    if total <= 0:
        return False
    row.balance += total
    session.add(
        CreditTransaction(
            user_id=user_id,
            delta=total,
            balance_after=row.balance,
            reason="refund",
            ref_key=refund_key,
            detail={"job_id": str(job_id), "credits": total},
        )
    )
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        return False
    return True


async def price_for(session: AsyncSession, *, feature: str, units: int = 1) -> int:
    """What a feature costs in Credits.

    Args:
        session: database session.
        feature: feature identifier (currently ``parse_page``).
        units: how many units (pages, turns…).

    Returns:
        int: total Credits. Unknown features cost 0 — a new feature must be
        deliberately priced rather than silently billed at a guessed rate.
    """
    if units <= 0:
        return 0
    if feature == FEATURE_PARSE_PAGE:
        return await credits_per_page(session) * units
    if feature == FEATURE_AI_CHART:
        raw = await get_config(
            session, "ai_chart_price_credits", default=DEFAULT_AI_CHART_PRICE
        )
        try:
            return max(1, min(10_000, int(raw))) * units
        except (TypeError, ValueError):
            return DEFAULT_AI_CHART_PRICE * units
    if feature == FEATURE_INTERACTIVE:
        raw = await get_config(
            session, "interactive_price_credits", default=DEFAULT_INTERACTIVE_PRICE
        )
        try:
            return max(1, min(10_000, int(raw))) * units
        except (TypeError, ValueError):
            return DEFAULT_INTERACTIVE_PRICE * units
    if feature in (FEATURE_SOLVE_PRACTICE, FEATURE_SOLVE_CORRECTION):
        from app.services.solve import billing

        mode = "practice" if feature == FEATURE_SOLVE_PRACTICE else "correction"
        return (await billing.configured_price(session, mode)) * units
    return 0


async def pages_affordable(session: AsyncSession, *, user_id: uuid.UUID) -> int:
    """How many whole pages the wallet can parse right now."""
    view = await credit_view(session, user_id=user_id)
    return view.pages_month_remaining


async def rate_table(session: AsyncSession) -> list[dict[str, Any]]:
    """The published price list, shown verbatim in the subscription page.

    Returns:
        list[dict[str, Any]]: one row per feature with its Credit price and a
        plain-language unit. This is the "页数与积分对照关系" the operator asked
        to be written out explicitly.
    """
    from app.services.pbl.billing import free_demo_quota
    from app.services.pbl.billing import prices as pbl_prices
    from app.services.solve.ink_billing import ink_price

    rate = await credits_per_page(session)
    pbl = await pbl_prices(session)
    free_demos = await free_demo_quota(session)
    return [
        {
            "feature": FEATURE_PARSE_PAGE,
            "label": "PDF 自动建库",
            "unit": "每解析成功 1 页",
            "credits": rate,
            "note": "只按解析成功的页数计费；解析失败与重试不扣 Credits。",
        },
        {
            "feature": "reading",
            "label": "阅读 / 搜索 / 知识图谱",
            "unit": "不限次",
            "credits": 0,
            "note": "永久授权包含，永不消耗 Credits。",
        },
        {
            "feature": "quiz_feynman",
            "label": "命题测验 / 费曼讲解 / 我的学习",
            "unit": "不限次",
            "credits": 0,
            "note": "永久授权包含，永不消耗 Credits。",
        },
        {
            "feature": "pbl_loop",
            "label": "微项目学习",
            "unit": "不限次",
            "credits": 0,
            "note": "三幕学习、分级提示、教练提问、重做与复习永远免费。",
        },
        {
            "feature": "pbl_l4_demo",
            "label": "微项目 · 相似题完整示范",
            "unit": "每个微项目解锁 1 次",
            "credits": pbl["l4_demo"],
            "note": f"前 {free_demos} 个微项目免费；解锁后永久可看，重做不再收。",
        },
        {
            "feature": "pbl_path_review",
            "label": "学习路径 · 结项评审",
            "unit": "每次",
            "credits": pbl["path_review"],
            "note": "按四项标准点评整条路径；生成失败自动退回。",
        },
        {
            "feature": FEATURE_AI_CHART,
            "label": "AI 生图演示 · 学习图解",
            "unit": "每张图",
            "credits": await price_for(session, feature=FEATURE_AI_CHART),
            "note": "生成后可反复交互查看；生成失败自动退回，再次查看不重复收费。",
        },
        {
            "feature": FEATURE_INTERACTIVE,
            "label": "笔记 · AI 生成可交互模块",
            "unit": "每个模块",
            "credits": await price_for(session, feature=FEATURE_INTERACTIVE),
            "note": "把抽象内容做成能动手操作的小页面；生成失败自动退回，自己写的 HTML 不收费。",
        },
        {
            "feature": FEATURE_SOLVE_PRACTICE,
            "label": "大题陪写 · AI 生成一道大题",
            "unit": "每道（成功生成）",
            "credits": await price_for(session, feature=FEATURE_SOLVE_PRACTICE),
            "note": (
                "含书内资料采样、整题命制、校验与失败重试的完整模型调用；"
                "仅新建题目时按次扣费，生成失败不扣。试用额度内免费。"
            ),
        },
        {
            "feature": FEATURE_SOLVE_CORRECTION,
            "label": "改错题 · AI 命制一道错题",
            "unit": "每道（成功命制）",
            "credits": await price_for(session, feature=FEATURE_SOLVE_CORRECTION),
            "note": (
                "含自动命制与 AI 兜底整题命制的完整流程；复用已有错题不重复扣，"
                "生成失败不扣。试用额度内免费。"
            ),
        },
        {
            "feature": FEATURE_SOLVE_INK,
            "label": "手写公式识别",
            "unit": "每次（成功识别）",
            "credits": await ink_price(session),
            "note": "没认出来或识别失败不扣；认出后点选修改不再收费。试用期共 3 次，同样计费。",
        },
    ]


async def list_transactions(
    session: AsyncSession, *, user_id: uuid.UUID, limit: int = 50
) -> list[dict[str, Any]]:
    """Recent ledger rows for the user's own history view.

    Args:
        session: database session.
        user_id: owner.
        limit: page size.

    Returns:
        list[dict[str, Any]]: newest first.
    """
    rows = (
        (
            await session.execute(
                select(CreditTransaction)
                .where(CreditTransaction.user_id == user_id)
                .order_by(CreditTransaction.created_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "delta": r.delta,
            "balance_after": r.balance_after,
            "reason": r.reason,
            "detail": r.detail,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
