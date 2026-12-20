"""P2-1 门禁：E 组命题模式（出题契约 / 泄题防线 / 换新情境重考 / 落库与看板）。

跑在**真迁移库**上（理由与 ``test_stage_p1_4_rag.py`` 相同）：出题要查真实章节
正文（``node_contents`` + 可见性门）、落库与聚合走迁移 0011 的真实表、空资料短路
依赖 ``apply_node_scope`` 的许可过滤。

网关用**记录型假网关**：本文件考的是端点如何组装上下文、如何校验模型输出、如何
降级——不是网关内部（那是 P1-3 的七条门禁）。假网关按脚本逐次吐 DELTA，让
「首发坏输出 → 重生成 → 仍坏 → 降级」的每一步都可断言。

门禁与测试的对应（阶段验收脚本按名字收集）：

* 门禁三（零提示不泄题）：``test_gate_3_*`` —— 泄题特征逐条被抓 + 重生成 + 降级；
* 门禁四（薄弱概念换新情境重考生效）：``test_gate_4_*``；
* 门禁五（结果正确落库并刷新看板）：``test_gate_5_*``；
* 门禁二（DOM 防泄题）在前端 ``quiz-leak-guard.spec.ts``，这里不重复。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401  - registers every mapper on Base.metadata
from app.api.deps import get_user_context
from app.api.v1 import ai as ai_api
from app.api.v1 import learning as learning_api
from app.api.v1 import quiz as quiz_api
from app.core.deps import get_db
from app.models.enums import EntryType
from app.models.learning import LearningEntry
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.quiz_service import parse_quiz_payload
from app.services.rag_context import REFUSAL_TEMPLATE
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_stage_p1_4_rag import (  # 复用 P1-4 的种子与解析工具（同一批门禁基建）
    _auth_context,
    _grant_licence,
    _make_node,
    _make_space,
    _make_user,
    _sse_events,
)

_PREFIX = "kbsite_p21_gate"

_QUIZ = "/api/v1/ai/spaces/{slug}/quiz"
_SUBMIT = "/api/v1/learning/spaces/{slug}/quiz/submit"
_REVIEW = "/api/v1/learning/spaces/{slug}/review-queue"
_MASTERY = "/api/v1/learning/spaces/{slug}/mastery"

_WIPED_TABLES = (
    "learning_entries",
    "highlights",
    "node_tags",
    "links",
    "node_contents",
    "node_versions",
    "nodes",
    "licenses",
    "tags",
    "channel_usage",
    "model_channels",
    "spaces",
    "users",
)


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


# ---------------------------------------------------------------------------
# 脚本化假网关
# ---------------------------------------------------------------------------


class _ScriptedGateway:
    """按脚本逐次吐事件的假网关，并记录每次 ``stream`` 的 mode 与 messages。

    Attributes:
        calls: ``[(mode, messages)]``，按调用顺序。
        available: ``False`` 时 ``ensure_available`` 抛拒答（A11 / 503 路径）。
    """

    def __init__(
        self, *, available: bool = True, scripts: list[list[GatewayEvent]] | None = None
    ) -> None:
        """Build the scripted gateway.

        Args:
            available: 是否假装有可用通道。
            scripts: 每次 ``stream`` 调用吐出的事件序列；耗尽后默认吐一帧空
                DELTA + DONE（不会让测试因脚本漏配而挂起）。
        """
        self.available = available
        self.scripts: list[list[GatewayEvent]] = list(scripts or [])
        self.calls: list[tuple[RoutingMode, list[dict[str, str]]]] = []
        #: v2.0.1：每次 stream 调用收到的 enable_thinking（装配断言用）。
        self.thinking: list[bool | None] = []

    async def ensure_available(self, mode: RoutingMode) -> None:
        """Mirror the real pre-stream check (A11).

        Args:
            mode: routing mode.

        Raises:
            NoChannelAvailable: when ``available`` is False.
        """
        if not self.available:
            from app.services.ai_gateway.routing import NoChannelAvailable

            raise NoChannelAvailable

    async def stream(
        self,
        *,
        mode: RoutingMode,
        messages: Any,
        request_id: str | None = None,
        enable_thinking: bool | None = None,
    ) -> AsyncIterator[GatewayEvent]:
        """Record the call and play the next script.

        Args:
            mode: routing mode.
            messages: the assembled context.
            request_id: request id.
            enable_thinking: v2.0.1 命题提速开关，逐次记录供装配断言。

        Yields:
            AsyncIterator[GatewayEvent]: scripted events.
        """
        self.calls.append((mode, [dict(m) for m in messages]))
        self.thinking.append(enable_thinking)
        events = self.scripts.pop(0) if self.scripts else [
            GatewayEvent(GatewayEventKind.DELTA, text=""),
            GatewayEvent(GatewayEventKind.DONE),
        ]
        for event in events:
            yield event


def _app(
    gateway: object,
    session_factory: async_sessionmaker[AsyncSession],
    auth: Any,
) -> FastAPI:
    """Build an app with the quiz + learning routers, real isolation, fake gateway.

    Args:
        gateway: the scripted gateway.
        session_factory: real session factory.
        auth: the AuthContext to inject.

    Returns:
        FastAPI: the app under test.
    """
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_user() -> Any:
        return auth

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    application.dependency_overrides[get_user_context] = _override_user
    application.dependency_overrides[get_db] = _override_db
    application.dependency_overrides[ai_api.get_gateway] = lambda: gateway
    application.include_router(quiz_api.router, prefix="/api/v1")
    application.include_router(learning_api.router, prefix="/api/v1")
    return application


def _client(application: FastAPI) -> AsyncClient:
    """Build an ASGI client.

    Args:
        application: the app under test.

    Returns:
        AsyncClient: bound to the app.
    """
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


# ---------------------------------------------------------------------------
# fixture data
# ---------------------------------------------------------------------------

#: A 书正文里的标志性词（门禁四与隔离断言都用它）。
_A_MARKER = "epsilon"


def _quiz_json(correct: tuple[int, ...] = (0, 1, 2, 3), *, concept: str = "数列极限") -> str:
    """Craft one valid quiz JSON payload.

    Args:
        correct: 四道题的正确项下标。
        concept: 统一的概念名。

    Returns:
        str: JSON 文本。
    """
    # V2.3.0：轮内查重上线后，只换数字的四道题会被判重复；样例改成四道真不同的题。
    stems = (
        "数列极限的定义里，先给定的是哪个量？",
        "改变有限多项之后，收敛性会怎样？",
        "摆动序列不收敛，根源在哪里？",
        "用夹逼法估计复利增长时，上下界要满足什么？",
    )
    questions = []
    for index in range(4):
        questions.append(
            {
                "stem": stems[index],
                "options": [f"任意性{index}", f"存在性{index}", f"有界性{index}", f"单调性{index}"],
                "correct_index": correct[index],
                "explain": f"定义要求任意性，其余要素不属于定义的第 {index} 要素。",
                "concept_name": concept,
                "difficulty": ["easy", "medium", "easy", "hard"][index],
            }
        )
    return json.dumps({"questions": questions}, ensure_ascii=False)


def _delta_events(text: str) -> list[GatewayEvent]:
    """Split one text into two DELTA frames + DONE（证明端点会累积半截 JSON）.

    Args:
        text: 上游全文。

    Returns:
        list[GatewayEvent]: 三个事件。
    """
    half = max(1, len(text) // 2)
    return [
        GatewayEvent(GatewayEventKind.DELTA, text=text[:half]),
        GatewayEvent(GatewayEventKind.DELTA, text=text[half:]),
        GatewayEvent(GatewayEventKind.DONE),
    ]


async def _setup(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    available: bool = True,
    scripts: list[list[GatewayEvent]] | None = None,
) -> tuple[AsyncClient, _ScriptedGateway, Any, Any]:
    """Seed two books, a licensed reader, and build the client.

    Args:
        db: session for seeding.
        session_factory: factory for the app's DB dependency.
        available: whether the fake gateway has a usable channel.
        scripts: gateway scripts.

    Returns:
        tuple: ``(client, gateway, space_a, space_b, user)``。
    """
    space_a = await _make_space(db, slug="book-a", name="书 A")
    space_b = await _make_space(db, slug="book-b", name="书 B")
    await _make_node(
        db,
        space=space_a,
        path="数学/极限.md",
        title="极限与连续",
        body=f"# 极限\n\n数列极限的 {_A_MARKER} 定义：对任意 {_A_MARKER} 都存在 N。\n",
    )
    await _make_node(
        db,
        space=space_b,
        path="物理/力学.md",
        title="牛顿力学",
        body="# 力学\n\n牛顿第二定律，与数列极限无关的力学推导。\n",
    )
    user = await _make_user(db, email=f"p21-{uuid.uuid4().hex[:8]}@example.com")
    await _grant_licence(db, user)
    gateway = _ScriptedGateway(available=available, scripts=scripts)
    application = _app(gateway, session_factory, _auth_context(user))
    await db.commit()
    return _client(application), gateway, space_a, space_b, user


# ---------------------------------------------------------------------------
# 门禁三：零提示不泄题（E6 校验 + 一次重生成 + 降级）
# ---------------------------------------------------------------------------


def _quiz_json_question(index: int, *, correct_option: str | None = None) -> dict[str, Any]:
    """Craft one question dict（供泄题特征测试拼接）.

    Args:
        index: 题号偏移，用于区分选项。
        correct_option: 覆盖第一选项的文本（默认正常选项）。

    Returns:
        dict[str, Any]: 一道题。
    """
    options = [f"任意性{index}", f"存在性{index}", f"有界性{index}", f"单调性{index}"]
    if correct_option is not None:
        options[0] = correct_option
    return {
        "stem": f"数列极限的定义中第 {index} 个关键要素是什么？",
        "options": options,
        "correct_index": index % 4,
        "explain": "定义要求任意性，其余要素不属于定义。",
        "concept_name": "数列极限",
        "difficulty": "easy",
    }


def test_gate_3_recommend_marker_is_rejected() -> None:
    """选项带「（推荐）」标记 → 校验失败（E6 泄题特征第一条）。"""
    payload = json.dumps(
        {"questions": [
            _quiz_json_question(0, correct_option="任意性0（推荐）"),
            _quiz_json_question(1),
            _quiz_json_question(2),
            _quiz_json_question(3),
        ]},
        ensure_ascii=False,
    )
    questions, reason = parse_quiz_payload(payload)
    assert questions is None
    assert "推荐" in reason


def test_gate_3_answer_label_option_is_rejected() -> None:
    """选项以「答案：」开头 → 校验失败（把答案写在了选项里）。"""
    payload = json.dumps(
        {"questions": [
            _quiz_json_question(0, correct_option="答案：任意性"),
            _quiz_json_question(1),
            _quiz_json_question(2),
            _quiz_json_question(3),
        ]},
        ensure_ascii=False,
    )
    questions, reason = parse_quiz_payload(payload)
    assert questions is None
    assert "答案" in reason


def test_gate_3_uniform_correct_index_is_rejected() -> None:
    """四道题 correct_index 全部相同 → 校验失败（T19：位置必须随机化）。"""
    payload = _quiz_json(correct=(0, 0, 0, 0))
    questions, reason = parse_quiz_payload(payload)
    assert questions is None
    assert "随机化" in reason


def test_gate_3_stem_quoting_option_is_rejected() -> None:
    """题干整句引用长选项 → 校验失败（题面在暗示答案）。"""
    leaked = "对任意 epsilon 都存在 N 这一条件"
    data = json.loads(_quiz_json())
    data["questions"][0]["stem"] = f"为什么需要{leaked}？这说明定义的关键是？"
    data["questions"][0]["options"][0] = leaked
    questions, reason = parse_quiz_payload(json.dumps(data, ensure_ascii=False))
    assert questions is None
    assert "题干" in reason


def test_gate_3_structural_violations_are_rejected() -> None:
    """恰好 4 题 / 4 选项 / 越界下标 / 非 JSON —— 四类结构违规逐条被抓（E6）。"""
    # 3 道题。
    data = json.loads(_quiz_json())
    data["questions"] = data["questions"][:3]
    questions, reason = parse_quiz_payload(json.dumps(data, ensure_ascii=False))
    assert questions is None and "恰好 4" in reason
    # 5 道题。
    data = json.loads(_quiz_json())
    data["questions"].append(data["questions"][0])
    questions, reason = parse_quiz_payload(json.dumps(data, ensure_ascii=False))
    assert questions is None and "恰好 4" in reason
    # 3 个选项。
    data = json.loads(_quiz_json())
    data["questions"][0]["options"] = data["questions"][0]["options"][:3]
    questions, reason = parse_quiz_payload(json.dumps(data, ensure_ascii=False))
    assert questions is None and "4 个" in reason
    # correct_index 越界。
    data = json.loads(_quiz_json())
    data["questions"][0]["correct_index"] = 4
    questions, reason = parse_quiz_payload(json.dumps(data, ensure_ascii=False))
    assert questions is None and "越界" in reason
    # 非 JSON。
    questions, reason = parse_quiz_payload("抱歉，我无法输出 JSON。")
    assert questions is None and "JSON" in reason


def test_gate_3_difficulty_aliases_are_normalized() -> None:
    """中文难度别名被归一化（避免一次无谓的重生成），未知值被拒。"""
    data = json.loads(_quiz_json())
    for question, alias in zip(data["questions"], ("容易", "中等", "困难", "hard"), strict=False):
        question["difficulty"] = alias
    questions, reason = parse_quiz_payload(json.dumps(data, ensure_ascii=False))
    assert reason is None
    assert [q.difficulty for q in questions] == ["easy", "medium", "hard", "hard"]
    data["questions"][0]["difficulty"] = "超难"
    questions, reason = parse_quiz_payload(json.dumps(data, ensure_ascii=False))
    assert questions is None and "难度" in reason


@pytest.mark.asyncio
async def test_gate_3_valid_json_streams_questions_frame(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """合法输出 → 逐题 question 帧（index 1-4）+ questions 全量帧 + done；走 QUIZ 路由。"""
    client, gateway, space_a, _space_b, _user = await _setup(
        db, session_factory, scripts=[_delta_events(_quiz_json())]
    )
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "diagnostic", "chapter": "极限与连续"},
    )
    assert response.status_code == 200
    events = _sse_events(response.text)
    kinds = [event["type"] for event in events]
    assert kinds == ["question", "question", "question", "question", "questions", "done"]
    assert [event["index"] for event in events[:4]] == [1, 2, 3, 4]
    questions = events[4]["questions"]
    assert len(questions) == 4
    for position, question in enumerate(questions):
        assert set(question) == {
            "stem", "options", "correct_index", "explain", "concept_name", "difficulty",
        }
        assert len(question["options"]) == 4
        assert events[position]["question"] == question
    assert gateway.calls[0][0] is RoutingMode.QUIZ


@pytest.mark.asyncio
async def test_gate_3_leaking_output_regenerates_once_then_succeeds(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """首发带泄题特征 → 重生成一次 → 合法 → questions 帧；第二次请求带纠正消息。"""
    leaked = json.dumps(
        {"questions": [
            _quiz_json_question(0, correct_option="任意性0（推荐）"),
            _quiz_json_question(1),
            _quiz_json_question(2),
            _quiz_json_question(3),
        ]},
        ensure_ascii=False,
    )
    client, gateway, _space_a, _space_b, _user = await _setup(
        db, session_factory, scripts=[_delta_events(leaked), _delta_events(_quiz_json())]
    )
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "diagnostic", "chapter": "极限与连续"},
    )
    events = _sse_events(response.text)
    # 首发第一题带泄题特征 → 立即失败 → reset 清空 → 重生成逐题发帧。
    assert [event["type"] for event in events] == [
        "reset", "question", "question", "question", "question", "questions", "done",
    ]
    quiz_calls = [call for call in gateway.calls if call[0] is RoutingMode.QUIZ]
    assert len(quiz_calls) == 2  # E6：重新生成一次，不是无限重试
    corrective = quiz_calls[1][1][-1]["content"]
    assert "推荐" in corrective  # 纠正消息带上了首次失败的原因
    assert "重新生成" in corrective


@pytest.mark.asyncio
async def test_gate_3_two_failures_degrade_to_chat_with_notice(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """两次都失败 → degraded 通知帧 + 普通对话正文，绝不出现 questions 帧（E6）。"""
    leaked = json.dumps(
        {"questions": [
            _quiz_json_question(0, correct_option="答案：任意性"),
            _quiz_json_question(1),
            _quiz_json_question(2),
            _quiz_json_question(3),
        ]},
        ensure_ascii=False,
    )
    client, gateway, _space_a, _space_b, _user = await _setup(
        db,
        session_factory,
        scripts=[
            _delta_events(leaked),
            _delta_events(leaked),
            [
                GatewayEvent(GatewayEventKind.DELTA, text="这一章的核心是极限的定义。"),
                GatewayEvent(GatewayEventKind.DONE),
            ],
        ],
    )
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "diagnostic", "chapter": "极限与连续"},
    )
    events = _sse_events(response.text)
    kinds = [event["type"] for event in events]
    assert "questions" not in kinds
    assert "question" not in kinds
    assert kinds[0] == "reset"  # 首发第一题即坏 → 重生成前清空
    assert "degraded" in kinds
    degraded_event = next(event for event in events if event["type"] == "degraded")
    assert "普通对话" in degraded_event["text"]
    assert "这一章的核心是极限的定义。" in [event.get("text", "") for event in events]
    assert kinds[-1] == "done"
    # 两次 QUIZ + 一次 CHAT：降级走的是普通对话路由（A11），不是又试一次出题。
    assert [call[0] for call in gateway.calls] == [
        RoutingMode.QUIZ, RoutingMode.QUIZ, RoutingMode.CHAT,
    ]


@pytest.mark.asyncio
async def test_gate_3_no_channel_returns_503_before_streaming(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """无可用通道 → 开流前的 503 JSON（与对话端点同一时序，K4 人话）。"""
    client, gateway, _space_a, _space_b, _user = await _setup(
        db, session_factory, available=False
    )
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "diagnostic", "chapter": "极限与连续"},
    )
    assert response.status_code == 503
    body = response.json()
    assert body["msg"]
    assert gateway.calls == []


# ---------------------------------------------------------------------------
# C4 / T09：资料为空短路 + H1 隔离
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_empty_material_short_circuits_with_refusal(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """章节不存在 → 固定拒答模板，不调上游（T09：不凭空出题）。"""
    client, gateway, _space_a, _space_b, _user = await _setup(db, session_factory)
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "diagnostic", "chapter": "不存在的章节xyzq"},
    )
    assert response.status_code == 200
    events = _sse_events(response.text)
    assert [event["type"] for event in events] == ["delta", "done"]
    assert events[0]["text"] == REFUSAL_TEMPLATE
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_quiz_body_supplied_space_id_is_rejected(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """请求体夹带 space_id → 400（H1 与对话端点同款）。"""
    client, gateway, _space_a, space_b, _user = await _setup(db, session_factory)
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={
            "session_type": "diagnostic",
            "chapter": "极限与连续",
            "space_id": str(space_b.id),
        },
    )
    assert response.status_code == 400
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_quiz_material_confined_to_one_space(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """在 A 书出题 → 组装进 messages 的资料只含 A 的正文，绝无 B 的内容（H1/C4）。"""
    client, gateway, _space_a, _space_b, _user = await _setup(
        db, session_factory, scripts=[_delta_events(_quiz_json())]
    )
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "diagnostic", "chapter": "极限与连续"},
    )
    assert response.status_code == 200
    mode, messages = gateway.calls[0]
    assert mode is RoutingMode.QUIZ
    joined = "\n".join(message["content"] for message in messages)
    assert _A_MARKER in joined
    assert "牛顿第二定律" not in joined


# ---------------------------------------------------------------------------
# 门禁四：薄弱概念换新情境重考生效（T14 的数据源改库 + 机制可验证）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gate_4_specialized_injects_weak_concepts_and_recent_stems(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """专项训练 → 【重点概念】来自 weakness 聚合、【最近原题】来自 quiz payload.stem，
    并带「不得照搬 / 换一个新情境」的指令；诊断模式不注入这两块。"""
    client, gateway, space_a, _space_b, user = await _setup(
        db, session_factory, scripts=[_delta_events(_quiz_json())]
    )
    repo_like = LearningEntry(
        user_id=user.id,
        space_id=space_a.id,
        chapter="数学/极限",
        entry_type=EntryType.WEAKNESS,
        concept_name="数列极限",
        severity="错误",
        payload={"source": "seed"},
    )
    prior_quiz = LearningEntry(
        user_id=user.id,
        space_id=space_a.id,
        chapter="数学/极限",
        entry_type=EntryType.QUIZ,
        concept_name="数列极限",
        payload={
            "stem": "OLD_STEM_CANARY：上一轮的原题干",
            "question_index": 1,
            "selected_index": 1,
            "correct_index": 0,
            "is_correct": False,
            "difficulty": "easy",
            "session_type": "diagnostic",
        },
    )
    db.add_all([repo_like, prior_quiz])
    await db.commit()

    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "specialized", "chapter": "极限与连续"},
    )
    assert response.status_code == 200
    mode, messages = gateway.calls[0]
    assert mode is RoutingMode.QUIZ
    system_content = messages[0]["content"]
    user_content = messages[-1]["content"]
    assert "【重点概念】" in user_content and "数列极限" in user_content
    assert "OLD_STEM_CANARY" in user_content
    assert "不得照搬" in user_content
    # 换新情境的铁律在压缩 system 提示里（对照表 T14/T24：规则本体保留在提示词）。
    assert "换一个新情境" in system_content
    assert "不得照搬" in system_content
    assert "专项训练" in user_content

    # 诊断模式：同一本书，不注入重点概念与最近原题。
    gateway.calls.clear()
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "diagnostic", "chapter": "极限与连续"},
    )
    assert response.status_code == 200
    _mode, diagnostic_messages = gateway.calls[0]
    diagnostic_content = diagnostic_messages[-1]["content"]
    assert "【重点概念】" not in diagnostic_content
    assert "OLD_STEM_CANARY" not in diagnostic_content


# ---------------------------------------------------------------------------
# 门禁五：结果正确落库并刷新看板（E4 / T33 / T34）
# ---------------------------------------------------------------------------


def _submission_payload(*, chapter: str = "极限与连续") -> dict[str, Any]:
    """Build a valid submission: Q1 对、Q2 错、Q3 对、Q4 错.

    Args:
        chapter: 会话章节。

    Returns:
        dict[str, Any]: 请求体。
    """
    answers = []
    correct_sequence = [0, 1, 0, 1]
    selected_sequence = [0, 2, 0, 3]  # Q2、Q4 答错
    for index in range(4):
        answers.append(
            {
                "question_index": index + 1,
                "stem": f"数列极限的定义中第 {index} 个关键要素是什么？",
                "concept_name": "数列极限" if index % 2 == 0 else "极限的几何意义",
                "difficulty": ["easy", "medium", "easy", "hard"][index],
                "selected_index": selected_sequence[index],
                "correct_index": correct_sequence[index],
            }
        )
    return {"chapter": chapter, "session_type": "diagnostic", "answers": answers}


@pytest.mark.asyncio
async def test_gate_5_submit_persists_quiz_entries_and_server_recomputes_correctness(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """提交 → 4 条 entry_type=quiz 落库；is_correct 由服务端重算（客户端无法伪造），
    payload 带回 stem（供换新情境的「不得照搬」），章节服务端固化。"""
    client, _gateway, space_a, _space_b, user = await _setup(db, session_factory)
    response = await client.post(_SUBMIT.format(slug="book-a"), json=_submission_payload())
    assert response.status_code == 200
    body = response.json()["data"]
    assert len(body["entry_ids"]) == 4

    rows = (
        (
            await db.execute(
                select(LearningEntry)
                .where(LearningEntry.user_id == user.id)
                .where(LearningEntry.space_id == space_a.id)
                .order_by(LearningEntry.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 4
    assert {row.entry_type for row in rows} == {EntryType.QUIZ}
    assert all(row.chapter == "极限与连续" for row in rows)
    expected = [True, False, True, False]
    for row, flag in zip(rows, expected, strict=True):
        assert row.payload["is_correct"] is flag
        selected = row.payload["selected_index"]
        correct = row.payload["correct_index"]
        if flag:
            assert selected == correct
        else:
            assert selected != correct
        assert row.payload["stem"].startswith("数列极限")
        assert row.severity is None  # severity 是费曼/weakness 的域，quiz 不用

    # 客户端伪造「is_correct」字段 → 契约层直接拒绝（extra=forbid；项目的统一
    # 异常处理器把校验错误渲染为 400，与对话端点夹带 space_id 的 400 同款）。
    # 服务端重算是唯一口径。
    forged = _submission_payload()
    forged["answers"][0]["is_correct"] = True
    forged["answers"][0]["selected_index"] = 2
    forged["answers"][0]["correct_index"] = 0
    response = await client.post(_SUBMIT.format(slug="book-a"), json=forged)
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_submit_with_same_submission_id_does_not_duplicate_entries(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """同一个 submission_id 重试 → 仍是 4 条，且返回同一批 id。

    没有幂等键时，一次网络重试就把同一轮作答再写四条：C1 规定 learning_entries
    只追加，所以重复不会覆盖而是累积，正确率与掌握度被稀释，用户还看不出来。
    """
    client, _gateway, space_a, _space_b, user = await _setup(db, session_factory)
    payload = _submission_payload()
    payload["submission_id"] = "round-0001-abcd"

    first = await client.post(_SUBMIT.format(slug="book-a"), json=payload)
    assert first.status_code == 200
    first_ids = first.json()["data"]["entry_ids"]
    assert len(first_ids) == 4

    # 完全相同的请求体重发，模拟前端重试。
    retry = await client.post(_SUBMIT.format(slug="book-a"), json=payload)
    assert retry.status_code == 200
    assert retry.json()["data"]["entry_ids"] == first_ids

    count = (
        await db.execute(
            select(func.count())
            .select_from(LearningEntry)
            .where(LearningEntry.user_id == user.id)
            .where(LearningEntry.space_id == space_a.id)
        )
    ).scalar()
    assert count == 4, f"重试后应仍为 4 条，实际 {count}"


@pytest.mark.asyncio
async def test_submit_without_submission_id_keeps_old_append_behaviour(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """不带 submission_id 的老客户端：行为不变，两次提交就是两轮（8 条）。

    这条是正对照——它证明上面的「仍是 4 条」确实由幂等键带来，而不是落库本身
    出了别的问题恰好没写进去。
    """
    client, _gateway, space_a, _space_b, user = await _setup(db, session_factory)
    payload = _submission_payload()
    assert "submission_id" not in payload

    for _ in range(2):
        response = await client.post(_SUBMIT.format(slug="book-a"), json=payload)
        assert response.status_code == 200

    count = (
        await db.execute(
            select(func.count())
            .select_from(LearningEntry)
            .where(LearningEntry.user_id == user.id)
            .where(LearningEntry.space_id == space_a.id)
        )
    ).scalar()
    assert count == 8


@pytest.mark.asyncio
async def test_gate_5_submit_requires_consecutive_numbers(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """缺号 / 重号 / 空卷 / 超过 20 题 → 400（E1：全部作答后才可提交）。

    V2.3.0 需求变更：题量可选 1-12、组卷最多 20，契约由「恰好 4 条」放宽为
    「每题一条、题号从 1 起连续」。
    """
    client, _gateway, _space_a, _space_b, _user = await _setup(db, session_factory)
    answers = _submission_payload()["answers"]
    many = [{**answers[0], "question_index": n} for n in range(1, 22)]
    for bad in (answers[1:], [answers[0], answers[0]], [], many):
        response = await client.post(
            _SUBMIT.format(slug="book-a"), json={**_submission_payload(), "answers": bad}
        )
        assert response.status_code == 400, len(bad)
    for size in (1, 12, 20):
        response = await client.post(
            _SUBMIT.format(slug="book-a"),
            json={**_submission_payload(), "answers": many[:size]},
        )
        assert response.status_code == 200
        assert len(response.json()["data"]["entry_ids"]) == size


@pytest.mark.asyncio
async def test_gate_5_review_queue_creates_weakness_entry(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """答错一键加入复习队列 → weakness 记录（severity=错误），进看板的复习清单。"""
    client, _gateway, space_a, _space_b, user = await _setup(db, session_factory)
    response = await client.post(
        _REVIEW.format(slug="book-a"),
        json={"concept_name": "极限的几何意义", "chapter": "极限与连续"},
    )
    assert response.status_code == 200
    rows = (
        (
            await db.execute(
                select(LearningEntry).where(LearningEntry.user_id == user.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].entry_type is EntryType.WEAKNESS
    assert rows[0].severity == "错误"
    assert rows[0].concept_name == "极限的几何意义"


@pytest.mark.asyncio
async def test_gate_5_mastery_reflects_submission_and_refreshes_dashboard(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """提交后 mastery 立即反映：正确率 50% → 「一般」档；弱项概念进复习队列（T34）。"""
    client, _gateway, _space_a, _space_b, _user = await _setup(db, session_factory)
    submit = await client.post(_SUBMIT.format(slug="book-a"), json=_submission_payload())
    assert submit.status_code == 200
    # 提交响应里就带刷新后的看板（前端不用第二轮请求）。
    inline = submit.json()["data"]["mastery"]
    assert inline["stats"]["total_attempts"] == 4
    assert inline["stats"]["total_correct"] == 2
    assert inline["stats"]["accuracy"] == 50.0

    response = await client.get(_MASTERY.format(slug="book-a"))
    assert response.status_code == 200
    mastery = response.json()["data"]
    assert mastery["stats"] == inline["stats"]
    chapter = next(c for c in mastery["chapters"] if c["chapter"] == "极限与连续")
    assert chapter["attempts"] == 4 and chapter["correct"] == 2
    assert chapter["accuracy"] == 50.0
    assert chapter["level"] == "fair"  # 40-69% → 🟨 一般（对照表 T34 阈值）
    statuses = {c["concept_name"]: c["status"] for c in mastery["concepts"]}
    assert statuses == {"数列极限": "mastered", "极限的几何意义": "weak"}
    queue_names = [c["concept_name"] for c in mastery["review_queue"]]
    assert queue_names == ["极限的几何意义"]


@pytest.mark.asyncio
async def test_gate_5_review_queue_button_presses_concept_back_to_weak(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """答对过的概念又被用户点「加入复习队列」（weakness 更晚）→ 状态压回未掌握。"""
    client, _gateway, space_a, _space_b, user = await _setup(db, session_factory)
    # 先造一次全对的作答。
    payload = _submission_payload()
    for answer in payload["answers"]:
        answer["selected_index"] = answer["correct_index"]
        answer["concept_name"] = "数列极限"
    assert (await client.post(_SUBMIT.format(slug="book-a"), json=payload)).status_code == 200
    mastery = (await client.get(_MASTERY.format(slug="book-a"))).json()["data"]
    assert mastery["concepts"][0]["status"] == "mastered"

    # 用户又把它加入了复习队列（E5 的按钮）→ 聚合状态翻回 weak（T33 的 🟢→🔴）。
    assert (
        await client.post(
            _REVIEW.format(slug="book-a"), json={"concept_name": "数列极限"}
        )
    ).status_code == 200
    mastery = (await client.get(_MASTERY.format(slug="book-a"))).json()["data"]
    assert mastery["concepts"][0]["status"] == "weak"


@pytest.mark.asyncio
async def test_gate_5_mastery_is_scoped_per_user_and_space(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """掌握度按 (user, space) 双键隔离：另一用户同书看空，同用户另一书也看空（C3/H1）。"""
    client, _gateway, space_a, space_b, user = await _setup(db, session_factory)
    submitted = await client.post(_SUBMIT.format(slug="book-a"), json=_submission_payload())
    assert submitted.status_code == 200

    other = await _make_user(db, email=f"p21-other-{uuid.uuid4().hex[:8]}@example.com")
    await _grant_licence(db, other)
    other_app = _app(_ScriptedGateway(), session_factory, _auth_context(other))
    other_client = _client(other_app)

    same_space = (await other_client.get(_MASTERY.format(slug="book-a"))).json()["data"]
    assert same_space["stats"]["total_attempts"] == 0
    assert same_space["concepts"] == []

    other_space = (await client.get(_MASTERY.format(slug="book-b"))).json()["data"]
    assert other_space["stats"]["total_attempts"] == 0


# ---------------------------------------------------------------------------
# v1.6 需求2：只针对正文命题（水问题拒收 + 元信息页排除）
# ---------------------------------------------------------------------------


def test_water_question_about_book_structure_is_rejected() -> None:
    """题干问「本书结构/正文几章」→ 校验失败（水问题），正常知识题不受影响。"""
    from app.services.quiz_service import is_meta_page

    data = json.loads(_quiz_json())
    data["questions"][0]["stem"] = (
        "《微积分（上册）》（吉林大学）这本资料的结构是：若干章正文，加上书末"
        "「部分习题参考答案或提示」。其中正文共有多少章？"
    )
    questions, reason = parse_quiz_payload(json.dumps(data, ensure_ascii=False))
    assert questions is None
    assert "水问题" in reason

    # 正对照：同一批题的正常题干必须通过，证明检测不是恒拒。
    questions, reason = parse_quiz_payload(_quiz_json())
    assert reason is None and questions is not None

    # 元信息页判定：标题模式与 00-Dashboard 路径两条判据，正文页不误伤。
    assert is_meta_page("微积分上学习地图", "微积分上/00-Dashboard/微积分上学习地图.md")
    assert is_meta_page("学习 Dashboard", "")
    assert is_meta_page("易错陷阱（Exam Traps）", "")
    assert is_meta_page("04-限时自测卷", "")
    assert is_meta_page("快速参考", "微积分上/00-Dashboard/快速参考.md")
    assert not is_meta_page("极限与连续", "数学/极限.md")
    assert not is_meta_page("定积分概念与性质", "concepts/06-定积分.md")


@pytest.mark.asyncio
async def test_quiz_material_excludes_meta_pages(
    db: AsyncSession, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """直查命中学习地图页 → 不取其内容；检索兜底也过滤元信息页（v1.6 需求2）。"""
    space_a = await _make_space(db, slug="book-a", name="书 A")
    await _make_node(
        db,
        space=space_a,
        path="00-Dashboard/学习地图.md",
        title="学习地图",
        body="本书结构水问素材：正文共有 7 章，书末附部分习题参考答案。\n",
    )
    await _make_node(
        db,
        space=space_a,
        path="数学/极限.md",
        title="极限与连续",
        body=f"# 极限\n\n数列极限的 {_A_MARKER} 定义：对任意 {_A_MARKER} 都存在 N。\n",
    )
    user = await _make_user(db, email=f"p21-meta-{uuid.uuid4().hex[:8]}@example.com")
    await _grant_licence(db, user)
    gateway = _ScriptedGateway(scripts=[_delta_events(_quiz_json())])
    application = _app(gateway, session_factory, _auth_context(user))
    await db.commit()
    client = _client(application)

    # 直查命中元信息页：不得把地图内容当素材，走拒答短路。
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "diagnostic", "chapter": "学习地图"},
    )
    events = _sse_events(response.text)
    assert [event["type"] for event in events] == ["delta", "done"]
    assert events[0]["text"] == REFUSAL_TEMPLATE
    assert gateway.calls == []

    # 检索兜底：查询词同时命中地图与正文时，只取正文。
    response = await client.post(
        _QUIZ.format(slug="book-a"),
        json={"session_type": "diagnostic", "chapter": "极限 定义 正文"},
    )
    assert response.status_code == 200
    mode, messages = gateway.calls[0]
    assert mode is RoutingMode.QUIZ
    joined = "\n".join(message["content"] for message in messages)
    assert _A_MARKER in joined
    assert "水问素材" not in joined
