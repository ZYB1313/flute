"""AI 网关编排层：把 A11 路由、A6 准入、A1/A2 流式、A9 重试、A3 熔断、A8 降档串起来。

为什么编排层要能被单独测
----------------------
下面每个零件都有自己的测试文件，但七条门禁考的全是**它们组合起来**的行为：
「Key 填错 → 熔断触发 → 自动跳过 → 不拖垮 worker」跨了路由、熔断、重试三层；
「连发 3 条 → 第 2、3 条入队 → 上游 0 个 429」跨了准入、熔断计数两层。零件全绿
而组合起来错，是这个项目反复出现过的失败模式（P1-2 交接文档记过「测试全绿 ≠
功能可用」）。所以这里用**假的通道装载器 + 假上游 + 真 Redis**把整条链路跑通：
不碰数据库、不碰网络，但每一层的真实代码都在跑。

Redis 为什么是真的
----------------
准入闸的全部价值在原子性（见 :mod:`tests.test_ai_gateway_admission` 的 docstring）。
编排测试要验的「占满槽后第二个请求排队且不打上游」正是那条原子性的下游后果，所以
这里连真 Redis，只有 A12 的降级用例才指向一个死端口。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field

import httpx
import pytest
import redis.asyncio as aioredis

from app.core.config import get_settings
from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.admission import AdmissionGate
from app.services.ai_gateway.breaker import BreakerState
from app.services.ai_gateway.gateway import (
    MAX_RETRIES,
    AIGateway,
    ChannelSnapshot,
    GatewayEvent,
    GatewayEventKind,
)
from app.services.ai_gateway.metrics import RequestOutcome, RequestRecord
from app.services.ai_gateway.routing import (
    MODEL_FLASH_47,
    MODEL_FLASH_250414,
    NoChannelAvailable,
    RoutingMode,
)
from app.services.ai_gateway.stream import (
    TimeoutPolicy,
    UpstreamClient,
    sse_delta,
    sse_done,
    sse_usage,
)

#: 毫秒级超时：验证逻辑，不等真秒数（理由同 stream 测试文件的 docstring）。
_FAST = TimeoutPolicy(connect=1.0, first_byte=0.05, total=0.30)

#: 排队等待也压到毫秒级，否则每条排队用例都要真等几秒。
_QUEUE_WAIT = 0.06
_QUEUE_POLL = 0.02

_MESSAGES = [{"role": "user", "content": "hi"}]


# ---------------------------------------------------------------------------
# 假上游
# ---------------------------------------------------------------------------


@dataclass
class FakeUpstream:
    """一个可编程的假上游。

    Attributes:
        script: 要吐的东西。``str`` 是 SSE 字节，:class:`Sleep` 是睡眠，
            :class:`Boom` 是吐到一半抛错。
        status: HTTP 状态码。
        requests: 收到几次请求 —— 「重试了几次」「有没有打到上游」都靠它断言。
        closed: ``aclose`` 被调用几次 —— 门禁 3「上游连接确实被关闭」。
    """

    script: Sequence[object] = field(default_factory=tuple)
    status: int = 200
    requests: int = 0
    closed: int = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        """记录请求并返回流式响应。

        Args:
            request: 传入的请求。

        Returns:
            httpx.Response: 由 ``status`` 与 ``script`` 决定的响应。
        """
        self.requests += 1
        return httpx.Response(self.status, stream=_FakeStream(self))

    def transport(self) -> httpx.MockTransport:
        """包成可注入的 transport。

        Returns:
            httpx.MockTransport: 传给 :class:`UpstreamClient`。
        """
        return httpx.MockTransport(self.handler)


@dataclass
class Sleep:
    """脚本元素：睡 ``seconds`` 秒。"""

    seconds: float


@dataclass
class Boom:
    """脚本元素：抛异常（模拟流中途断连）。"""

    exc: Exception


class _FakeStream(httpx.AsyncByteStream):
    """按 script 逐段吐字节。"""

    def __init__(self, upstream: FakeUpstream) -> None:
        """绑定假上游。

        Args:
            upstream: 提供 script 与计数器的对象。
        """
        self._upstream = upstream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """逐段产出。

        Yields:
            AsyncIterator[bytes]: SSE 字节。

        Raises:
            Exception: script 里出现 :class:`Boom` 时。
        """
        for item in self._upstream.script:
            if isinstance(item, Sleep):
                await asyncio.sleep(item.seconds)
            elif isinstance(item, Boom):
                raise item.exc
            else:
                yield bytes(str(item), "utf-8")

    async def aclose(self) -> None:
        """记录连接被关闭。"""
        self._upstream.closed += 1


# ---------------------------------------------------------------------------
# 装配
# ---------------------------------------------------------------------------


@pytest.fixture
async def gate_redis() -> AsyncIterator[aioredis.Redis]:
    """连到测试 Redis，前后清空 ``kbsite:aigw:*``（conftest 只清 ``kbsite:rl:*``）。

    Yields:
        AsyncIterator[aioredis.Redis]: 已连上的客户端。
    """
    client = aioredis.from_url(get_settings().redis_dsn, decode_responses=True)
    await _wipe(client)
    try:
        yield client
    finally:
        await _wipe(client)
        await client.aclose()


async def _wipe(client: aioredis.Redis) -> None:
    """删掉网关键。

    Args:
        client: Redis 客户端。
    """
    async for key in client.scan_iter(match="kbsite:aigw:*", count=500):
        await client.delete(key)


@dataclass
class Harness:
    """一套装配好的假环境。

    Attributes:
        snapshots: 通道快照（含明文 Key）。
        upstreams: 通道名 → 假上游。**可变**：测试可以替换某条通道的上游来改变
            它的行为（例如从 503 换成正常）。
        gateway: 被测网关。
        recorded: 埋点钩子收到的 :class:`RequestRecord`（含结局、in/out 拆分与时序）。
    """

    snapshots: list[ChannelSnapshot]
    upstreams: dict[str, FakeUpstream]
    gateway: AIGateway
    recorded: list[RequestRecord] = field(default_factory=list)


def _channel(
    *,
    model: str,
    name: str,
    upstream: int = 30,
    weight: int = 10,
    enabled: bool = True,
    key: str | None = None,
    rpm: int = 1800,
    tpm: int = 500_000,
) -> ModelChannel:
    """造一个不落库的通道。

    Args:
        model: 模型标识。
        name: 通道名。
        upstream: 上游真实并发。
        weight: 权重。
        enabled: 启停。
        key: 明文 Key；``None`` 表示用 ``key-<name>``。
        rpm: 上游每分钟请求数。
        tpm: 上游每分钟 token 数。

    Returns:
        ModelChannel: 瞬态实例，``id`` 已赋值。
    """
    plain = f"key-{name}" if key is None else key
    channel = ModelChannel(
        name=name,
        provider="zhipu",
        model=model,
        base_url=f"https://{name}.test/v1" if plain else "",
        key_encrypted=plain,
        upstream_max_concurrency=upstream,
        upstream_max_rpm=rpm,
        upstream_max_tpm=tpm,
        weight=weight,
        enabled=enabled,
        # 必须显式给：Python 侧 default 只在 INSERT 时应用，瞬态实例上是 None，
        # 而路由排序会拿它算 -health_score。生产库该列是 NOT NULL + server_default
        # 100，永不为 None —— 所以这是测试脚手架的责任，不是生产代码要防的。
        health_score=100,
    )
    channel.id = uuid.uuid4()
    return channel


def _harness(
    channels: list[ModelChannel],
    gate: AdmissionGate,
    *,
    upstreams: dict[str, FakeUpstream] | None = None,
) -> Harness:
    """把通道、假上游与网关装配起来。

    Args:
        channels: 通道列表。
        gate: 准入闸（真 Redis 或指向死端口的降级版）。
        upstreams: 通道名 → 假上游；缺省为每条通道建一个「吐一个字就结束」的。

    Returns:
        Harness: 装配好的测试环境。
    """
    pools = upstreams or {
        channel.name: FakeUpstream(script=(sse_delta("好"), sse_done()))
        for channel in channels
    }
    snapshots = [
        ChannelSnapshot(channel=channel, api_key=channel.key_encrypted) for channel in channels
    ]
    recorded: list[RequestRecord] = []

    async def _record_usage(record: RequestRecord) -> None:
        recorded.append(record)

    async def _load() -> list[ChannelSnapshot]:
        return snapshots

    def _client_for(channel: ModelChannel, policy: TimeoutPolicy) -> UpstreamClient:
        # 无视传入的 policy、一律用毫秒级的 _FAST：测试要快，A2 的真实秒数由
        # test_ai_gateway_stream.py 里那条「常量就是 A2 的数」钉住。
        return UpstreamClient(transport=pools[channel.name].transport(), policy=_FAST)

    gateway = AIGateway(
        loader=_load,
        upstream_factory=_client_for,
        metrics_sink=_record_usage,
        gate=gate,
        concurrency_budget=64,
        queue_wait_seconds=_QUEUE_WAIT,
        queue_poll_seconds=_QUEUE_POLL,
    )
    return Harness(snapshots=snapshots, upstreams=pools, gateway=gateway, recorded=recorded)


@pytest.fixture
def harness(gate_redis: aioredis.Redis):
    """返回一个「造 harness」的工厂，绑定到真 Redis 的准入闸。

    Args:
        gate_redis: Redis 客户端。

    Returns:
        工厂函数。
    """

    def build(
        channels: list[ModelChannel],
        *,
        upstreams: dict[str, FakeUpstream] | None = None,
        degraded: bool = False,
    ) -> Harness:
        if degraded:
            # 指向一个没人监听的端口：连接立刻被拒，等价于「Redis 停了」。
            dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1)
            gate = AdmissionGate(client=dead, degraded_quiet_seconds=0.0)
        else:
            gate = AdmissionGate(client=gate_redis)
        return _harness(channels, gate, upstreams=upstreams)

    return build


async def _drain(stream: AsyncIterator[GatewayEvent]) -> list[GatewayEvent]:
    """收集事件流。

    Args:
        stream: 网关事件流。

    Returns:
        list[GatewayEvent]: 全部事件。
    """
    return [event async for event in stream]


def _text_of(events: Sequence[GatewayEvent]) -> str:
    """把所有 delta 拼起来。

    Args:
        events: 事件序列。

    Returns:
        str: 完整回答文本。
    """
    return "".join(e.text for e in events if e.kind is GatewayEventKind.DELTA)


# ---------------------------------------------------------------------------
# A11：路由与拒答
# ---------------------------------------------------------------------------


async def test_chat_mode_uses_the_high_concurrency_model(harness) -> None:
    """普通问答走 250414，且**没有**打到 4.7-Flash 那条通道（A11）。

    断言「另一条上游 requests == 0」比只断言返回文本更重要：文本对了但两条通道
    都被打过，说明路由没生效、只是碰巧成功 —— 而 4.7-Flash 只有 1 并发，被普通
    问答占用会让费曼与命题全部排队。
    """
    flash47 = _channel(model=MODEL_FLASH_47, name="f47", upstream=1)
    flash250414 = _channel(model=MODEL_FLASH_250414, name="f250414", upstream=30)
    h = harness([flash47, flash250414])

    events = await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert _text_of(events) == "好"
    assert h.upstreams["f250414"].requests == 1
    assert h.upstreams["f47"].requests == 0


async def test_feynman_mode_uses_the_long_context_model(harness) -> None:
    """费曼走 4.7-Flash（A11）。"""
    flash47 = _channel(model=MODEL_FLASH_47, name="f47", upstream=1)
    flash250414 = _channel(model=MODEL_FLASH_250414, name="f250414", upstream=30)
    h = harness([flash47, flash250414])

    await _drain(h.gateway.stream(mode=RoutingMode.FEYNMAN, messages=_MESSAGES))

    assert h.upstreams["f47"].requests == 1
    assert h.upstreams["f250414"].requests == 0


async def test_refuses_when_no_channel_is_configured(harness) -> None:
    """所有通道都没配 Key → 拒答（A11 的最后一档）。

    这正是 A4 种子数据的初始状态（Key 为空串）。不跳过空 Key 的后果见 P1-1 交接
    文档：空 Key 请求必失败 → 计入 fail_count → 连续 3 次熔断 → 自己关掉自己。
    """
    no_key_a = _channel(model=MODEL_FLASH_47, name="a", key="")
    no_key_b = _channel(model=MODEL_FLASH_250414, name="b", key="")
    no_key_a.key_encrypted = ""
    no_key_b.key_encrypted = ""
    h = harness([no_key_a, no_key_b])

    with pytest.raises(NoChannelAvailable):
        await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert all(u.requests == 0 for u in h.upstreams.values())


# ---------------------------------------------------------------------------
# A9：重试预算
# ---------------------------------------------------------------------------


async def test_a_retryable_failure_switches_to_the_next_channel(harness) -> None:
    """首选通道 5xx → 自动切下一通道，用户仍拿到回答（门禁 1 的「自动跳过」）。"""
    broken = _channel(model=MODEL_FLASH_250414, name="broken", upstream=30)
    healthy = _channel(model=MODEL_FLASH_47, name="healthy", upstream=1)
    h = harness(
        [broken, healthy],
        upstreams={
            "broken": FakeUpstream(status=503),
            "healthy": FakeUpstream(script=(sse_delta("备用通道"), sse_done())),
        },
    )

    events = await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert _text_of(events) == "备用通道"
    assert h.upstreams["broken"].requests == 1
    assert h.upstreams["healthy"].requests == 1


async def test_retries_are_capped_at_two(harness) -> None:
    """重试最多 2 次 → 总尝试 3 次（A9 原文）。

    五条通道全 503：应当恰好打满 3 次然后放弃。若实现不设上限，通道表越长重试
    越多，一次上游故障会把 worker 占住很久（门禁 1 的「不拖垮 worker」）。
    """
    channels = [
        _channel(model=MODEL_FLASH_250414, name=f"bad{i}", upstream=30) for i in range(5)
    ]
    h = harness(
        channels,
        upstreams={channel.name: FakeUpstream(status=503) for channel in channels},
    )

    events = await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert sum(u.requests for u in h.upstreams.values()) == MAX_RETRIES + 1
    assert any(e.kind is GatewayEventKind.ERROR for e in events)


async def test_a_non_retryable_error_is_not_retried(harness) -> None:
    """401（Key 错了）**不重试、也不换通道**（A9 只允许幂等错误）。

    门禁 1 的核心：Key 填错时若重试三次，``fail_count`` 一次涨三、熔断来得更快，
    且 worker 被无谓占住三倍时间。换通道同样没意义 —— 401 说明「这个 Key 不对」，
    而别的通道的 Key 对不对与它无关；盲目 fall back 会把一条健康通道的槽也烧掉。
    """
    bad_key = _channel(model=MODEL_FLASH_250414, name="badkey", upstream=30)
    other = _channel(model=MODEL_FLASH_47, name="other", upstream=1)
    h = harness(
        [bad_key, other],
        upstreams={
            "badkey": FakeUpstream(status=401),
            "other": FakeUpstream(script=(sse_delta("不该被用到"), sse_done())),
        },
    )

    events = await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert h.upstreams["badkey"].requests == 1
    assert h.upstreams["other"].requests == 0
    assert any(e.kind is GatewayEventKind.ERROR for e in events)


async def test_content_already_emitted_is_never_retried(harness) -> None:
    """已经吐过内容后断开 → 不重试（A9：禁止续传）。

    续传会让用户看到重复内容。正确处置是前端静默重试一次（门禁 6），那时内容
    尚未展示。
    """
    channel = _channel(model=MODEL_FLASH_250414, name="halfway", upstream=30)
    backup = _channel(model=MODEL_FLASH_47, name="backup", upstream=1)
    h = harness(
        [channel, backup],
        upstreams={
            "halfway": FakeUpstream(
                script=(sse_delta("前半"), Boom(httpx.ReadError("peer closed")))
            ),
            "backup": FakeUpstream(script=(sse_delta("后半不该出现"), sse_done())),
        },
    )

    events = await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert h.upstreams["halfway"].requests == 1
    assert h.upstreams["backup"].requests == 0
    text = _text_of(events)
    assert "前半" in text
    assert "后半" not in text
    assert any(e.kind is GatewayEventKind.ERROR for e in events)


# ---------------------------------------------------------------------------
# A3：熔断
# ---------------------------------------------------------------------------


async def test_repeated_failures_open_the_breaker_and_skip_the_channel(harness) -> None:
    """连续失败 3 次后该通道熔断，之后的请求不再打上游（门禁 1 的「熔断触发 + 自动跳过」）。

    这里只有一条通道，所以熔断后**候选为空** → 抛 :class:`NoChannelAvailable`。
    这正是 A11 的「两者均不可用时才降级为拒答」：拒答发生在 SSE 开始**之前**，
    API 层因此还能返回正常的 503 JSON 而不是一条断掉的流。多通道场景下的「跳过」
    由 :func:`test_a_retryable_failure_switches_to_the_next_channel` 覆盖。
    """
    flaky = _channel(model=MODEL_FLASH_250414, name="flaky", upstream=30)
    h = harness([flaky], upstreams={"flaky": FakeUpstream(status=503)})

    for _ in range(3):
        await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    breaker = h.gateway.breaker_for(flaky.id)
    assert breaker is not None
    assert breaker.state is BreakerState.OPEN

    before = h.upstreams["flaky"].requests
    with pytest.raises(NoChannelAvailable):
        await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))
    # 熔断中：一次上游请求都不再发出 —— 这才是「跳过」的实证。
    assert h.upstreams["flaky"].requests == before


async def test_an_open_channel_is_skipped_in_favour_of_a_healthy_one(harness) -> None:
    """多通道时，熔断中的那条被跳过、健康的那条顶上（门禁 1 的「自动跳过」）。

    与上一条互补：上一条证明「不再打坏通道」，这一条证明「用户仍然得到服务」——
    两者合起来才是门禁 1 要的「熔断触发、自动跳过、不拖垮 worker」。
    """
    flaky = _channel(model=MODEL_FLASH_250414, name="flaky", upstream=30)
    healthy = _channel(model=MODEL_FLASH_47, name="healthy", upstream=1)
    h = harness(
        [flaky, healthy],
        upstreams={
            "flaky": FakeUpstream(status=503),
            "healthy": FakeUpstream(script=(sse_delta("顶上"), sse_done())),
        },
    )

    for _ in range(3):
        await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))
    assert h.gateway.breaker_for(flaky.id).state is BreakerState.OPEN  # type: ignore[union-attr]

    # 前 3 轮里 CHAT 首选 flaky（503）→ 可重试 → fall back 到 healthy 成功，所以
    # healthy 已经积累了几次请求。这里断言**增量**而不是绝对值：绝对值取决于前
    # 几轮 fall back 了几次，那是别的测试关心的事，写死在这里只会让本条脆弱。
    healthy_before = h.upstreams["healthy"].requests
    flaky_before = h.upstreams["flaky"].requests

    events = await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert _text_of(events) == "顶上"
    # 熔断中的那条：一次都没再打（这才是「跳过」的实证）。
    assert h.upstreams["flaky"].requests == flaky_before
    # 健康的那条：恰好顶上一次。
    assert h.upstreams["healthy"].requests == healthy_before + 1


async def test_a_bad_key_counts_toward_the_breaker(harness) -> None:
    """Key 错了的失败计入熔断计数（门禁 1 的「后台可见失败计数」）。"""
    bad_key = _channel(model=MODEL_FLASH_250414, name="badkey", upstream=30)
    h = harness([bad_key], upstreams={"badkey": FakeUpstream(status=401)})

    await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    breaker = h.gateway.breaker_for(bad_key.id)
    assert breaker is not None
    assert breaker.failure_count == 1


async def test_a_successful_call_clears_the_failure_streak(harness) -> None:
    """成功一次会清零**连续**失败计数（A3 的「连续」）。

    没有这条，一条偶尔抖动的通道迟早被累计失败误熔断。

    断言的是 ``consecutive_failures`` 而不是 ``failure_count``：后者是失败率维度
    的分子，**窗口滚过 60s 才归零**，一次成功不会清空它 —— 否则交替的
    「失败-成功-失败」永远攒不够失败率，A3 的第二个触发条件就废了。
    """
    channel = _channel(model=MODEL_FLASH_250414, name="ch", upstream=30)
    h = harness([channel], upstreams={"ch": FakeUpstream(status=503)})
    await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))
    await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))
    breaker = h.gateway.breaker_for(channel.id)
    assert breaker is not None
    assert breaker.consecutive_failures == 2
    assert breaker.failure_count == 2

    # 换成正常的上游。upstream_factory 每次现查 pools，所以替换即生效。
    h.upstreams["ch"] = FakeUpstream(script=(sse_delta("好了"), sse_done()))
    await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert breaker.state is BreakerState.CLOSED
    assert breaker.consecutive_failures == 0
    # 失败率窗口里那两次失败仍在（还没滚过 60s），这是设计而非 bug。
    assert breaker.failure_count == 2


# ---------------------------------------------------------------------------
# A8：实测 429 自动降档
# ---------------------------------------------------------------------------


async def test_a_real_429_downgrades_the_channel(harness) -> None:
    """上游真的返回 429 → 自动降档并留提示（A8）。

    429 意味着我们**猜错了上游能力**。不降档的话，网关会一直按登记值发请求、
    一直吃 429、一直计入失败率，直到把自己熔断 —— 而根因（能力值写大了）没人改。
    """
    channel = _channel(model=MODEL_FLASH_250414, name="ch", upstream=30)
    h = harness([channel], upstreams={"ch": FakeUpstream(status=429)})

    await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    breaker = h.gateway.breaker_for(channel.id)
    assert breaker is not None
    assert breaker.rate_limited_count == 1
    assert len(h.gateway.downgrade_notices) == 1
    # floor(30 × 0.8) = 24，与 breaker 单元测试里的降档系数一致。
    assert h.gateway.suggested_concurrency(channel) == 24


async def test_a_5xx_does_not_downgrade_the_channel(harness) -> None:
    """5xx 不降档（A8 的降档只针对 429）。

    5xx 说明上游**坏了**，不是我们**猜大了**。按 5xx 降档的话，上游一次抖动就会
    永久削弱我们的能力登记，且没有任何理由。
    """
    channel = _channel(model=MODEL_FLASH_250414, name="ch", upstream=30)
    h = harness([channel], upstreams={"ch": FakeUpstream(status=503)})

    await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    # 没降过档 → 维持登记值 30（不是 0：0 并发会让 I16 看起来像「这条通道该关掉」）。
    assert h.gateway.suggested_concurrency(channel) == 30
    assert h.gateway.downgrade_notices == []


# ---------------------------------------------------------------------------
# C7：埋点钩子（token 取响应体 usage）
# ---------------------------------------------------------------------------


async def test_usage_from_the_response_body_reaches_the_metrics_hook(harness) -> None:
    """响应体里的 usage 被送到埋点钩子（C7 禁止自估）。"""
    channel = _channel(model=MODEL_FLASH_250414, name="ch", upstream=30)
    h = harness(
        [channel],
        upstreams={
            "ch": FakeUpstream(
                script=(sse_delta("答"), sse_usage(prompt=13, completion=29), sse_done())
            )
        },
    )

    await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    # 断言整条记录而不只是 token 总数：in/out 必须**拆开**上报（旧契约只传一个
    # total，channel_usage 的 tokens_in / tokens_out 两列无从分别落值）。
    assert len(h.recorded) == 1
    record = h.recorded[0]
    assert record.channel_id == channel.id
    assert record.model == MODEL_FLASH_250414
    assert record.outcome is RequestOutcome.OK
    assert record.tokens_in == 13
    assert record.tokens_out == 29


async def test_a_failed_call_reports_no_usage(harness) -> None:
    """失败的调用不上报 token（没有 usage 就不记账，宁缺毋假）。"""
    channel = _channel(model=MODEL_FLASH_250414, name="ch", upstream=30)
    h = harness([channel], upstreams={"ch": FakeUpstream(status=503)})

    await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert h.recorded == []


# ---------------------------------------------------------------------------
# A6 / A7：准入与排队
# ---------------------------------------------------------------------------


async def test_a_saturated_channel_queues_without_hitting_upstream(harness) -> None:
    """1 并发通道被占满时，第二个请求排队且**不打上游**（门禁 7 的核心）。

    槽位用 :meth:`AdmissionGate.try_acquire` **直接占住**，而不是靠「上游很慢」来
    间接占用。后者是初版的写法，它有一个真实的竞态：要让槽位保持占用就得让上游
    在流中途挂住，可挂多久都可能撞上首字超时（0.05s）—— 超时一触发，``finally``
    就把槽释放了，第二个请求直接放行、永远排不到队。实测踩过（初版把上游睡眠写成
    0.05s，与首字超时恰好相等，于是稳定复现这个假失败）。

    直接占槽是确定性的，而且本条要考的本来就不是上游快慢，而是「槽满 → 排队 →
    不打上游」这条链路。
    """
    channel = _channel(model=MODEL_FLASH_47, name="solo", upstream=1)
    h = harness([channel])

    occupied = await h.gateway.gate.try_acquire(channel, slots=1, request_id="占位")
    assert occupied.outcome.value == "admitted"

    events = await _drain(h.gateway.stream(mode=RoutingMode.FEYNMAN, messages=_MESSAGES))
    await h.gateway.gate.release(channel, request_id="占位")

    assert any(e.kind is GatewayEventKind.QUEUED for e in events)
    # 上游一次都没被打到 → 上游侧 0 个 429（A6「第 2 个请求根本不发给上游」）。
    assert h.upstreams["solo"].requests == 0


async def test_queued_requests_do_not_count_as_failures(harness) -> None:
    """排队不计入失败率、不触发熔断（A7 + 门禁 7）。

    这条是 A7 的字面要求，也是网关不会「自己把自己关掉」的关键：高峰期本地限流
    拦下的请求若算失败，失败率飙升 → 熔断 → 全站拒答。
    """
    channel = _channel(model=MODEL_FLASH_47, name="solo", upstream=1)
    h = harness([channel])

    # 手工占满唯一的槽，然后连发多个请求让它们全部排队。
    decision = await h.gateway.gate.try_acquire(channel, slots=1, request_id="占位")
    assert decision.outcome.value == "admitted"

    for _ in range(6):
        events = await _drain(h.gateway.stream(mode=RoutingMode.FEYNMAN, messages=_MESSAGES))
        assert any(e.kind is GatewayEventKind.QUEUED for e in events)

    breaker = h.gateway.breaker_for(channel.id)
    assert breaker is not None
    assert breaker.failure_count == 0
    assert breaker.state is BreakerState.CLOSED
    assert h.upstreams["solo"].requests == 0


async def test_a_queued_request_proceeds_once_the_slot_frees(harness) -> None:
    """排队不是终点：槽位释放后请求会真的跑完（否则「排队」等于「拒绝」）。"""
    channel = _channel(model=MODEL_FLASH_47, name="solo", upstream=1)
    h = harness([channel])
    await h.gateway.gate.try_acquire(channel, slots=1, request_id="占位")

    async def _free_later() -> None:
        await asyncio.sleep(_QUEUE_POLL)
        await h.gateway.gate.release(channel, request_id="占位")

    releaser = asyncio.create_task(_free_later())
    events = await _drain(h.gateway.stream(mode=RoutingMode.FEYNMAN, messages=_MESSAGES))
    await releaser

    assert any(e.kind is GatewayEventKind.QUEUED for e in events)
    assert _text_of(events) == "好"


async def test_queue_position_is_reported_when_known(harness) -> None:
    """排队时给出「前面约 N 个请求」的位次（A5）。"""
    channel = _channel(model=MODEL_FLASH_47, name="solo", upstream=1)
    h = harness([channel])
    await h.gateway.gate.try_acquire(channel, slots=1, request_id="占位")

    events = await _drain(h.gateway.stream(mode=RoutingMode.FEYNMAN, messages=_MESSAGES))

    positions = [e.position for e in events if e.kind is GatewayEventKind.QUEUED]
    assert positions
    assert all(p is not None and p >= 1 for p in positions)


async def test_queue_gives_up_after_the_wait_budget(harness) -> None:
    """排队等不到槽就如实报错，不无限期挂着（K4 人话化 + J1 不占资源）。

    无限等待的后果是：单 worker 下每个排队的请求都占着一个协程与一条 HTTP 连接，
    几十个人排队就能把 worker 的连接耗尽 —— 那正是门禁 5「主站其他页面不受影响」
    要防的事。
    """
    channel = _channel(model=MODEL_FLASH_47, name="solo", upstream=1)
    h = harness([channel])
    await h.gateway.gate.try_acquire(channel, slots=1, request_id="占位")

    events = await _drain(h.gateway.stream(mode=RoutingMode.FEYNMAN, messages=_MESSAGES))

    assert any(e.kind is GatewayEventKind.ERROR for e in events)
    assert h.upstreams["solo"].requests == 0


# ---------------------------------------------------------------------------
# A12：Redis 不可用
# ---------------------------------------------------------------------------


async def test_gateway_still_serves_when_redis_is_down(harness) -> None:
    """Redis 挂了仍能服务（A12「降级接管」+ 门禁 4「非 AI 部分仍可访问」）。"""
    channel = _channel(model=MODEL_FLASH_250414, name="ch", upstream=30)
    h = harness([channel], degraded=True)

    events = await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert _text_of(events) == "好"
    assert h.gateway.degraded is True


async def test_degradation_raises_one_alert(harness) -> None:
    """降级触发告警（A12「同时触发告警」），且同一次故障只告警一次。"""
    channel = _channel(model=MODEL_FLASH_250414, name="ch", upstream=30)
    h = harness([channel], degraded=True)

    await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))
    await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert len(h.gateway.alerts) == 1


# ---------------------------------------------------------------------------
# 错误消息纪律（K4 + C7）
# ---------------------------------------------------------------------------


async def test_error_events_are_human_readable_and_leak_nothing(harness) -> None:
    """错误事件是人话，且不含 Key、base_url、model 名、状态码、traceback（K4 + C7）。"""
    channel = _channel(model=MODEL_FLASH_250414, name="ch", upstream=30)
    h = harness([channel], upstreams={"ch": FakeUpstream(status=503)})

    events = await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    errors = [e for e in events if e.kind is GatewayEventKind.ERROR]
    assert errors
    message = errors[0].text
    assert message
    for forbidden in ("Traceback", "key-ch", "ch.test", "503", "httpx"):
        assert forbidden not in message


async def test_the_decrypted_key_is_what_reaches_the_upstream() -> None:
    """发给上游的是**解密后**的明文 Key，不是 Fernet 密文。

    把密文当 Bearer 发出去的结果是 401，失败方向虽然安全（不泄露明文），但排查
    起来像「Key 填错了」，非常费时间 —— 而运营是前端小白，定位不了这种问题。
    """
    channel = _channel(model=MODEL_FLASH_250414, name="ch", upstream=30, key="plain-secret")
    seen: list[str] = []

    def _capture(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization", ""))
        return httpx.Response(200, stream=_FakeStream(FakeUpstream(script=(sse_done(),))))

    snapshots = [ChannelSnapshot(channel=channel, api_key="plain-secret")]

    async def _load() -> list[ChannelSnapshot]:
        return snapshots

    gateway = AIGateway(
        loader=_load,
        upstream_factory=lambda ch, policy: UpstreamClient(
            transport=httpx.MockTransport(_capture), policy=_FAST
        ),
        metrics_sink=None,
        gate=AdmissionGate(
            client=aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1),
            degraded_quiet_seconds=0.0,
        ),
        concurrency_budget=64,
        queue_wait_seconds=_QUEUE_WAIT,
        queue_poll_seconds=_QUEUE_POLL,
    )

    await _drain(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert seen == ["Bearer plain-secret"]


# ---------------------------------------------------------------------------
# v4.9.0：独占通道池（PBL 专属通道池）
# ---------------------------------------------------------------------------


def _reserve(h: Harness, channel: ModelChannel) -> None:
    """把一条通道标成被 PBL 独占（生产里由 loader 读 pbl_model_pool 标注）。"""
    for index, snap in enumerate(h.snapshots):
        if snap.channel.id == channel.id:
            h.snapshots[index] = ChannelSnapshot(
                channel=snap.channel, api_key=snap.api_key, reserved_for="pbl"
            )


async def test_pool_call_only_uses_pool_channels(harness) -> None:
    """带 only_channel_ids 的调用只在池里选，哪怕池外有排序更靠前的通道。"""
    public = _channel(model=MODEL_FLASH_250414, name="public")
    pbl = _channel(model=MODEL_FLASH_47, name="pbl")
    h = harness([public, pbl])
    _reserve(h, pbl)

    events = await _drain(
        h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES, only_channel_ids=(str(pbl.id),))
    )

    assert _text_of(events) == "好"
    assert h.upstreams["pbl"].requests == 1
    assert h.upstreams["public"].requests == 0


async def test_pool_call_never_falls_back_to_public_channels(harness) -> None:
    """池里的通道失败时报错，而不是落到公共通道和别的功能混着排队。"""
    public = _channel(model=MODEL_FLASH_250414, name="public")
    pbl = _channel(model=MODEL_FLASH_47, name="pbl")
    h = harness(
        [public, pbl],
        upstreams={
            "public": FakeUpstream(script=(sse_delta("好"), sse_done())),
            "pbl": FakeUpstream(status=503),
        },
    )
    _reserve(h, pbl)

    events = await _drain(
        h.gateway.stream(mode=RoutingMode.SOLVE, messages=_MESSAGES, only_channel_ids=(str(pbl.id),))
    )

    assert any(e.kind is GatewayEventKind.ERROR for e in events)
    assert h.upstreams["public"].requests == 0


async def test_pool_with_no_usable_channel_refuses(harness) -> None:
    public = _channel(model=MODEL_FLASH_250414, name="public")
    h = harness([public])
    with pytest.raises(NoChannelAvailable):
        await h.gateway.ensure_available(RoutingMode.SOLVE, only_channel_ids=(str(uuid.uuid4()),))


async def test_other_features_skip_reserved_channels(harness) -> None:
    """别的功能不占用 PBL 独占的通道，即使它在偏好表里排第一。"""
    reserved = _channel(model=MODEL_FLASH_250414, name="reserved")
    other = _channel(model=MODEL_FLASH_47, name="other")
    h = harness([reserved, other])
    _reserve(h, reserved)

    events = await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert _text_of(events) == "好"
    assert h.upstreams["other"].requests == 1
    assert h.upstreams["reserved"].requests == 0


async def test_reserved_channels_are_borrowed_when_nothing_else_is_left(harness) -> None:
    """后台把通道全划给 PBL 时，其他功能借用而不是直接拒答。"""
    reserved = _channel(model=MODEL_FLASH_250414, name="reserved")
    h = harness([reserved])
    _reserve(h, reserved)

    events = await _drain(h.gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert _text_of(events) == "好"
    assert h.upstreams["reserved"].requests == 1
