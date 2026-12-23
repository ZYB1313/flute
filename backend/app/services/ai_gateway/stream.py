r"""A1 SSE 逐 chunk 透传 + A2 三层超时 + A9 的重试分类 + C7 的 usage 取数。

三层超时怎么实现（本模块最要紧的一处）
--------------------------------
A2：连接 5s / 首字节 6s / 总 60s（费曼可到 90s），且「首字计时器在收到第一个
chunk 时解除」。

三个计时器不是并列的三个 ``asyncio.wait_for``。首字与总超时**共享同一个 deadline
对象**，用 :meth:`asyncio.Timeout.reschedule` 表达「解除」：

1. 进入时设 deadline = now + 6s（首字超时）。
2. 收到第一个 delta，把 deadline 改成 now + 总超时（60s / 90s）—— 这就是「解除
   首字计时器、换上总计时器」。
3. 超时抛 :class:`TimeoutError`，按「是否已经吐过内容」翻译成
   :class:`UpstreamFirstByteTimeout` 或 :class:`UpstreamTotalTimeout`。

为什么不用两个 ``wait_for`` 套起来：那样内层的取消会打断外层的读取，而 httpx 的
流被取消后必须显式 ``aclose``，嵌套取消会让「连接是否真的关了」变得无法保证。
一个 deadline 对象则天然只有一个取消点。

连接超时单独交给 httpx
--------------------
连接阶段发生在流开始之前，httpx 的 ``Timeout(connect=...)`` 正是为此设计的，
自己再包一层没有意义。所以连接超时走 httpx，首字与总超时走我们的 deadline。

超时必须真正关闭上游连接
----------------------
A2 要求「超时必须真正 abort 上游连接」。取消只是让我们不再读它，那条 TCP 连接
与上游那边的生成任务都还活着：上游继续生成、继续计费，httpx 的连接池也被占住。
单 worker + 2GB 内存的机器上，几十条泄漏连接就足以拖垮进程 —— 门禁 1 的「不拖垮
worker」说的就是这件事。所以 ``finally`` 里一定 ``aclose``。

SSE 解析：为什么必须先攒完整事件
-----------------------------
``aiter_bytes`` 的分片边界与 SSE 事件的边界**毫无关系**：一个 ``data: {...}`` 可能
被切成两半，一段里也可能有好几个事件。所以按 ``\n\n`` 切事件、按行切字段，
解析不了的（心跳行 ``: ping``、空行、半个 JSON）一律跳过而不是报错 —— 把心跳当
致命错误会让用户在一次完全正常的回答里看到「回答中断」。

C7：token 只能来自响应体 usage
---------------------------
OpenAI 兼容协议默认**不**在流式响应里返回 usage，必须显式打开
``stream_options.include_usage``。上游没给时，我们产出一个全 0 的 usage 而不是
按字符数估算：假数字会被写进 ``channel_usage``，而 I16 的用量表与 J9 的告警都读
那张表 —— 一次自估会一路污染到运营决策，且再也查不出来。
"""

from __future__ import annotations

import asyncio
import enum
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final

import httpx

from app.models.ai_channel import ModelChannel

__all__ = [
    "CONNECT_TIMEOUT_SECONDS",
    "FEYNMAN_TOTAL_TIMEOUT_SECONDS",
    "FIRST_BYTE_TIMEOUT_SECONDS",
    "TOTAL_TIMEOUT_SECONDS",
    "EventKind",
    "StreamAborted",
    "StreamEvent",
    "TimeoutPolicy",
    "TokenUsage",
    "UpstreamClient",
    "UpstreamConnectTimeout",
    "UpstreamError",
    "UpstreamFirstByteTimeout",
    "UpstreamHTTPError",
    "UpstreamRateLimited",
    "UpstreamTotalTimeout",
    "default_policy",
    "feynman_policy",
    "sse_delta",
    "sse_done",
    "sse_usage",
]

logger = logging.getLogger("kbsite.ai.gateway")

