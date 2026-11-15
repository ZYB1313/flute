"""Audit trail writes (E10 / F7).

Two kinds of telemetry exist in this project and they are deliberately
handled differently:

* ``AccessLog`` -- high-volume, one row per content read. Written through
  the bounded queue in :mod:`app.middleware.access_log`, never on the
  request's critical path, dropped rather than blocking.
* ``AuditLog``  -- low-volume, one row per *state change* (login, register,
  code redeem, config edit). This module. Written **on the caller's
  session**, inside the same transaction as the change it describes.

The transactional choice is intentional: "a user was created" and "an
audit row says a user was created" must never disagree. If the audit write
fails, the database is in trouble anyway and rolling back the whole
transaction is the correct response -- unlike telemetry, where losing one
page-view is harmless. High-frequency reads therefore never come here.

The service layer is responsible for never putting a password, token or
activation-code plaintext into ``detail``; batch 13 asserts that.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.enums import AuditAction
from app.models.log import AuditLog

__all__ = ["write_audit", "write_audit_durable"]

logger = logging.getLogger("kbsite.audit")


async def write_audit(
    session: AsyncSession,
    *,
    action: AuditAction,
    actor_user_id: Any | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    ip: str | None = None,
    detail: dict[str, Any] | None = None,
) -> AuditLog:
    """Append an audit row on the caller's session and flush it.

    Flushing (not committing) means the row joins the caller's transaction:
    it becomes durable exactly when the surrounding change does, and
    disappears if that change rolls back. The caller owns the commit
    boundary -- :func:`app.db.session.get_db` commits on success.

    Args:
        session: the request-scoped session performing the change.
        action: fixed-vocabulary verb, see :class:`AuditAction`.
        actor_user_id: who acted; ``None`` means the system.
        target_type: kind of object acted on, e.g. ``"user"``.
        target_id: id of that object, as a string.
        ip: client address.
        detail: non-sensitive context. Must never contain a secret.

    Returns:
        AuditLog: the flushed row (its ``id`` is now populated).
    """
    row = AuditLog(
        actor_user_id=actor_user_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        ip=ip,
        detail_json=detail,
    )
    session.add(row)
    await session.flush()
    return row


async def write_audit_durable(
    session: AsyncSession,
    *,
    action: AuditAction,
    actor_user_id: Any | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    ip: str | None = None,
    detail: dict[str, Any] | None = None,
) -> bool:
    """Write an audit row that survives the request's rollback.

    WHY THIS EXISTS
    ---------------
    :func:`write_audit` joins the caller's transaction, which is correct for
    "a change happened and here is its record" -- the two must stand or fall
    together. Security events on a FAILING request need the opposite: a denied
    admin login raises, :func:`app.db.session.get_db` rolls the session back, and
    an audit row written through :func:`write_audit` vanishes with it. The event
    an operator most needs to see -- someone attacking the console -- was the one
    that left no trace. Before this function existed, that is precisely what
    happened.

    This opens its own session and commits it, so the row is durable regardless
    of what the request does next.

    WHY THE BINDING COMES FROM ``session``
    --------------------------------------
    :func:`app.db.session.get_session_factory` is bound to the database named in
    ``Settings`` -- the production one. Deriving the binding from the caller's own
    session instead means this writes wherever the caller is pointed: production
    in production, the disposable scratch database under pytest. Reaching for the
    global factory here would write audit rows into the live database during test
    runs, polluting it and breaking isolation.

    In tests the caller's session is bound to a connection already inside a
    transaction, so the new session nests on a savepoint and its commit releases
    that savepoint -- the row stays visible to the test and is still discarded
    when the test tears down. In production the caller's session is bound to the
    engine, so the new session takes its own connection and its commit is real.

    FAILURE IS TOLERATED
    --------------------
    Returns a flag rather than raising. If the database is unhealthy enough that
    the audit write fails, the caller's own error (a rejected login, a blocked
    attacker) is still the true answer, and turning it into a 500 would both
    confuse the user and mask the security event. The loss is logged at error
    level so it is never silent.

    Args:
        session: the caller's session, used only to inherit its database binding.
        action: fixed-vocabulary verb, see :class:`AuditAction`.
        actor_user_id: who acted; ``None`` means the system or an unauthenticated
            caller.
        target_type: kind of object acted on, e.g. ``"user"``.
        target_id: id of that object, as a string.
        ip: client address.
        detail: non-sensitive context. Must never contain a secret.

    Returns:
        bool: True when the row was committed, False when the write failed.
    """
    try:
        bind: Any = session.bind
        factory = async_sessionmaker(bind=bind, class_=AsyncSession, expire_on_commit=False)
        async with factory() as audit_session:
            await write_audit(
                audit_session,
                action=action,
                actor_user_id=actor_user_id,
                target_type=target_type,
                target_id=target_id,
                ip=ip,
                detail=detail,
            )
            await audit_session.commit()
        return True
    except Exception:
        logger.error(
            "failed to persist durable audit row: action=%s target=%s:%s",
            action.value,
            target_type,
            target_id,
            exc_info=True,
        )
        return False
