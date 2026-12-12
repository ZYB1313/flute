"""Feynman dialogue-tree runtime: node frames, drift fallback, tree in closing (1.8.0 步2).

钉死：普通轮流式剥离 @@NODE@@ 标记（跨 chunk 不泄漏）、流尾发独立 node 帧、
偏航双重判定（模型自报 OR 词面兜底）、无标记不判失败、收尾 weaknesses 帧带
tree（缺 tree 不判失败）、台账回复不含标记、主动追问指令不占题数额度。
"""

from __future__ import annotations

import asyncio
import json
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
from app.core.deps import get_db
from app.models.ai_message import AiUserMessage
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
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

_NODE_JSON = (
    '{"concept":"不定积分","verdict":"correct","is_followup":false,'
    '"parent_index":null,"related":[],"drift":false}'
)


# ---------------------------------------------------------------------------
# 单元：标记剥离 / 节点解析 / 词面兜底
# ---------------------------------------------------------------------------


def test_split_node_marker_extracts_payload() -> None:
    """正文与标记分离；无标记原样返回。"""
    from app.services.feynman_service import NODE_MARKER, split_node_marker

    visible, payload = split_node_marker(f"答得不错。\n{NODE_MARKER}{_NODE_JSON}")
    assert visible == "答得不错。\n"
    assert payload is not None
    assert json.loads(payload)["concept"] == "不定积分"

    visible, payload = split_node_marker("普通回答，没有标记。")
    assert visible == "普通回答，没有标记。"
    assert payload is None


def test_parse_node_frame_lenient() -> None:
    """合法节点解析成字段字典；坏 JSON/缺概念不判失败只返回 None。"""
    from app.services.feynman_service import parse_node_frame

    node = parse_node_frame(_NODE_JSON)
    assert node is not None
    assert node["concept"] == "不定积分"
    assert node["verdict"] == "correct"
    assert node["is_followup"] is False
    assert node["drift"] is False
    assert node["related"] == []

    assert parse_node_frame("不是 JSON") is None
    assert parse_node_frame('{"verdict":"correct"}') is None
    # verdict 越域宽容置 None，不拖垮整帧。
    loose = parse_node_frame('{"concept":"换元法","verdict":"超纲值"}')
    assert loose is not None
    assert loose["verdict"] is None
    # 未判定（首轮提问）verdict=null 合法。
    unjudged = parse_node_frame('{"concept":"换元法","verdict":null}')
    assert unjudged is not None
    assert unjudged["verdict"] is None


def test_detect_drift_by_lexical() -> None:
    """概念词面在章节/资料内→不偏航；完全无关→偏航；无资料不妄判。"""
    from app.services.feynman_service import detect_drift_by_lexical

    scope = "05-不定积分\n不定积分是求导的逆运算，换元与分部是两大方法。"
    assert detect_drift_by_lexical("不定积分", scope) is False
    assert detect_drift_by_lexical("换元法", scope) is False  # 「换元」词面命中
    assert detect_drift_by_lexical("光合作用", scope) is True
    # 空资料/空概念：没有证据不妄判偏航（冲突③空检索不中止）。
    assert detect_drift_by_lexical("光合作用", "") is False
    assert detect_drift_by_lexical("", scope) is False


def test_node_protocol_block_is_protected_suffix() -> None:
    """节点标记协议放受保护后缀（基础常量 4000 字节门禁不挤占）。"""
    from app.services.feynman_service import FEYNMAN_SYSTEM_PROMPT, NODE_PROTOCOL_BLOCK

    assert "@@NODE@@" in NODE_PROTOCOL_BLOCK
    assert NODE_PROTOCOL_BLOCK not in FEYNMAN_SYSTEM_PROMPT
    assert len(FEYNMAN_SYSTEM_PROMPT.encode("utf-8")) < 4000