#: A2 的三层超时（秒）。A13 要求阈值可线上调整，所以这三个只是**默认值**，真正
#: 生效的数来自 :class:`app.core.config.Settings`。
CONNECT_TIMEOUT_SECONDS: Final[float] = 5.0
FIRST_BYTE_TIMEOUT_SECONDS: Final[float] = 6.0
TOTAL_TIMEOUT_SECONDS: Final[float] = 60.0
#: A2：「费曼长文可到 90s」。
FEYNMAN_TOTAL_TIMEOUT_SECONDS: Final[float] = 90.0

#: 上游 chat-completions 的相对路径。与既有 :mod:`app.services.ai_service` 一致。
_CHAT_PATH: Final[str] = "/chat/completions"

#: SSE 的结束标记。上游用它表示「流正常结束」。
_DONE_MARKER: Final[str] = "[DONE]"


class EventKind(enum.Enum):
    """我们向上层（网关 → 前端）产出的事件种类。

    刻意**不透传**上游的原始 SSE 文本：上游的字段名、心跳格式、``[DONE]`` 标记都
    是它的私事。A1 要求的是「流式透传」这个**行为**（逐 chunk、不缓冲），不是
    「把上游的字节原样搬过去」—— 后者会让前端与某个特定供应商的协议耦死，而 A13
    要求加供应商只是加一行。

    Attributes:
        DELTA: 一段增量文本。
        USAGE: token 用量（C7：来自响应体）。
        DONE: 流正常结束。
        ERROR: 网关自己的错误（人话，K4）。
        QUEUED: 排队位次更新（A5）。
    """

    DELTA = "delta"
    USAGE = "usage"
    DONE = "done"
    ERROR = "error"
    QUEUED = "queued"


