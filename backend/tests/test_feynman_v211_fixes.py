"""v2.1.1 费曼三缺陷回归（B1 判定上下文 / B2 预算 / B3 覆盖对账）.

站主反馈与根因（先诊断后修）：

* **B1** 用户输入了具体讲解，回复仍是出题/收尾话术，下一轮反馈还说用户
  「不知道」——受保护后缀把 system 撑到 ≈2300 token，逐轮指令再占 ≈1200，
  默认预算 2600 下 ``remaining = max(0, budget - fixed)`` 恒为 0：问答历史
  被整块裁光，模型看不到上一题问了什么、也看不到任何作答证据。修复：
  默认预算提到 5200 + 逐轮指令钉死「判定我下面的回答、引用原话、不得说
  我不知道」，回答放指令末尾（最靠近生成端）。
* **B2** 第 5 题提交后第 6 题不出、直接收尾——前端收尾阈值 off-by-one
  （feynman-store.spec / feynman-panel.spec 钉住），后端侧本文件钉住
  「turn_index < question_count 的带回答轮必须走判定分支而非收尾分支」。
* **B3** 跑偏严重、重点最多覆盖 1 个——前端把 @@NODE@@ 标记剥离成独立
  node 帧后才存 history，重放历史里从来没有标记，``extract_history_concepts``
  恒返回空：覆盖引擎每轮都从「全部未考」起步，判重与补漏失效。修复：
  round_nodes 随每轮上传，端点把其中概念并入已考清单（重点本身仍由服务端
  重读提取，客户端不能伪造重点）；覆盖守卫加「逐重点核对讲解覆盖」。

变异靶：把预算改回 2600、删掉回答锚定句、或去掉 round_nodes 并集，
本套件对应用例必须转红。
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
from app.models.ai_message import AiUserMessage
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.rag_context import estimate_tokens
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import _make_node, _sse_events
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

#: 与 test_feynman_coverage_v200 同款：四个互不共享二字词面的重点。
_BODY = (
    "# 极限与连续\n\n"
    "**极限的唯一性**：收敛数列的极限必唯一。\n\n"
    "## 介值定理\n\n"
    "闭区间上连续函数必取到中间值。\n\n"
    "## 夹逼准则\n\n"
    "两侧收敛于同一极限时中间数列也收敛。\n"
)


def _record(
    index: int,
    concept: str,
    verdict: str | None,
    *,
    answer: str = "",
    followup: bool = False,
) -> dict[str, object]:
    """One uploaded round-node record (frontend treeNodes projection)."""
    return {
        "index": index,
        "concept": concept,
        "verdict": verdict,
        "is_followup": followup,
        "parent_index": None,
        "related": [],
        "drift": False,
        "user_answer": answer,
    }


# ---------------------------------------------------------------------------
# 单元：预算默认值 / 判定锚定 / 覆盖守卫（零 DB）
# ---------------------------------------------------------------------------


def test_default_budget_survives_protected_suffixes() -> None:
    """B1/B2 根因回归：默认预算必须装得下 system 全套守卫 + 满额讲述指令 + 历史.

    变异靶：把默认预算改回 2600，本用例抓住（remaining 恒 0 → 历史整块裁光）。
    """
    from app.core.config import Settings
    from app.services.feynman_coverage import COVERAGE_GUARD
    from app.services.feynman_service import (
        CLOSING_CONTRACT_GUARD,
        FEYNMAN_SYSTEM_PROMPT,
        GUIDE_BLOCKS,
        NODE_PROTOCOL_BLOCK,
    )

    budget = Settings().ai_feynman_context_budget_tokens
    system = (
        FEYNMAN_SYSTEM_PROMPT
        + "\n"
        + GUIDE_BLOCKS["exam"]
        + "\n"
        + CLOSING_CONTRACT_GUARD
        + "\n"
        + NODE_PROTOCOL_BLOCK
        + "\n"
        + COVERAGE_GUARD
    )
    # 满额讲述（600 token 硬顶）+ 一段典型重点回顾的逐轮指令。
    body = feynman_api.FeynmanTurnRequest(
        chapter="极限与连续", turn_index=3, question_count=6, user_text="讲" * 600
    )
    note = "【重点回顾】" + "、".join(f"重点概念{i}" for i in range(24))
    instruction = feynman_api._turn_instruction(body, (3, 1, 1, 1), note)
    fixed = estimate_tokens(system) + estimate_tokens(instruction)
    # 至少给历史留 800 token（≈4 轮一问一答）——否则收尾判定没有作答证据。
    assert budget - fixed >= 800, f"预算 {budget} 装不下守卫+指令+历史（fixed={fixed}）"


def test_turn_instruction_anchors_judgement_to_user_answer() -> None:
    """B1：有回答的普通轮指令钉死判定对象；回答在指令末尾；空回答不加锚定."""
    body = feynman_api.FeynmanTurnRequest(
        chapter="05-不定积分", turn_index=4, user_text="换元就是把 dx 凑成 du"
    )
    instr = feynman_api._turn_instruction(body, (3, 1, 1, 1))
    assert "判定我下面的回答" in instr
    assert "不得说我不知道" in instr
    assert "引用我回答中的实际表述" in instr
    # 回答放末尾（最靠近生成端），且逐字在场。
    assert instr.rstrip().endswith("换元就是把 dx 凑成 du")
    # 既有条款不回归。
    assert "一题只问一个问题" in instr
    assert "章节限定：05-不定积分" in instr

    opening = feynman_api._turn_instruction(
        feynman_api.FeynmanTurnRequest(chapter="05-不定积分"), (3, 1, 1, 1)
    )
    assert "判定我下面的回答" not in opening, "开轮无回答不应加判定锚定"


def test_coverage_guard_requires_answer_grounded_feedback() -> None:
    """B3：覆盖守卫钉死「按用户原文判定 + 逐重点核对覆盖」，管理员删不掉."""
    from app.services.feynman_coverage import COVERAGE_GUARD
    from app.services.feynman_service import FEYNMAN_SYSTEM_PROMPT

    assert "用户本轮提交的原文" in COVERAGE_GUARD
    assert "绝不说用户「不知道」" in COVERAGE_GUARD
    assert "未覆盖" in COVERAGE_GUARD
    assert "系统保护" in COVERAGE_GUARD
    assert COVERAGE_GUARD not in FEYNMAN_SYSTEM_PROMPT
    assert len(FEYNMAN_SYSTEM_PROMPT.encode("utf-8")) < 4000


def test_assembler_keeps_answers_under_default_budget() -> None:
    """B1 组装层：默认预算下整轮问答证据保留；2600 旧值整块裁光（对照）."""
    from app.core.config import Settings
    from app.services.feynman_coverage import COVERAGE_GUARD
    from app.services.feynman_service import (
        CLOSING_CONTRACT_GUARD,
        FEYNMAN_SYSTEM_PROMPT,
        GUIDE_BLOCKS,
        NODE_PROTOCOL_BLOCK,
    )
    from app.services.rag_context import assemble_feynman_messages

    system = (
        FEYNMAN_SYSTEM_PROMPT
        + "\n"
        + GUIDE_BLOCKS["exam"]
        + "\n"
        + CLOSING_CONTRACT_GUARD
        + "\n"
        + NODE_PROTOCOL_BLOCK
        + "\n"
        + COVERAGE_GUARD
    )
    history: list[dict[str, str]] = []
    for i in range(1, 6):
        history.append(
            {
                "role": "assistant",
                "content": f"第 {i} 题：请用自己的话讲讲这个概念的核心前提，以及它何时失效。",
            }
        )
        history.append(
            {
                "role": "user",
                "content": f"我的回答 {i}：核心前提是条件成立，但具体哪几条我说不上来。",
            }
        )
    body = feynman_api.FeynmanTurnRequest(
        chapter="极限与连续", turn_index=6, question_count=6, user_text="最后一题的完整讲述"
    )
    instruction = feynman_api._turn_instruction(body, (3, 1, 1, 1))
    messages = assemble_feynman_messages(
        query=instruction,
        passages=[],
        history=history,
        profile="",
        system_prompt=system,
        budget=Settings().ai_feynman_context_budget_tokens,
        history_turns=6,
        profile_floor=80,
    )
    joined = "\n".join(m["content"] for m in messages)
    for i in range(1, 6):
        assert f"我的回答 {i}" in joined, f"第 {i} 题作答证据丢失"
    assert "最后一题的完整讲述" in joined

    starved = assemble_feynman_messages(
        query=instruction,
        passages=[],
        history=history,
        profile="",
        system_prompt=system,
        budget=2600,
        history_turns=6,
        profile_floor=80,
    )
    starved_join = "\n".join(m["content"] for m in starved)
    assert "我的回答 5" not in starved_join, "旧预算本应裁光历史（根因对照失效）"


# ---------------------------------------------------------------------------
# 端点夹具（照 test_feynman_coverage_v200 先例：真迁移库 + 假网关）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database with ``alembic upgrade head`` (module-scoped)."""
    admin, name, url = build_migrated_url("kbsite_v211_fix")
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


