"""P1-2 acceptance: B-group activation-code redemption chain (B2 / B3 / B4).

What the master prompt requires and what this file pins:

* **B4 four steps** -- validate the code → create-or-bind the account → write a
  ``user_activations`` ledger row → grant access to the bound space. Before this
  stage the redemption path stopped after minting a licence: step 3 had no
  landing spot (``user_activations`` was created in P1-1 but never written) and
  step 4 ignored ``code.space_id``, granting every code site-wide access.
* **B2** -- only the hash is stored; the plaintext exists once, in the generation
  response. Redemption honours ``valid_from`` (the window START), ``seats``
  (limited uses) and ``revoked_at`` (revocation).
* **B4 privilege floor** -- redemption can only ever produce ``role=user``.

These run on the ordinary ``conftest`` ``session`` fixture (rollback per test):
the redemption chain is plain ORM writes with no dependency on the migration-only
search functions, so the ``create_all`` database is sufficient and much faster
than a migrated one. The H5 isolation cases are the ones that need the migrated
database, and they live in their own module.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ErrorCode, Unauthorized
from app.core.security import generate_pool_code, hash_activation_code
from app.models.activation import ActivationCode
from app.models.enums import (
    ActivationCodeStatus,
    CodeKind,
    LicenseStatus,
    SpaceVisibility,
    UserRole,
    UserStatus,
)
from app.models.space import Space
from app.models.user import User
from app.models.user_activation import UserActivation
from app.services.auth import redeem_activation_code


def _now() -> datetime:
    """Timezone-aware current UTC time."""
    return datetime.now(UTC)


async def _make_user(session: AsyncSession, *, email: str) -> User:
    """Create a licence-less reader.

    Args:
        session: database session.
        email: unique address.

    Returns:
        User: the flushed account, ``role=user``.
    """
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _make_space(session: AsyncSession, *, slug: str) -> Space:
    """Create a library.

    Args:
        session: database session.
        slug: URL identifier.

    Returns:
        Space: the flushed library.
    """
    space = Space(name=slug.upper(), slug=slug, visibility=SpaceVisibility.LICENSED)
    session.add(space)
    await session.flush()
    return space


def _make_code(
    *,
    space_id: uuid.UUID | None = None,
    seats: int = 1,
    valid_from: datetime | None = None,
    expire_at: datetime | None = None,
    batch: str = "test-batch",
    status: ActivationCodeStatus = ActivationCodeStatus.AVAILABLE,
    revoked_at: datetime | None = None,
) -> tuple[str, ActivationCode]:
    """Build a plaintext code and its unsaved row.

    Args:
        space_id: the single book the code unlocks, or None for whole-site.
        seats: how many accounts may redeem it.
        valid_from: start of the redemption window; None means "immediately".
        expire_at: end of the redemption window; None means "never".
        batch: generation label.
        status: position in the pool.
        revoked_at: when an admin disabled it, if ever.

    Returns:
        tuple[str, ActivationCode]: the plaintext (never stored) and the row
        (hash only), not yet added to a session.
    """
    plaintext = generate_pool_code(length=16)
    row = ActivationCode(
        code_hash=hash_activation_code(plaintext),
        code_prefix=plaintext[:8],
        batch=batch,
        kind=CodeKind.FULL,
        seats=seats,
        seats_used=0,
        expire_at=expire_at,
        valid_from=valid_from,
        space_id=space_id,
        status=status,
        revoked_at=revoked_at,
    )
    return (plaintext, row)


# ---------------------------------------------------------------------------
# B4 step 3 — redemption writes the user_activations ledger
# ---------------------------------------------------------------------------


async def test_redeem_writes_a_user_activation_ledger_row(session: AsyncSession) -> None:
    """Redeeming must record the event in ``user_activations`` (B4 step 3).

    The ledger is what makes "this user redeemed this code for this book"
    queryable after the fact; the licence row alone is per-user current state and
    cannot express a redemption history. P1-1 created the table but nothing wrote
    to it -- this is the assertion that closes that gap.
    """
    space = await _make_space(session, slug="ledger-book")
    plaintext, code = _make_code(space_id=space.id)
    session.add(code)
    user = await _make_user(session, email="ledger@example.com")
    await session.flush()

    licence = await redeem_activation_code(
        session, raw_code=plaintext, user=user, request_ip="127.0.0.1"
    )
    assert licence.status == LicenseStatus.ACTIVE

    rows = (
        await session.execute(select(UserActivation).where(UserActivation.user_id == user.id))
    ).scalars().all()
    assert len(rows) == 1, "B4 step 3 违反：兑换未写 user_activations 账本"
    assert rows[0].code_id == code.id
    assert rows[0].space_id == space.id
    assert rows[0].activated_at is not None


# ---------------------------------------------------------------------------
# B4 step 4 — redemption grants exactly the bound space
# ---------------------------------------------------------------------------


async def test_redeem_grants_only_the_bound_space(session: AsyncSession) -> None:
    """A code bound to one book grants that book, not the whole site (B4 step 4).

    Before this stage every redemption set ``space_ids=None`` (whole-site), so a
    code the operator scoped to a single book silently unlocked the entire
    library. The licence whitelist is what ``scope_from_context`` narrows reads
    by, so getting it wrong here leaks every other book.
    """
    bound = await _make_space(session, slug="bound-book")
    other = await _make_space(session, slug="other-book")
    plaintext, code = _make_code(space_id=bound.id)
    session.add(code)
    user = await _make_user(session, email="bound@example.com")
    await session.flush()

    licence = await redeem_activation_code(
        session, raw_code=plaintext, user=user, request_ip="127.0.0.1"
    )
    assert licence.space_ids == [str(bound.id)], "B4 step 4 违反：绑定码授予了错误的 space 范围"
    assert str(other.id) not in (licence.space_ids or [])


async def test_redeem_whole_site_code_grants_all_spaces(session: AsyncSession) -> None:
    """A whole-site code (``space_id`` NULL) still grants everything (B4 step 4).

    This is the control for the test above: the narrowing must be driven by the
    code's own ``space_id``, not by a blanket restriction that would break
    whole-site codes -- which is what every pre-existing code is.
    """
    plaintext, code = _make_code(space_id=None)
    session.add(code)
    user = await _make_user(session, email="site@example.com")
    await session.flush()

    licence = await redeem_activation_code(
        session, raw_code=plaintext, user=user, request_ip="127.0.0.1"
    )
    assert licence.space_ids is None, "全站码应当授予全部 space（space_ids=None）"
    ledger = (
        await session.execute(select(UserActivation).where(UserActivation.user_id == user.id))
    ).scalar_one()
    assert ledger.space_id is None


# ---------------------------------------------------------------------------
# B2 — valid_from window start
# ---------------------------------------------------------------------------


async def test_redeem_rejects_a_code_before_its_valid_from(session: AsyncSession) -> None:
    """A code whose window has not opened yet cannot be redeemed (B2).

    ``valid_from`` is what lets an operator pre-generate next semester's batch and
    hand it out early without it working early. Ignoring it -- as the code did
    before this stage -- makes the field decorative.
    """
    plaintext, code = _make_code(valid_from=_now() + timedelta(days=1))
    session.add(code)
    user = await _make_user(session, email="early@example.com")
    await session.flush()

    with pytest.raises(Unauthorized) as exc_info:
        await redeem_activation_code(
            session, raw_code=plaintext, user=user, request_ip="127.0.0.1"
        )
    assert exc_info.value.code == ErrorCode.ACTIVATION_CODE_INVALID

    # Control: the same code redeems once its window has opened.
    code.valid_from = _now() - timedelta(days=1)
    await session.flush()
    user2 = await _make_user(session, email="ontime@example.com")
    await session.flush()
    licence = await redeem_activation_code(
        session, raw_code=plaintext, user=user2, request_ip="127.0.0.1"
    )
    assert licence.status == LicenseStatus.ACTIVE


# ---------------------------------------------------------------------------
# B2 — limited uses (seats)
# ---------------------------------------------------------------------------


async def test_redeem_enforces_the_seat_limit(session: AsyncSession) -> None:
    """A ``seats``-limited code stops granting once exhausted (B2 limited uses).

    Two seats, three distinct readers: the first two redeem and each get their own
    ledger row, the third is refused. Distinct readers because ``licenses.user_id``
    is unique -- one account can only ever hold one licence, so "limited uses" is
    necessarily about distinct accounts.
    """
    plaintext, code = _make_code(seats=2)
    session.add(code)
    await session.flush()
    code_id = code.id

    winners = []
    for index in range(2):
        user = await _make_user(session, email=f"seat{index}@example.com")
        await session.flush()
        licence = await redeem_activation_code(
            session, raw_code=plaintext, user=user, request_ip="127.0.0.1"
        )
        winners.append(licence.user_id)
    assert len(set(winners)) == 2

    third = await _make_user(session, email="seat2@example.com")
    await session.flush()
    with pytest.raises(Unauthorized) as exc_info:
        await redeem_activation_code(
            session, raw_code=plaintext, user=third, request_ip="127.0.0.1"
        )
    assert exc_info.value.code == ErrorCode.ACTIVATION_CODE_USED

    ledger = (
        await session.execute(select(UserActivation).where(UserActivation.code_id == code_id))
    ).scalars().all()
    assert len(ledger) == 2, "限次码应当恰好留下两条兑换账本"


# ---------------------------------------------------------------------------
# B2 — revocation
# ---------------------------------------------------------------------------


async def test_revoked_code_cannot_be_redeemed(session: AsyncSession) -> None:
    """A revoked code is refused at redemption (B2 revocation)."""
    plaintext, code = _make_code(revoked_at=_now(), status=ActivationCodeStatus.REVOKED)
    session.add(code)
    user = await _make_user(session, email="revoked@example.com")
    await session.flush()

    with pytest.raises(Unauthorized) as exc_info:
        await redeem_activation_code(
            session, raw_code=plaintext, user=user, request_ip="127.0.0.1"
        )
    assert exc_info.value.code == ErrorCode.ACTIVATION_CODE_REVOKED


async def test_revoke_marks_the_code_and_writes_an_audit(session: AsyncSession) -> None:
    """The revoke service disables the code and records who did it (B2).

    Revocation must be durable state, not a transient flag: it sets ``revoked_at``
    AND moves the pool status to ``REVOKED`` so the allocation query and the
    redemption check agree. It is idempotent -- revoking twice is not an error.
    """
    from app.models.log import AuditLog
    from app.services.code_pool_service import revoke_activation_code

    _plaintext, code = _make_code()
    session.add(code)
    admin = User(email="revoker@example.com", role=UserRole.ADMIN, status=UserStatus.ACTIVE)
    session.add(admin)
    await session.flush()

    result = await revoke_activation_code(session, code_id=code.id, admin_id=admin.id)
    assert result.revoked_at is not None
    assert result.status == ActivationCodeStatus.REVOKED

    audits = (
        await session.execute(
            select(AuditLog).where(AuditLog.target_id == (code.code_prefix or ""))
        )
    ).scalars().all()
    assert any(a.action == "code_revoke" for a in audits), "吊销必须留下审计记录"

    # Idempotent: a second revoke does not raise or duplicate the timestamp.
    first_revoked_at = result.revoked_at
    again = await revoke_activation_code(session, code_id=code.id, admin_id=admin.id)
    assert again.revoked_at == first_revoked_at


# ---------------------------------------------------------------------------
# B2 — only the hash is stored
# ---------------------------------------------------------------------------


async def test_plaintext_is_never_stored_only_its_hash(session: AsyncSession) -> None:
    """The database holds the digest, never the plaintext (B2).

    Asserted against the actual stored columns rather than trusting the model:
    a leak of the plaintext column would let anyone with a database dump redeem
    unused codes, which is the whole threat ``code_hash`` exists to stop.
    """
    plaintext, code = _make_code()
    session.add(code)
    await session.flush()

    stored = (
        await session.execute(select(ActivationCode).where(ActivationCode.id == code.id))
    ).scalar_one()
    assert stored.code_hash == hash_activation_code(plaintext)
    assert plaintext not in (stored.code_hash, stored.code_prefix, stored.batch, stored.note or "")
    assert stored.code_prefix == plaintext[:8], "prefix is a lookup aid, not the code"


# ---------------------------------------------------------------------------
# B2 — revocation through the admin endpoint
# ---------------------------------------------------------------------------


@pytest.fixture
async def admin_client(session: AsyncSession) -> AsyncIterator[tuple[AsyncClient, str]]:
    """An ASGI client plus a real admin-audience bearer token.

    Yields:
        AsyncIterator[tuple[AsyncClient, str]]: client and ``Authorization`` value.
    """
    from app.db.session import get_db
    from app.main import create_app
    from app.services.auth import create_session_pair, get_user_by_email

    session.add(
        User(email="endpoint-admin@example.com", role=UserRole.ADMIN, status=UserStatus.ACTIVE)
    )
    await session.flush()
    # Re-fetched through get_user_by_email rather than used straight from
    # session.add: that lookup eager-loads ``entitlement``, which
    # create_session_pair -> user_to_out reads. A freshly flushed user has the
    # relationship unloaded and touching it raises MissingGreenlet -- the trap
    # auth.py documents and test_api_admin_and_public.py works around the same way.
    admin = await get_user_by_email(session, "endpoint-admin@example.com")
    assert admin is not None
    pair = await create_session_pair(
        session, user=admin, audience="kb-site-admin", request_ip="127.0.0.1"
    )

    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield (client, f"Bearer {pair.access_token}")
    app.dependency_overrides.clear()


async def test_admin_can_revoke_a_code_through_the_endpoint(
    session: AsyncSession, admin_client: tuple[AsyncClient, str]
) -> None:
    """``POST /api/v1/admin/activation-codes/{id}/revoke`` disables a code (B2).

    Driven over HTTP with a real admin token so the test covers the wiring, not
    just the service: an unmounted route would pass a service-level test and still
    ship unreachable, which is exactly the defect ``test_router_assembly`` exists
    to catch.
    """
    client, auth = admin_client
    _plaintext, code = _make_code(batch="endpoint-batch")
    session.add(code)
    await session.commit()

    response = await client.post(
        f"/api/v1/admin/activation-codes/{code.id}/revoke", headers={"Authorization": auth}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["status"] == ActivationCodeStatus.REVOKED.value

    await session.refresh(code)
    assert code.revoked_at is not None
    assert code.status == ActivationCodeStatus.REVOKED


# ---------------------------------------------------------------------------
# B2 — the GENERATION side of 限次 / 绑定书 / 有效期起点
# ---------------------------------------------------------------------------


async def test_generate_can_mint_a_multi_seat_code(session: AsyncSession) -> None:
    """The generator can produce a code redeemable more than once (B2 限次).

    This is the half the redemption tests cannot see. ``seats`` was already
    enforced at redemption, but EVERY generation path hard-coded ``seats=1``
    (``generate_pool`` and the afdian mint), so no operator could ever produce a
    multi-use code -- the limit was enforced on a value nobody could set above 1.
    A feature that only exists on the consuming side is not delivered.
    """
    from app.services.code_pool_service import generate_pool

    plaintexts = await generate_pool(
        session,
        count=2,
        kind=CodeKind.FULL,
        expire_days=0,
        label="multi",
        seats=3,
    )
    assert len(plaintexts) == 2

    rows = (
        await session.execute(
            select(ActivationCode).where(ActivationCode.batch == "hupijiao:multi")
        )
    ).scalars().all()
    assert len(rows) == 2
    for row in rows:
        assert row.seats == 3, "B2 违反：生成器没有把 seats 写进码"
        assert row.seats_left == 3

    # And it really is redeemable three times by three distinct accounts, then
    # refused on the fourth -- proving the produced value is wired to the check.
    code_id = rows[0].id
    for index in range(3):
        user = await _make_user(session, email=f"multiseat{index}@example.com")
        await session.flush()
        await redeem_activation_code(
            session, raw_code=plaintexts[0], user=user, request_ip="127.0.0.1"
        )
    fourth = await _make_user(session, email="multiseat3@example.com")
    await session.flush()
    with pytest.raises(Unauthorized) as exc_info:
        await redeem_activation_code(
            session, raw_code=plaintexts[0], user=fourth, request_ip="127.0.0.1"
        )
    assert exc_info.value.code == ErrorCode.ACTIVATION_CODE_USED

    ledger = (
        await session.execute(select(UserActivation).where(UserActivation.code_id == code_id))
    ).scalars().all()
    assert len(ledger) == 3, "限次码应当留下三条兑换账本"


async def test_generate_can_bind_a_code_to_one_space(session: AsyncSession) -> None:
    """The generator can scope a batch to a single book (B2 绑定某本书).

    ``ActivationCode.space_id`` existed and the redemption path honoured it, but
    nothing could SET it: every generated code was whole-site. So a book-scoped
    code was unreachable in production even though the column and the check were
    both in place.
    """
    from app.services.code_pool_service import generate_pool

    space = await _make_space(session, slug="generated-bound")
    plaintexts = await generate_pool(
        session,
        count=1,
        kind=CodeKind.FULL,
        expire_days=0,
        label="bound",
        space_id=space.id,
    )
    row = (
        await session.execute(
            select(ActivationCode).where(ActivationCode.batch == "hupijiao:bound")
        )
    ).scalar_one()
    assert row.space_id == space.id, "B2 违反：生成器没有把 space_id 写进码"

    user = await _make_user(session, email="gen-bound@example.com")
    await session.flush()
    licence = await redeem_activation_code(
        session, raw_code=plaintexts[0], user=user, request_ip="127.0.0.1"
    )
    assert licence.space_ids == [str(space.id)], "生成的绑定码兑换后应只授予该书"


async def test_generate_can_set_a_validity_start(session: AsyncSession) -> None:
    """The generator can set ``valid_from`` so a batch opens later (B2 有效期).

    An operator pre-generating next semester's batch needs a START, not just an
    expiry. Without this the column is decorative: every code is live the moment
    it is created.
    """
    from app.services.code_pool_service import generate_pool

    opens_in_days = 7
    await generate_pool(
        session,
        count=1,
        kind=CodeKind.FULL,
        expire_days=30,
        label="future",
        valid_from_days=opens_in_days,
    )
    row = (
        await session.execute(
            select(ActivationCode).where(ActivationCode.batch == "hupijiao:future")
        )
    ).scalar_one()
    assert row.valid_from is not None, "B2 违反：生成器没有把 valid_from 写进码"
    assert row.is_not_yet_valid is True, "该码此刻应当尚未生效"
    assert row.valid_from > _now()


async def test_generate_defaults_leave_existing_behaviour_unchanged(
    session: AsyncSession,
) -> None:
    """Omitting the new arguments reproduces today's codes exactly (regression).

    The three new parameters are additive on purpose: the payment pool calls
    ``generate_pool`` without them, and those codes must stay single-use,
    whole-site and immediately valid. A default that quietly changed would alter
    live payment behaviour.
    """
    from app.services.code_pool_service import generate_pool

    await generate_pool(
        session, count=1, kind=CodeKind.FULL, expire_days=0, label="plain"
    )
    row = (
        await session.execute(
            select(ActivationCode).where(ActivationCode.batch == "hupijiao:plain")
        )
    ).scalar_one()
    assert row.seats == 1
    assert row.space_id is None
    assert row.valid_from is None
    assert row.is_not_yet_valid is False


async def test_generate_rejects_an_out_of_range_seat_count(session: AsyncSession) -> None:
    """A nonsense seat count is refused rather than stored (B2 guard).

    ``seats=0`` would mint a code nobody can redeem, and a huge value would let
    one leaked code grant the whole site. Both are operator typos worth catching
    at the boundary, matching how ``count`` and ``length`` are already validated.
    """
    from app.core.errors import BadRequest
    from app.services.code_pool_service import generate_pool

    for bad in (0, -1, 100_000):
        with pytest.raises(BadRequest):
            await generate_pool(
                session,
                count=1,
                kind=CodeKind.FULL,
                expire_days=0,
                seats=bad,
            )


async def test_admin_can_generate_a_multi_seat_code_through_the_endpoint(
    session: AsyncSession, admin_client: tuple[AsyncClient, str]
) -> None:
    """The admin endpoint accepts and persists the new fields (B2 wiring).

    Service-level support alone would still leave the operator unable to use it:
    the request schema has to carry the fields and the handler has to pass them
    through. Asserted over HTTP for the same reason the revoke endpoint is.
    """
    client, auth = admin_client
    space = await _make_space(session, slug="endpoint-bound")
    await session.commit()

    response = await client.post(
        "/api/v1/admin/payments/pool/generate",
        headers={"Authorization": auth},
        json={
            "count": 1,
            "kind": "full",
            "expire_days": 0,
            "label": "endpoint-multi",
            "seats": 4,
            "space_id": str(space.id),
            "valid_from_days": 2,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 0

    row = (
        await session.execute(
            select(ActivationCode).where(ActivationCode.batch == "hupijiao:endpoint-multi")
        )
    ).scalar_one()
    assert row.seats == 4
    assert row.space_id == space.id
    assert row.valid_from is not None
    # B2: the response carries plaintext once; the stored row carries only the hash.
    codes = response.json()["data"]["codes"]
    assert len(codes) == 1
    assert row.code_hash == hash_activation_code(codes[0])
    assert codes[0] not in (row.code_hash, row.batch, row.note or "")
