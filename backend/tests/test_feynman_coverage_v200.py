"""费曼知识点覆盖引擎（v2.0.0 第七轮）：开局读 MD 提重点、逐轮回顾、
剩余题数实时检测、强制补漏、收尾核对未考清单。

钉死（用户要求「写死进费曼模式，以后怎么改都保留」）：
* 重点提取是纯词面、零模型调用 —— 命题速度不受影响；
* COVERAGE_GUARD 是受保护后缀：管理员改后台正文删不掉（同收尾契约先例）；
* 每轮指令带【重点回顾】+ 已考/未考 + 剩余额度；额度不够时强制综合补漏；
* done 帧带 coverage 统计，另发独立 coverage 帧（旧前端忽略未知帧兼容）；
* 收尾指令注入未考清单；空资料不中止（冲突③）；跨书正文不得泄漏（H1）。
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
from app.services.config_service import set_config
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

#: 四个互不共享二字词面的重点，保证词面覆盖判定可精确断言。
_BODY = (
    "# 极限与连续\n\n"
    "**极限的唯一性**：收敛数列的极限必唯一。\n\n"
    "## 介值定理\n\n"
    "闭区间上连续函数必取到中间值。\n\n"
    "## 夹逼准则\n\n"
    "两侧收敛于同一极限时中间数列也收敛。\n"
)

_NODE_JSON = (
    '{"concept":"极限的唯一性","verdict":"correct","is_followup":false,'
    '"parent_index":null,"related":[],"drift":false}'
)


# ---------------------------------------------------------------------------
# 单元：重点提取 / 词面覆盖 / 回顾指令 / 守卫
# ---------------------------------------------------------------------------


def test_extract_key_points_from_markdown() -> None:
    """标题/加粗/定义句都成重点，带章节归属；纯词面零模型调用。"""
    from app.services.feynman_coverage import extract_key_points

    points = extract_key_points({"05-极限": _BODY})
    texts = [p.point for p in points]
    assert "极限与连续" in texts
    assert "极限的唯一性" in texts
    assert "介值定理" in texts
    assert "夹逼准则" in texts
    assert all(p.chapter == "05-极限" for p in points)
    # 定义句主语也提取（「X是/是指/称为/定义为」）。
    defined = extract_key_points({"c": "导数是函数变化率的极限。\n"})
    assert any(p.point == "导数" for p in defined)


def test_extract_key_points_dedup_and_caps() -> None:
    """同名去重；每章≤24、总量≤40、单点≤40字（预算护栏）。"""
    from app.services.feynman_coverage import extract_key_points

    many = "\n".join(f"## 重点{i}" for i in range(60))
    points = extract_key_points({"甲": many, "乙": many})
    per_chapter = [p for p in points if p.chapter == "甲"]
    assert len(per_chapter) <= 24
    assert len(points) <= 40
    assert len({p.point for p in points}) == len(points), "同名重点未去重"
    long_md = "**" + "长" * 80 + "**\n"
    long_points = extract_key_points({"c": long_md})
    assert long_points and all(len(p.point) <= 40 for p in long_points)
    assert extract_key_points({}) == []
    assert extract_key_points({"c": ""}) == []


def test_coverage_matching_is_lexical() -> None:
    """概念→重点沿用偏航词面口径：整体包含或 CJK≥2 字滑窗命中即覆盖。"""
    from app.services.feynman_coverage import KeyPoint, build_coverage_state

    points = [
        KeyPoint(chapter="c", point="极限与连续"),
        KeyPoint(chapter="c", point="极限的唯一性"),
        KeyPoint(chapter="c", point="介值定理"),
        KeyPoint(chapter="c", point="夹逼准则"),
    ]
    state = build_coverage_state(points, ["极限的唯一性"])
    assert state.total == 4
    # 「极限」滑窗同时命中章标题与唯一性两点。
    assert state.covered_count == 2
    assert [p.point for p in state.uncovered] == ["介值定理", "夹逼准则"]
    # 无关概念不覆盖；空概念不覆盖任何点。
    empty = build_coverage_state(points, ["光合作用", ""])
    assert empty.covered_count == 0


def test_coverage_note_reports_remaining_and_forces_catchup() -> None:
    """回顾指令带全清单/已考未考/剩余额度；额度≤未考数时强制综合补漏。"""
    from app.services.feynman_coverage import KeyPoint, build_coverage_note, build_coverage_state

    # 四个重点互不共享二字词面（词面口径与偏航兜底一致，共享词面会命中）。
    points = [KeyPoint(chapter="c", point=t) for t in ("甲定理", "乙准则", "丙公式", "丁法则")]
    state = build_coverage_state(points, ["甲定理"])
    roomy = build_coverage_note(state, turn_index=2, question_count=6)
    assert "【重点回顾】" in roomy
    assert "丁法则" in roomy
    assert "剩余" in roomy and "4" in roomy  # 6-2=4 个出题额度（不含本题）
    assert "综合" not in roomy, "额度充足不应强制综合补漏"
    squeezed = build_coverage_note(state, turn_index=5, question_count=6)
    assert "综合" in squeezed, "剩余额度不足以逐点提问时必须强制补漏"
    followup = build_coverage_note(state, turn_index=5, question_count=6, followup=True)
    assert "【重点回顾】" in followup
    assert "综合" not in followup, "追问轮不占额度、不加补漏压力"
    closing = build_coverage_note(state, turn_index=6, question_count=6, closing=True)
    assert "未考" in closing and "丁法则" in closing


def test_coverage_guard_is_protected_suffix() -> None:
    """守卫放受保护后缀（不挤占基础常量 4000 字节门禁），含不可删除声明。"""
    from app.services.feynman_coverage import COVERAGE_GUARD
    from app.services.feynman_service import FEYNMAN_SYSTEM_PROMPT

    assert "系统保护" in COVERAGE_GUARD
    assert "覆盖" in COVERAGE_GUARD
    assert COVERAGE_GUARD not in FEYNMAN_SYSTEM_PROMPT
    assert len(FEYNMAN_SYSTEM_PROMPT.encode("utf-8")) < 4000


def test_extract_history_concepts() -> None:
    """从历史助手消息的节点标记提取已考概念（去重、保序、坏 JSON 忽略）。"""
    from app.services.feynman_coverage import extract_history_concepts

    history = [
        {"role": "user", "content": "我的回答"},
        {"role": "assistant", "content": f"点评。@@NODE@@{_NODE_JSON}"},
        {"role": "assistant", "content": "坏标记 @@NODE@@{不是JSON}"},
        {
            "role": "assistant",
            "content": '@@NODE@@{"concept":"介值定理","verdict":null}',
        },
        {"role": "assistant", "content": f"重复。@@NODE@@{_NODE_JSON}"},
    ]
    assert extract_history_concepts(history) == ["极限的唯一性", "介值定理"]
    assert extract_history_concepts([]) == []


# ---------------------------------------------------------------------------
# 端点夹具（照 test_feynman_node_v18 先例：真迁移库 + 假网关）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database with ``alembic upgrade head`` (module-scoped)."""
    admin, name, url = build_migrated_url("kbsite_v200_cov")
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
    scripts: list[list[GatewayEvent]],
    email: str,
    body: str = _BODY,
) -> tuple[object, _ScriptedGateway]:
    space = await _make_space(db, slug="book-a", name="书 A")
    await _make_node(
        db,
        space=space,
        path="concepts/05-不定积分.md",
        title="05-不定积分",
        body=body,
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


def _coverage_of(events: list[dict]) -> dict:
    done = next(e for e in events if e["type"] == "done")
    assert "coverage" in done, "done 帧缺 coverage 统计"
    return done["coverage"]


# ---------------------------------------------------------------------------
# 端点：逐轮回顾 / 覆盖推进 / 守卫不可删 / 收尾核对 / 隔离
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_first_turn_injects_review_guard_and_coverage_frames(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """首轮：指令带【重点回顾】全清单；system 带覆盖守卫；done 带 coverage。"""
    client, gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("第 1 题：什么是极限的唯一性？")],
        email="cov-first@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "05-不定积分", "turn_index": 1, "question_count": 6},
        )
    assert resp.status_code == 200, resp.text
    events = _sse_events(resp.text)
    instruction = gateway.calls[0][1][-1]["content"]
    assert "【重点回顾】" in instruction
    assert "介值定理" in instruction and "夹逼准则" in instruction
    system = gateway.calls[0][1][0]["content"]
    assert "系统保护" in system and "覆盖" in system
    cov = _coverage_of(events)
    assert cov["total"] == 4
    assert cov["covered"] == 0
    assert cov["remaining_questions"] == 5
    assert "夹逼准则" in cov["uncovered"]
    # 独立 coverage 帧先于 done（旧前端 parseFrame default 忽略，兼容）。
    frames = [e for e in events if e["type"] == "coverage"]
    assert len(frames) == 1
    types = [e["type"] for e in events]
    assert types.index("coverage") < types.index("done")


