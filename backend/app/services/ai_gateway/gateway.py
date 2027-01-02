"""AI 网关编排层：把 A11 路由、A6 准入、A1/A2 流式、A9 重试、A3 熔断、A8 降档、C7 埋点串起来。

这个模块自己不实现任何机制，只负责**编排**：每个零件都在各自的模块里、各有各的
测试。它存在的全部理由是让七条门禁考的「组合行为」有一条真实的代码路径 —— 零件
全绿而组合错，是这个项目反复出现过的失败模式（P1-2 交接文档记过「测试全绿 ≠
功能可用」）。

一次请求的完整路径
----------------
::

    loader() 取通道快照（含明文 Key）
      → routing.rank_candidates(mode) 按 A11 偏好 + 拥堵度排序，跳过未配置与熔断的
      → 对排在最前的通道：
          gate.try_acquire()（A6 三维预判）
            ├ ADMITTED → breaker.allow_request()（A3）→ upstream.stream()（A1/A2）
            │             逐 chunk yield 出去；结束记 usage（C7）、上报成败（A3/A8）
            └ QUEUED   → yield 位次事件、轮询等槽，等到则继续，超预算则试下一条
          可重试失败且预算未用尽 → 换下一候选（A9）
          不可重试 / 预算用尽   → yield 一个 ERROR 事件收场

为什么 loader 与 upstream_factory 是注入的
----------------------------------------
通道来自数据库（``model_channels``），但编排层不该 import SQLAlchemy：那样测它就
得建库、跑迁移，而七条门禁里六条与数据库无关。注入 loader，生产传「查库 + 解密」
的实现，测试传「假快照」，编排逻辑照测不误。upstream_factory 同理，用来塞假上游。

排队为什么不阻塞事件循环
----------------------
单 worker（PROJECT_OVERVIEW §2）。排队等待必须是 ``await asyncio.sleep`` 让出控制
权，绝不能同步阻塞 —— 否则一个人排队，整个 worker 停摆，门禁 5「主站其他页面不受
影响」直接失败。同理等待有预算上限（``queue_wait_seconds``），等不到就换通道、最终
如实报错：无限等待会让每个排队请求都占着一个协程与一条连接，几十人排队就能耗尽
worker。

超时策略为什么由网关选、由工厂建
------------------------------
A2 要求费曼可到 90s、其余 60s，所以**总超时随 mode 变**。网关据 mode 算出
:class:`TimeoutPolicy` 交给 upstream_factory，由工厂去建带该策略的客户端。测试的
工厂则无视这个策略、一律用毫秒级 —— 这正是注入的意义：生产按 A2 取真实秒数，测试
取快值验证逻辑，两者互不干扰。

Key 的解密边界
------------
本模块**不解密**。loader 返回的 :class:`ChannelSnapshot` 已带好明文 Key，本模块只
把它透传给 :meth:`UpstreamClient.stream` 的 ``api_key``。解密（Fernet）属于「查库」
那一层，与数据库会话同处；把它留在 loader 里，编排层就完全不碰密钥材料，也就不会
在日志或异常里泄露它。
"""

from __future__ import annotations

import asyncio
import enum
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Final

from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.admission import AdmissionGate, Alert, Outcome
from app.services.ai_gateway.breaker import CircuitBreaker, FailureKind
from app.services.ai_gateway.capacity import channel_slots
from app.services.ai_gateway.capacity import global_valve as _compute_global_valve
from app.services.ai_gateway.metrics import (
    RequestOutcome,
    RequestRecord,
    record_from_channel,
)
from app.services.ai_gateway.routing import (
    NoChannelAvailable,
    RoutingMode,
    channel_is_configured,
    preferred_models_for,
    rank_candidates,
)
from app.services.ai_gateway.stream import (
    EventKind,
    TimeoutPolicy,
    TokenUsage,
    UpstreamClient,
    UpstreamError,
    UpstreamRateLimited,
    default_policy,
    feynman_policy,
)
from app.services.ai_guard import OutputGuard, harden

__all__ = [
    "DEFAULT_QUEUE_WAIT_SECONDS",
    "MAX_RETRIES",
    "AIGateway",
    "ChannelSnapshot",
    "GatewayEvent",
    "GatewayEventKind",
    "RankedChannels",
]

logger = logging.getLogger("kbsite.ai.gateway")

#: A9：重试最多 2 次（总尝试 3 次）。
MAX_RETRIES: Final[int] = 2

