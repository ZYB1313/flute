"""Account project-book sync and blocker-focused Q&A coaching (v2.5.0).

The sync API is plain JSON with an optimistic revision. The coaching endpoint
is an AI entry, so it reuses the existing gateway SSE transport, trial daily
limit and admin AI-input ledger. It is scoped to the learner's own project
fields and never receives another account's snapshot.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CurrentUser
from app.api.v1.ai import get_gateway
from app.core.deps import DbSession
from app.core.errors import BadRequest, TrialBlocked
from app.schemas.common import ok
from app.services import access_service, project_workspace_service
from app.services.ai_content_service import record_ai_reply, record_user_input
from app.services.ai_gateway.gateway import AIGateway, GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.ai_guard import clean_history, screen
from app.services.project_coach_service import build_project_coach_messages

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.projects")


async def _block_trial(session: DbSession, current: CurrentUser) -> None:
    """The personal project book is for activated accounts only (v3.4.0).

    挂在 router 上，读、写、教练三个接口一起锁；前端锁页只是表现层。试用期之前
    存过的项目不删除，激活后原样可用。
    """
    info = await access_service.get_access(session, current.user)
    if info.state == access_service.STATE_TRIAL:
        raise TrialBlocked("项目本为激活专属功能，购买激活码后即可使用")


router = APIRouter(prefix="/projects", tags=["projects"], dependencies=[Depends(_block_trial)])
Gateway = Annotated[AIGateway, Depends(get_gateway)]

_SSE_HEADERS = {
    "X-Accel-Buffering": "no",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


class ProjectWorkspaceIn(BaseModel):
    """Full project-book snapshot plus the revision the client edited from."""

    model_config = ConfigDict(extra="forbid")

    projects: list[dict[str, Any]] = Field(max_length=50)
    revision: int = Field(ge=0)


class CoachHistoryIn(BaseModel):
    """One user/assistant turn in the blocker conversation."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class CoachBlockerIn(BaseModel):
    """Only the fields that help the coach; other project data stays local."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    source: str = Field(default="", max_length=80)
    work: str = Field(default="", max_length=30000)
    next_step: str = Field(default="", max_length=500)
    refs: list[str] = Field(default_factory=list, max_length=30)


class ProjectCoachIn(BaseModel):
    """Blocker context and recent turns for one streamed coaching answer."""

    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(default="", max_length=80)
    project_title: str = Field(min_length=1, max_length=120)
    project_source: str = Field(default="", max_length=120)
    blocker_id: str = Field(default="", max_length=80)
    blocker: CoachBlockerIn
    messages: list[CoachHistoryIn] = Field(min_length=1, max_length=16)


def _frame(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _fixed_reply(text: str) -> AsyncIterator[str]:
    yield _frame({"type": "delta", "text": text})
    yield _frame({"type": "done"})


@router.get("/workspace", summary="读取账号同步的项目本")
async def get_workspace(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """Return the signed-in account's current snapshot and revision."""
    result = await project_workspace_service.get_project_workspace(session, user_id=current.user_id)
    return ok(result)


@router.put("/workspace", summary="保存账号同步的项目本")
async def put_workspace(
    payload: ProjectWorkspaceIn, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Replace this account's snapshot only at its expected revision."""
    result = await project_workspace_service.save_project_workspace(
        session,
        user_id=current.user_id,
        projects=payload.projects,
        expected_revision=payload.revision,
    )
    return ok(result)


@router.post("/coach", summary="围绕项目卡点追问 AI 教练")
async def ask_project_coach(
    payload: ProjectCoachIn,
    session: DbSession,
    current: CurrentUser,
    gateway: Gateway,
) -> StreamingResponse:
    """Reuse the existing AI gateway and SSE contract for blocker coaching."""
    if payload.messages[-1].role != "user":
        raise BadRequest("最后一条消息必须是你发给 AI 的问题")
    question = payload.messages[-1].content.strip()
    blocked = screen(question)
    history = [item.model_dump() for item in payload.messages]
    try:
        messages = build_project_coach_messages(
            project_title=payload.project_title,
            project_source=payload.project_source,
            blocker={
                "title": payload.blocker.title,
                "source": payload.blocker.source,
                "work": payload.blocker.work,
                "next_step": payload.blocker.next_step,
                "refs": payload.blocker.refs,
            },
            history=history if blocked else clean_history(history),
        )
    except ValueError as exc:
        raise BadRequest("问题列表顺序不正确，请再发一次") from exc
    if blocked is None:
        await gateway.ensure_available(RoutingMode.CHAT)
        await access_service.bump_ai_usage(session, current.user)
    else:
        await access_service.check_ai_rate(current.user)
    message_id = await record_user_input(
        session,
        user_id=current.user_id,
        space_id=None,
        mode="project_coach",
        content=question,
        chapter=payload.project_title,
        round_id=(payload.project_id or payload.blocker_id or "project")[:64],
    )
    if blocked is not None:
        await record_ai_reply(session, message_id=message_id, reply=blocked)
        await session.commit()
        return StreamingResponse(
            _fixed_reply(blocked),
            media_type="text/event-stream; charset=utf-8",
            headers=_SSE_HEADERS,
        )
    await session.commit()
    request_id = uuid.uuid4().hex

    async def _body() -> AsyncIterator[str]:
        parts: list[str] = []
        failed = False
        try:
            async for event in gateway.stream(
                mode=RoutingMode.CHAT,
                messages=messages,
                request_id=request_id,
                enable_thinking=False,
            ):
                if event.kind is GatewayEventKind.DELTA:
                    parts.append(event.text)
                    yield _frame({"type": "delta", "text": event.text})
                elif event.kind is GatewayEventKind.QUEUED:
                    yield _frame({"type": "queued", "position": event.position})
                elif event.kind is GatewayEventKind.ERROR:
                    failed = True
                    yield _frame({"type": "error", "text": event.text or "回答中断，请点击重试"})
                elif event.kind is GatewayEventKind.DONE:
                    break
            if not failed and not "".join(parts).strip():
                failed = True
                yield _frame({"type": "error", "text": "AI 这次没有返回内容，请再问一次"})
        except Exception:
            failed = True
            logger.exception(
                "project coach stream failed user=%s request=%s", current.user_id, request_id
            )
            yield _frame({"type": "error", "text": "回答中断，请点击重试"})
        finally:
            reply = "".join(parts).strip()
            if reply:
                try:
                    from app.db.session import get_session_factory

                    factory = get_session_factory()
                    async with factory() as ledger_session:
                        await record_ai_reply(ledger_session, message_id=message_id, reply=reply)
                        await ledger_session.commit()
                except Exception:
                    logger.warning("project coach reply ledger failed", exc_info=True)
        if not failed:
            yield _frame({"type": "done"})

    return StreamingResponse(
        _body(), media_type="text/event-stream; charset=utf-8", headers=_SSE_HEADERS
    )
