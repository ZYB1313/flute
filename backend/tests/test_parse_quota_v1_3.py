"""v1.3 parse allowance and MinerU token scheduling.

The two claims worth money
--------------------------
1. **Failures are free.** The operator asked for a retry button; if a failed
   parse consumed quota, retrying would be a penalty and MinerU's congestion
   would become the user's bill. So ``commit_pages`` is only ever called for
   successful parts, and these tests pin that the ledger does not move otherwise.
2. **One account = one daily budget.** All the operator's tokens belong to a
   single account. Summing per-token budgets would overestimate capacity 3x and
   send work upstream that gets degraded — so headroom is computed per group.

Both are paired with positive controls: a checker that never charges, or a
scheduler that always reports zero headroom, would pass a naive test.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest
from app.models.enums import UserRole, UserStatus
from app.models.self_build import MinerUToken, ParseQuota
from app.models.user import User
from app.services.parse_quota_service import (
    DEFAULT_LIFETIME_PAGES,
    DEFAULT_MONTHLY_CAP,
    check_quota,
    commit_pages,
    get_or_create_quota,
    pick_token,
    quota_view,
    record_token_result,
    reserve_token_pages,
)


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _token(
    session: AsyncSession,
    name: str,
    *,
    group: str = "acct-1",
    budget: int = 2000,
    day_pages: int = 0,
    enabled: bool = True,
    expires_at: datetime | None = None,
    encrypted: str = "ciphertext",
) -> MinerUToken:
    row = MinerUToken(
        name=name,
        token_encrypted=encrypted,
        account_group=group,
        daily_priority_pages=budget,
        day_pages=day_pages,
        day_key=datetime.now(UTC).date(),
        enabled=enabled,
        expires_at=expires_at,
        last_error="",
    )
    session.add(row)
    await session.flush()
    return row




async def _wallet(session: AsyncSession, user_id):
    """The Credits wallet is the ledger since v1.4; pages are a derived view.

    These tests used to mutate ``ParseQuota`` rows directly. That table is no
    longer the source of truth, so the fixtures now move Credits instead — the
    assertions about *pages* stay, because the page-facing contract did not change.
    """
    from app.services.credit_service import get_or_create_account

    return await get_or_create_account(session, user_id=user_id)


# ---------------------------------------------------------------------------
# Allowance
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_first_use_seeds_the_ratified_defaults(session: AsyncSession) -> None:
    user = await _user(session, "quota-default@example.com")
    view = await quota_view(session, user_id=user.id)
    assert view.lifetime_pages == DEFAULT_LIFETIME_PAGES == 1500
    assert view.month_cap == DEFAULT_MONTHLY_CAP == 500
    assert view.used_pages == 0
    assert view.remaining_pages == 1500
    assert view.month_remaining == 500


@pytest.mark.asyncio
async def test_grant_is_snapshotted_not_recomputed(session: AsyncSession) -> None:
    """Raising the config default later must not rewrite existing grants."""
    user = await _user(session, "quota-snapshot@example.com")
    row = await _wallet(session, user.id)
    # 800 pages worth of Credits, granted once; raising the config default later
    # must not rewrite this.
    row.balance = 8000
    row.granted_total = 8000
    await session.flush()
    view = await quota_view(session, user_id=user.id)
    assert view.lifetime_pages == 800
    assert view.remaining_pages == 800


@pytest.mark.asyncio
async def test_successful_pages_are_charged_to_both_ledgers(session: AsyncSession) -> None:
    """Positive control: charging must actually move the numbers."""
    user = await _user(session, "quota-charge@example.com")
    view = await commit_pages(session, user_id=user.id, pages=120)
    assert view.used_pages == 120
    assert view.month_used == 120
    assert view.remaining_pages == 1500 - 120
    assert view.month_remaining == 500 - 120


@pytest.mark.asyncio
async def test_zero_and_negative_pages_do_not_charge(session: AsyncSession) -> None:
    """A failed part reports 0 pages; the ledger must not move."""
    user = await _user(session, "quota-free@example.com")
    await commit_pages(session, user_id=user.id, pages=0)
    await commit_pages(session, user_id=user.id, pages=-50)
    view = await quota_view(session, user_id=user.id)
    assert view.used_pages == 0
    assert view.month_used == 0
    assert view.remaining_pages == 1500


@pytest.mark.asyncio
async def test_month_rolls_over_without_a_cron(session: AsyncSession) -> None:
    user = await _user(session, "quota-month@example.com")
    row = await _wallet(session, user.id)
    row.month_spent = 4800
    row.spent_total = 4800
    row.balance = 15000 - 4800
    row.month_key = "2020-01"  # stale month
    await session.flush()
    view = await quota_view(session, user_id=user.id)
    assert view.month_used == 0, "跨月应重置月计数"
    assert view.used_pages == 480, "终身用量不得被月重置清零"
    assert view.month_remaining == 500


@pytest.mark.asyncio
async def test_monthly_cap_blocks_even_with_lifetime_left(session: AsyncSession) -> None:
    user = await _user(session, "quota-monthcap@example.com")
    row = await _wallet(session, user.id)
    row.month_spent = 4500
    row.spent_total = 4500
    row.balance = 15000 - 4500
    await session.flush()
    with pytest.raises(BadRequest) as exc:
        await check_quota(session, user_id=user.id, pages=100)
    assert exc.value.detail["reason"] == "monthly_exhausted"
    # 1000 pages of lifetime pool remain, so this is purely the anti-congestion gate.
    assert (await quota_view(session, user_id=user.id)).remaining_pages == 1050


@pytest.mark.asyncio
async def test_lifetime_exhaustion_blocks_with_a_distinct_reason(session: AsyncSession) -> None:
    user = await _user(session, "quota-life@example.com")
    row = await _wallet(session, user.id)
    row.spent_total = 14500
    row.balance = 500
    row.month_spent = 0
    await session.flush()
    with pytest.raises(BadRequest) as exc:
        await check_quota(session, user_id=user.id, pages=100)
    assert exc.value.detail["reason"] == "credits_exhausted"


@pytest.mark.asyncio
async def test_bonus_pages_extend_the_pool(session: AsyncSession) -> None:
    user = await _user(session, "quota-bonus@example.com")
    row = await _wallet(session, user.id)
    row.spent_total = 15000
    row.balance = 3000  # a 300-page top-up, granted on top of the signup allowance
    row.granted_total = 18000
    row.month_spent = 0
    await session.flush()
    view = await quota_view(session, user_id=user.id)
    assert view.remaining_pages == 300
    assert (await check_quota(session, user_id=user.id, pages=200)).remaining_pages == 300


@pytest.mark.asyncio
async def test_check_within_both_limits_passes(session: AsyncSession) -> None:
    user = await _user(session, "quota-ok@example.com")
    view = await check_quota(session, user_id=user.id, pages=200)
    assert view.month_remaining == 500


# ---------------------------------------------------------------------------
# Token scheduling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_configured_token_returns_none(session: AsyncSession) -> None:
    assert await pick_token(session) is None


@pytest.mark.asyncio
async def test_unconfigured_and_disabled_tokens_are_skipped(session: AsyncSession) -> None:
    await _token(session, "empty", encrypted="")
    await _token(session, "off", enabled=False)
    assert await pick_token(session) is None


@pytest.mark.asyncio
async def test_expired_token_is_skipped(session: AsyncSession) -> None:
    """An expired token fails every call; it must not win the comparison."""
    await _token(
        session, "old", expires_at=datetime.now(UTC) - timedelta(days=1)
    )
    assert await pick_token(session) is None


@pytest.mark.asyncio
async def test_same_account_tokens_share_one_budget(session: AsyncSession) -> None:
    """The operator's 3 tokens are ONE account: 2000/day, not 6000.

    Each token has submitted 600 pages, so the account has spent 1800 of 2000.
    A per-token sum would report 3 x (2000-600) = 4200 headroom.
    """
    for name in ("t1", "t2", "t3"):
        await _token(session, name, group="acct-1", budget=2000, day_pages=600)
    pick = await pick_token(session)
    assert pick is not None
    assert pick.group == "acct-1"
    assert pick.group_headroom == 200, f"同账号额度被高估：{pick.group_headroom}"
    assert pick.degraded is False


@pytest.mark.asyncio
async def test_separate_accounts_do_not_share_budget(session: AsyncSession) -> None:
    """Positive control for the grouping logic itself."""
    await _token(session, "a1", group="acct-1", budget=2000, day_pages=1900)
    await _token(session, "b1", group="acct-2", budget=2000, day_pages=100)
    pick = await pick_token(session)
    assert pick is not None
    assert pick.group == "acct-2"
    assert pick.group_headroom == 1900


@pytest.mark.asyncio
async def test_over_budget_still_picks_but_flags_degraded(session: AsyncSession) -> None:
    """Congestion is not a failure: MinerU queues at lower priority."""
    await _token(session, "full", group="acct-1", budget=2000, day_pages=2500)
    pick = await pick_token(session)
    assert pick is not None
    assert pick.degraded is True
    assert pick.group_headroom == 0


@pytest.mark.asyncio
async def test_cooled_down_token_is_avoided(session: AsyncSession) -> None:
    bad = await _token(session, "bad", group="acct-1")
    bad.cooldown_until = datetime.now(UTC) + timedelta(minutes=5)
    good = await _token(session, "good", group="acct-2")
    await session.flush()
    pick = await pick_token(session)
    assert pick is not None and pick.token_id == good.id


@pytest.mark.asyncio
async def test_least_recently_used_wins_within_a_group(session: AsyncSession) -> None:
    """Both tokens have been used; the one idle longer wins (spreads wear)."""
    older = await _token(session, "older", group="acct-1")
    older.last_used_at = datetime.now(UTC) - timedelta(hours=2)
    newer = await _token(session, "newer", group="acct-1")
    newer.last_used_at = datetime.now(UTC) - timedelta(minutes=5)
    await session.flush()
    pick = await pick_token(session)
    assert pick is not None and pick.token_id == older.id


@pytest.mark.asyncio
async def test_never_used_token_is_preferred(session: AsyncSession) -> None:
    """A token never used counts as idle longest, so it goes first."""
    used = await _token(session, "used", group="acct-1")
    used.last_used_at = datetime.now(UTC) - timedelta(hours=1)
    fresh = await _token(session, "fresh", group="acct-1")
    await session.flush()
    pick = await pick_token(session)
    assert pick is not None and pick.token_id == fresh.id


@pytest.mark.asyncio
async def test_day_counter_rolls_over(session: AsyncSession) -> None:
    row = await _token(session, "stale", day_pages=1900)
    row.day_key = date(2020, 1, 1)
    await session.flush()
    pick = await pick_token(session)
    assert pick is not None
    assert pick.group_headroom == 2000, "跨日应重置每日额度"


@pytest.mark.asyncio
async def test_reservation_counts_submitted_pages(session: AsyncSession) -> None:
    """MinerU's budget is consumed by submission, even if the parse later fails."""
    row = await _token(session, "reserve")
    await reserve_token_pages(session, token_id=row.id, pages=180)
    await session.flush()
    refreshed = await session.get(MinerUToken, row.id)
    assert refreshed is not None and refreshed.day_pages == 180


