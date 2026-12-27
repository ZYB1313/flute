"""Second confirmation for high-impact console actions.

开了两步验证的管理员输动态码（或恢复码），没开的输登录密码。确认失败返回 400 而不是
401——后台前端把 401 当成「登录失效」，会把人踢出后台。
"""

from __future__ import annotations

from fastapi import Request
from pydantic import BaseModel, Field

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession, request_ip
from app.core.errors import BadRequest
from app.core.security import verify_password
from app.models.enums import AuditAction
from app.services.audit import write_audit_durable
from app.services.totp_service import totp_status, verify_login_code

__all__ = ["ConfirmIn", "confirm_operator"]


class ConfirmIn(BaseModel):
    """The operator's own credential, re-supplied."""

    password: str = Field(default="", max_length=256)
    code: str = Field(default="", max_length=64)


async def confirm_operator(
    session: DbSession,
    request: Request,
    current: CurrentAdmin,
    body: ConfirmIn,
    *,
    op: str,
    target_type: str,
    target_id: str | None = None,
) -> None:
    """Re-check the acting admin's credential, auditing a failure durably.

    Args:
        session: request-scoped database session.
        request: the incoming request, for the audit IP.
        current: the acting admin.
        body: the re-supplied password or TOTP code.
        op: operation name recorded in the audit detail.
        target_type: audit target type.
        target_id: audit target id, when there is one.

    Raises:
        BadRequest: the credential does not match.
    """
    user = current.user
    if totp_status(user).get("enabled"):
        accepted, _ = await verify_login_code(session, user=user, code=body.code.strip())
        reason = "动态码不正确或已用过，请输入验证器 App 上最新的 6 位数字"
    else:
        accepted = bool(user.password_hash) and verify_password(
            body.password, user.password_hash or ""
        )
        reason = "登录密码不正确"
    if not accepted:
        await write_audit_durable(
            session,
            action=AuditAction.CONFIG_UPDATE,
            actor_user_id=user.id,
            target_type=target_type,
            target_id=target_id,
            ip=request_ip(request),
            detail={"op": f"{op}_confirm_failed"},
        )
        raise BadRequest(reason)
