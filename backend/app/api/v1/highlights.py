"""画线与批注接口（I1–I6）.

路由分两类，边界是**有没有 slug**：

* ``/highlights/spaces/{slug}/...`` —— 按书操作。``space_id`` 由
  :func:`resolve_space_from_slug` 从路径 slug 服务端解析（H1），
  请求体夹带 ``space_id`` 直接 400。
* ``/highlights/{id}``、``/highlights``、``/highlights/export`` —— 按行或跨书。
  归属由 :func:`require_owned_resource` 与 :class:`UserScopedRepository` 保证（H2 / I6），
  越权 403 而不是空列表。

导出为什么用 GET 而不是 POST
---------------------------
它要能被浏览器直接当附件下载（``<a download>`` 或 window.open），POST 做不到。
勾选导出的 id 列表走查询参数，长度受 :data:`MAX_EXPORT_IDS` 限制——超了应当
改用「按筛选条件导出」，而不是把几万个 UUID 塞进 URL。
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CurrentUser, get_user_context
from app.api.isolation import ResolvedSpace
from app.api.v1.ai import resolve_space_from_slug
from app.core.deps import DbSession
from app.core.errors import BadRequest, ErrorCode, NotFound, Unauthorized
from app.schemas.common import ok
from app.services import signed_url_service
from app.services.auth import _ENTITLEMENT_LOAD
from app.services.highlight_service import (
    MAX_BULK_DELETE,
    MAX_RESOLVE_BATCH,
    _serialise,
    annotation_counts,
    apply_resolution,
    create_highlight,
    delete_highlights,
    export_highlights_txt,
    list_highlights,
    update_highlight,
)
from app.services.notes_service import forbid_notes_export

__all__ = ["router"]

router = APIRouter(prefix="/highlights", tags=["highlights"])

ResolvedSpaceDep = Annotated[ResolvedSpace, Depends(resolve_space_from_slug)]

#: 勾选导出时 URL 里最多带多少个 id。再多就该用筛选条件导出。
MAX_EXPORT_IDS = 500


class HighlightCreateIn(BaseModel):
    """建一条画线（I1 高亮 / 加批注，I5 整段收藏）.

    没有 ``space_id`` 也没有 ``node_id``：前者来自路径 slug（H1），
    后者来自路径参数。``chapter_path`` 同样不在契约里——它由服务端固化（I2）。

    Attributes:
        anchor_text: 归一化锚点文本。
        context_before: 前上下文，服务端截断到 50 字。
        context_after: 后上下文，同上。
        highlighted_text: 原样选中文本，导出与展示用。
        annotation: 批注，可空（整段收藏时为空）。
    """

    model_config = ConfigDict(extra="forbid")

    anchor_text: str = Field(min_length=1, max_length=20_000)
    context_before: str = Field(default="", max_length=2_000)
    context_after: str = Field(default="", max_length=2_000)
    highlighted_text: str = Field(min_length=1, max_length=20_000)
    annotation: str | None = Field(default=None, max_length=10_000)
    #: v1.6 需求6：荧光笔颜色，默认黄色（与历史观感一致）。
    color: Literal["yellow", "green", "blue", "pink", "orange", "purple"] = "yellow"


class HighlightPatchIn(BaseModel):
    """改批注。只允许改这一个字段（锚点不可改，见服务层说明）."""

    model_config = ConfigDict(extra="forbid")

    annotation: str | None = Field(default=None, max_length=10_000)


class ResolutionItem(BaseModel):
    """一条回找结果上报."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    status: Literal["active", "mismatch"]


class ResolutionIn(BaseModel):
    """批量上报回找结果（I2）."""

    model_config = ConfigDict(extra="forbid")

    results: list[ResolutionItem] = Field(min_length=1, max_length=MAX_RESOLVE_BATCH)


class BulkDeleteIn(BaseModel):
    """批量删除勾选的画线（I4）."""

    model_config = ConfigDict(extra="forbid")

    ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_BULK_DELETE)


