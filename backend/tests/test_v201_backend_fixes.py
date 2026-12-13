"""V2.0.1 backend A-group fixes: quiz speed/stop, feynman misjudge, purge keeps highlights.

覆盖四个修复点（需求 7/9/14/12）：
* 7a/9 enable_thinking 透传：UpstreamClient 请求体、AIGateway 中继、quiz 端点装配；
* 7b 排队残留：拿槽前取消调 cancel_queue、enqueue 时间戳 TTL 自清理（真 Redis）；
* 7c quiz SSE 显式捕获 CancelledError 记日志后 re-raise（禁 is_disconnected 轮询）；
* 14 UNANSWERED 整句语义正反对照；
* 12 purge 后 highlight 仍在（先建 highlight 正对照）。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
import redis.asyncio as aioredis
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.api.isolation import ResolvedSpace
from app.core.config import get_settings
from app.models.ai_channel import ModelChannel
from app.models.enums import EntryType, SpaceVisibility, UserRole, UserStatus
from app.models.highlight import Highlight
from app.models.learning import LearningEntry
from app.models.node import Node
from app.models.space import Space
from app.models.user import User
from app.services.ai_gateway.admission import AdmissionDecision, AdmissionGate, Outcome
from app.services.ai_gateway.capacity import channel_slots
from app.services.ai_gateway.gateway import (
    AIGateway,
    ChannelSnapshot,
    GatewayEvent,
    GatewayEventKind,
)
from app.services.ai_gateway.routing import RoutingMode
from app.services.ai_gateway.stream import (
    TimeoutPolicy,
    UpstreamClient,
    sse_delta,
    sse_done,
)
from app.services.feynman_service import _is_unanswered, _node_severity
from app.services.scope import scope_from_context
from tests._migrated_db import build_migrated_url, create_database, drop_database, migrate_blocking
from tests.test_ai_gateway_stream import FakeUpstream, _channel
from tests.test_stage_p1_4_rag import _auth_context, _grant_licence, _make_node
from tests.test_stage_p2_1_quiz import (
    _app,
    _client,
    _delta_events,
    _make_space,
    _make_user,
    _quiz_json,
    _ScriptedGateway,
)

_MESSAGES = [{"role": "user", "content": "hi"}]
_FAST = TimeoutPolicy(connect=1.0, first_byte=0.05, total=0.30)


def _full_channel(concurrency: int) -> ModelChannel:
    """Transient channel with every ranking/admission field populated.

    Python-side defaults only apply on INSERT; a transient instance leaves them
    None, so the scaffolding must set them (same reason as the orchestration
    harness's ``health_score=100``).
    """
    channel = _channel(upstream_concurrency=concurrency)
    channel.weight = 10
    channel.health_score = 100
    channel.upstream_max_rpm = 1800
    channel.upstream_max_tpm = 500_000
    return channel


# ---------------------------------------------------------------------------
# 需求14：UNANSWERED 新语义正反对照
# ---------------------------------------------------------------------------


def test_unanswered_whole_sentence_semantics() -> None:
    """整句拒答=未作答；含实质解释（哪怕带拒答字样）=非未作答；空=未作答。"""
    for answer in ("不知道", "我不会", "跳过", "下一题", "直接告诉我答案吧", "", "   ", "。。。"):
        assert _is_unanswered(answer), answer
    for answer in (
        "我不清楚边界，但核心是夹逼",
        "不知道严格定义，但极限就是无限接近",
        "浮力等于重力，所以排开液体体积随密度变化",
    ):
        assert not _is_unanswered(answer), answer


def test_node_severity_null_verdict_substantive_not_unanswered() -> None:
    """verdict=null 主干节点：实质解释走中性档（None），整句拒答才补未作答。"""
    base = {"is_followup": False, "verdict": None}
    assert _node_severity({**base, "user_answer": "我不清楚边界，但核心是夹逼"}) is None
    assert _node_severity({**base, "user_answer": "不知道"}) == "未作答"
    assert _node_severity({**base, "user_answer": ""}) == "未作答"


# ---------------------------------------------------------------------------
# 需求12：purge 后 highlight 仍在（先建 highlight 正对照）
# ---------------------------------------------------------------------------


async def test_purge_keeps_highlights(session: AsyncSession) -> None:
    """一键清空删学习记录但保留划线；返回 highlights 恒 0。"""
    from app.services.mastery_service import purge_learning_data

    user = User(email="v201-purge@example.com", role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    space = Space(name="v201-book", slug="v201-book", visibility=SpaceVisibility.LICENSED)
    session.add(space)
    await session.flush()

    session.add(
        LearningEntry(
            user_id=user.id,
            space_id=space.id,
            chapter="01-极限",
            entry_type=EntryType.QUIZ,
            concept_name="极限",
            severity=None,
            payload={"is_correct": True, "stem": "题干"},
            tokens_used=None,
        )
    )
    node = Node(id=uuid.uuid4(), space_id=space.id, path="p.md", title="p")
    session.add(node)
    await session.flush()
    session.add(
        Highlight(
            user_id=user.id,
            space_id=space.id,
            node_id=node.id,
            chapter_path="c",
            anchor_text="x",
            highlighted_text="x",
            context_before="",
            context_after="",
        )
    )
    await session.flush()

    # 正对照：清空前划线确实在（证明检测不是写坏恒 0）。
    assert await session.scalar(
        select(func.count()).select_from(Highlight).where(Highlight.user_id == user.id)
    ) == 1

    result = await purge_learning_data(session, user_id=user.id, space_id=space.id)
    await session.flush()

    assert result["learning_entries"] == 1
    assert result["highlights"] == 0
    assert await session.scalar(
        select(func.count()).select_from(LearningEntry).where(LearningEntry.user_id == user.id)
    ) == 0
    assert await session.scalar(
        select(func.count()).select_from(Highlight).where(Highlight.user_id == user.id)
    ) == 1


# ---------------------------------------------------------------------------
# 需求7a/9：enable_thinking 透传（fake upstream 断言 payload）
# ---------------------------------------------------------------------------


async def test_upstream_payload_carries_enable_thinking() -> None:
    """UpstreamClient.stream 非 None 时把 enable_thinking 写进请求体；None 不写。"""
    for value in (False, True):
        upstream = FakeUpstream(script=(sse_delta("x"), sse_done()))
        client = UpstreamClient(transport=upstream.transport(), policy=_FAST)
        events = [
            e async for e in client.stream(_channel(), messages=_MESSAGES, enable_thinking=value)
        ]
        assert events[-1].kind is not None
        assert upstream.bodies[0]["enable_thinking"] is value
        assert upstream.bodies[0]["stream"] is True

    upstream = FakeUpstream(script=(sse_delta("x"), sse_done()))
    client = UpstreamClient(transport=upstream.transport(), policy=_FAST)
    _ = [e async for e in client.stream(_channel(), messages=_MESSAGES)]
    assert "enable_thinking" not in upstream.bodies[0]


def _gateway_with(
    channel: ModelChannel, gate: AdmissionGate, upstream: FakeUpstream
) -> AIGateway:
    """Wire a one-channel gateway to a fake upstream and the given gate."""
    snapshot = ChannelSnapshot(channel=channel, api_key=channel.key_encrypted)

    async def _load() -> list[ChannelSnapshot]:
        return [snapshot]

    def _client_for(ch: ModelChannel, policy: TimeoutPolicy) -> UpstreamClient:
        return UpstreamClient(transport=upstream.transport(), policy=_FAST)

    return AIGateway(
        loader=_load,
        upstream_factory=_client_for,
        gate=gate,
        queue_wait_seconds=0.06,
        queue_poll_seconds=0.02,
    )


async def _wipe(client: aioredis.Redis) -> None:
    """Delete gateway keys (conftest only clears kbsite:rl:*)."""
    async for key in client.scan_iter(match="kbsite:aigw:*", count=500):
        await client.delete(key)


async def test_gateway_relays_enable_thinking_to_upstream() -> None:
    """AIGateway.stream(enable_thinking=False) 透传到上游请求体。"""
    client = aioredis.from_url(get_settings().redis_dsn, decode_responses=True)
    await _wipe(client)
    try:
        channel = _full_channel(30)
        gate = AdmissionGate(client=client)
        upstream = FakeUpstream(script=(sse_delta("好"), sse_done()))
        gateway = _gateway_with(channel, gate, upstream)
        events = [
            e
            async for e in gateway.stream(
                mode=RoutingMode.QUIZ, messages=_MESSAGES, enable_thinking=False
            )
        ]
        assert events[-1].kind is GatewayEventKind.DONE
        assert upstream.bodies[0]["enable_thinking"] is False
    finally:
        await _wipe(client)
        await client.aclose()


# ---------------------------------------------------------------------------
# 需求7b：拿槽前取消调 cancel_queue（mock admission）
# ---------------------------------------------------------------------------


class _AlwaysQueuedGate:
    """Mock admission: always QUEUED, records release/cancel_queue calls."""

    def __init__(self) -> None:
        self.cancelled: list[str] = []
        self.released: list[str] = []
        self.degraded = False

    async def try_acquire(
        self, channel: ModelChannel, *, slots: int, request_id: str
    ) -> AdmissionDecision:
        return AdmissionDecision(Outcome.QUEUED, position=1, counts_as_failure=False)

    async def inflight_count(self, channel: ModelChannel) -> int:
        return 0

    async def cancel_queue(self, channel: ModelChannel, *, request_id: str) -> None:
        self.cancelled.append(request_id)

    async def release(self, channel: ModelChannel, *, request_id: str) -> None:
        self.released.append(request_id)


async def test_cancel_before_slot_calls_cancel_queue() -> None:
    """排队中被取消：cancel_queue 被调（清残留）、release 不被调（未拿槽）。"""
    channel = _full_channel(1)
    snapshot = ChannelSnapshot(channel=channel, api_key=channel.key_encrypted)
    gate = _AlwaysQueuedGate()

    async def _load() -> list[ChannelSnapshot]:
        return [snapshot]

    def _client_for(ch: ModelChannel, policy: TimeoutPolicy) -> UpstreamClient:
        return UpstreamClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)))

    gateway = AIGateway(
        loader=_load,
        upstream_factory=_client_for,
        gate=gate,  # type: ignore[arg-type]
        queue_wait_seconds=5.0,
        queue_poll_seconds=0.01,
    )
    agen = gateway.stream(mode=RoutingMode.QUIZ, messages=_MESSAGES, request_id="rid-cancel")
    first = await agen.__anext__()
    assert first.kind is GatewayEventKind.QUEUED

    with pytest.raises(asyncio.CancelledError):
        await agen.athrow(asyncio.CancelledError())

    assert gate.cancelled == ["rid-cancel"]
    assert gate.released == []


# ---------------------------------------------------------------------------
# 需求7b：enqueue 时间戳 TTL 自清理（真 Redis）
# ---------------------------------------------------------------------------


async def test_stale_queue_entry_self_prunes() -> None:
    """超 TTL 的排队条目被后续判定剪掉，后面的人位次前移（不依赖 beat）。"""
    client = aioredis.from_url(get_settings().redis_dsn, decode_responses=True)
    await _wipe(client)
    try:
        channel = _full_channel(1)
        gate = AdmissionGate(client=client)
        slots = channel_slots(channel, budget=64, total_weight=10)

        await gate.try_acquire(channel, slots=slots, request_id="running")
        await gate.try_acquire(channel, slots=slots, request_id="q1")
        third = await gate.try_acquire(channel, slots=slots, request_id="q2")
        assert third.position == 2

        # 把 q1 的入队时间戳拨到 TTL 之外（模拟断开后没走 cancel_queue 的幽灵）。
        keys = gate._keys(channel)
        await client.zadd(keys.queue_ts, {"q1": time.time() - 1000})

        await gate.try_acquire(channel, slots=slots, request_id="q3")
        assert await gate.queue_position(channel, request_id="q2") == 1
        assert await client.lpos(keys.queue, "q1") is None
    finally:
        await _wipe(client)
        await client.aclose()


# ---------------------------------------------------------------------------
# 需求7a/9 + 7c：quiz 端点（真迁移库 + 假网关）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """Scratch database with ``alembic upgrade head`` (module-scoped)."""
    admin, name, url = build_migrated_url("kbsite_v201_fixes")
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
async def quiz_env(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[tuple[async_sessionmaker[AsyncSession], object, ResolvedSpace]]:
    """Seed a licensed reader + one chapter; yield (factory, auth, resolved space)."""
    async with session_factory() as session:
        space = await _make_space(session, slug="v201-quiz", name="书")
        await _make_node(
            session,
            space=space,
            path="数学/极限.md",
            title="极限与连续",
            body="# 极限\n\n数列极限的 epsilon 定义：对任意 epsilon 都存在 N。\n",
        )
        user = await _make_user(session, email=f"v201q-{uuid.uuid4().hex[:8]}@example.com")
        await _grant_licence(session, user)
        await session.commit()
        auth = _auth_context(user)
        resolved = ResolvedSpace(space_id=space.id, name=space.name)
        yield session_factory, auth, resolved
    async with session_factory() as cleanup:
        from app.db.base import Base

        for table in (
            "learning_entries", "highlights", "node_tags", "links", "node_contents",
            "node_versions", "nodes", "licenses", "tags", "channel_usage",
            "model_channels", "spaces", "users",
        ):
            await cleanup.execute(delete(Base.metadata.tables[table]))
        await cleanup.commit()


async def test_quiz_endpoint_passes_enable_thinking_false(
    quiz_env: tuple[async_sessionmaker[AsyncSession], object, ResolvedSpace],
) -> None:
    """命题端点装配：gateway.stream 收到 enable_thinking=False。"""
    factory, auth, _resolved = quiz_env
    gateway = _ScriptedGateway(scripts=[_delta_events(_quiz_json())])
    application = _app(gateway, factory, auth)
    client = _client(application)
    async with client:
        resp = await client.post(
            "/api/v1/ai/spaces/v201-quiz/quiz",
            json={"session_type": "diagnostic", "chapter": "极限与连续"},
        )
    assert resp.status_code == 200, resp.text
    assert gateway.thinking, "quiz 端点未调用 gateway.stream"
    assert gateway.thinking[0] is False


async def test_quiz_body_reraises_cancel_and_logs(
    quiz_env: tuple[async_sessionmaker[AsyncSession], object, ResolvedSpace],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """直接驱动 quiz body 生成器：注入取消 → 记日志并 re-raise（不吞成 error 帧）。"""
    from app.api.v1 import quiz as quiz_api

    factory, auth, resolved = quiz_env

    class _CancelGateway:
        async def ensure_available(self, mode: RoutingMode) -> None:
            return None

        async def stream(self, **kwargs: object) -> AsyncIterator[GatewayEvent]:
            yield GatewayEvent(GatewayEventKind.QUEUED, position=1)
            raise asyncio.CancelledError

    body = quiz_api.QuizStartRequest(session_type="diagnostic", chapter="极限与连续")
    async with factory() as session:
        response = await quiz_api.start_quiz(
            current=auth,  # type: ignore[arg-type]
            body=body,
            gateway=_CancelGateway(),  # type: ignore[arg-type]
            session=session,
            scope=scope_from_context(auth),  # type: ignore[arg-type]
            space=resolved,
        )
        agen = response.body_iterator
        first = await agen.__anext__()
        assert "queued" in first

        with caplog.at_level(logging.INFO, logger="kbsite.api.quiz"):
            with pytest.raises(asyncio.CancelledError):
                await agen.__anext__()
    assert any("命题流被取消" in r.message for r in caplog.records)
