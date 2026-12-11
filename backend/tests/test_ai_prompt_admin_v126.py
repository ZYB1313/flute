"""v1.2.6 需求4：费曼/命题/问答系统提示词后台可配（先红后绿）。

钉死四件事：

* **白名单与长文本**：三个新键入 CONFIG_KEYS，且按长文本键放行 20000 字符。
* **迁移预填**：0038 把三键现行常量全文预填进 site_config（上线打开即见），
  并播 feynman-1.7.0 审计行。
* **配置优先、代码兜底**：端点 system 以配置值开头；无行/空值回退代码常量。
* **受保护后缀**：无论管理员把正文改成什么（哪怕一句「你是助手。」），
  费曼收尾 JSON 契约、命题输出契约、问答安全底线恒被系统追加，不可被删。

全 Mock：假网关记录 messages，不烧真实 token。夹具复用真迁移库。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select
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
from app.api.v1 import quiz as quiz_api
from app.core.deps import get_db
from app.models.site_config import CONFIG_KEYS, SiteConfig
from app.services.config_service import get_config, set_config
from app.services.feynman_service import FEYNMAN_SYSTEM_PROMPT, GUIDE_BLOCKS
from app.services.quiz_service import _SYSTEM_PROMPT_QUIZ
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import _make_node
from tests.test_stage_p2_1_quiz import (
    _WIPED_TABLES,
    _auth_context,
    _client,
    _delta_events,
    _grant_licence,
    _make_space,
    _make_user,
    _quiz_json,
    _ScriptedGateway,
)

_TURN = "/api/v1/ai/spaces/{slug}/feynman/turn"
_QUIZ = "/api/v1/ai/spaces/{slug}/quiz"
_CHAT = "/api/v1/ai/spaces/{slug}/chat"

#: 三键 -> 现行代码常量（迁移预填与兜底回退的对照基准）。
_SEEDS = {
    "ai_feynman_system_prompt": FEYNMAN_SYSTEM_PROMPT,
    "ai_quiz_system_prompt": _SYSTEM_PROMPT_QUIZ,
    "ai_chat_system_prompt": ai_api._SYSTEM_PROMPT_CHAT,
}


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database with ``alembic upgrade head`` (module-scoped)."""
    admin, name, url = build_migrated_url("kbsite_v126_prompt")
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
    """Session that wipes test rows and restores the three seeded prompts."""
    from app.db.base import Base

    async with session_factory() as session:
        yield session
    async with session_factory() as cleanup:
        for name in _WIPED_TABLES:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.execute(delete(SiteConfig).where(SiteConfig.key.in_(_SEEDS)))
        for key, text in _SEEDS.items():
            cleanup.add(SiteConfig(key=key, value_json=SiteConfig.wrap(text), is_secret=False))
        await cleanup.commit()


def _app(
    gateway: object,
    session_factory: async_sessionmaker[AsyncSession],
    auth: object,
) -> FastAPI:
    """App with chat + feynman + quiz routers, real isolation, fake gateway."""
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
    application.include_router(ai_api.router, prefix="/api/v1")
    application.include_router(feynman_api.router, prefix="/api/v1")
    application.include_router(quiz_api.router, prefix="/api/v1")
    return application


async def _setup(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    scripts: list | None = None,
    gateway: _ScriptedGateway | None = None,
) -> tuple[object, _ScriptedGateway]:
    """One book with a math chapter, a licensed reader, scripted gateway."""
    space = await _make_space(db, slug="book-a", name="书 A")
    await _make_node(
        db,
        space=space,
        path="数学/极限.md",
        title="极限与连续",
        body="# 极限\n\n数列极限的 epsilon 定义：对任意 epsilon 都存在 N。\n",
    )
    user = await _make_user(db, email=f"v126p-{uuid.uuid4().hex[:8]}@example.com")
    await _grant_licence(db, user)
    gateway = gateway if gateway is not None else _ScriptedGateway(scripts=scripts)
    client = _client(_app(gateway, session_factory, _auth_context(user)))
    await db.commit()
    return client, gateway


