"""Folders inside a reader's notes library (v3.7.0).

文件夹就是笔记这本书里的 ``Node(kind=folder)``，笔记是其中的 ``标题.md``，与导入的书同一种目录树，
所以阅读页目录、命题章节直接可用。笔记标题仍在整本里唯一，移动或改文件夹名不影响 ``[[链接]]``。
删除文件夹不删笔记：里面的内容移到上一级。
"""

from __future__ import annotations

import uuid
from typing import Any, Final

from sqlalchemy import func, literal, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, Conflict
from app.models.enums import NodeKind, PublishStatus, VisibleScope
from app.models.node import Node
from app.services.notes_service import (
    clean_title,
    load_folder,
    load_note,
    note_path,
    notes_space,
)

__all__ = ["create_folder", "delete_folder", "list_folders", "move_note", "update_folder"]

_MAX_NAME: Final[int] = 60
_MAX_DEPTH: Final[int] = 5
_MAX_FOLDERS: Final[int] = 300


def _clean_name(raw: str) -> str:
    # 去掉 .md：否则文件夹「极限.md」会和笔记「极限」占用同一路径。
    if not raw.strip():
        raise BadRequest("请给文件夹起个名字")
    name = clean_title(raw)[:_MAX_NAME].strip(" .")
    while name.lower().endswith(".md"):
        name = name[:-3].strip(" .")
    return name or "未命名文件夹"


async def _name_free(
    session: AsyncSession,
    *,
    space_id: uuid.UUID,
    parent_id: uuid.UUID | None,
    name: str,
    exclude: uuid.UUID | None = None,
) -> None:
    stmt = select(Node.id).where(
        Node.space_id == space_id,
        Node.kind == NodeKind.FOLDER,
        Node.parent_id.is_not_distinct_from(parent_id),
        func.lower(Node.title) == name.lower(),
    )
    if exclude is not None:
        stmt = stmt.where(Node.id != exclude)
    if await session.scalar(stmt.limit(1)) is not None:
        raise Conflict(f"这里已经有文件夹「{name}」了")


def _too_deep() -> BadRequest:
    return BadRequest(f"文件夹最多 {_MAX_DEPTH} 层")


async def list_folders(session: AsyncSession, *, user_id: uuid.UUID) -> list[dict[str, Any]]:
    """Every folder of the caller, parents before children."""
    space = await notes_space(session, user_id=user_id)
    if space is None:
        return []
    rows = (
        await session.execute(
            select(Node.id, Node.title, Node.parent_id)
            .where(Node.space_id == space.id, Node.kind == NodeKind.FOLDER)
            .order_by(Node.path)
        )
    ).all()
    return [
        {"id": str(i), "name": title, "parent_id": str(parent) if parent else None}
        for i, title, parent in rows
    ]


async def create_folder(
    session: AsyncSession, *, user_id: uuid.UUID, name: str, parent_id: uuid.UUID | None
) -> uuid.UUID:
    """Create a folder under ``parent_id`` (None: the top level); the caller commits."""
    title = _clean_name(name)
    space = await notes_space(session, user_id=user_id, create=True)
    assert space is not None
    parent = await load_folder(session, user_id=user_id, folder_id=parent_id)
    if parent is not None and parent.path.count("/") + 2 > _MAX_DEPTH:
        raise _too_deep()
    held = await session.scalar(
        select(func.count())
        .select_from(Node)
        .where(Node.space_id == space.id, Node.kind == NodeKind.FOLDER)
    )
    if int(held or 0) >= _MAX_FOLDERS:
        raise BadRequest("文件夹数量已达上限")
    await _name_free(session, space_id=space.id, parent_id=parent_id, name=title)
    folder = Node(
        id=uuid.uuid4(),
        space_id=space.id,
        parent_id=parent_id,
        path=f"{parent.path}/{title}" if parent else title,
        title=title,
        kind=NodeKind.FOLDER,
        published_status=PublishStatus.PUBLISHED,
        visible_scope=VisibleScope.ALL,
        created_by=user_id,
        updated_by=user_id,
    )
    session.add(folder)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise Conflict(f"这里已经有文件夹「{title}」了") from exc
    return folder.id


