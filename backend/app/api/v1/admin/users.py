"""Admin user management endpoints (E-admin).

Operations for managing registered readers:

* **List users** -- paginated, with license status.
* **Disable/enable a user** -- toggles ``User.status`` between ``active``
  and ``disabled``. A disabled user cannot log in.
* **Extend a license** -- pushes ``License.expire_at`` forward by N days.
* **Force logout** -- revokes all active sessions for a user.

All routes require ``CurrentAdmin``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Query, Request
from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import selectinload

from app.api.deps import CurrentAdmin
from app.core.deps import (
    DbSession,
    parse_enum_param,
    parse_uuid_param,
    request_ip,
)
from app.core.errors import NotFound
from app.models.activation import License
from app.models.enums import AuditAction, LicenseStatus, UserStatus
from app.models.session import LoginSession
from app.models.user import User
from app.schemas.common import ok
from app.services.audit import write_audit

__all__ = ["router"]

router = APIRouter(tags=["admin-users"])


def _uid(raw: str) -> uuid.UUID:
    """Parse a ``user_id`` path parameter.

    Args:
        raw: the submitted string.

    Returns:
        uuid.UUID: the parsed id.

    Raises:
        BadRequest: the string is not a UUID. This is why the wrapper exists
        rather than calling ``uuid.UUID(raw)`` at each site: a malformed id used
        to raise ValueError straight out of the handler, and the last-resort
        handler answered 500 -- so a mistyped id in a console URL registered as a
        server fault and told the operator nothing.
    """
    return parse_uuid_param(raw, what="user_id")


def _status(raw: str) -> UserStatus:
    """Parse the ``status`` query parameter.

    Args:
        raw: the submitted status string.

    Returns:
        UserStatus: the parsed member.

    Raises:
        BadRequest: the value is not a member; the message lists the valid ones.
    """
    return parse_enum_param(raw, UserStatus, what="status")


@router.get("/users")
async def list_users(
    session: DbSession,
    current: CurrentAdmin,
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    """List registered users with their license status.

    Args:
        session: request-scoped database session.
        current: authenticated admin principal.
        page: 1-based page number.
        size: rows per page.

    Returns:
        dict[str, Any]: paginated user list.
    """
    # Count total non-deleted users.
    count_stmt = (
        select(func.count())
        .select_from(User)
        .where(User.status != UserStatus.DELETED)
    )
    count_result = await session.execute(count_stmt)
    total = count_result.scalar() or 0

    # Fetch page with license eagerly loaded.
    offset = (page - 1) * size
    data_stmt = (
        select(User)
        .options(selectinload(User.entitlement))
        .where(User.status != UserStatus.DELETED)
        .order_by(User.created_at.desc())
        .offset(offset)
        .limit(size)
    )
    result = await session.execute(data_stmt)
    users = result.scalars().all()

    items = []
    for u in users:
        lic = u.entitlement
        items.append({
            "id": str(u.id),
            "email": u.email,
            "role": u.role.value if hasattr(u.role, "value") else str(u.role),
            "status": u.status.value if hasattr(u.status, "value") else str(u.status),
            "license_status": (
                lic.effective_status.value if lic else None
            ),
            "license_expire_at": (
                lic.expire_at.isoformat() if lic and lic.expire_at else None
            ),
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
            "login_count": u.login_count,
        })

    pages = max(1, -(-total // size)) if size > 0 else 1
    return ok({
        "items": items,
        "meta": {"page": page, "size": size, "total": total, "pages": pages},
    })


@router.patch("/users/{user_id}/status")
async def update_user_status(
    user_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
    status: str = Query(...),
) -> dict[str, Any]:
    """Enable or disable a user account.

    Args:
        user_id: UUID of the user.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin principal.
        status: ``active``, ``disabled`` or ``deleted``.

    Returns:
        dict[str, Any]: updated user summary.

    Raises:
        BadRequest: the status is not a valid member.
        NotFound: when the user does not exist.
    """
    uid = _uid(user_id)
    new_status = _status(status)

    stmt = select(User).where(User.id == uid)
    result = await session.execute(stmt)
    user = result.scalar_one_or_none()
    if user is None:
        raise NotFound("用户不存在")

    old_status = user.status
    upd = update(User).where(User.id == uid).values(status=new_status)
    await session.execute(upd)
    await session.flush()

    # The verb depends on the DIRECTION of the change, and picking the wrong one
    # is worse than picking none: an operator filtering for "who re-enabled this
    # account" must not also get every disable. Both verbs exist in the enum for
    # exactly this reason (see migration 0009).
    if new_status == UserStatus.DISABLED:
        action = AuditAction.USER_DISABLE
    elif new_status == UserStatus.ACTIVE:
        action = AuditAction.USER_ENABLE
    else:
        # DELETED, which is distinct from disabling because this endpoint cannot
        # undo it.
        action = AuditAction.ACCOUNT_DELETE

    await write_audit(
        session,
        action=action,
        actor_user_id=current.user.id,
        target_type="user",
        target_id=str(uid),
        ip=request_ip(request),
        # The transition, not just the new value: "who turned this account back
        # on, and was it previously disabled or never active" is what an incident
        # review asks. No email here -- the target id joins to the users table,
        # and keeping identifiers out of the audit payload is the convention the
        # auth-side audits follow.
        detail={
            "old_status": old_status.value if hasattr(old_status, "value") else str(old_status),
            "new_status": new_status.value,
        },
    )

    return ok({"id": user_id, "status": new_status.value})


@router.post("/users/{user_id}/extend-license")
async def extend_license(
    user_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
    days: int = Query(default=30, ge=1, le=3650),
) -> dict[str, Any]:
    """Extend a user's license validity by N days.

    If the license has already expired, the extension starts from now
    rather than from the old expiry date, so the user gets a full N days
    of access regardless.

    Args:
        user_id: UUID of the user.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin principal.
        days: number of days to extend.

    Returns:
        dict[str, Any]: updated license info.

    Raises:
        BadRequest: the id is not a UUID.
        NotFound: when the user or their license does not exist.
    """
    uid = _uid(user_id)
    stmt = (
        select(License)
        .where(License.user_id == uid)
    )
    result = await session.execute(stmt)
    lic = result.scalar_one_or_none()
    if lic is None:
        raise NotFound("该用户没有许可证")

    now = datetime.now(UTC)
    old_expire = lic.expire_at
    base = old_expire if old_expire and old_expire > now else now
    new_expire = base + timedelta(days=days)

    upd = (
        update(License)
        .where(License.user_id == uid)
        .values(
            expire_at=new_expire,
            status=LicenseStatus.ACTIVE,
            extended_by=current.user.id,
        )
    )
    await session.execute(upd)
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.LICENSE_EXTEND,
        actor_user_id=current.user.id,
        target_type="license",
        target_id=str(uid),
        ip=request_ip(request),
        # This endpoint grants paid-content access for free, so the audit row is
        # the only thing distinguishing a legitimate support action from an
        # operator handing out access. BOTH dates are recorded: the pair makes
        # "restarted from now because it had lapsed" distinguishable from "added
        # on top of a live licence" without reconstructing the timeline later.
        detail={
            "days": days,
            "old_expire_at": old_expire.isoformat() if old_expire else None,
            "new_expire_at": new_expire.isoformat(),
        },
    )

    return ok({
        "user_id": user_id,
        "new_expire_at": new_expire.isoformat(),
        "extended_days": days,
    })


@router.post("/users/{user_id}/force-logout")
async def force_logout(
    user_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Revoke all active sessions for a user.

    Sets ``revoked_at`` on every non-revoked session, forcing the user to
    re-authenticate on their next request.

    Args:
        user_id: UUID of the user.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin principal.

    Returns:
        dict[str, Any]: number of sessions revoked.

    Raises:
        BadRequest: the id is not a UUID.
        NotFound: when the user does not exist.
    """
    uid = _uid(user_id)
    # Verify user exists.
    user_stmt = select(User).where(User.id == uid)
    user_result = await session.execute(user_stmt)
    user = user_result.scalar_one_or_none()
    if user is None:
        raise NotFound("用户不存在")

    now = datetime.now(UTC)
    upd = (
        update(LoginSession)
        .where(
            LoginSession.user_id == uid,
            LoginSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    result = await session.execute(upd)
    # `execute()` is typed against the `Result` base, which has no `rowcount`;
    # an UPDATE returns a `CursorResult`, which does. The isinstance narrows to
    # the type that actually carries the count instead of silencing the checker
    # over a union the runtime never produces here.
    revoked = result.rowcount if isinstance(result, CursorResult) else 0
    await session.flush()

    # SESSION_KICKED rather than LOGOUT, deliberately: LOGOUT means the account
    # holder ended their own session, and conflating the two would make it
    # impossible to answer "did this operator force anyone out" from the audit
    # trail. This endpoint is also the one an operator reaches for when a session
    # is suspected stolen, so the row doubles as the record of that decision.
    await write_audit(
        session,
        action=AuditAction.SESSION_KICKED,
        actor_user_id=current.user.id,
        target_type="user",
        target_id=str(uid),
        ip=request_ip(request),
        # How many sessions died. Zero is worth recording too: it means an
        # operator acted on a suspicion that turned out to have nothing behind
        # it, which is information, not noise.
        detail={"sessions_revoked": revoked, "reason": "admin_force_logout"},
    )

    return ok({"user_id": user_id, "sessions_revoked": revoked})