@router.post("/spaces/{slug}/nodes/{node_id}")
async def create(
    current: CurrentUser,
    body: HighlightCreateIn,
    session: DbSession,
    space: ResolvedSpaceDep,
    slug: str,
    node_id: uuid.UUID,
) -> dict[str, Any]:
    """新建一条画线并返回落库结果（I1 乐观更新的确认端）.

    Args:
        current: 已登录读者。
        body: 锚点四要素与批注。
        session: 请求作用域会话。
        space: H1 解析出的书。
        slug: 路径里的书标识，原样回显给前端做两级分组。
        node_id: 锚点所属文档。

    Returns:
        dict[str, Any]: 落库后的完整条目，前端用它把乐观项换成真实 id。
    """
    row = await create_highlight(
        session,
        user_id=current.user.id,
        space_id=space.space_id,
        node_id=node_id,
        anchor_text=body.anchor_text,
        context_before=body.context_before,
        context_after=body.context_after,
        highlighted_text=body.highlighted_text,
        annotation=body.annotation,
        color=body.color,
    )
    # 序列化必须在 commit **之前**：请求作用域会话提交后实例会过期，
    # 再读属性会触发一次同步懒加载，在 async 上下文里直接 MissingGreenlet。
    payload = _serialise(row, slug, space.name)
    await session.commit()
    return ok(payload)


