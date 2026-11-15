"""Auth dependencies for routers (F2).

These turn an ``Authorization: Bearer <token>`` header into a resolved
:class:`AuthContext`, and are the ONLY sanctioned way a route learns who is
calling. A handler never parses a JWT or checks a role by hand -- it declares
``CurrentUser`` or ``CurrentAdmin`` and FastAPI resolves it, so the
authorization decision lives in exactly one auditable place per audience.

Two audiences are kept apart on purpose (E1):

* ``CurrentUser`` accepts the **user** audience only.
* ``CurrentAdmin`` accepts the **admin** audience only, and additionally
  requires the ``admin`` role.

Because ``decode_token`` enforces the audience claim, a user token replayed
against an admin route fails signature/audience validation before the role
check is even reached. "Hide the menu" is never the control; the token type
is.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ErrorCode, Unauthorized
from app.db.session import get_db
from app.models.enums import TokenAudience, UserRole
from app.services.auth import AuthContext, resolve_session_by_access

__all__ = ["CurrentAdmin", "CurrentUser", "get_admin_context", "get_user_context"]

_BEARER_PREFIX = "bearer "


def _extract_token(authorization: str | None) -> str:
    """Pull the raw token out of an Authorization header.

    Args:
        authorization: the header value, or None.

    Returns:
        str: the token without the ``Bearer `` prefix.

    Raises:
        Unauthorized: when the header is missing or malformed.
    """
    if not authorization:
        raise Unauthorized("请先登录", code=ErrorCode.UNAUTHENTICATED)
    lowered = authorization.lower()
    if not lowered.startswith(_BEARER_PREFIX):
        raise Unauthorized("认证方式不支持", code=ErrorCode.UNAUTHENTICATED)
    token = authorization[len(_BEARER_PREFIX) :].strip()
    if not token:
        raise Unauthorized("请先登录", code=ErrorCode.UNAUTHENTICATED)
    return token


async def get_user_context(
    session: Annotated[AsyncSession, Depends(get_db)],
    authorization: Annotated[str | None, Header()] = None,
) -> AuthContext:
    """Resolve a **user**-audience access token into an AuthContext.

    Args:
        session: request-scoped database session.
        authorization: the ``Authorization`` header.

    Returns:
        AuthContext: the resolved principal.

    Raises:
        Unauthorized: missing/invalid token, revoked session, inactive user.
    """
    token = _extract_token(authorization)
    return await resolve_session_by_access(
        session,
        access_token=token,
        audience=TokenAudience.USER.value,
        settings=get_settings(),
    )


async def get_admin_context(
    session: Annotated[AsyncSession, Depends(get_db)],
    authorization: Annotated[str | None, Header()] = None,
) -> AuthContext:
    """Resolve an **admin**-audience token and enforce the admin role (E1).

    Args:
        session: request-scoped database session.
        authorization: the ``Authorization`` header.

    Returns:
        AuthContext: the resolved admin principal.

    Raises:
        Unauthorized: missing/invalid token, revoked session, or the account
            is not an administrator.
    """
    token = _extract_token(authorization)
    ctx = await resolve_session_by_access(
        session,
        access_token=token,
        audience=TokenAudience.ADMIN.value,
        settings=get_settings(),
    )
    if ctx.user.role != UserRole.ADMIN:
        # Defense in depth: the admin audience already implies the role at
        # issue time, but re-checking here means a role downgrade takes
        # effect immediately even on a not-yet-expired token.
        raise Unauthorized("需要管理员权限", code=ErrorCode.ADMIN_REQUIRED)
    return ctx


CurrentUser = Annotated[AuthContext, Depends(get_user_context)]
CurrentAdmin = Annotated[AuthContext, Depends(get_admin_context)]
