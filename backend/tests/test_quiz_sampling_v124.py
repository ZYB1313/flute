"""v1.2.4 任务二：_clip 从「最长前缀」改为「全章分段采样」.

根因：旧 _clip 在预算内只保留最长前缀，章节后部（能斯特方程/正负极/电动势等）
永远进不了出题上下文，命题片面。新策略：同样预算内按段落（单段时按等长窗口）
跨章均匀取样拼接，首尾必取，总 token 不超预算。

断言纪律（项目既有教训）：
* 预算断言用**字面量** 900，不引用被测配置常量（自证循环）；
* 测「裁剪」不只断言总量达标，还断言**裁后仍保留章末内容**（旧实现必然红）；
* 均匀性用「与实现细节无关的不变量」（首尾都在、段数够多、间隔有界）表达。
"""

from __future__ import annotations

import asyncio
import itertools
import re
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401  - registers every mapper on Base.metadata
from app.core.config import get_settings
from app.services.quiz_service import _SYSTEM_PROMPT_QUIZ, _clip, assemble_quiz_messages
from app.services.rag_context import estimate_tokens
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import (
    _auth_context,
    _grant_licence,
    _make_node,
    _make_space,
    _make_user,
)
from tests.test_stage_p2_1_quiz import (
    _WIPED_TABLES,
    _app,
    _client,
    _delta_events,
    _quiz_json,
    _ScriptedGateway,
)

_PREFIX = "kbsite_v124_sampling"


def _chapter(paragraphs: int = 24, filler: int = 20) -> str:
    """Build a synthetic chapter: each paragraph opens with a unique marker.

    每段约 40+ token，整章远超任何合理裁剪预算；标记在段首，采样命中该段即可见。
    """
    return "\n\n".join(
        f"段{i:02d}主题句。" + "正文内容" * filler for i in range(paragraphs)
    )


def _marker_indices(text: str) -> list[int]:
    """Extract which paragraph markers survived, in order of appearance."""
    return [int(m) for m in re.findall(r"段(\d{2})主题句", text)]


# ---------------------------------------------------------------------------
# 单元：_clip 的采样行为
# ---------------------------------------------------------------------------


def test_clip_short_text_returned_verbatim() -> None:
    """塞得下 → 原样返回，不加省略号（旧契约保持）。"""
    text = "短章节：氧化数与还原剂。"
    assert _clip(text, 500) == text


def test_clip_empty_or_nonpositive_budget() -> None:
    """空文本 / 非正预算 → 空串（旧契约保持）。"""
    assert _clip("", 100) == ""
    assert _clip("任意正文", 0) == ""
    assert _clip("任意正文", -3) == ""


def test_clip_long_chapter_keeps_head_middle_and_tail() -> None:
    """长章裁剪后：首段、中段、**末段**都在（旧前缀实现末段必丢 → 红）。"""
    text = _chapter(paragraphs=24)
    assert estimate_tokens(text) > 200  # 前提：确实超预算
    clipped = _clip(text, 200)
    assert estimate_tokens(clipped) <= 200
    indices = _marker_indices(clipped)
    assert 0 in indices, "章首内容丢失"
    assert 23 in indices, "章末内容丢失（正是本次要修的根因）"
    assert any(8 <= i <= 15 for i in indices), "中段内容丢失"
    assert clipped  # 裁后仍保留部分内容，不是裁成空串


def test_clip_samples_uniformly_across_chapter() -> None:
    """均匀性不变量：保留段数 >= 6，相邻保留段间隔 <= 5（24 段取 8 段的话最大间隔 4）。"""
    clipped = _clip(_chapter(paragraphs=24), 200)
    indices = _marker_indices(clipped)
    assert len(indices) >= 6, f"采样段数过少：{indices}"
    assert indices == sorted(indices), "采样应保持原文顺序"
    gaps = [b - a for a, b in itertools.pairwise(indices)]
    assert max(gaps) <= 5, f"采样分布不均匀，存在大段盲区：{indices}"


def test_clip_single_paragraph_uses_equal_windows() -> None:
    """无换行的单段长文：按等长窗口跨全文取样，8 个窗口的窗口首标记都保留。"""
    # 每块恰好 100 字符：3 字符标记 + 97 填充；8 块共 800 字符（约 800 token）。
    text = "".join(f"窗{i}标" + "填" * 97 for i in range(8))
    assert estimate_tokens(text) > 100
    clipped = _clip(text, 100)
    assert estimate_tokens(clipped) <= 100
    for i in range(8):
        assert f"窗{i}标" in clipped, f"第 {i} 个窗口未被采样"