@router.get("")
async def list_all(
    current: CurrentUser,
    session: DbSession,
    book: str | None = None,
    q: str | None = None,
    status: Literal["active", "mismatch"] | None = None,
    limit: int = Query(default=500, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """画线栏列表（I4）：跨书或按书，带关键词与状态筛选.

    ``book`` 是**slug**，服务端把它解析成 space_id 再过滤——不接受前端直接传
    space_id，那会绕过 H1 的可见性校验。解析不到就返回空列表（这本书对该用户
    不可见，等同于没有画线），而不是 403：列表是聚合视图，不是按 id 取行。

    Args:
        current: 已登录读者。
        session: 请求作用域会话。
        book: 按书筛选的 slug。
        q: 关键词，同时匹配语句与批注。
        status: 按状态筛选。
        limit: 单页条数。
        offset: 偏移。

    Returns:
        dict[str, Any]: ``{"items": [...], "total": N}``。
    """
    space_id = await _resolve_book_slug(session, current, book)
    if book and space_id is None:
        return ok({"items": [], "total": 0})
    data = await list_highlights(
        session,
        user_id=current.user.id,
        space_id=space_id,
        keyword=q,
        status=status,
        limit=limit,
        offset=offset,
    )
    return ok(data)


async def _resolve_book_slug(
    session: DbSession, current: CurrentUser, slug: str | None
) -> uuid.UUID | None:
    """把书 slug 解析成当前用户可见的 space_id.

    走与 H1 相同的可见性来源（``list_visible_spaces``），不自己拼查询——
    自己拼就会漏掉许可证与可见性两道闸。

    Args:
        session: 数据库会话。
        current: 已登录读者。
        slug: 书的 slug；None 表示不限书。

    Returns:
        uuid.UUID | None: 可见则返回 id，否则 None。
    """
    if not slug:
        return None
    from app.services.content import list_visible_spaces
    from app.services.scope import scope_from_context

    scope = scope_from_context(current)
    visible = await list_visible_spaces(session, scope)
    match = next((s for s in visible if s.slug == slug), None)
    return match.id if match is not None else None


@router.get("/spaces/{slug}/annotation-counts")
async def counts(
    current: CurrentUser,
    session: DbSession,
    space: ResolvedSpaceDep,
) -> dict[str, Any]:
    """按文档统计带批注的条数（I1 红点旁的条数徽标）.

    Args:
        current: 已登录读者。
        session: 请求作用域会话。
        space: H1 解析出的书。

    Returns:
        dict[str, Any]: ``{node_id: 条数}``。
    """
    return ok(
        await annotation_counts(session, user_id=current.user.id, space_id=space.space_id)
    )


@router.patch("/{highlight_id}")
async def patch(
    current: CurrentUser,
    body: HighlightPatchIn,
    session: DbSession,
    highlight_id: uuid.UUID,
) -> dict[str, Any]:
    """改一条画线的批注（I1）。越权 403.

    Args:
        current: 已登录读者。
        body: 新批注。
        session: 请求作用域会话。
        highlight_id: 目标行。

    Returns:
        dict[str, Any]: ``{"id": ..., "annotation": ...}``。
    """
    row = await update_highlight(
        session,
        user_id=current.user.id,
        row_id=highlight_id,
        annotation=body.annotation,
    )
    await session.commit()
    return ok({"id": str(row.id), "annotation": row.annotation})


@router.delete("/{highlight_id}")
async def remove(
    current: CurrentUser,
    session: DbSession,
    highlight_id: uuid.UUID,
) -> dict[str, Any]:
    """删一条画线。越权 403.

    Args:
        current: 已登录读者。
        session: 请求作用域会话。
        highlight_id: 目标行。

    Returns:
        dict[str, Any]: ``{"removed": 1}``。
    """
    removed = await delete_highlights(
        session, user_id=current.user.id, row_ids=[highlight_id]
    )
    await session.commit()
    return ok({"removed": removed})


@router.post("/bulk-delete")
async def bulk_delete(
    current: CurrentUser,
    body: BulkDeleteIn,
    session: DbSession,
) -> dict[str, Any]:
    """批量删除勾选的画线（I4）。混入他人 id 则整批 403.

    Args:
        current: 已登录读者。
        body: 勾选的 id 列表。
        session: 请求作用域会话。

    Returns:
        dict[str, Any]: ``{"removed": N}``。
    """
    removed = await delete_highlights(session, user_id=current.user.id, row_ids=body.ids)
    await session.commit()
    return ok({"removed": removed})


@router.post("/resolve")
async def resolve(
    current: CurrentUser,
    body: ResolutionIn,
    session: DbSession,
) -> dict[str, Any]:
    """接收前端回找结果并翻转 status（I2）.

    前端持有渲染后的真实 DOM，是唯一能准确判定锚点是否仍在原位的一侧。
    本端点只改 status，不动任何正文数据。

    Args:
        current: 已登录读者。
        body: 一批 ``{id, status}``。
        session: 请求作用域会话。

    Returns:
        dict[str, Any]: ``{"changed": N}``。
    """
    changed = await apply_resolution(
        session,
        user_id=current.user.id,
        results=[item.model_dump() for item in body.results],
    )
    await session.commit()
    return ok({"changed": changed})


async def _export_principal(
    session: DbSession,
    authorization: str | None,
    *,
    route: str,
    query: str,
    e: int | None,
    u: str | None,
    n: str | None,
    s: str | None,
) -> Any:
    """Resolve the caller for a browser-downloadable export (v1.8).

    ``<a download>`` cannot send an Authorization header, so a Bearer-only
    endpoint answers 401 and the browser reports "needs authorization". Two
    ways to authorise, mirroring the in-book picture endpoint:

    * **Bearer header** — the ordinary session path (API clients, tests).
    * **Single-use signed URL** — ``e/u/n/s`` issued by ``/export/sign`` and
      bound to the exact query string; the nonce is consumed on download.

    Args:
        session: request-scoped database session.
        authorization: optional ``Authorization: Bearer`` header.
        route: export path without query, for signature binding.
        query: the received query string without signature parameters.
        e: signature expiry timestamp.
        u: id of the user the URL was issued to.
        n: single-use nonce.
        s: HMAC signature.

    Returns:
        Any: an :class:`AuthContext` (Bearer) or a minimal stand-in carrying
        the loaded user (signature path), both readable by ``scope`` helpers.

    Raises:
        Unauthorized: neither a valid Bearer token nor a valid signature.
    """
    if authorization:
        return await get_user_context(session, authorization)
    if e is not None and u and n and s:
        await signed_url_service.verify_export_url(
            route, query, expires=e, user_id=u, nonce=n, signature=s
        )
        from app.models.user import User

        try:
            uid = uuid.UUID(u)
        except (ValueError, TypeError):
            raise Unauthorized("下载链接无效", code=ErrorCode.UNAUTHENTICATED) from None
        user = await session.get(User, uid, options=[_ENTITLEMENT_LOAD])
        if user is None or user.status.value != "active":
            raise Unauthorized("下载链接无效", code=ErrorCode.UNAUTHENTICATED)

        class _Ctx:
            pass

        ctx = _Ctx()
        ctx.user = user  # type: ignore[attr-defined]
        return ctx
    raise Unauthorized("请先登录", code=ErrorCode.UNAUTHENTICATED)


def _query_without_signature(request: Request) -> str:
    """Rebuild the urlencoded query string minus the four signature params."""
    return "&".join(
        f"{key}={value}"
        for key, value in request.query_params.multi_items()
        if key not in ("e", "u", "n", "s")
    )


class ExportSignIn(BaseModel):
    """签发导出签名 URL 的请求体（筛选条件与勾选 id）."""

    model_config = ConfigDict(extra="forbid")

    book: str | None = Field(default=None, max_length=200)
    q: str | None = Field(default=None, max_length=500)
    ids: list[str] | None = Field(default=None, max_length=MAX_EXPORT_IDS)


@router.post("/export/sign", summary="签发画线导出签名 URL")
async def sign_export(
    current: CurrentUser,
    body: ExportSignIn,
) -> dict[str, Any]:
    """Issue a short-lived signed URL the browser can download without headers.

    Args:
        current: 已登录读者。
        body: 筛选条件与勾选 id（与 GET /export 同口径）。

    Returns:
        dict[str, Any]: ``ok`` 封装的 ``{url, expires_at}``。
    """
    from urllib.parse import urlencode

    forbid_notes_export(current.user_id, body.book)
    query_params: list[tuple[str, str]] = []
    if body.book:
        query_params.append(("book", body.book))
    if body.q:
        query_params.append(("q", body.q))
    if body.ids:
        query_params.append(("ids", ",".join(body.ids)))
    query = urlencode(query_params)
    url = await signed_url_service.issue_export_url(
        "/highlights/export", query, user_id=str(current.user_id)
    )
    return ok({"url": url, "expires_at": int(url.split("e=")[1].split("&")[0])})


@router.get("/export")
async def export(
    request: Request,
    session: DbSession,
    book: str | None = None,
    q: str | None = None,
    ids: str | None = None,
    authorization: Annotated[str | None, Header()] = None,
    e: Annotated[int | None, Query()] = None,
    u: Annotated[str | None, Query(max_length=64)] = None,
    n: Annotated[str | None, Query(max_length=64)] = None,
    s: Annotated[str | None, Query(max_length=128)] = None,
) -> StreamingResponse:
    """流式导出画线 txt（I4 / J1）.

    四要素：时间 / 章节 / 语句 / 批注，条间空一行。服务端游标逐行取，
    峰值内存与条数无关；不落临时文件。

    鉴权双通道（v1.8）：Bearer 头，或 ``/export/sign`` 签发的单次签名 URL
    （浏览器 ``<a download>`` 无法带头，签名即传输层授权）。

    Args:
        request: 入站请求（用于重建签名绑定的查询串）。
        session: 请求作用域会话。
        book: 按书筛选的 slug。
        q: 关键词。
        ids: 逗号分隔的勾选 id；给了就只导出这些。
        authorization: 可选 Bearer 头。
        e: 签名过期时间戳。
        u: 签发用户 id。
        n: 单次 nonce。
        s: HMAC 签名。

    Returns:
        StreamingResponse: ``text/plain`` 附件流。

    Raises:
        BadRequest: ids 数量超上限（改用筛选导出，而不是把几万个 UUID 塞进 URL）。
        NotFound: 指定了书但对该用户不可见。
        Unauthorized: 无头且无有效签名。
    """
    principal = await _export_principal(
        session,
        authorization,
        route="/highlights/export",
        query=_query_without_signature(request),
        e=e,
        u=u,
        n=n,
        s=s,
    )
    forbid_notes_export(principal.user.id, book)
    space_id = await _resolve_book_slug(session, principal, book)
    if book and space_id is None:
        raise NotFound("知识库不存在或无权访问", code=ErrorCode.SPACE_FORBIDDEN)

    row_ids: list[uuid.UUID] | None = None
    if ids:
        parts = [part.strip() for part in ids.split(",") if part.strip()]
        if len(parts) > MAX_EXPORT_IDS:
            raise BadRequest(
                f"一次最多导出 {MAX_EXPORT_IDS} 条勾选项，请改用筛选条件导出",
                code=ErrorCode.BAD_REQUEST,
            )
        try:
            row_ids = [uuid.UUID(part) for part in parts]
        except ValueError as exc:
            raise BadRequest("勾选列表格式不正确", code=ErrorCode.BAD_REQUEST) from exc

    return StreamingResponse(
        export_highlights_txt(
            session,
            user_id=principal.user.id,
            space_id=space_id,
            keyword=q,
            row_ids=row_ids,
        ),
        media_type="text/plain; charset=utf-8",
        headers={
            # ASCII 文件名：中文显示名需要 RFC 5987 编码，写错会让部分浏览器
            # 存成乱码名。与 learning.py 的既有做法保持一致。
            "Content-Disposition": 'attachment; filename="highlights.txt"',
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
        },
    )
