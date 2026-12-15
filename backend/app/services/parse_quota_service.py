"""Parse allowance and MinerU token scheduling (v1.3).

Two decisions the operator made, encoded here
---------------------------------------------
1. **Lifetime pool + monthly ceiling**, not a monthly reset. Permanent activation
   codes cost the buyer a fixed 18.80 CNY once; a monthly-resetting allowance
   would keep costing the operator money forever. The lifetime pool bounds the
   liability; the monthly ceiling only prevents one account from draining
   MinerU's shared daily priority budget.
2. **Only successful pages are charged.** A failed parse (congestion, upstream
   error, expired token) costs the user nothing, so the retry button the operator
   asked for is never a penalty.

Why the month rolls over on write instead of via cron
-----------------------------------------------------
Whichever request notices a stale ``month_key`` resets the counter inside its own
transaction. A scheduled job would be one more moving part on a 2GB single-worker
box, and it would leave a window where the counter is wrong. Same pattern for the
token pool's ``day_key``.

Token scheduling: congestion, not round-robin
---------------------------------------------
The operator asked for "dynamic selection by congestion". All current tokens
belong to ONE account (confirmed), so they share a single daily priority budget:
summing per token would overestimate capacity threefold. The scheduler therefore
computes headroom **per account group**, then picks the least-recently-used
healthy token inside the group with the most headroom.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.self_build import MinerUToken, ParseQuota
from app.services.config_service import get_config

__all__ = [
    "DEFAULT_LIFETIME_PAGES",
    "DEFAULT_MONTHLY_CAP",
    "QuotaView",
    "TokenPick",
    "check_quota",
    "commit_pages",
    "get_or_create_quota",
    "pick_token",
    "quota_view",
    "record_token_result",
    "reserve_token_pages",
]

#: Operator-ratified defaults (2026-11-23): ~3 textbooks lifetime, 500/month.
DEFAULT_LIFETIME_PAGES: Final[int] = 1500
DEFAULT_MONTHLY_CAP: Final[int] = 500

#: A token that keeps failing is avoided for this long, doubling per failure.
_TOKEN_COOLDOWN_BASE: Final[timedelta] = timedelta(minutes=2)
_TOKEN_COOLDOWN_MAX: Final[timedelta] = timedelta(minutes=30)


def _today() -> date:
    """Current UTC date (the daily budget boundary)."""
    return datetime.now(UTC).date()


def _month_start(day: date) -> date:
    """First day of ``day``'s month."""
    return day.replace(day=1)


@dataclass(frozen=True, slots=True)
class QuotaView:
    """What the frontend shows about a user's allowance.

    Attributes:
        lifetime_pages: base grant.
        bonus_pages: operator-granted extra.
        used_pages: consumed ever.
        remaining_pages: lifetime pool left.
        month_used: consumed this month.
        month_cap: monthly ceiling.
        month_remaining: what is usable this month (min of both limits).
    """

    lifetime_pages: int
    bonus_pages: int
    used_pages: int
    remaining_pages: int
    month_used: int
    month_cap: int
    month_remaining: int

    def as_dict(self) -> dict[str, int]:
        """Wire shape for the API."""
        return {
            "lifetime_pages": self.lifetime_pages,
            "bonus_pages": self.bonus_pages,
            "used_pages": self.used_pages,
            "remaining_pages": self.remaining_pages,
            "month_used": self.month_used,
            "month_cap": self.month_cap,
            "month_remaining": self.month_remaining,
        }


async def _limits(session: AsyncSession) -> tuple[int, int]:
    """Read the configured lifetime grant and monthly ceiling."""
    lifetime = await get_config(
        session, "selfbuild_lifetime_pages", default=DEFAULT_LIFETIME_PAGES
    )
    monthly = await get_config(
        session, "selfbuild_monthly_cap_pages", default=DEFAULT_MONTHLY_CAP
    )
    try:
        return max(0, int(lifetime)), max(0, int(monthly))
    except (TypeError, ValueError):
        return DEFAULT_LIFETIME_PAGES, DEFAULT_MONTHLY_CAP