@pytest.mark.parametrize("budget", [1, 2, 5, 20, 100, 300, 899])
def test_clip_never_exceeds_budget(budget: int) -> None:
    """任意预算下总 token 不超限；预算 >= 20 时仍保留实际内容。"""
    text = _chapter(paragraphs=30)
    clipped = _clip(text, budget)
    assert estimate_tokens(clipped) <= budget
    if budget >= 20:
        assert len(clipped) > 1, "预算充足却裁成空/仅省略号"


def test_clip_is_deterministic() -> None:
    """同输入同输出（调用方会二次调用 _clip 计费，必须稳定）。"""
    text = _chapter()
    assert _clip(text, 150) == _clip(text, 150)


# ---------------------------------------------------------------------------
# 组装层：assemble_quiz_messages 契约不变、预算不变、章末进上下文
# ---------------------------------------------------------------------------


def test_assemble_quiz_samples_whole_chapter_within_900() -> None:
    """单条长章资料：总 token <= 900（字面量），章首与章末标记都进 user 消息，
    system 提示逐字不变。"""
    text = _chapter(paragraphs=30)
    messages = assemble_quiz_messages(
        session_type="diagnostic",
        material=[("氧化还原反应与原电池", text)],
        budget=900,
    )
    assert sum(estimate_tokens(m["content"]) for m in messages) <= 900
    assert messages[0]["content"] == _SYSTEM_PROMPT_QUIZ
    user_content = messages[-1]["content"]
    assert "段00主题句" in user_content
    assert "段29主题句" in user_content, "章末知识点仍进不了出题上下文"


def test_assemble_quiz_with_ancillary_still_covers_tail() -> None:
    """带重点概念/画像等辅助块时：预算仍 <= 900，章末标记仍在。"""
    text = _chapter(paragraphs=30)
    messages = assemble_quiz_messages(
        session_type="specialized",
        material=[("电化学", text)],
        focus_concepts=["能斯特方程🔴"],
        profile="薄弱：电动势计算",
        budget=900,
    )
    assert sum(estimate_tokens(m["content"]) for m in messages) <= 900
    user_content = messages[-1]["content"]
    assert "【重点概念】" in user_content
    assert "段29主题句" in user_content


# ---------------------------------------------------------------------------
# 端点层：真实出题端点把长章的后部内容送进网关上下文
# ---------------------------------------------------------------------------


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


@pytest.mark.asyncio
async def test_quiz_endpoint_context_covers_chapter_tail(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """长章出题：网关收到的资料在预算内，且章末段标记在内。

    这是站主反馈的端到端复现：旧实现下「能斯特方程」类章末内容永远被前缀裁剪
    丢弃；新采样策略必须让它进入出题上下文。网关是记录型假网关，零真实调用。
    """
    space = await _make_space(db, slug="samp-book", name="电化学书")
    paragraphs = [f"段{i:02d}主题句。" + "正文内容" * 20 for i in range(30)]
    paragraphs[-1] = "段29主题句。能斯特方程描述了电极电势与浓度的关系。" + "正文内容" * 20
    await _make_node(
        db,
        space=space,
        path="化学/氧化还原.md",
        title="氧化还原反应与原电池",
        body="\n\n".join(paragraphs),
    )
    user = await _make_user(db, email=f"v124-samp-{uuid.uuid4().hex[:8]}@example.com")
    await _grant_licence(db, user)
    gateway = _ScriptedGateway(scripts=[_delta_events(_quiz_json())])
    application = _app(gateway, session_factory, _auth_context(user))
    await db.commit()
    client = _client(application)

    response = await client.post(
        "/api/v1/ai/spaces/samp-book/quiz",
        json={"session_type": "diagnostic", "chapter": "氧化还原反应与原电池"},
    )
    assert response.status_code == 200
    assert gateway.calls, "假网关应被调用一次"
    _mode, messages = gateway.calls[0]
    # 出题预算约束 system + user 两条（assemble_quiz_messages 的契约）；
    # 若首轮输出违约触发重生成，第三条纠正消息不在该预算内（既有行为）。
    assert messages[0]["role"] == "system" and messages[1]["role"] == "user"
    # V2.3.0：正文片段改用独立额度（原 900 被提示词占掉 770，正文几乎带不进去），
    # 因此上界变为「提示词 + 上下文预算 + 正文额度」。
    settings = get_settings()
    assert estimate_tokens(messages[1]["content"]) <= (
        settings.ai_quiz_context_budget_tokens + settings.ai_quiz_material_budget_tokens
    )
    joined = "\n".join(m["content"] for m in messages[:2])
    assert "段00主题句" in joined
    assert "能斯特方程" in joined, "章末的能斯特方程内容仍被裁剪丢弃"