@pytest.mark.asyncio
async def test_second_turn_tracks_covered_and_lists_uncovered(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """历史概念+本轮节点概念推进覆盖；指令列已考/未考与剩余额度。"""
    node_json = '{"concept":"介值定理","verdict":null,"drift":false}'
    client, gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("讲得对。下一题考夹逼准则。", f"@@NODE@@{node_json}")],
        email="cov-second@example.com",
    )
    history = [
        {"role": "assistant", "content": f"第 1 题。@@NODE@@{_NODE_JSON}"},
        {"role": "user", "content": "我的回答"},
    ]
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 2,
                "question_count": 6,
                "user_text": "极限只有一个。",
                "history": history,
            },
        )
    assert resp.status_code == 200, resp.text
    events = _sse_events(resp.text)
    instruction = gateway.calls[0][1][-1]["content"]
    assert "已考" in instruction and "极限的唯一性" in instruction
    assert "未考" in instruction and "夹逼准则" in instruction
    assert "剩余" in instruction and "4" in instruction
    cov = _coverage_of(events)
    assert cov["total"] == 4
    assert cov["covered"] == 3  # 历史「极限的唯一性」覆盖两点 + 本轮「介值定理」
    assert cov["uncovered"] == ["夹逼准则"]
    assert cov["remaining_questions"] == 4


