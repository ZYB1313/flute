"""Notes: earlier versions, trash, full-text find, and pictures (v3.8.0).

编辑本身在 ``notes_service``；这里是围着一篇笔记的四件事。图片与导入的书同一种存法：
``Node(kind=asset)`` 加存储卷上的文件，所以阅读页、签名链接与删书清理都直接可用。
"""

from __future__ import annotations

import hashlib
import io
import re
import uuid
from typing import Any, Final

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, Conflict, NotFound
from app.models.enums import NodeKind, PublishStatus, VisibleScope
from app.models.node import Node, NodeContent, NodeVersion
from app.models.space import Space
from app.services.asset_url import build_asset_url
from app.services.notes_service import (
    TRASH_PREFIX,
    load_note,
    notes_space,
    replace_body,
)
from app.services.storage import get_storage
from app.services.version_service import get_version, list_versions

__all__ = [
    "MAX_IMAGE_BYTES",
    "add_image",
    "drop_files",
    "empty_trash",
    "find_notes",
    "image_urls",
    "list_trash",
    "note_versions",
    "purge_note",
    "restore_version",
    "version_body",
]

#: 前端先缩到长边 1600 再传，正常几百 KB；上限挡住绕过前端的大图。
MAX_IMAGE_BYTES: Final[int] = 5 * 1024 * 1024
#: 每人图片总量。服务器只有 40GB 磁盘，200 人各用满也在 20GB 以内。
MAX_IMAGES_TOTAL: Final[int] = 100 * 1024 * 1024
IMAGE_DIR: Final[str] = "assets"
_IMAGE_RE: Final[re.Pattern[str]] = re.compile(rf"{IMAGE_DIR}/[0-9a-f]{{32}}\.(?:png|jpg|gif|webp)")


# ---- 历史版本 ---------------------------------------------------------------


async def note_versions(
    session: AsyncSession, *, user_id: uuid.UUID, note_id: uuid.UUID
) -> list[dict[str, Any]]:
    """Kept versions of one note, newest first, without their bodies."""
    note = await load_note(session, user_id=user_id, note_id=note_id)
    return [
        {"id": row["id"], "created_at": row["created_at"]}
        for row in await list_versions(session, node_id=note.id)
    ]


async def version_body(
    session: AsyncSession, *, user_id: uuid.UUID, note_id: uuid.UUID, version_id: uuid.UUID
) -> dict[str, Any]:
    """One earlier version, to read before deciding to restore it."""
    note = await load_note(session, user_id=user_id, note_id=note_id)
    version = await get_version(session, version_id=version_id, node_id=note.id)
    return {
        "id": str(version.id),
        "created_at": version.created_at.isoformat(),
        "body": version.body,
    }