@pytest.mark.asyncio
async def test_failure_cools_down_and_success_clears_it(session: AsyncSession) -> None:
    row = await _token(session, "flaky")
    await record_token_result(session, token_id=row.id, ok=False, error="busy")
    await session.flush()
    after_fail = await session.get(MinerUToken, row.id)
    assert after_fail is not None
    assert after_fail.fail_count == 1
    assert after_fail.cooldown_until is not None
    assert after_fail.last_error == "busy"

    await record_token_result(session, token_id=row.id, ok=True)
    await session.flush()
    after_ok = await session.get(MinerUToken, row.id)
    assert after_ok is not None
    assert after_ok.success_count == 1
    assert after_ok.cooldown_until is None
    assert after_ok.last_error == ""


@pytest.mark.asyncio
async def test_error_text_is_truncated_for_storage(session: AsyncSession) -> None:
    row = await _token(session, "verbose")
    await record_token_result(session, token_id=row.id, ok=False, error="x" * 2000)
    await session.flush()
    refreshed = await session.get(MinerUToken, row.id)
    assert refreshed is not None and len(refreshed.last_error) <= 400


@pytest.mark.asyncio
async def test_quota_row_is_unique_per_user(session: AsyncSession) -> None:
    """One ledger per account — a second row would double the allowance."""
    from sqlalchemy.exc import IntegrityError

    user = await _user(session, "quota-unique@example.com")
    await get_or_create_quota(session, user_id=user.id)
    session.add(
        ParseQuota(
            user_id=user.id,
            lifetime_pages=1500,
            used_pages=0,
            bonus_pages=0,
            month_pages=0,
            month_key=date(2026, 11, 1),
        )
    )
    with pytest.raises(IntegrityError):
        await session.flush()
    await session.rollback()
