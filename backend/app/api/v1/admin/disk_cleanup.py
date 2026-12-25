"""One-click disk cleanup for the console (v3.7.0): check first, then clean."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession, request_ip
from app.models.enums import AuditAction
from app.schemas.common import ok
from app.services.audit import write_audit
from app.services.disk_cleanup import Action, cleanup_state, request_cleanup

__all__ = ["router"]

router = APIRouter(prefix="/system/cleanup", tags=["admin-system"])


class CleanupIn(BaseModel):
    """``clean`` must name the preview the operator has just read."""

    model_config = ConfigDict(extra="forbid")

    action: Action
    preview_id: str | None = Field(default=None, max_length=32)


@router.get("", summary="清理程序的状态与最近一次结果")
async def get_cleanup(current: CurrentAdmin) -> dict[str, Any]:
    """Whether the host cleaner is alive, busy, and what it last reported."""
    return ok(cleanup_state())


@router.post("", summary="检查能清多少，或按刚才的检查结果清理")
async def start_cleanup(
    body: CleanupIn, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Queue one request; the host cleaner picks it up within a minute."""
    request_id = request_cleanup(body.action, body.preview_id)
    if body.action == "clean":
        await write_audit(
            session,
            action=AuditAction.TEMP_CLEANUP,
            actor_user_id=current.user.id,
            target_type="server_disk",
            target_id=request_id,
            ip=request_ip(request),
            detail={"preview": body.preview_id},
        )
        await session.commit()
    return ok(cleanup_state())