async def get_or_create_quota(session: AsyncSession, *, user_id: uuid.UUID) -> ParseQuota:
    """Fetch the user's ledger, seeding it from config on first use.

    The grant is **snapshotted** at creation: raising the config default later
    must not silently rewrite what existing users were promised.

    Args:
        session: database session.
        user_id: owner.

    Returns:
        ParseQuota: the row, flushed but not committed.
    """
    row = (
        await session.execute(select(ParseQuota).where(ParseQuota.user_id == user_id))
    ).scalar_one_or_none()
    if row is not None:
        return row
    lifetime, _monthly = await _limits(session)
    row = ParseQuota(
        user_id=user_id,
        lifetime_pages=lifetime,
        used_pages=0,
        bonus_pages=0,
        month_pages=0,
        month_key=_month_start(_today()),
    )
    session.add(row)
    await session.flush()
    return row


def _roll_month(row: ParseQuota) -> None:
    """Reset the monthly counter when the stored month is stale."""
    current = _month_start(_today())
    if row.month_key != current:
        row.month_key = current
        row.month_pages = 0


async def quota_view(session: AsyncSession, *, user_id: uuid.UUID) -> QuotaView:
    """Compute the page allowance as a VIEW over the Credits wallet (v1.4).

    Pages are no longer the ledger. Credits are the platform currency, so a second
    paid feature does not need its own counter; the page numbers the self-build UI
    already shows are derived here from the balance and the configured rate. The
    wire shape is unchanged, so nothing that reads pages had to change semantics.

    ``lifetime_pages`` / ``bonus_pages`` are reported from the wallet's grant total
    (converted), and ``used_pages`` from its spend total, so the existing display
    keeps meaning what it meant before.

    Args:
        session: database session.
        user_id: owner.

    Returns:
        QuotaView: both limits and what is usable right now, in pages.
    """
    from app.services.credit_service import credit_view

    wallet = await credit_view(session, user_id=user_id)
    rate = wallet.credits_per_page
    return QuotaView(
        lifetime_pages=wallet.granted_total // rate,
        bonus_pages=0,
        used_pages=wallet.spent_total // rate,
        remaining_pages=wallet.pages_remaining,
        month_used=wallet.month_spent // rate,
        month_cap=wallet.month_cap // rate,
        month_remaining=wallet.pages_month_remaining,
    )


async def check_quota(
    session: AsyncSession, *, user_id: uuid.UUID, pages: int
) -> QuotaView:
    """Refuse an upload that would exceed either limit.

    Args:
        session: database session.
        user_id: owner.
        pages: pages the document is expected to consume.

    Returns:
        QuotaView: the allowance at check time.

    Raises:
        BadRequest: not enough lifetime pool or monthly headroom. The message
        distinguishes the two, because the remedies differ (buy more vs wait).
    """
    from app.services.credit_service import FEATURE_PARSE_PAGE, can_afford, price_for

    if pages <= 0:
        return await quota_view(session, user_id=user_id)
    cost = await price_for(session, feature=FEATURE_PARSE_PAGE, units=pages)
    await can_afford(session, user_id=user_id, amount=cost)
    return await quota_view(session, user_id=user_id)


async def commit_pages(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    pages: int,
    ref_key: str | None = None,
) -> QuotaView:
    """Charge Credits for pages that were **successfully** parsed.

    Called once per finished part, never for failures — that is what makes retry
    free. ``ref_key`` makes it idempotent at the ledger level as well, so even a
    duplicated dispatch cannot charge the same part twice.

    Args:
        session: database session.
        user_id: owner.
        pages: successfully parsed pages to charge.
        ref_key: idempotency key, e.g. ``job:{id}:part:{index}``. When omitted a
            caller-supplied unique value must be used instead; the default is
            deliberately NOT time-based, because a time-based key would defeat
            idempotency on retry.

    Returns:
        QuotaView: the allowance after charging.
    """
    from app.services.credit_service import FEATURE_PARSE_PAGE, price_for, spend

    if pages <= 0:
        return await quota_view(session, user_id=user_id)
    cost = await price_for(session, feature=FEATURE_PARSE_PAGE, units=pages)
    await spend(
        session,
        user_id=user_id,
        amount=cost,
        reason="parse_spend",
        ref_key=ref_key or f"parse:{uuid.uuid4()}",
        detail={"pages": pages, "credits": cost},
    )
    return await quota_view(session, user_id=user_id)


# ---------------------------------------------------------------------------
# MinerU token pool
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TokenPick:
    """A chosen token plus why it was chosen.

    Attributes:
        token_id: row id, for recording the outcome.
        name: operator label, for logs and the admin page.
        group: account group whose budget this consumes.
        group_headroom: pages left in the group's daily priority budget.
        degraded: True when every group is over budget — the request still goes
            out, but MinerU will queue it at lower priority, so the UI should say
            "排队中" rather than imply a failure.
    """

    token_id: uuid.UUID
    name: str
    group: str
    group_headroom: int
    degraded: bool