@pytest.mark.asyncio
async def test_coverage_guard_survives_admin_prompt_override(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """管理员改后台正文：覆盖守卫恒追加，删不掉（写死契约）。"""
    await set_config(db, "ai_feynman_system_prompt", "你是助手。")
    await db.commit()
    client, gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("第 1 题。")],
        email="cov-guard@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "05-不定积分", "turn_index": 1},
        )
    assert resp.status_code == 200, resp.text
    system = gateway.calls[0][1][0]["content"]
    assert system.startswith("你是助手。")
    assert "系统保护" in system and "覆盖" in system
    instruction = gateway.calls[0][1][-1]["content"]
    assert "【重点回顾】" in instruction


@pytest.mark.asyncio
async def test_closing_instruction_lists_uncovered_points(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """收尾轮：指令注入未考清单供核对；done 的 remaining_questions=0。"""
    closing_json = '{"weaknesses":[],"passed":["极限的唯一性"]}'
    client, gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas(closing_json)],
        email="cov-closing@example.com",
    )
    history = [{"role": "assistant", "content": f"第 1 题。@@NODE@@{_NODE_JSON}"}]
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 3,
                "question_count": 3,
                "closing": True,
                "round_id": "r-cov-close",
                "history": history,
            },
        )
    assert resp.status_code == 200, resp.text
    events = _sse_events(resp.text)
    assert not [e for e in events if e["type"] == "closing_failed"]
    instruction = gateway.calls[0][1][-1]["content"]
    assert "未考" in instruction
    assert "介值定理" in instruction and "夹逼准则" in instruction
    cov = _coverage_of(events)
    assert cov["remaining_questions"] == 0
    assert cov["covered"] == 2


@pytest.mark.asyncio
async def test_missing_chapter_body_does_not_abort(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """章节查不到正文：重点为空但照常流（冲突③空资料不中止）。"""
    client, _gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("第 1 题：谈谈你的理解。")],
        email="cov-empty@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "未导入的章节", "turn_index": 1},
        )
    assert resp.status_code == 200, resp.text
    events = _sse_events(resp.text)
    assert not [e for e in events if e["type"] == "error"]
    assert events[-1]["type"] == "done"
    cov = _coverage_of(events)
    assert cov["total"] == 0
    assert cov["covered"] == 0


@pytest.mark.asyncio
async def test_comprehensive_merges_points_from_all_chapters(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """综合模式：多章重点合并进同一份回顾清单。"""
    space = await _make_space(db, slug="book-a", name="书 A")
    await _make_node(db, space=space, path="concepts/05.md", title="05-极限", body=_BODY)
    await _make_node(
        db,
        space=space,
        path="concepts/06.md",
        title="06-定积分",
        body="# 定积分\n\n**微积分基本定理**把导数与面积联系起来。\n",
    )
    user = await _make_user(db, email="cov-comp@example.com")
    await _grant_licence(db, user)
    gateway = _ScriptedGateway(scripts=[_deltas("第 1 题。")])
    client = _client(_app(gateway, session_factory, _auth_context(user)))
    await db.commit()
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-极限",
                "mode": "comprehensive",
                "chapters": ["05-极限", "06-定积分"],
                "turn_index": 1,
            },
        )
    assert resp.status_code == 200, resp.text
    instruction = gateway.calls[0][1][-1]["content"]
    assert "介值定理" in instruction
    assert "微积分基本定理" in instruction
    events = _sse_events(resp.text)
    cov = _coverage_of(events)
    assert cov["total"] >= 5


@pytest.mark.asyncio
async def test_other_space_body_never_leaks_into_review(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """H1：同名章节在它书的正文不得进入重点回顾（space_id 服务端注入）。"""
    other = await _make_space(db, slug="book-b", name="书 B")
    await _make_node(
        db,
        space=other,
        path="concepts/05-不定积分.md",
        title="05-不定积分",
        body="# 跨书机密\n\n**跨书机密重点**绝不外泄。\n",
    )
    await db.commit()
    client, gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("第 1 题。")],
        email="cov-isolation@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "05-不定积分", "turn_index": 1},
        )
    assert resp.status_code == 200, resp.text
    instruction = gateway.calls[0][1][-1]["content"]
    assert "跨书机密" not in instruction
    assert "介值定理" in instruction