@pytest.fixture(autouse=True)
def _bind_factory(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """端点流阶段的独立会话工厂必须绑到本测试的迁移库。"""
    import app.db.session as db_session

    monkeypatch.setattr(db_session, "_session_factory", session_factory)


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
        await cleanup.execute(delete(AiUserMessage))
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
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    scripts: list[list[GatewayEvent]] | None = None,
    email: str,
) -> tuple[object, _ScriptedGateway]:
    space = await _make_space(db, slug="book-a", name="书 A")
    await _make_node(
        db,
        space=space,
        path="concepts/05-极限.md",
        title="05-极限",
        body=_BODY,
    )
    user = await _make_user(db, email=email)
    await _grant_licence(db, user)
    gateway = _ScriptedGateway(scripts=scripts)
    client = _client(_app(gateway, session_factory, _auth_context(user)))
    await db.commit()
    return client, gateway


def _deltas(*texts: str) -> list[GatewayEvent]:
    return [GatewayEvent(GatewayEventKind.DELTA, text=t) for t in texts] + [
        GatewayEvent(GatewayEventKind.DONE)
    ]


# ---------------------------------------------------------------------------
# 端点：B1 判定上下文 / B3 已考概念对账
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_submitted_answer_reaches_model_with_history(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """B1 端到端：用户讲述逐字进指令，且此前问答历史不再被预算裁光。

    变异靶：预算改回 2600 / 组装器把历史裁光，本用例抓住。
    """
    client, gateway = await _setup(
        db, session_factory, scripts=[_deltas("讲得对。下一题。")], email="b1-ctx@example.com"
    )
    # 前端真实重放形态：以 assistant 问句开头（组装器按轮对齐会丢首条问句，
    # 这是既有语义，见 test_feynman_collab_v1_1）；作答证据必须全部保留。
    history = [
        {"role": "assistant", "content": "第 1 题：极限的唯一性怎么理解？"},
        {"role": "user", "content": "我的回答 1：收敛数列只能趋近一个值。"},
        {"role": "assistant", "content": "讲得对。第 2 题：介值定理说的是什么？"},
        {"role": "user", "content": "我的回答 2：连续函数会取到中间的值。"},
    ]
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-极限",
                "turn_index": 3,
                "question_count": 6,
                "user_text": "介值定理就是连续函数会取到中间的所有值",
                "history": history,
            },
        )
    assert resp.status_code == 200, resp.text
    messages = gateway.calls[0][1]
    instruction = messages[-1]["content"]
    assert "介值定理就是连续函数会取到中间的所有值" in instruction
    assert "判定我下面的回答" in instruction
    joined = "\n".join(m["content"] for m in messages)
    assert "我的回答 1：收敛数列只能趋近一个值。" in joined, "上一轮作答证据被裁光"
    assert "我的回答 2：连续函数会取到中间的值。" in joined, "上一轮作答证据被裁光"
    assert "第 2 题：介值定理说的是什么？" in joined, "上一轮问题被裁光（反馈错位根因）"


