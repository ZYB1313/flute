"""v3.6.0：我的笔记——编辑、关联、改名、隔离，以及问答出处。"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.errors import BadRequest, Conflict, NotFound
from app.models.enums import (
    NodeKind,
    PublishStatus,
    SpaceVisibility,
    UserRole,
    UserStatus,
    VisibleScope,
)
from app.models.link import Link
from app.models.node import Node, NodeContent
from app.models.space import Space
from app.models.user import User
from app.services import (
    ai_chart_service,
    note_ai_service,
    note_folder_service,
    notes_service,
)
from app.services.content import build_graph
from app.services.rag_context import Passage
from app.services.rag_retrieval import cite_sources, retrieve_passages
from app.services.scope import ContentScope
from app.services.solve_service import combine_part_verdicts
from tests._migrated_db import (
    build_migrated_url,
    create_database,
    drop_database,
    migrate_blocking,
)


@pytest.fixture(scope="module")
def migrated_url() -> Iterator[str]:
    """Scratch database at alembic head: full-text search lives in a migration."""
    admin, name, url = build_migrated_url("kbsite_v360_notes")
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def session(migrated_url: str) -> AsyncIterator[AsyncSession]:
    """Rolled-back session on the migrated database."""
    engine = create_async_engine(migrated_url, poolclass=NullPool)
    async with engine.connect() as conn:
        outer = await conn.begin()
        async with AsyncSession(
            bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        ) as own:
            yield own
        await outer.rollback()
    await engine.dispose()


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _note(session: AsyncSession, user: User, title: str, body: str = "") -> Node:
    return await notes_service.create_note(session, user_id=user.id, title=title, body=body)


async def _links(session: AsyncSession, note: Node) -> list[uuid.UUID | None]:
    return list((await session.scalars(select(Link.dst_id).where(Link.src_id == note.id))).all())


async def _save(session: AsyncSession, user: User, note: Node, title: str, body: str) -> Node:
    detail = await notes_service.note_detail(session, note)
    return await notes_service.update_note(
        session, user_id=user.id, note_id=note.id, title=title, body=body,
        base_sha256=detail["body_sha256"],
    )


async def test_links_resolve_later_rename_rewrites_and_delete_is_undoable(
    session: AsyncSession,
) -> None:
    user = await _user(session, "notes-a@example.com")
    first = await _note(session, user, "导数", "先看 [[极限]]，再看 [[极限|这里]]")
    assert await _links(session, first) == [None, None]

    limit = await _note(session, user, "极限", "定义")
    assert await _links(session, first) == [limit.id, limit.id]
    graph = await build_graph(session, ContentScope(user_id=user.id, space_ids=()))
    assert {(e.source, e.target) for e in graph.edges} == {(str(first.id), str(limit.id))}

    await _save(session, user, limit, "函数极限", "定义")
    body = await session.scalar(select(NodeContent.body).where(NodeContent.node_id == first.id))
    assert body == "先看 [[函数极限]]，再看 [[函数极限|这里]]"
    assert await _links(session, first) == [limit.id, limit.id]

    await notes_service.delete_note(session, user_id=user.id, note_id=limit.id)
    assert await _links(session, first) == [None, None]
    again = await _note(session, user, "函数极限", "重写")
    assert again.title == "函数极限"
    back = await notes_service.restore_note(session, user_id=user.id, note_id=limit.id)
    assert back.title == "函数极限 2"


async def test_stale_save_is_refused_and_duplicate_titles_get_numbers(
    session: AsyncSession,
) -> None:
    user = await _user(session, "notes-b@example.com")
    note = await _note(session, user, "a[b]|c", "一")
    assert note.title == "a b c"
    assert (await _note(session, user, "A B C")).title == "A B C 2"
    old = (await notes_service.note_detail(session, note))["body_sha256"]
    await _save(session, user, note, note.title, "二")
    with pytest.raises(Conflict):
        await notes_service.update_note(
            session, user_id=user.id, note_id=note.id, title="x", body="三", base_sha256=old
        )


async def test_other_accounts_cannot_open_edit_or_be_suggested(session: AsyncSession) -> None:
    owner = await _user(session, "notes-c@example.com")
    other = await _user(session, "notes-d@example.com")
    secret = await _note(session, owner, "矩阵的秩", "矩阵的秩等于行秩")
    mine = await _note(session, other, "作业", "矩阵的秩怎么求")
    with pytest.raises(NotFound):
        await notes_service.load_note(session, user_id=other.id, note_id=secret.id)
    with pytest.raises(NotFound):
        await notes_service.delete_note(session, user_id=other.id, note_id=secret.id)
    scope = ContentScope(user_id=other.id)
    for said in ("", "矩阵的秩"):
        assert not await notes_service.find_link_targets(session, scope, note=mine, said=said)


async def test_link_targets_by_words_by_mention_and_across_books(session: AsyncSession) -> None:
    user = await _user(session, "notes-e@example.com")
    limit = await _note(session, user, "极限的定义", "epsilon 语言")
    diff = await _note(session, user, "和差化积", "公式")
    here = await _note(session, user, "今天的课", "讲了极限的定义，还有罗尔定理。")
    book = Space(name="高数", slug=f"b-{uuid.uuid4().hex[:8]}", visibility=SpaceVisibility.PUBLIC)
    session.add(book)
    await session.flush()
    doc = Node(
        space_id=book.id, path="罗尔定理.md", title="罗尔定理", kind=NodeKind.MD,
        published_status=PublishStatus.PUBLISHED, visible_scope=VisibleScope.ALL,
    )
    session.add(doc)
    await session.flush()
    session.add(NodeContent(node_id=doc.id, body="罗尔定理的内容", body_sha256="x"))
    await session.flush()
    scope = ContentScope(user_id=user.id)

    found = await notes_service.find_link_targets(session, scope, note=here)
    by_title = {f["title"]: f for f in found}
    assert found[0]["title"] == "极限的定义"
    assert by_title["极限的定义"]["markup"] == "[[极限的定义]]"
    assert by_title["罗尔定理"]["markup"] == f"[罗尔定理](/s/{book.slug}/n/{doc.id})"

    said = await notes_service.find_link_targets(
        session, scope, note=here, said="我想关联讲极限的那篇笔记"
    )
    assert said[0]["node_id"] == str(limit.id)
    said = await notes_service.find_link_targets(session, scope, note=here, said="关联和差化积")
    assert said[0]["node_id"] == str(diff.id)
    assert notes_service.link_clue("条件概率") == "条件概率"

    await _save(session, user, here, here.title, "[[极限的定义]]")
    after = await notes_service.find_link_targets(session, scope, note=here)
    assert str(limit.id) not in {f["node_id"] for f in after}


async def test_notes_are_found_by_title_even_when_the_body_never_repeats_it(
    session: AsyncSession,
) -> None:
    user = await _user(session, "notes-i@example.com")
    other = await _user(session, "notes-j@example.com")
    limit = await _note(session, user, "极限", "任意正数都存在一个去心邻域")
    await _note(session, other, "极限", "别人的内容")
    scope = ContentScope(user_id=user.id)
    ask = {"space_id": limit.space_id, "query": "极限是什么意思"}
    assert not await retrieve_passages(session, scope, **ask)
    found = await retrieve_passages(session, scope, **ask, match_titles=True)
    assert [(p.node_id, p.text) for p in found] == [(str(limit.id), "任意正数都存在一个去心邻域")]


async def test_ai_results_are_stored_beside_the_note(session: AsyncSession) -> None:
    user = await _user(session, "notes-f@example.com")
    other = await _user(session, "notes-g@example.com")
    note = await _note(session, user, "原文", "不能被改")
    row = await note_ai_service.save_result(
        session, user_id=user.id, note_id=note.id, action="organize", level=3,
        source_text="不能被改", content="# 整理后", sources=[],
    )
    assert (await notes_service.note_detail(session, note))["body"] == "不能被改"
    listed = await note_ai_service.list_results(session, user_id=user.id, note_id=note.id)
    assert [r["content"] for r in listed] == ["# 整理后"]
    with pytest.raises(NotFound):
        await note_ai_service.delete_result(session, user_id=other.id, result_id=row.id)


def test_detail_level_reaches_the_prompt_and_long_text_is_refused() -> None:
    short = note_ai_service.build_note_messages("detail", title="t", text="x", level=1)
    long = note_ai_service.build_note_messages("detail", title="t", text="x", level=5)
    assert "一句话" in short[0]["content"] and "非常详细" in long[0]["content"]
    with pytest.raises(BadRequest):
        note_ai_service.build_note_messages("organize", title="t", text="字" * 6001, level=3)


def test_sources_only_name_notes_the_answer_used() -> None:
    used = Passage("极限", "对任意正数存在一个去心邻域使得函数值与常数之差小于它", 0.9, "n1")
    idle = Passage("向量", "向量的模长等于各分量平方和的算术平方根", 0.8, "n2")
    cut = Passage("级数", "对任意正数存在一个去心邻域使得函数值与常数之差小于它", 0.1, "n3")
    out = cite_sources(
        [used, idle, cut],
        prompt="【书内资料】\n1. 《极限》…\n2. 《向量》…",
        query="什么是极限",
        reply="对任意正数，总存在一个去心邻域，使得函数值与常数之差小于它。",
    )
    assert [s["node_id"] for s in out] == ["n1"]
    assert cite_sources([used], prompt="《极限》", query="极限", reply="我不知道") == []


def test_html_modules_must_be_complete() -> None:
    page = "<!DOCTYPE html><html><head><title>斜率</title></head><script>1</script></html>"
    fenced = ai_chart_service.clean_html(f"好的：\n```html\n{page}\n```\n说明")
    assert fenced == {"title": "斜率", "html": page}
    for bad in ("只有文字", "<div><script>let a = 1", "<html><body>没有写完"):
        with pytest.raises(ai_chart_service.ChartValidationError):
            ai_chart_service.clean_html(bad)


async def test_interactive_price_covers_its_worst_case(session: AsyncSession) -> None:
    pricing = await ai_chart_service.chart_pricing(session, ai_chart_service.INTERACTIVE_KIND)
    assert not pricing.below_cost
    assert pricing.max_output_tokens == ai_chart_service.DEFAULT_INTERACTIVE_OUTPUT_TOKENS
    user = await _user(session, "notes-h@example.com")
    own = await ai_chart_service.save_own_html(
        session, user_id=user.id, title="我的", html="<p>hi</p>"
    )
    assert (own.credits_cost, own.status, own.title) == (0, "ready", "我的")


@pytest.mark.parametrize(
    ("checks", "judged", "expected"),
    [
        ("cc", None, ("cc", "correct")),
        ("ic", None, ("uc", "uncertain")),
        ("ic", ("ci", False), ("cc", "correct")),
        ("ui", ("ci", True), ("ci", "incorrect")),
        ("uu", ("cc", False), ("cc", "uncertain")),
        ("uu", ("cc", True), ("cc", "correct")),
    ],
)
def test_each_formula_keeps_its_own_verdict(checks, judged, expected) -> None:
    names = {"c": "correct", "i": "incorrect", "u": "uncertain"}

    def full(short: str) -> list[str]:
        return [names[x] for x in short]

    model = (full(judged[0]), judged[1]) if judged else None
    assert combine_part_verdicts(full(checks), model) == (full(expected[0]), expected[1])


async def test_folders_hold_notes_without_breaking_links_or_losing_anything(
    session: AsyncSession,
) -> None:
    user = await _user(session, "folders-v370@example.com")
    other = await _user(session, "folders-other@example.com")
    svc = note_folder_service

    async def paths() -> dict[str, str]:
        rows = await session.execute(select(Node.title, Node.path).where(Node.kind == NodeKind.MD))
        return dict(rows.tuples().all())

    math = await svc.create_folder(session, user_id=user.id, name="极限", parent_id=None)
    sub = await svc.create_folder(session, user_id=user.id, name="例题.md", parent_id=math)
    note = await notes_service.create_note(
        session, user_id=user.id, title="极限", body="", folder_id=sub
    )
    # 文件夹与笔记同名：链接只认笔记。
    source = await _note(session, user, "导数", "见 [[极限]]")
    assert await _links(session, source) == [note.id]
    assert (await paths())["极限"] == "极限/例题/极限.md"

    with pytest.raises(Conflict):
        await svc.create_folder(session, user_id=user.id, name="极限", parent_id=None)
    with pytest.raises(BadRequest):
        await svc.update_folder(
            session, user_id=user.id, folder_id=math, name="极限", parent_id=sub
        )
    with pytest.raises(NotFound):
        await svc.move_note(session, user_id=other.id, note_id=note.id, folder_id=None)
    with pytest.raises(NotFound):
        await svc.delete_folder(session, user_id=other.id, folder_id=math)
    foreign = await svc.create_folder(session, user_id=other.id, name="别人的", parent_id=None)
    with pytest.raises(NotFound):
        await svc.move_note(session, user_id=user.id, note_id=note.id, folder_id=foreign)

    await svc.update_folder(session, user_id=user.id, folder_id=math, name="数_学", parent_id=None)
    await session.refresh(note)
    assert note.path == "数_学/例题/极限.md"
    await _save(session, user, note, "数列极限", "正文")
    assert note.path == "数_学/例题/数列极限.md"

    # 删掉的笔记不会随文件夹一起没了，撤销后落在上一级。
    await notes_service.delete_note(session, user_id=user.id, note_id=note.id)
    await svc.move_note(session, user_id=user.id, note_id=source.id, folder_id=sub)
    await svc.delete_folder(session, user_id=user.id, folder_id=sub)
    await session.refresh(note)
    back = await notes_service.restore_note(session, user_id=user.id, note_id=note.id)
    assert back.path == "数_学/数列极限.md"
    assert (await paths())["导数"] == "数_学/导数.md"
    listed = await notes_service.list_notes(session, user_id=user.id)
    assert {n["folder_id"] for n in listed["notes"]} == {str(math)}
    folders = await svc.list_folders(session, user_id=user.id)
    assert folders == [{"id": str(math), "name": "数_学", "parent_id": None}]

    deep: uuid.UUID | None = None
    for n in range(5):
        deep = await svc.create_folder(session, user_id=user.id, name=f"层{n}", parent_id=deep)
    with pytest.raises(BadRequest):
        await svc.create_folder(session, user_id=user.id, name="第六层", parent_id=deep)
    with pytest.raises(BadRequest):
        await svc.update_folder(
            session, user_id=user.id, folder_id=math, name="数_学", parent_id=deep
        )