#: 排队等待预算（秒）。等不到槽就换通道，最终报错，不无限挂着 —— 见模块 docstring。
DEFAULT_QUEUE_WAIT_SECONDS: Final[float] = 30.0

#: 排队轮询间隔（秒）。0.5s 足够让「前面约 N 个请求」看起来在动（K2 要动效），
#: 又不至于频繁打 Redis。
_DEFAULT_QUEUE_POLL_SECONDS: Final[float] = 0.5


class GatewayEventKind(enum.Enum):
    """网关向上层（API → 前端）产出的事件种类。

    与 :class:`app.services.ai_gateway.stream.EventKind` 高度重合，但**故意分开**：
    上游事件是「从某个供应商收到的东西」，网关事件是「我们决定告诉前端的东西」。
    网关会新增 QUEUED（A5 排队位次）、把上游错误翻译成人话（K4）—— 这些都是供应商
    协议里没有的。若直接透传上游事件，前端就与某个供应商耦死了，而 A13 要求换供应商
    只是加一行。

    Attributes:
        DELTA: 一段增量文本。
        USAGE: token 用量。
        DONE: 流正常结束。
        ERROR: 人话错误消息（K4，不含 traceback / 状态码 / Key / URL）。
        QUEUED: 排队位次更新（A5 / K2）。
    """

    DELTA = "delta"
    USAGE = "usage"
    DONE = "done"
    ERROR = "error"
    QUEUED = "queued"


@dataclass(slots=True, frozen=True)
class GatewayEvent:
    """网关产出的一个事件。

    Attributes:
        kind: 种类。
        text: DELTA 的文本 / ERROR 的人话消息。
        position: QUEUED 的位次；``None`` 表示算不出（A5：只显示「正在排队」）。
        tokens: USAGE 的 token 总数。
    """

    kind: GatewayEventKind
    text: str = ""
    position: int | None = None
    tokens: int = 0


@dataclass(slots=True, frozen=True)
class ChannelSnapshot:
    """一条通道 + 它**已解密**的明文 Key。

    Attributes:
        channel: 通道行。
        api_key: 明文 Key。解密发生在 loader（与数据库会话同层），本模块只透传。
    """

    channel: ModelChannel
    api_key: str
    #: v4.9.0：这条通道被某个功能独占时填功能名（目前只有 "pbl"）。别的功能排序时跳过它，
    #: 只在自己没有任何可用通道时才借用，免得后台把通道全划给 PBL 后其他功能直接拒答。
    reserved_for: str | None = None


#: loader 的类型：返回一组通道快照。
ChannelLoader = Callable[[], Awaitable[Sequence[ChannelSnapshot]]]
#: upstream 工厂的类型：给一条通道 + 一个超时策略造一个上游客户端。
UpstreamFactory = Callable[[ModelChannel, TimeoutPolicy], UpstreamClient]
#: 埋点钩子的类型：把一次请求的完整埋点记录交给调用方（落 channel_usage）。
#:
#: **必须收 :class:`RequestRecord` 而不是 ``(channel, tokens)``**：``channel_usage``
#: 有 requests_ok / requests_429 / requests_fail / requests_queued / tokens_in /
#: tokens_out / p95_first_token_ms / avg_latency_ms 八列（C1），而 ``(channel,
#: tokens)`` 只够填一个数 —— 结局分不出来、in/out 拆不开、时序全丢。初版正是写成
#: 两个位置参数，而生产实现 :class:`RedisUsageSink.__call__` 收的是一个
#: ``RequestRecord``，于是每次成功请求都在收尾抛 ``TypeError``，被 API 层的
#: ``except Exception`` 吞成一帧「回答中断」，且 tokens_in 恒为 0。
MetricsSink = Callable[[RequestRecord], Awaitable[None]] | None

#: :meth:`AIGateway._rank_for` 的返回：排好序的候选通道、各通道的槽位、各通道的
#: 明文 Key。三者必须一起流转 —— ``ensure_available`` 与 ``stream`` 用的是同一份
#: 排序结果，分开算会让「预检说有通道、真跑时却没了」这类竞态更难查。给它一个别名
#: 是为了让那三处签名不必重复这一长串类型（也会超出行宽）。
RankedChannels = tuple[list[ModelChannel], dict[uuid.UUID, int], dict[uuid.UUID, str]]


