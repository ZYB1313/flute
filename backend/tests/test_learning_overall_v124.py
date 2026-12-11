"""v1.2.4 任务一：跨书累计统计（/learning/stats/overall）与作答历史（/learning/history）.

跑在**真迁移库**上（夹具写法复用 test_stage_p2_1_quiz / test_stage_p1_4_rag 的
migrated_url / session_factory / db helper）：统计与历史都查 learning_entries 的
真实存储字段（payload.stem / payload.is_correct / created_at），不许臆造列。

口径钉死：
* accuracy 与按书统计（mastery_service._accuracy）同一约定——**百分数**、
  round(..., 1)；纯 quiz 数据无半对，即 correct / answered * 100；
* answered=0 时 accuracy 为 0；
* 历史按时间倒序，page_size 上限 100（超限 400，与项目统一校验错误形状一致）；
* 书名经 LEFT JOIN 取：书行缺失（防御性场景）时 space_name 给空串不报错；
  正常删书流程会连带删除学习记录（外键 CASCADE + 管理端显式清理）。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models
from app.models.enums import EntryType
from app.models.learning import LearningEntry
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import (
    _auth_context,
    _grant_licence,
    _make_space,
    _make_user,
)
from tests.test_stage_p2_1_quiz import _WIPED_TABLES, _app, _client, _ScriptedGateway

_PREFIX = "kbsite_v124_overall"

_OVERALL = "/api/v1/learning/stats/overall"
_HISTORY = "/api/v1/learning/history"

_NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Create a scratch database, run ``alembic upgrade head``, drop it after.

    Yields:
        AsyncIterator[str]: the migrated database's async URL.
    """
    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def session_factory(migrated_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A session factory bound to the migrated scratch database.

    Yields:
        AsyncIterator[async_sessionmaker[AsyncSession]]: factory.
    """
    engine: AsyncEngine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
async def db(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """A session that wipes the rows these tests create afterwards.

    Yields:
        AsyncIterator[AsyncSession]: session for one test.
    """
    from app.db.base import Base

    async with session_factory() as session:
        yield session
    async with session_factory() as cleanup:
        for name in _WIPED_TABLES:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.commit()


async def _quiz_entry(
    session: AsyncSession,
    *,
    user: Any,
    space: Any,
    stem: str,
    correct: bool,
    minutes_ago: float = 0.0,
    selected: int | None = None,
    entry_type: EntryType = EntryType.QUIZ,
    deleted: bool = False,
) -> LearningEntry:
    """Seed one quiz-shaped learning entry with a controlled timestamp.

    created_at 只有 server_default now()（ORM 传值被 INSERT 省略），所以
    flush 后显式 UPDATE 再 commit——与 test_mastery_weights 的既有做法一致。
    """
    row = LearningEntry(
        user_id=user.id,
        space_id=space.id,
        chapter="01-测试章",
        entry_type=entry_type,
        concept_name="测试概念",
        payload={
            "stem": stem,
            "question_index": 1,
            "selected_index": selected if selected is not None else (0 if correct else 1),
            "correct_index": 0,
            "is_correct": correct,
            "difficulty": "easy",
            "session_type": "diagnostic",
        },
        deleted_at=_NOW if deleted else None,
    )
    session.add(row)
    await session.flush()
    await session.execute(
        update(LearningEntry)
        .where(LearningEntry.id == row.id)
        .values(created_at=_NOW - timedelta(minutes=minutes_ago))
    )
    await session.commit()
    await session.refresh(row)
    return row


async def _reader_with_client(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> tuple[Any, Any]:
    """Seed a licensed reader and build the learning-only test client."""
    user = await _make_user(db, email=f"v124-{uuid.uuid4().hex[:8]}@example.com")
    await _grant_licence(db, user)
    app = _app(_ScriptedGateway(), session_factory, _auth_context(user))
    await db.commit()
    return user, _client(app)


# ---------------------------------------------------------------------------
# /learning/stats/overall
# ---------------------------------------------------------------------------


async def test_overall_empty_user_returns_zeros(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """无任何作答 → 全 0，accuracy=0（不是 None/null）。"""
    _user, client = await _reader_with_client(db, session_factory)
    response = await client.get(_OVERALL)
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"] == {"answered": 0, "correct": 0, "wrong": 0, "accuracy": 0}


async def test_overall_accumulates_across_books(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """两本书的作答合并累计；accuracy 为百分数、一位小数（与按书统计同口径）。

    A 书 2 对 1 错 + B 书 0 对 2 错 → 5 答 2 对 3 错，accuracy=40.0。
    """
    user, client = await _reader_with_client(db, session_factory)
    space_a = await _make_space(db, slug="ov-book-a", name="氧化还原")
    space_b = await _make_space(db, slug="ov-book-b", name="电化学")
    await _quiz_entry(db, user=user, space=space_a, stem="A1", correct=True, minutes_ago=50)
    await _quiz_entry(db, user=user, space=space_a, stem="A2", correct=True, minutes_ago=40)
    await _quiz_entry(db, user=user, space=space_a, stem="A3", correct=False, minutes_ago=30)
    await _quiz_entry(db, user=user, space=space_b, stem="B1", correct=False, minutes_ago=20)
    await _quiz_entry(db, user=user, space=space_b, stem="B2", correct=False, minutes_ago=10)

    response = await client.get(_OVERALL)
    assert response.status_code == 200
    assert response.json()["data"] == {
        "answered": 5,
        "correct": 2,
        "wrong": 3,
        "accuracy": 40.0,
    }


async def test_overall_accuracy_is_percentage_rounded_to_one_decimal(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """1 对 2 错 → 33.3（百分数 round 1 位；不是 0.333 比例，也不是 33.33）。"""
    user, client = await _reader_with_client(db, session_factory)
    space = await _make_space(db, slug="ov-round", name="舍入书")
    await _quiz_entry(db, user=user, space=space, stem="R1", correct=True, minutes_ago=3)
    await _quiz_entry(db, user=user, space=space, stem="R2", correct=False, minutes_ago=2)
    await _quiz_entry(db, user=user, space=space, stem="R3", correct=False, minutes_ago=1)
    data = (await client.get(_OVERALL)).json()["data"]
    assert data["answered"] == 3 and data["correct"] == 1 and data["wrong"] == 2
    assert data["accuracy"] == 33.3


async def test_overall_is_scoped_to_current_user(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """另一用户同书的作答不得混入（C3：只统计当前用户）。"""
    user, client = await _reader_with_client(db, session_factory)
    space = await _make_space(db, slug="ov-iso", name="隔离书")
    await _quiz_entry(db, user=user, space=space, stem="MINE", correct=False)
    other = await _make_user(db, email=f"v124-other-{uuid.uuid4().hex[:8]}@example.com")
    await _grant_licence(db, other)
    await _quiz_entry(db, user=other, space=space, stem="OTHER", correct=True)
    await db.commit()

    data = (await client.get(_OVERALL)).json()["data"]
    assert data == {"answered": 1, "correct": 0, "wrong": 1, "accuracy": 0.0}


async def test_overall_excludes_non_quiz_and_soft_deleted_rows(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """weakness / feynman_pass / widget_quiz 不是「作答」；逻辑删除行不计（v1.9 D3）。"""
    user, client = await _reader_with_client(db, session_factory)
    space = await _make_space(db, slug="ov-types", name="类型书")
    await _quiz_entry(db, user=user, space=space, stem="Q1", correct=True)
    await _quiz_entry(db, user=user, space=space, stem="Q2", correct=False)
    # 非 quiz 类型：不进「累计作答」。
    for extra_type in (EntryType.WEAKNESS, EntryType.FEYNMAN_PASS, EntryType.WIDGET_QUIZ):
        await _quiz_entry(
            db, user=user, space=space, stem=f"X-{extra_type.value}",
            correct=True, entry_type=extra_type,
        )
    # 逻辑删除的 quiz 行：对所有读者查询不可见。
    await _quiz_entry(db, user=user, space=space, stem="DELETED", correct=True, deleted=True)

    data = (await client.get(_OVERALL)).json()["data"]
    assert data == {"answered": 2, "correct": 1, "wrong": 1, "accuracy": 50.0}


async def test_overall_requires_login(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """未登录 → 401（鉴权依赖与既有 learning 端点一致）。"""
    from fastapi import FastAPI

    from app.api.v1 import learning as learning_api
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)
    application.include_router(learning_api.router, prefix="/api/v1")
    client = _client(application)
    assert (await client.get(_OVERALL)).status_code == 401
    assert (await client.get(_HISTORY)).status_code == 401


# ---------------------------------------------------------------------------
# /learning/history
# ---------------------------------------------------------------------------


async def test_history_empty_user(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """无历史 → items 空、total 0。"""
    _user, client = await _reader_with_client(db, session_factory)
    response = await client.get(_HISTORY)
    assert response.status_code == 200
    assert response.json()["data"] == {"items": [], "total": 0}


async def test_history_shape_order_and_cross_book(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """跨书合流、时间倒序；每条六字段来自真实存储（payload.stem/selected_index 等）。"""
    user, client = await _reader_with_client(db, session_factory)
    space_a = await _make_space(db, slug="hi-book-a", name="书甲")
    space_b = await _make_space(db, slug="hi-book-b", name="书乙")
    old = await _quiz_entry(
        db, user=user, space=space_a, stem="最旧题干", correct=True, minutes_ago=30, selected=0
    )
    mid = await _quiz_entry(
        db, user=user, space=space_b, stem="中间题干", correct=False, minutes_ago=20, selected=2
    )
    new = await _quiz_entry(
        db, user=user, space=space_a, stem="最新题干", correct=True, minutes_ago=10, selected=0
    )

    response = await client.get(_HISTORY)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 3
    items = data["items"]
    assert [item["id"] for item in items] == [str(new.id), str(mid.id), str(old.id)]
    assert [item["space_name"] for item in items] == ["书甲", "书乙", "书甲"]
    assert [item["question"] for item in items] == ["最新题干", "中间题干", "最旧题干"]
    assert [item["correct"] for item in items] == [True, False, True]
    for item in items:
        assert set(item) == {
            "id", "space_name", "question", "user_answer", "correct", "created_at",
        }
        assert isinstance(item["user_answer"], str)
        # ISO8601：可被 fromisoformat 解析且带时区。
        parsed = datetime.fromisoformat(item["created_at"])
        assert parsed.tzinfo is not None
    assert items[1]["created_at"] == mid.created_at.isoformat()


async def test_history_user_answer_reflects_selection(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """user_answer 由真实 payload 推导：未作答(None)给空串；不同选择给不同文本。"""
    user, client = await _reader_with_client(db, session_factory)
    space = await _make_space(db, slug="hi-ans", name="作答书")
    await _quiz_entry(db, user=user, space=space, stem="答对", correct=True, selected=0)
    wrong = await _quiz_entry(
        db, user=user, space=space, stem="答错", correct=False, selected=2, minutes_ago=1
    )
    unanswered = LearningEntry(
        user_id=user.id,
        space_id=space.id,
        chapter="01-测试章",
        entry_type=EntryType.QUIZ,
        concept_name="测试概念",
        payload={
            "stem": "未作答",
            "question_index": 1,
            "selected_index": None,
            "correct_index": 0,
            "is_correct": False,
            "difficulty": "easy",
            "session_type": "diagnostic",
        },
    )
    db.add(unanswered)
    await db.commit()

    data = (await client.get(_HISTORY)).json()["data"]
    by_question = {item["question"]: item for item in data["items"]}
    assert by_question["未作答"]["user_answer"] == ""
    assert by_question["答对"]["user_answer"] != by_question["答错"]["user_answer"]
    assert "2" in by_question["答错"]["user_answer"] or "C" in by_question["答错"]["user_answer"]
    assert wrong.payload["selected_index"] == 2


async def test_history_pagination_and_total(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """page/page_size 生效；total 是全量数不随分页变；第二页接续倒序。"""
    user, client = await _reader_with_client(db, session_factory)
    space = await _make_space(db, slug="hi-page", name="分页书")
    rows = [
        await _quiz_entry(
            db, user=user, space=space, stem=f"题干{i}", correct=i % 2 == 0,
            minutes_ago=100 - i,
        )
        for i in range(5)
    ]
    newest_first = [str(r.id) for r in reversed(rows)]

    page1 = (await client.get(_HISTORY, params={"page": 1, "page_size": 2})).json()["data"]
    assert page1["total"] == 5
    assert [item["id"] for item in page1["items"]] == newest_first[:2]
    page2 = (await client.get(_HISTORY, params={"page": 2, "page_size": 2})).json()["data"]
    assert page2["total"] == 5
    assert [item["id"] for item in page2["items"]] == newest_first[2:4]
    page3 = (await client.get(_HISTORY, params={"page": 3, "page_size": 2})).json()["data"]
    assert [item["id"] for item in page3["items"]] == newest_first[4:]
    beyond = (await client.get(_HISTORY, params={"page": 9, "page_size": 2})).json()["data"]
    assert beyond["items"] == [] and beyond["total"] == 5


async def test_history_page_size_capped_at_100(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """page_size>100 → 400（项目统一校验错误形状）；=100 合法。"""
    _user, client = await _reader_with_client(db, session_factory)
    assert (await client.get(_HISTORY, params={"page_size": 101})).status_code == 400
    assert (await client.get(_HISTORY, params={"page_size": 100})).status_code == 200
    assert (await client.get(_HISTORY, params={"page_size": 0})).status_code == 400
    assert (await client.get(_HISTORY, params={"page": 0})).status_code == 400


async def test_history_is_scoped_to_current_user(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """他人作答不出现在我的历史里（C3）。"""
    user, client = await _reader_with_client(db, session_factory)
    space = await _make_space(db, slug="hi-iso", name="隔离书")
    mine = await _quiz_entry(db, user=user, space=space, stem="我的题", correct=True)
    other = await _make_user(db, email=f"v124-hiso-{uuid.uuid4().hex[:8]}@example.com")
    await _grant_licence(db, other)
    await _quiz_entry(db, user=other, space=space, stem="他人的题", correct=False)
    await db.commit()

    data = (await client.get(_HISTORY)).json()["data"]
    assert data["total"] == 1
    assert data["items"][0]["id"] == str(mine.id)
    assert data["items"][0]["question"] == "我的题"


async def test_history_missing_space_gives_empty_name_not_error(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """书行缺失时 space_name 为空串、端点不报错（防御性 LEFT JOIN）。

    正常删书会连带清掉学习记录（CASCADE 触发器挂在 spaces 表上）；这里用超级
    用户把本会话设为 replica 角色（禁用全部外键触发器），只删 spaces 行，构造
    「记录还在、书没了」的异常残留场景，用后立刻恢复 origin。
    """
    from sqlalchemy import text

    user, client = await _reader_with_client(db, session_factory)
    space = await _make_space(db, slug="hi-gone", name="将被删的书")
    kept = await _quiz_entry(db, user=user, space=space, stem="孤儿题干", correct=True)
    await db.commit()

    await db.execute(text("SET session_replication_role = replica"))
    try:
        await db.execute(delete(app.models.Space).where(app.models.Space.id == space.id))
        await db.commit()
    finally:
        await db.execute(text("SET session_replication_role = origin"))
        await db.commit()

    response = await client.get(_HISTORY)
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["total"] == 1
    assert data["items"][0]["id"] == str(kept.id)
    assert data["items"][0]["space_name"] == ""
    # 统计不受书缺失影响（learning_entries 自身仍是事实来源）。
    overall = (await client.get(_OVERALL)).json()["data"]
    assert overall["answered"] == 1


async def test_history_excludes_non_quiz_and_soft_deleted(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """历史只列 quiz 作答；weakness/feynman/widget 与逻辑删除行不进列表。"""
    user, client = await _reader_with_client(db, session_factory)
    space = await _make_space(db, slug="hi-types", name="类型书")
    await _quiz_entry(db, user=user, space=space, stem="正常题", correct=True)
    await _quiz_entry(
        db, user=user, space=space, stem="弱项", correct=False, entry_type=EntryType.WEAKNESS
    )
    await _quiz_entry(
        db, user=user, space=space, stem="组件题", correct=True, entry_type=EntryType.WIDGET_QUIZ
    )
    await _quiz_entry(db, user=user, space=space, stem="已删题", correct=True, deleted=True)

    data = (await client.get(_HISTORY)).json()["data"]
    assert data["total"] == 1
    assert data["items"][0]["question"] == "正常题"


async def test_history_tolerates_legacy_payload_without_selection(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """老数据 payload 缺 stem/selected_index → 空串兜底，不 500。"""
    user, client = await _reader_with_client(db, session_factory)
    space = await _make_space(db, slug="hi-legacy", name="老数据书")
    row = LearningEntry(
        user_id=user.id,
        space_id=space.id,
        chapter=None,
        entry_type=EntryType.QUIZ,
        concept_name="老概念",
        payload={"is_correct": False},
    )
    db.add(row)
    await db.commit()

    response = await client.get(_HISTORY)
    assert response.status_code == 200
    item = response.json()["data"]["items"][0]
    assert item["question"] == ""
    assert item["user_answer"] == ""
    assert item["correct"] is False
