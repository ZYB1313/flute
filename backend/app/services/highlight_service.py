"""画线与批注的读写、状态翻转与流式导出（I1–I6）.

三条纪律在这里落地
------------------
* **C3 / H2 双键**：所有读写走 :class:`UserScopedRepository`，``user_id`` 在构造时
  钉死，任何调用都无法按请求覆盖。按 id 直接取行时另走
  :func:`app.api.isolation.require_owned_resource`，越权 403 而不是空结果。
* **I2 固化**：``chapter_path`` 在**创建时**从 ``node.path`` 推导并写死，之后
  永不重算。客户端传来的 chapter_path 一律忽略——否则用户可以伪造章节，
  而「原文已变动」的判定依赖这个值与当前路径的比对。
* **J1 流式**：导出用**服务端游标**逐行取（``stream`` + ``yield_per``），
  绝不 ``.all()``。两万条导出的进程峰值 RSS 增量由
  ``test_export_peak_rss_stays_flat_over_many_rows`` 实测把关。

为什么状态翻转由前端上报、而不是服务端算
--------------------------------------
锚点的权威文本是**渲染后的 DOM 纯文本**：公式经 KaTeX 渲染成可视字符，
服务端没有 KaTeX，只能做 Markdown 近似投影。两者在含公式的段落上必然不同。
所以分工是：

* 前端持有真实渲染结果，负责判定，并把结果通过 ``/highlights/resolve`` 上报；
* 服务端的重定位（:func:`relocate_node_highlights`）**只做保守恢复**：
  能把 mismatch 找回 active 就恢复，找不到**绝不**把 active 打成 mismatch。

反过来做（服务端说了算）会让含公式的整章画线在每次导入后集体假标灰。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import HighlightStatus
from app.models.highlight import Highlight
from app.models.node import Node, NodeContent
from app.models.space import Space
from app.services.anchor_service import (
    CONTEXT_CHARS,
    markdown_plain_text,
    normalize_anchor,
    resolve_anchor,
)
from app.services.isolation import UserScopedRepository

__all__ = [
    "annotation_counts",
    "apply_resolution",
    "create_highlight",
    "delete_highlights",
    "export_highlights_txt",
    "list_highlights",
    "relocate_node_highlights",
    "update_highlight",
]

#: 单次上报的状态条数上限。前端一篇文档的画线量远小于它；设上限是为了让
#: 一次请求的耗时有界——没有上限的话，一个恶意请求可以塞进十万条把
#: uvicorn 单 worker 堵死（J 组的单 worker 约束）。
MAX_RESOLVE_BATCH = 500

#: 单次批量删除的条数上限，理由同上。
MAX_BULK_DELETE = 500

#: 导出时每批从数据库取的行数。服务端游标按这个粒度向 PG 要数据，
#: 峰值内存与总条数无关，只与这个值成正比。
EXPORT_CHUNK = 200


def chapter_path_from_node_path(path: str) -> str:
    """把节点路径转成章节路径：去掉扩展名，其余原样保留.

    与前端面包屑同口径（``DocView.vue`` 的 ``breadcrumb``），这样画线栏显示的
    章节与读者在文档页看到的面包屑一致。

    Args:
        path: 节点在书内的相对路径，如 ``第一章/导数.md``。

    Returns:
        str: ``第一章/导数``。空路径返回空串。
    """
    if not path:
        return ""
    segments = path.split("/")
    if segments:
        head, dot, tail = segments[-1].rpartition(".")
        if dot and head and "/" not in tail and "\\" not in tail:
            segments[-1] = head
    return "/".join(segment for segment in segments if segment)


async def create_highlight(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
    node_id: uuid.UUID,
    anchor_text: str,
    highlighted_text: str,
    context_before: str = "",
    context_after: str = "",
    annotation: str | None = None,
    chapter_path: str | None = None,
    color: str = "yellow",
) -> Highlight:
    """建一条画线（I1 的落库端，I5 的收藏也走这里）.

    ``chapter_path`` 参数**被刻意忽略**：它只为兼容调用方的关键字而存在，
    实际值一律从 ``node.path`` 现取一次并固化。留这个参数而不是删掉，是为了
    让「客户端传了会怎样」有明确的测试覆盖（见
    ``test_client_supplied_chapter_path_is_ignored``），而不是悄悄被 Pydantic 丢弃。

    Args:
        session: 数据库会话；提交边界由调用方掌握。
        user_id: 归属用户（来自登录态，不来自请求体）。
        space_id: 归属书（来自路径 slug 的服务端解析）。
        node_id: 锚点所属文档。
        anchor_text: 归一化锚点文本。
        highlighted_text: 原样选中文本，导出用。
        context_before: 前上下文，超过 50 字截断。
        context_after: 后上下文，超过 50 字截断。
        annotation: 批注，可空（I5 的整段收藏就是空）。
        color: v1.6 需求6 荧光笔颜色（yellow/green/blue/pink/orange/purple）。
        chapter_path: 忽略，见上。

    Returns:
        Highlight: 已 flush 的行（含服务端生成的 id 与 created_at）。

    Raises:
        NotFound: 文档不存在或不属于该书——跨书画线在结构上就建不出来。
    """
    from app.core.errors import ErrorCode, NotFound

    node_path = await session.scalar(
        select(Node.path).where(Node.id == node_id).where(Node.space_id == space_id)
    )
    if node_path is None:
        raise NotFound("文档不存在或不属于本书", code=ErrorCode.NOT_FOUND)

    repo = UserScopedRepository(session, Highlight, user_id=user_id)
    row_id = await repo.insert(
        space_id=space_id,
        node_id=node_id,
        chapter_path=chapter_path_from_node_path(str(node_path)),
        anchor_text=normalize_anchor(anchor_text),
        context_before=normalize_anchor(context_before)[:CONTEXT_CHARS],
        context_after=normalize_anchor(context_after)[:CONTEXT_CHARS],
        highlighted_text=highlighted_text,
        annotation=annotation or None,
        color=color,
        status=HighlightStatus.ACTIVE,
    )
    row = await session.get(Highlight, row_id)
    assert row is not None  # 刚 flush 出来的行，取不到只可能是会话被外部清掉
    return row


async def update_highlight(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    row_id: uuid.UUID,
    annotation: str | None,
) -> Highlight:
    """改一条画线的批注（I1）.

    只允许改批注。锚点四要素不可改：改了等于伪造一条新画线，而它的
    ``chapter_path`` 仍是旧的，会得到一条自相矛盾的记录。要换位置就删了重画。

    Args:
        session: 数据库会话。
        user_id: 登录用户。
        row_id: 目标行。
        annotation: 新批注；空串按「清空批注」处理（存 NULL）。

    Returns:
        Highlight: 更新后的行。

    Raises:
        Forbidden: 行不属于该用户或不存在（403，H2 / I6）。
    """
    from app.api.isolation import require_owned_resource

    row = await require_owned_resource(session, Highlight, user_id, row_id)
    row.annotation = annotation or None
    await session.flush()
    return row


async def delete_highlights(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    row_ids: Sequence[uuid.UUID],
) -> int:
    """批量删除自己的画线（I4 的批量勾选）.

    **整批校验后再删**：混入一条别人的 id 就整批 403，一条都不删。
    部分执行会让用户以为「删掉了」，而实际上别人的行还在、自己的行少了几条，
    是最难排查的一类不一致。

    Args:
        session: 数据库会话。
        user_id: 登录用户。
        row_ids: 勾选的行 id。

    Returns:
        int: 实际删除行数；空列表返回 0。

    Raises:
        Forbidden: 任一 id 不属于该用户或不存在（403，整批拒绝）。
    """
    from app.api.isolation import require_owned_resource

    if not row_ids:
        return 0
    for row_id in row_ids:
        await require_owned_resource(session, Highlight, user_id, row_id)

    repo = UserScopedRepository(session, Highlight, user_id=user_id)
    from sqlalchemy import delete

    result = await session.execute(
        delete(Highlight).where(Highlight.user_id == user_id).where(Highlight.id.in_(row_ids))
    )
    await session.flush()
    del repo  # 归属校验已在上面逐条做过；这里显式再带一次 user_id 条件作为纵深防御
    return int(getattr(result, "rowcount", 0) or 0)


async def apply_resolution(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    results: Sequence[dict[str, Any]],
) -> int:
    """按前端上报的回找结果翻转 status（I2）.

    **只改 status 一列**。锚点、批注、章节全部原样保留——mismatch 是诚实态，
    不是删除理由。前端拿它标灰显示「原文已变动」，用户仍能看到自己写过什么。

    Args:
        session: 数据库会话。
        user_id: 登录用户。
        results: ``[{"id": ..., "status": "active"|"mismatch"}, ...]``。

    Returns:
        int: 实际发生变化的行数（状态本来就一致的不计入）。

    Raises:
        Forbidden: 任一条不属于该用户（403，整批拒绝，不做部分更新）。
    """
    from app.api.isolation import require_owned_resource

    changed = 0
    for item in results:
        row_id = uuid.UUID(str(item["id"]))
        row = await require_owned_resource(session, Highlight, user_id, row_id)
        target = (
            HighlightStatus.ACTIVE
            if item["status"] == HighlightStatus.ACTIVE.value
            else HighlightStatus.MISMATCH
        )
        if row.status is not target:
            row.status = target
            changed += 1
    await session.flush()
    return changed


async def relocate_node_highlights(
    session: AsyncSession,
    *,
    node_id: uuid.UUID,
) -> dict[str, int]:
    """文档重新解析后，保守恢复该文档上的画线（I2 末句 / I14）.

    **只升不降**：能把 mismatch 找回 active 就恢复，找不到一律保持原状。
    理由见模块 docstring——服务端投影与前端渲染在公式上口径不同，
    据此降级会造成大片假标灰。

    这里**不按 user_id 过滤**，因为它由导入管道调用、要处理该文档上所有用户的
    画线。它不暴露为任何 HTTP 端点，调用方只有解析管道；用户态的读写全部走
    上面那些带双键的函数。逐行更新时仍显式带上 ``user_id`` 条件，避免一条
    UPDATE 波及别的文档。

    Args:
        session: 数据库会话。
        node_id: 刚重新解析完的文档。

    Returns:
        dict[str, int]: ``{"restored": N, "demoted": 0, "scanned": M}``。
        ``demoted`` 恒为 0，保留这个键是为了让「本函数不降级」这件事在返回值
        里就是可见的契约，而不是只写在注释里。
    """
    body = await session.scalar(select(NodeContent.body).where(NodeContent.node_id == node_id))
    haystack = normalize_anchor(markdown_plain_text(body or ""))

    rows = (
        await session.scalars(
            select(Highlight).where(Highlight.node_id == node_id).where(
                Highlight.status == HighlightStatus.MISMATCH
            )
        )
    ).all()

    restored = 0
    for row in rows:
        hit = resolve_anchor(
            anchor_text=row.anchor_text,
            haystack=haystack,
            context_before=row.context_before,
            context_after=row.context_after,
        )
        if hit.status == HighlightStatus.ACTIVE.value:
            await session.execute(
                update(Highlight)
                .where(Highlight.id == row.id)
                .where(Highlight.user_id == row.user_id)
                .values(status=HighlightStatus.ACTIVE)
            )
            restored += 1
    await session.flush()
    return {"restored": restored, "demoted": 0, "scanned": len(rows)}


async def list_highlights(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID | None = None,
    keyword: str | None = None,
    status: str | None = None,
    limit: int = 500,
    offset: int = 0,
) -> dict[str, Any]:
    """画线栏的数据源（I4）.

    返回**扁平列表 + 总数**，两级分组（书 → 章节）由前端按 ``book_slug`` 与
    ``chapter_path`` 归并。服务端不返回嵌套结构：嵌套会让「按关键词过滤后
    某个章节还剩几条」这类信息散落在树里，前端每次筛选都要重走一遍树。

    Args:
        session: 数据库会话。
        user_id: 登录用户（双键第一半）。
        space_id: 按书筛选；None 表示全部可见书。
        keyword: 关键词，同时匹配语句与批注。
        status: 按状态筛选。
        limit: 单页条数上限。
        offset: 偏移。

    Returns:
        dict[str, Any]: ``{"items": [...], "total": N}``。
    """
    from app.models.space import Space

    repo = UserScopedRepository(session, Highlight, user_id=user_id)

    stmt = select(Highlight, Space.slug, Space.name).join(
        Space, Space.id == Highlight.space_id
    )
    if space_id is not None:
        stmt = stmt.where(Highlight.space_id == space_id)
    if keyword:
        pattern = f"%{keyword}%"
        stmt = stmt.where(
            Highlight.highlighted_text.ilike(pattern) | Highlight.annotation.ilike(pattern)
        )
    if status:
        stmt = stmt.where(Highlight.status == status)

    scoped = repo.scope_select(stmt)
    total = int(
        (
            await session.execute(
                select(func.count()).select_from(scoped.subquery())
            )
        ).scalar_one()
    )
    rows = (
        await session.execute(
            scoped.order_by(Highlight.created_at.desc()).limit(limit).offset(offset)
        )
    ).all()

    return {
        "items": [_serialise(row, slug, name) for row, slug, name in rows],
        "total": total,
    }


def _serialise(row: Highlight, slug: str, name: str) -> dict[str, Any]:
    """把一行画线转成前端契约.

    Args:
        row: 画线行。
        slug: 所属书的 slug。
        name: 所属书的显示名。

    Returns:
        dict[str, Any]: 前端 ``HighlightItem`` 对应的字典。
    """
    return {
        "id": str(row.id),
        "node_id": str(row.node_id),
        "space_id": str(row.space_id),
        "book_slug": slug,
        "book_name": name,
        "chapter_path": row.chapter_path,
        "anchor_text": row.anchor_text,
        "context_before": row.context_before,
        "context_after": row.context_after,
        "highlighted_text": row.highlighted_text,
        "annotation": row.annotation,
        "color": row.color,
        "status": row.status.value if row.status is not None else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def annotation_counts(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
) -> dict[str, int]:
    """按文档统计**带批注**的画线条数（I1 的红点条数徽标）.

    只数有批注的：I5 的整段收藏 annotation 为空，它该出现高亮但不该出现
    「N 条批注」的徽标——把收藏也算进去会让徽标数字与悬浮预览的内容对不上。

    用一条 GROUP BY 而不是逐文档查询：一篇书有几百个文档，逐个查会把
    单 worker 的一次请求变成几百次往返。

    Args:
        session: 数据库会话。
        user_id: 登录用户。
        space_id: 书。

    Returns:
        dict[str, int]: ``{node_id: 条数}``，没有批注的文档不出现在字典里。
    """
    repo = UserScopedRepository(session, Highlight, user_id=user_id)
    stmt = repo.scope_select(
        select(Highlight.node_id, func.count())
        .where(Highlight.space_id == space_id)
        .where(Highlight.annotation.is_not(None))
        .where(Highlight.annotation != "")
        .group_by(Highlight.node_id)
    )
    return {str(node_id): int(count) for node_id, count in (await session.execute(stmt)).all()}


def _format_timestamp(value: datetime | None) -> str:
    """导出用的时间串（I4 四要素之一）.

    Args:
        value: 落库时刻，可空。

    Returns:
        str: ``YYYY-MM-DD HH:MM:SS``；空值返回空串而不是 "None"。
    """
    return value.strftime("%Y-%m-%d %H:%M:%S") if value else ""


async def export_highlights_txt(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    space_id: uuid.UUID | None = None,
    keyword: str | None = None,
    row_ids: Sequence[uuid.UUID] | None = None,
) -> AsyncIterator[str]:
    """流式拼接画线 txt（I4 / J1）.

    每条四要素——时间 / 章节 / 语句 / 批注——条与条之间空一行。

    **服务端游标逐行取**：``execution_options(stream_results=True, yield_per=...)``
    让 asyncpg 用游标分批送行，Python 侧一次只持有一批。改成 ``.all()`` 会让
    峰值 RSS 随条数线性上涨，``test_export_peak_rss_stays_flat_over_many_rows``
    会直接抓到。全程不落临时文件（J1 / D6）。

    Args:
        session: 数据库会话。
        user_id: 登录用户（I6：导出一律带 user_id 过滤）。
        space_id: 限定某本书；None 表示全部。
        keyword: 关键词过滤，与画线栏同口径。
        row_ids: 只导出勾选的这些行；None 表示不按勾选过滤。

    Yields:
        str: 一段文本。第一条之前不产出空行，其余每条前缀一个空行。
    """
    repo = UserScopedRepository(session, Highlight, user_id=user_id)
    # 笔记不允许导出：画线会带出笔记原句，所以「我的笔记」里的画线一律不进文件。
    notes = select(Space.id).where(
        Space.owner_id == user_id, Space.slug == f"notes-{user_id.hex}"
    )
    stmt = repo.scope_select(select(Highlight)).where(Highlight.space_id.not_in(notes))
    if space_id is not None:
        stmt = stmt.where(Highlight.space_id == space_id)
    if keyword:
        pattern = f"%{keyword}%"
        stmt = stmt.where(
            Highlight.highlighted_text.ilike(pattern) | Highlight.annotation.ilike(pattern)
        )
    if row_ids is not None:
        stmt = stmt.where(Highlight.id.in_(row_ids))
    stmt = stmt.order_by(Highlight.created_at.asc()).execution_options(
        stream_results=True, yield_per=EXPORT_CHUNK
    )

    stream = await session.stream(stmt)
    try:
        first = True
        async for row in stream.scalars():
            block = (
                f"时间：{_format_timestamp(row.created_at)}\n"
                f"章节：{row.chapter_path}\n"
                f"语句：{row.highlighted_text}\n"
                f"批注：{row.annotation or ''}\n"
            )
            yield block if first else "\n" + block
            first = False
    finally:
        await stream.close()
