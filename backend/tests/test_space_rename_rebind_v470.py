"""v4.7.0：知识库改名、删库保留学生数据、匹配到新库。

* 改名：作者只能改自己的自建库，管理员能改任何书；空名、超长、重名、「我的笔记」拒绝；
  slug 不变，自建库的解析任务标题跟着改，留审计。
* 删库：作者删、管理员删两条路径都不再删画线 / 学习记录 / 费曼 / 作答 / 错题，
  而是置空 space_id、记下原库，并留一份条目指纹快照。
* 匹配：按 路径/稳定 ID → 标题 → 正文哈希 → 模糊相似度 挂回新库；画线在新正文里
  重新回找，找不到标「原文已变动」；作答和错题找新库里的同一道题，AI 题整题搬家。
  对不上的留作未归属，学生能看到也能手动指定。
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.detached_space import DetachedSpace
from app.models.enums import (
    AuditAction,
    EntryType,
    HighlightStatus,
    NodeKind,
    PublishStatus,
    SpaceVisibility,
    UserRole,
    UserStatus,
    VisibleScope,
)
from app.models.feynman_tree import FeynmanSession
from app.models.highlight import Highlight
from app.models.learning import LearningEntry
from app.models.log import AuditLog
from app.models.node import Frontmatter, Node, NodeContent
from app.models.self_build import ParseJob
from app.models.solve import SolveAttempt, SolveErrorItem, SolveProblem
from app.models.space import Space
from app.models.user import User
from app.services.space_rebind import (
    NewNode,
    list_detached_for_user,
    map_nodes,
    rebind_for_space,
)

pytestmark = pytest.mark.asyncio

BODY_A = "# 导数的定义\n\n导数描述函数在一点附近的变化率。极限存在时称函数在该点可导。\n"
BODY_B = "# 积分\n\n定积分是黎曼和的极限，几何意义是曲边梯形的面积。\n"


def _tag() -> str:
    return uuid.uuid4().hex[:8]


async def _user(session: AsyncSession, *, admin: bool = False) -> User:
    user = User(
        email=f"v470-{_tag()}@example.com",
        role=UserRole.ADMIN if admin else UserRole.USER,
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    await session.flush()
    return user


async def _space(
    session: AsyncSession,
    owner: User | None,
    name: str,
    *,
    visibility: SpaceVisibility = SpaceVisibility.PRIVATE,
) -> Space:
    space = Space(
        name=name,
        slug=f"v470-{_tag()}",
        visibility=visibility,
        owner_id=owner.id if owner is not None else None,
    )
    session.add(space)
    await session.flush()
    return space


async def _node(
    session: AsyncSession, space: Space, path: str, title: str, body: str, *, fid: str = ""
) -> Node:
    node = Node(
        id=uuid.uuid4(),
        space_id=space.id,
        path=path,
        title=title,
        kind=NodeKind.MD,
        sha256=hashlib.sha256(body.encode()).hexdigest(),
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
    if fid:
        session.add(Frontmatter(node_id=node.id, data={"id": fid}))
    await session.flush()
    return node


async def _student_rows(
    session: AsyncSession, user: User, space: Space, node: Node, *, anchor: str = "变化率"
) -> dict[str, Any]:
    hl = Highlight(
        id=uuid.uuid4(),
        user_id=user.id,
        space_id=space.id,
        node_id=node.id,
        chapter_path="导数",
        anchor_text=anchor,
        context_before="导数描述函数在一点附近的",
        context_after="。极限存在时",
        highlighted_text=anchor,
        annotation="重点",
    )
    entry = LearningEntry(
        id=uuid.uuid4(),
        user_id=user.id,
        space_id=space.id,
        entry_type=EntryType.QUIZ,
        concept_name="导数",
        payload={"ok": False},
    )
    feyn = FeynmanSession(
        id=uuid.uuid4(),
        user_id=user.id,
        space_id=space.id,
        title="导数",
        chapters=["导数的定义"],
        level="beginner",
        persona="student",
        guide="exam",
    )
    problem = SolveProblem(
        id=uuid.uuid4(),
        space_id=space.id,
        node_id=node.id,
        source="extract",
        ordinal=1,
        title="求导",
        statement_md="求 $f(x)=x^2$ 在 $x=1$ 处的导数。",
        answer_md="2",
    )
    ai_problem = SolveProblem(
        id=uuid.uuid4(),
        space_id=space.id,
        node_id=None,
        source="ai",
        created_by=user.id,
        ordinal=1,
        title="AI 题",
        statement_md="求 $g(x)=x^3$ 的导数。",
    )
    untouched = SolveProblem(
        id=uuid.uuid4(),
        space_id=space.id,
        node_id=node.id,
        source="extract",
        ordinal=2,
        title="没人做过",
        statement_md="无人作答的题。",
    )
    session.add_all([hl, entry, feyn, problem, ai_problem, untouched])
    await session.flush()
    attempt = SolveAttempt(
        id=uuid.uuid4(), user_id=user.id, space_id=space.id, problem_id=problem.id
    )
    ai_attempt = SolveAttempt(
        id=uuid.uuid4(), user_id=user.id, space_id=space.id, problem_id=ai_problem.id
    )
    session.add_all([attempt, ai_attempt])
    await session.flush()
    err = SolveErrorItem(
        id=uuid.uuid4(),
        user_id=user.id,
        space_id=space.id,
        problem_id=problem.id,
        attempt_id=attempt.id,
        wrong_steps=[{"latex": "2x"}],
    )
    session.add(err)
    await session.flush()
    return {
        "highlight": hl.id,
        "learning": entry.id,
        "feynman": feyn.id,
        "problem": problem.id,
        "ai_problem": ai_problem.id,
        "untouched": untouched.id,
        "attempt": attempt.id,
        "ai_attempt": ai_attempt.id,
        "error": err.id,
    }


def _app(session: AsyncSession, user: User, *, admin: bool = False) -> Any:
    from fastapi import FastAPI

    from app.api.deps import get_admin_context, get_user_context
    from app.api.v1.admin.spaces import router as admin_router
    from app.api.v1.content import router
    from app.core.errors import register_exception_handlers
    from app.db.session import get_db
    from app.services.auth import AuthContext

    application = FastAPI()
    register_exception_handlers(application)

    async def _db() -> AsyncIterator[AsyncSession]:
        yield session

    async def _current() -> AuthContext:
        return AuthContext(user=user, session=None, audience="kb-site-user")  # type: ignore[arg-type]

    async def _admin() -> AuthContext:
        return AuthContext(user=user, session=None, audience="kb-site-admin")  # type: ignore[arg-type]

    application.dependency_overrides[get_db] = _db
    application.dependency_overrides[get_user_context] = _current
    if admin:
        application.dependency_overrides[get_admin_context] = _admin
        application.include_router(admin_router, prefix="/api/v1/admin")
    application.include_router(router, prefix="/api/v1")
    return application


def _client(application: Any) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


async def _loaded(session: AsyncSession, user: User) -> User:
    """User with entitlements eagerly loaded (scope resolution needs them)."""
    from app.services.auth import get_user_by_email

    loaded = await get_user_by_email(session, user.email)
    assert loaded is not None
    return loaded


# ---------------------------------------------------------------------------
# 1. Rename
# ---------------------------------------------------------------------------


async def test_owner_renames_own_book_and_validation(session: AsyncSession) -> None:
    owner = await _user(session)
    book = await _space(session, owner, "旧名字")
    other = await _space(session, owner, "另一本")
    session.add(
        ParseJob(
            id=uuid.uuid4(),
            user_id=owner.id,
            space_id=book.id,
            title="旧名字",
            filename="a.pdf",
            storage_key="uploads/a.pdf",
        )
    )
    await session.commit()
    book_id, slug, other_name = book.id, book.slug, other.name

    async with _client(_app(session, owner)) as client:
        ok = await client.patch(f"/api/v1/spaces/{book_id}", json={"name": "  新  名字 "})
        assert ok.status_code == 200, ok.text
        assert ok.json()["data"] == {
            "id": str(book_id),
            "slug": slug,
            "name": "新 名字",
            "changed": True,
        }
        for bad in ("", "   ", "a" * 201, "第一行\n第二行", "我的笔记", other_name):
            resp = await client.patch(f"/api/v1/spaces/{book_id}", json={"name": bad})
            assert resp.status_code == 400, (bad, resp.text)

    refreshed = await session.get(Space, book_id)
    await session.refresh(refreshed)
    assert refreshed is not None
    assert refreshed.name == "新 名字" and refreshed.slug == slug, "slug 不变"
    job_titles = (
        await session.scalars(select(ParseJob.title).where(ParseJob.space_id == book_id))
    ).all()
    assert job_titles == ["新 名字"], "自建库的解析任务标题跟着改"
    audit = (
        await session.scalars(
            select(AuditLog)
            .where(AuditLog.action == AuditAction.NODE_UPDATE)
            .where(AuditLog.target_id == str(book_id))
        )
    ).all()
    assert audit and (audit[-1].detail_json or {})["to"] == "新 名字"


async def test_rename_permissions(session: AsyncSession) -> None:
    owner = await _user(session)
    stranger = await _user(session)
    mine = await _space(session, owner, "我的书")
    operator = await _space(
        session, None, f"站长的书-{_tag()}", visibility=SpaceVisibility.LICENSED
    )
    await session.commit()

    async with _client(_app(session, stranger)) as client:
        resp = await client.patch(f"/api/v1/spaces/{mine.id}", json={"name": "偷改"})
        assert resp.status_code == 404, "别人的库按不存在处理"
        resp = await client.patch(f"/api/v1/spaces/{operator.id}", json={"name": "偷改"})
        assert resp.status_code == 404, "站长的书读者端不能改"

    from app.services.notes_service import notes_space

    notes = await notes_space(session, user_id=owner.id, create=True)
    await session.commit()
    assert notes is not None
    async with _client(_app(session, owner)) as client:
        resp = await client.patch(f"/api/v1/spaces/{notes.id}", json={"name": "改个名"})
        assert resp.status_code == 400, "「我的笔记」不能改名"


async def test_admin_renames_any_book_unique_among_operator_books(session: AsyncSession) -> None:
    admin = await _user(session, admin=True)
    reader = await _user(session)
    a = await _space(session, None, f"高数-{_tag()}", visibility=SpaceVisibility.LICENSED)
    b = await _space(session, None, f"线代-{_tag()}", visibility=SpaceVisibility.LICENSED)
    private = await _space(session, reader, "私有同名书")
    await session.commit()

    async with _client(_app(session, admin, admin=True)) as client:
        clash = await client.patch(f"/api/v1/admin/spaces/{a.id}", json={"name": b.name})
        assert clash.status_code == 400
        # 读者私有库同名不挡站长（否则会泄露别人的私有书名）。
        ok = await client.patch(f"/api/v1/admin/spaces/{a.id}", json={"name": "私有同名书"})
        assert ok.status_code == 200, ok.text
        missing = await client.patch(f"/api/v1/admin/spaces/{uuid.uuid4()}", json={"name": "x"})
        assert missing.status_code == 404
    await session.refresh(a)
    await session.refresh(private)
    assert a.name == "私有同名书" and private.name == "私有同名书"


# ---------------------------------------------------------------------------
# 2. Delete keeps students' data
# ---------------------------------------------------------------------------


async def _assert_detached(session: AsyncSession, ids: dict[str, Any], origin: uuid.UUID) -> None:
    hl = await session.get(Highlight, ids["highlight"])
    assert hl is not None, "画线不能随库删除"
    await session.refresh(hl)
    assert hl.space_id is None and hl.node_id is None
    assert hl.origin_space_id == origin and hl.origin_node_id is not None
    assert hl.annotation == "重点" and hl.highlighted_text
    for model, key in (
        (LearningEntry, "learning"),
        (FeynmanSession, "feynman"),
        (SolveAttempt, "attempt"),
        (SolveAttempt, "ai_attempt"),
        (SolveErrorItem, "error"),
    ):
        row = await session.get(model, ids[key])
        assert row is not None, f"{model.__name__} 不能随库删除"
        await session.refresh(row)
        assert row.space_id is None and row.origin_space_id == origin
    for key in ("problem", "ai_problem"):
        prob = await session.get(SolveProblem, ids[key])
        assert prob is not None, "学生做过的题留作快照"
        await session.refresh(prob)
        assert prob.space_id is None and prob.origin_space_id == origin
    assert (
        await session.scalar(
            select(func.count())
            .select_from(SolveProblem)
            .where(SolveProblem.id == ids["untouched"])
        )
        == 0
    ), "没人做过的题照旧删除"
    snap = await session.scalar(
        select(DetachedSpace).where(DetachedSpace.origin_space_id == origin)
    )
    assert snap is not None and snap.nodes, "留下条目指纹快照"
    referenced = [n for n in snap.nodes if n.get("sample")]
    assert referenced and referenced[0]["body_hash"], "被引用条目存正文开头和哈希"


async def test_owner_delete_keeps_student_data(session: AsyncSession) -> None:
    owner = await _user(session)
    book = await _space(session, owner, "微积分笔记")
    node = await _node(session, book, "导数.md", "导数的定义", BODY_A)
    ids = await _student_rows(session, owner, book, node)
    await session.commit()
    book_id, node_id = book.id, node.id

    async with _client(_app(session, owner)) as client:
        resp = await client.post("/api/v1/spaces/manage/delete", json={"space_ids": [str(book_id)]})
    assert resp.status_code == 200, resp.text
    session.expire_all()
    assert await session.get(Space, book_id) is None
    assert await session.get(Node, node_id) is None, "正文照删"
    await _assert_detached(session, ids, book_id)


async def test_admin_delete_keeps_student_data(session: AsyncSession) -> None:
    admin = await _user(session, admin=True)
    student = await _user(session)
    book = await _space(session, None, f"站长书-{_tag()}", visibility=SpaceVisibility.LICENSED)
    node = await _node(session, book, "导数.md", "导数的定义", BODY_A)
    ids = await _student_rows(session, student, book, node)
    await session.commit()
    book_id = book.id

    async with _client(_app(session, admin, admin=True)) as client:
        resp = await client.delete(f"/api/v1/admin/spaces/{book_id}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["kept_student_data"] is True
    session.expire_all()
    assert await session.get(Space, book_id) is None
    await _assert_detached(session, ids, book_id)


async def test_delete_without_student_data_leaves_no_snapshot(session: AsyncSession) -> None:
    owner = await _user(session)
    book = await _space(session, owner, "空书")
    await _node(session, book, "a.md", "a", BODY_A)
    await session.commit()
    book_id = book.id
    async with _client(_app(session, owner)) as client:
        resp = await client.post("/api/v1/spaces/manage/delete", json={"space_ids": [str(book_id)]})
    assert resp.status_code == 200
    assert (
        await session.scalar(select(DetachedSpace).where(DetachedSpace.origin_space_id == book_id))
        is None
    )


# ---------------------------------------------------------------------------
# 3. Matching
# ---------------------------------------------------------------------------


async def test_map_nodes_stage_order() -> None:
    olds = [
        {"id": "o-id", "path": "x/old.md", "title": "旧", "fid": "stable-1"},
        {"id": "o-path", "path": "a/b.md", "title": "不同标题"},
        {"id": "o-title", "path": "old/c.md", "title": "极限 的定义"},
        {"id": "o-hash", "path": "old/d.md", "title": "原标题", "body_hash": "h-123"},
        {
            "id": "o-fuzzy",
            "path": "old/e.md",
            "title": "泰勒展开",
            "sample": "泰勒公式把光滑函数在一点附近展开成多项式，余项刻画了误差的大小。",
        },
        {
            "id": "o-none",
            "path": "old/f.md",
            "title": "完全无关",
            "sample": "这一段在新库里不存在。",
        },
    ]
    news = [
        NewNode(id="n-id", path="renamed/new.md", title="新", fid="stable-1"),
        NewNode(id="n-path", path="a/b.md", title="别的"),
        NewNode(id="n-title", path="new/c.md", title="极限  的定义"),
        NewNode(id="n-hash", path="new/d.md", title="改了标题", body_hash="h-123"),
        NewNode(
            id="n-fuzzy",
            path="new/e.md",
            title="泰勒展开式",
            sample="泰勒公式把光滑函数在某一点附近展开为多项式，余项刻画误差的大小。",
        ),
        NewNode(id="n-other", path="new/g.md", title="线性代数", sample="矩阵乘法满足结合律。"),
    ]
    got = map_nodes(olds, news)
    assert got["o-id"] == ("n-id", "id")
    assert got["o-path"] == ("n-path", "path")
    assert got["o-title"] == ("n-title", "title")
    assert got["o-hash"] == ("n-hash", "hash")
    assert got["o-fuzzy"] == ("n-fuzzy", "fuzzy")
    assert "o-none" not in got, "对不上的不能硬挂"
    assert len({v[0] for v in got.values()}) == len(got), "一个新条目只认领一次"


async def test_map_nodes_ambiguous_title_is_not_guessed() -> None:
    olds = [{"id": "o1", "path": "p1.md", "title": "习题"}]
    news = [
        NewNode(id="n1", path="q1.md", title="习题"),
        NewNode(id="n2", path="q2.md", title="习题"),
    ]
    assert map_nodes(olds, news) == {}


async def test_rebind_success_moves_everything(session: AsyncSession) -> None:
    owner = await _user(session)
    owner_id = owner.id
    old = await _space(session, owner, "微积分")
    node = await _node(session, old, "第一章/导数.md", "导数的定义", BODY_A)
    ids = await _student_rows(session, owner, old, node)
    # 第二条画线：新正文里已经没有这句话 → 挂回但标 mismatch。
    gone = Highlight(
        id=uuid.uuid4(),
        user_id=owner.id,
        space_id=old.id,
        node_id=node.id,
        chapter_path="导数",
        anchor_text="极限存在时称函数在该点可导",
        highlighted_text="极限存在时称函数在该点可导",
    )
    session.add(gone)
    await session.commit()
    old_id = old.id

    async with _client(_app(session, owner)) as client:
        assert (
            await client.post("/api/v1/spaces/manage/delete", json={"space_ids": [str(old_id)]})
        ).status_code == 200

    # 重新导入：路径变了、标题不变；正文改了后半句。
    new = await _space(session, owner, "微积分（重新导入）")
    new_body = "# 导数的定义\n\n导数描述函数在一点附近的变化率。\n"
    new_node = await _node(session, new, "ch1/derivative.md", "导数的定义", new_body)
    new_problem = SolveProblem(
        id=uuid.uuid4(),
        space_id=new.id,
        node_id=new_node.id,
        source="extract",
        ordinal=1,
        title="求导",
        statement_md="求 $f(x)=x^2$ 在 $x=1$ 处的导数。",
    )
    session.add(new_problem)
    await session.commit()

    results = await rebind_for_space(session, new)
    await session.commit()
    assert len(results) == 1 and results[0].claimed
    assert results[0].nodes_matched == {"title": 1}
    new_id, new_node_id, new_problem_id, gone_id = new.id, new_node.id, new_problem.id, gone.id
    session.expire_all()

    hl = await session.get(Highlight, ids["highlight"])
    assert hl is not None
    assert (hl.space_id, hl.node_id) == (new_id, new_node_id)
    assert hl.status is HighlightStatus.ACTIVE, "原文片段在新正文里找到"
    assert hl.origin_space_id is None and hl.origin_node_id is None
    missing = await session.get(Highlight, gone_id)
    assert missing is not None and missing.node_id == new_node_id
    assert missing.status is HighlightStatus.MISMATCH, "找不到的标原文已变动，不丢"

    for model, key in ((LearningEntry, "learning"), (FeynmanSession, "feynman")):
        row = await session.get(model, ids[key])
        assert row is not None and row.space_id == new_id
    attempt = await session.get(SolveAttempt, ids["attempt"])
    err = await session.get(SolveErrorItem, ids["error"])
    assert (
        attempt is not None and attempt.problem_id == new_problem_id and attempt.space_id == new_id
    )
    assert err is not None and err.problem_id == new_problem_id
    assert await session.get(SolveProblem, ids["problem"]) is None, "旧题快照没人引用后清掉"
    ai = await session.get(SolveProblem, ids["ai_problem"])
    assert ai is not None and ai.space_id == new_id, "AI 题整题搬家"
    ai_attempt = await session.get(SolveAttempt, ids["ai_attempt"])
    assert ai_attempt is not None and ai_attempt.space_id == new_id
    assert await list_detached_for_user(session, user_id=owner_id) == []

    # 同一本库再打开：没有待挂数据，不再比对。
    await session.refresh(new)
    assert await rebind_for_space(session, new) == []


async def test_rebind_by_stable_id_and_body_hash(session: AsyncSession) -> None:
    owner = await _user(session)
    old = await _space(session, owner, "物理")
    n1 = await _node(session, old, "a.md", "牛顿第一定律", BODY_A, fid="phy-001")
    n2 = await _node(session, old, "b.md", "积分", BODY_B)
    session.add_all(
        [
            Highlight(
                id=uuid.uuid4(),
                user_id=owner.id,
                space_id=old.id,
                node_id=n.id,
                anchor_text=text,
                highlighted_text=text,
            )
            for n, text in ((n1, "变化率"), (n2, "黎曼和"))
        ]
    )
    await session.commit()
    async with _client(_app(session, owner)) as client:
        await client.post("/api/v1/spaces/manage/delete", json={"space_ids": [str(old.id)]})

    new = await _space(session, owner, "物理 第二版")
    m1 = await _node(session, new, "x.md", "惯性定律", BODY_A, fid="phy-001")
    # 标题、路径都变了，只有正文（去掉格式后）一样。
    m2 = await _node(
        session,
        new,
        "y.md",
        "定积分",
        "#  积分 \n\n定积分是**黎曼和**的极限，几何意义是曲边梯形的面积。\n",
    )
    await session.commit()
    results = await rebind_for_space(session, new)
    await session.commit()
    assert results and results[0].nodes_matched == {"id": 1, "hash": 1}
    rows = (await session.scalars(select(Highlight).where(Highlight.user_id == owner.id))).all()
    assert {r.node_id for r in rows} == {m1.id, m2.id}
    assert all(r.status is HighlightStatus.ACTIVE for r in rows)


async def test_rebind_failure_keeps_unassigned_and_manual_assign(session: AsyncSession) -> None:
    owner = await _user(session)
    owner_id = owner.id
    old = await _space(session, owner, "英语语法")
    node = await _node(session, old, "时态.md", "一般现在时", "# 一般现在时\n\n表示经常性动作。\n")
    ids = await _student_rows(session, owner, old, node, anchor="经常性动作")
    await session.commit()
    async with _client(_app(session, owner)) as client:
        await client.post("/api/v1/spaces/manage/delete", json={"space_ids": [str(old.id)]})

    unrelated = await _space(session, owner, "有机化学")
    await _node(session, unrelated, "烷烃.md", "烷烃", "# 烷烃\n\n碳原子之间以单键相连。\n")
    await session.commit()
    assert await rebind_for_space(session, unrelated) == [], "内容和书名都对不上，不认领"

    listing = await list_detached_for_user(session, user_id=owner.id)
    assert len(listing) == 1
    item = listing[0]
    assert item["name"] == "英语语法" and item["matched_space"] is None
    assert item["counts"] == {
        "highlights": 1,
        "learning": 1,
        "feynman": 1,
        "attempts": 2,
        "errors": 1,
    }
    assert item["highlights"][0]["text"] == "经常性动作"

    # 其它学生看不到这批数据，也不能指定。
    stranger = await _user(session)
    await session.commit()
    assert await list_detached_for_user(session, user_id=stranger.id) == []
    async with _client(_app(session, await _loaded(session, stranger))) as client:
        resp = await client.post(
            f"/api/v1/spaces/detached/{item['id']}/assign", json={"space_id": str(unrelated.id)}
        )
        assert resp.status_code == 404

    # 手动指定：整本书级的数据搬过去；画线、抽取题对不上的继续留着。
    async with _client(_app(session, await _loaded(session, owner))) as client:
        got = await client.get("/api/v1/spaces/detached")
        assert got.status_code == 200 and got.json()["data"][0]["id"] == item["id"]
        resp = await client.post(
            f"/api/v1/spaces/detached/{item['id']}/assign", json={"space_id": str(unrelated.id)}
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    unrelated_id = uuid.UUID(data["space_id"])
    assert data["learning"] == 1 and data["feynman"] == 1 and data["highlights"] == 0
    assert data["problems_moved"] == 1, "自己的 AI 题跟着搬"
    session.expire_all()
    entry = await session.get(LearningEntry, ids["learning"])
    assert entry is not None and entry.space_id == unrelated_id
    left = await list_detached_for_user(session, user_id=owner_id)
    assert left and left[0]["counts"]["highlights"] == 1 and left[0]["counts"]["learning"] == 0


async def test_private_snapshot_not_claimed_by_other_owner(session: AsyncSession) -> None:
    owner = await _user(session)
    other = await _user(session)
    old = await _space(session, owner, "同名书")
    node = await _node(session, old, "a.md", "导数的定义", BODY_A)
    await _student_rows(session, owner, old, node)
    await session.commit()
    async with _client(_app(session, owner)) as client:
        await client.post("/api/v1/spaces/manage/delete", json={"space_ids": [str(old.id)]})

    theirs = await _space(session, other, "同名书")
    await _node(session, theirs, "a.md", "导数的定义", BODY_A)
    operator = await _space(session, None, f"同名书-{_tag()}", visibility=SpaceVisibility.LICENSED)
    await _node(session, operator, "a.md", "导数的定义", BODY_A)
    await session.commit()
    assert await rebind_for_space(session, theirs) == [], "别人的自建库不能认领"
    assert await rebind_for_space(session, operator) == [], "自建库数据不挂到站长的书"
    assert (await list_detached_for_user(session, user_id=owner.id))[0]["counts"]["learning"] == 1


async def test_import_hook_rebinds(session: AsyncSession, tmp_path: Any) -> None:
    """导入完成时自动比对：站长删书后重新导入同样的 Markdown，学生数据自动回来。"""
    from app.services.import_service import import_from_directory

    admin = await _user(session, admin=True)
    student = await _user(session)
    old = await _space(session, None, f"导入书-{_tag()}", visibility=SpaceVisibility.LICENSED)
    node = await _node(session, old, "导数.md", "导数", BODY_A)
    ids = await _student_rows(session, student, old, node)
    await session.commit()
    async with _client(_app(session, admin, admin=True)) as client:
        assert (await client.delete(f"/api/v1/admin/spaces/{old.id}")).status_code == 200

    new = await _space(session, None, f"导入书新版-{_tag()}", visibility=SpaceVisibility.LICENSED)
    await session.commit()
    (tmp_path / "导数.md").write_text(BODY_A, encoding="utf-8")
    await import_from_directory(
        session, space_id=new.id, root_dir=str(tmp_path), entries=["导数.md"]
    )
    await session.commit()
    new_id = new.id
    session.expire_all()
    hl = await session.get(Highlight, ids["highlight"])
    assert hl is not None and hl.space_id == new_id and hl.status is HighlightStatus.ACTIVE
    entry = await session.get(LearningEntry, ids["learning"])
    assert entry is not None and entry.space_id == new_id
