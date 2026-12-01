"""I1–I6 画线服务端门禁（P3-2）。

覆盖四件事，每件都对应总纲里一条会被「看起来做了」蒙混过去的要求：

* **I2 固化与状态翻转**：chapter_path 落库后不随文档改名而变；原文变动标 mismatch
  且**数据保留**；重新解析成功后自动恢复 active。
* **I4 流式导出**：四要素齐全、条间空一行，且**进程峰值 RSS 基本恒定**。
  这一条是本文件最重的用例——它不检查代码写法，直接量内存。
* **I6 / H2 越权 403**：拿 userA 的 token 请求 userB 的画线返回 403，不是空列表。
* **H1 双键**：space_id 只能来自路径，请求体夹带直接 400。

运行方式见文件末尾注释；需要本机 pg（kbsite-d-pg）。
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import HighlightStatus
from app.models.highlight import Highlight

pytestmark = pytest.mark.asyncio

#: 正文：一句话在文档里出现两次，用来验证上下文消歧真的被服务端用上。
_BODY = (
    "# 导数\n\n"
    "第一节讲背景。导数刻画变化率。这里给出几何解释。\n\n"
    "第二节讲应用。导数刻画变化率。这里给出物理意义。\n"
)


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


async def _user(session: AsyncSession, email: str) -> Any:
    """建一个普通读者账号。"""
    from app.models.enums import UserRole, UserStatus
    from app.models.user import User

    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _book(session: AsyncSession, slug: str, name: str) -> Any:
    """建一本书。"""
    from app.models.enums import SpaceVisibility
    from app.models.space import Space

    space = Space(name=name, slug=slug, visibility=SpaceVisibility.LICENSED)
    session.add(space)
    await session.flush()
    return space


async def _doc(session: AsyncSession, space: Any, path: str, body: str) -> Any:
    """建一篇已发布文档（不走解析管道，本组用例不依赖检索）。"""
    import hashlib

    from app.models.enums import NodeKind, PublishStatus, VisibleScope
    from app.models.node import Node, NodeContent

    node = Node(
        id=uuid.uuid4(),
        space_id=space.id,
        path=path,
        title=path.rsplit("/", 1)[-1].removesuffix(".md"),
        kind=NodeKind.MD,
        published_status=PublishStatus.PUBLISHED,
        visible_scope=VisibleScope.ALL,
    )
    session.add(node)
    await session.flush()
    session.add(
        NodeContent(
            node_id=node.id,
            body=body,
            body_sha256=hashlib.sha256(body.encode()).hexdigest(),
            word_count=len(body),
        )
    )
    await session.flush()
    return node


async def _licence(session: AsyncSession, user: Any) -> None:
    """给读者一张全站有效的许可证，使 scope 不靠白名单收窄。"""
    from datetime import UTC, datetime, timedelta

    from app.models.activation import License
    from app.models.enums import LicenseStatus

    session.add(
        License(
            user_id=user.id,
            start_at=datetime.now(UTC),
            expire_at=datetime.now(UTC) + timedelta(days=30),
            status=LicenseStatus.ACTIVE,
            space_ids=None,
        )
    )
    await session.flush()
    # 真实链路里 get_user_context 用 _ENTITLEMENT_LOAD 预加载了这条关系；
    # 本夹具直接塞 ORM 对象，不显式 refresh 的话 scope_from_context 读
    # user.entitlement 会触发同步懒加载，在 async 上下文里 MissingGreenlet。
    await session.refresh(user, ["entitlement"])


def _app(session: AsyncSession, user: Any) -> Any:
    """装配一个只挂画线路由、带真实异常处理器的应用。

    异常处理器必须注册：否则 ``Forbidden`` 会变成 500，测试「看到了错误」却
    根本没验证 403。
    """
    from fastapi import FastAPI

    from app.api.deps import get_user_context
    from app.api.v1.highlights import router
    from app.core.errors import register_exception_handlers
    from app.db.session import get_db
    from app.services.auth import AuthContext

    application = FastAPI()
    register_exception_handlers(application)

    async def _current() -> AuthContext:
        return AuthContext(user=user, session=None, audience="kb-site-user")  # type: ignore[arg-type]

    async def _db() -> AsyncIterator[AsyncSession]:
        yield session

    application.dependency_overrides[get_user_context] = _current
    application.dependency_overrides[get_db] = _db
    application.include_router(router, prefix="/api")
    return application


def _client(application: Any) -> AsyncClient:
    """绑定到应用的 ASGI 客户端。"""
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


def _payload(node: Any, **over: Any) -> dict[str, Any]:
    """一条合法的建画线请求体。"""
    body = {
        "anchor_text": "导数刻画变化率。",
        "context_before": "第二节讲应用。",
        "context_after": "这里给出物理意义。",
        "highlighted_text": "导数刻画变化率。",
        "annotation": "这句话要背下来",
    }
    body.update(over)
    return body


# ---------------------------------------------------------------------------
# I2：固化 chapter_path
# ---------------------------------------------------------------------------


async def test_chapter_path_is_frozen_at_creation(session: AsyncSession) -> None:
    """落库后改文档路径，画线里的 chapter_path 必须保持落库当时的值。

    I2 的「固化」二字若实现成读取时现算，这个断言就会失败——而现算会让
    「原文已变动」的判定永远为真或永远为假，等于取消了它。
    """
    from app.services.highlight_service import create_highlight

    user = await _user(session, "freeze@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "第一章/导数.md", _BODY)

    row = await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        context_before="第二节讲应用。",
        context_after="这里给出物理意义。",
        highlighted_text="导数刻画变化率。",
        annotation="要背",
    )
    frozen = row.chapter_path
    assert frozen == "第一章/导数"

    node.path = "第二章/改名之后.md"
    await session.flush()
    await session.refresh(row)
    assert row.chapter_path == frozen


async def test_client_supplied_chapter_path_is_ignored(session: AsyncSession) -> None:
    """章节路径由服务端从 node.path 推导，客户端伪造不了。"""
    from app.services.highlight_service import create_highlight

    user = await _user(session, "forge@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "真实章节/导数.md", _BODY)

    row = await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        highlighted_text="导数刻画变化率。",
        chapter_path="伪造的章节",
    )
    assert row.chapter_path == "真实章节/导数"


async def test_context_is_truncated_to_fifty_chars(session: AsyncSession) -> None:
    """I2 规定前后各 50 字；客户端传超长上下文时服务端必须截断。"""
    from app.services.anchor_service import CONTEXT_CHARS
    from app.services.highlight_service import create_highlight

    user = await _user(session, "ctx@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)

    row = await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        context_before="前" * 300,
        context_after="后" * 300,
        highlighted_text="导数刻画变化率。",
    )
    assert len(row.context_before) == CONTEXT_CHARS
    assert len(row.context_after) == CONTEXT_CHARS


# ---------------------------------------------------------------------------
# I2：mismatch 保留数据 + 重新解析后自动恢复
# ---------------------------------------------------------------------------


async def test_marking_mismatch_keeps_every_field(session: AsyncSession) -> None:
    """标灰只改 status，锚点、批注、章节一个字都不许动（数据保留）。"""
    from app.services.highlight_service import apply_resolution, create_highlight

    user = await _user(session, "keep@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    row = await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        highlighted_text="导数刻画变化率。",
        annotation="我的批注",
    )
    before = (row.anchor_text, row.highlighted_text, row.annotation, row.chapter_path)

    changed = await apply_resolution(
        session, user_id=user.id, results=[{"id": str(row.id), "status": "mismatch"}]
    )
    await session.refresh(row)

    assert changed == 1
    assert row.status is HighlightStatus.MISMATCH
    assert (row.anchor_text, row.highlighted_text, row.annotation, row.chapter_path) == before
    assert await session.get(Highlight, row.id) is not None


async def test_reparse_restores_active_when_anchor_found_again(session: AsyncSession) -> None:
    """文档被替换后重新解析成功且锚点又找得到 → 自动恢复 active（I2 末句）。"""
    from app.models.node import NodeContent
    from app.services.highlight_service import create_highlight, relocate_node_highlights

    user = await _user(session, "restore@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    row = await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        context_before="第二节讲应用。",
        context_after="这里给出物理意义。",
        highlighted_text="导数刻画变化率。",
    )
    row.status = HighlightStatus.MISMATCH
    await session.flush()

    # 文档被替换：正文变了但锚点句仍在。
    content = await session.scalar(select(NodeContent).where(NodeContent.node_id == node.id))
    assert content is not None
    content.body = "# 导数（修订版）\n\n新增一段前言。\n" + _BODY
    await session.flush()

    stats = await relocate_node_highlights(session, node_id=node.id)
    await session.refresh(row)

    assert stats["restored"] >= 1
    assert row.status is HighlightStatus.ACTIVE


async def test_import_service_triggers_relocation(session: AsyncSession, tmp_path: Any) -> None:
    """走真实导入链路替换文档后，画线应自动恢复（I2 末句 / I14 的触发点）。

    只测 ``relocate_node_highlights`` 本身不够——那证明函数能跑，不证明它
    被接进了导入链路。这条用例走 ``import_from_directory``，也就是「替换单
    文档」与整包导入实际调用的那个入口。

    钩子挂在 import_service 而不是 parse_pipeline：C2 的源码级护栏禁止解析
    与图谱模块引用用户态表，那条护栏是对的，不能为了让画线恢复就放宽它。
    """
    from app.services.highlight_service import create_highlight
    from app.services.import_service import import_from_directory

    user = await _user(session, "pipeline@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    row = await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        context_before="第二节讲应用。",
        context_after="这里给出物理意义。",
        highlighted_text="导数刻画变化率。",
    )
    row.status = HighlightStatus.MISMATCH
    await session.commit()

    # 同路径、不同内容 → 走「替换」分支（sha256 不同才不会跳过）。
    folder = tmp_path / "vault"
    (folder / "章").mkdir(parents=True)
    (folder / "章" / "导数.md").write_text(
        "# 导数（第三版）\n\n换了前言但保留了原句。\n" + _BODY, encoding="utf-8"
    )
    report = await import_from_directory(
        session,
        space_id=space.id,
        root_dir=str(folder),
        entries=["章/导数.md"],
    )
    await session.commit()
    await session.refresh(row)

    assert str(node.path) in report.updated, f"没有走替换分支：{report}"
    assert row.status is HighlightStatus.ACTIVE


async def test_reparse_never_demotes_on_projection_doubt(session: AsyncSession) -> None:
    """服务端投影找不到锚点时**不得**把 active 打成 mismatch。

    服务端没有 KaTeX，纯文本投影与前端渲染结果在公式上必然不同。若据此降级，
    含公式的整章画线会在每次导入后集体假标灰。权威判定在前端。
    """
    from app.services.highlight_service import create_highlight, relocate_node_highlights

    user = await _user(session, "noproj@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/公式.md", "# 公式\n\n设 $\\frac{a}{b}$ 为正。\n")
    row = await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="投影里根本不存在的一句话",
        highlighted_text="投影里根本不存在的一句话",
    )
    assert row.status is HighlightStatus.ACTIVE

    stats = await relocate_node_highlights(session, node_id=node.id)
    await session.refresh(row)

    assert stats["demoted"] == 0
    assert row.status is HighlightStatus.ACTIVE


# ---------------------------------------------------------------------------
# I6 / H2：越权 403
# ---------------------------------------------------------------------------


async def test_patch_another_users_highlight_returns_403(session: AsyncSession) -> None:
    """门禁四：拿 userA 的 token 改 userB 的画线 → 403，不是空结果、不是 404。"""
    from app.core.errors import ErrorCode
    from app.services.highlight_service import create_highlight

    owner = await _user(session, "owner@example.com")
    await _licence(session, owner)
    intruder = await _user(session, "intruder@example.com")
    await _licence(session, intruder)
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    row = await create_highlight(
        session,
        user_id=owner.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        highlighted_text="导数刻画变化率。",
        annotation="私有批注",
    )
    await session.commit()

    async with _client(_app(session, intruder)) as client:
        response = await client.patch(
            f"/api/highlights/{row.id}", json={"annotation": "篡改"}
        )

    assert response.status_code == 403
    assert response.json()["code"] == ErrorCode.FORBIDDEN
    await session.refresh(row)
    assert row.annotation == "私有批注"


async def test_delete_another_users_highlight_returns_403(session: AsyncSession) -> None:
    """越权删除同样 403，且行仍在。"""
    from app.services.highlight_service import create_highlight

    owner = await _user(session, "owner2@example.com")
    await _licence(session, owner)
    intruder = await _user(session, "intruder2@example.com")
    await _licence(session, intruder)
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    row = await create_highlight(
        session,
        user_id=owner.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        highlighted_text="导数刻画变化率。",
    )
    await session.commit()

    async with _client(_app(session, intruder)) as client:
        response = await client.delete(f"/api/highlights/{row.id}")

    assert response.status_code == 403
    assert await session.get(Highlight, row.id) is not None


async def test_resolution_report_cannot_touch_another_users_row(
    session: AsyncSession,
) -> None:
    """状态上报接口也不能被用来改别人的行（否则等于绕过 403 的后门）。"""
    from app.services.highlight_service import create_highlight

    owner = await _user(session, "owner3@example.com")
    await _licence(session, owner)
    intruder = await _user(session, "intruder3@example.com")
    await _licence(session, intruder)
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    row = await create_highlight(
        session,
        user_id=owner.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        highlighted_text="导数刻画变化率。",
    )
    await session.commit()

    async with _client(_app(session, intruder)) as client:
        response = await client.post(
            "/api/highlights/resolve",
            json={"results": [{"id": str(row.id), "status": "mismatch"}]},
        )

    assert response.status_code == 403
    await session.refresh(row)
    assert row.status is HighlightStatus.ACTIVE


async def test_bulk_delete_rejects_the_whole_batch_on_foreign_id(
    session: AsyncSession,
) -> None:
    """批量删除里混入别人的 id → 整批 403，一条都不删（不许部分执行）。"""
    from app.services.highlight_service import create_highlight

    owner = await _user(session, "owner4@example.com")
    await _licence(session, owner)
    intruder = await _user(session, "intruder4@example.com")
    await _licence(session, intruder)
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    theirs = await create_highlight(
        session,
        user_id=owner.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        highlighted_text="导数刻画变化率。",
    )
    mine = await create_highlight(
        session,
        user_id=intruder.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="第一节讲背景。",
        highlighted_text="第一节讲背景。",
    )
    await session.commit()

    async with _client(_app(session, intruder)) as client:
        response = await client.post(
            "/api/highlights/bulk-delete",
            json={"ids": [str(mine.id), str(theirs.id)]},
        )

    assert response.status_code == 403
    assert await session.get(Highlight, mine.id) is not None, "整批拒绝，自己的也不许删"
    assert await session.get(Highlight, theirs.id) is not None


async def test_body_borne_space_id_is_rejected(session: AsyncSession) -> None:
    """H1：请求体夹带 space_id → 400，不是静默忽略。"""
    user = await _user(session, "smuggle@example.com")
    await _licence(session, user)
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    await session.commit()

    async with _client(_app(session, user)) as client:
        response = await client.post(
            f"/api/highlights/spaces/calc/nodes/{node.id}",
            json=_payload(node, space_id=str(space.id)),
        )

    assert response.status_code == 400


# ---------------------------------------------------------------------------
# I6 / H5：列表按双键过滤
# ---------------------------------------------------------------------------


async def test_create_response_echoes_the_book_slug(session: AsyncSession) -> None:
    """创建响应必须带上真实 book_slug。

    乐观更新把本地临时项换成服务端返回的条目；若 slug 为空，这条画线在画线栏
    的「书 → 章节」两级分组里会掉进一个无名分组，用户按书筛选也找不到它。
    """
    user = await _user(session, "echo@example.com")
    await _licence(session, user)
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "第一章/导数.md", _BODY)
    await session.commit()

    async with _client(_app(session, user)) as client:
        response = await client.post(
            f"/api/highlights/spaces/calc/nodes/{node.id}", json=_payload(node)
        )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["book_slug"] == "calc"
    assert data["book_name"] == "微积分"
    assert data["chapter_path"] == "第一章/导数"


async def test_list_never_leaks_another_users_rows(session: AsyncSession) -> None:
    """画线栏只返回自己的行；别人的行不出现（正对照证明查询确实有数据）。"""
    from app.services.highlight_service import create_highlight

    owner = await _user(session, "owner5@example.com")
    await _licence(session, owner)
    other = await _user(session, "other5@example.com")
    await _licence(session, other)
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    mine = await create_highlight(
        session,
        user_id=owner.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        highlighted_text="导数刻画变化率。",
        annotation="我的",
    )
    await create_highlight(
        session,
        user_id=other.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="第一节讲背景。",
        highlighted_text="第一节讲背景。",
        annotation="别人的",
    )
    await session.commit()

    async with _client(_app(session, owner)) as client:
        response = await client.get("/api/highlights")

    assert response.status_code == 200
    items = response.json()["data"]["items"]
    ids = {item["id"] for item in items}
    assert str(mine.id) in ids
    assert len(ids) == 1
    assert all(item["annotation"] != "别人的" for item in items)


async def test_book_filter_excludes_other_books(session: AsyncSession) -> None:
    """H5 case 2：在 A 书画线，按 B 书筛选查不到。"""
    from app.services.highlight_service import create_highlight

    user = await _user(session, "twobooks@example.com")
    await _licence(session, user)
    book_a = await _book(session, "book-a", "书 A")
    book_b = await _book(session, "book-b", "书 B")
    node_a = await _doc(session, book_a, "章/甲.md", _BODY)
    node_b = await _doc(session, book_b, "章/乙.md", _BODY)
    in_a = await create_highlight(
        session,
        user_id=user.id,
        space_id=book_a.id,
        node_id=node_a.id,
        anchor_text="导数刻画变化率。",
        highlighted_text="导数刻画变化率。",
    )
    await create_highlight(
        session,
        user_id=user.id,
        space_id=book_b.id,
        node_id=node_b.id,
        anchor_text="第一节讲背景。",
        highlighted_text="第一节讲背景。",
    )
    await session.commit()

    async with _client(_app(session, user)) as client:
        only_a = await client.get("/api/highlights", params={"book": "book-a"})
        only_b = await client.get("/api/highlights", params={"book": "book-b"})

    ids_a = {i["id"] for i in only_a.json()["data"]["items"]}
    ids_b = {i["id"] for i in only_b.json()["data"]["items"]}
    assert str(in_a.id) in ids_a
    assert str(in_a.id) not in ids_b
    assert ids_a and ids_b and not (ids_a & ids_b)


async def test_keyword_filter_matches_text_and_annotation(session: AsyncSession) -> None:
    """I4 关键词过滤要同时覆盖语句与批注，否则搜自己写的话搜不到。"""
    from app.services.highlight_service import create_highlight

    user = await _user(session, "kw@example.com")
    await _licence(session, user)
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    by_text = await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        highlighted_text="导数刻画变化率。",
        annotation="随便写点",
    )
    by_note = await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="第一节讲背景。",
        highlighted_text="第一节讲背景。",
        annotation="这里要留意变化率三个字",
    )
    await session.commit()

    async with _client(_app(session, user)) as client:
        response = await client.get("/api/highlights", params={"q": "变化率"})

    ids = {i["id"] for i in response.json()["data"]["items"]}
    assert ids == {str(by_text.id), str(by_note.id)}


# ---------------------------------------------------------------------------
# I5：整段收藏（annotation 为空、status=active）
# ---------------------------------------------------------------------------


async def test_favourite_paragraph_has_empty_annotation_and_active_status(
    session: AsyncSession,
) -> None:
    """触屏长按收藏进同一张表，annotation 为空是合法状态而不是数据缺失。"""
    from app.services.highlight_service import create_highlight

    user = await _user(session, "fav@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)

    row = await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="第一节讲背景。导数刻画变化率。这里给出几何解释。",
        highlighted_text="第一节讲背景。导数刻画变化率。这里给出几何解释。",
        annotation=None,
    )
    assert row.annotation in (None, "")
    assert row.status is HighlightStatus.ACTIVE


# ---------------------------------------------------------------------------
# I4：导出四要素 + 流式（峰值 RSS 恒定）
# ---------------------------------------------------------------------------


def _peak_rss_bytes() -> int:
    """当前进程的**峰值** RSS（不是瞬时值）。

    Windows 取 ``PeakWorkingSetSize``，Linux 取 ``VmHWM``。用峰值而不是瞬时值：
    瞬时值会在 GC 后回落，把「中途曾经把整表读进内存」这件事洗掉，
    而那正是本门禁要抓的。
    """
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        # PROCESS_MEMORY_COUNTERS 的布局：cb(DWORD) + PageFaultCount(DWORD)
        # 之后全是 SIZE_T。用一个 SIZE_T 数组承接、按下标取第 2 项
        # （PeakWorkingSetSize）即可——前两个 DWORD 正好占满一个 64 位槽。
        #
        # restype/argtypes 必须显式声明：ctypes 默认把返回值当 C int，
        # 会把 GetCurrentProcess 的伪句柄 (HANDLE)-1 截断成 32 位再符号扩展，
        # 传给 GetProcessMemoryInfo 就是无效句柄，调用静默失败返回 0。
        # 那样本门禁会「跳过」，等于没测——这正是必须避免的假绿。
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

        counters = (ctypes.c_size_t * 10)()
        handle = kernel32.GetCurrentProcess()
        ok = psapi.GetProcessMemoryInfo(handle, counters, ctypes.sizeof(counters))
        if not ok:
            raise AssertionError(f"无法读取进程内存计数器，WinError={ctypes.get_last_error()}")
        return int(counters[2])

    with open("/proc/self/status", encoding="utf-8") as handle:
        for line in handle:
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) * 1024
    raise AssertionError("无法读取进程峰值内存，导出流式门禁无法判定")


async def test_export_contains_four_elements_and_blank_line_between_records(
    session: AsyncSession,
) -> None:
    """每条必须含时间/章节/语句/批注四要素，条与条之间空一行。"""
    from app.services.highlight_service import create_highlight, export_highlights_txt

    user = await _user(session, "export@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "第一章/导数.md", _BODY)
    for index in range(3):
        await create_highlight(
            session,
            user_id=user.id,
            space_id=space.id,
            node_id=node.id,
            anchor_text=f"导数刻画变化率{index}。",
            highlighted_text=f"导数刻画变化率{index}。",
            annotation=f"批注{index}",
        )
    await session.commit()

    text = "".join(
        [
            chunk
            async for chunk in export_highlights_txt(
                session, user_id=user.id, space_id=space.id
            )
        ]
    )

    records = [block for block in text.strip().split("\n\n") if block.strip()]
    assert len(records) == 3
    for index, block in enumerate(records):
        assert "时间：" in block
        assert "章节：第一章/导数" in block
        assert f"语句：导数刻画变化率{index}。" in block
        assert f"批注：批注{index}" in block


async def test_export_without_annotation_still_has_the_field(
    session: AsyncSession,
) -> None:
    """收藏条目没有批注，导出仍要有「批注：」这一行（四要素齐全，不留空行歧义）。"""
    from app.services.highlight_service import create_highlight, export_highlights_txt

    user = await _user(session, "export2@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        highlighted_text="导数刻画变化率。",
        annotation=None,
    )
    await session.commit()

    text = "".join(
        [
            chunk
            async for chunk in export_highlights_txt(
                session, user_id=user.id, space_id=space.id
            )
        ]
    )
    assert "批注：" in text


async def test_export_is_scoped_to_the_owner(session: AsyncSession) -> None:
    """导出绝不能带上别人的画线（I6 明写导出接口也要 user_id 过滤）。"""
    from app.services.highlight_service import create_highlight, export_highlights_txt

    owner = await _user(session, "expo@example.com")
    other = await _user(session, "expo-other@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    await create_highlight(
        session,
        user_id=owner.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="我的句子",
        highlighted_text="我的句子",
        annotation="我的批注",
    )
    await create_highlight(
        session,
        user_id=other.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="别人的句子",
        highlighted_text="别人的句子",
        annotation="别人的批注",
    )
    await session.commit()

    text = "".join(
        [
            chunk
            async for chunk in export_highlights_txt(
                session, user_id=owner.id, space_id=space.id
            )
        ]
    )
    assert "我的句子" in text
    assert "别人的句子" not in text
    assert "别人的批注" not in text


async def test_export_peak_rss_stays_flat_over_many_rows(session: AsyncSession) -> None:
    """**门禁三**：两万条导出，进程峰值 RSS 增量必须很小。

    这是唯一能证明「流式」而不是「看起来像流式」的检查：把整表 ``.all()``
    的实现会让峰值随条数线性上涨，而逐行 yield 的实现基本持平。
    阈值 64MB 相对两万条正文（每条约 400 字节，整表约 8MB 文本、
    ORM 对象化后膨胀数倍）留了足够余量，又远小于整表载入的实际增量。
    """
    from app.services.highlight_service import export_highlights_txt

    user = await _user(session, "rss@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    await session.commit()

    total = 20_000
    filler = "这是一段用来撑大每条画线体积的正文内容。" * 4
    await session.execute(
        Highlight.__table__.insert(),
        [
            {
                "id": uuid.uuid4(),
                "user_id": user.id,
                "space_id": space.id,
                "node_id": node.id,
                "chapter_path": "第一章/导数",
                "anchor_text": f"{filler}{index}",
                "context_before": "前文",
                "context_after": "后文",
                "highlighted_text": f"{filler}{index}",
                "annotation": f"批注{index}",
                "status": HighlightStatus.ACTIVE.value,
            }
            for index in range(total)
        ],
    )
    await session.commit()
    session.expunge_all()

    # 先跑一次热身，把连接池、语句编译、导入开销都算进基线，
    # 否则第一次调用的一次性开销会被误记成「导出吃了内存」。
    async for _ in export_highlights_txt(session, user_id=user.id, space_id=space.id):
        break
    await asyncio.sleep(0)

    baseline = _peak_rss_bytes()
    consumed = 0
    async for chunk in export_highlights_txt(session, user_id=user.id, space_id=space.id):
        consumed += len(chunk)
    after = _peak_rss_bytes()
    growth_mb = (after - baseline) / (1024 * 1024)

    print(
        f"\nEXPORT_RSS rows={total} chars={consumed} "
        f"baseline_mb={baseline / 1048576:.1f} peak_mb={after / 1048576:.1f} "
        f"growth_mb={growth_mb:.2f}"
    )
    assert consumed > total * 100, "导出内容过少，用例可能是空跑"
    assert growth_mb < 64, f"导出峰值 RSS 增长 {growth_mb:.1f}MB，不像流式"


async def test_export_endpoint_sets_attachment_headers(session: AsyncSession) -> None:
    """导出端点要带附件头与禁缓冲头，否则 nginx 会把整份攒在内存里再发。"""
    from app.services.highlight_service import create_highlight

    user = await _user(session, "hdr@example.com")
    await _licence(session, user)
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="导数刻画变化率。",
        highlighted_text="导数刻画变化率。",
        annotation="批注",
    )
    await session.commit()

    async with _client(_app(session, user)) as client:
        # v1.8：导出双鉴权。裸 GET 无头无签名会 401（浏览器直连场景），
        # 这里走「签发 + 无头下载」的真实链路验证附件头。
        signed = await client.post("/api/highlights/export/sign", json={"book": "calc"})
        assert signed.status_code == 200
        url = signed.json()["data"]["url"].replace("/api/v1/", "/api/", 1)
        response = await client.get(url)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "attachment" in response.headers["content-disposition"]
    assert response.headers["x-accel-buffering"] == "no"
    assert "语句：导数刻画变化率。" in response.text


# ---------------------------------------------------------------------------
# I4：批量勾选删除（自己的行）
# ---------------------------------------------------------------------------


async def test_bulk_delete_removes_only_selected_own_rows(session: AsyncSession) -> None:
    """批量删除只删勾中的那几条，未勾中的保留。"""
    from app.services.highlight_service import create_highlight

    user = await _user(session, "bulk@example.com")
    await _licence(session, user)
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    rows = [
        await create_highlight(
            session,
            user_id=user.id,
            space_id=space.id,
            node_id=node.id,
            anchor_text=f"句子{index}",
            highlighted_text=f"句子{index}",
        )
        for index in range(3)
    ]
    await session.commit()

    async with _client(_app(session, user)) as client:
        response = await client.post(
            "/api/highlights/bulk-delete",
            json={"ids": [str(rows[0].id), str(rows[2].id)]},
        )

    assert response.status_code == 200
    assert response.json()["data"]["removed"] == 2
    remaining = set(
        (await session.scalars(select(Highlight.id).where(Highlight.user_id == user.id))).all()
    )
    assert {str(r) for r in remaining} == {str(rows[1].id)}


# ---------------------------------------------------------------------------
# 计数徽标（I1）
# ---------------------------------------------------------------------------


async def test_annotation_counts_are_grouped_by_node(session: AsyncSession) -> None:
    """红点旁的条数徽标：按 node 统计**有批注**的条数，无批注的收藏不计数。"""
    from app.services.highlight_service import annotation_counts, create_highlight

    user = await _user(session, "badge@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    for index in range(2):
        await create_highlight(
            session,
            user_id=user.id,
            space_id=space.id,
            node_id=node.id,
            anchor_text=f"带批注{index}",
            highlighted_text=f"带批注{index}",
            annotation=f"批注{index}",
        )
    await create_highlight(
        session,
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="只是收藏",
        highlighted_text="只是收藏",
        annotation=None,
    )
    await session.commit()

    counts = await annotation_counts(session, user_id=user.id, space_id=space.id)
    assert counts[str(node.id)] == 2


async def test_annotation_counts_do_not_leak_across_users(session: AsyncSession) -> None:
    """徽标计数同样受双键约束。"""
    from app.services.highlight_service import annotation_counts, create_highlight

    owner = await _user(session, "badge-owner@example.com")
    other = await _user(session, "badge-other@example.com")
    space = await _book(session, "calc", "微积分")
    node = await _doc(session, space, "章/导数.md", _BODY)
    await create_highlight(
        session,
        user_id=other.id,
        space_id=space.id,
        node_id=node.id,
        anchor_text="别人的",
        highlighted_text="别人的",
        annotation="别人的批注",
    )
    await session.commit()

    counts = await annotation_counts(session, user_id=owner.id, space_id=space.id)
    assert counts.get(str(node.id), 0) == 0


# ---------------------------------------------------------------------------
# 清理：conftest 的 session 夹具回滚事务，但本文件多处 commit，
# 所以显式删掉本模块造出来的行，保持用例之间互不影响。
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
async def _wipe(session: AsyncSession) -> AsyncIterator[None]:
    """用例结束后清掉画线行（外键级联会带走其余数据的引用）。"""
    yield
    await session.execute(delete(Highlight))
    await session.commit()


async def test_highlight_table_is_empty_after_wipe(session: AsyncSession) -> None:
    """自检：清理夹具确实生效，避免上一个用例的数据污染下一个。"""
    count = await session.scalar(select(func.count()).select_from(Highlight))
    assert count == 0
