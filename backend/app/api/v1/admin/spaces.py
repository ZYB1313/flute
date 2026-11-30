"""Admin library (space) listing (E2 support).

Why this exists separately from ``GET /spaces`` in :mod:`app.api.v1.content`:
that route answers "which libraries may THIS READER browse", so it enforces the
licence gate (A6) and filters by the caller's scope. An operator choosing an
import target needs the opposite answer — "which libraries exist" — and an
admin token has no licence at all, so reusing the reader route would either
fail the licence gate or silently hide libraries.

Archived spaces are returned with their flag rather than omitted. The model
contract says archived libraries "drop out of imports", so the caller must be
able to tell them apart and refuse to target one; hiding them here would leave
an operator wondering why a library they can see in the database is missing
from the picker.
"""

from __future__ import annotations

import re
import uuid as _uuid
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession, parse_uuid_param, request_ip
from app.core.errors import BadRequest, ErrorCode, NotFound
from app.models.enums import AuditAction, NodeKind, SpaceVisibility
from app.models.node import Node
from app.models.space import Space
from app.models.tag import NodeTag, Tag
from app.models.upload import UploadBatch
from app.schemas.common import ok
from app.services.audit import write_audit
from app.services.node_lifecycle import recount_space

__all__ = ["router"]

router = APIRouter(tags=["admin-spaces"])

#: Slug must be URL-safe and stable: it appears in reader routes and in every
#: highlight's book grouping. Restricted to lowercase ASCII, digits and hyphens
#: so a Chinese display name never leaks into a URL path.
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")


def _slugify(name: str) -> str:
    """Derive a URL-safe slug from a display name.

    Chinese names produce an empty ASCII slug, so the caller must supply one
    explicitly in that case -- guessing a transliteration would need a
    dependency the 2GB box does not carry, and a random slug would be unusable
    in a bookmark.

    Args:
        name: the display name.

    Returns:
        str: a lowercase hyphenated slug, possibly empty.
    """
    ascii_only = re.sub(r"[^a-zA-Z0-9]+", "-", name).strip("-").lower()
    return ascii_only[:80]


class SpaceCreateIn(BaseModel):
    """Create a NEW book (I9).

    I9 is explicit that this entry means "new space", never "overwrite an
    existing one". ``slug`` is optional only because an ASCII name can produce
    one automatically; a duplicate name OR slug is refused before anything is
    written.

    Attributes:
        name: display name; must be unique.
        slug: URL identifier; derived from the name when omitted.
        description: optional blurb.
        visibility: reader visibility, defaults to licensed.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    slug: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=1000)
    visibility: SpaceVisibility = SpaceVisibility.LICENSED


class TagCreateIn(BaseModel):
    """Add a tag by hand (I15)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)


