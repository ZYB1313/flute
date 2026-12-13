"""v2.0.2 需求2：AI 上下文防溢出（先红后绿）。

钉死四件事：

* **query 硬顶**：超长提问（请求体允许 8000 字符，中文≈8000 token）发往模型前
  被裁到 _QUERY_MAX_TOKENS，带省略标记；台账仍记原文（审计与防溢出分离）。
* **可配正文硬顶**：管理员把问答/费曼/命题正文配成超长文本时，读取即截断；
  受保护后缀（安全底线/收尾契约/输出契约）恒追加、一个字不少。
* **费曼讲述硬顶**：超长 user_text 拼进轮指令前被裁；收尾判定依据（问答记录）
  不被挤光。
* **组装器语义不变**：正常长度输入逐字不动；「query/system 永不裁」的预算下限
  保证（test_rag_context 既有门禁）不被本次改动破坏。

全 Mock：假网关记录 messages，不烧真实 token。夹具复用 v126 的真迁移库模式。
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
from app.models.site_config import SiteConfig
from app.services.config_service import set_config
from app.services.rag_context import (
    CHAT_CONTEXT_BUDGET_TOKENS,
    estimate_tokens,
    truncate_to_tokens,
)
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

_SEED_KEYS = (
    "ai_feynman_system_prompt",
    "ai_quiz_system_prompt",
    "ai_chat_system_prompt",
)


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database with ``alembic upgrade head`` (module-scoped)."""
    admin, name, url = build_migrated_url("kbsite_v202_overflow")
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
    """Session that wipes test rows and clears the three prompt keys."""
    from app.db.base import Base

    async with session_factory() as session:
        yield session
    async with session_factory() as cleanup:
        for name in _WIPED_TABLES:
            await cleanup.execute(delete(Base.metadata.tables[name]))
        await cleanup.execute(delete(SiteConfig).where(SiteConfig.key.in_(_SEED_KEYS)))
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
    user = await _make_user(db, email=f"v202o-{uuid.uuid4().hex[:8]}@example.com")
    await _grant_licence(db, user)
    gateway = gateway if gateway is not None else _ScriptedGateway(scripts=scripts)
    client = _client(_app(gateway, session_factory, _auth_context(user)))
    await db.commit()
    return client, gateway


class _ChatGateway(_ScriptedGateway):
    """问答分支多传 enable_search，吞掉后复用脚本播放与 (mode, messages) 记录。"""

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


# ---------------------------------------------------------------------------
# 纯函数：truncate_to_tokens
# ---------------------------------------------------------------------------


def test_truncate_to_tokens_keeps_short_text_verbatim() -> None:
    """本就塞得下的文本逐字返回，不加省略号。"""
    assert truncate_to_tokens("短问题", 100) == "短问题"


def test_truncate_to_tokens_cuts_long_text_with_mark() -> None:
    """超长中文截到上限内，带省略标记。"""
    text = "极限" * 1000  # ≈2000 token
    out = truncate_to_tokens(text, 400)
    assert estimate_tokens(out) <= 400
    assert out.endswith("…")
    assert text.startswith(out[:-1])


def test_truncate_to_tokens_zero_room_yields_empty() -> None:
    """上限不足一个省略号时返回空串（与组装器内部 _truncate 同语义）。"""
    assert truncate_to_tokens("任意", 0) == ""


# ---------------------------------------------------------------------------
# 问答：query 硬顶 + 台账原文
# ---------------------------------------------------------------------------


