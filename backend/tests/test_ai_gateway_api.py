"""API 层：网关的进程单例、SSE 端点、后台只读计数。

为什么单例语义要单独测
--------------------
:class:`AIGateway` 持有**跨请求累积**的状态：熔断器的「连续 3 次失败」、准入闸的
在途计数、A8 的降档建议。若每个请求新建一个网关，这些状态每次归零，于是：

* A3 永远凑不满 3 次连续失败 → 熔断器形同虚设；
* A5 的在途计数永远是 1 → 双层舱壁形同虚设；
* A8 的降档建议每次都丢 → 通道会一直被 429。

三条都是「测试全绿但功能全废」的形状，因为单看一次请求，行为完全正确。所以这里
钉的是「两次调用返回同一个对象」，而不是「端点能用」。

为什么 ``X-Accel-Buffering: no`` 要断言
------------------------------------
A1 要求逐 chunk 透传。但 nginx 默认会把上游响应**缓冲**下来再转发（既有
``admin/audit.py`` 的注释专门说过这件事）。少了这个头，我们的 SSE 在 nginx 之后
就退化成一整段 —— 前端表现是「转圈很久 → 一次性全文」，而 A1 明令禁止这个形状。
单元测不出 nginx 的行为，但能钉住「头有没有发出去」。

后台计数为什么是只读端点
----------------------
门禁 1 要「后台可见失败计数」。I16 的模型通道页要显示健康分 / 冷却剩余 / 成功数 /
失败数，而这些数活在**进程内**的熔断器里（不在数据库 —— A3 的状态本就是内存态，
数据库那两列是镜像）。所以必须有一个端点把它们暴露出来，否则运营在后台什么都看不
到，「后台可见」就无从验证。

I20 的纪律：**路由与降级规则、阈值编辑框永远不给**。所以这个端点只返回计数与健康
态，不返回 base_url、不返回 Key（连掩码都不返回 —— 掩码是 I16 改 Key 表单的职责，
属后续阶段），也不返回任何可调阈值。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_user_context
from app.api.isolation import ResolvedSpace, get_request_scope
from app.api.v1 import ai as ai_api
from app.core.deps import get_db
from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.breaker import BreakerState, CircuitBreaker, FailureKind
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode, describe_status
from app.services.auth import AuthContext
from app.services.rag_context import Passage

# 不设 pytestmark：pyproject.toml 里 ``asyncio_mode = "auto"`` 已自动接管 async
# 测试函数。加模块级 mark 会把它套到本文件里那些**同步**的 describe_status 测试上，
# 触发 PytestWarning（项目把 warning 视为脏输出）。


# ---------------------------------------------------------------------------
# 假网关
# ---------------------------------------------------------------------------


class _FakeGateway:
    """一个可编程的假网关，用来驱动端点而不碰上游。

    Attributes:
        events: ``stream()`` 要产出的事件。
        raise_on_stream: ``stream()`` 一开始就抛的异常（测 A11 拒答路径）。
        calls: 收到的 ``(mode, messages)`` 列表 —— 用来断言端点把模式传对了。
    """

    def __init__(
        self,
        *,
        events: list[GatewayEvent] | None = None,
        raise_on_stream: Exception | None = None,
    ) -> None:
        """建假网关。

        Args:
            events: 要产出的事件，默认一个 delta 加一个 done。
            raise_on_stream: 要在流开始时抛的异常。
        """
        self.events = events if events is not None else [
            GatewayEvent(GatewayEventKind.DELTA, text="你好"),
            GatewayEvent(GatewayEventKind.DONE),
        ]
        self.raise_on_stream = raise_on_stream
        self.calls: list[tuple[RoutingMode, list[dict[str, str]]]] = []

    async def ensure_available(self, mode: RoutingMode) -> None:
        """模拟开流前的预检（A11 拒答要在这里抛，而非流内）。

        Args:
            mode: 路由模式。

        Raises:
            Exception: ``raise_on_stream`` 给定时。真实网关在这里抛
            ``NoChannelAvailable``；假网关复用同一个注入点，因为端点对两者的处置
            完全一样（转成 503 JSON）。
        """
        if self.raise_on_stream is not None:
            raise self.raise_on_stream

    async def stream(
        self, *, mode: RoutingMode, messages: Any, request_id: str | None = None
    ) -> AsyncIterator[GatewayEvent]:
        """产出预设事件。

        Args:
            mode: 路由模式。
            messages: 对话消息。
            request_id: 请求标识。

        Yields:
            AsyncIterator[GatewayEvent]: 预设事件。

        Raises:
            Exception: ``raise_on_stream`` 给定时。
        """
        self.calls.append((mode, list(messages)))
        if self.raise_on_stream is not None:
            raise self.raise_on_stream
        for event in self.events:
            yield event


# ---------------------------------------------------------------------------
# 装配
# ---------------------------------------------------------------------------


def _auth_context() -> AuthContext:
    """造一个假的已登录读者上下文。

    Returns:
        AuthContext: 只填端点真正读的字段（``user.id``）。
    """
    user = type("U", (), {"id": uuid.uuid4(), "role": "user", "email": "r@example.com"})()
    session = type("S", (), {"id": uuid.uuid4()})()
    return AuthContext(user=user, session=session, audience="kb-site-user")  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _stub_rag(monkeypatch: pytest.MonkeyPatch) -> None:
    """把检索与画像打桩成非空，让中继层测试不必建库。

    本文件测的是 **SSE 中继层**（逐帧透传、queued 位次、mode 传递、中途 error），
    与 C4 检索、C5 预算无关 —— 那两件事在 ``test_stage_p1_4_rag.py`` 用真迁移库测。

    打桩必须返回**非空** passages：端点在检索为空时会短路返回 C4 拒答模板、根本不进
    ``stream()``，那样下面所有中继断言就都测不到（会退化成「测拒答」）。
    """

    async def _fake_retrieve(
        session: Any, scope: Any, *, space_id: Any, query: str, limit: int = 4, **kwargs: Any
    ) -> list[Passage]:
        return [Passage(title="极限与连续", text="epsilon 的定义", score=1.0)]

    async def _fake_profile(
        session: Any, *, user_id: Any, space_id: Any, **kwargs: Any
    ) -> str:
        return ""

    monkeypatch.setattr(ai_api, "retrieve_passages", _fake_retrieve)
    monkeypatch.setattr(ai_api, "build_learning_profile", _fake_profile)

    # v1.9 的试用日限与 1.2.1 的台账写入都拿**真会话**查库/写库，而本文件的
    # get_db 覆盖是 None 占位（见 _app 注释）—— 不打桩就会在 bump_ai_usage 里
    # 炸 NoneType。这两件事的真实行为分别由试用/台账专项测试用真库覆盖，
    # 本文件只测 SSE 中继层，计数与落台账不是这里的被测对象。
    import app.services.access_service as access_service
    import app.services.ai_content_service as ai_content_service

    async def _fake_bump(session: Any, user: Any, **kwargs: Any) -> int:
        return 0

    async def _fake_record(session: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(access_service, "bump_ai_usage", _fake_bump)
    monkeypatch.setattr(ai_content_service, "record_user_input", _fake_record)


def _app(gateway: object) -> FastAPI:
    """建一个只挂了 AI 路由、且鉴权与网关都被替换掉的 app。

    **必须注册项目的异常处理器**：本文件有三条测试断言的是错误响应的形状
    （校验失败 400、拒答 503 JSON），而那正是 :func:`register_exception_handlers`
    的职责。裸 ``FastAPI()`` 会把 ``RequestValidationError`` 渲染成框架默认的 422、
    把 ``NoChannelAvailable`` 渲染成默认 500 —— 测试就会去断言一个生产里根本不会
    出现的形状。测试 app 要镜像生产装配，否则测的是 FastAPI 的默认行为而不是本项目。

    Args:
        gateway: 假网关。

    Returns:
        FastAPI: 可用的 app。
    """
    from app.core.errors import register_exception_handlers

    application = FastAPI()
    register_exception_handlers(application)

    async def _override_user() -> AuthContext:
        return _auth_context()

    class _StubResult:
        """空查询结果：配置键一律视为未设置（走端点默认值）。"""

        def scalar_one_or_none(self) -> None:
            return None

    class _StubSession:
        """支持 commit 与空配置查询的占位会话。

        v1.2.4 起 chat 端点在落提问台账后**显式 commit**（流式响应体运行时
        请求会话已被 FastAPI 关闭，见 ai.py 注释），None 占位会在 commit 处炸
        NoneType。检索/画像/台账函数都已打桩不碰会话，给个 no-op commit 即可。
        v2.0.5：端点还会 get_config 读联网开关/系统提示词（_get_row →
        session.execute），占位会话补一个返回空结果的 execute，配置走默认。
        """

        async def commit(self) -> None:
            return None

        async def execute(self, *args: Any, **kwargs: Any) -> _StubResult:
            return _StubResult()

    async def _override_db() -> AsyncIterator[Any]:
        # 端点用会话查检索与画像，但本文件把两者都打桩了（见 ``_stub_rag``），
        # 会话只剩显式 commit 一个用途 —— 占位对象带 no-op commit 即可，建真会话反而要建库。
        yield _StubSession()

    async def _override_scope() -> Any:
        # scope_from_context 要读 user.entitlement（一次真查询）。打桩掉的检索不读它，
        # 所以给个占位对象即可。真实的 space 收窄在 test_stage_p1_4_rag.py 里用真库测。
        return object()

    def _override_space() -> ResolvedSpace:
        return ResolvedSpace(space_id=uuid.uuid4(), name="书 A")

    application.dependency_overrides[get_user_context] = _override_user
    application.dependency_overrides[ai_api.get_gateway] = lambda: gateway
    # C4/C5 给端点加了三个新依赖。这里逐个覆盖成占位实现，是为了让本文件继续只测
    # **SSE 中继层**而不必建库；这三者的真实行为在 test_stage_p1_4_rag.py 用真迁移库
    # 测（跨书拒绝、body 夹带 space_id 400、预算裁剪、system 注入过滤）。
    application.dependency_overrides[get_db] = _override_db
    application.dependency_overrides[get_request_scope] = _override_scope
    application.dependency_overrides[ai_api.resolve_space_from_slug] = _override_space

    # 必须在**装饰完路由之后**再 include：include_router 在调用时就快照路由表，
    # 提前 include 会注册一个空路由表，之后所有请求都 404（P1-2 踩过的坑）。
    application.include_router(ai_api.router, prefix="/api/v1")
    return application


async def _client(application: FastAPI) -> AsyncClient:
    """建一个 ASGI 客户端。

    Args:
        application: 被测 app。

    Returns:
        AsyncClient: 已绑定 transport 的客户端。
    """
    return AsyncClient(transport=ASGITransport(app=application), base_url="http://test")


def _sse_lines(body: str) -> list[dict[str, Any]]:
    """把 SSE 响应体解析成事件字典列表。

    Args:
        body: 响应体原文。

    Returns:
        list[dict[str, Any]]: 每个 ``data:`` 载荷解析后的对象。
    """
    events: list[dict[str, Any]] = []
    for block in body.split("\n\n"):
        for line in block.split("\n"):
            if line.startswith("data:"):
                payload = line[len("data:") :].strip()
                if payload:
                    events.append(json.loads(payload))
    return events


# ---------------------------------------------------------------------------
# 单例语义
# ---------------------------------------------------------------------------


def test_get_gateway_returns_the_same_instance_across_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """两次 ``get_gateway()`` 返回**同一个**对象（跨请求状态累积的前提）。

    见模块 docstring：每请求新建一个网关的话，熔断、舱壁、降档三套机制会同时失效，
    而单看一次请求的行为完全正确 —— 所有测试都绿，生产里 429 满天飞。
    """
    monkeypatch.setattr(ai_api, "_gateway", None)
    first = ai_api.get_gateway()
    second = ai_api.get_gateway()

    assert first is second
    ai_api.reset_gateway()


def test_reset_gateway_drops_the_singleton(monkeypatch: pytest.MonkeyPatch) -> None:
    """``reset_gateway()`` 之后拿到的是新对象（配置热更新与测试都需要）。

    A13 要求阈值可线上调整。调整之后必须有个办法让新值生效，否则「不改代码即可
    调整」仍然要重启才起作用 —— 而重启正是运维最不想做的事。
    """
    monkeypatch.setattr(ai_api, "_gateway", None)
    first = ai_api.get_gateway()
    ai_api.reset_gateway()
    second = ai_api.get_gateway()

    assert first is not second
    ai_api.reset_gateway()


# ---------------------------------------------------------------------------
# SSE 端点（A1）
# ---------------------------------------------------------------------------


async def test_chat_endpoint_streams_sse_events() -> None:
    """``POST /api/v1/ai/spaces/{slug}/chat`` 以 ``text/event-stream`` 逐事件返回（A1）。"""
    gateway = _FakeGateway()
    async with await _client(_app(gateway)) as client:
        response = await client.post(
            "/api/v1/ai/spaces/book-a/chat", json={"messages": [{"role": "user", "content": "hi"}]}
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _sse_lines(response.text)
    kinds = [e["type"] for e in events]
    assert "delta" in kinds
    assert "done" in kinds


async def test_the_stream_is_not_buffered_by_nginx() -> None:
    """响应带 ``X-Accel-Buffering: no``（A1 逐 chunk 透传能穿过 nginx 的前提）。

    少了这个头，nginx 会把整段响应缓冲后再转发，前端的体验就退回「转圈很久 →
    一次性全文」—— 正是 A1 明令禁止的形状。既有的 ``admin/audit.py`` 为同一件事
    加过这个头，注释里写明了原因。
    """
    gateway = _FakeGateway()
    async with await _client(_app(gateway)) as client:
        response = await client.post(
            "/api/v1/ai/spaces/book-a/chat", json={"messages": [{"role": "user", "content": "hi"}]}
        )

    assert response.headers["x-accel-buffering"] == "no"
    # 流式响应不得声明 Content-Length：长度在生成完之前不可知，猜一个会截断内容。
    assert "content-length" not in response.headers
    assert response.headers["cache-control"] == "no-store"


async def test_the_requested_mode_reaches_the_gateway() -> None:
    """端点把请求里的模式如实传给网关（A11 的路由依据）。

    三种模式走的是**不同的通道**（费曼与命题优先 4.7-Flash，问答优先 250414），所以
    模式传错等于路由全错 —— 而症状只是「费曼很慢」，很难联想到是模式没传对。
    """
    gateway = _FakeGateway()
    async with await _client(_app(gateway)) as client:
        await client.post(
            "/api/v1/ai/spaces/book-a/chat",
            json={"mode": "feynman", "messages": [{"role": "user", "content": "讲"}]},
        )

    assert gateway.calls
    assert gateway.calls[0][0] is RoutingMode.FEYNMAN


async def test_an_unknown_mode_is_rejected_before_any_stream_starts() -> None:
    """未知模式返回 400，而不是默默按问答处理。

    静默回退会让「费曼」变成「问答」，用户看到的是一个答非所问的普通回答 —— 而
    K4 要求错误提示是人话，前提是**要报错**。
    """
    gateway = _FakeGateway()
    async with await _client(_app(gateway)) as client:
        response = await client.post(
            "/api/v1/ai/spaces/book-a/chat", json={"mode": "nonsense", "messages": []}
        )

    assert response.status_code == 400
    assert gateway.calls == []


async def test_empty_messages_are_rejected() -> None:
    """空消息列表返回 400（不发一个没有内容的请求去烧通道槽）。"""
    gateway = _FakeGateway()
    async with await _client(_app(gateway)) as client:
        response = await client.post(
        "/api/v1/ai/spaces/book-a/chat", json={"mode": "chat", "messages": []}
    )

    assert response.status_code == 400
    assert gateway.calls == []


async def test_refusal_arrives_as_a_plain_503_not_a_broken_stream() -> None:
    """无可用通道时在 SSE 开始**之前**返回 503 JSON（A11 拒答 + K4 人话化）。

    这条区分很重要：一旦 SSE 头发出去，状态码就改不了了，此时再失败只能表现为
    「一条开了头又断掉的流」，前端无从知道是「没有通道」还是「网络断了」。所以在
    进入流之前就把拒答抛出来，让统一错误处理渲染成正常的 ``{code, msg, trace_id}``。
    """
    from app.services.ai_gateway.routing import NoChannelAvailable

    gateway = _FakeGateway(raise_on_stream=NoChannelAvailable())
    async with await _client(_app(gateway)) as client:
        response = await client.post(
            "/api/v1/ai/spaces/book-a/chat",
            json={"mode": "chat", "messages": [{"role": "user", "content": "hi"}]},
        )

    assert response.status_code == 503
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert body["msg"]
    # K4：不暴露 traceback、状态码原文、英文异常。
    assert "Traceback" not in body["msg"]


async def test_a_mid_stream_error_is_delivered_inside_the_stream() -> None:
    """流中途的失败以 ``error`` 事件送达，而不是让连接裸断（K4 + A9）。

    此时 SSE 头已经发出、状态码已是 200，改不了了。所以正确做法是在流里发一个
    人话的 error 事件 —— 前端据此显示「回答中断，点击重试」并保留用户输入（A9 +
    K1），而不是显示一个空回答或一条断流。
    """
    gateway = _FakeGateway(
        events=[
            GatewayEvent(GatewayEventKind.DELTA, text="前半"),
            GatewayEvent(GatewayEventKind.ERROR, text="回答中断，请点击重试"),
        ]
    )
    async with await _client(_app(gateway)) as client:
        response = await client.post(
            "/api/v1/ai/spaces/book-a/chat",
            json={"mode": "chat", "messages": [{"role": "user", "content": "hi"}]},
        )

    assert response.status_code == 200
    events = _sse_lines(response.text)
    errors = [e for e in events if e["type"] == "error"]
    assert errors
    assert "回答中断" in errors[0]["text"]
    # 已经吐出的内容仍在流里（前端要保留它，A9 禁止续传但也不该丢掉已展示的部分）。
    assert any(e.get("text") == "前半" for e in events)


async def test_a_queued_event_carries_its_position() -> None:
    """排队位次以 ``queued`` 事件送达（A5「前面约 N 个请求」/ K2）。"""
    gateway = _FakeGateway(
        events=[
            GatewayEvent(GatewayEventKind.QUEUED, position=3),
            GatewayEvent(GatewayEventKind.DELTA, text="好"),
            GatewayEvent(GatewayEventKind.DONE),
        ]
    )
    async with await _client(_app(gateway)) as client:
        response = await client.post(
            "/api/v1/ai/spaces/book-a/chat",
            json={"mode": "chat", "messages": [{"role": "user", "content": "hi"}]},
        )

    events = _sse_lines(response.text)
    queued = [e for e in events if e["type"] == "queued"]
    assert queued
    assert queued[0]["position"] == 3


async def test_an_unknown_position_is_sent_as_null_not_a_made_up_number() -> None:
    """算不出位次时发 ``null``，前端只显示「正在排队」（A5 禁止编造数字）。

    降级模式下（A12）没有 Redis list，位次算不出来。此时若编一个 0 或 1 发出去，
    用户会看到「前面约 1 个请求」而实际可能排着几十个 —— A5 明写「算不出只显示
    正在排队」，所以 null 是唯一诚实的取值。
    """
    gateway = _FakeGateway(
        events=[
            GatewayEvent(GatewayEventKind.QUEUED, position=None),
            GatewayEvent(GatewayEventKind.ERROR, text="AI 繁忙，请稍后再试"),
        ]
    )
    async with await _client(_app(gateway)) as client:
        response = await client.post(
            "/api/v1/ai/spaces/book-a/chat",
            json={"mode": "chat", "messages": [{"role": "user", "content": "hi"}]},
        )

    events = _sse_lines(response.text)
    queued = [e for e in events if e["type"] == "queued"]
    assert queued
    assert queued[0]["position"] is None


# ---------------------------------------------------------------------------
# 后台只读计数（门禁 1 的「后台可见失败计数」）
#
# 这里测的是**纯函数** ``describe_status``，不是 HTTP 端点。理由是分工：
#
# * 端点本体只有三行（查库 → 调函数 → 包 ``ok()``），没有逻辑可测；
# * 真正的逻辑（把通道行与运行时熔断态合并、剔除 Key 与 base_url）全在那个函数里，
#   而它不需要数据库也不需要 HTTP，能直接测；
# * 「路由挂上了吗」与「普通用户拿得到 403 吗」由既有门禁负责 ——
#   ``tests/test_router_assembly.py`` 遍历 ``app/api/v1`` 全部子模块断言已挂载，
#   ``tests/test_stage_p1_2_role_guard.py`` **实时枚举**所有 ``/api/v1/admin/*``
#   路由断言读者 token 一律 403（P1-2 交接文档明写「将来新增后台路由自动被 I7
#   门禁覆盖」）。所以本文件只需断言路径落在 admin 前缀下。
# ---------------------------------------------------------------------------


class _InspectableGateway:
    """暴露熔断器与降档建议的假网关，供 :func:`describe_status` 读取。

    刻意**完整镜像** :class:`AIGateway` 的只读接口：若缺字段，被测函数就得写
    ``getattr(gw, "degraded", False)`` 之类的兜底 —— 那是让生产代码迁就测试的形状，
    而且会把「网关忘了暴露降级状态」这类真实缺陷悄悄掩盖掉。
    """

    def __init__(
        self,
        breakers: dict[uuid.UUID, CircuitBreaker],
        *,
        degraded: bool = False,
        alerts: list[Any] | None = None,
    ) -> None:
        """建假网关。

        Args:
            breakers: channel_id → 熔断器。
            degraded: Redis 是否不可用。
            alerts: 告警列表。
        """
        self._breakers = breakers
        self.degraded = degraded
        self.alerts: list[Any] = alerts or []
        self.suggestions: dict[uuid.UUID, int] = {}

    def breaker_for(self, channel_id: uuid.UUID) -> CircuitBreaker | None:
        """返回熔断器。

        Args:
            channel_id: 通道 id。

        Returns:
            CircuitBreaker | None: 熔断器；没跑过请求的通道为 None。
        """
        return self._breakers.get(channel_id)

    def suggested_concurrency(self, channel: ModelChannel) -> int:
        """返回 A8 建议值。

        Args:
            channel: 通道。

        Returns:
            int: 建议并发；没降过档就是登记值。
        """
        return self.suggestions.get(channel.id, channel.upstream_max_concurrency)


def _channel(
    name: str, *, model: str = "glm-4-flash-250414", upstream: int = 30, enabled: bool = True
) -> ModelChannel:
    """造一个不落库的通道。

    Args:
        name: 通道名。
        model: 模型标识。
        upstream: 上游真实并发。
        enabled: 启停。

    Returns:
        ModelChannel: 瞬态实例。
    """
    channel = ModelChannel(
        name=name,
        provider="zhipu",
        model=model,
        base_url="https://secret-upstream.test/v1",
        key_encrypted="gAAAAAB-secret-material",
        upstream_max_concurrency=upstream,
        weight=10,
        enabled=enabled,
        health_score=100,
    )
    channel.id = uuid.uuid4()
    return channel


def test_status_lists_disabled_and_unconfigured_channels_too() -> None:
    """状态里包含**停用**与**未配 Key** 的通道（I16 的启停开关要作用在它们上）。

    这条钉住的是「端点自己查库、而不是问网关要通道列表」这个设计决定。网关的
    loader 会跳过 disabled 与空 Key 的行（那是路由的正确行为），但 I16 的表格必须
    把它们显示出来 —— 否则运营在后台**看不到**自己刚停用的通道，也无法确认新加的
    通道到底有没有被识别，启停开关就成了单向门。
    """
    disabled = _channel("wire-off", enabled=False)
    unconfigured = _channel("wire-nokey")
    unconfigured.key_encrypted = ""
    healthy = _channel("wire-ok")

    payload = describe_status(
        [disabled, unconfigured, healthy], _InspectableGateway({}), global_valve=24, now=0.0
    )

    names = {row["name"] for row in payload["channels"]}
    assert names == {"wire-off", "wire-nokey", "wire-ok"}


def test_status_exposes_failure_counts() -> None:
    """失败计数与健康态在后台可见（门禁 1 的「后台可见失败计数」）。"""
    channel = _channel("wire-flaky")
    breaker = CircuitBreaker(rng=lambda: 0.0)
    breaker.record_failure(FailureKind.UPSTREAM_5XX, now=0.0)
    breaker.record_failure(FailureKind.UPSTREAM_429, now=0.0)

    payload = describe_status(
        [channel], _InspectableGateway({channel.id: breaker}), global_valve=24, now=0.0
    )

    row = payload["channels"][0]
    assert row["name"] == "wire-flaky"
    assert row["fail_count"] == 2
    assert row["rate_limited_count"] == 1
    assert row["state"] == BreakerState.CLOSED.value
    assert row["health_score"] < 100


def test_status_reports_an_open_breaker_and_its_cooldown() -> None:
    """熔断中的通道能看到状态与冷却剩余（I16 的「冷却剩余」列）。"""
    channel = _channel("wire-open")
    breaker = CircuitBreaker(cooldown_seconds=60.0, rng=lambda: 0.0)
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=0.0)

    payload = describe_status(
        [channel], _InspectableGateway({channel.id: breaker}), global_valve=24, now=0.0
    )

    row = payload["channels"][0]
    assert row["state"] == BreakerState.OPEN.value
    assert row["cooldown_remaining_seconds"] > 0


def test_status_surfaces_the_a8_downgrade_suggestion() -> None:
    """A8 的降档建议在后台可见（A8 要求「写日志提示我到后台改数」）。

    只写日志是不够的：J3 的日志按天切、gzip、只留 14 天，运营不会去翻。I16 的通道
    页必须显示「建议改成 24」，运营才知道该动哪个数。
    """
    channel = _channel("wire-429", upstream=30)
    breaker = CircuitBreaker(rng=lambda: 0.0)
    breaker.downgrade_on_429(channel)
    gateway = _InspectableGateway({channel.id: breaker})
    gateway.suggestions[channel.id] = 24

    payload = describe_status([channel], gateway, global_valve=24, now=0.0)

    row = payload["channels"][0]
    assert row["suggested_upstream_concurrency"] == 24
    assert row["upstream_max_concurrency"] == 30, "登记值要一并显示，否则看不出改了多少"


def test_status_reports_degradation_and_alerts() -> None:
    """降级状态与告警历史可见（A12 + I18 的告警历史列表：时间 / 触发条件 / 是否恢复）。"""
    from app.services.ai_gateway.admission import Alert

    gateway = _InspectableGateway(
        {},
        degraded=True,
        alerts=[Alert(reason="Redis 不可用", raised_at=1000.0, recovered=False)],
    )

    payload = describe_status([_channel("wire-degraded")], gateway, global_valve=24, now=0.0)

    assert payload["degraded"] is True
    assert payload["alerts"][0]["reason"] == "Redis 不可用"
    assert payload["alerts"][0]["recovered"] is False
    assert payload["alerts"][0]["raised_at"] == 1000.0


def test_status_never_leaks_key_or_base_url() -> None:
    """状态**绝不**返回 Key 与 base_url（C7：前端永不出现）。

    这是后台端点最容易犯的错：为了「方便排查」把通道行整个序列化出去。而 C7 是硬
    约束，后台页面对多个管理员可见，Key 一旦出现在响应体里就等于泄露给所有能打开
    后台的人。I20 也明说后台「永远看不到」的内容包括路由与降级规则。

    用「整个 payload 的 JSON 文本里不得出现这些子串」来断言，而不是逐字段检查
    白名单 —— 后者会在有人新增一个字段时静默失效。
    """
    payload = describe_status(
        [_channel("wire-secret")], _InspectableGateway({}), global_valve=24, now=0.0
    )

    body = json.dumps(payload, ensure_ascii=False, default=str)
    assert "secret-upstream.test" not in body, "base_url 泄露了"
    assert "gAAAAAB" not in body, "Key 密文泄露了"
    assert "key_encrypted" not in body
    assert "base_url" not in body


def test_status_exposes_the_global_valve() -> None:
    """全局阀在后台可见（I18 的「AI 有效并发上限当前值」）。

    A5 说全局阀是动态算出来的、不是固定值。既然它是算出来的，运营就必须能看到当前
    算出来是多少 —— 否则「加一行通道自动放宽、删一行自动收紧」这件事无从验证。
    """
    payload = describe_status(
        [_channel("wire-valve")], _InspectableGateway({}), global_valve=24, now=0.0
    )

    assert payload["global_valve"] == 24


def test_status_lists_channels_without_a_breaker_yet() -> None:
    """还没跑过请求的通道也要出现，且显示为 Closed / 0 失败。

    刚加的通道在后台不能是隐形的：运营要能确认它被识别了，然后才谈得上启停它。
    熔断器为 None 时不能报错，也不能显示成 Open（那会让运营以为新通道坏了）。
    """
    payload = describe_status(
        [_channel("wire-fresh")], _InspectableGateway({}), global_valve=24, now=0.0
    )

    rows = payload["channels"]
    assert len(rows) == 1
    assert rows[0]["name"] == "wire-fresh"
    assert rows[0]["state"] == BreakerState.CLOSED.value
    assert rows[0]["fail_count"] == 0
    assert rows[0]["rate_limited_count"] == 0


def test_status_marks_whether_a_channel_is_actually_usable() -> None:
    """状态里要能看出通道「是否真的可用」（配了 Key 且启用）。

    I16 只有三个可操作项：加通道、改 Key、启停。运营改完 Key 后必须能立刻确认
    「这条现在可用了」—— 否则他无法判断到底是 Key 填对了没有，只能靠发一次真实
    请求去试，而那正是 P1-1 交接文档警告的「空 Key 请求会把自己熔断」的路径。
    """
    configured = _channel("wire-ready")
    no_key = _channel("wire-nokey")
    no_key.key_encrypted = ""
    off = _channel("wire-off", enabled=False)

    payload = describe_status(
        [configured, no_key, off], _InspectableGateway({}), global_valve=24, now=0.0
    )
    usable = {row["name"]: row["usable"] for row in payload["channels"]}

    assert usable == {"wire-ready": True, "wire-nokey": False, "wire-off": False}


def test_the_sse_route_is_not_under_the_admin_prefix() -> None:
    """反过来：读者的 SSE 端点**不能**挂在 admin 前缀下，且**只能**按书访问。

    否则读者提问会被 role 守卫直接 403。这条与上一条配对，防止「统一挪到 admin 下」
    这种看起来整洁、实则毁掉读者功能的改法。

    第三条断言钉住 H1：对话入口必须带 ``{slug}`` 路径参数。若同时留一个不带 slug 的
    ``/ai/chat``，那就是一个绕过按书隔离的后门 —— space_id 会变成可选，C4 的「强制
    带 space_id」形同虚设。
    """
    from app.api.v1.router import api_router

    paths = {route.path for route in api_router.routes}

    assert "/ai/spaces/{slug}/chat" in paths, f"对话端点路径不对，现有路由：{sorted(paths)}"
    assert "/admin/ai/chat" not in paths
    assert "/ai/chat" not in paths, "存在不带 slug 的旁路对话入口，H1 的强制按书过滤被绕过"