class TagUpdateIn(BaseModel):
    """Rename a tag (I15)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)


@router.get("/spaces", summary="全部知识库列表（管理端）")
async def list_spaces(
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """List every library, newest-ordered by display order.

    Not scope-filtered: the caller is an administrator, and this is the picker
    an import targets. Includes archived libraries with ``is_archived`` set so
    the console can refuse to import into one.

    Args:
        session: request-scoped database session.
        current: authenticated admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with the space projections.
    """
    stmt = select(Space).order_by(Space.sort_order, Space.name)
    rows = (await session.execute(stmt)).scalars().all()

    items = [
        {
            "id": str(s.id),
            "slug": s.slug,
            "name": s.name,
            "description": s.description,
            "visibility": s.visibility.value,
            "node_count": s.node_count,
            "is_archived": s.is_archived,
            # I9's per-row columns. Computed live rather than read from cached
            # counters so a soft delete is reflected without a backfill job.
            **(await _space_stats(session, space_id=s.id)),
        }
        for s in rows
    ]
    return ok(items)


async def _space_stats(session: DbSession, *, space_id: _uuid.UUID) -> dict[str, Any]:
    """Compute one book's live counters for the list and detail pages (I9).

    Every term filters ``deleted_at IS NULL``: I13 removes soft-deleted documents
    from the graph and tag counts, and the console's own numbers must agree with
    what readers see -- otherwise an operator would "fix" a discrepancy that is
    actually correct.

    Args:
        session: database session.
        space_id: the book.

    Returns:
        dict[str, Any]: documents / tags / graph_nodes / size_bytes /
        last_import_at.
    """
    live_ids = select(Node.id).where(Node.space_id == space_id).where(Node.deleted_at.is_(None))

    documents, size_bytes = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(Node.size), 0))
            .select_from(Node)
            .where(Node.space_id == space_id)
            .where(Node.deleted_at.is_(None))
            .where(Node.kind != NodeKind.FOLDER)
        )
    ).one()
    tag_count = (
        await session.execute(
            select(func.count(func.distinct(NodeTag.tag_name))).where(NodeTag.node_id.in_(live_ids))
        )
    ).scalar_one()
    last_import = (
        await session.execute(
            select(func.max(UploadBatch.created_at)).where(UploadBatch.space_id == space_id)
        )
    ).scalar_one()

    return {
        "documents": int(documents),
        "tags": int(tag_count),
        "graph_nodes": int(documents),
        "size_bytes": int(size_bytes),
        "last_import_at": last_import.isoformat() if last_import else None,
    }


@router.post("/spaces", summary="新建书（重名拒绝，不覆盖）")
async def create_space(
    body: SpaceCreateIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Create a new library, refusing duplicates (I9).

    I9's forced test: uploading a book with an existing name must NOT overwrite
    the first one. Enforced here with an explicit pre-check on BOTH name and
    slug, before any row is written.

    Args:
        body: the new book's definition.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: the created book.

    Raises:
        BadRequest: name or slug already exists, or the slug is not URL-safe.
    """
    name = body.name.strip()
    slug = (body.slug or _slugify(name)).strip()
    if not slug or not _SLUG_RE.match(slug):
        raise BadRequest(
            "请填写书籍标识（小写字母、数字与连字符），中文书名需手动指定",
            code=ErrorCode.BAD_REQUEST,
        )

    clash = (
        await session.execute(
            select(Space).where((Space.name == name) | (Space.slug == slug)).limit(1)
        )
    ).scalar_one_or_none()
    if clash is not None:
        raise BadRequest(
            f"已存在同名或同标识的书籍「{clash.name}」，请改名后再建（不会覆盖已有书籍）",
            code=ErrorCode.BAD_REQUEST,
        )

    space = Space(
        name=name,
        slug=slug,
        description=body.description,
        visibility=body.visibility,
    )
    session.add(space)
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.NODE_CREATE,
        actor_user_id=current.user.id,
        target_type="space",
        target_id=str(space.id),
        ip=request_ip(request),
        detail={"name": name, "slug": slug},
    )
    payload = {
        "id": str(space.id),
        "slug": space.slug,
        "name": space.name,
        "description": space.description,
        "visibility": space.visibility.value,
        "node_count": space.node_count,
        "is_archived": space.is_archived,
    }
    await session.commit()
    return ok(payload)