class AIGateway:
    """AI 网关：一次 ``stream()`` 调用 = 一个用户请求的完整生命周期。

    实例**进程级共享**（单 worker）：熔断器与准入闸的状态必须跨请求累积，每请求
    新建的话「连续 3 次失败」永远凑不满。
    """

    def __init__(
        self,
        *,
        loader: ChannelLoader,
        upstream_factory: UpstreamFactory,
        gate: AdmissionGate,
        metrics_sink: MetricsSink = None,
        concurrency_budget: int = 64,
        queue_wait_seconds: float = DEFAULT_QUEUE_WAIT_SECONDS,
        queue_poll_seconds: float = _DEFAULT_QUEUE_POLL_SECONDS,
        max_retries: int = MAX_RETRIES,
        breaker_factory: Callable[[], CircuitBreaker] | None = None,
        policy_factory: Callable[[RoutingMode], TimeoutPolicy] | None = None,
    ) -> None:
        """建网关。

        Args:
            loader: 取通道快照（含明文 Key）。注入以便测试不碰数据库。
            upstream_factory: 给通道 + 策略造上游客户端。注入以便测试塞假上游。
            gate: 准入闸（A6）。注入以便测试控制 Redis 可用性。
            metrics_sink: 埋点钩子（C7），把 token 数交给调用方落库。``None`` 表示
                不落库（例如测试）。
            concurrency_budget: 站点侧并发预算（A5），默认 64；A13 要求可线上调整，
                生产从 :class:`app.core.config.Settings` 取。
            queue_wait_seconds: 排队等待预算，见模块 docstring。
            queue_poll_seconds: 排队轮询间隔。
            max_retries: A9 的重试预算。**必须是参数而不是读模块常量**：A13 要求
                「不改代码即可线上调整」，而 ``MAX_RETRIES`` 是那个调整项的默认值，
                不是权威来源。
            breaker_factory: 造熔断器的工厂。注入是为了让 A3 的阈值（连续失败数、
                冷却时长、试探租约）也能从 config 来 —— 否则 ``CircuitBreaker()``
                用的是模块常量，运营改 ``AI_BREAKER_COOLDOWN_SECONDS`` 毫无作用。
            policy_factory: 按路由模式选超时策略。同理，A2 的三层秒数必须来自
                config，否则费曼的 90s 在生产里根本不生效。
        """
        self._loader = loader
        self._upstream_factory = upstream_factory
        self._gate = gate
        self._metrics_sink = metrics_sink
        self._budget = concurrency_budget
        self._queue_wait = queue_wait_seconds
        self._queue_poll = queue_poll_seconds
        self._max_retries = max_retries
        self._breaker_factory = breaker_factory
        self._policy_factory = policy_factory or _policy_for_mode
        #: 每通道一个熔断器，跨请求常驻（A3）。
        self._breakers: dict[uuid.UUID, CircuitBreaker] = {}
        #: A8 降档建议：channel_id → 建议的新并发值。
        self._downgrades: dict[uuid.UUID, int] = {}

    # ------------------------------------------------------------------
    # 只读状态（供 I16/I18 与测试）
    # ------------------------------------------------------------------
    @property
    def gate(self) -> AdmissionGate:
        """准入闸。

        Returns:
            AdmissionGate: 当前闸。
        """
        return self._gate

    @property
    def degraded(self) -> bool:
        """Redis 是否不可用（A12）。

        Returns:
            bool: True 表示正在降级运行。
        """
        return self._gate.degraded

    @property
    def alerts(self) -> list[Alert]:
        """降级告警（I18 的告警历史）。

        Returns:
            list[Alert]: 告警列表。
        """
        return self._gate.alerts

    @property
    def downgrade_notices(self) -> list[str]:
        """A8 已发出的降档提示。

        Returns:
            list[str]: 提示文本。
        """
        notices: list[str] = []
        for breaker in self._breakers.values():
            notices.extend(breaker.downgrade_notices)
        return notices

    def breaker_for(self, channel_id: uuid.UUID) -> CircuitBreaker | None:
        """取一条通道的熔断器（I16 展示健康分/冷却剩余）。

        Args:
            channel_id: 通道 id。

        Returns:
            CircuitBreaker | None: 熔断器；该通道还没跑过任何请求时为 ``None``。
        """
        return self._breakers.get(channel_id)

    def suggested_concurrency(self, channel: ModelChannel) -> int:
        """A8 建议的上游并发值。

        Args:
            channel: 通道（需要它的登记值作兜底）。

        Returns:
            int: 降过档就是 A8 算出的新值；没降过档就是通道当前登记的
            ``upstream_max_concurrency``。**不用 0 当「无建议」哨兵** —— 0 并发是个
            危险值（显示在 I16 里会让运营以为这条通道该被关掉），而「没降过档」的
            正确含义是「维持登记值」。
        """
        return self._downgrades.get(channel.id, channel.upstream_max_concurrency)

    async def global_valve(self) -> int:
        """A5 的动态全局阀 = 所有 enabled 通道槽位之和。

        I18 的系统状态页要展示「AI 有效并发上限当前值」，那指的就是这个数。它
        **不是**存在某处的固定值，而是每次由当前 enabled 通道集算出来 —— I16 加
        一行自动放宽、关掉一行自动收紧（A5 原文）。所以这里要现取快照、现算。

        Returns:
            int: 当前全局阀。没有可用通道时为 0。
        """
        # J7：内存降级时把全局阀硬压到 2。与 A12 的 Redis 降级是两条独立路径，
        # 同时发生时 capacity 内部自然取更严的那个。读缓存而不是每次读 procfs：
        # 这是热路径，每请求一次 syscall 在缺内存的机器上得不偿失。
        from app.services.resource_state import current_state

        state = current_state()
        snapshots = await self._loader()
        return _compute_global_valve(
            [snap.channel for snap in snapshots],
            budget=self._budget,
            degraded=self._gate.degraded,
            memory_cap=state.memory.ai_concurrency_cap if state is not None else None,
        )

    # ------------------------------------------------------------------
    # 主流程
    # ------------------------------------------------------------------
    async def _rank_for(
        self,
        mode: RoutingMode,
        *,
        preferred_channel_id: str | None = None,
        preferred_models: Sequence[str] | None = None,
        only_channel_ids: Sequence[str] | None = None,
    ) -> RankedChannels:
        """装载通道、算槽位与在途、按 A11 排序。

        抽出来是因为 :meth:`ensure_available` 与 :meth:`stream` 都要用同一份排序
        结果，而两者的调用时机不同（前者在开流**之前**，后者在流里）。各算一遍
        会让「预检说有通道、真跑时却没了」这种竞态更难查。

        Args:
            mode: 路由模式。
            preferred_channel_id: V2.0.3 后台指定的专属通道 id（大题陪写）。
                命中某条通道时把它的 model 提到偏好首位；默认偏好仍拼在后面，
                保住 A11「首选不可用可降级」的语义。
            preferred_models: V2.0.3 后台指定的模型池（按权重降序）。专属通道
                未命中时用它覆盖偏好前缀。两者都 None 时行为与 A11 完全一致。
            only_channel_ids: v4.9.0 独占通道池（PBL）。非空时**只**在这些通道里排序，
                不落到公共通道；None 时跳过被独占的通道（别无可用时才借用）。

        Returns:
            RankedChannels: ``(排好序的候选, channel_id → 槽位, channel_id → 明文 Key)``。
        """
        snapshots = list(await self._loader())
        if only_channel_ids:
            wanted = {str(cid) for cid in only_channel_ids}
            snapshots = [snap for snap in snapshots if str(snap.channel.id) in wanted]
        else:
            shared = [snap for snap in snapshots if not snap.reserved_for]
            if any(channel_is_configured(snap.channel) for snap in shared):
                snapshots = shared
        channels = [snap.channel for snap in snapshots]
        keys = {snap.channel.id: snap.api_key for snap in snapshots}

        override: tuple[str, ...] | None = None
        if preferred_channel_id:
            for snap in snapshots:
                if str(snap.channel.id) == preferred_channel_id:
                    override = (snap.channel.model,)
                    break
        if override is None and preferred_models:
            override = tuple(preferred_models)
        if override is not None:
            # 覆盖项在前、默认偏好去重补尾：专属通道熔断时仍能降级到免费通道，
            # 而不是直接拒答（A11 的字面要求）。
            override = override + tuple(
                name for name in preferred_models_for(mode) if name not in override
            )

        # A11 路由排序（只读熔断状态，不烧试探名额，见 routing docstring）。
        slots_map = self._slots_map(channels)
        inflight_map = await self._inflight_map(channels)
        ranked = rank_candidates(
            channels,
            mode=mode,
            inflight=inflight_map,
            slots=slots_map,
            breakers=dict(self._breakers),
            now=_now(),
            preference_override=override,
        )
        return ranked, slots_map, keys

    async def ensure_available(
        self,
        mode: RoutingMode,
        *,
        preferred_channel_id: str | None = None,
        preferred_models: Sequence[str] | None = None,
        only_channel_ids: Sequence[str] | None = None,
    ) -> None:
        """**在开流之前**确认至少有一条可用通道，否则抛拒答（A11）。

        为什么必须有这个显式预检，而不是靠 :meth:`stream` 自己抛
        ----------------------------------------------------
        ``stream`` 是异步生成器，它的函数体要到**首次 ``__anext__()``** 才执行。
        而 ``StreamingResponse`` 一旦开始发送，SSE 的 200 与响应头就已经出去了，
        此时再抛 ``NoChannelAvailable`` 只能表现为「一条开了头又断掉的流」—— 前端
        收到 200 却没有任何内容，无法区分「没有通道」和「网络断了」。

        所以端点必须先 ``await ensure_available(mode)``：这一步在返回
        ``StreamingResponse`` 之前完成，异常能被统一错误处理渲染成正常的 503 JSON
        （``{code, msg, trace_id}``，K4）。

        Args:
            mode: 路由模式。
            preferred_channel_id: 后台指定的专属通道 id（None 走默认偏好）。
            preferred_models: 后台模型池（权重降序；None 走默认偏好）。

        Raises:
            NoChannelAvailable: 没有任何可用通道。
        """
        ranked, _slots, _keys = await self._rank_for(
            mode,
            preferred_channel_id=preferred_channel_id,
            preferred_models=preferred_models,
            only_channel_ids=only_channel_ids,
        )
        if not ranked:
            raise NoChannelAvailable

    async def stream(
        self,
        *,
        mode: RoutingMode,
        messages: Sequence[dict[str, str]],
        request_id: str | None = None,
        enable_search: bool = False,
        enable_thinking: bool | None = None,
        max_tokens: int | None = None,
        preferred_channel_id: str | None = None,
        preferred_models: Sequence[str] | None = None,
        only_channel_ids: Sequence[str] | None = None,
    ) -> AsyncIterator[GatewayEvent]:
        """跑一个用户请求，产出事件流（A1）。

        Args:
            mode: 哪个功能在要通道（A11 的路由依据 + A2 的超时依据）。
            messages: 对话消息，oldest first。
            request_id: 请求标识，贯穿日志与准入闸。
            enable_search: v1.2.4 适度联网：True 时透传给上游客户端，在请求体
                注入智谱官方 web_search 工具。默认 False，既有路径零变化。
            enable_thinking: v2.0.1 命题提速：非 None 时透传给上游客户端的
                ``enable_thinking``（False 关思考省 reasoning tokens）。默认
                None 不传该参数，既有调用形状与请求体零变化。
            max_tokens: v2.4.0 AI 图解的单次输出上限。None 保持既有调用形状；
                非 None 时透传给上游，也用作图解成本上限。
            preferred_channel_id: V2.0.3 大题陪写专属通道 id，透传 :meth:`_rank_for`。
            preferred_models: V2.0.3 大题陪写模型池（权重降序），透传 :meth:`_rank_for`。
                两者默认 None，既有调用形状与路由结果零变化。

        Yields:
            AsyncIterator[GatewayEvent]: DELTA / USAGE / QUEUED / DONE / ERROR。

        Raises:
            NoChannelAvailable: 没有任何可用通道（A11 拒答）。

        Notes:
            调用方应当**先** ``await ensure_available(mode)`` 再消费本生成器，理由见
            :meth:`ensure_available`：这里的 raise 发生在首次 ``__anext__()``，那时
            SSE 头可能已经发出去了。本方法保留这个 raise 是为了不静默 —— 万一调用方
            忘了预检，宁可炸也不要产出一个空流假装成功。

            流**中途**的失败不抛，而是 yield 一个 ERROR 事件（此时状态码已定，抛异常
            只会让前端看到一条断流，而 ERROR 事件能带人话消息）。
        """
        rid = request_id or uuid.uuid4().hex
        # v3.4.0：平台底线在这里统一加，所有 AI 功能都经过，单个入口忘了写也不漏。
        messages = harden(messages)
        ranked, slots_map, keys = await self._rank_for(
            mode,
            preferred_channel_id=preferred_channel_id,
            preferred_models=preferred_models,
            only_channel_ids=only_channel_ids,
        )
        if not ranked:
            raise NoChannelAvailable

        # A13：策略与重试预算都来自构造时注入的值（生产由 wiring 从 Settings 取），
        # 不读模块常量 —— 否则运营改环境变量毫无作用，而测试全绿。
        policy = self._policy_factory(mode)
        attempts = 0
        last_error: UpstreamError | None = None
        queue_exhausted = False

        for channel in ranked:
            if attempts > self._max_retries:
                break
            breaker = self._breaker(channel)

            # A6 准入：拿不到槽就在预算内轮询等待，期间 yield 位次（A5/K2）。
            got_slot = False
            deadline = _now() + self._queue_wait
            last_position: int | None = -1
            try:
                while True:
                    decision = await self._gate.try_acquire(
                        channel, slots=slots_map[channel.id], request_id=rid
                    )
                    if decision.outcome is Outcome.ADMITTED:
                        got_slot = True
                        break
                    # A7：本地拦下记 queued，不计失败、不触发熔断。
                    breaker.record_failure(FailureKind.LOCAL_QUEUED, now=_now())
                    if decision.position != last_position:
                        last_position = decision.position
                        yield GatewayEvent(GatewayEventKind.QUEUED, position=decision.position)
                    if _now() >= deadline:
                        break
                    await asyncio.sleep(self._queue_poll)
            except (asyncio.CancelledError, GeneratorExit):
                # v2.0.1 需求7b：拿槽前被取消（客户端断开/放弃叫停）。此刻 rid 可能
                # 已 RPUSH 进排队 list —— 不清就成幽灵条目，后面所有人位次虚高
                # （A5 禁止编造数字）。cancel_queue 的 LREM 幂等，没入队也无害；
                # 清理必须让位于取消传播，记日志后原样上抛。拿槽**后**的取消不走
                # 这里：由下面 try/finally 的 release 归还（release 同样清队列）。
                logger.info(
                    "排队中被取消，清理队列残留 channel=%s request=%s", channel.name, rid
                )
                await self._gate.cancel_queue(channel, request_id=rid)
                raise

            if not got_slot:
                # 这条通道在预算内没排到槽：换下一条候选（可能是别的模型/Key）。
                queue_exhausted = True
                continue

            # 拿到槽后，一切退出路径都必须归还槽（A10）。try/finally 保证即便下游
            # 提前 break（客户端断连，门禁 6）也会释放，否则槽泄漏 → 通道永久卡死。
            try:
                # A3：真正要发请求前占用试探名额。allow_request 有副作用，只在确定
                # 用这条通道时调（rank 阶段用的是只读的 can_accept）。
                if not breaker.allow_request(now=_now()):
                    # 罕见竞态：rank 到此刻之间，Half-Open 名额被别的请求取走了。
                    continue
                attempts += 1
                client = self._upstream_factory(channel, policy)
                async for event in self._relay(
                    client, channel, breaker, keys[channel.id], messages, rid,
                    enable_search=enable_search,
                    enable_thinking=enable_thinking,
                    max_tokens=max_tokens,
                ):
                    yield event
                return
            except UpstreamError as exc:
                last_error = exc
                self._record_failure(channel, breaker, exc)
                if not exc.retryable:
                    # A9：不可重试（4xx / 已吐内容后断连）换通道也没用，直接收场。
                    break
            finally:
                await self._gate.release(channel, request_id=rid)

        if queue_exhausted and last_error is None:
            yield GatewayEvent(GatewayEventKind.ERROR, text="AI 繁忙，请稍后再试")
        else:
            yield GatewayEvent(GatewayEventKind.ERROR, text=self._error_text(last_error))

    async def _relay(
        self,
        client: UpstreamClient,
        channel: ModelChannel,
        breaker: CircuitBreaker,
        api_key: str,
        messages: Sequence[dict[str, str]],
        request_id: str,
        *,
        enable_search: bool = False,
        enable_thinking: bool | None = None,
        max_tokens: int | None = None,
    ) -> AsyncIterator[GatewayEvent]:
        """对一条已获准入的通道发流式请求并转成网关事件（A1/A2/C7）。

        Args:
            client: 上游客户端（工厂按 mode 的超时策略建好）。
            channel: 通道。
            breaker: 该通道的熔断器。
            api_key: 明文 Key。
            messages: 对话消息。
            request_id: 请求标识。
            enable_search: 联网开关。仅 True 时才向客户端传该参数 —— 既有
                严格签名的测试替身不认识它，False 路径保持原调用形状。
            enable_thinking: 思考开关。仅非 None 时才向客户端传该参数 ——
                同 enable_search，None 路径保持原调用形状（严格签名替身不认识它）。
            max_tokens: 单次输出上限。None 路径保持既有调用形状。

        Yields:
            AsyncIterator[GatewayEvent]: 事件流。

        Raises:
            UpstreamError: 上游失败，由 :meth:`stream` 捕获决定重试还是收场。
        """
        started = _now()
        first_token_at: float | None = None
        usage: TokenUsage | None = None
        # 只在真的要开启时才带对应参数：既有严格签名的测试替身不认识新键，
        # 默认路径（search=False / thinking=None）必须保持原调用形状。
        if max_tokens is not None:
            stream = client.stream(
                channel,
                messages=messages,
                api_key=api_key,
                request_id=request_id,
                enable_search=enable_search,
                enable_thinking=enable_thinking,
                max_tokens=max_tokens,
            )
        elif enable_thinking is not None:
            stream = client.stream(
                channel, messages=messages, api_key=api_key, request_id=request_id,
                enable_search=enable_search, enable_thinking=enable_thinking,
            )
        elif enable_search:
            stream = client.stream(
                channel, messages=messages, api_key=api_key, request_id=request_id,
                enable_search=True,
            )
        else:
            stream = client.stream(
                channel, messages=messages, api_key=api_key, request_id=request_id
            )
        guard = OutputGuard()
        async for event in stream:
            if event.kind is EventKind.DELTA:
                if first_token_at is None:
                    first_token_at = _now()
                if guard.tripped:
                    # 已换成固定文案。剩下的只读不发，好拿到末尾的真实用量。
                    continue
                visible = guard.feed(event.text)
                if visible:
                    yield GatewayEvent(GatewayEventKind.DELTA, text=visible)
            elif event.kind is EventKind.USAGE and event.usage is not None:
                # C7：token 一律取响应体 usage，禁止自估。
                usage = event.usage
                yield GatewayEvent(GatewayEventKind.USAGE, tokens=usage.total_tokens)
            elif event.kind is EventKind.DONE:
                rest = guard.flush()
                if rest:
                    yield GatewayEvent(GatewayEventKind.DELTA, text=rest)
                yield GatewayEvent(GatewayEventKind.DONE)

        # 走到这里说明流正常读完（DONE）：清连续失败、上报用量（C7）。
        breaker.record_success(now=_now())
        if self._metrics_sink is not None and usage is not None:
            finished = _now()
            await self._metrics_sink(
                # record_from_channel 负责把 channel_id 与 model 成对取自同一行 ——
                # 手写两遍就有拿 A 通道 id 配 B 通道 model 的机会，而 I16 的用量表
                # 看不出这种错位。
                record_from_channel(
                    channel,
                    outcome=RequestOutcome.OK,
                    tokens_in=usage.prompt_tokens,
                    tokens_out=usage.completion_tokens,
                    first_token_ms=(
                        int((first_token_at - started) * 1000)
                        if first_token_at is not None
                        else None
                    ),
                    total_ms=int((finished - started) * 1000),
                )
            )

    # ------------------------------------------------------------------
    # 槽位与在途
    # ------------------------------------------------------------------
    def _slots_map(self, channels: Sequence[ModelChannel]) -> dict[uuid.UUID, int]:
        """算每条通道的槽位数（A5）。

        Args:
            channels: 全部通道。

        Returns:
            dict[uuid.UUID, int]: channel_id → 槽位数。
        """
        total_weight = sum(c.weight for c in channels if c.enabled) or 1
        slots = {
            channel.id: channel_slots(
                channel, budget=self._budget, total_weight=total_weight
            )
            for channel in channels
        }

        # J7：内存降级时**准入本身**也要收紧，不能只改 global_valve 的显示值。
        # 准入用的是这里的 slots_map（见 _rank_for），只改显示等于没降级。
        #
        # 按启用通道数均分那个 2：两条通道各 1，一条通道独得 2。max(1, ...) 保底
        # 是因为通道既然启用就该能服务，分到 0 等于把它悄悄禁用。
        from app.services.resource_state import current_state

        state = current_state()
        cap = state.memory.ai_concurrency_cap if state is not None else None
        if cap is not None:
            enabled_ids = [c.id for c in channels if c.enabled]
            if enabled_ids:
                share = max(1, cap // len(enabled_ids))
                for cid in enabled_ids:
                    slots[cid] = min(slots[cid], share)
        return slots

    async def _inflight_map(self, channels: Sequence[ModelChannel]) -> dict[uuid.UUID, int]:
        """取每条通道的当前在途数，供 A5 的拥堵度排序。

        Args:
            channels: 全部通道。

        Returns:
            dict[uuid.UUID, int]: channel_id → 在途数。
        """
        return {channel.id: await self._gate.inflight_count(channel) for channel in channels}

    # ------------------------------------------------------------------
    # 熔断与降档
    # ------------------------------------------------------------------
    def _breaker(self, channel: ModelChannel) -> CircuitBreaker:
        """取（或建）一条通道的熔断器。

        Args:
            channel: 通道。

        Returns:
            CircuitBreaker: 该通道的熔断器，进程级常驻。
        """
        breaker = self._breakers.get(channel.id)
        if breaker is None:
            # A13：用注入的工厂建熔断器，A3 的阈值（连续失败数、冷却时长、试探租约）
            # 才真的来自 config。直接 ``CircuitBreaker()`` 用的是模块常量，那样运营改
            # ``AI_BREAKER_COOLDOWN_SECONDS`` 毫无作用，而测试照样全绿。
            factory = self._breaker_factory
            breaker = factory() if factory is not None else CircuitBreaker()
            self._breakers[channel.id] = breaker
        return breaker

    def _record_failure(
        self, channel: ModelChannel, breaker: CircuitBreaker, exc: UpstreamError
    ) -> None:
        """把一次上游失败记进熔断器，并在 429 时触发 A8 降档。

        Args:
            channel: 通道。
            breaker: 熔断器。
            exc: 上游错误。
        """
        breaker.record_failure(_failure_kind(exc), now=_now())
        if isinstance(exc, UpstreamRateLimited):
            # A8：以首次探测到的真实 429 为准自动降档，并留提示给运营去后台改数。
            self._downgrades[channel.id] = breaker.downgrade_on_429(channel)

    # ------------------------------------------------------------------
    # 错误消息（K4 / C7）
    # ------------------------------------------------------------------
    @staticmethod
    def _error_text(exc: UpstreamError | None) -> str:
        """把内部错误翻成人话（K4：禁止暴露 traceback / 状态码 / 英文异常）。

        Args:
            exc: 最后一次上游错误，可能为 None。

        Returns:
            str: 给用户看的消息。
        """
        if exc is not None and exc.emitted:
            # A9：已经吐过内容后断开，处置是「提示回答中断、保留输入」，与「压根没
            # 答上来」是两回事，措辞要区分（前端据此保留用户草稿，K1）。
            return "回答中断，请点击重试"
        return "AI 服务暂时不可用，请稍后再试"


def _now() -> float:
    """单调时钟，用于熔断与租约的时间判定。

    用 :func:`time.monotonic` 而非 ``time.time``：系统时钟可能被 NTP 回拨，而熔断
    冷却与试探租约都是「过了多少秒」的判定，回拨会让冷却永远不过期或瞬间过期。

    Returns:
        float: 单调秒。
    """
    return time.monotonic()


def _policy_for_mode(mode: RoutingMode) -> TimeoutPolicy:
    """按路由模式选超时策略（A2：费曼长文可到 90s，其余 60s）。

    Args:
        mode: 路由模式。

    Returns:
        TimeoutPolicy: 该模式该用的三层超时。
    """
    # A2 只点名费曼可放宽到 90s。命题（QUIZ）虽然也优先长上下文模型，但输出是
    # 结构化 4 题（E2），不长，用标准 60s。
    if mode is RoutingMode.FEYNMAN:
        return feynman_policy()
    return default_policy()


def _failure_kind(exc: UpstreamError) -> FailureKind:
    """把一个上游异常映射成熔断失败种类（A7/A8 要区分它们）。

    Args:
        exc: 上游错误。

    Returns:
        FailureKind: 对应的种类。
    """
    from app.services.ai_gateway.stream import (
        StreamAborted,
        UpstreamConnectTimeout,
        UpstreamFirstByteTimeout,
        UpstreamHTTPError,
        UpstreamTotalTimeout,
    )

    if isinstance(exc, UpstreamRateLimited):
        return FailureKind.UPSTREAM_429
    if isinstance(exc, UpstreamHTTPError):
        status = exc.status_code or 0
        return FailureKind.UPSTREAM_5XX if status >= 500 else FailureKind.UPSTREAM_4XX
    if isinstance(exc, UpstreamFirstByteTimeout | UpstreamTotalTimeout):
        return FailureKind.TIMEOUT
    if isinstance(exc, UpstreamConnectTimeout):
        return FailureKind.CONNECT_ERROR
    if isinstance(exc, StreamAborted):
        # 已吐内容后断开：对用户是「回答中断」，对熔断算一次超时类失败。
        return FailureKind.TIMEOUT
    return FailureKind.CONNECT_ERROR
