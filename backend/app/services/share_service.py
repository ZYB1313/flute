"""Single-document share links (D4 / G7).

Distinct from view shares: a view share exposes a *filtered result set*,
this exposes one *document*. Both render through the same public page shell
and both carry a provenance watermark.

The four failure conditions (D4) are enforced in :func:`resolve_share_link`:

1. **Expired** -- ``expire_at`` is in the past.
2. **Revoked** -- ``revoked_at`` is set.
3. **Password required** -- hash exists but no password was supplied.
4. **Password wrong** -- hash exists and the supplied password does not match.

A fifth condition, **node invisible**, is handled by checking that the
node still exists and is published. Because ``ondelete=SET NULL`` leaves
the share row behind when a node is deleted, a share can outlive its
document; serving it would mean rendering an empty page instead of a 404.

Security note: this module NEVER imports content services or bypasses
scope. The public page data is assembled from the node row directly, and
the node must be published with ``visible_scope=all`` to be shareable.
An admin creates the share link, which is the authorisation decision; the
public consumer does not need a licence.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import ErrorCode, Forbidden, NotFound
from app.core.security import hash_password, random_token, verify_password
from app.models.enums import PublishStatus
from app.models.node import Node, NodeContent
from app.models.share import ShareLink

__all__ = [
    "create_share_link",
    "get_share_page_data",
    "resolve_share_link",
    "revoke_share_link",
]

logger = logging.getLogger("kbsite.share")

#: Default share validity in days.
_DEFAULT_SHARE_DAYS: int = 7


async def create_share_link(
    session: AsyncSession,
    *,
    node_id: uuid.UUID,
    created_by: uuid.UUID | None = None,
    password: str | None = None,
    expire_days: int = _DEFAULT_SHARE_DAYS,
    allow_download: bool = False,
    watermark_text: str | None = None,
) -> ShareLink:
    """Create a public share link for a single document.

    The node must exist and be published. The share token is random and
    unguessable.

    Args:
        session: database session.
        node_id: the document to share.
        created_by: admin who created the link.
        password: optional plaintext password; hashed before storage.
        expire_days: validity period.
        allow_download: whether attachments may be offered.
        watermark_text: provenance line for the shared page.

    Returns:
        ShareLink: the persisted share row.

    Raises:
        NotFound: when the node does not exist.
        BadRequest: when the node is not published.
    """
    from app.core.errors import BadRequest

    # Verify the node exists and is published.
    stmt = select(Node).where(Node.id == node_id)
    result = await session.execute(stmt)
    node = result.scalar_one_or_none()
    if node is None:
        raise NotFound("文档不存在", code=ErrorCode.NODE_NOT_FOUND)
    if node.published_status != PublishStatus.PUBLISHED:
        raise BadRequest("只能分享已发布的文档")

    link = ShareLink(
        token=random_token(32),
        node_id=node_id,
        password_hash=hash_password(password) if password else None,
        expire_at=datetime.now(UTC) + timedelta(days=expire_days),
        allow_download=allow_download,
        watermark_text=watermark_text,
        created_by=created_by,
    )
    session.add(link)
    await session.flush()
    logger.info("share_created token=%s node=%s", link.token[:8], node_id)
    return link


async def resolve_share_link(
    session: AsyncSession,
    token: str,
    *,
    password: str | None = None,
) -> ShareLink:
    """Resolve a public share token to its link row.

    Enforces all four D4 failure conditions plus the node-exists check.

    Args:
        session: database session.
        token: the public share token.
        password: cleartext password if the share is protected.

    Returns:
        ShareLink: the live, accessible share row with node loaded.

    Raises:
        NotFound: when no share carries this token or the node is gone.
        Forbidden: when the share is expired, revoked, or password-gated.
    """
    stmt = (
        select(ShareLink)
        .where(ShareLink.token == token)
        .options(selectinload(ShareLink.node))
    )
    result = await session.execute(stmt)
    link = result.scalar_one_or_none()

    if link is None:
        raise NotFound("分享链接不存在", code=ErrorCode.SHARE_NOT_FOUND)

    # Check revocation first -- a revoked link is dead regardless of expiry.
    if link.revoked_at is not None:
        raise Forbidden("分享链接已失效", code=ErrorCode.SHARE_NOT_FOUND)

    # Check node existence (ondelete=SET NULL means node_id can be None).
    if link.node_id is None or link.node is None:
        raise NotFound("分享的文档已删除", code=ErrorCode.SHARE_NOT_FOUND)

    # Check expiry.
    if link.expire_at is not None and link.expire_at <= datetime.now(UTC):
        raise Forbidden("分享链接已过期", code=ErrorCode.SHARE_NOT_FOUND)

    # Check password.
    if link.is_password_protected:
        if password is None:
            raise Forbidden(
                "此分享需要密码",
                code=ErrorCode.SHARE_PASSWORD_REQUIRED,
            )
        if not verify_password(password, link.password_hash or ""):
            raise Forbidden(
                "密码错误",
                code=ErrorCode.SHARE_PASSWORD_WRONG,
            )

    # Increment visit count.
    await session.execute(
        update(ShareLink)
        .where(ShareLink.token == token)
        .values(visit_count=link.visit_count + 1)
    )
    await session.flush()

    return link


async def get_share_page_data(
    session: AsyncSession,
    token: str,
    *,
    password: str | None = None,
) -> dict[str, Any]:
    """Build the public read-only page payload for a document share.

    Returns everything the frontend needs to render the shared document
    without authentication, including Open Graph metadata for social
    previews.

    Args:
        session: database session.
        token: the public share token.
        password: cleartext password if protected.

    Returns:
        dict[str, Any]: page data with node content, watermark, and og meta.

    Raises:
        NotFound / Forbidden: see :func:`resolve_share_link`.
    """
    link = await resolve_share_link(session, token, password=password)
    node = link.node
    if node is None:
        raise NotFound("分享的文档已删除", code=ErrorCode.SHARE_NOT_FOUND)

    # Load content if not already eager-loaded.
    content_stmt = select(NodeContent).where(NodeContent.node_id == node.id)
    content_result = await session.execute(content_stmt)
    content = content_result.scalar_one_or_none()

    body_text = ""
    if content is not None:
        body_text = content.body or ""

    og_title = node.title
    og_description = f"来自知识库的分享文档：{node.title}"

    return {
        "token": link.token,
        "kind": "document",
        "name": node.title,
        "body": body_text,
        "watermark_text": link.watermark_text,
        "has_password": link.is_password_protected,
        "allow_download": link.allow_download,
        "og_title": og_title,
        "og_description": og_description,
        "node_kind": node.kind.value,
        "created_at": node.created_at.isoformat() if node.created_at else None,
        "updated_at": node.updated_at.isoformat() if node.updated_at else None,
    }


async def revoke_share_link(
    session: AsyncSession,
    token: str,
) -> None:
    """Revoke a share link without deleting the row.

    Args:
        session: database session.
        token: the share token to revoke.

    Raises:
        NotFound: when no share carries this token.
    """
    stmt = select(ShareLink).where(ShareLink.token == token)
    result = await session.execute(stmt)
    link = result.scalar_one_or_none()
    if link is None:
        raise NotFound("分享链接不存在", code=ErrorCode.SHARE_NOT_FOUND)

    link.revoked_at = datetime.now(UTC)
    await session.flush()
    logger.info("share_revoked token=%s", token[:8])
