"""Concurrency and idempotency guarantees of the activation-code pool.

WHY THIS FILE EXISTS
--------------------
The pool's contract is the part that actually loses money: that two simultaneous
buyers never receive the same code, and that a settlement delivered more than
once (an admin confirming twice, a retried afdian webhook) never issues two
licences for one payment. (v2.2.1 retired the hupijiao gateway; the retry
guarantee now applies to every settlement path.)

Both properties depend on PostgreSQL row locks, so both are untestable on SQLite
and untestable through the ``session`` fixture. That fixture joins one outer
transaction and rolls it back, which means a second session cannot see the
first's uncommitted rows: ``FOR UPDATE SKIP LOCKED`` would have nothing to skip
and the race would silently disappear. The concurrency tests here therefore take
the ``engine`` fixture, build their own sessions, and COMMIT -- then clean up
explicitly, because nothing else will.

The sequential tests do use the ``session`` fixture. They assert state
transitions rather than lock behaviour, so savepoint rollback is both sufficient
and cleaner.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.security import (
    generate_pool_code,
    hash_activation_code,
    normalize_activation_code,
)
from app.models.activation import ActivationCode, License
from app.models.enums import (
    ActivationCodeStatus,
    CodeKind,
    LicenseStatus,
    PaymentChannel,
    PaymentOrderStatus,
    UserRole,
    UserStatus,
)
from app.models.log import AuditLog
from app.models.payment import PaymentOrder
from app.models.user import User
from app.services.code_pool_service import (
    acquire_code,
    bind_code,
    generate_pool,
    release_code,
)

#: Generous ceiling on the concurrent phase. If row locking misbehaves the
#: workers would block rather than fail, so a timeout turns a hang into an error.
_CONCURRENCY_TIMEOUT = 60.0

#: Per-worker rendezvous timeout. Broken barriers must surface, not stall.
_BARRIER_TIMEOUT = 30.0


def _now() -> datetime:
    """Timezone-aware current UTC time.

    Returns:
        datetime: now, with tzinfo set.
    """
    return datetime.now(UTC)


def _make_code(
    *,
    batch: str = "hupijiao:test",
    status: ActivationCodeStatus = ActivationCodeStatus.AVAILABLE,
    expire_at: datetime | None = None,
    kind: CodeKind = CodeKind.FULL,
    order_id: uuid.UUID | None = None,
) -> ActivationCode:
    """Build an unsaved pool code with a unique digest.

    Args:
        batch: generation label. Only ``hupijiao``-prefixed batches are
            allocatable, which several tests exercise deliberately.
        status: position in the pool.
        expire_at: redemption deadline; None means unlimited.
        kind: entitlement tier.
        order_id: the order holding the code, for LOCKED rows.

    Returns:
        ActivationCode: a new row, not yet added to a session.
    """
    plaintext = generate_pool_code(length=16)
    return ActivationCode(
        code_hash=hash_activation_code(plaintext),
        code_prefix=plaintext[:8],
        batch=batch,
        kind=kind,
        seats=1,
        seats_used=0,
        expire_at=expire_at,
        status=status,
        order_id=order_id,
    )


async def _make_order(session: AsyncSession, *, email: str, out_trade_no: str) -> PaymentOrder:
    """Create and flush a minimal pending order.

    ``activation_codes.order_id`` is a foreign key, so a code cannot be locked to
    an order that does not exist. Every allocation test needs this first.

    Args:
        session: database session.
        email: buyer address.
        out_trade_no: merchant order number; unique per row.

    Returns:
        PaymentOrder: the flushed order.
    """
    order = PaymentOrder(
        channel=PaymentChannel.MANUAL,
        out_trade_no=out_trade_no,
        status=PaymentOrderStatus.PENDING,
        buyer_email=email,
        amount=Decimal("29.90"),
        title="Flute 会员",
        expire_at=_now() + timedelta(minutes=10),
    )
    session.add(order)
    await session.flush()
    return order


async def _audit_high_water(session: AsyncSession) -> int:
    """Read the largest audit id so a test can delete only its own rows.

    Committed tests write audit rows that the savepoint rollback would otherwise
    have discarded. Tests run serially, so everything above the mark at test
    start belongs to this test.

    Args:
        session: database session.

    Returns:
        int: the current maximum ``audit_logs.id``, or 0 when the table is empty.
    """
    value = (await session.execute(select(func.max(AuditLog.id)))).scalar()
    return int(value or 0)


async def _delete_audit_above(session: AsyncSession, high_water: int) -> None:
    """Delete audit rows written after ``high_water``.

    Args:
        session: database session.
        high_water: the id boundary from :func:`_audit_high_water`.
    """
    if high_water <= 0:
        await session.execute(delete(AuditLog))
        return
    await session.execute(delete(AuditLog).where(AuditLog.id > high_water))


# ---------------------------------------------------------------------------
# Concurrency: the property that prevents selling one code twice
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_acquire_never_allocates_the_same_code_twice(
    engine: AsyncEngine,
) -> None:
    """Race more orders than there are codes and assert nothing is double-spent.

    This is the core guarantee. ``FOR UPDATE SKIP LOCKED`` should let each
    concurrent order step over the rows its rivals already hold and take a
    distinct one, so exactly ``POOL_SIZE`` orders succeed and the losers get a
    clean ``None`` -- not a second buyer holding the same code.

    Args:
        engine: engine bound to the scratch database.
    """
    pool_size = 5
    contenders = 12

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    # Seed with committed rows: a rival session cannot see uncommitted data, so
    # the pool and the orders must exist before the race starts.
    async with factory() as setup:
        high_water = await _audit_high_water(setup)
        codes = [_make_code() for _ in range(pool_size)]
        setup.add_all(codes)
        await setup.flush()
        code_ids = [code.id for code in codes]
        orders = [
            await _make_order(
                setup,
                email=f"racer{i}@example.com",
                out_trade_no=f"RACE-{uuid.uuid4().hex[:12].upper()}",
            )
            for i in range(contenders)
        ]
        order_ids = [order.id for order in orders]
        await setup.commit()

    barrier = asyncio.Barrier(contenders)

    async def worker(index: int) -> uuid.UUID | None:
        """Take one code in its own committed transaction.

        Args:
            index: which order this worker represents.

        Returns:
            uuid.UUID | None: the locked code's id, or None when the pool ran dry.
        """
        async with factory() as session:
            async with session.begin():
                # Rendezvous so every worker issues its SELECT at the same
                # instant; without it they would serialise by accident and the
                # test would pass even with the lock removed. wait_for bounds the
                # rendezvous, so a broken barrier fails the test instead of
                # hanging it.
                await asyncio.wait_for(barrier.wait(), timeout=_BARRIER_TIMEOUT)
                row = await acquire_code(
                    session,
                    order_id=order_ids[index],
                    email=f"racer{index}@example.com",
                )
                return row.id if row is not None else None

    results: list[uuid.UUID | None] = []
    locked_holders: list[uuid.UUID | None] = []
    locked_count = 0
    available_count = 0

    try:
        results = await asyncio.wait_for(
            asyncio.gather(*(worker(i) for i in range(contenders))),
            timeout=_CONCURRENCY_TIMEOUT,
        )
        # Snapshot the post-race database state BEFORE cleanup deletes it, so the
        # assertions below run against real rows while the finally block still
        # guarantees those rows are removed even if an assertion would fail.
        async with factory() as verify:
            rows = (
                (
                    await verify.execute(
                        select(ActivationCode).where(ActivationCode.id.in_(code_ids))
                    )
                )
                .scalars()
                .all()
            )
        locked_count = sum(1 for row in rows if row.status == ActivationCodeStatus.LOCKED)
        available_count = sum(1 for row in rows if row.status == ActivationCodeStatus.AVAILABLE)
        locked_holders = [row.order_id for row in rows if row.status == ActivationCodeStatus.LOCKED]
    finally:
        async with factory() as cleanup:
            async with cleanup.begin():
                await cleanup.execute(delete(License).where(License.code_id.in_(code_ids)))
                await cleanup.execute(delete(ActivationCode).where(ActivationCode.id.in_(code_ids)))
                await cleanup.execute(delete(PaymentOrder).where(PaymentOrder.id.in_(order_ids)))
                await cleanup.execute(delete(User).where(User.email.like("racer%@example.com")))
                await _delete_audit_above(cleanup, high_water)

    won = [code_id for code_id in results if code_id is not None]

    # Every code handed out at most once -- the money-losing failure mode.
    assert len(won) == len(set(won)), "the same code was allocated to two orders"
    # And the pool is not oversold: no more winners than codes existed.
    assert len(won) == pool_size
    # The losers get a clean None so the caller refuses to create the order.
    assert results.count(None) == contenders - pool_size
    # Every winner is a code that was actually in the pool.
    assert set(won) <= set(code_ids)

    # Post-race database state: winners LOCKED, losers untouched.
    assert locked_count == pool_size
    assert available_count == 0
    # Each locked code remembers the order that holds it, and no order holds two.
    assert len(locked_holders) == len(set(locked_holders))
    assert set(locked_holders) <= set(order_ids)


@pytest.mark.asyncio
async def test_concurrent_acquire_over_a_single_code_yields_exactly_one_winner(
    engine: AsyncEngine,
) -> None:
    """Squeeze one code with several orders: precisely one may take it.

    The sharpest form of the race. If ``SKIP LOCKED`` were dropped, every worker
    would block on the same row and then all read it as free once the first
    committed -- producing several winners for one code.

    Args:
        engine: engine bound to the scratch database.
    """
    contenders = 6

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as setup:
        high_water = await _audit_high_water(setup)
        lone = _make_code()
        setup.add(lone)
        await setup.flush()
        code_id = lone.id
        orders = [
            await _make_order(
                setup,
                email=f"solo{i}@example.com",
                out_trade_no=f"SOLO-{uuid.uuid4().hex[:12].upper()}",
            )
            for i in range(contenders)
        ]
        order_ids = [order.id for order in orders]
        await setup.commit()

    barrier = asyncio.Barrier(contenders)

    async def worker(index: int) -> uuid.UUID | None:
        """Attempt to take the single code.

        Args:
            index: which order this worker represents.

        Returns:
            uuid.UUID | None: the code id when this worker won, else None.
        """
        async with factory() as session:
            async with session.begin():
                await asyncio.wait_for(barrier.wait(), timeout=_BARRIER_TIMEOUT)
                row = await acquire_code(
                    session, order_id=order_ids[index], email=f"solo{index}@example.com"
                )
                return row.id if row is not None else None

    try:
        results = await asyncio.wait_for(
            asyncio.gather(*(worker(i) for i in range(contenders))),
            timeout=_CONCURRENCY_TIMEOUT,
        )
    finally:
        async with factory() as cleanup:
            async with cleanup.begin():
                await cleanup.execute(delete(ActivationCode).where(ActivationCode.id == code_id))
                await cleanup.execute(delete(PaymentOrder).where(PaymentOrder.id.in_(order_ids)))
                await _delete_audit_above(cleanup, high_water)

    assert results.count(code_id) == 1
    assert results.count(None) == contenders - 1


# ---------------------------------------------------------------------------
# Allocation scope: what may be handed out at all
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_acquire_ignores_codes_outside_the_gateway_pool(
    session: AsyncSession,
) -> None:
    """A code from another channel must never be sold by this one.

    Migration 0005 backfilled historical rows to ``available``, and afdian keeps
    minting its own. Without the batch filter, allocation would happily hand a
    backfilled or afdian-owned code to a payment buyer -- selling something
    another channel already controls.

    Args:
        session: database session.
    """
    foreign = _make_code(batch="offline-2026-spring")
    migrated = _make_code(batch="imported-legacy")
    pooled = _make_code(batch="hupijiao:autumn")
    session.add_all([foreign, migrated, pooled])
    await session.flush()

    order = await _make_order(
        session, email="scope@example.com", out_trade_no=f"SCOPE-{uuid.uuid4().hex[:10].upper()}"
    )

    taken = await acquire_code(session, order_id=order.id, email="scope@example.com")

    assert taken is not None
    assert taken.id == pooled.id
    # The out-of-scope codes are untouched and still redeemable by their own path.
    assert foreign.status == ActivationCodeStatus.AVAILABLE
    assert migrated.status == ActivationCodeStatus.AVAILABLE


@pytest.mark.asyncio
async def test_acquire_skips_a_code_whose_window_has_closed(
    session: AsyncSession,
) -> None:
    """An expired code is never allocated, even before the daily sweep relabels it.

    The sweep only runs once a day, so between a code's deadline passing and the
    sweep noticing, the ``expire_at`` predicate is the only thing standing between
    a buyer and a code that can no longer be redeemed.

    Args:
        session: database session.
    """
    dead = _make_code(expire_at=_now() - timedelta(hours=1))
    live = _make_code(expire_at=_now() + timedelta(days=30))
    session.add_all([dead, live])
    await session.flush()

    order = await _make_order(
        session, email="expiry@example.com", out_trade_no=f"EXP-{uuid.uuid4().hex[:10].upper()}"
    )

    taken = await acquire_code(session, order_id=order.id, email="expiry@example.com")

    assert taken is not None
    assert taken.id == live.id
    assert dead.status == ActivationCodeStatus.AVAILABLE


@pytest.mark.asyncio
async def test_acquire_returns_none_when_the_pool_is_empty(
    session: AsyncSession,
) -> None:
    """An empty pool must fail cleanly rather than issue nothing.

    The migration deliberately leaves the pool empty, so this is the state a
    freshly deployed site is in until an operator generates codes. A None return
    is what makes the caller refuse to create the order -- taking money for
    nothing would be the alternative.

    Args:
        session: database session.
    """
    order = await _make_order(
        session, email="empty@example.com", out_trade_no=f"EMPTY-{uuid.uuid4().hex[:10].upper()}"
    )

    assert await acquire_code(session, order_id=order.id, email="empty@example.com") is None


@pytest.mark.asyncio
async def test_locked_code_is_not_reallocated(session: AsyncSession) -> None:
    """A code already promised to an order is invisible to the next buyer.

    This is the sequential half of the concurrency guarantee: after the first
    order locks a code and commits, a second order must find the pool empty
    rather than re-read the same row as free.

    Args:
        session: database session.
    """
    code = _make_code()
    session.add(code)
    await session.flush()

    first = await _make_order(
        session, email="first@example.com", out_trade_no=f"F-{uuid.uuid4().hex[:10].upper()}"
    )
    second = await _make_order(
        session, email="second@example.com", out_trade_no=f"S-{uuid.uuid4().hex[:10].upper()}"
    )

    won = await acquire_code(session, order_id=first.id, email="first@example.com")
    assert won is not None
    assert won.id == code.id
    assert won.status == ActivationCodeStatus.LOCKED
    assert won.user_email == "first@example.com"
    assert won.locked_at is not None

    # The pool now holds nothing: the only code is spoken for.
    assert await acquire_code(session, order_id=second.id, email="second@example.com") is None


# ---------------------------------------------------------------------------
# Release: getting a code back without reviving a dead one
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_release_returns_an_unpaid_lock_to_the_pool(
    session: AsyncSession,
) -> None:
    """An order that died unpaid must give its code back.

    Without this the pool leaks: every abandoned cart would permanently consume a
    code, and the operator's stock would drain without a single sale.

    Args:
        session: database session.
    """
    code = _make_code(expire_at=_now() + timedelta(days=30))
    session.add(code)
    await session.flush()
    order = await _make_order(
        session, email="abandon@example.com", out_trade_no=f"AB-{uuid.uuid4().hex[:10].upper()}"
    )

    locked = await acquire_code(session, order_id=order.id, email="abandon@example.com")
    assert locked is not None

    await release_code(session, code_id=locked.id)
    await session.refresh(locked)

    assert locked.status == ActivationCodeStatus.AVAILABLE
    assert locked.order_id is None
    assert locked.locked_at is None
    # The email is deliberately retained: it records that this code was once
    # offered there, which is what an operator needs for a disputed order.
    assert locked.user_email == "abandon@example.com"


@pytest.mark.asyncio
async def test_release_never_revives_a_used_code(session: AsyncSession) -> None:
    """A redeemed code must not re-enter circulation, whatever calls release.

    Cancellation is triggered by a timeout sweep that cannot tell a paid order
    from an abandoned one by itself. If release could flip USED back to
    AVAILABLE, the same code would be sold a second time -- the worst failure in
    this module.

    Args:
        session: database session.
    """
    code = _make_code()
    session.add(code)
    await session.flush()
    order = await _make_order(
        session, email="used@example.com", out_trade_no=f"USED-{uuid.uuid4().hex[:10].upper()}"
    )

    await acquire_code(session, order_id=order.id, email="used@example.com")
    await bind_code(session, code_id=code.id, email="used@example.com")
    await session.refresh(code)
    assert code.status == ActivationCodeStatus.USED

    await release_code(session, code_id=code.id)
    await session.refresh(code)

    assert code.status == ActivationCodeStatus.USED
    assert code.used_at is not None


@pytest.mark.asyncio
async def test_release_marks_a_code_that_expired_while_locked(
    session: AsyncSession,
) -> None:
    """A code whose window closed while locked is retired, not recycled.

    Returning it to AVAILABLE would put an unredeemable code back on sale: the
    next buyer would pay, receive it, and find it dead.

    Args:
        session: database session.
    """
    code = _make_code(expire_at=_now() + timedelta(days=30))
    session.add(code)
    await session.flush()
    order = await _make_order(
        session, email="stale@example.com", out_trade_no=f"STALE-{uuid.uuid4().hex[:10].upper()}"
    )
    locked = await acquire_code(session, order_id=order.id, email="stale@example.com")
    assert locked is not None

    # Simulate the order sitting unpaid until the redemption window closed.
    code.expire_at = _now() - timedelta(minutes=1)
    await session.flush()

    await release_code(session, code_id=code.id)
    await session.refresh(code)

    assert code.status == ActivationCodeStatus.EXPIRED
    assert code.order_id is None


@pytest.mark.asyncio
async def test_release_of_an_unknown_code_is_a_noop(session: AsyncSession) -> None:
    """Cancelling an order whose code row is gone must not fail.

    ``payment_orders.code_id`` is ``ON DELETE SET NULL``, so an order can outlive
    its code. The sweep cancels such orders, and a raise here would abort the
    whole cleanup run over one stale row.

    Args:
        session: database session.
    """
    await release_code(session, code_id=uuid.uuid4())


# ---------------------------------------------------------------------------
# Binding: one payment, exactly one entitlement
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bind_is_idempotent_across_repeated_callbacks(
    session: AsyncSession,
) -> None:
    """A retried callback must not issue a second licence.

    An admin may confirm the same receipt twice, and the afdian poll fallback can
    confirm the same payment independently. Both reach :func:`bind_code`. Issuing
    twice would either violate the unique constraint and fail a paid order, or --
    worse -- grant two entitlements for one payment.

    Args:
        session: database session.
    """
    code = _make_code()
    session.add(code)
    await session.flush()
    order = await _make_order(
        session, email="retry@example.com", out_trade_no=f"RT-{uuid.uuid4().hex[:10].upper()}"
    )
    locked = await acquire_code(session, order_id=order.id, email="retry@example.com")
    assert locked is not None

    first = await bind_code(session, code_id=code.id, email="retry@example.com")
    second = await bind_code(session, code_id=code.id, email="retry@example.com")
    third = await bind_code(session, code_id=code.id, email="RETRY@example.com ")

    # Same licence object every time -- including for a differently-cased and
    # padded address, which must normalise to the same account.
    assert first.id == second.id == third.id

    rows = (
        (await session.execute(select(License).where(License.code_id == code.id))).scalars().all()
    )
    assert len(rows) == 1

    users = (
        (await session.execute(select(User).where(User.email == "retry@example.com")))
        .scalars()
        .all()
    )
    assert len(users) == 1

    await session.refresh(code)
    assert code.status == ActivationCodeStatus.USED
    assert code.seats_used == 1


@pytest.mark.asyncio
async def test_bind_creates_a_passwordless_account_for_a_new_buyer(
    session: AsyncSession,
) -> None:
    """Payment captures an email, not a registration, so the account is made here.

    The buyer signs in afterwards with an emailed verification code. If this did
    not happen, a paying customer would have a licence attached to no account and
    no way to reach it.

    Args:
        session: database session.
    """
    email = f"new-{uuid.uuid4().hex[:8]}@example.com"
    code = _make_code(kind=CodeKind.FULL, expire_at=_now() + timedelta(days=365))
    session.add(code)
    await session.flush()

    licence = await bind_code(session, code_id=code.id, email=email)

    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    assert user is not None
    assert user.role == UserRole.USER
    assert user.status == UserStatus.ACTIVE
    assert licence.user_id == user.id
    assert licence.status == LicenseStatus.ACTIVE
    # A paid tier may download attachments; only TRIAL may not.
    assert licence.allow_download is True
    # The licence window is the code's redemption window.
    assert licence.expire_at == code.expire_at


@pytest.mark.asyncio
async def test_trial_codes_grant_no_download(session: AsyncSession) -> None:
    """The one concrete capability difference between tiers.

    Args:
        session: database session.
    """
    email = f"trial-{uuid.uuid4().hex[:8]}@example.com"
    code = _make_code(kind=CodeKind.TRIAL)
    session.add(code)
    await session.flush()

    licence = await bind_code(session, code_id=code.id, email=email)

    assert licence.allow_download is False


@pytest.mark.asyncio
async def test_bind_renews_a_lapsed_licence_instead_of_stranding_the_buyer(
    session: AsyncSession,
) -> None:
    """A returning customer whose licence expired must get access back.

    ``licenses.user_id`` is unique, so a second licence row is impossible. The
    alternative to reactivating the existing row is the worst outcome in this
    module: the code is consumed, the payment is taken, and the buyer stays
    locked out.

    Args:
        session: database session.
    """
    email = f"returning-{uuid.uuid4().hex[:8]}@example.com"
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()

    old_code = _make_code(expire_at=_now() - timedelta(days=10))
    session.add(old_code)
    await session.flush()
    old_licence = License(
        user_id=user.id,
        code_id=old_code.id,
        start_at=_now() - timedelta(days=375),
        expire_at=_now() - timedelta(days=10),
        status=LicenseStatus.EXPIRED,
        allow_download=True,
    )
    session.add(old_licence)
    await session.flush()
    old_licence_id = old_licence.id

    new_code = _make_code(expire_at=_now() + timedelta(days=365))
    session.add(new_code)
    await session.flush()

    renewed = await bind_code(session, code_id=new_code.id, email=email)

    assert renewed.id == old_licence_id, "renewal must reuse the existing row"
    assert renewed.status == LicenseStatus.ACTIVE
    assert renewed.code_id == new_code.id
    assert renewed.expire_at == new_code.expire_at

    rows = (
        (await session.execute(select(License).where(License.user_id == user.id))).scalars().all()
    )
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_bind_consumes_the_code_when_the_account_already_holds_a_valid_licence(
    session: AsyncSession,
) -> None:
    """A genuine double purchase keeps the existing access and records the code as spent.

    Order creation rejects an email with a valid licence up front, so this is only
    reachable through a race. Raising here would fail a paid callback, and leaving
    the code AVAILABLE would let it be sold again -- so it is consumed, access is
    left alone, and an operator sees the warning.

    Args:
        session: database session.
    """
    email = f"double-{uuid.uuid4().hex[:8]}@example.com"
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()

    first_code = _make_code(expire_at=_now() + timedelta(days=365))
    session.add(first_code)
    await session.flush()
    existing = await bind_code(session, code_id=first_code.id, email=email)

    second_code = _make_code(expire_at=_now() + timedelta(days=730))
    session.add(second_code)
    await session.flush()

    result = await bind_code(session, code_id=second_code.id, email=email)

    # The buyer keeps what they already had; nothing is extended by a race.
    assert result.id == existing.id
    assert result.expire_at == first_code.expire_at
    # But the second code is spent, so it cannot be handed to anyone else.
    await session.refresh(second_code)
    assert second_code.status == ActivationCodeStatus.USED

    rows = (
        (await session.execute(select(License).where(License.user_id == user.id))).scalars().all()
    )
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_bind_of_an_unknown_code_raises(session: AsyncSession) -> None:
    """A callback for a code that does not exist must not invent an entitlement.

    Args:
        session: database session.
    """
    from app.core.errors import NotFound

    with pytest.raises(NotFound):
        await bind_code(session, code_id=uuid.uuid4(), email="ghost@example.com")


# ---------------------------------------------------------------------------
# Generation: the pool entry point
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generate_pool_stores_digests_only_and_scopes_the_batch(
    session: AsyncSession,
) -> None:
    """Plaintexts are returned exactly once; only digests are persisted.

    A database leak must not yield usable codes. This also pins the batch prefix,
    because :func:`acquire_code` relies on it to keep the pool closed.

    Args:
        session: database session.
    """
    plaintexts = await generate_pool(
        session,
        count=4,
        kind=CodeKind.FULL,
        expire_days=30,
        length=16,
        label="autumn-launch",
    )

    assert len(plaintexts) == 4
    assert len(set(plaintexts)) == 4
    # The generator returns the operator-facing ``XXXX-XXXX-XXXX-XXXX`` shape, so
    # the character count is the normalised body length, not the raw string length.
    assert all(len(normalize_activation_code(text)) == 16 for text in plaintexts)
    assert all(text.count("-") == 3 for text in plaintexts)

    rows = (
        (
            await session.execute(
                select(ActivationCode).where(ActivationCode.batch == "hupijiao:autumn-launch")
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 4
    assert all(row.status == ActivationCodeStatus.AVAILABLE for row in rows)
    # The digest, never the code itself.
    stored = {row.code_hash for row in rows}
    assert stored == {hash_activation_code(text) for text in plaintexts}
    assert not (stored & set(plaintexts))
    # The prefix is an identification aid only, and never enough to redeem.
    assert all(len(row.code_prefix or "") == 8 for row in rows)

    # Generated codes are immediately allocatable.
    order = await _make_order(
        session, email="gen@example.com", out_trade_no=f"GEN-{uuid.uuid4().hex[:10].upper()}"
    )
    assert await acquire_code(session, order_id=order.id, email="gen@example.com") is not None


@pytest.mark.asyncio
async def test_generate_pool_rejects_out_of_range_requests(
    session: AsyncSession,
) -> None:
    """Fat-fingered counts and lengths are refused before touching the database.

    Args:
        session: database session.
    """
    from app.core.errors import BadRequest

    for count in (0, -1, 10_001):
        with pytest.raises(BadRequest):
            await generate_pool(session, count=count, kind=CodeKind.FULL, expire_days=30)

    for length in (4, 7, 36, 15):
        with pytest.raises(BadRequest):
            await generate_pool(session, count=1, kind=CodeKind.FULL, expire_days=30, length=length)


@pytest.mark.asyncio
async def test_generate_pool_with_zero_days_never_expires(session: AsyncSession) -> None:
    """``expire_days=0`` means unlimited, not "expired immediately".

    Args:
        session: database session.
    """
    await generate_pool(
        session, count=2, kind=CodeKind.INTERNAL, expire_days=0, label="never-expires"
    )

    rows = (
        (
            await session.execute(
                select(ActivationCode).where(ActivationCode.batch == "hupijiao:never-expires")
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2
    assert all(row.expire_at is None for row in rows)

    # And they are allocatable, since the expiry predicate admits NULL.
    order = await _make_order(
        session, email="never@example.com", out_trade_no=f"NEV-{uuid.uuid4().hex[:10].upper()}"
    )
    assert await acquire_code(session, order_id=order.id, email="never@example.com") is not None