# ---------------------------------------------------------------------------
# 端点夹具（照 test_feynman_guide_v121 先例：真迁移库 + 假网关）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database with ``alembic upgrade head`` (module-scoped)."""
    admin, name, url = build_migrated_url("kbsite_v18_node")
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
    """端点流阶段的独立会话工厂必须绑到本测试的迁移库（照 v124 台账先例）。"""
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
    email: str = "node@example.com",
) -> tuple[object, _ScriptedGateway]:
    space = await _make_space(db, slug="book-a", name="书 A")
    await _make_node(
        db,
        space=space,
        path="concepts/05-不定积分.md",
        title="05-不定积分",
        body="# 不定积分\n\n不定积分是求导的逆运算，换元与分部是两大方法。\n",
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
# 端点：普通轮 node 帧
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_normal_turn_strips_marker_and_emits_node_frame(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """标记跨 chunk 切开也不泄漏；正文照常流式；流尾 node 帧先于 done。"""
    client, gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("答得不错。", "@@NO", f"DE@@{_NODE_JSON}")],
        email="strip@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "05-不定积分", "turn_index": 2, "user_text": "我的讲述"},
        )
    assert resp.status_code == 200
    events = _sse_events(resp.text)
    text = "".join(e["text"] for e in events if e["type"] == "delta")
    assert text == "答得不错。"
    assert "@@NODE@@" not in resp.text
    nodes = [e for e in events if e["type"] == "node"]
    assert len(nodes) == 1
    assert nodes[0]["concept"] == "不定积分"
    assert nodes[0]["verdict"] == "correct"
    assert nodes[0]["drift"] is False
    assert nodes[0]["turn_index"] == 2
    types = [e["type"] for e in events]
    assert types.index("node") < types.index("done")
    # 正文第一段在标记到达前就已下发（流式不被整轮缓冲吞掉）。
    first_delta = next(e for e in events if e["type"] == "delta")
    assert first_delta["text"] == "答得不错。"
    # system 带受保护节点协议段。
    system = gateway.calls[0][1][0]["content"]
    assert "@@NODE@@" in system


@pytest.mark.asyncio
async def test_no_marker_means_no_node_frame_and_no_failure(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """旧提示词/模型漏标记：正文原样、无 node 帧、不判失败（硬红线）。"""
    client, _gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("下一题：换元法怎么用？")],
        email="nomark@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "05-不定积分", "turn_index": 2, "user_text": "我的讲述"},
        )
    assert resp.status_code == 200
    events = _sse_events(resp.text)
    assert not [e for e in events if e["type"] == "node"]
    assert not [e for e in events if e["type"] == "error"]
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "下一题：换元法怎么用？"
    assert events[-1]["type"] == "done"


@pytest.mark.asyncio
async def test_lexical_fallback_marks_drift_when_model_says_no(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """模型自报 drift=false 但概念越出章节词面→后端兜底判偏航。"""
    payload = '{"concept":"光合作用","verdict":null,"drift":false}'
    client, _gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("聊聊光合作用吧。", f"@@NODE@@{payload}")],
        email="lexdrift@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "05-不定积分", "turn_index": 2, "user_text": "我的讲述"},
        )
    events = _sse_events(resp.text)
    nodes = [e for e in events if e["type"] == "node"]
    assert len(nodes) == 1
    assert nodes[0]["drift"] is True


@pytest.mark.asyncio
async def test_model_reported_drift_is_respected(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """模型自报 drift=true 直接采信（双重判定任一命中即偏航）。"""
    payload = '{"concept":"不定积分","verdict":null,"drift":true}'
    client, _gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("扯远了一句。", f"@@NODE@@{payload}")],
        email="selfdrift@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={"chapter": "05-不定积分", "turn_index": 2, "user_text": "我的讲述"},
        )
    events = _sse_events(resp.text)
    nodes = [e for e in events if e["type"] == "node"]
    assert nodes and nodes[0]["drift"] is True


@pytest.mark.asyncio
async def test_ledger_reply_excludes_marker(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """台账回复是剥离标记后的正文（管理端导出不带协议噪声）。"""
    client, _gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("答得不错。", f"@@NODE@@{_NODE_JSON}")],
        email="ledger@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 2,
                "user_text": "我的讲述",
                "round_id": "r-ledger-node",
            },
        )
    assert resp.status_code == 200
    row = await db.scalar(select(AiUserMessage).where(AiUserMessage.round_id == "r-ledger-node"))
    assert row is not None
    assert row.reply_content == "答得不错。"
    assert "@@NODE@@" not in row.reply_content


@pytest.mark.asyncio
async def test_followup_turn_instruction_and_forced_flag(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """主动追问轮：指令点名概念且不占额度；node 帧强制 is_followup=true。"""
    payload = '{"concept":"换元法","verdict":null,"is_followup":false,"drift":false}'
    client, gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("换元法的关键是凑微分。", f"@@NODE@@{payload}")],
        email="followup@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 2,
                "user_text": "我想再问问换元法",
                "followup_concept": "换元法",
            },
        )
    assert resp.status_code == 200
    query = gateway.calls[0][1][-1]["content"]
    assert "换元法" in query
    assert "不占题数额度" in query
    events = _sse_events(resp.text)
    nodes = [e for e in events if e["type"] == "node"]
    assert nodes and nodes[0]["is_followup"] is True