async def _repath(session: AsyncSession, *, space_id: uuid.UUID, old: str, new: str) -> None:
    """Move every path under ``old/`` to ``new/`` (``new`` may be empty: the top level)."""
    prefix = f"{new}/" if new else ""
    await session.execute(
        update(Node)
        .where(Node.space_id == space_id, Node.path.startswith(f"{old}/", autoescape=True))
        # updated_at 原样写回：整理文件夹不算改过笔记，列表顺序不该变。
        .values(
            path=literal(prefix).concat(func.substr(Node.path, len(old) + 2)),
            updated_at=Node.updated_at,
        )
        .execution_options(synchronize_session=False)
    )


async def update_folder(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    folder_id: uuid.UUID,
    name: str,
    parent_id: uuid.UUID | None,
) -> None:
    """Rename and/or move a folder; everything inside follows."""
    folder = await load_folder(session, user_id=user_id, folder_id=folder_id)
    assert folder is not None
    title = _clean_name(name)
    parent = await load_folder(session, user_id=user_id, folder_id=parent_id)
    old = folder.path
    if parent is not None:
        if parent.id == folder.id or parent.path.startswith(f"{old}/"):
            raise BadRequest("不能把文件夹移到它自己里面")
        deepest = await session.scalar(
            select(func.max(func.length(Node.path) - func.length(func.replace(Node.path, "/", ""))))
            .where(
                Node.space_id == folder.space_id,
                Node.kind == NodeKind.FOLDER,
                (Node.id == folder.id) | Node.path.startswith(f"{old}/", autoescape=True),
            )
        )
        below = int(deepest or 0) - old.count("/")
        if parent.path.count("/") + 2 + below > _MAX_DEPTH:
            raise _too_deep()
    await _name_free(
        session, space_id=folder.space_id, parent_id=parent_id, name=title, exclude=folder.id
    )
    new = f"{parent.path}/{title}" if parent else title
    folder.title = title
    folder.parent_id = parent_id
    folder.path = new
    folder.updated_by = user_id
    try:
        await session.flush()
    except IntegrityError as exc:
        raise Conflict(f"这里已经有文件夹「{title}」了") from exc
    if new != old:
        await _repath(session, space_id=folder.space_id, old=old, new=new)


async def delete_folder(
    session: AsyncSession, *, user_id: uuid.UUID, folder_id: uuid.UUID
) -> None:
    """Remove a folder; its notes and subfolders move up one level."""
    folder = await load_folder(session, user_id=user_id, folder_id=folder_id)
    assert folder is not None
    space_id, parent_id, old = folder.space_id, folder.parent_id, folder.path
    names = (
        await session.scalars(
            select(Node.title).where(Node.parent_id == folder.id, Node.kind == NodeKind.FOLDER)
        )
    ).all()
    for name in names:
        await _name_free(
            session, space_id=space_id, parent_id=parent_id, name=name, exclude=folder.id
        )
        if name.lower() == folder.title.lower():
            raise Conflict(f"里面还有一个同名的「{name}」，请先给它改名")
    # 已删除的笔记也要改挂到上一级：外键是级联删除，否则它们会跟着消失、无法撤销。
    await session.execute(
        update(Node)
        .where(Node.parent_id == folder.id)
        .values(parent_id=parent_id, updated_at=Node.updated_at)
        .execution_options(synchronize_session=False)
    )
    await _repath(
        session, space_id=space_id, old=old, new=old.rsplit("/", 1)[0] if "/" in old else ""
    )
    await session.execute(
        Node.__table__.delete().where(Node.__table__.c.id == folder_id)  # type: ignore[attr-defined]
    )
    session.expunge(folder)


async def move_note(
    session: AsyncSession, *, user_id: uuid.UUID, note_id: uuid.UUID, folder_id: uuid.UUID | None
) -> None:
    """Put a note into another folder (None: the top level)."""
    note = await load_note(session, user_id=user_id, note_id=note_id)
    folder = await load_folder(session, user_id=user_id, folder_id=folder_id)
    await session.execute(
        update(Node)
        .where(Node.id == note.id)
        .values(
            parent_id=folder_id,
            path=note_path(folder, note.title),
            updated_at=Node.updated_at,
        )
        .execution_options(synchronize_session=False)
    )