@router.get("/spaces/{space_id}", summary="书籍详情")
async def space_detail(
    space_id: str, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """One book plus its live counters (I10).

    Args:
        space_id: the book UUID.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: the book and its counters.

    Raises:
        NotFound: no such book.
    """
    sid = parse_uuid_param(space_id, what="space_id")
    space = (await session.execute(select(Space).where(Space.id == sid))).scalar_one_or_none()
    if space is None:
        raise NotFound("书籍不存在", code=ErrorCode.NOT_FOUND)
    return ok(
        {
            "id": str(space.id),
            "slug": space.slug,
            "name": space.name,
            "description": space.description,
            "visibility": space.visibility.value,
            "is_archived": space.is_archived,
            **(await _space_stats(session, space_id=sid)),
        }
    )


@router.get("/spaces/{space_id}/tree", summary="管理端文件树（含已删除）")
async def space_tree(
    space_id: str, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Flat node list for the admin file tree, INCLUDING soft-deleted rows (I13).

    Returns a flat list rather than a nested tree: the client builds the tree,
    which keeps "hide deleted" a pure front-end preference (I13 says it is one)
    instead of a second server round-trip.

    Args:
        space_id: the book UUID.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``{"items": [...]}`` in path order.

    Raises:
        NotFound: no such book.
    """
    sid = parse_uuid_param(space_id, what="space_id")
    if await session.scalar(select(Space.id).where(Space.id == sid)) is None:
        raise NotFound("书籍不存在", code=ErrorCode.NOT_FOUND)

    rows = (
        await session.execute(
            select(Node).where(Node.space_id == sid).order_by(Node.path.asc())
        )
    ).scalars().all()
    return ok(
        {
            "items": [
                {
                    "id": str(n.id),
                    "parent_id": str(n.parent_id) if n.parent_id else None,
                    "path": n.path,
                    "title": n.title,
                    "kind": n.kind.value,
                    "size": n.size,
                    "published_status": n.published_status.value,
                    "deleted_at": n.deleted_at.isoformat() if n.deleted_at else None,
                    "updated_at": n.updated_at.isoformat() if n.updated_at else None,
                }
                for n in rows
            ]
        }
    )


@router.get("/spaces/{space_id}/tags", summary="该书标签列表")
async def space_tags(
    space_id: str, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Tags used by one book, with live counts (I15).

    Args:
        space_id: the book UUID.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``{"items": [{name, slug, node_count}]}``.
    """
    sid = parse_uuid_param(space_id, what="space_id")
    live_ids = select(Node.id).where(Node.space_id == sid).where(Node.deleted_at.is_(None))
    rows = (
        await session.execute(
            select(Tag.name, Tag.slug, func.count(func.distinct(NodeTag.node_id)))
            .join(NodeTag, NodeTag.tag_name == Tag.name)
            .where(NodeTag.node_id.in_(live_ids))
            .group_by(Tag.name, Tag.slug)
            .order_by(Tag.name)
        )
    ).all()
    return ok(
        {"items": [{"name": n, "slug": s, "node_count": int(c)} for n, s, c in rows]}
    )


@router.post("/spaces/{space_id}/tags", summary="手动新增标签")
async def create_tag(
    space_id: str,
    body: TagCreateIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Add a tag entry by hand and recount the book (I15).

    Args:
        space_id: the book UUID.
        body: the tag name.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: the tag plus the recomputed counters.

    Raises:
        BadRequest: the tag already exists.
    """
    sid = parse_uuid_param(space_id, what="space_id")
    name = body.name.strip().lstrip("#").lower()
    if not name:
        raise BadRequest("标签名不能为空", code=ErrorCode.BAD_REQUEST)
    if await session.get(Tag, name) is not None:
        raise BadRequest("标签已存在", code=ErrorCode.BAD_REQUEST)

    session.add(Tag(name=name, slug=name.replace("/", "--")))
    await session.flush()
    counts = await recount_space(session, space_id=sid)
    await write_audit(
        session,
        action=AuditAction.TAG_CREATE,
        actor_user_id=current.user.id,
        target_type="tag",
        target_id=name,
        ip=request_ip(request),
        detail={"space_id": str(sid)},
    )
    await session.commit()
    return ok({"name": name, **counts})


@router.patch("/spaces/{space_id}/tags/{tag_name}", summary="重命名标签")
async def rename_tag(
    space_id: str,
    tag_name: str,
    body: TagUpdateIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Rename a tag and move every usage onto the new name (I15).

    Args:
        space_id: the book UUID.
        tag_name: the current name.
        body: the new name.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: the new name plus recomputed counters.

    Raises:
        NotFound: no such tag.
        BadRequest: the target name is taken.
    """
    from sqlalchemy import update as sa_update

    sid = parse_uuid_param(space_id, what="space_id")
    old = tag_name.strip().lstrip("#").lower()
    new = body.name.strip().lstrip("#").lower()
    tag = await session.get(Tag, old)
    if tag is None:
        raise NotFound("标签不存在", code=ErrorCode.NOT_FOUND)
    if new != old and await session.get(Tag, new) is not None:
        raise BadRequest("目标标签名已存在", code=ErrorCode.BAD_REQUEST)

    if new != old:
        session.add(Tag(name=new, slug=new.replace("/", "--")))
        await session.flush()
        await session.execute(
            sa_update(NodeTag).where(NodeTag.tag_name == old).values(tag_name=new)
        )
        await session.delete(tag)
        await session.flush()

    counts = await recount_space(session, space_id=sid)
    await write_audit(
        session,
        action=AuditAction.TAG_UPDATE,
        actor_user_id=current.user.id,
        target_type="tag",
        target_id=new,
        ip=request_ip(request),
        detail={"from": old, "space_id": str(sid)},
    )
    await session.commit()
    return ok({"name": new, **counts})


@router.delete("/spaces/{space_id}", summary="删除知识库（v1.6 需求9）")
async def delete_space(
    space_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Delete a whole library (v1.6 需求9).

    硬删：nodes/画线/学习记录/上传批次等外键均 CASCADE（模型既有设计），
    parse_jobs.space_id 为 SET NULL 保留任务审计。删除前记审计（谁删了哪本书），
    失败不静默：不存在即 404 人话。

    Args:
        space_id: the book UUID.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``{"deleted": true, "slug": ..., "name": ...}``。
    """
    from sqlalchemy import delete as sa_delete

    from app.models.activation import ActivationCode
    from app.models.credit import CreditAccount  # noqa: F401  (保持导入对称)
    from app.models.highlight import Highlight
    from app.models.learning import LearningEntry
    from app.models.link import Link
    from app.models.node import Frontmatter, NodeContent, NodeVersion
    from app.models.property_index import PropertyIndex, PropertyValue
    from app.models.self_build import ParseJob
    from app.models.share import ShareLink
    from app.models.user import UserStar
    from app.models.user_activation import UserActivation
    from app.models.view import View

    sid = parse_uuid_param(space_id, what="space_id")
    space = await session.get(Space, sid)
    if space is None:
        raise NotFound("知识库不存在或已被删除", code=ErrorCode.NOT_FOUND)
    slug, name = space.slug, space.name

    # ORM 的 session.delete 默认把已加载子行的外键置空（nodes.space_id 为
    # NOT NULL 会直接违约），所以这里按依赖顺序显式 DELETE，语义与数据库
    # CASCADE 一致且可审计。node 子表先清，再清 node，最后清书级表。
    node_ids = select(Node.id).where(Node.space_id == sid)
    space_models: tuple[type[PropertyValue] | type[PropertyIndex], ...] = (
        PropertyValue,
        PropertyIndex,
    )
    for model in space_models:
        await session.execute(sa_delete(model).where(model.space_id == sid))
    node_models: tuple[
        type[NodeTag] | type[Frontmatter] | type[NodeVersion] | type[NodeContent]
        | type[Highlight] | type[UserStar],
        ...,
    ] = (
        NodeTag,
        Frontmatter,
        NodeVersion,
        NodeContent,
        Highlight,
        UserStar,
    )
    for model in node_models:
        await session.execute(sa_delete(model).where(model.node_id.in_(node_ids)))
    await session.execute(
        sa_delete(Link).where(
            Link.src_id.in_(node_ids) | Link.dst_id.in_(node_ids)
        )
    )
    await session.execute(sa_delete(ShareLink).where(ShareLink.node_id.in_(node_ids)))
    await session.execute(sa_delete(Node).where(Node.space_id == sid))
    book_models: tuple[
        type[LearningEntry] | type[UploadBatch] | type[View]
        | type[UserActivation] | type[ActivationCode],
        ...,
    ] = (
        LearningEntry,
        UploadBatch,
        View,
        UserActivation,
        ActivationCode,
    )
    for model in book_models:
        await session.execute(sa_delete(model).where(model.space_id == sid))
    # 解析任务保留审计：space_id 置空（模型即 SET NULL）。
    from sqlalchemy import update as sa_update

    await session.execute(
        sa_update(ParseJob).where(ParseJob.space_id == sid).values(space_id=None)
    )
    await session.delete(space)
    await session.flush()
    await write_audit(
        session,
        action=AuditAction.SPACE_DELETE,
        actor_user_id=current.user.id,
        target_type="space",
        target_id=str(sid),
        ip=request_ip(request),
        detail={"slug": slug, "name": name},
    )
    await session.commit()
    return ok({"deleted": True, "slug": slug, "name": name})


@router.delete("/spaces/{space_id}/tags/{tag_name}", summary="删除标签")
async def delete_tag(
    space_id: str,
    tag_name: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Remove a tag from THIS book and recount (I15).

    Only this book's ``node_tags`` rows are removed. The ``Tag`` entry itself is
    dropped only when no book uses it any more -- deleting the global entry would
    silently strip the tag from other books, which I9's isolation test forbids.

    Args:
        space_id: the book UUID.
        tag_name: the tag to remove.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: removed usage count plus recomputed counters.
    """
    from sqlalchemy import delete as sa_delete

    sid = parse_uuid_param(space_id, what="space_id")
    name = tag_name.strip().lstrip("#").lower()
    book_node_ids = select(Node.id).where(Node.space_id == sid)

    result = await session.execute(
        sa_delete(NodeTag).where(NodeTag.tag_name == name).where(NodeTag.node_id.in_(book_node_ids))
    )
    removed = int(getattr(result, "rowcount", 0) or 0)

    still_used = await session.scalar(
        select(func.count()).select_from(NodeTag).where(NodeTag.tag_name == name)
    )
    if not still_used:
        tag = await session.get(Tag, name)
        if tag is not None:
            await session.delete(tag)
    await session.flush()

    counts = await recount_space(session, space_id=sid)
    await write_audit(
        session,
        action=AuditAction.TAG_DELETE,
        actor_user_id=current.user.id,
        target_type="tag",
        target_id=name,
        ip=request_ip(request),
        detail={"space_id": str(sid), "removed": removed},
    )
    await session.commit()
    return ok({"removed": removed, **counts})