@pytest.mark.asyncio
async def test_round_nodes_feed_coverage_when_history_has_no_markers(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """B3 端到端：history 无 @@NODE@@（前端真实形态）时 round_nodes 推进覆盖。

    变异靶：去掉端点里的 round_nodes 并集，本用例 covered 断言转红。
    """
    client, gateway = await _setup(
        db, session_factory, scripts=[_deltas("第 2 题来了。")], email="b3-nodes@example.com"
    )
    history = [
        {"role": "assistant", "content": "第 1 题：极限的唯一性怎么理解？"},
        {"role": "user", "content": "收敛数列只能趋近一个值。"},
    ]
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-极限",
                "turn_index": 2,
                "question_count": 6,
                "user_text": "我的第二题讲述",
                "history": history,
                "round_nodes": [_record(1, "极限的唯一性", "correct", answer="收敛数列只能趋近一个值")],
            },
        )
    assert resp.status_code == 200, resp.text
    instruction = gateway.calls[0][1][-1]["content"]
    # 已考清单来自 round_nodes（history 无标记）：唯一性 + 章标题两点已考。
    assert "已考：极限与连续、极限的唯一性" in instruction
    assert "未考：介值定理、夹逼准则" in instruction
    events = _sse_events(resp.text)
    done = next(e for e in events if e["type"] == "done")
    assert done["coverage"]["covered"] == 2
    assert done["coverage"]["uncovered"] == ["介值定理", "夹逼准则"]