@dataclass(slots=True, frozen=True)
class TokenUsage:
    """一次请求的 token 用量（C7）。

    Attributes:
        prompt_tokens: 输入 token。
        completion_tokens: 输出 token。
        total_tokens: 合计。上游没给时按前两项相加，**不自估**。
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    @classmethod
    def from_response(cls, raw: Any) -> TokenUsage:
        """从响应体的 ``usage`` 对象构造。

        Args:
            raw: 上游给的 usage 字段，形状未知。

        Returns:
            TokenUsage: 解析结果。**任何解析失败都返回全 0**，不抛异常 —— token
            统计失败不该让用户拿不到已经生成好的回答。
        """
        if not isinstance(raw, dict):
            return cls()
        prompt = _as_int(raw.get("prompt_tokens"))
        completion = _as_int(raw.get("completion_tokens"))
        total = _as_int(raw.get("total_tokens")) or (prompt + completion)
        return cls(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total)


@dataclass(slots=True, frozen=True)
class StreamEvent:
    """一个向上层产出的事件。

    Attributes:
        kind: 种类。
        text: DELTA 的文本 / ERROR 的人话消息。
        usage: USAGE 事件的用量。
        position: QUEUED 事件的位次；``None`` 表示算不出来（A5：只显示「正在排队」）。
    """

    kind: EventKind
    text: str = ""
    usage: TokenUsage | None = None
    position: int | None = None


@dataclass(slots=True, frozen=True)
class TimeoutPolicy:
    """三层超时的取值（A2）。

    做成数据类而不是三个模块常量，是为了让测试能用毫秒级的缩小版验证**逻辑**，
    同时另有一条测试专门钉住生产常量就是 A2 的那几个数（见测试文件 docstring）。

    Attributes:
        connect: 连接超时。
        first_byte: 首字节超时。
        total: 总超时。
    """

    connect: float = CONNECT_TIMEOUT_SECONDS
    first_byte: float = FIRST_BYTE_TIMEOUT_SECONDS
    total: float = TOTAL_TIMEOUT_SECONDS


def default_policy() -> TimeoutPolicy:
    """普通问答与命题的超时策略（A2：总 60s）。

    Returns:
        TimeoutPolicy: 生产默认值。
    """
    return TimeoutPolicy(
        connect=CONNECT_TIMEOUT_SECONDS,
        first_byte=FIRST_BYTE_TIMEOUT_SECONDS,
        total=TOTAL_TIMEOUT_SECONDS,
    )


def feynman_policy() -> TimeoutPolicy:
    """费曼的超时策略（A2：长文可到 90s）。

    费曼按轮讲解，单轮输出比普通问答长得多（D5 的「讲解四步」+ D7 的收尾 JSON），
    60s 不够。这是 A2 里唯一被点名可以放宽的场景。

    Returns:
        TimeoutPolicy: 费曼用的值。
    """
    return TimeoutPolicy(
        connect=CONNECT_TIMEOUT_SECONDS,
        first_byte=FIRST_BYTE_TIMEOUT_SECONDS,
        total=FEYNMAN_TOTAL_TIMEOUT_SECONDS,
    )


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class UpstreamError(RuntimeError):
    """上游交互失败的基类。

    Attributes:
        retryable: 是否属于 A9 允许重试的幂等错误（429 / 5xx / 超时 / 连接失败）。
            **分类做在异常上而不是靠调用方判断**：A9 的重试白名单如果散在各处
            ``if isinstance(...)``，第一个漏判的地方就会对一个 401 重试三次，把
            ``fail_count`` 灌满、提前熔断一条其实没坏的通道。
        emitted: 是否已经向下游吐过内容。A9 明令「流式已吐出部分内容后禁止续传」，
            所以这个标志决定调用方能否重试 —— 它必须是异常自带的属性，不能靠
            调用方自己记「我刚才收到过 delta 吗」。
    """

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        emitted: bool = False,
        status_code: int | None = None,
    ) -> None:
        """构造。

        Args:
            message: 日志用的消息。**不得含上游正文**：4xx 的正文常回显请求头
                （含 Authorization）与 model 名，顺着异常传到前端就等于泄露 Key
                （C7），而 K4 还禁止向前端显示英文异常原文。
            retryable: 是否可重试（A9）。
            emitted: 是否已吐过内容（A9）。
            status_code: 上游 HTTP 状态码，供调用方决定记哪种失败。
        """
        super().__init__(message)
        self.msg = message
        self.retryable = retryable
        self.emitted = emitted
        self.status_code = status_code


class UpstreamHTTPError(UpstreamError):
    """上游返回了非 2xx。"""


class UpstreamRateLimited(UpstreamHTTPError):
    """上游返回 429。

    单独一个类型，因为它的下游与 5xx 完全不同：429 意味着我们**猜错了上游能力**，
    是 A8 自动降档的唯一依据；5xx 只说明上游坏了，不该改我们的能力登记。
    """


class UpstreamConnectTimeout(UpstreamError):
    """连接阶段失败（连不上、DNS 失败、连接超时）。"""


class UpstreamFirstByteTimeout(UpstreamError):
    """首字节超时（A2 的第二层）。"""


class UpstreamTotalTimeout(UpstreamError):
    """总超时（A2 的第三层）。"""


class StreamAborted(UpstreamError):
    """上游在流中途断开。

    ``retryable`` 恒为 False：A9 明令「流式已吐出部分内容后禁止续传」。续传会
    产生重复内容（上游从头再生成一遍，用户看到「你好你好」），正确处置是交给前端
    静默重试一次（那时内容尚未展示，用户无感）。
    """


# ---------------------------------------------------------------------------
# SSE 编解码
# ---------------------------------------------------------------------------


def sse_delta(text: str) -> str:
    """把一段增量文本编成 OpenAI 兼容的 SSE 事件。

    供测试与「网关自己产生事件」时用（例如把排队提示编成 SSE）。

    Args:
        text: 增量文本。

    Returns:
        str: 一个完整的 SSE 事件（含结尾空行）。
    """
    payload = {"choices": [{"delta": {"content": text}}]}
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def sse_usage(*, prompt: int, completion: int) -> str:
    """把一个 usage 对象编成 SSE 事件。

    Args:
        prompt: 输入 token。
        completion: 输出 token。

    Returns:
        str: 一个完整的 SSE 事件。
    """
    payload = {
        "choices": [],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
        },
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def sse_done() -> str:
    """编一个流结束事件。

    Returns:
        str: ``data: [DONE]`` 事件。
    """
    return f"data: {_DONE_MARKER}\n\n"


def _as_int(value: Any) -> int:
    """把未知类型安全地转成非负整数。

    Args:
        value: 任意值。

    Returns:
        int: 整数；转不了就是 0。**不猜、不估**（C7）。
    """
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, number)


class _SseDecoder:
    """把字节流切成 SSE 事件。

    必须是**有状态**的：``aiter_bytes`` 的分片边界与事件边界毫无关系，一个
    ``data: {...}`` 可能被切成两半。所以留一个 buffer 跨 chunk 拼接。

    buffer 有界：单个事件不可能超过上游一行 JSON 的大小，而 J1 禁止任何无界增长。
    超过 :data:`_MAX_BUFFER_BYTES` 就丢弃 —— 那说明上游在发不是 SSE 的东西
    （例如把整个错误页当流吐出来），继续攒只会吃内存。
    """

    def __init__(self) -> None:
        """建解码器。"""
        self._buffer = ""

    def feed(self, chunk: bytes) -> list[dict[str, Any]]:
        """喂入一段字节，返回其中完整的事件。

        Args:
            chunk: 上游给的字节。

        Returns:
            list[dict[str, Any]]: 解析出的 JSON 对象。解析不了的一律**跳过**：
            心跳行（``: ping``）、空行、半个 JSON 都不是致命错误，把它们当错误
            会让用户在一次完全正常的回答里看到「回答中断」。
        """
        # errors="replace" 而非抛错：上游若在 UTF-8 多字节字符中间切片，严格解码
        # 会抛 UnicodeDecodeError 让整条流失败。丢一个字符好过丢整段回答。
        self._buffer += chunk.decode("utf-8", errors="replace")

        events: list[dict[str, Any]] = []
        while "\n\n" in self._buffer:
            raw, self._buffer = self._buffer.split("\n\n", 1)
            parsed = _parse_event(raw)
            if parsed is not None:
                events.append(parsed)

        if len(self._buffer) > _MAX_BUFFER_BYTES:
            logger.warning("SSE 缓冲超限，丢弃 %d 字节", len(self._buffer))
            self._buffer = ""
        return events


#: SSE 缓冲上限。一个正常事件不超过几 KB；128KB 已远超任何合理的单事件。
_MAX_BUFFER_BYTES: Final[int] = 128 * 1024


def _parse_event(raw: str) -> dict[str, Any] | None:
    """把一个 SSE 事件文本解析成 JSON 对象。

    Args:
        raw: 事件原文（不含分隔的空行）。

    Returns:
        dict[str, Any] | None: 解析结果。心跳行、空事件、``[DONE]`` 与坏 JSON
        都返回 ``None``（``[DONE]`` 由调用方单独识别，见 :meth:`UpstreamClient.stream`）。
    """
    data_lines: list[str] = []
    for line in raw.split("\n"):
        stripped = line.strip()
        # 以冒号开头的是 SSE 注释/心跳行，直接忽略。
        if not stripped or stripped.startswith(":"):
            continue
        if stripped.startswith("data:"):
            data_lines.append(stripped[len("data:") :].strip())
    if not data_lines:
        return None

    payload = "\n".join(data_lines)
    if payload == _DONE_MARKER:
        return None
    try:
        decoded = json.loads(payload)
    except ValueError:
        return None
    return decoded if isinstance(decoded, dict) else None


def _extract_delta(payload: dict[str, Any]) -> str:
    """从一个 chat-completions 流式 chunk 里取出增量文本。

    Args:
        payload: 解析后的 JSON。

    Returns:
        str: 增量文本；没有就是空串。**不抛异常**：某些供应商会在流里夹带只有
        usage、没有 choices 的 chunk（这正是 ``include_usage`` 的行为），把它当
        错误会让每次请求的最后一步都失败。
    """
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    delta = first.get("delta")
    if isinstance(delta, dict):
        content = delta.get("content")
        if isinstance(content, str):
            return content
    # 有些供应商用 message 而不是 delta。
    message = first.get("message")
    if isinstance(message, dict):
        content = message.get("content")
        if isinstance(content, str):
            return content
    return ""


#: 支持思考开关的 GLM：4.5 及以后。
_GLM_THINKING_RE: Final = re.compile(r"glm-(?:4\.[5-9]|[5-9])", re.IGNORECASE)

_shared_client: httpx.AsyncClient | None = None
_shared_loop: asyncio.AbstractEventLoop | None = None


def _pooled_client() -> httpx.AsyncClient:
    """The process-wide client, so consecutive calls reuse one TLS connection.

    费曼答一题要连着调两到三次模型，每次新建客户端就要重新握手。Key 按请求头传，
    不放在客户端上，不同通道共用不会串。连接绑定事件循环，换了循环就重建。
    """
    global _shared_client, _shared_loop
    loop = asyncio.get_running_loop()
    if _shared_client is None or _shared_client.is_closed or _shared_loop is not loop:
        _shared_client = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=30)
        )
        _shared_loop = loop
    return _shared_client


async def close_pooled_client() -> None:
    """Close the shared client on shutdown."""
    global _shared_client
    client, _shared_client = _shared_client, None
    if client is not None and not client.is_closed:
        await client.aclose()


@asynccontextmanager
async def _client_for(kwargs: dict[str, Any]) -> AsyncIterator[httpx.AsyncClient]:
    """Shared client in production; a private one when a transport is injected."""
    if "transport" in kwargs:
        async with httpx.AsyncClient(**kwargs) as client:
            yield client
    else:
        yield _pooled_client()


class UpstreamClient:
    """对上游发流式请求并逐 chunk 转成 :class:`StreamEvent`（A1）。

    一次请求一个 ``stream()`` 调用。实例本身可复用（它只持有 transport 与超时
    策略），所以网关可以进程级共享一个，不必每请求新建 —— 每请求新建
    ``httpx.AsyncClient`` 会连带新建连接池，在单 worker 下是纯粹的浪费。
    """

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        policy: TimeoutPolicy | None = None,
    ) -> None:
        """建客户端。

        Args:
            transport: httpx transport 覆盖，供测试注入假上游。
            policy: 超时策略，默认 :func:`default_policy`。
        """
        self._transport = transport
        self._policy = policy or default_policy()

    @property
    def policy(self) -> TimeoutPolicy:
        """生效的超时策略。

        Returns:
            TimeoutPolicy: 当前值。
        """
        return self._policy

    async def stream(
        self,
        channel: ModelChannel,
        *,
        messages: Sequence[dict[str, str]],
        api_key: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        request_id: str | None = None,
        enable_search: bool = False,
        enable_thinking: bool | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """向上游发一次流式请求，逐 chunk 产出事件（A1）。

        Args:
            channel: 通道。``model`` 与 ``base_url`` 取自这一行，不硬编码 ——
                A13 要求加模型只是加一行。
            messages: 对话消息，oldest first。
            api_key: **已解密的明文 Key**。``None`` 表示直接用
                ``channel.key_encrypted`` —— 那只应在测试里发生（测试的通道对象
                本来就存明文）。生产路径必须由网关解密后显式传入：把 Fernet
                密文当 Bearer 发出去的结果是 401，虽然失败方向是安全的（不会泄露
                明文），但排查起来像「Key 填错了」，非常费时间。
            temperature: 采样温度，``None`` 表示不传（用上游默认）。
            max_tokens: 输出预算，``None`` 表示不传。
            request_id: 请求标识，只用于日志关联。
            enable_search: v1.2.4 适度联网。True 时在请求体注入智谱官方
                ``web_search`` 工具（服务端执行搜索并把结果融进回答，无需
                工具循环）。默认 False：请求体与旧版逐字节一致。
            enable_thinking: v2.0.1 命题提速。``None``（默认）不写该字段，
                请求体与旧版逐字节一致；非 None 时透传 ``enable_thinking``
                （先例：self_build_service 的非流式建库路径实测默认开思考
                会多烧 reasoning tokens、拖慢首字）。False 关思考、True 显式开。

        Yields:
            AsyncIterator[StreamEvent]: DELTA / USAGE / DONE 事件。

        Raises:
            UpstreamRateLimited: 上游 429（可重试，且是 A8 降档的依据）。
            UpstreamHTTPError: 其它非 2xx（4xx 不可重试，5xx 可重试）。
            UpstreamConnectTimeout: 连接失败或连接超时（可重试）。
            UpstreamFirstByteTimeout: 首字节超时（可重试，A2 第二层）。
            UpstreamTotalTimeout: 总超时（可重试，A2 第三层）。
            StreamAborted: 流中途断开（**不可重试**，A9 禁止续传）。
        """
        payload: dict[str, Any] = {
            "model": channel.model,
            "messages": list(messages),
            # A1：对上游同样 stream=true。非流式的话上游会先把整段生成完再发，
            # 首字延迟等于全文生成时间，A2 的 6s 首字超时会被无谓触发。
            "stream": True,
            # C7：OpenAI 兼容协议默认不在流里返回 usage，必须显式打开。忘了它，
            # 响应体里就没有 usage，只能退回自估 —— 而 C7 明令禁止自估。
            "stream_options": {"include_usage": True},
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if enable_thinking is not None:
            # v2.5.0：思考开关按供应商协议分流。DeepSeek 的 deepseek-flash
            # 在长图解 prompt 上会把整个 max_tokens 花在 reasoning_content、
            # 正文为空；它识别的开关是 thinking.type（实测 disabled 才稳定）。
            # 其它供应商继续沿用既有 enable_thinking，None 时不写任何字段。
            #
            # v3.4.0：智谱同样只认 thinking.type，enable_thinking 会被忽略——费曼一直
            # 以为关了思考，其实每次都在等推理跑完。4.5 之前的 GLM 没有思考模式，
            # 什么都不传。
            provider = (channel.provider or "").strip().lower()
            if provider == "deepseek":
                payload["thinking"] = {"type": "enabled" if enable_thinking else "disabled"}
            elif provider == "zhipu" or "bigmodel.cn" in (channel.base_url or "").lower():
                if _GLM_THINKING_RE.match(channel.model or ""):
                    payload["thinking"] = {"type": "enabled" if enable_thinking else "disabled"}
            else:
                payload["enable_thinking"] = enable_thinking
        if enable_search:
            # 智谱官方联网参数：服务端执行搜索、把结果融进回答并标注来源，
            # 不需要客户端工具循环。search_result=True 让回答附带来源信息。
            payload["tools"] = [
                {"type": "web_search", "web_search": {"enable": True, "search_result": True}}
            ]

        # Key 取值：调用方显式传了明文就用它，否则退回通道登记值（仅测试会走到
        # 后者，因为测试的通道对象本就存明文；生产路径由网关解密后显式传入）。
        bearer = api_key if api_key is not None else channel.key_encrypted
        auth = {"Authorization": f"Bearer {bearer}"}
        client_kwargs: dict[str, Any] = {
            # 连接超时交给 httpx；首字与总超时由下面的 deadline 管，所以 read
            # 设成 None（不限制），否则 httpx 自己的 read 超时会与我们的首字超时
            # 打架，报错类型取决于哪个先到，无法稳定区分。
            "timeout": httpx.Timeout(None, connect=self._policy.connect),
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        emitted = False
        started = time.monotonic()

        async with _client_for(client_kwargs) as client:
            try:
                # send(stream=True) 而不是 client.stream() 上下文管理器：后者会在
                # 退出时自动关流，而我们必须在**超时路径**上也关流并知道关过了，
                # 手动掌握 response 才能做到（见 finally）。
                request = client.build_request(
                    "POST",
                    _endpoint(channel.base_url),
                    json=payload,
                    headers=auth,
                    timeout=client_kwargs["timeout"],
                )
                response = await client.send(request, stream=True)
            except httpx.TimeoutException as exc:
                raise UpstreamConnectTimeout("连接上游超时", retryable=True, emitted=False) from exc
            except httpx.HTTPError as exc:
                # 只记异常类型：httpx 的错误消息可能含 URL（C7 要求 base_url 不外泄）。
                logger.warning(
                    "上游连接失败 channel=%s err=%s", channel.name, exc.__class__.__name__
                )
                raise UpstreamConnectTimeout("无法连接上游", retryable=True, emitted=False) from exc

            try:
                if response.status_code != 200:
                    await response.aread()
                    await response.aclose()
                    raise _classify_status(response.status_code, channel.name)

                # 首字与总超时共享一个 deadline，收到第一个 chunk 时 reschedule ——
                # 这就是 A2 说的「首字计时器在收到第一个 chunk 时解除」。
                async with asyncio.timeout_at(started + self._policy.first_byte) as deadline:
                    decoder = _SseDecoder()
                    async for chunk in response.aiter_bytes():
                        if not emitted:
                            emitted = True
                            # 换成总超时的 deadline。必须在产出**之前**改，否则
                            # 下游消费慢一点就会被首字计时器误杀。
                            deadline.reschedule(time.monotonic() + self._policy.total)
                        for payload_item in decoder.feed(chunk):
                            usage_raw = payload_item.get("usage")
                            if usage_raw is not None:
                                yield StreamEvent(
                                    kind=EventKind.USAGE,
                                    usage=TokenUsage.from_response(usage_raw),
                                )
                            text = _extract_delta(payload_item)
                            if text:
                                yield StreamEvent(kind=EventKind.DELTA, text=text)

                yield StreamEvent(kind=EventKind.DONE)
            except TimeoutError as exc:
                # asyncio.timeout 抛的是内置 TimeoutError。按「是否已吐过内容」区分
                # 是首字超时还是总超时 —— 两者的处置不同：首字超时说明这条通道
                # 根本起不来（换通道往往有效），总超时说明回答太长（换通道也一样慢）。
                if emitted:
                    raise UpstreamTotalTimeout("生成超时", retryable=True, emitted=True) from exc
                raise UpstreamFirstByteTimeout("上游无响应", retryable=True, emitted=False) from exc
            except httpx.HTTPError as exc:
                # 流中途断开。emitted 决定可不可重试：已经吐过内容就禁止续传（A9），
                # 一个字都没吐则仍属可重试的连接类错误。
                if emitted:
                    raise StreamAborted("上游连接中断", retryable=False, emitted=True) from exc
                raise UpstreamError("上游连接中断", retryable=True, emitted=False) from exc
            finally:
                # A2：超时必须**真正 abort 上游连接**。取消只让我们不再读它，那条
                # TCP 连接与上游的生成任务都还活着 —— 上游继续生成继续计费，我们
                # 的连接池也被占住。单 worker + 2GB 内存下几十条泄漏连接就足以拖垮
                # 进程（门禁 1 的「不拖垮 worker」）。
                await response.aclose()
                if emitted:
                    logger.debug(
                        "上游流结束 channel=%s request=%s 耗时=%.2fs",
                        channel.name,
                        request_id or "-",
                        time.monotonic() - started,
                    )


def _endpoint(base_url: str) -> str:
    """拼出 chat-completions 的完整地址，不产生双斜杠。

    运营在 I16 的表单里带尾斜杠与不带都会粘，而某些网关会拒绝 ``//chat/completions``
    —— 那种失败表现为 404，与「Key 错了」难以区分，排查成本很高。

    Args:
        base_url: 通道登记的根地址。

    Returns:
        str: 完整 URL。
    """
    return f"{base_url.rstrip('/')}{_CHAT_PATH}"


def _classify_status(status_code: int, channel_name: str) -> UpstreamHTTPError:
    """把上游状态码翻译成带正确 ``retryable`` 的异常（A9）。

    A9 的重试白名单是「429 / 5xx / 超时 / 连接失败」。401（Key 错了）重试三次只会
    让 ``fail_count`` 涨三倍、更快熔断一条其实没坏的通道，而结果一模一样。

    Args:
        status_code: 上游状态码。
        channel_name: 通道名，只用于日志。

    Returns:
        UpstreamHTTPError: 分类好的异常。**不带上游正文**：4xx 的正文常回显请求头
        （含 Authorization）与 model 名，让它顺着异常传到日志再传到前端，就等于
        把 Key 泄露给用户（C7），而 K4 还禁止向前端显示英文异常原文。
    """
    if status_code == 429:
        logger.warning("上游返回 429 channel=%s（A8 应据此降档）", channel_name)
        return UpstreamRateLimited("上游请求过于频繁", retryable=True, status_code=429)
    if status_code >= 500:
        return UpstreamHTTPError("上游服务异常", retryable=True, status_code=status_code)
    # 400/401/403/404 等：请求本身有问题，重试没有意义。
    logger.warning("上游返回 %s channel=%s，不重试", status_code, channel_name)
    return UpstreamHTTPError("上游拒绝了请求", retryable=False, status_code=status_code)


# asyncio 只在 stream() 里用，但 import 放顶部以便 mypy 与 ruff 一次看清依赖。
