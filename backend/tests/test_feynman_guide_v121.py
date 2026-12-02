"""Feynman anti-drift recalibration & dual-guide (1.2.1 tasks 3/4).

钉死：每 N 轮重读校准块拼入 system（N 可调，默认 3）、后续轮指令重申章节、
双档引导段随 guide 字段注入且默认备考复习、档位/校准不破坏收尾契约与预算。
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
from app.core.config import get_settings
from app.core.deps import get_db
from app.services.feynman_service import (
    FEYNMAN_SYSTEM_PROMPT,
    GUIDE_BLOCKS,
    RECALIBRATION_BLOCK,
)
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import _make_node
from tests.test_stage_p2_1_quiz import (
    _WIPED_TABLES,
    _auth_context,
    _client,
    _grant_licence,
    _make_space,
    _make_user,
    _ScriptedGateway,
)

_TURN = "/api/v1/ai/spaces/{slug}/feynman/turn"


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database with ``alembic upgrade head`` (module-scoped)."""
    admin, name, url = build_migrated_url("kbsite_v121_guide")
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


def _app(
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


async def _setup(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> tuple[object, _ScriptedGateway]:
    space = await _make_space(db, slug="book-a", name="书 A")
    await _make_node(
        db,
        space=space,
        path="concepts/05-不定积分.md",
        title="05-不定积分",
        body="# 不定积分\n\n不定积分是求导的逆运算，换元与分部是两大方法。\n",
    )
    user = await _make_user(db, email="guide@example.com")
    await _grant_licence(db, user)
    gateway = _ScriptedGateway()
    client = _client(_app(gateway, session_factory, _auth_context(user)))
    await db.commit()
    return client, gateway


def test_recalibration_period_default_is_three_and_configurable() -> None:
    """默认 3 轮（需求「约 3 轮」），环境变量可调（A13）。"""
    assert get_settings().ai_feynman_recalibrate_every_turns == 3
    from app.core.config import Settings

    assert Settings(ai_feynman_recalibrate_every_turns=1).ai_feynman_recalibrate_every_turns == 1
    with pytest.raises(ValueError):
        Settings(ai_feynman_recalibrate_every_turns=0)


def test_guide_blocks_and_defaults() -> None:
    """双档常量就位：备考复习默认、应试导向措辞；深度探索沿用概念导向。"""
    from app.api.v1.feynman import FeynmanTurnRequest

    req = FeynmanTurnRequest(chapter="05-不定积分")
    assert req.guide == "exam"  # 默认备考复习
    assert "应试" in GUIDE_BLOCKS["exam"]
    assert "方向" in GUIDE_BLOCKS["exam"]
    assert "定理" in GUIDE_BLOCKS["exam"]
    assert "理解概念" in GUIDE_BLOCKS["explore"] or "概念" in GUIDE_BLOCKS["explore"]
    # 档位段独立于基础常量（4000 字节门禁只钉基础）。
    assert GUIDE_BLOCKS["exam"] not in FEYNMAN_SYSTEM_PROMPT
    assert len(FEYNMAN_SYSTEM_PROMPT.encode("utf-8")) < 4000


@pytest.mark.asyncio
async def test_recalibration_block_lands_every_third_turn(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """第 3/6 轮 system 带校准块，第 1/2/4/5 轮不带；每轮都带档位段。"""
    client, gateway = await _setup(db, session_factory)
    async with client:
        for turn in (1, 2, 3, 4, 5, 6):
            resp = await client.post(
                _TURN.format(slug="book-a"),
                json={"chapter": "05-不定积分", "turn_index": turn, "user_text": "我的讲述"},
            )
            assert resp.status_code == 200
    assert len(gateway.calls) == 6
    for index, (_mode, messages) in enumerate(gateway.calls, start=1):
        system = messages[0]["content"]
        assert GUIDE_BLOCKS["exam"] in system, f"第 {index} 轮缺档位段"
        if index % 3 == 0:
            assert RECALIBRATION_BLOCK in system, f"第 {index} 轮应重读校准"
        else:
            assert RECALIBRATION_BLOCK not in system, f"第 {index} 轮不应校准"


@pytest.mark.asyncio
async def test_later_turns_restate_the_chapter_scope(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """后续轮指令重申章节（首轮被历史裁剪丢掉也不越界）。"""
    client, gateway = await _setup(db, session_factory)
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "05-不定积分", "turn_index": 4, "user_text": "我的讲述"},
        )
        assert resp.status_code == 200
    _mode, messages = gateway.calls[0]
    query = messages[-1]["content"]
    assert "章节限定：05-不定积分" in query
    assert "不得越出上述章节" in query


@pytest.mark.asyncio
async def test_explore_guide_switches_the_block(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """guide=explore 注入深度探索段；未知档位 422（extra/enum 校验）。"""
    client, gateway = await _setup(db, session_factory)
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "05-不定积分", "guide": "explore"},
        )
        assert resp.status_code == 200
        bad = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "05-不定积分", "guide": "whatever"},
        )
        # 项目统一把 pydantic 校验错误映射为 400/40001（core/errors.py）。
        assert bad.status_code == 400
        assert bad.json()["code"] == 40001
    system = gateway.calls[0][1][0]["content"]
    assert GUIDE_BLOCKS["explore"] in system
    assert GUIDE_BLOCKS["exam"] not in system
