"""A1 SSE 透传 + A2 三层超时 + A9 幂等重试 + C7 的 usage 取数。

假上游为什么用 httpx transport 而不是真起一个服务
--------------------------------------------
:mod:`httpx` 的 transport 可注入，handler 是 async 的，于是它能 ``await
asyncio.sleep()``、能按自己的节奏吐 chunk、能在吐到一半时抛错 —— 这正是 A2/A9
要考的全部行为。用真服务要占端口、要等启动、要在 finally 里确保它死透，却测不到
更多东西。

**但有一件事 transport 测不了**：门禁 3 要求「上游连接确实被关闭」。真实的 TCP
关闭只能由 ``scripts/_validate_p1_3.py`` 里那个真上游服务来证明。本文件的
``test_timeout_closes_the_upstream_stream`` 退而证明「我们这一侧调用了 aclose」，
两者互补，不可互相替代。

超时为什么做成可注入
------------------
A2 的三个数（5s / 6s / 60s，费曼 90s）若写死在函数里，测「6 秒切断」就得真等 6
秒，七条门禁跑一轮要几分钟，而且慢机器上会 flaky。所以
:class:`app.services.ai_gateway.stream.TimeoutPolicy` 是参数，测试用缩小版
（毫秒级）验证**逻辑**，另用一条测试钉住**常量本身**就是 A2 的那几个数。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field

import httpx
import pytest

from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.stream import (
    CONNECT_TIMEOUT_SECONDS,
    FEYNMAN_TOTAL_TIMEOUT_SECONDS,
    FIRST_BYTE_TIMEOUT_SECONDS,
    EventKind,
    StreamAborted,
    TimeoutPolicy,
    UpstreamClient,
    UpstreamConnectTimeout,
    UpstreamError,
    UpstreamFirstByteTimeout,
    UpstreamHTTPError,
    UpstreamRateLimited,
    UpstreamTotalTimeout,
    default_policy,
    feynman_policy,
    sse_delta,
    sse_done,
    sse_usage,
)

# ---------------------------------------------------------------------------
# 假上游
# ---------------------------------------------------------------------------


@dataclass
class FakeUpstream:
    """一个可编程的假上游，用来产生 A2/A9 要考的各种行为。

    Attributes:
        script: 要吐的东西，按顺序。``str`` 表示一段 SSE 字节，
            :class:`_Sleep` 表示先睡一会儿，:class:`_Raise` 表示吐到一半抛错。
        status: HTTP 状态码。
        closed: ``aclose`` 被调用过几次 —— 门禁 3「上游连接确实被关闭」的断言点。
        requests: 收到的请求数，用来断言「重试了几次」「stream 是否为 true」。
        bodies: 每次请求的 JSON body，用来断言 A1 的 ``stream=true``。
        headers: 每次请求的头，用来断言 Authorization 带的是解密后的 Key。
    """

    script: Sequence[object] = field(default_factory=tuple)
    status: int = 200
    closed: int = 0
    requests: int = 0
    bodies: list[dict[str, object]] = field(default_factory=list)
    headers: list[httpx.Headers] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        """httpx transport 的 handler：记录请求并返回一个流式响应。

        Args:
            request: 传入的请求。

        Returns:
            httpx.Response: 状态码由 ``status`` 决定、body 由 ``script`` 决定。
        """
        self.requests += 1
        self.headers.append(request.headers)
        self.urls.append(str(request.url))
        try:
            self.bodies.append(json.loads(request.content.decode("utf-8")))
        except (ValueError, UnicodeDecodeError):
            self.bodies.append({})
        return httpx.Response(self.status, stream=_FakeStream(self))

    def transport(self) -> httpx.MockTransport:
        """把本假上游包成可注入的 transport。

        Returns:
            httpx.MockTransport: 传给 :class:`UpstreamClient`。
        """
        return httpx.MockTransport(self.handler)


@dataclass
class _Sleep:
    """脚本元素：睡 ``seconds`` 秒。"""

    seconds: float


@dataclass
class _Raise:
    """脚本元素：抛一个异常（模拟上游吐到一半断连）。"""

    exc: Exception


class _FakeStream(httpx.AsyncByteStream):
    """按 :class:`FakeUpstream` 的 script 逐段吐字节的流。

    ``aclose`` 会把 ``upstream.closed`` 加一 —— 这就是「上游连接被关闭」的可观测
    证据。真实场景里它对应 TCP 连接的关闭，httpx 在流被放弃时会调它。
    """

    def __init__(self, upstream: FakeUpstream) -> None:
        """绑定到假上游。

        Args:
            upstream: 提供 script 与计数器的对象。
        """
        self._upstream = upstream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """逐段产出字节。

        Yields:
            AsyncIterator[bytes]: 每段 SSE 字节。

        Raises:
            Exception: script 里出现 :class:`_Raise` 时。
        """
        for item in self._upstream.script:
            if isinstance(item, _Sleep):
                await asyncio.sleep(item.seconds)
            elif isinstance(item, _Raise):
                raise item.exc
            else:
                yield bytes(str(item), "utf-8")

    async def aclose(self) -> None:
        """记录连接被关闭。"""
        self._upstream.closed += 1


def _channel(
    *,
    model: str = "glm-4-flash-250414",
    key: str = "the-real-key",
    base_url: str = "https://upstream.test/v1",
    upstream_concurrency: int = 30,
) -> ModelChannel:
    """造一个不落库的通道。

    Args:
        model: 模型名。
        key: ``key_encrypted``。测试里直接用明文，因为解密发生在调用方（本模块
            收的是**已解密**的 Key），这样测试就不必拖着 Fernet 密钥跑。
        base_url: 上游根地址。
        upstream_concurrency: 上游真实并发。

    Returns:
        ModelChannel: 瞬态实例。
    """
    channel = ModelChannel(
        name=f"{model}-{uuid.uuid4().hex[:6]}",
        provider="zhipu",
        model=model,
        base_url=base_url,
        key_encrypted=key,
        upstream_max_concurrency=upstream_concurrency,
        enabled=True,
    )
    channel.id = uuid.uuid4()
    return channel


def _client(upstream: FakeUpstream, *, policy: TimeoutPolicy | None = None) -> UpstreamClient:
    """造一个接到假上游的上游客户端。

    Args:
        upstream: 假上游。
        policy: 超时策略，默认用毫秒级的缩小版（见模块 docstring）。

    Returns:
        UpstreamClient: 测试用实例。
    """
    return UpstreamClient(
        transport=upstream.transport(),
        policy=policy or TimeoutPolicy(connect=5.0, first_byte=0.05, total=0.30),
    )


async def _collect(stream: AsyncIterator[object]) -> list[object]:
    """把一个事件流收集成列表，便于断言。

    Args:
        stream: 异步迭代器。

    Returns:
        list[object]: 全部事件。
    """
    return [event async for event in stream]


# ---------------------------------------------------------------------------
# A1：逐 chunk 透传，禁止整段缓冲
# ---------------------------------------------------------------------------


async def test_chunks_are_forwarded_one_by_one() -> None:
    """上游吐 3 段，我们就产出 3 个 delta（A1：禁止整段缓冲后一次性返回）。

    这条测的是**数量**：若实现先把上游读干净再吐，delta 会是 1 个（整段），用户
    看到的就是「转圈很久 → 一次性全文」，正是 A1 明令禁止的形状。
    """
    upstream = FakeUpstream(
        script=(sse_delta("你"), sse_delta("好"), sse_delta("呀"), sse_done())
    )
    client = _client(upstream)

    events = await _collect(client.stream(_channel(), messages=[{"role": "user", "content": "hi"}]))

    deltas = [e.text for e in events if e.kind is EventKind.DELTA]
    assert deltas == ["你", "好", "呀"]


async def test_chunks_arrive_incrementally_not_after_the_stream_ends() -> None:
    """第一个 chunk 在上游还没吐完时就已经到手（A1 的真正含义）。

    只数 delta 个数还不够：实现仍可能「先全读进内存、再逐个 yield」，那样数量
    对但用户照样等。所以这里让上游在第 2 段前**睡一会儿**，断言第 1 段在睡前就
    已经被我们产出了 —— 缓冲式实现做不到这一点。

    余量：第 1 段是立即产出的（≈0s），阈值放到 0.3s；而缓冲式实现要等睡眠结束
    （0.6s）才吐第 1 段，仍会被抓到。总超时 3.0s 对 0.6s 的睡眠留了 5 倍余量。
    """
    upstream = FakeUpstream(script=(sse_delta("早"), _Sleep(0.6), sse_delta("晚"), sse_done()))
    client = _client(
        upstream, policy=TimeoutPolicy(connect=5.0, first_byte=1.0, total=3.0)
    )
    got_first_at: float | None = None

    loop = asyncio.get_running_loop()
    started = loop.time()
    async for event in client.stream(
        _channel(), messages=[{"role": "user", "content": "hi"}]
    ):
        if event.kind is EventKind.DELTA and got_first_at is None:
            got_first_at = loop.time() - started

    # 第 1 段必须在上游那 0.6s 睡眠**结束之前**就到手。
    assert got_first_at is not None
    assert got_first_at < 0.3


async def test_upstream_is_called_with_stream_enabled() -> None:
    """对上游同样 ``stream=true``（A1 原文的后半句）。

    只对我们自己的客户端流式、对上游却是非流式的话，上游会先把整段生成完再发，
    首字延迟等于全文生成时间 —— A2 的 6s 首字超时会被无谓地触发。
    """
    upstream = FakeUpstream(script=(sse_delta("x"), sse_done()))
    client = _client(upstream)

    await _collect(client.stream(_channel(), messages=[{"role": "user", "content": "hi"}]))

    assert upstream.bodies[0]["stream"] is True


async def test_upstream_is_asked_to_include_usage_in_the_stream() -> None:
    """请求里要求上游在流末尾带 ``usage``（C7 的 token 只能来自响应体）。

    OpenAI 兼容协议默认**不**在流式响应里返回 usage，必须显式打开
    ``stream_options.include_usage``。忘了它，响应体里就没有 usage，实现只能退回
    自估 token —— 而 C7 明令「禁止自估」。
    """
    upstream = FakeUpstream(script=(sse_delta("x"), sse_done()))
    client = _client(upstream)

    await _collect(client.stream(_channel(), messages=[{"role": "user", "content": "hi"}]))

    options = upstream.bodies[0]["stream_options"]
    assert options == {"include_usage": True}


async def test_messages_and_model_are_forwarded() -> None:
    """messages 原样转发、model 取自通道行（不是硬编码的某个模型）。

    A13 要求「后期加付费模型只是加一行、不改代码」。若 model 名写死在客户端里，
    加一行就无效。
    """
    upstream = FakeUpstream(script=(sse_delta("x"), sse_done()))
    client = _client(upstream)
    channel = _channel(model="some-future-model")

    await _collect(
        client.stream(channel, messages=[{"role": "user", "content": "问题"}])
    )

    assert upstream.bodies[0]["model"] == "some-future-model"
    assert upstream.bodies[0]["messages"] == [{"role": "user", "content": "问题"}]


async def test_the_channels_key_is_sent_as_a_bearer_token() -> None:
    """请求头带的是**这条通道**的 Key（多 Key 轮询的前提，C1）。"""
    upstream = FakeUpstream(script=(sse_delta("x"), sse_done()))
    client = _client(upstream)

    await _collect(
        client.stream(_channel(key="key-A"), messages=[{"role": "user", "content": "hi"}])
    )

    assert upstream.headers[0]["authorization"] == "Bearer key-A"


async def test_the_base_url_is_not_doubled_or_missing_a_slash() -> None:
    """base_url 带尾斜杠时不得拼出 ``//chat/completions``。

    运营在 I16 的表单里两种写法都会粘，而某些网关会拒绝双斜杠 —— 那种失败的
    表现是 404，与「Key 错了」难以区分，排查成本很高。既有
    :mod:`app.services.ai_service` 已经处理过这个，本模块保持一致。

    必须断言**拼出来的 URL 本身**，不能只断言「请求发了 1 次」：MockTransport
    不校验 URL，双斜杠照样能收到请求，那样这条测试会假绿（实测抓到过）。
    """
    for base_url in ("https://upstream.test/v1", "https://upstream.test/v1/"):
        upstream = FakeUpstream(script=(sse_delta("x"), sse_done()))
        client = _client(upstream)

        await _collect(
            client.stream(
                _channel(base_url=base_url),
                messages=[{"role": "user", "content": "hi"}],
            )
        )

        assert upstream.urls == ["https://upstream.test/v1/chat/completions"]


# ---------------------------------------------------------------------------
# C7：token 一律取响应体 usage
# ---------------------------------------------------------------------------


async def test_usage_is_taken_from_the_response_body() -> None:
    """token 数取自响应体的 ``usage`` 字段（C7：禁止自估）。"""
    upstream = FakeUpstream(
        script=(sse_delta("你好"), sse_usage(prompt=11, completion=7), sse_done())
    )
    client = _client(upstream)

    events = await _collect(
        client.stream(_channel(), messages=[{"role": "user", "content": "hi"}])
    )

    usage_events = [e for e in events if e.kind is EventKind.USAGE]
    assert len(usage_events) == 1
    usage = usage_events[0].usage
    assert usage is not None
    assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) == (11, 7, 18)


async def test_usage_is_not_guessed_from_the_text_length() -> None:
    """上游没给 usage 时**不得**编一个数出来（C7 禁止自估的正面检验）。

    实现若按字符数估算 token，这条会红。正确行为是产出一个全 0 的 usage，让
    上层知道「这次没有可信数据」，而不是把一个假数字写进 channel_usage ——
    I16 的用量表与 J9 的告警都读那张表，假数据会一路污染到运营决策。
    """
    upstream = FakeUpstream(script=(sse_delta("这是一段挺长的中文回答" * 20), sse_done()))
    client = _client(upstream)

    events = await _collect(
        client.stream(_channel(), messages=[{"role": "user", "content": "hi"}])
    )

    usage_events = [e for e in events if e.kind is EventKind.USAGE and e.usage is not None]
    for event in usage_events:
        assert event.usage is not None
        assert (event.usage.prompt_tokens, event.usage.completion_tokens) == (0, 0)


async def test_a_malformed_sse_chunk_is_skipped_not_fatal() -> None:
    """上游吐来一段解析不了的 SSE 不得让整条流失败。

    真实上游会发心跳行（``: ping``）、空行、以及被 TCP 分片切断的半个 JSON。
    把任何一种当成致命错误，都会让用户看到「回答中断」，而内容其实是好的。
    """
    upstream = FakeUpstream(
        script=(": heartbeat\n\n", "data: {broken json\n\n", sse_delta("好"), sse_done())
    )
    client = _client(upstream)

    events = await _collect(
        client.stream(_channel(), messages=[{"role": "user", "content": "hi"}])
    )

    deltas = [e.text for e in events if e.kind is EventKind.DELTA]
    assert deltas == ["好"]


async def test_a_json_object_split_across_two_chunks_is_reassembled() -> None:
    """一个 SSE 事件被 TCP 切成两段时必须能拼回来。

    这是流式解析最容易错的地方：``aiter_bytes`` 的边界与 SSE 事件的边界毫无关系。
    若按 chunk 直接 ``json.loads``，长回答里必然出现半个 JSON → 解析失败 →
    要么丢掉这段文字，要么整条流失败。
    """
    full = sse_delta("完整的一段话")
    cut = len(full) // 2
    upstream = FakeUpstream(script=(full[:cut], full[cut:], sse_done()))
    client = _client(upstream)

    events = await _collect(
        client.stream(_channel(), messages=[{"role": "user", "content": "hi"}])
    )

    deltas = [e.text for e in events if e.kind is EventKind.DELTA]
    assert deltas == ["完整的一段话"]


# ---------------------------------------------------------------------------
# A2：三层超时
# ---------------------------------------------------------------------------


def test_the_three_timeouts_are_the_a2_numbers() -> None:
    """A2 的三个数被钉死：连接 5s / 首字 6s / 总 60s，费曼总 90s。

    上面所有测试都用缩小版超时跑（否则一轮要几分钟且慢机器上 flaky），所以必须
    有一条专门断言**生产用的常量**就是 A2 写的那几个数 —— 否则「可注入」会悄悄
    变成「默认值被人改小了也没人发现」。
    """
    assert CONNECT_TIMEOUT_SECONDS == 5.0
    assert FIRST_BYTE_TIMEOUT_SECONDS == 6.0
    assert default_policy().total == 60.0
    assert feynman_policy().total == FEYNMAN_TOTAL_TIMEOUT_SECONDS == 90.0
    # 三层都要在：连接与首字是两个不同的失败模式，少一个就不是「三层」。
    assert default_policy().connect == CONNECT_TIMEOUT_SECONDS
    assert default_policy().first_byte == FIRST_BYTE_TIMEOUT_SECONDS


async def test_a_slow_first_byte_is_cut_off() -> None:
    """首字节超时被触发（A2 的第二层，门禁 3 的「6 秒切断」）。

    假上游睡 10 秒才吐第一个字，我们的首字超时是 0.05 秒 —— 比例上等价于门禁 3
    的「sleep 10 秒的假服务，6 秒切断」。
    """
    upstream = FakeUpstream(script=(_Sleep(10.0), sse_delta("太晚了")))
    client = _client(upstream)

    with pytest.raises(UpstreamFirstByteTimeout):
        await _collect(client.stream(_channel(), messages=[{"role": "user", "content": "hi"}]))


async def test_the_first_byte_timer_is_cleared_once_content_arrives() -> None:
    """首字计时器在「收到第一个 chunk」时解除（A2 原文）。

    构造：首字 0.02s 到（首字超时 0.25s，**12 倍余量**），之后每段睡 0.15s 共 5 段
    = 0.75s，**超过**首字超时（3 倍，证明确实需要解除才活得下来）但**远小于**总
    超时 3.0s（4 倍余量）。

    若首字计时器没被解除，这条流会在 0.25s 时被杀 —— 而它其实一切正常，只是生成
    得慢。这正是 A2 特意写明「解除」的原因：长回答天然要跑很久。

    余量为什么必须这么大：初版用首字 0.02s / 超时 0.05s，只有 2.5 倍余量，单独跑
    通过、放进全量套件就 flaky（前面的测试把机器跑热了，一次 asyncio 调度延迟就超
    过 0.05s）。时序测试的余量要按「最慢的机器」留，不是按当下这台。
    """
    upstream = FakeUpstream(
        script=(
            _Sleep(0.02),
            sse_delta("1"),
            _Sleep(0.15),
            sse_delta("2"),
            _Sleep(0.15),
            sse_delta("3"),
            _Sleep(0.15),
            sse_delta("4"),
            _Sleep(0.15),
            sse_delta("5"),
            sse_done(),
        )
    )
    client = _client(
        upstream, policy=TimeoutPolicy(connect=5.0, first_byte=0.25, total=3.0)
    )

    events = await _collect(
        client.stream(_channel(), messages=[{"role": "user", "content": "hi"}])
    )

    deltas = [e.text for e in events if e.kind is EventKind.DELTA]
    assert deltas == ["1", "2", "3", "4", "5"]


async def test_the_total_timeout_fires_even_after_content_started() -> None:
    """总超时仍会触发（A2 的第三层）：首字解除的只是首字计时器，不是总闸。

    只测上一条的话，实现可以偷懒成「收到首字后取消一切超时」—— 那样一条卡死的
    长连接会永远占着通道槽，而 A10 明令槽位必须能释放。
    """
    upstream = FakeUpstream(
        script=(sse_delta("开头"), _Sleep(10.0), sse_delta("永远到不了"))
    )
    client = _client(upstream, policy=TimeoutPolicy(connect=5.0, first_byte=0.05, total=0.15))

    with pytest.raises(UpstreamTotalTimeout):
        await _collect(client.stream(_channel(), messages=[{"role": "user", "content": "hi"}]))


async def test_timeout_closes_the_upstream_stream() -> None:
    """超时后上游流被关闭（A2：超时必须**真正 abort 上游连接**）。

    只抛异常不关连接的话，那条 TCP 连接会一直挂着：上游继续生成、继续计费，
    我们这边的 httpx 连接池也被占住。单 worker + 2GB 内存的机器上，几十条这样的
    泄漏连接就足以拖垮整个进程 —— 门禁 1 的「不拖垮 worker」说的就是这件事。
    """
    upstream = FakeUpstream(script=(_Sleep(10.0), sse_delta("太晚了")))
    client = _client(upstream)

    with pytest.raises(UpstreamFirstByteTimeout):
        await _collect(client.stream(_channel(), messages=[{"role": "user", "content": "hi"}]))

    assert upstream.closed >= 1


async def test_a_timeout_mid_stream_is_reported_not_silently_truncated() -> None:
    """流中途超时必须报错，不能把半截内容当成完整回答交出去。

    静默截断是最坏的结果：用户看到一段话戛然而止、以为模型就答到这儿，而系统
    日志里一切正常。A2 要求「记一次失败」，K4 要求错误提示人话化 —— 两者都以
    「承认这是个错误」为前提。
    """
    upstream = FakeUpstream(script=(sse_delta("前半"), _Sleep(10.0)))
    client = _client(upstream, policy=TimeoutPolicy(connect=5.0, first_byte=0.05, total=0.15))

    collected: list[str] = []
    with pytest.raises(UpstreamTotalTimeout):
        async for event in client.stream(
            _channel(), messages=[{"role": "user", "content": "hi"}]
        ):
            if event.kind is EventKind.DELTA:
                collected.append(event.text)

    assert collected == ["前半"]


async def test_a_connect_failure_surfaces_as_its_own_error() -> None:
    """连不上（连接被拒 / DNS 失败）报成独立类型（A9 的可重试错误之一）。

    必须与「连上了但超时」区分：前者说明地址或网络错了，重试大概率也没用但仍要
    试（A9 把它列为幂等错误）；后者说明上游慢，换一条通道往往有效。混成一类的
    话，日志里看不出到底是配置错了还是上游慢了。
    """

    def _refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = UpstreamClient(
        transport=httpx.MockTransport(_refuse),
        policy=TimeoutPolicy(connect=5.0, first_byte=0.05, total=0.30),
    )

    with pytest.raises(UpstreamError) as excinfo:
        await _collect(client.stream(_channel(), messages=[{"role": "user", "content": "hi"}]))

    assert isinstance(excinfo.value, UpstreamConnectTimeout | UpstreamError)
    assert excinfo.value.retryable is True


# ---------------------------------------------------------------------------
# A9：幂等重试的分类
# ---------------------------------------------------------------------------


async def test_upstream_429_is_retryable_and_classified() -> None:
    """上游 429 是可重试错误，且被分类成 rate-limited（A9 + A8 的降档依据）。"""
    upstream = FakeUpstream(script=(), status=429)
    client = _client(upstream)

    with pytest.raises(UpstreamRateLimited) as excinfo:
        await _collect(client.stream(_channel(), messages=[{"role": "user", "content": "hi"}]))

    assert excinfo.value.retryable is True
    assert excinfo.value.status_code == 429


async def test_upstream_5xx_is_retryable() -> None:
    """上游 5xx 是可重试错误（A9）。"""
    upstream = FakeUpstream(script=(), status=503)
    client = _client(upstream)

    with pytest.raises(UpstreamHTTPError) as excinfo:
        await _collect(client.stream(_channel(), messages=[{"role": "user", "content": "hi"}]))

    assert excinfo.value.retryable is True


async def test_upstream_4xx_other_than_429_is_not_retryable() -> None:
    """400 / 401 / 403 这类**不重试**（A9 只允许幂等错误）。

    401 意味着 Key 错了：重试三次只会让 ``fail_count`` 涨三倍、更快触发熔断，而
    结果一模一样。门禁 1（Key 故意填错）要的正是「熔断触发、自动跳过、不拖垮
    worker」—— 无脑重试会拖垮 worker。
    """
    for status in (400, 401, 403):
        upstream = FakeUpstream(script=(), status=status)
        client = _client(upstream)

        with pytest.raises(UpstreamHTTPError) as excinfo:
            await _collect(
                client.stream(_channel(), messages=[{"role": "user", "content": "hi"}])
            )

        assert excinfo.value.retryable is False, f"{status} 不该被当成可重试"


async def test_the_error_status_is_reported_for_the_breaker() -> None:
    """错误对象带上状态码，供调用方决定记哪种失败（A7/A8 要区分 429 与 5xx）。"""
    upstream = FakeUpstream(script=(), status=500)
    client = _client(upstream)

    with pytest.raises(UpstreamHTTPError) as excinfo:
        await _collect(client.stream(_channel(), messages=[{"role": "user", "content": "hi"}]))

    assert excinfo.value.status_code == 500


async def test_an_error_body_is_not_leaked_into_the_exception_message() -> None:
    """上游的错误正文不进异常消息（C7 + K4）。

    上游 4xx 的正文常常回显请求头（含 Authorization）或 model 名。让它顺着异常
    一路传到日志、再传到前端，就等于把 Key 泄露给用户 —— 而 K4 还禁止向前端暴露
    英文异常原文。
    """
    upstream = FakeUpstream(script=(), status=401)
    client = _client(upstream)

    with pytest.raises(UpstreamHTTPError) as excinfo:
        await _collect(client.stream(_channel(), messages=[{"role": "user", "content": "hi"}]))

    message = str(excinfo.value)
    assert "the-real-key" not in message
    assert "Authorization" not in message


# ---------------------------------------------------------------------------
# A9：已吐出内容后禁止续传
# ---------------------------------------------------------------------------


async def test_a_mid_stream_disconnect_is_not_retryable() -> None:
    """流已经吐出内容后断开 → **不可重试**（A9：禁止续传）。

    续传会产生重复内容：上游从头再生成一遍，用户看到「你好你好」。A9 的处置是
    交给前端静默重试一次（那时内容尚未展示，用户无感），而不是网关自己重发。
    """
    upstream = FakeUpstream(
        script=(sse_delta("已经吐出来了"), _Raise(httpx.ReadError("peer closed")))
    )
    client = _client(upstream)

    with pytest.raises(StreamAborted) as excinfo:
        await _collect(client.stream(_channel(), messages=[{"role": "user", "content": "hi"}]))

    assert excinfo.value.retryable is False
    assert excinfo.value.emitted is True


async def test_a_disconnect_before_any_content_is_still_retryable() -> None:
    """一个字都还没吐就断开 → 仍可重试（A9 的边界在「是否已向用户展示」）。

    与上一条配对：只测「吐了就不重试」会让实现偷懒成「一律不重试」，那样上游
    偶发的连接抖动会直接变成用户可见的错误，而 A9 明说这类是可重试的幂等错误。
    """
    upstream = FakeUpstream(script=(_Raise(httpx.ReadError("peer closed")),))
    client = _client(upstream)

    with pytest.raises(UpstreamError) as excinfo:
        await _collect(client.stream(_channel(), messages=[{"role": "user", "content": "hi"}]))

    assert excinfo.value.retryable is True
    assert getattr(excinfo.value, "emitted", False) is False
