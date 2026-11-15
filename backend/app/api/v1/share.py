"""Public share page endpoints (D4 / G7).

These endpoints serve the read-only pages that shared views and documents
render through. They require **no authentication** -- the share token is
the credential. This is what makes sharing useful: the recipient does not
need an account.

Security model:

* The token is the only authorisation. It is 256 bits of entropy from
  ``secrets.token_urlsafe``, so brute-force enumeration is infeasible.
* Password-protected shares add a second factor. The password check runs
  after the token resolves, so a wrong password does not leak whether the
  token exists.
* Rate limiting prevents token-guessing attacks even though the token
  space is large. The bucket is per IP, matching the pattern used by the
  buyer-code endpoint.
* Shared content is served with a restricted scope: only published nodes
  with ``visible_scope=all`` are reachable. A share link cannot be used to
  bypass row-level permissions (F2).

Two endpoint groups:

* ``/share/view/{token}`` -- view shares (filtered result sets).
* ``/share/doc/{token}`` -- document shares (single-node pages).
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.core.deps import DbSession
from app.core.errors import ErrorCode, Forbidden
from app.core.ratelimit import check_rate
from app.schemas.common import ok
from app.schemas.view import SharePasswordIn
from app.services import share_service, view_service

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.share")

router = APIRouter(prefix="/share", tags=["share"])


async def _rate_share_access(request: Request) -> None:
    """Throttle public share page access (F5).

    Prevents token-guessing and scraping. The limit is per IP and generous
    enough for legitimate browsing.

    Args:
        request: the incoming request.

    Raises:
        TooManyRequests: when the per-IP limit is exceeded.
    """
    await check_rate("share_page", request, "rate_limit_search")


@router.get(
    "/view/{token}",
    summary="公开视图分享页数据",
    dependencies=[Depends(_rate_share_access)],
)
async def shared_view_page(
    token: str,
    session: DbSession,
) -> dict[str, Any]:
    """Return the data needed to render a shared view's result set.

    No authentication required. The token is the credential. If the view
    is password-protected, this returns a ``password_required`` flag and
    the client must POST the password separately.

    Args:
        token: the public share token.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with view data and filter definition.
    """
    try:
        view = await view_service.resolve_shared_view(session, token)
    except Forbidden as exc:
        if exc.code == ErrorCode.SHARE_PASSWORD_REQUIRED:
            return ok({
                "token": token,
                "kind": "view",
                "has_password": True,
                "password_required": True,
            })
        raise

    return ok({
        "token": token,
        "kind": "view",
        "name": view.name,
        "filters": view.filters_json,
        "result_view": (
            view.result_view.value
            if hasattr(view.result_view, "value")
            else view.result_view
        ),
        "watermark_text": view.watermark_text,
        "has_password": view.is_password_protected,
        "og_title": f"知识库视图：{view.name}",
        "og_description": f"来自知识库的筛选视图：{view.name}",
    })


@router.post(
    "/view/{token}/verify",
    summary="验证视图分享密码",
    dependencies=[Depends(_rate_share_access)],
)
async def verify_view_share_password(
    token: str,
    body: SharePasswordIn,
    session: DbSession,
) -> dict[str, Any]:
    """Verify a password for a protected view share.

    Returns the same data as the GET endpoint on success.

    Args:
        token: the public share token.
        body: password payload.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with view data.
    """
    view = await view_service.resolve_shared_view(
        session, token, password=body.password
    )
    return ok({
        "token": token,
        "kind": "view",
        "name": view.name,
        "filters": view.filters_json,
        "result_view": (
            view.result_view.value
            if hasattr(view.result_view, "value")
            else view.result_view
        ),
        "watermark_text": view.watermark_text,
        "has_password": True,
        "og_title": f"知识库视图：{view.name}",
        "og_description": f"来自知识库的筛选视图：{view.name}",
    })


@router.get(
    "/doc/{token}",
    summary="公开文档分享页数据",
    dependencies=[Depends(_rate_share_access)],
)
async def shared_doc_page(
    token: str,
    session: DbSession,
) -> dict[str, Any]:
    """Return the data needed to render a shared document page.

    No authentication required. If the share is password-protected, this
    returns a ``password_required`` flag.

    Args:
        token: the public share token.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with document content and metadata.
    """
    try:
        data = await share_service.get_share_page_data(session, token)
    except Forbidden as exc:
        if exc.code == ErrorCode.SHARE_PASSWORD_REQUIRED:
            return ok({
                "token": token,
                "kind": "document",
                "has_password": True,
                "password_required": True,
            })
        raise

    return ok(data)


@router.post(
    "/doc/{token}/verify",
    summary="验证文档分享密码",
    dependencies=[Depends(_rate_share_access)],
)
async def verify_doc_share_password(
    token: str,
    body: SharePasswordIn,
    session: DbSession,
) -> dict[str, Any]:
    """Verify a password for a protected document share.

    Args:
        token: the public share token.
        body: password payload.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with document data.
    """
    data = await share_service.get_share_page_data(
        session, token, password=body.password
    )
    return ok(data)
