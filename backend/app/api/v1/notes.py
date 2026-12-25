"""Reader-owned notes: editing, linking, and AI helpers (v3.6.0).

AI 动作走 SSE，与问答共用网关、试用额度与内容台账；结果写进 ``note_ai_results`` 后以
``saved`` 帧下发。笔记正文只有 ``PUT /notes/{id}`` 能改，AI 端点没有写正文的路径。
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CurrentUser
from app.api.v1.ai import get_gateway
from app.core.deps import DbSession
from app.schemas.common import ok
from app.services import (
    access_service,
    note_ai_service,
    note_extra_service,
    note_folder_service,
    notes_service,
)
from app.services.ai_content_service import record_ai_reply, record_user_input
from app.services.ai_gateway.gateway import AIGateway, GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.rag_context import Passage
from app.services.rag_retrieval import cite_sources, retrieve_passages
from app.services.scope import scope_from_context

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.notes")
router = APIRouter(prefix="/notes", tags=["notes"])
Gateway = Annotated[AIGateway, Depends(get_gateway)]

_SSE_HEADERS = {
    "X-Accel-Buffering": "no",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


class NoteCreateIn(BaseModel):
    """A new note."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="", max_length=400)
    body: str = Field(default="", max_length=notes_service.MAX_BODY_CHARS)


class NoteNewIn(NoteCreateIn):
    """A new note and the folder it goes into; None is the top level."""

    folder_id: uuid.UUID | None = None


class FolderIn(BaseModel):
    """A folder's name and where it sits; ``parent_id`` None is the top level."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=200)
    parent_id: uuid.UUID | None = None


class NoteMoveIn(BaseModel):
    """Where to put a note."""

    model_config = ConfigDict(extra="forbid")

    folder_id: uuid.UUID | None


class NoteUpdateIn(NoteCreateIn):
    """An edit plus the digest of the version it was made on."""

    base_sha256: str = Field(max_length=64)


class VersionRestoreIn(BaseModel):
    """The digest of the note the caller is looking at."""

    model_config = ConfigDict(extra="forbid")

    base_sha256: str = Field(max_length=64)


class LinkSearchIn(BaseModel):
    """What the user wants to link to; empty asks for suggestions."""

    model_config = ConfigDict(extra="forbid")

    said: str = Field(default="", max_length=200)


class NoteAiIn(BaseModel):
    """One AI helper request on a selection."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["organize", "detail", "explain"]
    text: str = Field(min_length=1, max_length=note_ai_service.MAX_SOURCE_CHARS * 2)
    level: int = Field(default=3, ge=1, le=5)
    context: str = Field(default="", max_length=4000)
    question: str = Field(default="", max_length=300)