@pytest.mark.asyncio
async def test_history_markers_still_count_without_round_nodes(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """旧客户端兼容：history 带标记、无 round_nodes 时覆盖照常推进（行为不变）。"""
    node_json = '{"concept":"介值定理","verdict":"correct"}'
    client, gateway = await _setup(
        db, session_factory, scripts=[_deltas("第 2 题来了。")], email="b3-legacy@example.com"
    )
    history = [
        {"role": "assistant", "content": f"第 1 题。@@NODE@@{node_json}"},
        {"role": "user", "content": "我的回答"},
    ]
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-极限",
                "turn_index": 2,
                "question_count": 6,
                "user_text": "我的第二题讲述",
                "history": history,
            },
        )
    assert resp.status_code == 200, resp.text
    events = _sse_events(resp.text)
    done = next(e for e in events if e["type"] == "done")
    assert done["coverage"]["covered"] == 1
    assert "介值定理" not in done["coverage"]["uncovered"]


@pytest.mark.asyncio
async def test_round_nodes_union_dedups_with_history_markers(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """同概念在 history 标记与 round_nodes 各出现一次：并集去重不重复计."""
    node_json = '{"concept":"介值定理","verdict":"correct"}'
    client, gateway = await _setup(
        db, session_factory, scripts=[_deltas("第 2 题来了。")], email="b3-dedup@example.com"
    )
    history = [
        {"role": "assistant", "content": f"第 1 题。@@NODE@@{node_json}"},
        {"role": "user", "content": "我的回答"},
    ]
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-极限",
                "turn_index": 2,
                "question_count": 6,
                "user_text": "我的第二题讲述",
                "history": history,
                "round_nodes": [
                    _record(1, "介值定理", "correct", answer="我的回答"),
                    _record(2, "夹逼准则", None, followup=True),
                ],
            },
        )
    assert resp.status_code == 200, resp.text
    events = _sse_events(resp.text)
    done = next(e for e in events if e["type"] == "done")
    # 介值定理（去重）+ 夹逼准则（round_nodes 独有）各覆盖一点。
    assert done["coverage"]["covered"] == 2
    assert done["coverage"]["uncovered"] == ["极限与连续", "极限的唯一性"]


@pytest.mark.asyncio
async def test_non_closing_turn_with_answer_never_emits_closing_frames(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """B2 后端侧：未到题数上限的带回答轮走判定分支，绝不产出收尾帧。

    前端阈值 off-by-one 由 feynman-panel.spec 钉住；这里钉后端不主动收尾。
    """
    client, _gateway = await _setup(
        db, session_factory, scripts=[_deltas("第 6 题：夹逼准则怎么用？")], email="b2-turn@example.com"
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-极限",
                "turn_index": 5,
                "question_count": 6,
                "user_text": "第五题的讲述",
            },
        )
    assert resp.status_code == 200, resp.text
    events = _sse_events(resp.text)
    assert not [e for e in events if e["type"] in ("weaknesses", "closing_failed")]
    assert events[-1]["type"] == "done"
    assert events[-1]["coverage"]["remaining_questions"] == 1, "第 5 题后仍剩 1 题额度"
