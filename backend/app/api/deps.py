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

from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ErrorCode, Unauthorized
from app.db.session import get_db
from app.models.enums import TokenAudience, UserRole
from app.services.auth import AuthContext, resolve_session_by_access

__all__ = [
    "CurrentAccount",
    "CurrentAdmin",
    "CurrentUser",
    "get_account_context",
    "get_admin_context",
    "get_user_context",
]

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
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> AuthContext:
    """Resolve a **user**-audience access token into an AuthContext.

    v1.9：统一访问状态守卫挂在这里——所有声明 ``CurrentUser`` 的业务
    接口自动受锁。到期账号除白名单（登录/验证码/登出/refresh、购买与
    回调、激活码兑换、赞助查询、GET /me/access、管理员后台）外一律
    403 ACCOUNT_EXPIRED。白名单端点不声明 CurrentUser（公开）或使用
    ``CurrentAccount``（只鉴权不锁）。后端是唯一的锁，前端弹窗只是
    表现层。

    Args:
        session: request-scoped database session.
        request: the incoming request (whitelist path matching).
        authorization: the ``Authorization`` header.

    Returns:
        AuthContext: the resolved principal.

    Raises:
        Unauthorized: missing/invalid token, revoked session, inactive user.
        AccountExpired: trial ended and the path is not whitelisted.
    """
    token = _extract_token(authorization)
    ctx = await resolve_session_by_access(
        session,
        access_token=token,
        audience=TokenAudience.USER.value,
        settings=get_settings(),
    )
    if not _is_access_whitelisted(request.url.path):
        from app.services.access_service import check_access

        await check_access(session, ctx.user)
    return ctx


#: 到期账号仍可访问的认证类端点（相对 api_prefix 的路径）。购买/回调/
#: 赞助查询/兑换/访问状态本身是公开端点或走 CurrentAccount，不在此列。
_ACCESS_WHITELIST: frozenset[str] = frozenset(
    {
        "/auth/login",
        "/auth/register",
        "/auth/send-code",
        "/auth/refresh",
        "/auth/logout",
        "/auth/redeem",
        "/auth/admin/login",
        "/auth/admin/logout",
        "/auth/admin/refresh",
        "/me/access",
    }
)


def _is_access_whitelisted(path: str) -> bool:
    """Whether a request path bypasses the expiry gate.

    Args:
        path: the full request path (includes the API prefix).

    Returns:
        bool: True for whitelisted auth/account endpoints and admin routes.
    """
    prefix = get_settings().api_prefix
    rel = path[len(prefix) :] if path.startswith(prefix) else path
    if rel.startswith("/admin"):
        return True
    return rel in _ACCESS_WHITELIST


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


async def get_account_context(
    session: Annotated[AsyncSession, Depends(get_db)],
    authorization: Annotated[str | None, Header()] = None,
) -> AuthContext:
    """Resolve a user token WITHOUT the expiry gate (v1.9 whitelist).

    供 ``GET /me/access`` 与 ``POST /auth/redeem`` 使用：到期账号必须
    能读到自己的状态、能走激活出口。这两个端点之外一律用 CurrentUser。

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


CurrentUser = Annotated[AuthContext, Depends(get_user_context)]
CurrentAdmin = Annotated[AuthContext, Depends(get_admin_context)]
#: 只鉴权、不受到期锁的账号依赖（白名单端点专用）。
CurrentAccount = Annotated[AuthContext, Depends(get_account_context)]
