"""P1-3 阶段的七条破坏性门禁（阶段短提示词点名的验收门禁）。

分层策略：哪条门禁用真实 HTTP、哪条用进程内 mock
------------------------------------------
七条门禁考的是**不同层面**的事实，硬要用同一种手段去测会同时损失可信度与稳定性：

* **门禁 1（Key 填错）与门禁 3（6s 切断 + 连接确实被关闭）走真实 HTTP**
  （:mod:`tests.fake_upstream`，子线程里的 uvicorn）。门禁 3 的「上游连接确实被
  关闭」是一个 **TCP 层**事实：只有真实连接才能让**服务端**观测到对端断开
  （Starlette 取消 body 生成器）。MockTransport 是同进程函数调用，压根没有连接，
  只能证明「我们调了 aclose」，证明不了「上游看见了」。这两条都是单请求的时间行为，
  真实 HTTP 稳定可靠。

* **门禁 2、4、5、6、7 走进程内 mock 上游**。它们考的是并发与状态机，而并发时序在
  真实 HTTP 上会抖（实测：线程化 uvicorn 下并发三路会偶发首字节超时）。把验收判据
  建在抖动之上，门禁就会时红时绿，而 flaky 的门禁比没有门禁更糟 —— 运营会学会忽略
  红灯。进程内 mock 是确定性的，且能把「上游真的会 429」也建模出来（见下）。

门禁 7 的「上游侧 0 个 429」为什么必须让 mock **会**返回 429
--------------------------------------------------
这是本文件最重要的一个设计决定。若假上游从不返回 429，那「上游侧 0 个 429」这条
断言**恒真**、毫无证明力 —— 它会绿，但它什么都没测。

所以 :class:`_MockUpstream` 支持 ``rate_limit_per_second`` 与 ``max_concurrency``：
当它**真的**被超额并发/超频打到时，它会如实返回 429。于是「0 个 429」成为一个
可证伪的断言：只有网关的本地预判（A6）真的把第 2、3 条拦在本地、从未发给上游，
上游才不可能 429。同理 ``peak_concurrency`` 记录上游观测到的最大并发，门禁 7 断言
它恒为 1 —— 那才是「第 2 个请求根本不发给上游」（A6 原文）的直接证据。

与既有单元测试的分工
------------------
零件级行为（容量公式、熔断三态、准入原子性、SSE 解析、路由偏好）各有自己的测试文件。
本文件只测**组合**：七条门禁每一条都横跨 2-4 个模块，考的正是「零件全绿但装起来错」
的那类问题 —— P1-2 交接文档记过「测试全绿 ≠ 功能可用」（路由从未挂载、Celery 任务
从未注册都逃过了几百项测试）。

每条门禁都能被 `scripts/_validate_p1_3.py` 单独点名运行，并照抄 PASS / FAIL。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
import redis.asyncio as aioredis
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import Settings, get_settings
from app.core.security import derive_fernet_key, encrypt_secret
from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.admission import AdmissionGate
from app.services.ai_gateway.breaker import BreakerState
from app.services.ai_gateway.capacity import global_valve
from app.services.ai_gateway.gateway import AIGateway, ChannelSnapshot, GatewayEventKind
from app.services.ai_gateway.routing import (
    MODEL_FLASH_47,
    MODEL_FLASH_250414,
    NoChannelAvailable,
    RoutingMode,
    describe_status,
)
from app.services.ai_gateway.stream import (
    TimeoutPolicy,
    UpstreamHTTPError,
    UpstreamRateLimited,
)
from app.services.ai_gateway.wiring import build_channel_loader
from tests._migrated_db import (
    build_migrated_url,
    create_database,
    drop_database,
    migrate_blocking,
)

_PREFIX = "kbsite_p13_gate"

_MESSAGES = [{"role": "user", "content": "hi"}]


# ---------------------------------------------------------------------------
# 进程内 mock 上游（会如实返回 429，见模块 docstring）
# ---------------------------------------------------------------------------


@dataclass
class _MockUpstream:
    """一个可编程、会**如实拒绝**超额请求的 mock 上游。

    Attributes:
        behavior: ``ok`` / ``401`` / ``500`` / ``break`` / ``rate_limited``。
        max_concurrency: 上游能同时处理的最大请求数；超过就返回 429。``None`` = 不限。
        rate_limit_per_second: 上游每秒最多接受几个请求；超过就返回 429。``None`` = 不限。
        hold: 若给定，吐完首帧后等这个 event 被 set 才继续（用来稳定地占住槽位）。
        text: ``ok`` 模式吐的文本。
        calls: 收到的请求数。
        concurrent: 当前在处理的请求数。
        peak_concurrency: **观测到的最大并发**（门禁 7 的核心证据）。
        rate_limited_responses: 本 mock 返回过多少次 429（门禁 2/7 断言它为 0）。
        seconds: 收到请求的时刻列表（用于按秒统计频次）。
    """

    behavior: str = "ok"
    max_concurrency: int | None = None
    rate_limit_per_second: int | None = None
    hold: asyncio.Event | None = None
    text: str = "答"
    calls: int = 0
    concurrent: int = 0
    peak_concurrency: int = 0
    rate_limited_responses: int = 0
    seconds: list[float] = field(default_factory=list)

    async def stream(
        self,
        channel: ModelChannel,
        *,
        messages: Any = None,
        api_key: str | None = None,
        request_id: str | None = None,
    ) -> AsyncIterator[Any]:
        """模拟一次上游流式请求。

        Args:
            channel: 通道（mock 不用它，签名要与真实客户端一致）。
            messages: 对话消息。
            api_key: 明文 Key。
            request_id: 请求标识。

        Yields:
            AsyncIterator[Any]: delta / usage / done 事件。

        Raises:
            UpstreamRateLimited: 超过并发或频次上限（**这就是「上游会 429」**）。
            UpstreamHTTPError: ``behavior`` 为 401/500 时。
            StreamAborted: ``behavior`` 为 break 且已吐过内容时。
        """
        from app.services.ai_gateway.stream import (
            EventKind,
            StreamAborted,
            StreamEvent,
            TokenUsage,
        )

        self.calls += 1
        self.seconds.append(time.monotonic())

        # --- 上游的真实拒绝行为（让「0 个 429」成为可证伪的断言）---
        if self.max_concurrency is not None and self.concurrent >= self.max_concurrency:
            self.rate_limited_responses += 1
            raise UpstreamRateLimited("上游并发超限", retryable=True, status_code=429)
        if self.rate_limit_per_second is not None:
            now = time.monotonic()
            recent = [t for t in self.seconds if now - t <= 1.0]
            if len(recent) > self.rate_limit_per_second:
                self.rate_limited_responses += 1
                raise UpstreamRateLimited("上游频次超限", retryable=True, status_code=429)

        if self.behavior == "401":
            raise UpstreamHTTPError("上游拒绝了请求", retryable=False, status_code=401)
        if self.behavior == "500":
            raise UpstreamHTTPError("上游服务异常", retryable=True, status_code=500)
        if self.behavior == "rate_limited":
            self.rate_limited_responses += 1
            raise UpstreamRateLimited("上游请求过于频繁", retryable=True, status_code=429)

        self.concurrent += 1
        self.peak_concurrency = max(self.peak_concurrency, self.concurrent)
        try:
            yield StreamEvent(kind=EventKind.DELTA, text=self.text)
            if self.behavior == "break":
                # 已吐过内容后断开：A9 禁止续传，所以 retryable=False。
                raise StreamAborted("上游连接中断", retryable=False, emitted=True)
            if self.hold is not None:
                await self.hold.wait()
            yield StreamEvent(kind=EventKind.USAGE, usage=TokenUsage(11, 7, 18))
            yield StreamEvent(kind=EventKind.DONE)
        finally:
            self.concurrent -= 1


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """建 scratch 库、跑迁移、结束删库。

    门禁要跑真实的 loader（查 ``model_channels`` + Fernet 解密 + 跳过未配置的行），
    所以必须有一个真库。

    Yields:
        AsyncIterator[str]: 迁移库的 async URL。
    """
    admin, name, url = build_migrated_url(_PREFIX)
    asyncio.run(create_database(admin, name))
    try:
        migrate_blocking(url)
        yield url
    finally:
        asyncio.run(drop_database(admin, name))


@pytest.fixture
async def engine(migrated_url: str) -> AsyncIterator[AsyncEngine]:
    """绑到迁移库的引擎。

    Yields:
        AsyncIterator[AsyncEngine]: 每测试后 dispose。
    """
    eng = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
async def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """会话工厂，供 loader 与门禁自己开短会话。

    Args:
        engine: 迁移库引擎。

    Returns:
        async_sessionmaker[AsyncSession]: 工厂。
    """
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture
async def db(session_factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """一个会话，测试后清掉本文件写的通道行。

    Yields:
        AsyncIterator[AsyncSession]: 会话。
    """
    async with session_factory() as session:
        yield session
        await session.rollback()
    async with session_factory() as cleanup:
        rows = (
            await cleanup.execute(select(ModelChannel).where(ModelChannel.name.like("gate-%")))
        ).scalars().all()
        for row in rows:
            await cleanup.delete(row)
        await cleanup.commit()


@pytest.fixture
async def redis_client() -> AsyncIterator[aioredis.Redis]:
    """连测试 Redis，前后清 ``kbsite:aigw:*``。

    Yields:
        AsyncIterator[aioredis.Redis]: 客户端。
    """
    client = aioredis.from_url(get_settings().redis_dsn, decode_responses=True)
    await _wipe(client)
    try:
        yield client
    finally:
        await _wipe(client)
        await client.aclose()


async def _wipe(client: aioredis.Redis) -> None:
    """删网关键。

    Args:
        client: Redis 客户端。
    """
    async for key in client.scan_iter(match="kbsite:aigw:*", count=500):
        await client.delete(key)


@pytest.fixture(scope="module")
def upstream_server() -> Any:
    """真实 HTTP 假上游（门禁 1 与门禁 3 用）。整个模块共享一个实例。

    Yields:
        Any: 已启动的 :class:`FakeUpstreamServer`。
    """
    from tests.fake_upstream import FakeUpstreamServer

    server = FakeUpstreamServer()
    server.start()
    try:
        yield server
    finally:
        server.stop()


async def _seed_channel(
    db: AsyncSession,
    *,
    name: str,
    model: str,
    upstream: int = 30,
    base_url: str = "https://unused.test/v1",
    plaintext_key: str = "sk-real-key",
    qps_limit: int | None = None,
    rpm_limit: int | None = None,
    weight: int = 10,
) -> ModelChannel:
    """插入一条**已配好 Key** 的通道（Key 用项目自己的 Fernet 机制加密入库）。

    Args:
        db: 会话。
        name: 通道名（必须以 ``gate-`` 开头，供夹具清理）。
        model: 模型标识。
        upstream: 上游真实并发。
        base_url: 上游根地址。
        plaintext_key: 明文 Key。
        qps_limit: 自设每秒上限（门禁 2）。
        rpm_limit: 自设每分钟上限。
        weight: 权重。

    Returns:
        ModelChannel: 已 commit 的通道行。
    """
    fernet = derive_fernet_key(get_settings().secret_key)
    channel = ModelChannel(
        name=name,
        provider="zhipu",
        model=model,
        base_url=base_url,
        key_encrypted=encrypt_secret(plaintext_key, fernet),
        upstream_max_concurrency=upstream,
        upstream_max_rpm=1800,
        upstream_max_tpm=500_000,
        qps_limit=qps_limit,
        rpm_limit=rpm_limit,
        weight=weight,
        enabled=True,
        health_score=100,
    )
    db.add(channel)
    await db.commit()
    await db.refresh(channel)
    return channel


def _make_gateway(
    session_factory: async_sessionmaker[AsyncSession],
    gate: AdmissionGate,
    upstream: _MockUpstream,
    *,
    upstream_factory: Callable[[ModelChannel, TimeoutPolicy], Any] | None = None,
    policy: TimeoutPolicy | None = None,
    queue_wait: float = 0.5,
    queue_poll: float = 0.05,
    max_retries: int = 2,
    budget: int = 64,
) -> AIGateway:
    """装配一个用**真实 loader**、mock 上游的网关。

    loader 是真的（查库 + Fernet 解密 + 跳过未配置的行），所以门禁同时验证了 P1-1
    交接文档警告的「必须跳过空 Key 通道」。上游默认换成 mock。

    ``upstream_factory`` 是留给门禁 1 的：它要证明「Key 填错 → 上游回 401 → 熔断」，
    而 401 必须来自**真实 HTTP** 才有意义（MockTransport 只能证明我们自己抛了个
    401）。初版没有这个参数，所有门禁都被接到 mock 上，于是门禁 1 的请求根本没打到
    真上游 —— ``state.requests`` 恒为 0，那条门禁形同虚设。

    Args:
        session_factory: 会话工厂，供 loader 查通道。
        gate: 准入闸（真 Redis 或指向死端口的降级版）。
        upstream: mock 上游（``upstream_factory`` 为 None 时使用）。
        upstream_factory: 覆盖上游工厂，供需要真实 HTTP 的门禁使用。
        policy: 超时策略；``None`` 用宽松默认（门禁 3 会传紧的）。
        queue_wait: 排队等待预算（缩小以让测试快）。
        queue_poll: 排队轮询间隔。
        max_retries: A9 重试预算。
        budget: A5 站点并发预算。

    Returns:
        AIGateway: 装配好的网关。
    """
    chosen = policy or TimeoutPolicy(connect=3.0, first_byte=3.0, total=6.0)
    factory = upstream_factory or (lambda channel, _policy: _UpstreamAdapter(upstream))
    return AIGateway(
        loader=build_channel_loader(lambda: session_factory()),
        upstream_factory=factory,
        gate=gate,
        concurrency_budget=budget,
        queue_wait_seconds=queue_wait,
        queue_poll_seconds=queue_poll,
        max_retries=max_retries,
        policy_factory=lambda mode: chosen,
    )


class _UpstreamAdapter:
    """把 :class:`_MockUpstream` 适配成 :class:`UpstreamClient` 的形状。

    存在理由：``AIGateway`` 的 ``upstream_factory`` 契约要求返回一个有
    ``stream(...)`` 的对象并带 ``policy`` 属性（门禁 3 要断言 policy 被透传）。
    """

    def __init__(self, mock: _MockUpstream) -> None:
        """绑定 mock。

        Args:
            mock: 被适配的 mock 上游。
        """
        self._mock = mock
        self.policy: TimeoutPolicy | None = None

    def stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        """转发到 mock 的 stream。

        Args:
            *args: 位置参数。
            **kwargs: 关键字参数。

        Returns:
            AsyncIterator[Any]: mock 的事件流。
        """
        return self._mock.stream(*args, **kwargs)


async def _collect(stream: AsyncIterator[Any]) -> list[Any]:
    """跑完一个事件流并收集。

    Args:
        stream: 网关事件流。

    Returns:
        list[Any]: 全部事件。
    """
    return [event async for event in stream]


def _text_of(events: list[Any]) -> str:
    """把所有 delta 拼起来。

    Args:
        events: 事件列表。

    Returns:
        str: 回答文本。
    """
    return "".join(e.text for e in events if e.kind is GatewayEventKind.DELTA)


async def _wait_until(
    predicate: Callable[[], bool], *, timeout: float = 5.0, interval: float = 0.02
) -> bool:
    """轮询等待一个条件成立，而不是 ``sleep`` 一个拍脑袋的时长。

    为什么门禁里不能用固定 ``sleep``
    ----------------------------
    门禁 5 与 7 要观察「前 N 路占住槽、其余在排队」这个**中间状态**。用固定 sleep
    去赌它，就是在赌「这段时间足够让所有请求跑完各自的 DB 查询与 Redis 往返」——
    而这个时长取决于机器负载、连接池状态、以及本门禁排在测试序列的第几位。实测
    门禁 7 排在多个用例之后时，0.3s 不够，请求还没打到上游断言就先跑了，得到
    ``calls == 0`` 这种与实现无关的假失败。

    轮询把「等多久」交给条件本身：条件一满足立刻继续，慢机器上多等一会儿也不会错。
    这与项目既有笔记里「别用固定 sleep 赌仿真冷却，改用 vi.waitFor 轮询」是同一条
    纪律。

    Args:
        predicate: 无参判定函数，返回 True 表示条件已满足。
        timeout: 最长等待秒数。
        interval: 轮询间隔。

    Returns:
        bool: 条件是否在超时前成立。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return predicate()


