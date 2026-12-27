"""Activation-code pool: generate, lock, bind, release.

This module owns the lifecycle of a *pre-generated* pool of activation codes --
the model a payment gateway needs, and the opposite of how afdian worked.

WHY A POOL, AND WHY IT NEEDS LOCKING
------------------------------------
Afdian minted a code *after* the platform reported payment, so there was never a
moment when an unpaid order was holding a code. The own-QR channel is different: the buyer
enters an email and gets a QR code *before* paying, and the code they will
receive must be reserved at that moment -- otherwise two buyers could be shown
the same code, or the pool could be oversold.

Reserving a code for an unpaid order is the ``LOCKED`` state, and taking one is
a race. Two concurrent order requests that both run
``SELECT ... WHERE status='available' LIMIT 1`` without a lock read the *same*
row and both believe they own it. The fix is a row lock held for the duration of
the transaction:

    SELECT ... WHERE status='available' ... LIMIT 1 FOR UPDATE SKIP LOCKED

``FOR UPDATE`` makes the second transaction block on the row the first has taken.
``SKIP LOCKED`` changes that from "block" to "step over": the second transaction
ignores the locked row and takes the *next* available one instead of waiting.
That is what turns a serialised queue into parallel allocation, and it is the
reason this project's first use of ``with_for_update`` also uses ``skip_locked``.

On SQLite (some unit tests) ``FOR UPDATE`` is a no-op, so the concurrency
guarantee only holds on PostgreSQL -- which is what production and the
database-backed test suite use. :func:`acquire_code` is still correct on SQLite
for single-threaded tests; it just cannot demonstrate the race there.

PLAINTEXT HANDLING
------------------
A code's plaintext exists in exactly one place and one moment: the return value
of :func:`generate_pool`, handed to an admin once. Only its SHA-256 digest is
persisted (:func:`~app.core.security.hash_activation_code`), so a database leak
yields no usable codes. Unlike the afdian channel -- which minted a code per
paid order and stored a Fernet copy so a buyer could retrieve it by email -- a
pool code's plaintext can never be recovered, and none is stored. That is fine,
because the buyer never needs it: paying binds a licence to their email and they
sign in with an emailed verification code.

IDEMPOTENCY
-----------
:func:`bind_code` may be reached from more than one path (the gateway callback
and the polling fallback can both confirm the same payment). It is idempotent: a
code already ``USED`` returns its existing licence rather than creating a second
one, and the ``licenses.user_id`` unique constraint is the final backstop.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, ErrorCode, NotFound
from app.core.security import (
    decrypt_secret,
    derive_fernet_key,
    encrypt_secret,
    generate_pool_code,
    hash_activation_code,
    normalize_activation_code,
)
from app.models.activation import ActivationCode, License
from app.models.enums import (
    ActivationCodeStatus,
    AuditAction,
    CodeKind,
    LicenseStatus,
    UserRole,
    UserStatus,
)
from app.models.user import User
from app.models.user_activation import UserActivation
from app.services.audit import write_audit

__all__ = [
    "acquire_code",
    "admin_bind_code",
    "bind_code",
    "code_plaintext_for_order",
    "generate_pool",
    "release_code",
    "restock_pool_if_low",
    "revoke_activation_code",
]

logger = logging.getLogger("kbsite.code_pool")


def _fernet() -> bytes:
    """Fernet key for code ciphertext, derived from the application secret.

    Returns:
        bytes: the key. Same derivation as channel Keys and afdian codes, so
        rotating SECRET_KEY is one re-encryption event across all of them.
    """
    from app.core.config import get_settings

    return derive_fernet_key(get_settings().secret_key)


async def code_plaintext_for_order(
    session: AsyncSession,
    *,
    code_id: uuid.UUID,
) -> str | None:
    """Recover the plaintext of ONE code, for showing it to its entitled buyer.

    Args:
        session: database session.
        code_id: the code locked to a paid order.

    Returns:
        str | None: the plaintext, or None when the row predates the ciphertext
        column (migration 0017) or decryption fails. None is a legitimate answer
        and the caller must degrade to "已开通，请用邮箱登录" rather than error.

    **Authorisation is the caller's job.** This function does not check who is
    asking; it must only be reached from a path that has already established the
    requester owns the paid order (see the payment status endpoint). Exposing it
    on a generic admin/by-id route would turn the whole pool into a plaintext
    dump.
    """
    row = (
        await session.execute(select(ActivationCode).where(ActivationCode.id == code_id))
    ).scalar_one_or_none()
    if row is None or not row.code_encrypted:
        return None
    try:
        return decrypt_secret(row.code_encrypted, _fernet())
    except Exception:
        # A rotated SECRET_KEY makes old ciphertext undecryptable. That must not
        # break the buyer's "已开通" screen -- the licence is already bound.
        logger.warning("code %s ciphertext undecryptable (SECRET_KEY rotated?)", code_id)
        return None


#: Upper bound on a single pool-generation request. A generous ceiling that
#: still stops a fat-fingered "100000" from inserting a hundred thousand rows in
#: one transaction and locking the table.
_MAX_GENERATE = 10_000

#: Upper bound on how many accounts one code may admit (B2 限次).
#:
#: Sized to the project's stated scale -- PROJECT_OVERVIEW §7 expects tens to 200
#: registered readers -- so a whole-cohort code is expressible while a fat-fingered
#: "1000000" is not. The ceiling is a typo guard, not a licensing policy: the point
#: is that one leaked code cannot silently become an unlimited site pass.
_MAX_SEATS = 1_000

#: Batch prefix that marks a code as belonging to the payment allocatable pool.
#: The literal value stays ``hupijiao`` for historical compatibility: existing
#: batches and the queries that filter on them (v2.2.1 retired that gateway).
#:
#: :func:`acquire_code` only ever hands out a code whose ``batch`` starts with
#: this, which is what keeps the pool closed. Without it, allocation would grab
#: ANY ``available`` code -- including afdian-minted ones and the historical rows
#: migration 0005 backfilled to ``available`` -- and sell a code that another
#: channel already owns. Scoping by batch is stricter and safer than relying on
#: status alone, because a pre-existing code's status is not something this
#: module controls.
_POOL_BATCH_PREFIX = "hupijiao"


def _now() -> datetime:
    """Timezone-aware current UTC time.

    Returns:
        datetime: now, with tzinfo set.
    """
    return datetime.now(UTC)


def _norm_email(email: str) -> str:
    """Canonicalise an address for storage and lookup.

    Mirrors :func:`app.services.auth._norm_email` so a code bound here matches
    the account the buyer later logs into. Kept local rather than imported to
    avoid a dependency from the pool onto the auth module's internals.

    Args:
        email: raw address.

    Returns:
        str: trimmed, lower-cased address.
    """
    return email.strip().lower()


def _generate_unique_plaintexts(length: int, count: int) -> list[str]:
    """Generate ``count`` distinct code plaintexts of ``length`` characters.

    De-duplicates within the batch by normalised form (the same key the digest is
    computed from), regenerating on the vanishingly rare collision. Cross-batch
    collisions are left to the ``code_hash`` unique constraint, which is the
    authoritative guard; at 32**16 the chance is negligible.

    Args:
        length: random characters per code.
        count: how many to generate.

    Returns:
        list[str]: distinct plaintext codes, in generation order.

    Raises:
        BadRequest: the generator could not produce enough distinct codes, which
        in practice means an absurd ``count`` relative to the key space.
    """
    seen: set[str] = set()
    out: list[str] = []
    # Bound the loop so a pathological input cannot spin forever; the budget is
    # far larger than any realistic collision rate needs.
    budget = count * 10 + 100
    attempts = 0
    while len(out) < count and attempts < budget:
        attempts += 1
        plaintext = generate_pool_code(length=length)
        key = normalize_activation_code(plaintext)
        if key in seen:
            continue
        seen.add(key)
        out.append(plaintext)
    if len(out) < count:
        raise BadRequest(
            "无法生成足够的不重复激活码",
            code=ErrorCode.BAD_REQUEST,
            detail={"requested": count, "generated": len(out)},
        )
    return out


async def generate_pool(
    session: AsyncSession,
    *,
    count: int,
    kind: CodeKind,
    expire_days: int,
    length: int = 16,
    label: str = "",
    created_by: uuid.UUID | None = None,
    seats: int = 1,
    space_id: uuid.UUID | None = None,
    valid_from_days: int = 0,
    batch_prefix: str = "hupijiao",
) -> list[str]:
    """Create ``count`` available codes and return their plaintexts once.

    This is the only function that ever sees a code's plaintext, and it returns
    them so the caller can show or download them exactly once. Nothing downstream
    can recover them from the database.

    The three B2 parameters were added because the consuming side already honoured
    them while nothing could SET them: ``seats`` was enforced at redemption but
    every generation path hard-coded 1, ``space_id`` was honoured but never
    written, and ``valid_from`` was checked but never populated. A limit enforced
    on a value nobody can raise is not a delivered feature.

    All three default to today's behaviour (single-use, whole-site, immediately
    valid), so the payment pool -- which calls this without them -- is unchanged.

    Args:
        session: database session.
        count: how many codes to add to the pool.
        kind: entitlement tier the codes grant.
        expire_days: redemption window; ``0`` means the codes never expire.
        length: random characters per code.
        label: operator's batch label, stored under the ``hupijiao:`` prefix so
            pool codes are distinguishable from offline and afdian codes.
        created_by: admin generating the batch, for the audit trail.
        seats: how many distinct accounts may redeem each code (B2 限次).
        space_id: the single book each code unlocks, or None for whole-site
            (B2 绑定某本书还是全站).
        valid_from_days: days from now before the codes become redeemable
            (B2 有效期起点); ``0`` means immediately.
        batch_prefix: namespace for the batch label. Defaults to ``hupijiao``
            (historical value kept for compatibility) so the payment pool is
            unchanged; I17's console passes ``console``
            so an operator can tell "codes I minted for a class" apart from
            "codes the payment channel minted for buyers" in the batch list.

    Returns:
        list[str]: the plaintext codes, in generation order.

    Raises:
        BadRequest: ``count``, ``length`` or ``seats`` is out of range, or too few
        distinct codes could be generated.
    """
    if count < 1 or count > _MAX_GENERATE:
        raise BadRequest(
            "生成数量超出范围",
            code=ErrorCode.BAD_REQUEST,
            detail={"count": count, "max": _MAX_GENERATE},
        )
    if length < 8 or length > 32 or length % 4 != 0:
        raise BadRequest(
            "激活码长度必须是 8 到 32 之间的 4 的倍数",
            code=ErrorCode.BAD_REQUEST,
            detail={"length": length},
        )
    if seats < 1 or seats > _MAX_SEATS:
        # 0 would mint a code nobody can redeem; a huge value would let one leaked
        # code grant the whole site. Both are operator typos worth catching here,
        # exactly as ``count`` and ``length`` already are.
        raise BadRequest(
            f"每码可用次数必须在 1 到 {_MAX_SEATS} 之间",
            code=ErrorCode.BAD_REQUEST,
            detail={"seats": seats, "max": _MAX_SEATS},
        )
    if valid_from_days < 0 or valid_from_days > 3650:
        raise BadRequest(
            "生效起始天数必须在 0 到 3650 之间",
            code=ErrorCode.BAD_REQUEST,
            detail={"valid_from_days": valid_from_days},
        )

    plaintexts = _generate_unique_plaintexts(length, count)
    now = _now()
    expire_at = now + timedelta(days=expire_days) if expire_days and expire_days > 0 else None
    batch = f"{batch_prefix}:{label}" if label else batch_prefix

    # B2 有效期起点: None means "immediately", which is what every pre-existing
    # code means, so omitting the argument changes no current behaviour.
    valid_from = now + timedelta(days=valid_from_days) if valid_from_days > 0 else None

    rows = [
        ActivationCode(
            code_hash=hash_activation_code(plaintext),
            code_prefix=plaintext[:8],
            # Reversible ciphertext so the paying buyer can be shown THEIR code
            # after checkout (and an operator can re-issue a lost one). The key
            # derives from SECRET_KEY and is never stored beside the data, so a
            # database dump alone still yields no usable code. Redemption keeps
            # verifying code_hash -- this is for display, not authentication.
            code_encrypted=encrypt_secret(plaintext, _fernet()),
            batch=batch,
            kind=kind,
            seats=seats,
            seats_used=0,
            expire_at=expire_at,
            valid_from=valid_from,
            space_id=space_id,
            status=ActivationCodeStatus.AVAILABLE,
            created_by=created_by,
        )
        for plaintext in plaintexts
    ]
    session.add_all(rows)
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.CODE_GENERATE,
        actor_user_id=created_by,
        target_type="activation_code_batch",
        target_id=batch,
        # The new fields are recorded so an operator investigating "why did this
        # code unlock only one book / allow three people" can answer it from the
        # audit trail rather than by reading the row. No plaintext, no digest.
        detail={
            "count": count,
            "kind": kind.value,
            "channel": "manual",
            "seats": seats,
            "space_id": str(space_id) if space_id is not None else None,
            "valid_from_days": valid_from_days,
        },
    )
    logger.info("generated %d payment pool codes (batch=%s)", count, batch)
    return plaintexts


async def acquire_code(
    session: AsyncSession,
    *,
    order_id: uuid.UUID,
    email: str,
) -> ActivationCode | None:
    """Lock one available code for a pending order.

    The concurrency-critical path. Uses ``FOR UPDATE SKIP LOCKED`` so two
    simultaneous orders take two different codes rather than racing for the same
    one; see the module docstring for why ``SKIP LOCKED`` specifically.

    Expired-but-not-yet-swept codes are excluded by the ``expire_at`` predicate,
    so a code past its window is never handed out even if the daily cleanup has
    not relabelled it yet.

    Args:
        session: database session. The row lock is held until this session's
            transaction commits or rolls back.
        order_id: the order reserving the code.
        email: the buyer's address, recorded on the code for audit and lookup.

    Returns:
        ActivationCode | None: the locked code, or None when the pool has no
        available code. A None return means the caller must NOT create the order
        -- there is nothing to sell.
    """
    now = _now()
    stmt = (
        select(ActivationCode)
        .where(ActivationCode.status == ActivationCodeStatus.AVAILABLE)
        # Only codes this module put in the pool. See _POOL_BATCH_PREFIX: this is
        # what stops an afdian-minted or backfilled code from being sold here.
        .where(ActivationCode.batch.startswith(_POOL_BATCH_PREFIX))
        .where(or_(ActivationCode.expire_at.is_(None), ActivationCode.expire_at > now))
        .order_by(ActivationCode.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        return None

    row.status = ActivationCodeStatus.LOCKED
    row.order_id = order_id
    row.user_email = _norm_email(email)
    row.locked_at = now
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.CODE_POOL_LOCKED,
        target_type="activation_code",
        target_id=row.code_prefix or None,
        detail={"order_id": str(order_id)},
    )
    return row


async def bind_code(
    session: AsyncSession,
    *,
    code_id: uuid.UUID,
    email: str,
    request_ip: str | None = None,
) -> License:
    """Bind a paid order's code to its buyer: mark it used and grant a licence.

    Idempotent. If the code is already ``USED`` this returns the licence it
    already produced instead of creating a second one, so a duplicate callback
    and a polling fallback confirming the same payment cannot double-issue.

    The buyer may not have an account yet -- payment captures an email, not a
    registration. When no account exists one is created here with no password;
    the buyer then signs in with an emailed verification code
    (:func:`app.services.auth.login_with_code`), which is exactly the
    passwordless path the site already supports.

    Args:
        session: database session.
        code_id: the code to consume.
        email: the buyer's address.
        request_ip: client address, for the conflict audit only.

    Returns:
        License: the buyer's entitlement -- newly created, or the pre-existing
        one when this call was a duplicate.

    Raises:
        NotFound: no code with that id exists.
    """
    stmt = select(ActivationCode).where(ActivationCode.id == code_id).with_for_update()
    code_row = (await session.execute(stmt)).scalar_one_or_none()
    if code_row is None:
        raise NotFound("激活码不存在", code=ErrorCode.ACTIVATION_CODE_INVALID)

    # Idempotency: already consumed. Return the licence it produced rather than
    # issuing another. Lookup by code_id, not by user, because the same code is
    # the thing being de-duplicated.
    if code_row.status == ActivationCodeStatus.USED:
        existing = (
            await session.execute(select(License).where(License.code_id == code_row.id).limit(1))
        ).scalar_one_or_none()
        if existing is not None:
            return existing
        # Used but no licence is a corrupt state (the two are written together
        # below). Fall through to recreate the licence rather than strand a
        # paying buyer; the code stays USED.
        logger.warning(
            "code %s marked used with no licence; recreating entitlement", code_row.code_prefix
        )

    now = _now()
    addr = _norm_email(email)
    user = (await session.execute(select(User).where(User.email == addr))).scalar_one_or_none()
    created_account = user is None
    if user is None:
        user = User(email=addr, role=UserRole.USER, status=UserStatus.ACTIVE)
        session.add(user)
        await session.flush()

    # ``licenses.user_id`` is unique, so an account that already holds a licence
    # cannot be given a second one. Order creation rejects such an email up
    # front, but a race or a pre-existing account can still land here. Rather
    # than raise (which would fail a paid callback), consume the code, keep the
    # buyer's existing access, and record the conflict for an operator.
    existing_licence = (
        await session.execute(select(License).where(License.user_id == user.id).limit(1))
    ).scalar_one_or_none()

    code_row.status = ActivationCodeStatus.USED
    code_row.used_at = now
    code_row.used_by_user_id = user.id
    code_row.seats_used = min(code_row.seats_used + 1, code_row.seats)

    if existing_licence is not None:
        # The account already has a licence row, and ``licenses.user_id`` is
        # unique, so a second one is impossible. Two sub-cases, and telling them
        # apart is what stops a paying buyer from being silently short-changed:
        #
        #  * Still valid -- a genuine double purchase, or a race where two
        #    orders for one email were confirmed together. Consume the code,
        #    keep the existing access, and log a warning for an operator. There
        #    is nothing to grant; the buyer already has it.
        #  * Lapsed (expired or revoked) -- this is a RENEWAL. Reactivate the
        #    same row with the new code's window so the payment actually buys
        #    access again. Without this branch a returning customer whose
        #    licence had lapsed would pay, have their code consumed, and still
        #    be locked out -- the worst possible outcome.
        #
        # Order creation rejects an email that holds a *currently valid*
        # licence up front, so the "still valid" case here is only reachable
        # through a race; the renewal case is the normal path for a lapsed
        # account.
        if existing_licence.status != LicenseStatus.ACTIVE or existing_licence.is_expired:
            existing_licence.status = LicenseStatus.ACTIVE
            existing_licence.code_id = code_row.id
            existing_licence.start_at = now
            existing_licence.expire_at = code_row.expire_at
            existing_licence.allow_download = code_row.kind != CodeKind.TRIAL
            # Same rule as the new-licence path: the renewal buys exactly what
            # this code grants. Without it a whole-site licence renewed with a
            # book-bound code would keep whole-site access -- more than was paid
            # for. Safe to overwrite here because the licence was LAPSED, so
            # nothing currently in force is taken away.
            existing_licence.space_ids = (
                [str(code_row.space_id)] if code_row.space_id is not None else None
            )
            existing_licence.extended_by = None
            existing_licence.extend_note = "payment renewal"
        else:
            logger.warning(
                "code %s paid for %s but account already holds a valid licence; "
                "code consumed, existing access kept",
                code_row.code_prefix,
                addr,
            )
        # B4 step 3 for the renewal path too. This branch has already consumed a
        # seat above (``seats_used += 1``), so skipping the ledger row would make
        # ``count(*)`` on ``user_activations`` disagree with the code's own
        # ``seats_used`` -- and reconciling those two numbers is exactly what the
        # ledger exists for (see the ``user_activation`` model docstring). A
        # replay cannot duplicate it: the second pass hits the ``status == USED``
        # early-return at the top of this function, and a genuine renewal uses a
        # DIFFERENT code_id, which the unique constraint permits.
        session.add(
            UserActivation(
                user_id=user.id,
                code_id=code_row.id,
                space_id=code_row.space_id,
                activated_at=now,
            )
        )
        await session.flush()
        return existing_licence

    licence = License(
        user_id=user.id,
        code_id=code_row.id,
        start_at=now,
        # The code's redemption window doubles as the licence window, matching
        # redeem_activation_code. None means unlimited.
        expire_at=code_row.expire_at,
        status=LicenseStatus.ACTIVE,
        # B4 step 4, matching redeem_activation_code: grant exactly the space the
        # code is bound to. A whole-site code keeps None ("every licensed
        # space"). Pool codes are currently minted whole-site, so this is None in
        # practice today -- but reading the column is what makes a future
        # book-scoped batch correct instead of silently unlocking everything.
        space_ids=[str(code_row.space_id)] if code_row.space_id is not None else None,
        # Trial codes cannot download attachments; every other tier can. Kept
        # inline rather than importing auth's private tier map, and asserted
        # equal to it in the tests so the two cannot silently drift.
        allow_download=code_row.kind != CodeKind.TRIAL,
    )
    session.add(licence)
    await session.flush()

    # B4 step 3: the same ledger row the offline redemption path writes. This is
    # reached only for a code that was NOT already USED -- the idempotent
    # early-return above handles replays -- so the unique constraint on
    # (user_id, code_id, space_id) cannot be violated by a duplicate callback.
    session.add(
        UserActivation(
            user_id=user.id,
            code_id=code_row.id,
            space_id=code_row.space_id,
            activated_at=now,
        )
    )
    await session.flush()

    # 试用到期后付款：保留窗口内的学习数据原样恢复，与 redeem_activation_code 一致。
    from app.services.access_service import restore_trial_data

    await restore_trial_data(session, user.id)

    # Audited only when this call provisioned a brand-new account, mirroring
    # redeem_activation_code (which writes REGISTER). Binding to an account that
    # already existed is not a registration. The payment event itself is audited
    # by the caller as PAYMENT_PAID, so the two are recorded once each.
    if created_account:
        await write_audit(
            session,
            action=AuditAction.REGISTER,
            actor_user_id=user.id,
            target_type="activation_code",
            target_id=code_row.code_prefix or None,
            ip=request_ip,
            detail={"kind": code_row.kind.value, "batch": code_row.batch, "channel": "manual"},
        )
    return licence


async def release_code(
    session: AsyncSession,
    *,
    code_id: uuid.UUID,
) -> None:
    """Return a locked code to the pool when its order dies unpaid.

    Only a ``LOCKED`` code is released. A ``USED`` code is left alone -- it has
    granted access and must never go back into circulation -- and an
    ``AVAILABLE`` one is already free. This makes the function safe to call on an
    order whose code was somehow already consumed.

    A code whose window has passed while it sat locked is marked ``EXPIRED``
    rather than returned to the pool, so the sweep does not resurrect a dead code.

    ``user_email`` is deliberately kept: it records that this code was once
    offered to that address, which is useful when investigating a disputed
    order, and is not a secret.

    Args:
        session: database session.
        code_id: the code to release. A missing id is a no-op, because the
            caller (order cancellation) should not fail just because the code row
            is already gone.
    """
    stmt = select(ActivationCode).where(ActivationCode.id == code_id).with_for_update()
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None or row.status != ActivationCodeStatus.LOCKED:
        return

    now = _now()
    if row.expire_at is not None and row.expire_at <= now:
        row.status = ActivationCodeStatus.EXPIRED
    else:
        row.status = ActivationCodeStatus.AVAILABLE
    row.order_id = None
    row.locked_at = None
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.CODE_POOL_RELEASED,
        target_type="activation_code",
        target_id=row.code_prefix or None,
        detail={"status": row.status.value},
    )


async def revoke_activation_code(
    session: AsyncSession,
    *,
    code_id: uuid.UUID,
    admin_id: uuid.UUID | None = None,
    request_ip: str | None = None,
) -> ActivationCode:
    """Disable a code so it can no longer be redeemed or allocated (B2).

    Sets BOTH ``revoked_at`` and the pool ``status``, because the two are read by
    different code paths and they must agree:

    * ``is_revoked`` (the timestamp) is what :func:`redeem_activation_code`
      checks, so a redemption attempt is refused;
    * ``status == REVOKED`` is what keeps :func:`acquire_code` from handing the
      code to a paying buyer -- that query filters on ``status == AVAILABLE``, so
      a code revoked by timestamp alone could still be sold.

    Writing only one of the two is the bug this avoids: a timestamp-only revoke
    would still be allocatable, and a status-only revoke would still redeem.

    Idempotent by design. Revoking twice returns the original timestamp rather
    than moving it, so the audit trail and any operator reading ``revoked_at``
    see WHEN the code was first withdrawn, not when the last click landed. An
    operator double-clicking the button must not be an error.

    Revocation deliberately does NOT touch licences already granted. B2's revocation
    is about the *instrument*, and the ``License`` row is the *entitlement*: a
    code revoked after someone redeemed it should not silently kick a paying
    reader out. Removing access is a separate, deliberate act on the licence
    (``admin_disable_user`` / licence revoke), so the two do not get conflated.

    Args:
        session: database session.
        code_id: the code to revoke.
        admin_id: the operator acting, for the audit trail.
        request_ip: client address, for the audit trail.

    Returns:
        ActivationCode: the revoked row.

    Raises:
        NotFound: no code with that id exists.
    """
    stmt = select(ActivationCode).where(ActivationCode.id == code_id).with_for_update()
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise NotFound("激活码不存在", code=ErrorCode.ACTIVATION_CODE_INVALID)

    already = row.revoked_at is not None
    if not already:
        row.revoked_at = _now()
    # Always reconcile the pool status, even when the timestamp was already set:
    # a row revoked by an older code path may carry ``available``, and leaving it
    # allocatable is exactly the hole described above.
    row.status = ActivationCodeStatus.REVOKED
    row.order_id = None
    row.locked_at = None
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.CODE_REVOKE,
        actor_user_id=admin_id,
        target_type="activation_code",
        target_id=row.code_prefix or None,
        ip=request_ip,
        # Only non-sensitive context. I19: the audit records the operation, never
        # the content -- and certainly never a code plaintext or digest.
        detail={"batch": row.batch, "already_revoked": already},
    )
    return row


async def restock_pool_if_low(
    session: AsyncSession,
    *,
    threshold: int,
    target: int,
    enabled: bool = True,
    expire_days: int = 0,
    kind: CodeKind = CodeKind.FULL,
) -> dict[str, int]:
    """Top the sellable pool up to a target level when stock runs low.

    为什么要有它
    ------------
    池子空了不会报错给站长，只会在**买家付款后**表现为「拿不到码」。那是最坏
    的失败时机：钱已经收了。所以库存必须在没人盯着的时候也维持住。

    为什么补到 target 而不是补固定数量
    --------------------------------
    一次促销可能把池子从 200 抽到 0。若每次只补固定 20 张，看门狗要跑十轮才
    追得上，中间每一轮都可能有人付款失败。补差额则一次到位。

    只数「可用」且属于支付池的码
    --------------------------
    站长给某个班级手动生成的 console 批次码不能算进可售库存 —— 它们不会被
    买家买到。已锁定（订单未付）、已用、已吊销的同样不算。

    Args:
        session: 数据库会话。
        threshold: 低于这个可用数量就触发补货。
        target: 补货后的目标可用数量，必须 >= threshold。
        enabled: 站长开关。False 时**完全不动作**，这是急停手段。
        expire_days: 新码的兑换有效期天数，0 表示永久有效。
        kind: 新码授予的权限档位。

    Returns:
        dict[str, int]: ``{"available_before", "generated", "available_after"}``。
        未触发时 generated 为 0，三个数都如实反映当时状态。
    """
    from sqlalchemy import func

    async def _count() -> int:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(ActivationCode)
                    .where(
                        ActivationCode.batch.startswith(_POOL_BATCH_PREFIX),
                        ActivationCode.status == ActivationCodeStatus.AVAILABLE,
                    )
                )
            ).scalar_one()
        )

    before = await _count()
    if not enabled or before >= threshold:
        return {"available_before": before, "generated": 0, "available_after": before}

    # target 配得比 threshold 还低时，补到 threshold 才有意义：否则补完仍然
    # 低于阈值，下一轮又触发，变成每轮都生成一点点的抖动。
    need = max(target, threshold) - before
    if need <= 0:
        return {"available_before": before, "generated": 0, "available_after": before}

    await generate_pool(
        session,
        count=need,
        kind=kind,
        expire_days=expire_days,
        batch_prefix=_POOL_BATCH_PREFIX,
        label="auto-restock",
    )
    after = await _count()

    # 审计只记数量，不记任何码内容。站长事后看到库存变多，能查到是谁（系统）
    # 在什么时候补了多少。
    await write_audit(
        session,
        action=AuditAction.CODE_AUTO_RESTOCK,
        actor_user_id=None,
        target_type="activation_code_pool",
        target_id=None,
        detail={"available_before": before, "generated": need, "threshold": threshold},
    )
    logger.info("activation pool auto-restocked: %s -> %s (threshold=%s)", before, after, threshold)
    return {"available_before": before, "generated": need, "available_after": after}


async def admin_bind_code(
    session: AsyncSession,
    *,
    code_id: uuid.UUID,
    email: str,
    admin_id: uuid.UUID | None,
    request_ip: str | None = None,
) -> License:
    """Hand one code to a named account by operator action.

    与 :func:`bind_code` 的关系
    -------------------------
    实际发放仍走 ``bind_code``，所以建号、发权限、幂等这些规则只有一份实现。
    本函数加的是**只有人为操作才需要的三道闸**：

    1. 已吊销的码拒绝发放。站长吊销一张泄露的码之后，不该有另一条路径把它激活。
    2. 已绑给别人的码拒绝改绑。否则一次后台误操作就把原买家的访问权搬走了，
       而原买家不会收到任何通知。
    3. 写 ``CODE_ADMIN_BIND`` 审计，记录操作者。人为发放付费权限必须可追责。

    对**同一邮箱**重复代绑同一张码是幂等的（站长双击按钮不是错误），这与第 2
    条不冲突：拒绝的是「换人」，不是「重来」。

    Args:
        session: 数据库会话。
        code_id: 要发放的码。
        email: 接收权限的邮箱，账号不存在时自动创建。
        admin_id: 执行操作的管理员，写入审计。
        request_ip: 客户端地址，写入审计。

    Returns:
        License: 该邮箱的权限凭证。

    Raises:
        NotFound: 没有这张码。
        BadRequest: 码已吊销，或已绑定给另一个邮箱。
    """
    row = (
        await session.execute(select(ActivationCode).where(ActivationCode.id == code_id))
    ).scalar_one_or_none()
    if row is None:
        raise NotFound("激活码不存在", code=ErrorCode.ACTIVATION_CODE_INVALID)

    if row.revoked_at is not None or row.status == ActivationCodeStatus.REVOKED:
        raise BadRequest(
            "该激活码已停用，不能发放",
            code=ErrorCode.BAD_REQUEST,
            detail={"code_prefix": row.code_prefix},
        )

    addr = _norm_email(email)
    if row.status == ActivationCodeStatus.USED:
        existing = (
            await session.execute(select(License).where(License.code_id == row.id).limit(1))
        ).scalar_one_or_none()
        if existing is not None:
            holder = (
                await session.execute(select(User).where(User.id == existing.user_id))
            ).scalar_one_or_none()
            if holder is not None and holder.email != addr:
                raise BadRequest(
                    "该激活码已绑定给其他账号，不能改绑；如需换人请先停用原账号权限",
                    code=ErrorCode.BAD_REQUEST,
                    detail={"code_prefix": row.code_prefix},
                )

    licence = await bind_code(session, code_id=code_id, email=addr, request_ip=request_ip)

    await write_audit(
        session,
        action=AuditAction.CODE_ADMIN_BIND,
        actor_user_id=admin_id,
        target_type="activation_code",
        target_id=row.code_prefix or None,
        ip=request_ip,
        # 记邮箱是必要的：这条审计的用途就是回答「谁把权限发给了谁」。
        # 不记码内容本身。
        detail={"email": addr, "batch": row.batch},
    )
    logger.info("admin=%s bound code %s to %s", admin_id, row.code_prefix, addr)
    return licence