async def restore_version(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    note_id: uuid.UUID,
    version_id: uuid.UUID,
    base_sha256: str,
) -> Node:
    """Bring an earlier body back; what it replaces becomes a version itself.

    Raises:
        Conflict: the note was saved elsewhere since the caller opened it.
    """
    note = await load_note(session, user_id=user_id, note_id=note_id)
    version = await get_version(session, version_id=version_id, node_id=note.id)
    content = await session.scalar(
        select(NodeContent)
        .where(NodeContent.node_id == note.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if content is None:
        raise NotFound("笔记不存在或已删除")
    if content.body_sha256 != base_sha256:
        raise Conflict("这篇笔记在别处改过了，请先处理两边的差异")
    if version.body != content.body:
        await replace_body(
            session, note, content, version.body, user_id=user_id, keep_current=True
        )
    return note


# ---- 回收站 -----------------------------------------------------------------


def _trashed(user_id: uuid.UUID, space: Space) -> Any:
    return (
        Node.space_id == space.id,
        Space.owner_id == user_id,
        Node.kind == NodeKind.MD,
        Node.deleted_at.is_not(None),
        Node.path.startswith(TRASH_PREFIX),
    )


async def list_trash(session: AsyncSession, *, user_id: uuid.UUID) -> list[dict[str, Any]]:
    """Deleted notes that can still be restored, most recently deleted first."""
    space = await notes_space(session, user_id=user_id)
    if space is None:
        return []
    rows = (
        await session.execute(
            select(Node, NodeContent.word_count, func.left(NodeContent.body, 160))
            .join(Space, Space.id == Node.space_id)
            .join(NodeContent, NodeContent.node_id == Node.id)
            .where(*_trashed(user_id, space))
            .order_by(Node.deleted_at.desc())
        )
    ).all()
    return [
        {
            "id": str(note.id),
            "title": note.path.rsplit("/", 1)[-1].removesuffix(".md"),
            "excerpt": excerpt,
            "word_count": words,
            "deleted_at": note.deleted_at.isoformat() if note.deleted_at else None,
        }
        for note, words, excerpt in rows
    ]


async def _purge(session: AsyncSession, *, space: Space, ids: list[uuid.UUID]) -> list[str]:
    """Delete notes for good, with the pictures nothing else refers to.

    Returns:
        list[str]: storage keys to remove once the caller has committed.
    """
    if not ids:
        return []
    bodies = (
        await session.scalars(select(NodeContent.body).where(NodeContent.node_id.in_(ids)))
    ).all()
    old = (
        await session.scalars(select(NodeVersion.body).where(NodeVersion.node_id.in_(ids)))
    ).all()
    # 正文、历史版本、AI 结果都由外键级联删除。
    await session.execute(delete(Node).where(Node.id.in_(ids)))
    await session.flush()
    keys: list[str] = []
    for path in {p for text in (*bodies, *old) for p in _IMAGE_RE.findall(text)}:
        if not await _still_used(session, space=space, path=path):
            await session.execute(
                delete(Node).where(
                    Node.space_id == space.id, Node.path == path, Node.kind == NodeKind.ASSET
                )
            )
            keys.append(f"{space.id}/{path}")
    return keys


async def drop_files(keys: list[str]) -> None:
    """Remove stored pictures; called after the rows are gone for good."""
    for key in keys:
        await get_storage().delete(key)


async def _still_used(session: AsyncSession, *, space: Space, path: str) -> bool:
    mine = select(Node.id).where(Node.space_id == space.id)
    for model in (NodeContent, NodeVersion):
        hit = await session.scalar(
            select(model.node_id)
            .where(model.node_id.in_(mine), model.body.contains(path, autoescape=True))
            .limit(1)
        )
        if hit is not None:
            return True
    return False


async def purge_note(
    session: AsyncSession, *, user_id: uuid.UUID, note_id: uuid.UUID
) -> list[str]:
    """Delete one trashed note permanently; live notes are never touched."""
    space = await notes_space(session, user_id=user_id)
    found = space and await session.scalar(
        select(Node.id)
        .join(Space, Space.id == Node.space_id)
        .where(Node.id == note_id, *_trashed(user_id, space))
    )
    if not space or not found:
        raise NotFound("回收站里没有这篇笔记")
    return await _purge(session, space=space, ids=[note_id])


async def empty_trash(session: AsyncSession, *, user_id: uuid.UUID) -> tuple[int, list[str]]:
    """Permanently delete everything in the trash."""
    space = await notes_space(session, user_id=user_id)
    if space is None:
        return 0, []
    ids = list(
        (
            await session.scalars(
                select(Node.id)
                .join(Space, Space.id == Node.space_id)
                .where(*_trashed(user_id, space))
            )
        ).all()
    )
    return len(ids), await _purge(session, space=space, ids=ids)


# ---- 查找 -------------------------------------------------------------------


async def find_notes(
    session: AsyncSession, *, user_id: uuid.UUID, query: str, limit: int = 50
) -> list[dict[str, Any]]:
    """Notes whose title or body contains the words, with the text around the hit.

    按字面包含找而不走分词检索：在自己的笔记里找一句原话，漏掉比多给更糟。
    多个词用空格隔开时须同时出现。
    """
    words = query.split()[:6]
    space = await notes_space(session, user_id=user_id)
    if space is None or not words:
        return []
    stmt = (
        select(Node.id, Node.title, NodeContent.body)
        .join(NodeContent, NodeContent.node_id == Node.id)
        .where(Node.space_id == space.id, Node.kind == NodeKind.MD, Node.deleted_at.is_(None))
        .order_by(Node.title.icontains(words[0], autoescape=True).desc(), Node.updated_at.desc())
        .limit(limit)
    )
    for word in words:
        stmt = stmt.where(
            or_(
                Node.title.icontains(word, autoescape=True),
                NodeContent.body.icontains(word, autoescape=True),
            )
        )
    return [
        {"id": str(node_id), "title": title, "snippet": _snippet(body, words)}
        for node_id, title, body in (await session.execute(stmt)).all()
    ]


def _snippet(body: str, words: list[str], around: int = 36) -> str:
    low = body.lower()
    at = min((i for i in (low.find(w.lower()) for w in words) if i >= 0), default=0)
    start, end = max(0, at - around), at + around * 2
    text = " ".join(body[start:end].split())
    return f"{'…' if start else ''}{text}{'…' if end < len(body) else ''}"


# ---- 图片 -------------------------------------------------------------------


def _image_kind(data: bytes) -> tuple[str, str] | None:
    """Extension and mime by content; the client's file name is not trusted."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif", "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


async def add_image(session: AsyncSession, *, user_id: uuid.UUID, data: bytes) -> dict[str, Any]:
    """Store one picture in the caller's notes library.

    同一张图只存一份：文件名就是内容摘要。

    Returns:
        dict[str, Any]: ``path`` to write into the note and a ``url`` to show it.
    """
    if len(data) > MAX_IMAGE_BYTES:
        raise BadRequest(f"图片不能超过 {MAX_IMAGE_BYTES // 1024 // 1024} MB")
    kind = _image_kind(data)
    if kind is None:
        raise BadRequest("只支持 PNG、JPG、GIF、WebP 图片")
    ext, mime = kind
    space = await notes_space(session, user_id=user_id, create=True)
    assert space is not None
    # 锁住这本书，两张图同时上传时总量才数得准，同图也不会插两行。
    await session.execute(select(Space.id).where(Space.id == space.id).with_for_update())
    digest = hashlib.sha256(data).hexdigest()
    path = f"{IMAGE_DIR}/{digest[:32]}.{ext}"
    known = await session.scalar(
        select(Node.id).where(Node.space_id == space.id, Node.path == path)
    )
    if known is None:
        used = await session.scalar(
            select(func.coalesce(func.sum(Node.size), 0)).where(
                Node.space_id == space.id, Node.kind == NodeKind.ASSET
            )
        )
        if int(used or 0) + len(data) > MAX_IMAGES_TOTAL:
            raise BadRequest(
                f"笔记图片总量已到 {MAX_IMAGES_TOTAL // 1024 // 1024} MB，"
                "可以在回收站彻底删除不用的笔记来腾出空间"
            )
        session.add(
            Node(
                id=uuid.uuid4(),
                space_id=space.id,
                path=path,
                title=path.rsplit("/", 1)[-1],
                kind=NodeKind.ASSET,
                mime=mime,
                size=len(data),
                sha256=digest,
                published_status=PublishStatus.PUBLISHED,
                visible_scope=VisibleScope.ALL,
                created_by=user_id,
                updated_by=user_id,
            )
        )
        await session.flush()
    await get_storage().put(f"{space.id}/{path}", io.BytesIO(data), content_type=mime)
    return {"path": path, "url": _url(space, path, user_id)}


def _url(space: Space, path: str, user_id: uuid.UUID) -> str:
    return build_asset_url(
        slug=space.slug, path=path, resource_key=f"{space.id}/{path}", user_id=str(user_id)
    )


async def image_urls(session: AsyncSession, *, user_id: uuid.UUID, body: str) -> dict[str, str]:
    """Signed URLs for the pictures a note body refers to."""
    paths = set(_IMAGE_RE.findall(body))
    space = await notes_space(session, user_id=user_id) if paths else None
    if space is None:
        return {}
    found = await session.scalars(
        select(Node.path).where(
            Node.space_id == space.id, Node.kind == NodeKind.ASSET, Node.path.in_(paths)
        )
    )
    return {path: _url(space, path, user_id) for path in found.all()}