# ---------------------------------------------------------------------------
# 端点：收尾帧带 tree
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_closing_frame_carries_tree(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """收尾 weaknesses 帧带 tree 数组；收尾指令点名 tree 输出要求。"""
    closing_json = json.dumps(
        {
            "weaknesses": [],
            "passed": ["不定积分"],
            "tree": [
                {
                    "index": 1,
                    "concept": "不定积分",
                    "verdict": "correct",
                    "is_followup": False,
                    "parent_index": None,
                    "related": [],
                    "drift": False,
                }
            ],
        },
        ensure_ascii=False,
    )
    client, gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas(closing_json)],
        email="closetree@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 3,
                "question_count": 3,
                "closing": True,
                "round_id": "r-close-tree",
            },
        )
    assert resp.status_code == 200
    events = _sse_events(resp.text)
    frames = [e for e in events if e["type"] == "weaknesses"]
    assert len(frames) == 1
    assert frames[0]["tree"][0]["concept"] == "不定积分"
    assert frames[0]["tree"][0]["verdict"] == "correct"
    assert not [e for e in events if e["type"] == "closing_failed"]
    query = gateway.calls[0][1][-1]["content"]
    assert "tree" in query


@pytest.mark.asyncio
async def test_closing_without_tree_still_succeeds(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """旧提示词收尾无 tree：照常成功，tree 为空数组（硬红线）。"""
    closing_json = '{"weaknesses":[],"passed":["不定积分"]}'
    client, _gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas(closing_json)],
        email="closetreeless@example.com",
    )
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 3,
                "question_count": 3,
                "closing": True,
                "round_id": "r-close-treeless",
            },
        )
    assert resp.status_code == 200
    events = _sse_events(resp.text)
    frames = [e for e in events if e["type"] == "weaknesses"]
    assert len(frames) == 1
    assert frames[0]["tree"] == []
    assert not [e for e in events if e["type"] == "closing_failed"]


# ---------------------------------------------------------------------------
# v1.9.0：node 帧补 index / 追问标记协议 / 历史判重清单
# ---------------------------------------------------------------------------


def test_parse_node_frame_reads_index_and_tolerates_legacy() -> None:
    """1.9.0：node 载荷可带 index（全树节点序号）；旧帧缺 index 仍不报错。"""
    from app.services.feynman_service import parse_node_frame

    node = parse_node_frame('{"concept":"换元法","verdict":null,"index":4}')
    assert node is not None
    assert node["index"] == 4
    legacy = parse_node_frame(_NODE_JSON)
    assert legacy is not None
    assert legacy.get("index") is None
    # 脏 index（布尔/字符串/非正数）宽容置 None，不拖垮整帧。
    for bad in ('true', '"2"', '0', '-3'):
        loose = parse_node_frame('{"concept":"换元法","index":' + bad + "}")
        assert loose is not None
        assert loose["index"] is None


def test_node_protocol_requires_followup_flag_for_model_retests() -> None:
    """协议段写明：模型主动追问/复测必须标 is_followup=true 且不占额度。"""
    from app.services.feynman_service import NODE_PROTOCOL_BLOCK

    assert "复测" in NODE_PROTOCOL_BLOCK
    assert "is_followup=true" in NODE_PROTOCOL_BLOCK
    assert "不占题数额度" in NODE_PROTOCOL_BLOCK
    assert "index" in NODE_PROTOCOL_BLOCK


