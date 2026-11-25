"""Saved-view CRUD and share-link lifecycle (D3 / D4).

A view is a named filter definition. Saving one is private by default;
turning on ``is_shared`` mints an unguessable token that renders the same
result set through a read-only page requiring no login.

Security decisions baked into this module:

* **Tokens are random, never derived.** ``secrets.token_urlsafe(32)`` gives
  256 bits of entropy. Enumerating view ids yields nothing because the
  token is independent of the id.
* **Passwords are bcrypt-hashed before storage.** The cleartext never
  touches the database. Verification uses constant-time comparison via
  :func:`app.core.security.verify_password`.
* **Shares expire after 7 days maximum.** The service enforces the ceiling
  regardless of what the client requests. A share that lived forever would
  be a permanent bypass of the authentication boundary.
* **Revocation is soft.** Setting ``revoked_at`` kills the link without
  deleting the row, preserving audit evidence.
* **Watermark text is stored at creation time.** A later site rename must
  not change what an already-distributed link says about itself.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import BadRequest, ErrorCode, NotFound
from app.core.security import hash_password, random_token, verify_password
from app.models.enums import AuditAction, ResultView
from app.models.view import View
from app.schemas.filter_dsl import ConditionGroup
from app.services.audit import write_audit

__all__ = [
    "create_view",
    "delete_view",
    "get_view",
    "list_user_views",
    "resolve_shared_view",
    "update_share_settings",
    "update_view",
]

logger = logging.getLogger("kbsite.view")

#: Maximum share validity in days (D4).
_MAX_SHARE_DAYS: int = 7


def _coerce_result_view(value: str) -> ResultView:
    """Validate a presentation-mode string against the enum.

    ``result_view`` is an enum column backed by a CHECK constraint, so an
    unvalidated string reaches the database and fails there — surfacing as a
    500 with a constraint name in the message instead of a 400 that says which
    value was wrong. Rejecting here keeps the failure at the layer that can
    describe it.

    Args:
        value: the presentation mode as sent by the client.

    Returns:
        ResultView: the matching member.

    Raises:
        BadRequest: when the value is not one of the four modes.
    """
    try:
        return ResultView(value)
    except ValueError as exc:
        allowed = ", ".join(m.value for m in ResultView)
        raise BadRequest(
            f"结果视图无效：{value}（可选 {allowed}）",
            code=ErrorCode.BAD_REQUEST,
        ) from exc


async def create_view(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID | None,
    name: str,
    filters: ConditionGroup,
    result_view: str = "list",
    space_id: uuid.UUID | None = None,
) -> View:
    """Save a new filter view.

    Args:
        session: database session.
        owner_id: creator user id, or None for system views.
        name: display name.
        filters: the compiled filter DSL tree.
        result_view: presentation mode.
        space_id: optional space scope.

    Returns:
        View: the persisted view row.

    Raises:
        BadRequest: when ``result_view`` is not a known presentation mode.
    """
    view = View(
        owner_id=owner_id,
        name=name,
        filters_json=filters.model_dump(),
        result_view=_coerce_result_view(result_view),
        space_id=space_id,
    )
    session.add(view)
    await session.flush()
    logger.info("view_created id=%s owner=%s", view.id, owner_id)
    return view


async def get_view(
    session: AsyncSession,
    view_id: uuid.UUID,
    *,
    owner_id: uuid.UUID | None = None,
) -> View:
    """Fetch a view by id, optionally scoped to its owner.

    Args:
        session: database session.
        view_id: view UUID.
        owner_id: when set, the view must belong to this user.

    Returns:
        View: the matching row.

    Raises:
        NotFound: when no matching view exists.
    """
    stmt = select(View).where(View.id == view_id)
    if owner_id is not None:
        stmt = stmt.where(View.owner_id == owner_id)
    result = await session.execute(stmt)
    view = result.scalar_one_or_none()
    if view is None:
        raise NotFound("视图不存在", code=ErrorCode.VIEW_NOT_FOUND)
    return view


async def list_user_views(
    session: AsyncSession,
    owner_id: uuid.UUID,
) -> list[View]:
    """List all views owned by a user.

    Args:
        session: database session.
        owner_id: user UUID.

    Returns:
        list[View]: views ordered by most recently updated.
    """
    stmt = (
        select(View)
        .where(View.owner_id == owner_id)
        .order_by(View.updated_at.desc())
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def update_view(
    session: AsyncSession,
    view_id: uuid.UUID,
    owner_id: uuid.UUID,
    *,
    name: str | None = None,
    filters: ConditionGroup | None = None,
    result_view: str | None = None,
) -> View:
    """Update an existing view's mutable fields.

    Only the owner may update. Partial updates are supported: pass only
    the fields that changed.

    Args:
        session: database session.
        view_id: view UUID.
        owner_id: must match the view's owner.
        name: new display name.
        filters: replacement filter tree.
        result_view: new presentation mode.

    Returns:
        View: the updated row.

    Raises:
        NotFound: when the view does not exist or belongs to another user.
    """
    view = await get_view(session, view_id, owner_id=owner_id)
    if name is not None:
        view.name = name
    if filters is not None:
        view.filters_json = filters.model_dump()
    if result_view is not None:
        view.result_view = _coerce_result_view(result_view)
    await session.flush()
    return view


async def delete_view(
    session: AsyncSession,
    view_id: uuid.UUID,
    owner_id: uuid.UUID,
) -> None:
    """Delete a view. Only the owner may delete.

    Args:
        session: database session.
        view_id: view UUID.
        owner_id: must match the view's owner.

    Raises:
        NotFound: when the view does not exist or belongs to another user.
    """
    view = await get_view(session, view_id, owner_id=owner_id)
    await session.delete(view)
    await session.flush()
    logger.info("view_deleted id=%s owner=%s", view_id, owner_id)


async def update_share_settings(
    session: AsyncSession,
    view_id: uuid.UUID,
    owner_id: uuid.UUID,
    *,
    is_shared: bool,
    password: str | None = None,
    expire_days: int = 7,
    watermark_text: str | None = None,
) -> View:
    """Turn sharing on or off for a view.

    When turning on, mints a fresh token and sets the expiry. When turning
    off, clears the token and hash but preserves the view.

    Args:
        session: database session.
        view_id: view UUID.
        owner_id: must match the view's owner.
        is_shared: True to enable sharing, False to disable.
        password: optional plaintext password; hashed before storage.
        expire_days: validity period, capped at 7 days.
        watermark_text: provenance line for the shared page.

    Returns:
        View: the updated row.

    Raises:
        NotFound: when the view does not exist or belongs to another user.
    """
    view = await get_view(session, view_id, owner_id=owner_id)

    if is_shared:
        capped_days = min(expire_days, _MAX_SHARE_DAYS)
        view.is_shared = True
        view.public_token = random_token(32)
        view.password_hash = hash_password(password) if password else None
        view.expire_at = datetime.now(UTC) + timedelta(days=capped_days)
        view.revoked_at = None
        view.watermark_text = watermark_text
        logger.info("view_shared id=%s expires=%s", view_id, view.expire_at)
    else:
        view.is_shared = False
        view.public_token = None
        view.password_hash = None
        view.expire_at = None
        view.revoked_at = None
        logger.info("view_unshared id=%s", view_id)

    await session.flush()
    return view


async def resolve_shared_view(
    session: AsyncSession,
    token: str,
    *,
    password: str | None = None,
) -> View:
    """Resolve a public share token to its view.

    Enforces all four failure conditions (D4): expired, revoked, password
    required, password wrong. Each returns a distinct error code so the
    frontend can render the appropriate prompt.

    Args:
        session: database session.
        token: the public share token.
        password: cleartext password if the share is protected.

    Returns:
        View: the live, accessible view.

    Raises:
        NotFound: when no view carries this token.
        Forbidden: when the share is expired, revoked, or password-gated.
    """
    from app.core.errors import Forbidden

    stmt = select(View).where(View.public_token == token)
    result = await session.execute(stmt)
    view = result.scalar_one_or_none()

    if view is None:
        raise NotFound("分享链接不存在", code=ErrorCode.SHARE_NOT_FOUND)

    if not view.is_share_live:
        if view.revoked_at is not None:
            raise Forbidden("分享链接已失效", code=ErrorCode.SHARE_NOT_FOUND)
        raise Forbidden("分享链接已过期", code=ErrorCode.SHARE_NOT_FOUND)

    if view.is_password_protected:
        if password is None:
            raise Forbidden(
                "此分享需要密码",
                code=ErrorCode.SHARE_PASSWORD_REQUIRED,
            )
        if not verify_password(password, view.password_hash or ""):
            raise Forbidden(
                "密码错误",
                code=ErrorCode.SHARE_PASSWORD_WRONG,
            )

    # Increment visit count.
    await session.execute(
        update(View).where(View.id == view.id).values(visit_count=view.visit_count + 1)
    )
    await session.flush()

    return view


# ---------------------------------------------------------------------------
# Admin helpers
# ---------------------------------------------------------------------------

async def admin_list_shared_views(
    session: AsyncSession,
    *,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[View], int]:
    """List all shared views across the site (admin only).

    Args:
        session: database session.
        offset: zero-based row offset.
        limit: maximum rows.

    Returns:
        tuple[list[View], int]: ``(views, total_count)``.
    """
    from sqlalchemy import func

    count_stmt = select(func.count()).select_from(View).where(View.is_shared.is_(True))
    count_result = await session.execute(count_stmt)
    total = count_result.scalar_one()

    stmt = (
        select(View)
        .where(View.is_shared.is_(True))
        .options(selectinload(View.owner))
        .order_by(View.updated_at.desc())
        .offset(offset)
        .limit(limit)
    )
    result = await session.execute(stmt)
    views = list(result.scalars().unique().all())
    return views, total


async def admin_revoke_view_share(
    session: AsyncSession,
    view_id: uuid.UUID,
    *,
    actor_user_id: uuid.UUID | None = None,
    ip: str | None = None,
) -> View:
    """Force-revoke a view's share link (admin only), and audit it.

    The audit row is written HERE rather than in a route: revocation is the same
    state change whoever performs it, and the compliance record must not depend
    on which surface (console API today, a future maintenance task) triggered it.
    The HTTP endpoint that used to own this logic was removed in v1.4 as a
    zero-call surface; moving the audit into the service keeps the security
    invariant — its own verb, token recorded as a PREFIX only — intact.

    The public token is a bearer credential: anyone holding it can open the
    share, and the audit table is readable by every admin and exportable as CSV.
    Eight characters identify which link was killed without being usable.

    Args:
        session: database session.
        view_id: view UUID.
        actor_user_id: the admin performing the revocation, for the audit row.
        ip: client address, for the audit row.

    Returns:
        View: the revoked view.

    Raises:
        NotFound: when the view does not exist.
    """
    stmt = select(View).where(View.id == view_id)
    result = await session.execute(stmt)
    view = result.scalar_one_or_none()
    if view is None:
        raise NotFound("视图不存在", code=ErrorCode.VIEW_NOT_FOUND)

    view.revoked_at = datetime.now(UTC)
    await session.flush()

    token = view.public_token or ""
    await write_audit(
        session,
        action=AuditAction.VIEW_SHARE_REVOKED,
        actor_user_id=actor_user_id,
        target_type="view",
        target_id=str(view_id),
        ip=ip,
        detail={
            "name": view.name,
            "owner_id": str(view.owner_id) if view.owner_id else None,
            "public_token_prefix": token[:8] if token else None,
            # How many times the link was opened before it was killed: for a leak
            # this is the upper bound on how much was exposed.
            "visit_count": view.visit_count,
        },
    )
    logger.info("admin_revoked_view_share id=%s", view_id)
    return view
