"""Admin: AI Course Studio endpoints (v4.0.0), under ``/admin/pbl/studio``.

所有改动都写审计（``pbl_studio``，detail 记具体动作）。模型调用一律进 ``selfbuild`` 队列（建库专职 worker），
接口只登记并立即返回；浏览器轮询 ``GET /sessions/{id}`` 看进度。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession, parse_uuid_param, request_ip
from app.models.enums import AuditAction
from app.models.pbl import PblAuthoringSession
from app.schemas.common import ok
from app.services.audit import write_audit
from app.services.pbl import studio
from app.tasks import pbl_studio_tasks

router = APIRouter(prefix="/pbl/studio", tags=["admin-pbl-studio"])


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateBody(_Body):
    brief: str = Field(min_length=1, max_length=2000)
    title: str = Field(default="", max_length=160)
    domain: str = Field(default="engineering", max_length=16)


class OutlineBody(_Body):
    outline: dict[str, Any] | None = None


class MessageBody(_Body):
    text: str = Field(min_length=1, max_length=1000)


class RevisionBody(_Body):
    n: int = Field(ge=1)


class EditBody(_Body):
    pack: dict[str, Any] | None = None
    block_from: int | None = Field(default=None, ge=1)
    block_path: str | None = Field(default=None, max_length=200)
    note: str = Field(default="", max_length=200)


class ImportBody(_Body):
    pack: dict[str, Any]


async def _audit(db: Any, request: Request, current: CurrentAdmin, target: str, action: str, **detail: Any) -> None:
    await write_audit(
        db,
        action=AuditAction.PBL_STUDIO,
        actor_user_id=current.user.id,
        target_type="pbl_studio",
        target_id=target,
        ip=request_ip(request),
        detail={"action": action, **detail},
    )


def _sid(value: str) -> uuid.UUID:
    return parse_uuid_param(value, what="session_id")


@router.get("/sessions", summary="工作室会话列表")
async def list_sessions(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(PblAuthoringSession).order_by(PblAuthoringSession.updated_at.desc()).limit(100)
        )
    ).scalars().all()
    return ok(
        {
            "items": [
                {"id": str(r.id), "title": r.title, "status": r.status, "busy": r.busy,
                 "current_revision": r.current_revision, "updated_at": r.updated_at.isoformat()}
                for r in rows
            ]
        }
    )


@router.post("/sessions", summary="新建工作室会话（AI 拟大纲）")
async def create_session(body: CreateBody, request: Request, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    row = await studio.create(session, user_id=current.user.id, brief=body.brief, domain=body.domain, title=body.title)
    await _audit(session, request, current, str(row.id), "create")
    await session.commit()
    pbl_studio_tasks.enqueue(row.id, "outline")
    return ok(await studio.session_view(session, row.id))


@router.post("/import", summary="把已有内容包导入工作室")
async def import_session(body: ImportBody, request: Request, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    row = await studio.import_pack(session, user_id=current.user.id, pack=body.pack)
    await _audit(session, request, current, str(row.id), "import")
    await session.commit()
    return ok(await studio.session_view(session, row.id))


@router.get("/sessions/{session_id}", summary="工作室会话详情（含进度，前端轮询）")
async def get_session(session_id: str, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    return ok(await studio.session_view(session, _sid(session_id)))


@router.get("/sessions/{session_id}/revisions/{n}", summary="某一版的完整内容包")
async def get_revision(session_id: str, n: int, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    return ok(await studio.revision_pack(session, _sid(session_id), n))


@router.post("/sessions/{session_id}/outline", summary="确认大纲（AI 写全文）")
async def confirm(session_id: str, body: OutlineBody, request: Request, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    row = await studio.confirm_outline(session, _sid(session_id), body.outline)
    await _audit(session, request, current, session_id, "confirm_outline")
    await session.commit()
    pbl_studio_tasks.enqueue(row.id, "author")
    return ok(await studio.session_view(session, row.id))


@router.post("/sessions/{session_id}/retry-outline", summary="重新生成大纲")
async def retry_outline(session_id: str, request: Request, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    row = await studio._session(session, _sid(session_id), lock=True)
    studio._require_idle(row)
    row.busy = True
    await _audit(session, request, current, session_id, "retry_outline")
    await session.commit()
    pbl_studio_tasks.enqueue(row.id, "outline")
    return ok(await studio.session_view(session, row.id))


@router.post("/sessions/{session_id}/messages", summary="发一条修改意见（AI 给 JSON Patch）")
async def message(session_id: str, body: MessageBody, request: Request, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    row = await studio.post_message(session, _sid(session_id), body.text)
    await _audit(session, request, current, session_id, "message")
    await session.commit()
    pbl_studio_tasks.enqueue(row.id, "message", {"text": body.text})
    return ok(await studio.session_view(session, row.id))


@router.post("/sessions/{session_id}/simulate", summary="模拟学生试做")
async def simulate(session_id: str, request: Request, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    row = await studio.request_student(session, _sid(session_id))
    await _audit(session, request, current, session_id, "simulate_student")
    await session.commit()
    pbl_studio_tasks.enqueue(row.id, "student")
    return ok(await studio.session_view(session, row.id))


@router.post("/sessions/{session_id}/revert", summary="回退到某一版")
async def revert(session_id: str, body: RevisionBody, request: Request, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    revision = await studio.revert(session, _sid(session_id), body.n)
    await _audit(session, request, current, session_id, "revert", to=body.n, new=revision.n)
    await session.commit()
    return ok(await studio.session_view(session, _sid(session_id)))


@router.post("/sessions/{session_id}/edit", summary="人工修改（整包或从旧版取回一块）")
async def edit(session_id: str, body: EditBody, request: Request, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    revision = await studio.operator_edit(
        session, _sid(session_id), pack=body.pack, block_from=body.block_from,
        block_path=body.block_path, note=body.note,
    )
    await _audit(session, request, current, session_id, "edit", new=revision.n, block=body.block_path or "")
    await session.commit()
    return ok(await studio.session_view(session, _sid(session_id)))


@router.post("/sessions/{session_id}/branch", summary="从某一版分出新会话")
async def branch(session_id: str, body: RevisionBody, request: Request, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    fork = await studio.branch(session, _sid(session_id), body.n, user_id=current.user.id)
    await _audit(session, request, current, session_id, "branch", n=body.n, fork=str(fork.id))
    await session.commit()
    return ok(await studio.session_view(session, fork.id))


@router.post("/sessions/{session_id}/save", summary="保存为微项目（进入审核队列）")
async def save(session_id: str, request: Request, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    micro = await studio.save(session, _sid(session_id), actor_id=current.user.id)
    await _audit(session, request, current, session_id, "save", micro=str(micro.id))
    await session.commit()
    return ok({"micro_id": str(micro.id), "session": await studio.session_view(session, _sid(session_id))})


@router.delete("/sessions/{session_id}", summary="删除工作室会话")
async def remove(session_id: str, request: Request, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    await studio.delete(session, _sid(session_id))
    await _audit(session, request, current, session_id, "delete")
    await session.commit()
    return ok({"deleted": True})