@pytest.mark.asyncio
async def test_node_frame_index_equals_closing_tree_index(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """实时 node 帧 index 与收尾 tree 同节点编号一致（=本轮问答节点序号）。"""
    node_json = (
        '{"concept":"不定积分","verdict":"correct","is_followup":false,'
        '"parent_index":null,"related":[],"drift":false,"index":2}'
    )
    closing_json = json.dumps(
        {
            "weaknesses": [],
            "passed": ["不定积分"],
            "tree": [
                {
                    "index": 2,
                    "concept": "不定积分",
                    "verdict": "correct",
                    "is_followup": False,
                    "parent_index": None,
                    "related": [],
                    "drift": False,
                }
            ],
        },
        ensure_ascii=False,
    )
    client, _gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("答得不错。", f"@@NODE@@{node_json}"), _deltas(closing_json)],
        email="indexeq@example.com",
    )
    history = [
        {"role": "assistant", "content": "第 1 题：不定积分是什么？"},
        {"role": "user", "content": "求导的逆运算。"},
    ]
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 2,
                "question_count": 3,
                "user_text": "我的讲述",
                "history": history,
                "round_id": "r-index-eq",
            },
        )
        assert resp.status_code == 200
        nodes = [e for e in _sse_events(resp.text) if e["type"] == "node"]
        assert len(nodes) == 1
        assert nodes[0]["index"] == 2, "实时 node 帧缺 index（前端整帧丢弃的根因）"
        resp2 = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 3,
                "question_count": 3,
                "closing": True,
                "round_id": "r-index-eq",
                "history": [
                    *history,
                    {"role": "assistant", "content": "答得不错。"},
                    {"role": "user", "content": "我的讲述"},
                ],
            },
        )
    assert resp2.status_code == 200
    frames = [e for e in _sse_events(resp2.text) if e["type"] == "weaknesses"]
    assert len(frames) == 1
    assert nodes[0]["index"] == frames[0]["tree"][0]["index"]


@pytest.mark.asyncio
async def test_node_frame_index_derived_when_model_omits_it(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """模型漏报 index：后端按问答节点数兜底推导（追问轮不撞父节点号）。"""
    payload = '{"concept":"换元法","verdict":null,"is_followup":true,"parent_index":2}'
    client, _gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("再想想换元法。", f"@@NODE@@{payload}")],
        email="indexfb@example.com",
    )
    history = [
        {"role": "assistant", "content": "第 1 题：不定积分是什么？"},
        {"role": "user", "content": "求导的逆运算。"},
        {"role": "assistant", "content": "第 2 题：换元法怎么用？"},
        {"role": "user", "content": "凑微分。"},
        {"role": "assistant", "content": "追问：凑微分的关键是什么？"},
    ]
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 2,
                "user_text": "我再想想",
                "followup_concept": "换元法",
                "history": history,
            },
        )
    assert resp.status_code == 200
    nodes = [e for e in _sse_events(resp.text) if e["type"] == "node"]
    assert len(nodes) == 1
    assert nodes[0]["index"] == 4
    assert nodes[0]["index"] != nodes[0]["turn_index"]
    assert nodes[0]["is_followup"] is True


@pytest.mark.asyncio
async def test_next_question_instruction_carries_history_dedup_list(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """出下一题指令带已考概念/已问题目清单与禁重复措辞；纯词面零模型调用。"""
    client, gateway = await _setup(
        db,
        session_factory,
        scripts=[_deltas("下一题来了。")],
        email="dedup@example.com",
    )
    history = [
        {"role": "assistant", "content": "第 1 题：不定积分的几何意义是什么？"},
        {"role": "user", "content": "曲线下的面积。"},
        {
            "role": "assistant",
            "content": "答对了。第 2 题：换元法的关键步骤是什么？\n"
            '@@NODE@@{"concept":"换元法","verdict":"correct","index":2}',
        },
        {"role": "user", "content": "凑微分。"},
    ]
    async with client:
        resp = await client.post(
            _TURN.format(slug="book-a"),
            json={
                "chapter": "05-不定积分",
                "turn_index": 3,
                "user_text": "凑微分",
                "history": history,
            },
        )
    assert resp.status_code == 200
    assert len(gateway.calls) == 1, "判重不得引入额外模型调用"
    query = gateway.calls[0][1][-1]["content"]
    assert "已考概念" in query
    assert "已问题目" in query
    assert "换元法" in query
    assert "不定积分的几何意义是什么？" in query
    assert "换元法的关键步骤是什么？" in query
    assert "禁" in query and "重复" in query
    assert "未考" in query
    assert "@@NODE@@" not in query


def test_first_turn_instruction_carries_dedup_when_history_present() -> None:
    """首轮重放带历史（恢复会话）同样注入判重清单；空历史不注入。"""
    from app.api.v1.feynman import FeynmanTurnRequest, _turn_instruction

    body = FeynmanTurnRequest(
        chapter="05-不定积分",
        history=[
            {"role": "assistant", "content": "第 1 题：不定积分的几何意义是什么？"},
            {"role": "user", "content": "面积。"},
        ],
    )
    instr = _turn_instruction(body, (3, 1, 1, 1))
    assert "已考概念" in instr
    assert "已问题目" in instr
    assert "不定积分的几何意义是什么？" in instr
    empty = _turn_instruction(FeynmanTurnRequest(chapter="05-不定积分"), (3, 1, 1, 1))
    assert "已考概念" not in empty