def _frame(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.get("", summary="我的笔记列表")
async def list_notes(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """The caller's folders, and notes most recently edited first."""
    data = await notes_service.list_notes(session, user_id=current.user_id)
    data["folders"] = await note_folder_service.list_folders(session, user_id=current.user_id)
    return ok(data)


@router.post("", summary="新建笔记")
async def create_note(
    payload: NoteNewIn, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Create a note; the library itself appears with the first one."""
    note = await notes_service.create_note(
        session,
        user_id=current.user_id,
        title=payload.title,
        body=payload.body,
        folder_id=payload.folder_id,
    )
    await session.commit()
    await session.refresh(note)
    return ok(await notes_service.note_detail(session, note))


@router.post("/folders", summary="新建文件夹")
async def create_folder(
    payload: FolderIn, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Create a folder in the caller's notes."""
    folder_id = await note_folder_service.create_folder(
        session, user_id=current.user_id, name=payload.name, parent_id=payload.parent_id
    )
    await session.commit()
    return ok({"id": str(folder_id)})


@router.put("/folders/{folder_id}", summary="改名或移动文件夹")
async def update_folder(
    folder_id: uuid.UUID, payload: FolderIn, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Rename and/or move a folder with everything inside."""
    await note_folder_service.update_folder(
        session,
        user_id=current.user_id,
        folder_id=folder_id,
        name=payload.name,
        parent_id=payload.parent_id,
    )
    await session.commit()
    return ok({"id": str(folder_id)})


@router.delete("/folders/{folder_id}", summary="删除文件夹，内容移到上一级")
async def delete_folder(
    folder_id: uuid.UUID, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Remove a folder; no note is ever deleted with it."""
    await note_folder_service.delete_folder(session, user_id=current.user_id, folder_id=folder_id)
    await session.commit()
    return ok({"deleted": str(folder_id)})


@router.delete("/ai/{result_id}", summary="删除一条 AI 结果")
async def delete_ai_result(
    result_id: uuid.UUID, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Delete one saved AI result; the note itself is untouched."""
    await note_ai_service.delete_result(session, user_id=current.user_id, result_id=result_id)
    await session.commit()
    return ok({"deleted": str(result_id)})


@router.get("/search", summary="在全部笔记里找")
async def search_notes(
    session: DbSession,
    current: CurrentUser,
    q: Annotated[str, Query(max_length=100)] = "",
) -> dict[str, Any]:
    """Titles and full bodies, not just the opening lines."""
    return ok(await note_extra_service.find_notes(session, user_id=current.user_id, query=q))


@router.get("/trash", summary="回收站")
async def list_trash(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """Deleted notes that can still be restored."""
    return ok(await note_extra_service.list_trash(session, user_id=current.user_id))


@router.delete("/trash", summary="清空回收站")
async def empty_trash(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """Permanently delete every trashed note."""
    removed, files = await note_extra_service.empty_trash(session, user_id=current.user_id)
    await session.commit()
    await note_extra_service.drop_files(files)
    return ok({"removed": removed})


@router.delete("/trash/{note_id}", summary="彻底删除一篇")
async def purge_note(
    note_id: uuid.UUID, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Permanently delete one trashed note."""
    files = await note_extra_service.purge_note(
        session, user_id=current.user_id, note_id=note_id
    )
    await session.commit()
    await note_extra_service.drop_files(files)
    return ok({"removed": 1})


@router.post("/images", summary="上传笔记图片")
async def upload_image(
    file: UploadFile, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Store one picture; the note refers to it by the returned path."""
    data = await file.read(note_extra_service.MAX_IMAGE_BYTES + 1)
    saved = await note_extra_service.add_image(session, user_id=current.user_id, data=data)
    await session.commit()
    return ok(saved)


@router.get("/{note_id}/versions", summary="历史版本")
async def list_versions(
    note_id: uuid.UUID, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """When each kept version was archived."""
    return ok(
        await note_extra_service.note_versions(session, user_id=current.user_id, note_id=note_id)
    )


@router.get("/{note_id}/versions/{version_id}", summary="看一个历史版本")
async def get_version(
    note_id: uuid.UUID, version_id: uuid.UUID, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """One earlier version with its body."""
    found = await note_extra_service.version_body(
        session, user_id=current.user_id, note_id=note_id, version_id=version_id
    )
    found["images"] = await note_extra_service.image_urls(
        session, user_id=current.user_id, body=found["body"]
    )
    return ok(found)


@router.post("/{note_id}/versions/{version_id}/restore", summary="恢复到这个版本")
async def restore_version(
    note_id: uuid.UUID,
    version_id: uuid.UUID,
    body: VersionRestoreIn,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Bring an earlier body back; the current one is archived first."""
    note = await note_extra_service.restore_version(
        session,
        user_id=current.user_id,
        note_id=note_id,
        version_id=version_id,
        base_sha256=body.base_sha256,
    )
    await session.commit()
    return ok(await notes_service.note_detail(session, note))


@router.get("/{note_id}", summary="打开笔记")
async def get_note(note_id: uuid.UUID, session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """Source, digest, links and saved AI results of one note."""
    note = await notes_service.load_note(session, user_id=current.user_id, note_id=note_id)
    detail = await notes_service.note_detail(session, note)
    detail["ai_results"] = await note_ai_service.list_results(
        session, user_id=current.user_id, note_id=note_id
    )
    detail["images"] = await note_extra_service.image_urls(
        session, user_id=current.user_id, body=detail["body"]
    )
    return ok(detail)


@router.put("/{note_id}", summary="保存笔记")
async def update_note(
    note_id: uuid.UUID, payload: NoteUpdateIn, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Save title and body; 409 when the note changed elsewhere since it was opened."""
    note = await notes_service.update_note(
        session,
        user_id=current.user_id,
        note_id=note_id,
        title=payload.title,
        body=payload.body,
        base_sha256=payload.base_sha256,
    )
    await session.commit()
    await session.refresh(note)
    return ok(await notes_service.note_detail(session, note))


@router.put("/{note_id}/folder", summary="移动笔记")
async def move_note(
    note_id: uuid.UUID, payload: NoteMoveIn, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Put a note into another folder."""
    await note_folder_service.move_note(
        session, user_id=current.user_id, note_id=note_id, folder_id=payload.folder_id
    )
    await session.commit()
    return ok({"id": str(note_id)})


@router.delete("/{note_id}", summary="删除笔记")
async def delete_note(
    note_id: uuid.UUID, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Move a note to the trash (recoverable through the restore endpoint)."""
    await notes_service.delete_note(session, user_id=current.user_id, note_id=note_id)
    await session.commit()
    return ok({"deleted": str(note_id)})


@router.post("/{note_id}/restore", summary="恢复刚删除的笔记")
async def restore_note(
    note_id: uuid.UUID, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Undo a delete."""
    note = await notes_service.restore_note(session, user_id=current.user_id, note_id=note_id)
    await session.commit()
    await session.refresh(note)
    return ok(await notes_service.note_detail(session, note))


@router.post("/{note_id}/link-targets", summary="想关联哪篇笔记")
async def link_targets(
    note_id: uuid.UUID, payload: LinkSearchIn, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Candidates for a link, by the user's own words or by the note's content."""
    note = await notes_service.load_note(session, user_id=current.user_id, note_id=note_id)
    items = await notes_service.find_link_targets(
        session, scope_from_context(current), note=note, said=payload.said
    )
    return ok(items)


@router.post("/{note_id}/ai", summary="整理 / 调整详略 / 解释")
async def note_ai(
    note_id: uuid.UUID,
    payload: NoteAiIn,
    session: DbSession,
    current: CurrentUser,
    gateway: Gateway,
) -> StreamingResponse:
    """Stream one AI helper result and store it beside the note."""
    note = await notes_service.load_note(session, user_id=current.user_id, note_id=note_id)
    passages: list[Passage] = []
    if payload.action == "explain":
        found = await retrieve_passages(
            session,
            scope_from_context(current),
            space_id=note.space_id,
            query=payload.question.strip() or payload.text[:120],
            limit=4,
            match_titles=True,
        )
        passages = [p for p in found if p.node_id != str(note_id)][:3]
    messages = note_ai_service.build_note_messages(
        payload.action,
        title=note.title,
        text=payload.text,
        level=payload.level,
        context=payload.context,
        passages=passages,
        question=payload.question,
    )
    await gateway.ensure_available(RoutingMode.CHAT)
    await access_service.bump_ai_usage(session, current.user)
    message_id = await record_user_input(
        session,
        user_id=current.user_id,
        space_id=note.space_id,
        mode="note",
        content=payload.text,
        chapter=f"{note_ai_service.ACTIONS[payload.action]} · {note.title}",
        round_id=str(note_id),
    )
    await session.commit()
    user_id = current.user_id

    async def _body() -> AsyncIterator[str]:
        from app.db.session import get_session_factory

        parts: list[str] = []
        try:
            async for event in gateway.stream(
                mode=RoutingMode.CHAT,
                messages=messages,
                request_id=uuid.uuid4().hex,
                enable_thinking=False,
                max_tokens=note_ai_service.output_tokens(payload.level),
            ):
                if event.kind is GatewayEventKind.DELTA:
                    parts.append(event.text)
                    yield _frame({"type": "delta", "text": event.text})
                elif event.kind is GatewayEventKind.QUEUED:
                    yield _frame({"type": "queued", "position": event.position})
                elif event.kind is GatewayEventKind.ERROR:
                    yield _frame({"type": "error", "text": event.text or "生成中断，请再试一次"})
                    return
            reply = "".join(parts).strip()
            if not reply:
                yield _frame({"type": "error", "text": "AI 这次没有返回内容，请再试一次"})
                return
            sources = cite_sources(
                passages, prompt=messages[1]["content"], query=payload.text, reply=reply
            )
            async with get_session_factory()() as own:
                row = await note_ai_service.save_result(
                    own,
                    user_id=user_id,
                    note_id=note_id,
                    action=payload.action,
                    level=payload.level,
                    source_text=payload.text,
                    content=reply,
                    sources=sources,
                )
                await record_ai_reply(own, message_id=message_id, reply=reply)
                await own.commit()
                saved = note_ai_service.result_out(row)
            yield _frame({"type": "saved", "result": saved})
            yield _frame({"type": "done"})
        except Exception:
            logger.exception("note ai failed user=%s note=%s", user_id, note_id)
            yield _frame({"type": "error", "text": "生成中断，请再试一次"})

    return StreamingResponse(
        _body(), media_type="text/event-stream; charset=utf-8", headers=_SSE_HEADERS
    )