async def test_chat_overlong_query_trimmed_before_model(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """8000 字符中文提问 → 发往模型的 query ≤ 硬顶，且带省略标记。"""
    client, gateway = await _setup(db, session_factory, gateway=_ChatGateway())
    long_query = "epsilon 极限定义是什么" * 800  # 远超 8000 字符会被 422，取 7900
    long_query = long_query[:7900]
    async with client:
        resp = await client.post(
            _CHAT.format(slug="book-a"),
            json={"messages": [{"role": "user", "content": long_query}]},
        )
        assert resp.status_code == 200, resp.text
    sent_query = gateway.calls[0][1][-1]["content"]
    assert estimate_tokens(sent_query) <= ai_api._QUERY_MAX_TOKENS
    assert sent_query.endswith("…")
    assert long_query.startswith(sent_query[:-1])


async def test_chat_overlong_query_ledger_keeps_original(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """台账记原文：审计要看到用户真实发了什么，截断只作用于模型侧。"""
    from app.models.ai_message import AiUserMessage

    client, _gateway = await _setup(db, session_factory, gateway=_ChatGateway())
    long_query = ("极限" * 2000)[:7900]
    async with client:
        resp = await client.post(
            _CHAT.format(slug="book-a"),
            json={"messages": [{"role": "user", "content": long_query}]},
        )
        assert resp.status_code == 200, resp.text
    rows = (
        (await db.execute(select(AiUserMessage).where(AiUserMessage.mode == "chat")))
        .scalars()
        .all()
    )
    assert any(row.content == long_query for row in rows), "台账未记原文"


async def test_chat_normal_query_verbatim(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """正常长度提问逐字不动（正对照：防把截断写成无条件砍）。"""
    client, gateway = await _setup(db, session_factory, gateway=_ChatGateway())
    async with client:
        resp = await client.post(
            _CHAT.format(slug="book-a"),
            json={"messages": [{"role": "user", "content": "epsilon 是什么"}]},
        )
        assert resp.status_code == 200, resp.text
    assert gateway.calls[0][1][-1]["content"] == "epsilon 是什么"


async def test_chat_total_context_within_budget_with_long_query(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """超长提问 + 检索命中时，发往模型的总 token 不撑破 900 预算。"""
    client, gateway = await _setup(db, session_factory, gateway=_ChatGateway())
    long_query = ("数列极限的 epsilon 定义是什么" * 300)[:7900]
    async with client:
        resp = await client.post(
            _CHAT.format(slug="book-a"),
            json={"messages": [{"role": "user", "content": long_query}]},
        )
        assert resp.status_code == 200, resp.text
    total = sum(estimate_tokens(m["content"]) for m in gateway.calls[0][1])
    assert total <= CHAT_CONTEXT_BUDGET_TOKENS


# ---------------------------------------------------------------------------
# 问答：可配正文硬顶 + 安全守卫恒在
# ---------------------------------------------------------------------------


async def test_chat_overlong_configured_prompt_trimmed_guard_intact(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """管理员配 15000 字正文 → 截到硬顶；B1-B5 安全底线一个字不少。"""
    await set_config(db, "ai_chat_system_prompt", "提示词正文。" * 2500)
    await db.commit()
    client, gateway = await _setup(db, session_factory, gateway=_ChatGateway())
    async with client:
        resp = await client.post(
            _CHAT.format(slug="book-a"),
            json={"messages": [{"role": "user", "content": "epsilon 是什么"}]},
        )
        assert resp.status_code == 200, resp.text
    system = gateway.calls[0][1][0]["content"]
    assert ai_api.CHAT_SAFETY_GUARD in system, "安全底线守卫被截掉"
    base = system.split(ai_api.CHAT_SAFETY_GUARD)[0]
    assert estimate_tokens(base) <= ai_api._CHAT_CONFIGURED_PROMPT_MAX_TOKENS + 2
    assert system.startswith("提示词正文。")


# ---------------------------------------------------------------------------
# 费曼：讲述硬顶 + 可配正文硬顶 + 收尾契约恒在
# ---------------------------------------------------------------------------


async def test_feynman_overlong_user_text_trimmed_in_instruction(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """7900 字讲述 → 轮指令里的讲述 ≤ 硬顶，带省略标记。"""
    client, gateway = await _setup(db, session_factory)
    long_text = ("极限就是无限接近" * 1000)[:7900]
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "极限与连续", "turn_index": 2, "user_text": long_text},
        )
        assert resp.status_code == 200, resp.text
    instruction = gateway.calls[0][1][-1]["content"]
    assert "我的回答是：" in instruction
    told = instruction.split("我的回答是：")[1].split("\n")[0]
    assert estimate_tokens(told) <= feynman_api._FEYNMAN_USER_TEXT_MAX_TOKENS
    assert told.endswith("…")


async def test_feynman_normal_user_text_verbatim(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """正常讲述逐字不动（正对照）。"""
    client, gateway = await _setup(db, session_factory)
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "极限与连续", "turn_index": 2, "user_text": "极限就是无限接近"},
        )
        assert resp.status_code == 200, resp.text
    assert "我的回答是：极限就是无限接近\n" in gateway.calls[0][1][-1]["content"]


async def test_feynman_overlong_configured_prompt_trimmed_guard_intact(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """管理员配 15000 字费曼正文 → 截到硬顶；收尾契约/档位段恒在。"""
    from app.services.feynman_service import GUIDE_BLOCKS

    await set_config(db, "ai_feynman_system_prompt", "费曼正文。" * 3000)
    await db.commit()
    client, gateway = await _setup(db, session_factory)
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "极限与连续", "turn_index": 1, "user_text": ""},
        )
        assert resp.status_code == 200, resp.text
    system = gateway.calls[0][1][0]["content"]
    assert "系统保护" in system, "收尾契约守卫被截掉"
    assert GUIDE_BLOCKS["exam"] in system, "档位段丢失"
    for needle in ("weaknesses", "concept_name", "severity", "passed"):
        assert needle in system, f"守卫缺收尾契约字段：{needle}"
    base = system.split(GUIDE_BLOCKS["exam"])[0]
    assert estimate_tokens(base) <= feynman_api._FEYNMAN_CONFIGURED_PROMPT_MAX_TOKENS + 2


# ---------------------------------------------------------------------------
# 命题：可配正文硬顶 + 输出契约恒在
# ---------------------------------------------------------------------------


async def test_quiz_overlong_configured_prompt_trimmed_guard_intact(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """管理员配 15000 字命题正文 → 截到硬顶；JSON 输出契约恒追加。"""
    await set_config(db, "ai_quiz_system_prompt", "命题正文。" * 3000)
    await db.commit()
    client, gateway = await _setup(db, session_factory, scripts=[_delta_events(_quiz_json())])
    async with client:
        resp = await client.post(
            _QUIZ.format(slug="book-a"),
            json={"session_type": "diagnostic", "chapter": "极限与连续"},
        )
        assert resp.status_code == 200, resp.text
    system = gateway.calls[0][1][0]["content"]
    assert "系统保护" in system, "输出契约守卫被截掉"
    for needle in ("questions", "correct_index", "恰好 4"):
        assert needle in system, f"守卫缺输出契约要素：{needle}"
    base = system.split("【系统保护")[0]
    assert estimate_tokens(base) <= quiz_api._QUIZ_CONFIGURED_PROMPT_MAX_TOKENS + 2
