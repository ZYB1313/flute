"""Admin view/export of user→AI inputs (1.2.1 task B, owner-ratified I20 change).

站主明确要求：管理后台能看到不同模式下用户发给 AI 的内容，并可下载为 .md。
早期 I20「后台永远看不到对话内容」已由站主本轮改约（见 MASTER_PROMPT 与
泄漏扫描测试口径更新）。本模块是**独立端点**，不混进通用后台列表——通用列表
（users/nodes/audit 等）仍然不泄漏用户私有内容，泄漏扫描测试继续守那些端点。

三个端点：
* ``GET /admin/ai-content``：分页查询（按用户/模式/时间过滤），每次访问写审计；
* ``POST /admin/ai-content/export/sign``：签发单次签名下载 URL（<a> 带不了
  Bearer 头，沿用 v1.8 读者导出的签名模式）；
* ``GET /admin/ai-content/export``：凭签名流式下载 .md（独立会话，防请求会话
  在流开始前被关）。

用户原话与 AI 回复同屏可查、可导出（v1.2.4 站主再次改约）。导出上限与
审计导出同口径（5 万行）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession
from app.core.errors import BadRequest, ErrorCode
from app.db.session import get_session_factory
from app.models.ai_message import AiUserMessage
from app.models.enums import AuditAction
from app.models.space import Space
from app.models.user import User
from app.schemas.common import ok
from app.services import signed_url_service
from app.services.audit import write_audit

__all__ = ["router"]

router = APIRouter(tags=["admin-ai-content"])

#: 导出行数上限（与审计导出同口径）。
_EXPORT_ROW_LIMIT = 50_000

_MODE_LABELS = {"chat": "AI 问答", "feynman": "费曼讲解", "quiz": "命题测验", "pbl": "微项目教练"}


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise BadRequest("时间格式不正确", code=ErrorCode.BAD_REQUEST) from exc


def _filters(
    user_id: str | None,
    mode: str | None,
    start_ts: str | None,
    end_ts: str | None,
) -> dict[str, Any]:
    """Build the shared filter dict (validated before any streaming)."""
    parsed: dict[str, Any] = {
        "start": _parse_ts(start_ts),
        "end": _parse_ts(end_ts),
        "mode": mode,
    }
    if user_id:
        try:
            parsed["user_id"] = uuid.UUID(user_id)
        except ValueError as exc:
            raise BadRequest("用户 id 不正确", code=ErrorCode.BAD_REQUEST) from exc
    if mode and mode not in _MODE_LABELS:
        raise BadRequest("模式不正确", code=ErrorCode.BAD_REQUEST)
    return parsed


def _apply_filters(stmt: Any, f: dict[str, Any]) -> Any:
    if f.get("user_id"):
        stmt = stmt.where(AiUserMessage.user_id == f["user_id"])
    if f.get("mode"):
        stmt = stmt.where(AiUserMessage.mode == f["mode"])
    if f.get("start"):
        stmt = stmt.where(AiUserMessage.created_at >= f["start"])
    if f.get("end"):
        stmt = stmt.where(AiUserMessage.created_at <= f["end"])
    return stmt


@router.get("/ai-content", summary="用户发给 AI 的内容（站主改约 I20）")
async def list_ai_content(
    session: DbSession,
    current: CurrentAdmin,
    request: Request,
    user_id: str | None = Query(default=None),
    mode: str | None = Query(default=None),
    start_ts: str | None = Query(default=None),
    end_ts: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    """Paginated user→AI inputs. Every access is audited (who looked, filters).

    Args:
        session: request-scoped session.
        current: authenticated admin.
        request: for the audit IP.
        user_id: filter by author.
        mode: chat / feynman / quiz.
        start_ts: inclusive lower bound (ISO-8601).
        end_ts: inclusive upper bound.
        page: 1-based.
        size: rows per page.

    Returns:
        dict[str, Any]: paginated rows with author email and book name.
    """
    f = _filters(user_id, mode, start_ts, end_ts)
    stmt = _apply_filters(select(AiUserMessage), f)
    total = await session.scalar(
        _apply_filters(select(func.count()).select_from(AiUserMessage), f)
    )
    rows = (
        (
            await session.execute(
                stmt.order_by(AiUserMessage.created_at.desc())
                .offset((page - 1) * size)
                .limit(size)
            )
        )
        .scalars()
        .all()
    )
    emails = await _emails(session, [r.user_id for r in rows])
    books = await _books(session, [r.space_id for r in rows if r.space_id])

    # 审计：谁在什么时候看了哪些过滤条件下的用户内容（不记内容本身）。
    await write_audit(
        session,
        action=AuditAction.AI_CONTENT_VIEW,
        actor_user_id=current.user_id,
        target_type="ai_content",
        ip=request.client.host if request.client else None,
        detail={"user_id": user_id, "mode": mode, "page": page, "size": size},
    )
    await session.commit()

    return ok(
        {
            "items": [
                {
                    "id": str(r.id),
                    "user_id": str(r.user_id),
                    "user_email": emails.get(r.user_id, ""),
                    "space_id": str(r.space_id) if r.space_id else None,
                    "book_name": books.get(r.space_id, ""),
                    "mode": r.mode,
                    "mode_label": _MODE_LABELS.get(r.mode, r.mode),
                    "chapter": r.chapter,
                    "turn_index": r.turn_index,
                    "round_id": r.round_id,
                    "content": r.content,
                    "reply_content": r.reply_content,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in rows
            ],
            "total": int(total or 0),
            "page": page,
            "size": size,
        }
    )


async def _emails(session: Any, user_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not user_ids:
        return {}
    rows = (
        await session.execute(select(User.id, User.email).where(User.id.in_(set(user_ids))))
    ).all()
    return dict(rows)


async def _books(session: Any, space_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not space_ids:
        return {}
    rows = (
        await session.execute(select(Space.id, Space.name).where(Space.id.in_(set(space_ids))))
    ).all()
    return dict(rows)


def _export_query(
    user_id: str | None, mode: str | None, start_ts: str | None, end_ts: str | None
) -> str:
    """Canonical query string the signature binds to (order fixed)."""
    params: list[tuple[str, str]] = []
    if user_id:
        params.append(("user_id", user_id))
    if mode:
        params.append(("mode", mode))
    if start_ts:
        params.append(("start_ts", start_ts))
    if end_ts:
        params.append(("end_ts", end_ts))
    return urlencode(params)


@router.post("/ai-content/export/sign", summary="签发 AI 内容导出签名 URL")
async def sign_ai_content_export(
    current: CurrentAdmin,
    user_id: str | None = Query(default=None),
    mode: str | None = Query(default=None),
    start_ts: str | None = Query(default=None),
    end_ts: str | None = Query(default=None),
) -> dict[str, Any]:
    """Issue a single-use signed URL the browser can download without headers.

    Args:
        current: authenticated admin.
        user_id: filter by author.
        mode: chat / feynman / quiz.
        start_ts: inclusive lower bound.
        end_ts: inclusive upper bound.

    Returns:
        dict[str, Any]: ``{url, expires_at}``.
    """
    _filters(user_id, mode, start_ts, end_ts)  # validate before signing
    query = _export_query(user_id, mode, start_ts, end_ts)
    url = await signed_url_service.issue_export_url(
        "/admin/ai-content/export", query, user_id=str(current.user_id)
    )
    # 用 parse_qs 取 e，避免 str.split("e=") 误匹配 mode= 里的 "e="。
    from urllib.parse import parse_qs, urlsplit

    expires = int(parse_qs(urlsplit(url).query)["e"][0])
    return ok({"url": url, "expires_at": expires})


def _query_without_signature(request: Request) -> str:
    """Rebuild the live query string minus the signature params (order kept)."""
    pairs = [
        (k, v)
        for k, v in request.query_params.multi_items()
        if k not in ("e", "u", "n", "s")
    ]
    return urlencode(pairs)


@router.get("/ai-content/export", summary="导出用户 AI 内容为 .md")
async def export_ai_content(
    request: Request,
    session: DbSession,
    authorization: Annotated[str | None, Header()] = None,
    user_id: str | None = Query(default=None),
    mode: str | None = Query(default=None),
    start_ts: str | None = Query(default=None),
    end_ts: str | None = Query(default=None),
    e: Annotated[int | None, Query()] = None,
    u: Annotated[str | None, Query(max_length=64)] = None,
    n: Annotated[str | None, Query(max_length=64)] = None,
    s: Annotated[str | None, Query(max_length=128)] = None,
) -> StreamingResponse:
    """Stream user→AI inputs as a Markdown download.

    鉴权双通道（手动，不用 Optional[CurrentAdmin]——FastAPI 无法把可选依赖
    当响应字段）：Bearer 头走 get_admin_context，或 export/sign 签发的单次
    签名 URL（校验绑定查询串 + 单次 nonce + 签发者仍是活跃管理员）。

    THE SESSION CANNOT BE THE REQUEST ONE: the generator opens its own session
    (FastAPI closes yield-dependencies before the stream body runs).

    Args:
        request: incoming request (rebuild signature-bound query).
        session: request-scoped session (for admin resolution on signature path).
        authorization: optional Bearer header.
        user_id: filter by author.
        mode: chat / feynman / quiz.
        start_ts: inclusive lower bound.
        end_ts: inclusive upper bound.
        e: signature expiry.
        u: issuing admin id.
        n: single-use nonce.
        s: HMAC signature.

    Returns:
        StreamingResponse: ``text/markdown`` attachment.
    """
    from app.api.deps import get_admin_context
    from app.core.errors import Unauthorized

    f = _filters(user_id, mode, start_ts, end_ts)
    via_signature = e is not None and u is not None and n is not None and s is not None
    if authorization:
        ctx = await get_admin_context(session, authorization)
        actor_id = ctx.user_id
    elif via_signature:
        await signed_url_service.verify_export_url(
            "/admin/ai-content/export",
            _query_without_signature(request),
            expires=int(e),
            user_id=str(u),
            nonce=str(n),
            signature=str(s),
        )
        # 签发者必须仍是活跃管理员（吊销即时生效）。
        signer = await session.get(User, uuid.UUID(str(u)))
        if signer is None or signer.role.value != "admin" or signer.status.value != "active":
            raise Unauthorized("下载链接无效", code=ErrorCode.UNAUTHENTICATED)
        actor_id = signer.id
    else:
        raise Unauthorized("请先登录", code=ErrorCode.UNAUTHENTICATED)

    # 审计在开流前写（独立持久，失败请求也留痕）。
    from app.services.audit import write_audit_durable

    factory = get_session_factory()
    async with factory() as audit_session:
        await write_audit_durable(
            audit_session,
            action=AuditAction.AI_CONTENT_EXPORT,
            actor_user_id=actor_id,
            target_type="ai_content",
            ip=request.client.host if request.client else None,
            detail={"user_id": user_id, "mode": mode, "via_signature": via_signature},
        )

    async def _body() -> AsyncIterator[str]:
        yield "# 用户 AI 内容导出（提问与 AI 回复）\n\n"
        yield f"> 过滤：用户={user_id or '全部'} 模式={mode or '全部'}"
        yield f" 起={start_ts or '不限'} 止={end_ts or '不限'}\n\n"
        async with factory() as stream_session:
            stmt = _apply_filters(select(AiUserMessage), f).order_by(
                AiUserMessage.created_at.asc()
            )
            emails: dict[uuid.UUID, str] = {}
            books: dict[uuid.UUID, str] = {}
            count = 0
            result = await stream_session.stream(stmt.limit(_EXPORT_ROW_LIMIT + 1))
            async for row in result.scalars():
                if count >= _EXPORT_ROW_LIMIT:
                    yield f"\n\n> ⚠️ 已达导出上限 {_EXPORT_ROW_LIMIT} 条，其余未导出。\n"
                    break
                if row.user_id not in emails:
                    emails.update(await _emails(stream_session, [row.user_id]))
                if row.space_id and row.space_id not in books:
                    books.update(await _books(stream_session, [row.space_id]))
                count += 1
                ts = row.created_at.isoformat() if row.created_at else ""
                who = emails.get(row.user_id, str(row.user_id))
                book = books.get(row.space_id, "") if row.space_id else ""
                yield f"## {count}. [{_MODE_LABELS.get(row.mode, row.mode)}] {who}\n\n"
                meta = f"- 时间：{ts}"
                if book:
                    meta += f"\n- 书籍：{book}"
                if row.chapter:
                    meta += f"\n- 章节：{row.chapter}"
                if row.mode == "feynman" and row.turn_index:
                    meta += f"\n- 轮次：第 {row.turn_index} 题"
                yield meta + "\n\n"
                yield "**用户：**\n\n" + row.content + "\n\n"
                if row.reply_content:
                    yield "**AI：**\n\n" + row.reply_content + "\n\n"
                yield "---\n\n"

    return StreamingResponse(
        _body(),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="ai_content_export.md"',
            "X-Accel-Buffering": "no",
            "Cache-Control": "no-store",
        },
    )