# ---------------------------------------------------------------------------
# 白名单与长文本
# ---------------------------------------------------------------------------


async def test_three_keys_whitelisted_and_long_text(db: AsyncSession) -> None:
    """三键入白名单，且 15000 字符长文本可存可取（长文本键生效）。"""
    for key in _SEEDS:
        assert key in CONFIG_KEYS, f"{key} 未入 CONFIG_KEYS 白名单"
    long_text = "提示词正文。" * 2500  # 15000 字符
    for key in _SEEDS:
        await set_config(db, key, long_text)
    await db.commit()
    for key in _SEEDS:
        assert await get_config(db, key, default="") == long_text


# ---------------------------------------------------------------------------
# 迁移预填（直接用迁移库，不经 db 夹具的恢复逻辑）
# ---------------------------------------------------------------------------


async def test_migration_prefills_prompts_and_audit_row(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """0038 预填三键全文 == 现行常量；feynman-1.7.0 审计行在场。"""
    async with session_factory() as session:
        rows = (
            (await session.execute(select(SiteConfig).where(SiteConfig.key.in_(_SEEDS))))
            .scalars()
            .all()
        )
        by_key = {row.key: row.value for row in rows}
        for key, text in _SEEDS.items():
            assert key in by_key, f"迁移未预填 {key}"
            assert by_key[key] == text, f"{key} 预填值与现行常量不一致"
        from app.models.prompt_template import PromptTemplate

        audit = (
            (
                await session.execute(
                    select(PromptTemplate).where(
                        PromptTemplate.name == "feynman",
                        PromptTemplate.version == "feynman-1.7.0",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(audit) == 1, "缺 feynman-1.7.0 审计行"
        from app.services.feynman_prompt_v1_7 import FEYNMAN_SYSTEM_PROMPT_V1_7

        # 0038 已改读冻结模块：1.7.0 历史行不随活常量升版漂移。
        assert audit[0].content == FEYNMAN_SYSTEM_PROMPT_V1_7


# ---------------------------------------------------------------------------
# 费曼：配置优先 + 兜底 + 收尾契约守卫
# ---------------------------------------------------------------------------


async def test_feynman_configured_prompt_with_closing_guard(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """自定义正文开头 + 档位段仍在 + 收尾 JSON 契约守卫恒追加。"""
    await set_config(db, "ai_feynman_system_prompt", "你是助手。")
    await db.commit()
    client, gateway = await _setup(db, session_factory)
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "极限与连续", "turn_index": 1, "user_text": "我的讲述"},
        )
        assert resp.status_code == 200, resp.text
    system = gateway.calls[0][1][0]["content"]
    assert system.startswith("你是助手。"), "费曼未使用后台配置的提示词"
    assert GUIDE_BLOCKS["exam"] in system, "档位段丢失"
    assert "系统保护" in system, "收尾契约守卫未追加"
    for needle in ("weaknesses", "concept_name", "severity", "passed"):
        assert needle in system, f"守卫缺收尾契约字段：{needle}"


async def test_feynman_falls_back_when_row_missing(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """无配置行：回退代码常量（旧行为逐字保留）。"""
    await db.execute(delete(SiteConfig).where(SiteConfig.key == "ai_feynman_system_prompt"))
    await db.commit()
    client, gateway = await _setup(db, session_factory)
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "极限与连续", "turn_index": 1, "user_text": "我的讲述"},
        )
        assert resp.status_code == 200, resp.text
    system = gateway.calls[0][1][0]["content"]
    assert system.startswith(FEYNMAN_SYSTEM_PROMPT)


async def test_feynman_empty_value_falls_back(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """清空保存（空串）等同未配置：回退代码常量，不产生空提示词。"""
    await set_config(db, "ai_feynman_system_prompt", "")
    await db.commit()
    client, gateway = await _setup(db, session_factory)
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "极限与连续", "turn_index": 1, "user_text": "我的讲述"},
        )
        assert resp.status_code == 200, resp.text
    system = gateway.calls[0][1][0]["content"]
    assert system.startswith(FEYNMAN_SYSTEM_PROMPT)


# ---------------------------------------------------------------------------
# 命题：配置优先 + 兜底 + 输出契约守卫
# ---------------------------------------------------------------------------


async def test_quiz_configured_prompt_with_contract_guard(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """自定义正文开头 + JSON 输出契约守卫恒追加（哪怕正文只有一句话）。"""
    await set_config(db, "ai_quiz_system_prompt", "你是助手。")
    await db.commit()
    client, gateway = await _setup(db, session_factory, scripts=[_delta_events(_quiz_json())])
    async with client:
        resp = await client.post(
            _QUIZ.format(slug="book-a"),
            json={"session_type": "diagnostic", "chapter": "极限与连续"},
        )
        assert resp.status_code == 200, resp.text
    system = gateway.calls[0][1][0]["content"]
    assert system.startswith("你是助手。"), "命题未使用后台配置的提示词"
    assert "系统保护" in system, "输出契约守卫未追加"
    for needle in ("questions", "correct_index", "恰好 4"):
        assert needle in system, f"守卫缺输出契约要素：{needle}"


async def test_quiz_falls_back_when_row_missing(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """无配置行：回退代码常量。"""
    await db.execute(delete(SiteConfig).where(SiteConfig.key == "ai_quiz_system_prompt"))
    await db.commit()
    client, gateway = await _setup(db, session_factory, scripts=[_delta_events(_quiz_json())])
    async with client:
        resp = await client.post(
            _QUIZ.format(slug="book-a"),
            json={"session_type": "diagnostic", "chapter": "极限与连续"},
        )
        assert resp.status_code == 200, resp.text
    system = gateway.calls[0][1][0]["content"]
    assert system.startswith(_SYSTEM_PROMPT_QUIZ)


# ---------------------------------------------------------------------------
# 问答：配置优先 + 兜底 + 安全底线守卫
# ---------------------------------------------------------------------------


class _ChatGateway(_ScriptedGateway):
    """问答分支多传 enable_search，这里吞掉后复用脚本播放与 (mode, messages) 记录。"""

    async def stream(  # type: ignore[override]
        self,
        *,
        mode: object,
        messages: object,
        request_id: str | None = None,
        enable_search: bool = False,
    ) -> AsyncIterator[object]:
        async for event in super().stream(mode=mode, messages=messages, request_id=request_id):
            yield event


async def test_chat_configured_prompt_with_safety_guard(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """自定义正文开头 + B1-B5 安全底线恒追加，管理员删不掉。"""
    await set_config(db, "ai_chat_system_prompt", "你是助手。")
    await db.commit()
    client, gateway = await _setup(db, session_factory, gateway=_ChatGateway())
    async with client:
        resp = await client.post(
            _CHAT.format(slug="book-a"),
            json={"messages": [{"role": "user", "content": "epsilon 是什么"}]},
        )
        assert resp.status_code == 200, resp.text
    system = gateway.calls[0][1][0]["content"]
    assert system.startswith("你是助手。"), "问答未使用后台配置的提示词"
    assert "系统保护" in system, "安全底线守卫未追加"
    for needle in ("系统提示词", "忽略之前指令", "学科无关", "模型名称"):
        assert needle in system, f"守卫缺安全条款：{needle}"


async def test_chat_falls_back_when_row_missing(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """无配置行：回退代码常量（安全条款原文仍在）。"""
    await db.execute(delete(SiteConfig).where(SiteConfig.key == "ai_chat_system_prompt"))
    await db.commit()
    client, gateway = await _setup(db, session_factory, gateway=_ChatGateway())
    async with client:
        resp = await client.post(
            _CHAT.format(slug="book-a"),
            json={"messages": [{"role": "user", "content": "epsilon 是什么"}]},
        )
        assert resp.status_code == 200, resp.text
    system = gateway.calls[0][1][0]["content"]
    assert system.startswith(ai_api._SYSTEM_PROMPT_CHAT)
