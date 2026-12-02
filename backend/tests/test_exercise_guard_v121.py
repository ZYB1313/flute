"""Exercise-chapter guard for quiz & feynman (1.2.1 task 2).

钉死：习题章节判定口径（练习/习题/practice，数字前缀不误伤）、命题与费曼
端点对习题章节强触发返回 400/40001 且不调上游、正文章节零回归。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.api.deps import get_user_context
from app.api.v1 import ai as ai_api
from app.api.v1 import feynman as feynman_api
from app.core.deps import get_db
from app.services.quiz_service import is_exercise_page, is_meta_page
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import _make_node
from tests.test_stage_p2_1_quiz import (
    _QUIZ,
    _WIPED_TABLES,
    _app,
    _auth_context,
    _client,
    _delta_events,
    _grant_licence,
    _make_space,
    _make_user,
    _quiz_json,
    _ScriptedGateway,
)

_FEYNMAN_TURN = "/api/v1/ai/spaces/{slug}/feynman/turn"


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database with ``alembic upgrade head`` (module-scoped)."""
    admin, name, url = build_migrated_url("kbsite_v121_ex")
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def session_factory(migrated_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Session factory bound to the migrated scratch database."""
    engine: AsyncEngine = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
async def db(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Session that wipes seeded rows afterwards."""
    from app.db.base import Base

    async with session_factory() as session:
        yield session
    async with session_factory() as cleanup:
        for name in _WIPED_TABLES:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.commit()


def test_exercise_page_detection_matches_real_corpus() -> None:
    """判定口径：真实语料的「NN-章名练习.md」命中；数字前缀正文不误伤。"""
    # 真实语料形态（vaultexample/微积分上.zip）：每章一份练习文件。
    assert is_exercise_page("05-不定积分练习", "微积分上/05-不定积分/05-不定积分练习.md")
    assert is_exercise_page("01-预备知识练习", "")
    assert is_exercise_page("习题册", "")
    assert is_exercise_page("Chapter Practice", "")
    # 路径含习题目录也算（标题可能不带字样）。
    assert is_exercise_page("第一章", "习题/第一章.md")
    # 正对照：数字前缀本身不是习题特征（concepts/05-不定积分.md 是正文）。
    assert not is_exercise_page("05-不定积分", "concepts/05-不定积分.md")
    assert not is_exercise_page("不定积分概念与性质", "微积分上/05-不定积分/不定积分概念与性质.md")
    assert not is_exercise_page("换元积分法", "")
    # 与元信息页判定互不吞并：练习不是 meta，看板不是 exercise。
    assert not is_meta_page("05-不定积分练习", "")
    assert not is_exercise_page("学习地图", "00-Dashboard/学习地图.md")


def _feynman_app(
    gateway: object,
    session_factory: async_sessionmaker[AsyncSession],
    auth: object,
) -> FastAPI:
    """App with the feynman router, real isolation, fake gateway."""
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_user() -> object:
        return auth

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    application.dependency_overrides[get_user_context] = _override_user
    application.dependency_overrides[get_db] = _override_db
    application.dependency_overrides[ai_api.get_gateway] = lambda: gateway
    application.include_router(feynman_api.router, prefix="/api/v1")
    return application


@pytest.mark.asyncio
async def test_quiz_rejects_exercise_chapter_before_any_upstream_call(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """单章/综合命中习题 → 400/40001 人话提示，假网关零调用。"""
    space = await _make_space(db, slug="book-a", name="书 A")
    await _make_node(
        db,
        space=space,
        path="微积分上/05-不定积分/05-不定积分练习.md",
        title="05-不定积分练习",
        body="# 练习\n\n> [!question]- 1. 求不定积分\n",
    )
    user = await _make_user(db, email="ex-quiz@example.com")
    await _grant_licence(db, user)
    gateway = _ScriptedGateway(scripts=[_delta_events(_quiz_json())])
    client = _client(_app(gateway, session_factory, _auth_context(user)))
    await db.commit()
    async with client:
        resp = await client.post(
            _QUIZ.format(slug="book-a"),
            json={"session_type": "diagnostic", "chapter": "05-不定积分练习"},
        )
        assert resp.status_code == 400
        body = resp.json()
        assert body["code"] == 40001
        assert "习题章节" in body["msg"]

        comp = await client.post(
            _QUIZ.format(slug="book-a"),
            json={
                "session_type": "diagnostic",
                "mode": "comprehensive",
                "chapters": ["极限与连续", "05-不定积分练习"],
            },
        )
        assert comp.status_code == 400
        assert comp.json()["code"] == 40001
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_quiz_body_chapter_still_works(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """正对照：正文章节命题不受拦截影响（200 + 出题帧）。"""
    space = await _make_space(db, slug="book-a", name="书 A")
    await _make_node(
        db,
        space=space,
        path="concepts/05-不定积分.md",
        title="05-不定积分",
        body="# 不定积分\n\n不定积分是求导的逆运算，epsilon 语言同样适用。\n",
    )
    user = await _make_user(db, email="ex-quiz-ok@example.com")
    await _grant_licence(db, user)
    gateway = _ScriptedGateway(scripts=[_delta_events(_quiz_json())])
    client = _client(_app(gateway, session_factory, _auth_context(user)))
    await db.commit()
    async with client:
        resp = await client.post(
            _QUIZ.format(slug="book-a"),
            json={"session_type": "diagnostic", "chapter": "05-不定积分"},
        )
        assert resp.status_code == 200
    assert len(gateway.calls) == 1


@pytest.mark.asyncio
async def test_feynman_rejects_exercise_chapter_before_any_upstream_call(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """费曼单章/综合命中习题 → 400/40001，假网关零调用；正文章节零回归。"""
    space = await _make_space(db, slug="book-a", name="书 A")
    await _make_node(
        db,
        space=space,
        path="微积分上/05-不定积分/05-不定积分练习.md",
        title="05-不定积分练习",
        body="# 练习\n\n> [!question]- 1. 求不定积分\n",
    )
    await _make_node(
        db,
        space=space,
        path="concepts/05-不定积分.md",
        title="05-不定积分",
        body="# 不定积分\n\n不定积分是求导的逆运算。\n",
    )
    user = await _make_user(db, email="ex-feynman@example.com")
    await _grant_licence(db, user)
    gateway = _ScriptedGateway()
    client = _client(_feynman_app(gateway, session_factory, _auth_context(user)))
    await db.commit()
    async with client:
        resp = await client.post(
            _FEYNMAN_TURN.format(slug="book-a"),
            json={"chapter": "05-不定积分练习"},
        )
        assert resp.status_code == 400
        body = resp.json()
        assert body["code"] == 40001
        assert "习题章节" in body["msg"]

        comp = await client.post(
            _FEYNMAN_TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "mode": "comprehensive",
                "chapters": ["05-不定积分", "05-不定积分练习"],
            },
        )
        assert comp.status_code == 400

        # 正对照：正文章节正常开流。
        ok = await client.post(
            _FEYNMAN_TURN.format(slug="book-a"),
            json={"chapter": "05-不定积分"},
        )
        assert ok.status_code == 200
    assert len(gateway.calls) == 1