def _roll_day(row: MinerUToken) -> None:
    """Reset a token's daily counter when the stored day is stale."""
    today = _today()
    if row.day_key != today:
        row.day_key = today
        row.day_pages = 0


async def pick_token(
    session: AsyncSession, *, exclude: set[uuid.UUID] | None = None
) -> TokenPick | None:
    """Choose the least-congested usable token.

    Congestion is measured **per account group**, not per token: tokens of one
    account share its daily priority budget, so summing them would triple-count
    capacity. Within the best group the least-recently-used token wins, which
    spreads wear and avoids hammering one key.

    Args:
        session: database session.
        exclude: token ids that already failed for the current part (v2.0.6
            需求⑩); they are skipped so the retry immediately uses another key.

    Returns:
        TokenPick | None: the pick, or None when no token is configured/enabled.
        A pick with ``degraded=True`` means all groups are out of priority budget.
    """
    rows = (
        (
            await session.execute(
                select(MinerUToken).where(MinerUToken.enabled.is_(True))
            )
        )
        .scalars()
        .all()
    )
    now = datetime.now(UTC)
    usable: list[MinerUToken] = []
    for row in rows:
        if exclude and row.id in exclude:
            continue  # v2.0.6: 本片已失败过的令牌，立即换另一把钥匙
        if not row.token_encrypted:
            continue  # unconfigured: never send an empty key upstream
        if row.expires_at is not None and row.expires_at <= now:
            continue  # expired tokens fail every call; admin page warns separately
        if row.cooldown_until is not None and row.cooldown_until > now:
            continue
        _roll_day(row)
        usable.append(row)
    if not usable:
        return None

    groups: dict[str, dict[str, Any]] = {}
    for row in usable:
        bucket = groups.setdefault(
            row.account_group, {"budget": row.daily_priority_pages, "used": 0, "rows": []}
        )
        # One account = one budget; take the max configured value rather than
        # summing, and count each token's submissions once.
        bucket["budget"] = max(bucket["budget"], row.daily_priority_pages)
        bucket["used"] += row.day_pages
        bucket["rows"].append(row)

    ranked = sorted(
        groups.items(),
        key=lambda kv: (-(kv[1]["budget"] - kv[1]["used"]), kv[0]),
    )
    group_name, bucket = ranked[0]
    headroom = bucket["budget"] - bucket["used"]
    chosen = sorted(
        bucket["rows"],
        key=lambda r: (r.last_used_at or datetime.min.replace(tzinfo=UTC), r.name),
    )[0]
    chosen.last_used_at = now
    await session.flush()
    return TokenPick(
        token_id=chosen.id,
        name=chosen.name,
        group=group_name,
        group_headroom=max(0, headroom),
        degraded=headroom <= 0,
    )


async def reserve_token_pages(
    session: AsyncSession, *, token_id: uuid.UUID, pages: int
) -> None:
    """Count submitted pages against the token's day (congestion accounting).

    Submission is counted even if the parse later fails, because MinerU's budget
    is consumed by *submission*. The user's own quota is a separate ledger and is
    only charged on success.

    Args:
        session: database session.
        token_id: the picked token.
        pages: pages submitted.
    """
    row = await session.get(MinerUToken, token_id)
    if row is None:
        return
    _roll_day(row)
    row.day_pages += max(0, pages)
    await session.flush()


async def record_token_result(
    session: AsyncSession,
    *,
    token_id: uuid.UUID,
    ok: bool,
    error: str = "",
) -> None:
    """Record a part's outcome, cooling down a token that keeps failing.

    Args:
        session: database session.
        token_id: the token used.
        ok: whether the part parsed successfully.
        error: upstream error text when it failed (truncated for storage).
    """
    row = await session.get(MinerUToken, token_id)
    if row is None:
        return
    if ok:
        row.success_count += 1
        row.cooldown_until = None
        row.last_error = ""
    else:
        row.fail_count += 1
        row.last_error = error[:400]
        # Exponential avoidance, capped: one bad token must not keep winning the
        # "least congested" comparison and failing every upload.
        streak = min(5, max(1, row.fail_count - row.success_count))
        delay = min(_TOKEN_COOLDOWN_MAX, _TOKEN_COOLDOWN_BASE * (2 ** (streak - 1)))
        row.cooldown_until = datetime.now(UTC) + delay
    await session.flush()
