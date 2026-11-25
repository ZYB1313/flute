"""v1.4 Credits: the currency invariant, idempotency, and the published rate table.

What must never break
---------------------
1. **balance == SUM(ledger)**. The balance is a cache; if it can drift from the
   append-only ledger, "why did my balance drop?" becomes unanswerable and a
   double-charge becomes undetectable. Every mutation test here re-checks the sum.
2. **A repeated ref_key moves no money.** Payment callbacks are delivered more than
   once and parse retries re-submit parts. Both must be no-ops, not second charges.
3. **The published rate equals the charged rate.** The subscription page's table
   comes from the same config the billing path reads; a drift there is the worst
   kind of bug in a paid product.
4. **Pages stay a derived view.** v1.3's page-facing contract must keep working.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest
from app.models.credit import CreditAccount, CreditTransaction
from app.models.enums import UserRole, UserStatus
from app.models.user import User
from app.services.credit_service import (
    DEFAULT_CREDITS_PER_PAGE,
    DEFAULT_SIGNUP_CREDITS,
    FEATURE_PARSE_PAGE,
    can_afford,
    credit_view,
    get_or_create_account,
    grant,
    list_transactions,
    price_for,
    rate_table,
    spend,
)


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _assert_invariant(session: AsyncSession, user_id) -> None:
    """The load-bearing check: cached balance must equal the ledger sum."""
    account = await session.scalar(
        select(CreditAccount).where(CreditAccount.user_id == user_id)
    )
    total = await session.scalar(
        select(func.coalesce(func.sum(CreditTransaction.delta), 0)).where(
            CreditTransaction.user_id == user_id
        )
    )
    assert account is not None
    assert account.balance == int(total or 0), "余额与流水之和不一致"


# ---------------------------------------------------------------------------
# Wallet basics
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_first_use_grants_the_signup_allowance(session: AsyncSession) -> None:
    user = await _user(session, "cr-signup@example.com")
    view = await credit_view(session, user_id=user.id)
    assert view.balance == DEFAULT_SIGNUP_CREDITS == 15000
    assert view.credits_per_page == DEFAULT_CREDITS_PER_PAGE == 10
    assert view.pages_remaining == 1500
    assert view.pages_month_remaining == 500
    await _assert_invariant(session, user.id)


@pytest.mark.asyncio
async def test_signup_grant_is_idempotent(session: AsyncSession) -> None:
    """Creating the wallet twice must not double the gift."""
    user = await _user(session, "cr-twice@example.com")
    await get_or_create_account(session, user_id=user.id)
    await get_or_create_account(session, user_id=user.id)
    view = await credit_view(session, user_id=user.id)
    assert view.balance == 15000
    await _assert_invariant(session, user.id)


@pytest.mark.asyncio
async def test_grant_same_ref_key_moves_no_money(session: AsyncSession) -> None:
    """A payment callback delivered twice grants once."""
    user = await _user(session, "cr-grant@example.com")
    first = await grant(
        session, user_id=user.id, amount=5000, reason="purchase", ref_key="order:A"
    )
    second = await grant(
        session, user_id=user.id, amount=5000, reason="purchase", ref_key="order:A"
    )
    assert first is True
    assert second is False
    view = await credit_view(session, user_id=user.id)
    assert view.balance == 20000
    await _assert_invariant(session, user.id)


@pytest.mark.asyncio
async def test_different_ref_keys_both_grant(session: AsyncSession) -> None:
    """Positive control: idempotency must not swallow genuine second purchases."""
    user = await _user(session, "cr-two-orders@example.com")
    await grant(session, user_id=user.id, amount=5000, reason="purchase", ref_key="o:1")
    await grant(session, user_id=user.id, amount=5000, reason="purchase", ref_key="o:2")
    assert (await credit_view(session, user_id=user.id)).balance == 25000
    await _assert_invariant(session, user.id)


@pytest.mark.asyncio
async def test_spend_same_ref_key_charges_once(session: AsyncSession) -> None:
    """A retried parse part must not be billed twice — this is the retry promise."""
    user = await _user(session, "cr-retry@example.com")
    key = "job:j1:part:0"
    first = await spend(
        session, user_id=user.id, amount=2000, reason="parse_spend", ref_key=key
    )
    second = await spend(
        session, user_id=user.id, amount=2000, reason="parse_spend", ref_key=key
    )
    assert first is True and second is False
    view = await credit_view(session, user_id=user.id)
    assert view.balance == 13000
    assert view.spent_total == 2000
    await _assert_invariant(session, user.id)


@pytest.mark.asyncio
async def test_zero_and_negative_amounts_are_no_ops(session: AsyncSession) -> None:
    user = await _user(session, "cr-zero@example.com")
    assert await grant(session, user_id=user.id, amount=0, reason="x", ref_key="a") is False
    assert await spend(session, user_id=user.id, amount=-5, reason="x", ref_key="b") is False
    assert (await credit_view(session, user_id=user.id)).balance == 15000
    await _assert_invariant(session, user.id)


@pytest.mark.asyncio
async def test_balance_never_goes_negative(session: AsyncSession) -> None:
    user = await _user(session, "cr-floor@example.com")
    row = await get_or_create_account(session, user_id=user.id)
    row.balance = 100
    await session.flush()
    await spend(session, user_id=user.id, amount=500, reason="parse_spend", ref_key="big")
    view = await credit_view(session, user_id=user.id)
    assert view.balance == 0
    assert view.balance >= 0


# ---------------------------------------------------------------------------
# Affordability
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_insufficient_balance_is_refused_with_a_clear_reason(
    session: AsyncSession,
) -> None:
    user = await _user(session, "cr-poor@example.com")
    row = await get_or_create_account(session, user_id=user.id)
    row.balance = 50
    await session.flush()
    with pytest.raises(BadRequest) as exc:
        await can_afford(session, user_id=user.id, amount=200)
    assert exc.value.detail["reason"] == "credits_exhausted"
    assert "订阅" in str(exc.value)


@pytest.mark.asyncio
async def test_monthly_ceiling_blocks_even_with_balance(session: AsyncSession) -> None:
    user = await _user(session, "cr-ceiling@example.com")
    row = await get_or_create_account(session, user_id=user.id)
    row.month_spent = 4800
    await session.flush()
    with pytest.raises(BadRequest) as exc:
        await can_afford(session, user_id=user.id, amount=500)
    assert exc.value.detail["reason"] == "monthly_exhausted"
    assert (await credit_view(session, user_id=user.id)).balance == 15000


@pytest.mark.asyncio
async def test_month_rolls_over_on_write(session: AsyncSession) -> None:
    user = await _user(session, "cr-month@example.com")
    row = await get_or_create_account(session, user_id=user.id)
    row.month_spent = 4800
    row.month_key = "2020-01"
    await session.flush()
    view = await credit_view(session, user_id=user.id)
    assert view.month_spent == 0
    assert view.spent_total == 0  # untouched by the rollover
    assert view.pages_month_remaining == 500


# ---------------------------------------------------------------------------
# Pricing: published == charged
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_published_rate_equals_charged_rate(session: AsyncSession) -> None:
    """The subscription table must not drift from what billing actually deducts."""
    user = await _user(session, "cr-rate@example.com")
    table = await rate_table(session)
    parse_row = next(r for r in table if r["feature"] == FEATURE_PARSE_PAGE)
    charged = await price_for(session, feature=FEATURE_PARSE_PAGE, units=1)
    assert parse_row["credits"] == charged
    view = await credit_view(session, user_id=user.id)
    assert view.credits_per_page == charged


@pytest.mark.asyncio
async def test_permanent_features_cost_nothing(session: AsyncSession) -> None:
    """Reading/search/graph/quiz/feynman must be published as free, and be free."""
    table = await rate_table(session)
    for feature in ("reading", "quiz_feynman"):
        row = next(r for r in table if r["feature"] == feature)
        assert row["credits"] == 0
        assert await price_for(session, feature=feature, units=999) == 0


@pytest.mark.asyncio
async def test_unknown_feature_is_not_silently_billed(session: AsyncSession) -> None:
    """A new feature must be deliberately priced, never guessed."""
    assert await price_for(session, feature="not_yet_priced", units=10) == 0


@pytest.mark.asyncio
async def test_price_scales_with_units(session: AsyncSession) -> None:
    assert await price_for(session, feature=FEATURE_PARSE_PAGE, units=200) == 2000
    assert await price_for(session, feature=FEATURE_PARSE_PAGE, units=0) == 0


# ---------------------------------------------------------------------------
# Ledger visibility
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_transactions_are_newest_first_and_show_balance(
    session: AsyncSession,
) -> None:
    user = await _user(session, "cr-history@example.com")
    await grant(session, user_id=user.id, amount=1000, reason="purchase", ref_key="h:1")
    await spend(session, user_id=user.id, amount=300, reason="parse_spend", ref_key="h:2")
    rows = await list_transactions(session, user_id=user.id)
    assert len(rows) == 3  # signup + grant + spend
    assert rows[0]["delta"] == -300
    assert rows[0]["balance_after"] == 15700
    assert all("reason" in r for r in rows)


@pytest.mark.asyncio
async def test_pages_view_still_works_for_self_build(session: AsyncSession) -> None:
    """v1.3's page-facing contract must survive the currency change."""
    from app.services.parse_quota_service import commit_pages, quota_view

    user = await _user(session, "cr-pages@example.com")
    view = await commit_pages(
        session, user_id=user.id, pages=120, ref_key="job:x:part:0"
    )
    assert view.used_pages == 120
    assert view.remaining_pages == 1380
    again = await commit_pages(
        session, user_id=user.id, pages=120, ref_key="job:x:part:0"
    )
    assert again.used_pages == 120, "重试不得重复扣"
    assert (await quota_view(session, user_id=user.id)).remaining_pages == 1380
    await _assert_invariant(session, user.id)