async def _wait_until_async(
    predicate: Callable[[], Awaitable[bool]], *, timeout: float = 5.0, interval: float = 0.02
) -> bool:
    """:func:`_wait_until` 的异步版：判定函数本身需要 await（例如查 Redis 队列）。

    Args:
        predicate: 无参异步判定函数。
        timeout: 最长等待秒数。
        interval: 轮询间隔。

    Returns:
        bool: 条件是否在超时前成立。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await predicate():
            return True
        await asyncio.sleep(interval)
    return await predicate()


# ===========================================================================
# 门禁 1：Key 故意填错 → 熔断触发、自动跳过、不拖垮 worker、后台可见失败计数
# ===========================================================================


async def test_gate_1_wrong_key_opens_breaker_and_is_skipped(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: aioredis.Redis,
    upstream_server: Any,
) -> None:
    """门禁 1：Key 填错时，熔断触发、之后自动跳过、不拖垮 worker、后台能看到失败计数。

    用**真实 HTTP** 的 401 路径：Key 填错的表现就是上游回 401，而这必须是真连接才
    能如实复现（连 Fernet 解密都是真的走一遍 —— 密文是合法 token，解出来是个错的
    明文 Key，正是「运营填错了 Key」的准确形态）。

    四个断言各自对应门禁的一个分句：

    1. **不拖垮 worker** —— 401 是 A9 的**非**幂等错误，不得重试。若实现无脑重试，
       每次提问会打上游 3 次，worker 被无谓占住三倍时间。断言「3 次提问 = 3 次请求」。
    2. **熔断触发** —— 连续 3 次失败后状态必须是 Open（A3）。
    3. **自动跳过** —— 熔断后第 4 次提问**一次上游请求都不发**，直接拒答。这才是
       「跳过」的实证：不是「发了但失败了」，而是根本不发。
    4. **后台可见失败计数** —— ``describe_status`` 的 fail_count 必须大于 0，且绝不
       泄露 Key 与 base_url（C7）。
    """
    upstream_server.set_mode("401")
    upstream_server.reset_counters()

    channel = await _seed_channel(
        db,
        name="gate-badkey",
        model=MODEL_FLASH_250414,
        base_url=upstream_server.base_url,
        plaintext_key="sk-WRONG-KEY",
    )
    # 用**真实** UpstreamClient 打假上游的 401，不能用 mock：mock 只会证明「我们自己
    # 抛了个 401」，而门禁 1 要证的是「网关拿到真实 401 后的完整处置链」——包括 Fernet
    # 解密出错 Key、发出真请求、收到真 401、按 A9 判定不可重试、按 A3 累计熔断。
    from app.services.ai_gateway.stream import UpstreamClient

    gateway = _make_gateway(
        session_factory,
        AdmissionGate(client=redis_client),
        _MockUpstream(),
        upstream_factory=lambda channel, _policy: UpstreamClient(
            policy=TimeoutPolicy(connect=3.0, first_byte=3.0, total=6.0)
        ),
    )

    started = time.monotonic()
    for _ in range(3):
        await _collect(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))
    elapsed = time.monotonic() - started

    # (1) 不拖垮 worker：401 不可重试，所以 3 次提问 = 恰好 3 次上游请求。
    assert upstream_server.state.requests == 3, "401 被重试了，worker 会被无谓占住"
    # 且必须在合理时间内跑完（没有被超时/重试拖住）。
    assert elapsed < 20.0, f"3 次失败请求耗时 {elapsed:.1f}s，说明有阻塞或重试风暴"

    # 发给上游的必须是解密后的明文（错的）Key，不是 Fernet 密文。
    assert upstream_server.state.seen_auth == ["Bearer sk-WRONG-KEY"] * 3

    # (2) 熔断触发。
    breaker = gateway.breaker_for(channel.id)
    assert breaker is not None
    assert breaker.state is BreakerState.OPEN, "连续 3 次失败后应当熔断（A3）"

    # (3) 自动跳过：熔断后不再打上游，且如实拒答。
    with pytest.raises(NoChannelAvailable):
        await _collect(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))
    assert upstream_server.state.requests == 3, "熔断后仍在打上游，没有跳过"

    # (4) 后台可见失败计数，且不泄露 Key / base_url（C7）。
    payload = describe_status(
        [channel], gateway, global_valve=await gateway.global_valve(), now=time.monotonic()
    )
    row = payload["channels"][0]
    assert row["fail_count"] > 0, "后台看不到失败计数，运营无法发现 Key 填错了"
    assert row["state"] == "open"

    import json

    body = json.dumps(payload, ensure_ascii=False, default=str)
    assert "sk-WRONG-KEY" not in body, "Key 明文泄露到后台响应了"
    assert upstream_server.base_url.split("//")[1].split(":")[0] not in body, (
        "base_url 泄露到后台响应了（C7 要求前端永不出现）"
    )

    # ---- 场景二：双通道，A9 的真正判据 ----
    # 上面的单通道场景在**结构上**区分不了「4xx 立即收场」与「4xx 被误标为可重试后
    # 换下一条候选再试」：候选只有一条时，无论 break 还是自然耗尽，上游都只被打一次，
    # 聚合计数完全相同。加第二条同样返回 401 的通道才有区分力 —— 正确实现第一次失败
    # 即 break，绝不碰第二条；违规实现（4xx 误标可重试）会把第二条也打一次。
    from tests.fake_upstream import FakeUpstreamServer

    second = FakeUpstreamServer()
    second.start()
    try:
        second.set_mode("401")
        second.reset_counters()
        upstream_server.reset_counters()

        # 两条新通道各自指向一个 401 上游；此前熔断的 gate-badkey 已被 can_accept
        # 过滤掉，不会混进候选。名字必须以 ``gate-`` 开头 —— db 夹具靠这个前缀清行，
        # 漏网的通道会残留到后面的门禁里，把候选计数搞乱（初版叫 gate1-a/gate1-b
        # 就正好漏掉，害门禁 2 与门禁 5 一起变红）。
        await _seed_channel(
            db,
            name="gate-badkey-a",
            model=MODEL_FLASH_250414,
            base_url=upstream_server.base_url,
            plaintext_key="sk-a",
        )
        await _seed_channel(
            db,
            name="gate-badkey-b",
            model=MODEL_FLASH_250414,
            base_url=second.base_url,
            plaintext_key="sk-b",
        )

        before_a = upstream_server.state.requests
        before_b = second.state.requests
        events = await _collect(
            gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES)
        )
        hits_a = upstream_server.state.requests - before_a
        hits_b = second.state.requests - before_b
        assert hits_a + hits_b == 1, (
            f"A9 违规：4xx 不可重试，两条候选合计只应被打 1 次，"
            f"实际 A={hits_a} B={hits_b}（说明失败后换了通道再试）"
        )
        assert any(e.kind is GatewayEventKind.ERROR for e in events), (
            "双通道全 401 时必须如实拒答"
        )
    finally:
        second.stop()


# ===========================================================================
# 门禁 2：qps_limit=1 → 预判生效、上游侧不再出现 429、队列位次合理
# ===========================================================================


async def test_gate_2_qps_limit_prevents_upstream_429(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: aioredis.Redis,
) -> None:
    """门禁 2：``qps_limit=1`` 时预判生效，上游侧**基本不再出现 429**，队列位次合理。

    这条门禁的价值全在于「上游**会**429」：mock 上游被设成 ``rate_limit_per_second=1``，
    即同一秒内第 2 个到达的请求会被它如实拒绝。于是「上游 0 个 429」成为可证伪的断言
    —— 只有 A6 的本地预判真的把第 2 条拦在网关里，上游才收不到它。

    若 mock 从不返回 429，这条断言会恒真、什么都测不到（见模块 docstring）。

    断言：
    * 第 1 条放行并真的打到上游；
    * 第 2、3 条被本地拦成 queued，**从未到达上游**（``calls == 1``）；
    * 上游返回的 429 数为 0（预判把 429 消灭在源头，A6 原文）；
    * 位次单调递增且为正（A5：能算出就显示「前面约 N 个」，不许编造）。
    """
    await _seed_channel(
        db, name="gate-qps", model=MODEL_FLASH_250414, upstream=30, qps_limit=1
    )
    # v2.0.6 加固（不弱化任何断言）：第 1 条用 hold **占住槽位**，第 2、3 条必然被
    # 在途维度拦成 queued —— 不再赌「三次请求恰好落在同一个 1 秒 qps 窗口里」。
    # qps 窗口是墙钟 1 秒：负载高时第 1 条的 _collect 可能耗时 >1s，窗口翻滚后第 2 条
    # 被**合法**放行（qps_limit=1 的语义本就是「每秒 1 个」），queued 断言假失败。
    # 这与门禁 5 用 hold 钉住「阀路占槽、多一路排队」中间态是同一手法。
    hold = asyncio.Event()
    upstream = _MockUpstream(rate_limit_per_second=1, hold=hold)
    gateway = _make_gateway(
        session_factory, AdmissionGate(client=redis_client), upstream, queue_wait=0.2
    )

    first_task = asyncio.create_task(
        _collect(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))
    )
    assert await _wait_until(lambda: upstream.calls >= 1, timeout=5.0), (
        "第 1 条请求没有打到上游"
    )

    positions: list[int | None] = []
    for i in range(2):
        events = await _collect(
            gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES, request_id=f"q{i}")
        )
        queued = [e for e in events if e.kind is GatewayEventKind.QUEUED]
        assert queued, "第 2、3 条应当被本地拦成 queued，而不是发给上游"
        positions.append(queued[0].position)

    hold.set()
    first = await first_task
    assert _text_of(first) == "答"
    assert upstream.calls == 1

    # 上游**从未因超额而 429** —— 这才是本门禁真正的、与测试负载无关的不变量。
    #
    # 这里刻意**不**断言 ``calls == 1``（初版就是这么写的，满载时会假失败）：qps 窗口
    # 是墙钟 1 秒，而 ``queue_wait=0.2s``。全量套件跑十几分钟时，第 1 条请求的
    # ``_collect`` 可能耗时 >0.8s，等第 2 条在轮询里等待时，第 1 条的时间戳已经滑出
    # 1 秒窗口 —— 于是第 2 条被**合法**放行（``qps_limit=1`` 的语义本就是「每秒 1 个」，
    # 隔了一秒就该放行），``calls`` 变成 2。单独跑本文件时窗口不翻滚，``calls`` 才是 1。
    # 断言一个随负载变化的计数，等于把门禁建在抖动之上（P1-3 交接明写「flaky 门禁比
    # 没门禁更糟」）。``rate_limited_responses == 0`` 由 mock 按它自己的到达时刻算出，
    # 与测试跑多快无关：预判失效 → 请求挤在同一秒 → mock 如实 429 → 这条就红。
    assert upstream.calls >= 1, "第 1 条请求必须真的打到上游（正对照，证明 mock 被行使）"
    assert upstream.rate_limited_responses == 0, "预判失效，上游被超额请求打出了 429"

    # 位次必须是**可计算的非负整数**（A5：算得出就显示数字，算不出才是 None）。
    # 这里第一个排队者的位次是 0 —— 这是对的：拦它的是 qps 窗口（第 1 条刚用完这
    # 一秒的额度并已释放槽位），不是「前面排着一堆人」，所以「我前面 0 个请求」如实。
    # 断言 >= 1 是错的（初版就错在这）：那会把一个诚实的 0 判成不合理。真正的门禁是
    # 「位次算得出来」（非 None），以及它随排队加深而单调不减。
    assert all(p is not None and p >= 0 for p in positions), f"位次不可计算: {positions}"
    assert positions == sorted(positions), f"位次应随排队加深而递增: {positions}"


# ===========================================================================
# 门禁 3：base_url 指向 sleep 10s 的假服务 → 6s 切断、切下一通道、上游连接确实被关闭
# ===========================================================================


async def test_gate_3_first_byte_timeout_aborts_and_falls_back(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: aioredis.Redis,
    upstream_server: Any,
) -> None:
    """门禁 3：慢上游被首字超时切断、切到下一通道、且**上游连接确实被关闭**。

    用真实 HTTP：「连接确实被关闭」是 TCP 层事实，只有真实连接才能让**服务端**观测到
    对端断开。假上游在 ``slow`` 模式下睡 5s 才吐首字，客户端断开时 Starlette 会取消
    body 生成器，假上游据此计数（``state.disconnections``）—— 这就是 A2「超时必须
    真正 abort 上游连接」的服务端证据。MockTransport 证明不了它。

    超时取值说明：生产是 A2 的 6s，这里用 1.5s（远小于假上游的 5s 睡眠）以让门禁跑
    得快。**6s 这个数本身**由 ``test_ai_gateway_stream.py::
    test_the_three_timeouts_are_the_a2_numbers`` 钉住，两者合起来才是完整证明：
    那条证明「常量是 6s」，这条证明「首字超时的行为正确」。

    断言：
    * 慢通道在约 1.5s（而非 5s）被切断 —— 证明是首字超时生效，不是等它自己结束；
    * 自动切到健康的次通道，用户仍拿到回答（A2「立即切下一通道」）；
    * 假上游观测到至少 1 次客户端断开 —— 连接真的被关了，不是被我们晾着。
    """
    upstream_server.set_mode("slow", slow_seconds=5.0)
    upstream_server.reset_counters()

    # 慢通道 = 费曼优先的 4.7-Flash；健康通道 = 250414（mock，立刻成功）。
    await _seed_channel(
        db,
        name="gate-slow",
        model=MODEL_FLASH_47,
        upstream=1,
        base_url=upstream_server.base_url,
    )
    healthy = await _seed_channel(db, name="gate-healthy", model=MODEL_FLASH_250414, upstream=30)

    healthy_upstream = _MockUpstream(text="备用通道的回答")

    def _factory(channel: ModelChannel, _policy: TimeoutPolicy) -> Any:
        # 按通道分流：慢通道走真实 HTTP（用紧的首字超时），健康通道走 mock。
        if channel.id == healthy.id:
            return _UpstreamAdapter(healthy_upstream)
        from app.services.ai_gateway.stream import UpstreamClient

        return UpstreamClient(policy=TimeoutPolicy(connect=3.0, first_byte=1.5, total=6.0))

    gateway = AIGateway(
        loader=build_channel_loader(lambda: session_factory()),
        upstream_factory=_factory,
        gate=AdmissionGate(client=redis_client),
        concurrency_budget=64,
        queue_wait_seconds=0.5,
        queue_poll_seconds=0.05,
        max_retries=2,
        policy_factory=lambda mode: TimeoutPolicy(connect=3.0, first_byte=1.5, total=6.0),
    )

    started = time.monotonic()
    events = await _collect(gateway.stream(mode=RoutingMode.FEYNMAN, messages=_MESSAGES))
    elapsed = time.monotonic() - started

    # 切到了健康通道，用户拿到了回答。
    assert _text_of(events) == "备用通道的回答"
    assert healthy_upstream.calls == 1

    # 在约 1.5s 被切断，而不是傻等 5s（留足余量给真实 HTTP 的握手开销）。
    assert elapsed < 4.0, f"耗时 {elapsed:.1f}s，首字超时似乎没有切断慢上游"
    assert upstream_server.state.requests == 1

    # **上游连接确实被关闭**：给服务端一点时间把取消传播到 body 生成器。
    for _ in range(20):
        if upstream_server.state.disconnections > 0:
            break
        await asyncio.sleep(0.1)
    assert upstream_server.state.disconnections >= 1, (
        "上游没有观测到客户端断开 —— 连接被晾着没关（A2 要求真正 abort 上游连接）"
    )


# ===========================================================================
# 门禁 4：手动停 Redis → 降级接管、非 AI 部分仍可访问、不雪崩、有告警
# ===========================================================================


async def test_gate_4_redis_outage_degrades_without_cascading(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """门禁 4：Redis 停掉后，AI 降级接管、非 AI 仍可访问、不雪崩、且有告警。

    「手动停 Redis」用一个指向没人监听端口的客户端来等价模拟（连接立刻被拒），比真去
    停容器更快也更可复现 —— 而且它模拟的正是 Redis 宕机时应用看到的现象。

    四个分句各自的断言：

    * **降级接管** —— AI 仍能正常回答（走进程内保守计数），且并发上限减半（A12）。
    * **不雪崩** —— 降级期间**不逐请求重连 Redis**。这是实测发现的真缺陷：若每个
      请求都重连并付满连接超时，单 worker 下会串成「卡死」，Redis 一挂 AI 面板就从
      「排队」变成「完全不动」。断言用 ``probe_count`` 证明静默期生效。
    * **非 AI 部分仍可访问** —— 限流层在 Redis 不可用时 fail-open（既有
      ``RATE_LIMIT_FAIL_OPEN`` 行为），所以一个用限流保护的普通端点仍返回 200。
      这条用**真实的 FastAPI app + 真实路由**验证，不是只测网关自己。
    * **有告警** —— 降级触发一条告警，且同一轮故障只记一条（否则一次故障刷几百条
      日志，吃掉 J3 的 3GB 上限，也把 I18 的告警历史刷成同一条）。
    """
    await _seed_channel(db, name="gate-degraded", model=MODEL_FLASH_250414, upstream=30)

    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1)
    try:
        gate = AdmissionGate(client=dead, degraded_quiet_seconds=5.0)
        upstream = _MockUpstream(text="降级中也能答")
        gateway = _make_gateway(session_factory, gate, upstream)

        # --- 降级接管 ---
        events = await _collect(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))
        assert _text_of(events) == "降级中也能答"
        assert gateway.degraded is True

        # --- 不雪崩：静默期内不逐请求重连 ---
        probes_after_first = gate.probe_count
        for i in range(5):
            await _collect(
                gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES, request_id=f"d{i}")
            )
        assert gate.probe_count == probes_after_first, (
            "降级期间仍在逐请求试探 Redis，单 worker 下会串成卡死"
        )

        # --- 有告警，且只有一条 ---
        assert len(gateway.alerts) == 1, f"告警应当只记一条，实际 {len(gateway.alerts)} 条"
        assert "redis" in gateway.alerts[0].reason.lower()
        assert gateway.alerts[0].recovered is False

        # --- 非 AI 部分仍可访问（真实 app + 真实限流依赖）---
        from app.core.ratelimit import get_rate_limiter, reset_rate_limiter

        reset_rate_limiter()
        limiter = get_rate_limiter()

        app = FastAPI()
        router = APIRouter()

        @router.get("/ordinary-page")
        async def ordinary_page() -> dict[str, str]:
            """一个受限流保护的普通页面（模拟主站非 AI 路由）。"""
            await limiter.enforce("gate4_probe", _FakeRequest(), limit=10, window_seconds=60)
            return {"ok": "yes"}

        app.include_router(router)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/ordinary-page")

        assert response.status_code == 200, "Redis 挂了导致非 AI 页面不可访问（雪崩）"
        assert response.json() == {"ok": "yes"}
    finally:
        await dead.aclose()


class _FakeRequest:
    """给限流器用的最小 Request 替身（只需要 ``client.host`` 与 ``headers``）。"""

    def __init__(self) -> None:
        """建替身。"""
        self.headers: dict[str, str] = {}
        self.client = type("C", (), {"host": "127.0.0.1"})()
        self.url = type("U", (), {"path": "/ordinary-page"})()
        self.state = type("S", (), {})()


# ===========================================================================
# 门禁 5：并发压到各通道槽之和 + 1 → 多余请求进队列、主站其他页面不受影响
# ===========================================================================


async def test_gate_5_overflow_goes_to_queue_without_blocking_the_loop(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: aioredis.Redis,
) -> None:
    """门禁 5：并发压到「各通道槽之和 + 1」，多出来的进队列，且主站其他页面不受影响。

    槽数用 A5 的公式实算（``global_valve``），不是写死的数字 —— 门禁要考的是「阀 =
    各 enabled 通道槽位之和」这个动态性质本身。这里用一条 ``upstream_max_concurrency=4``
    的通道：``floor(4 × 0.8) = 3``，所以阀是 3，压 4 路并发。

    两个断言：

    * **多余请求进队列** —— 恰好 3 路打到上游，第 4 路拿到 queued 事件。用 ``hold``
      事件让前 3 路稳定占住槽（进程内 mock，确定性；真实 HTTP 会抖，见模块 docstring）。
    * **主站其他页面不受影响** —— 排队等待期间，事件循环仍能及时处理别的协程。
      这是单 worker（PROJECT_OVERVIEW §2）下最要命的一条：若排队实现成忙等或同步
      阻塞，一个人排队就会让整站卡住。断言方式是在排队进行时并发跑一个「模拟其他
      页面」的协程，要求它在远小于排队预算的时间内完成。
    """
    channel = await _seed_channel(
        db, name="gate-valve", model=MODEL_FLASH_250414, upstream=4
    )
    valve = global_valve([channel])
    assert valve == 3, f"A5 公式应给出 floor(4×0.8)=3，实际 {valve}"

    hold = asyncio.Event()
    upstream = _MockUpstream(hold=hold, text="占位中")
    queue_wait = 2.0
    gateway = _make_gateway(
        session_factory,
        AdmissionGate(client=redis_client),
        upstream,
        queue_wait=queue_wait,
        queue_poll=0.05,
    )

    async def one_request(index: int) -> list[Any]:
        return await _collect(
            gateway.stream(
                mode=RoutingMode.CHAT, messages=_MESSAGES, request_id=f"g5-{index}"
            )
        )

    # 压 阀+1 路并发。
    tasks = [asyncio.create_task(one_request(i)) for i in range(valve + 1)]

    # 确定性地等到「阀 路占住槽、第 阀+1 路在排队」这个中间态。用轮询而不是固定
    # sleep：见 _wait_until 的 docstring（固定 sleep 会因机器负载与用例顺序而假失败）。
    # v2.0.6 加固：按**实际到达数**等（calls >= valve），不再按任务数等——冷启动/
    # 高负载下个别任务的首次 DB/Redis 往返可能超过 5s，按任务数等会在它到达前就断言，
    # 得到 queued==0 的假失败。阀路占住槽后第 valve+1 路必然在队列里轮询（QUEUED
    # 事件在放行后才发出），所以等到 calls==valve 时中间态一定已成立。
    reached = await _wait_until(lambda: upstream.calls >= valve, timeout=20.0)
    assert reached, f"20s 内没有 {valve} 路打到上游（可能槽位数算错了）"

    # --- 关键断言都在放行**之前**做：此刻阀值正把并发压在 valve ---
    # 恰好「阀」路打到上游（不是 valve+1）：第 valve+1 路被 A5 的全局阀挡在本地。
    assert upstream.calls == valve, f"全局阀没生效，应有 {valve} 路在上游，实际 {upstream.calls}"
    # 上游观测到的最大并发也恰好是阀值 —— 比 calls 更强的证据：任一时刻在途不超过阀。
    assert upstream.peak_concurrency == valve, (
        f"上游并发峰值 {upstream.peak_concurrency} ≠ 阀值 {valve}"
        "（A5：在途数必须 ≤ 各通道能力之和）"
    )

    # --- 主站其他页面不受影响：排队期间事件循环仍能及时干别的活 ---
    loop_responsive_at = time.monotonic()
    other_page_done = False

    async def simulate_other_page() -> None:
        """模拟主站另一个页面的请求：几十次让出控制权的小工作。"""
        nonlocal other_page_done
        for _ in range(50):
            await asyncio.sleep(0)
        other_page_done = True

    await asyncio.wait_for(simulate_other_page(), timeout=queue_wait / 2)
    other_page_latency = time.monotonic() - loop_responsive_at

    assert other_page_done is True
    assert other_page_latency < queue_wait / 2, (
        f"排队期间事件循环被阻塞了 {other_page_latency:.2f}s，主站其他页面会一起卡住"
    )

    # 放行占住槽的请求，收尾。此刻前 valve 路完成、释放槽，第 valve+1 路才排到并
    # 打到上游 —— 所以放行后 calls 会变成 valve+1，这是**预期**的：门禁要证的是
    # 「任一时刻在途 ≤ 阀」，不是「总共只有阀个请求」。放行前的断言已经证明了前者。
    hold.set()
    results = await asyncio.gather(*tasks)

    queued = [r for r in results if any(e.kind is GatewayEventKind.QUEUED for e in r)]
    answered = [r for r in results if _text_of(r) == "占位中"]

    # 多出来的那一路进过队列（拿到过 QUEUED 事件），但最终仍被服务（A5：排队不是拒答）。
    assert len(queued) == 1, f"多出来的那一路应当进队列，实际 {len(queued)} 条"
    assert len(answered) == valve + 1, "所有请求最终都应被服务，排队不等于拒答"


# ===========================================================================
# 门禁 6：流式中途断连 → 前端静默重试一次、用户无感、用户输入不丢
# ===========================================================================


async def test_gate_6_mid_stream_disconnect_is_not_resumed_by_the_gateway(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: aioredis.Redis,
) -> None:
    """门禁 6 的**后端半**：中途断连不得续传，而是如实报「回答中断」。

    A9 的分工是：网关**禁止续传**（续传会让用户看到重复内容，因为上游会从头再生成
    一遍），改为**前端静默重试一次**（那时内容尚未展示，用户无感）。所以后端这一半
    要证明的是「不续传 + 如实报错 + 保留已吐内容」。

    门禁 6 的**前端半**（静默重试恰好一次、用户无感、输入不丢）在
    ``frontend/src/__tests__/ai-store.spec.ts`` 里，由 ``scripts/_validate_p1_3.py``
    一并运行并汇报 —— 两半合起来才是完整的门禁 6。这里不假装用 Python 测前端。

    断言：
    * 只打上游 1 次（没有偷偷重发）；
    * 已吐出的「前半」保留在事件流里（前端要显示它，A9 不要求丢弃已展示内容）；
    * 流里有一帧人话的 error（K4），且不含 traceback / 状态码原文。
    """
    await _seed_channel(db, name="gate-break", model=MODEL_FLASH_250414, upstream=30)
    upstream = _MockUpstream(behavior="break", text="前半")
    gateway = _make_gateway(session_factory, AdmissionGate(client=redis_client), upstream)

    events = await _collect(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert upstream.calls == 1, "已吐内容后仍重发 = 续传，A9 明令禁止"
    assert "前半" in _text_of(events), "已吐出的内容被丢掉了"

    errors = [e for e in events if e.kind is GatewayEventKind.ERROR]
    assert errors, "中途断连必须如实报错，不能静默截断"
    message = errors[0].text
    assert "Traceback" not in message
    assert "500" not in message
    assert message, "错误消息不能为空（K4 要求人话提示）"


# ===========================================================================
# 门禁 7：1 并发通道连发 3 条 → 第 2、3 条入队、上游 0 个 429、queued 不计失败率
# ===========================================================================


async def test_gate_7_single_concurrency_channel_never_429s_upstream(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: aioredis.Redis,
) -> None:
    """门禁 7：``upstream_max_concurrency=1`` 的通道连发 3 条，上游侧 0 个 429。

    这是 A6 的招牌场景：「对 1 并发的通道，『在途数 >= 1』即为拒绝条件 —— 第 2 个
    请求根本不发给上游，从根源消灭 429」。GLM-4.7-Flash 就是 1 并发（A4），费曼与
    命题都优先用它（A11），所以这条门禁直接对应生产里最常见的通道。

    mock 上游被设成 ``max_concurrency=1``：**只要真的有第 2 个请求并发到达，它就会
    如实返回 429**。于是「0 个 429」是可证伪的 —— 它成立当且仅当网关的原子预判真的
    把第 2、3 条拦在了本地。同时 ``peak_concurrency`` 记录上游观测到的最大并发，
    断言它恒为 1，这是「根本没发给上游」的直接证据（比「没 429」更强）。

    四个断言对应门禁的四个分句：

    * 第 2、3 条**直接入队**（拿到 queued 事件）；
    * 上游侧 **0 个 429**，且上游只被打了 1 次、观测到的最大并发为 1；
    * queued **未计入失败率**（``breaker.failure_count == 0``，A7）；
    * **未触发熔断**（状态仍为 Closed，A7）。
    """
    channel = await _seed_channel(
        db, name="gate-solo", model=MODEL_FLASH_47, upstream=1
    )
    hold = asyncio.Event()
    upstream = _MockUpstream(hold=hold, max_concurrency=1, text="慢慢答")
    # queue_wait 必须**远大于**下面轮询到达中间态所需的时间：排队的那两路若在断言之前
    # 就因为等不到槽而放弃，本门禁就观察不到「入队」这个状态了。初版给 0.6s，配合
    # 固定 sleep(0.3)，在本门禁排到测试序列靠后位置时（前面每个用例都要建库、查库）
    # 第 1 路连上游都还没打到就超时了，得到 calls==0 这种与实现无关的假失败。
    gateway = _make_gateway(
        session_factory,
        AdmissionGate(client=redis_client),
        upstream,
        queue_wait=10.0,
        queue_poll=0.05,
    )

    async def one_request(index: int) -> list[Any]:
        return await _collect(
            gateway.stream(
                mode=RoutingMode.FEYNMAN, messages=_MESSAGES, request_id=f"g7-{index}"
            )
        )

    tasks = [asyncio.create_task(one_request(i)) for i in range(3)]

    # 确定性地等到**中间态真的成立**：恰有 1 条打到上游并占住唯一的槽，另 2 条已进入
    # 队列。两个条件都要等 —— 只等 calls>=1 是不够的：若此刻另两条还没跑到闸口，下面
    # 就 hold.set()，第 1 条完成并释放槽，那两条会各自顺序拿到槽、**永不排队**，于是
    # len(queued)==2 假失败。用闸口自己的 queue_position 观测队列，是这里唯一不靠赌
    # 时长的判据。
    gate = gateway.gate

    async def _middle_state_reached() -> bool:
        if upstream.calls < 1:
            return False
        # 按**数量**统计排队者，不能假定是 g7-1/g7-2：单槽下三条请求谁抢到槽是竞态
        # 决定的。初版硬编码检查 g7-1、g7-2，一旦是它俩之一抢到了槽，queue_position
        # 对「正在跑」的那条返回 None，谓词永不成立，门禁会在 hold.set() 之前失败，
        # 把两条停在 hold 上的生成器遗弃 —— 于是 teardown 里冒出 aclose() 级联错误。
        queued_count = 0
        for i in range(3):
            if await gate.queue_position(channel, request_id=f"g7-{i}") is not None:
                queued_count += 1
        return queued_count == 2

    reached = await _wait_until_async(_middle_state_reached, timeout=10.0)
    try:
        assert reached, (
            f"10s 内没到达「1 路在上游 + 2 路在队列」的中间态"
            f"（calls={upstream.calls}），环境或装配有问题"
        )

        # 抢到槽的那条仍在跑（被 hold 占住），另两条在排队 —— 上游只被打了 1 次。
        assert upstream.calls == 1, f"1 并发通道却打了上游 {upstream.calls} 次"
        assert upstream.peak_concurrency == 1, "上游观测到并发 > 1，说明本地预判没拦住"
    finally:
        # 无论断言成败都要放行：否则停在 hold 上的生成器会被遗弃，teardown 里报
        # 「aclose(): asynchronous generator is already running」，把真正的失败原因
        # 淹没在一堆级联错误里。
        hold.set()

    results = await asyncio.gather(*tasks)

    queued = [r for r in results if any(e.kind is GatewayEventKind.QUEUED for e in r)]
    assert len(queued) == 2, f"第 2、3 条应当直接入队，实际 {len(queued)} 条"

    # 上游侧 0 个 429（可证伪：mock 在真被并发打到时会如实 429）。
    assert upstream.rate_limited_responses == 0, "上游返回了 429，本地预判失效"
    assert upstream.peak_concurrency == 1

    # queued 未计入失败率、未触发熔断（A7）。
    breaker = gateway.breaker_for(channel.id)
    assert breaker is not None
    assert breaker.failure_count == 0, "本地排队被计入了失败率（违反 A7）"
    assert breaker.state is BreakerState.CLOSED, "本地排队触发了熔断（违反 A7）"


# ===========================================================================
# 补充：门禁之间的交叉不变量
# ===========================================================================


async def test_gate_crosscheck_seeded_channels_are_never_selected(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: aioredis.Redis,
) -> None:
    """A4 的种子通道（Key 为空串）永远不会被选中，也不会拖累其它通道。

    这条不是七条门禁之一，而是它们的**共同前提**：本文件每个门禁都往同一张
    ``model_channels`` 表里插通道，而迁移 0010 种下的两行 Key 是空的。若 loader 不
    跳过它们，每个门禁都会多出两条必然失败的候选，把熔断计数搞乱、让结果不可解释。

    P1-1 交接文档第 4 节专门警告过这件事：空 Key 请求必失败 → 计入 fail_count →
    连续 3 次熔断 → **网关把自己关掉**。所以这里显式钉住。
    """
    await _seed_channel(db, name="gate-real", model=MODEL_FLASH_250414, upstream=30)
    upstream = _MockUpstream(text="正常回答")
    gateway = _make_gateway(
        session_factory, AdmissionGate(client=redis_client), upstream
    )

    loader = build_channel_loader(lambda: session_factory())
    snapshots: list[ChannelSnapshot] = list(await loader())
    names = {s.channel.name for s in snapshots}

    assert "GLM-4.7-Flash" not in names, "空 Key 的种子通道被装载了"
    assert "GLM-4-Flash-250414" not in names, "空 Key 的种子通道被装载了"
    assert "gate-real" in names

    # 且真的能正常服务（种子通道没有把候选列表污染成空）。
    events = await _collect(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))
    assert _text_of(events) == "正常回答"


async def test_gate_crosscheck_settings_reach_the_assembled_gateway(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: aioredis.Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """门禁跑的是**装配后**的网关：A13 的阈值确实从环境变量传到了行为上。

    七条门禁都用 ``_make_gateway`` 手工装配（为了缩小排队等待、让门禁跑得快），这有
    一个风险：手工装配可能绕过 ``wiring.build_gateway``，于是「配置有没有接上」这件
    事在门禁里根本没被覆盖。这条用**真实的 build_gateway** 走一遍，断言环境变量的
    值真的改变了行为（``AI_MAX_RETRIES=0`` → 上游只被打 1 次，不重试）。
    """
    from app.core.config import reset_settings_cache
    from app.services.ai_gateway.wiring import build_gateway

    await _seed_channel(db, name="gate-wired", model=MODEL_FLASH_250414, upstream=30)

    monkeypatch.setenv("AI_MAX_RETRIES", "0")
    reset_settings_cache()
    try:
        upstream = _MockUpstream(behavior="500")
        gateway = build_gateway(
            session_factory=lambda: session_factory(),
            gate_client=redis_client,
            upstream_factory=lambda channel, policy: _UpstreamAdapter(upstream),
        )
        events = await _collect(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

        assert upstream.calls == 1, "AI_MAX_RETRIES=0 没有生效，配置没接到网关上"
        assert any(e.kind is GatewayEventKind.ERROR for e in events)
    finally:
        reset_settings_cache()


def test_gate_settings_are_the_a_group_numbers() -> None:
    """门禁用的生产默认值就是 A 组条款的数字（防止「门禁测的是缩小版、生产是另一套」）。

    上面几条门禁为了跑得快，注入了缩小版的超时与排队预算。这条钉住**生产默认值**
    本身没被顺手改小：A2 的 5/6/60/90、A3 的 3 次与 60s、A9 的 2 次、A5 的预算。
    没有它，「门禁全绿」可能只证明了缩小版能跑，而生产配置早被人改坏了。
    """
    cfg = Settings(_env_file=None)  # type: ignore[call-arg]

    assert (cfg.ai_connect_timeout_seconds, cfg.ai_first_byte_timeout_seconds) == (5.0, 6.0)
    assert cfg.ai_total_timeout_seconds == 60.0
    assert cfg.ai_feynman_timeout_seconds == 90.0
    assert cfg.ai_breaker_failure_threshold == 3
    assert cfg.ai_breaker_cooldown_seconds == 60.0
    assert cfg.ai_max_retries == 2
    assert cfg.ai_breaker_failure_rate == 0.5
    assert cfg.ai_breaker_min_rate_samples == 10
