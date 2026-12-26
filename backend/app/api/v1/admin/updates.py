"""Admin: one-click site update (v4.0.1). See app.services.site_update.

检查更新、清理缓存是只读/安全操作，直接提交；「一键更新」和「退回上一版本」
会重启网站，必须二次确认：开了两步验证的管理员输动态码（或恢复码），没开的输登录密码。
确认失败返回 400 而不是 401——后台前端把 401 当成「登录失效」，会把人踢出后台。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession, request_ip
from app.core.errors import BadRequest
from app.core.security import verify_password
from app.models.enums import AuditAction
from app.schemas.common import ok
from app.services import site_update
from app.services.audit import write_audit, write_audit_durable
from app.services.totp_service import totp_status, verify_login_code

__all__ = ["router"]

router = APIRouter(prefix="/updates", tags=["admin-updates"])


class ConfirmIn(BaseModel):
    """Second confirmation for actions that restart the site."""

    password: str = Field(default="", max_length=256)
    code: str = Field(default="", max_length=64)


async def _audit(
    session: DbSession, request: Request, current: CurrentAdmin, op: str, **extra: Any
) -> None:
    # 复用 config_update 审计动作（不为此加数据库迁移），用 detail.op 区分。
    await write_audit(
        session,
        action=AuditAction.CONFIG_UPDATE,
        actor_user_id=current.user.id,
        target_type="site_update",
        target_id=extra.pop("job_id", None),
        ip=request_ip(request),
        detail={"op": op, **extra},
    )


async def _confirm(
    session: DbSession, request: Request, current: CurrentAdmin, body: ConfirmIn, op: str
) -> None:
    user = current.user
    if totp_status(user).get("enabled"):
        accepted, method = await verify_login_code(session, user=user, code=body.code.strip())
        reason = "动态码不正确或已用过，请输入验证器 App 上最新的 6 位数字"
    else:
        accepted = bool(user.password_hash) and verify_password(body.password, user.password_hash)
        method = "password"
        reason = "登录密码不正确"
    if not accepted:
        await write_audit_durable(
            session,
            action=AuditAction.CONFIG_UPDATE,
            actor_user_id=user.id,
            target_type="site_update",
            ip=request_ip(request),
            detail={"op": f"{op}_confirm_failed"},
        )
        raise BadRequest(reason)
    _ = method


@router.get("", summary="一键更新：执行器状态、当前版本、检查结果与进度")
async def get_overview(current: CurrentAdmin) -> dict[str, Any]:
    view = site_update.overview()
    view["confirm_with"] = "code" if totp_status(current.user).get("enabled") else "password"
    return ok(view)


@router.post("/check", summary="检查 GitHub 上的新版本（不改动网站）")
async def check(
    request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    job_id = site_update.submit("check", requested_by=current.user.email)
    await _audit(session, request, current, "check", job_id=job_id)
    return ok({"job_id": job_id})


@router.post("/cleanup", summary="清理构建缓存（释放磁盘，不涉及数据）")
async def cleanup(
    request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    job_id = site_update.submit("cleanup", requested_by=current.user.email)
    await _audit(session, request, current, "cleanup", job_id=job_id)
    return ok({"job_id": job_id})


@router.post("/update", summary="一键更新到 GitHub 最新版本（需二次确认）")
async def update(
    body: ConfirmIn, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    await _confirm(session, request, current, body, "update")
    job_id = site_update.submit("update", requested_by=current.user.email)
    await _audit(session, request, current, "update", job_id=job_id)
    return ok({"job_id": job_id})


@router.post("/rollback", summary="退回上一版本（需二次确认）")
async def rollback(
    body: ConfirmIn, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    await _confirm(session, request, current, body, "rollback")
    job_id = site_update.submit("rollback", requested_by=current.user.email)
    await _audit(session, request, current, "rollback", job_id=job_id)
    return ok({"job_id": job_id})


@router.get("/logs/{job_id}", summary="某次任务的完整日志（末尾 400 行）")
async def log(job_id: str, current: CurrentAdmin) -> dict[str, Any]:
    _ = current
    return ok({"job_id": job_id, "text": site_update.read_log(job_id)})
