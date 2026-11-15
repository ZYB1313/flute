"""A13 的装配层：证明 config 的阈值**真的**接到了网关上，而不只是字段存在。

为什么这一层非有不可
------------------
``tests/test_ai_gateway_settings.py`` 证明了「环境变量能改 Settings 的字段」，
``tests/test_ai_gateway_orchestration.py`` 证明了「给定阈值时网关行为正确」。但
**没有任何一条**证明这两者接在一起 —— 即「改环境变量 → 网关行为真的变」。

这正是本项目反复踩过的坑（P1-2 交接文档第 3 节记过「测试全绿 ≠ 功能可用」：
路由从未挂载、Celery 任务从未注册，都逃过了几百项测试）。装配层测试就是为此存在：
它把 Settings → AIGateway 这一段接线本身当成被测对象。

每条断言的形状都是「改一个环境变量，看网关的某个可观测行为随之改变」：

* ``AI_MAX_RETRIES=1`` → 一次故障里上游被打的次数从 3 变成 2。
* ``AI_BREAKER_FAILURE_THRESHOLD=5`` → 要失败 5 次而不是 3 次才熔断。
* ``AI_GATEWAY_CONCURRENCY_BUDGET`` → 全局阀随之改变。
* ``AI_TOTAL_TIMEOUT_SECONDS`` → 传给上游客户端的 policy 随之改变。

为什么需要真实迁移库
------------------
loader 查的是 ``model_channels`` 表，且要验证「跳过 ``key_encrypted`` 为空的行」
—— 而 A4 的种子数据（迁移 0010）**正是**空 Key。所以必须跑在 alembic 建出来的库
上：``create_all`` 库不会执行迁移里的 INSERT，种子行根本不存在，这条最关键的
断言就无从验证。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
import redis.asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import get_settings, reset_settings_cache
from app.core.security import derive_fernet_key, encrypt_secret
from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.breaker import BreakerState
from app.services.ai_gateway.gateway import GatewayEventKind
from app.services.ai_gateway.routing import (
    MODEL_FLASH_47,
    MODEL_FLASH_250414,
    NoChannelAvailable,
    RoutingMode,
)
from app.services.ai_gateway.stream import TimeoutPolicy
from app.services.ai_gateway.wiring import (
    build_channel_loader,
    build_gateway,
    build_upstream_factory,
)
from tests._migrated_db import (
    build_migrated_url,
    create_database,
    drop_database,
    migrate_blocking,
)

_PREFIX = "kbsite_p13_wire"

_MESSAGES = [{"role": "user", "content": "hi"}]


# ---------------------------------------------------------------------------
# 真实迁移库（含 A4 的种子两行）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def migrated_url() -> AsyncIterator[str]:
    """建一个 scratch 库、跑 ``alembic upgrade head``、结束后删掉。

    Yields:
        AsyncIterator[str]: 迁移后库的 async URL。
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
        AsyncIterator[AsyncEngine]: 每个测试结束后 dispose。
    """
    eng = create_async_engine(migrated_url, poolclass=NullPool)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
async def db(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """一个会话，测试后清掉本文件写入的行。

    必须 DELETE 而不能只 rollback：下面的用例会 commit（要让 loader 的独立查询
    看得见）。

    Yields:
        AsyncIterator[AsyncSession]: 会话。
    """
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
        await session.rollback()
        async with factory() as cleanup:
            # 只删本文件造的（名字带 wire- 前缀），A4 的种子两行留着 —— 它们是
            # 迁移的一部分，删了会影响同库上的其它断言。
            rows = (
                await cleanup.execute(select(ModelChannel).where(ModelChannel.name.like("wire-%")))
            ).scalars().all()
            for row in rows:
                await cleanup.delete(row)
            await cleanup.commit()


@pytest.fixture
async def gate_redis() -> AsyncIterator[aioredis.Redis]:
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


async def _seed_configured_channel(
    db: AsyncSession,
    *,
    name: str,
    model: str,
    upstream: int,
    plaintext_key: str = "sk-real-secret",
) -> ModelChannel:
    """插入一条**已配好 Key** 的通道（Key 用项目自己的 Fernet 加密后入库）。

    Args:
        db: 会话。
        name: 通道名。
        model: 模型标识。
        upstream: 上游并发。
        plaintext_key: 明文 Key。

    Returns:
        ModelChannel: 已 commit 的通道行。
    """
    key = derive_fernet_key(get_settings().secret_key)
    channel = ModelChannel(
        name=name,
        provider="zhipu",
        model=model,
        base_url="https://upstream.test/v1",
        key_encrypted=encrypt_secret(plaintext_key, key),
        upstream_max_concurrency=upstream,
        upstream_max_rpm=1800,
        upstream_max_tpm=500_000,
        weight=10,
        enabled=True,
        health_score=100,
    )
    db.add(channel)
    await db.commit()
    await db.refresh(channel)
    return channel


def _env(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    """设环境变量并让 Settings 缓存失效。

    ``get_settings()`` 带 ``lru_cache``，改完环境不清缓存的话，装配读到的是上一个
    测试留下的 Settings —— 那会让「改环境变量」这件事看起来无效。

    Args:
        monkeypatch: pytest 夹具。
        **values: 环境变量键值。
    """
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    reset_settings_cache()


class _RecordingUpstream:
    """记录被调用了几次的假上游客户端。

    Attributes:
        calls: 被 ``stream()`` 调用的次数。
    """

    def __init__(self, *, fail: bool = False) -> None:
        """建记录器。

        Args:
            fail: True 表示每次调用都失败（5xx）。
        """
        self.calls = 0
        self._fail = fail

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        """假装流式返回。

        Args:
            *args: 位置参数（忽略）。
            **kwargs: 关键字参数（忽略）。

        Yields:
            AsyncIterator[Any]: 一个 delta 加一个 done。

        Raises:
            UpstreamHTTPError: ``fail`` 为真时。
        """
        self.calls += 1
        if self._fail:
            from app.services.ai_gateway.stream import UpstreamHTTPError

            raise UpstreamHTTPError("上游服务异常", retryable=True, status_code=503)
        yield _delta("好")
        yield _done()


def _delta(text: str) -> Any:
    """造一个 DELTA 事件。

    Args:
        text: 文本。

    Returns:
        Any: StreamEvent。
    """
    from app.services.ai_gateway.stream import EventKind, StreamEvent

    return StreamEvent(kind=EventKind.DELTA, text=text)


def _done() -> Any:
    """造一个 DONE 事件。

    Returns:
        Any: StreamEvent。
    """
    from app.services.ai_gateway.stream import EventKind, StreamEvent

    return StreamEvent(kind=EventKind.DONE)


async def _drain(stream: AsyncIterator[Any]) -> list[Any]:
    """把一个事件流跑完并收集结果。

    多个用例只需要「推进这次请求」而不关心事件内容，但直接写
    ``[e async for e in stream]`` 当语句会被 ruff 的 B018 判为无效表达式，所以统一
    走这个助手。

    Args:
        stream: 网关事件流。

    Returns:
        list[Any]: 全部事件。
    """
    return [event async for event in stream]


# ---------------------------------------------------------------------------
# A13：阈值真的接到了网关上
# ---------------------------------------------------------------------------


async def test_ai_max_retries_env_changes_the_actual_retry_budget(
    db: AsyncSession, gate_redis: aioredis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``AI_MAX_RETRIES`` 改变网关**实际的**重试次数（A13 的字面要求）。

    默认 2 → 总尝试 3 次；设成 1 → 总尝试 2 次。断言的是上游被打的次数，那是
    用户与上游都能观测到的真实后果，而不是「网关对象上有个字段叫 max_retries」。
    """
    channels = [
        await _seed_configured_channel(
            db, name=f"wire-bad{i}", model=MODEL_FLASH_250414, upstream=30
        )
        for i in range(4)
    ]
    _env(monkeypatch, AI_MAX_RETRIES="1")

    upstream = _RecordingUpstream(fail=True)
    gateway = build_gateway(
        session_factory=lambda: db,
        gate_client=gate_redis,
        upstream_factory=lambda channel, policy: upstream,
    )

    events = [e async for e in gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES)]

    assert upstream.calls == 2
    assert any(e.kind is GatewayEventKind.ERROR for e in events)
    assert len(channels) == 4


async def test_ai_breaker_threshold_env_changes_when_the_breaker_opens(
    db: AsyncSession, gate_redis: aioredis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``AI_BREAKER_FAILURE_THRESHOLD`` 改变**实际的**熔断触发点（A3 + A13）。

    设成 5：失败 3 次不熔断（默认的 3 会熔），失败 5 次才熔断。
    """
    channel = await _seed_configured_channel(
        db, name="wire-flaky", model=MODEL_FLASH_250414, upstream=30
    )
    _env(monkeypatch, AI_BREAKER_FAILURE_THRESHOLD="5")

    upstream = _RecordingUpstream(fail=True)
    gateway = build_gateway(
        session_factory=lambda: db,
        gate_client=gate_redis,
        upstream_factory=lambda ch, policy: upstream,
    )

    for _ in range(3):
        await _drain(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    breaker = gateway.breaker_for(channel.id)
    assert breaker is not None
    assert breaker.state is BreakerState.CLOSED, "阈值设成 5 却在 3 次就熔断了"

    for _ in range(2):
        await _drain(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert breaker.state is BreakerState.OPEN


async def test_concurrency_budget_env_changes_the_global_valve(
    db: AsyncSession, gate_redis: aioredis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``AI_GATEWAY_CONCURRENCY_BUDGET`` 改变算出的全局阀（A5 + A13）。

    A5 的全局阀是「各 enabled 通道槽位之和」，而槽位 = min(上游 × 0.8, 按预算
    分配的额度)。预算压到很小时，额度这一半会成为瓶颈，全局阀随之变小。
    """
    await _seed_configured_channel(db, name="wire-big", model=MODEL_FLASH_250414, upstream=30)
    _env(monkeypatch, AI_GATEWAY_CONCURRENCY_BUDGET="64")

    roomy = build_gateway(
        session_factory=lambda: db,
        gate_client=gate_redis,
        upstream_factory=lambda ch, p: _RecordingUpstream(),
    )
    valve_roomy = await roomy.global_valve()
    assert valve_roomy == 24, "预算 64 时 30 并发通道应得 floor(30×0.8)=24 个槽"

    _env(monkeypatch, AI_GATEWAY_CONCURRENCY_BUDGET="10")
    tight = build_gateway(
        session_factory=lambda: db,
        gate_client=gate_redis,
        upstream_factory=lambda ch, p: _RecordingUpstream(),
    )
    valve_tight = await tight.global_valve()

    assert valve_tight == 10, "预算 10 时额度成为瓶颈，槽位应为 10 而不是 24"


async def test_total_timeout_env_reaches_the_upstream_policy(
    db: AsyncSession, gate_redis: aioredis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``AI_TOTAL_TIMEOUT_SECONDS`` / ``AI_FEYNMAN_TIMEOUT_SECONDS`` 传到上游客户端（A2 + A13）。

    断言的是 upstream_factory **收到**的 policy 对象 —— 那是超时唯一能生效的路径。
    若接线断了，工厂会拿到模块默认值，运营改环境变量毫无作用。
    """
    await _seed_configured_channel(db, name="wire-ok", model=MODEL_FLASH_250414, upstream=30)
    _env(monkeypatch, AI_TOTAL_TIMEOUT_SECONDS="45", AI_CONNECT_TIMEOUT_SECONDS="2")

    seen: list[TimeoutPolicy] = []

    def _factory(channel: ModelChannel, policy: TimeoutPolicy) -> Any:
        seen.append(policy)
        return _RecordingUpstream()

    gateway = build_gateway(
        session_factory=lambda: db, gate_client=gate_redis, upstream_factory=_factory
    )
    await _drain(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert seen
    assert seen[0].total == 45.0
    assert seen[0].connect == 2.0


async def test_feynman_mode_gets_the_wider_timeout(
    db: AsyncSession, gate_redis: aioredis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """费曼模式拿到放宽后的总超时（A2「费曼长文可到 90s」）。

    与上一条配对：只测「环境变量能传进去」不够，还得证明**按模式**选对了策略，
    否则费曼会用 60s 而被无谓切断。
    """
    await _seed_configured_channel(db, name="wire-f47", model=MODEL_FLASH_47, upstream=1)
    _env(monkeypatch, AI_TOTAL_TIMEOUT_SECONDS="45", AI_FEYNMAN_TIMEOUT_SECONDS="100")

    seen: list[TimeoutPolicy] = []

    def _factory(channel: ModelChannel, policy: TimeoutPolicy) -> Any:
        seen.append(policy)
        return _RecordingUpstream()

    gateway = build_gateway(
        session_factory=lambda: db, gate_client=gate_redis, upstream_factory=_factory
    )
    await _drain(gateway.stream(mode=RoutingMode.FEYNMAN, messages=_MESSAGES))

    assert seen
    assert seen[0].total == 100.0


# ---------------------------------------------------------------------------
# loader：查库 + Fernet 解密 + 跳过未配置的通道
# ---------------------------------------------------------------------------


async def test_loader_decrypts_the_key_with_the_project_fernet_mechanism(
    db: AsyncSession,
) -> None:
    """loader 用项目自己的 Fernet 机制解出明文 Key（C7）。

    加密走 :func:`app.core.security.encrypt_secret` + ``derive_fernet_key``，与
    afdian / TOTP 同一套。若 loader 用别的密钥或忘了 ``removeprefix``，解出来会是
    密文或抛 InvalidToken —— 前者会把密文当 Bearer 发给上游（401，且排查起来像
    「Key 填错了」），后者会让通道静默消失。
    """
    await _seed_configured_channel(
        db, name="wire-keyed", model=MODEL_FLASH_250414, upstream=30, plaintext_key="sk-abc123"
    )

    loader = build_channel_loader(session_factory=lambda: db)
    snapshots = await loader()

    matching = [s for s in snapshots if s.channel.name == "wire-keyed"]
    assert len(matching) == 1
    assert matching[0].api_key == "sk-abc123"


async def test_loader_skips_channels_whose_key_is_empty(db: AsyncSession) -> None:
    """loader 跳过 ``key_encrypted`` 为空的通道（P1-1 交接文档第 4 节的警告）。

    这是**本条测试非跑在迁移库上不可**的理由：A4 的种子两行 Key 就是空串，它们
    真实存在于库里。不跳过的话，空 Key 请求必失败 → 计入 fail_count → 连续 3 次
    熔断 → 网关把自己两条通道全关掉。
    """
    loader = build_channel_loader(session_factory=lambda: db)
    snapshots = await loader()

    seed_names = {"GLM-4.7-Flash", "GLM-4-Flash-250414"}
    loaded_names = {s.channel.name for s in snapshots}
    assert seed_names.isdisjoint(loaded_names), "空 Key 的种子通道不该被装载"


async def test_loader_skips_channels_that_fail_to_decrypt(db: AsyncSession) -> None:
    """解密失败的通道被跳过并记日志，而不是让整次装载抛异常。

    真实场景：``SECRET_KEY`` 轮换过而通道 Key 没重新加密（``derive_fernet_key``
    是确定性的，所以换 SECRET_KEY 就等于所有密文失效）。此时正确行为是「这条通道
    不可用」，而不是「所有通道都不可用」—— 后者会让 AI 整体瘫痪，而根因只是
    一行数据坏了。
    """
    good = await _seed_configured_channel(
        db, name="wire-good", model=MODEL_FLASH_250414, upstream=30
    )
    bad = ModelChannel(
        name="wire-corrupt",
        provider="zhipu",
        model=MODEL_FLASH_47,
        base_url="https://upstream.test/v1",
        key_encrypted="not-a-valid-fernet-token",
        upstream_max_concurrency=1,
        weight=10,
        enabled=True,
        health_score=100,
    )
    db.add(bad)
    await db.commit()

    loader = build_channel_loader(session_factory=lambda: db)
    snapshots = await loader()

    names = {s.channel.name for s in snapshots}
    assert "wire-good" in names
    assert "wire-corrupt" not in names
    assert good.name == "wire-good"


async def test_loader_skips_disabled_channels(db: AsyncSession) -> None:
    """停用的通道不被装载（I16 的启停开关必须在装载层就生效）。

    路由层也过滤 ``enabled``，但装载层就该滤掉：disabled 的通道连 Key 都不必解密，
    少一次 Fernet 运算，也少一个「停用了却仍在被考虑」的疑点。
    """
    await _seed_configured_channel(db, name="wire-on", model=MODEL_FLASH_250414, upstream=30)
    off = await _seed_configured_channel(db, name="wire-off", model=MODEL_FLASH_47, upstream=1)
    off.enabled = False
    await db.commit()

    loader = build_channel_loader(session_factory=lambda: db)
    names = {s.channel.name for s in await loader()}

    assert "wire-on" in names
    assert "wire-off" not in names


async def test_gateway_refuses_when_only_the_unconfigured_seeds_exist(
    db: AsyncSession, gate_redis: aioredis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库里只有 A4 种子（全都没配 Key）时 → 拒答（A11 的最后一档）。

    这是运营部署完、还没在 I16 填 Key 时的真实状态。正确行为是明确拒答，而不是
    拿空 Key 去撞上游然后把自己的通道全熔断。
    """
    _env(monkeypatch)
    upstream = _RecordingUpstream()
    gateway = build_gateway(
        session_factory=lambda: db,
        gate_client=gate_redis,
        upstream_factory=lambda ch, policy: upstream,
    )

    with pytest.raises(NoChannelAvailable):
        await _drain(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert upstream.calls == 0


# ---------------------------------------------------------------------------
# 装配的完整性（防「零件都在但没接上」）
# ---------------------------------------------------------------------------


async def test_build_gateway_produces_a_working_gateway(
    db: AsyncSession, gate_redis: aioredis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``build_gateway`` 出来的网关能端到端跑通一次请求。

    这条是装配层的「冒烟测试」：上面各条都是拆开来验某一个阈值，这条验整体。
    零件全对但组装错（例如 gate 没传给网关、loader 没接上）会在这里暴露。
    """
    await _seed_configured_channel(db, name="wire-ok", model=MODEL_FLASH_250414, upstream=30)
    _env(monkeypatch)

    gateway = build_gateway(
        session_factory=lambda: db,
        gate_client=gate_redis,
        upstream_factory=lambda ch, policy: _RecordingUpstream(),
    )

    events = [e async for e in gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES)]

    text = "".join(e.text for e in events if e.kind is GatewayEventKind.DELTA)
    assert text == "好"
    assert any(e.kind is GatewayEventKind.DONE for e in events)


def test_build_upstream_factory_passes_the_policy_through() -> None:
    """生产用的 upstream_factory 把超时策略透传给 ``UpstreamClient``。

    不注入假工厂时走的就是这个。它必须把 policy 透传下去 —— 否则 A2 的三层超时
    （尤其是费曼的 90s）在生产里根本不会生效，而其它测试因为注入了假工厂，全都
    看不出来这条线断没断。

    「地址在请求时取自通道、因此一个客户端能服务多条通道」这个行为由
    ``test_ai_gateway_stream.py`` 用 MockTransport 捕获真实 URL 钉住 —— 那里能注入
    transport，本模块的生产工厂不接受注入，所以在这里测不到、也不该假装测到。
    """
    factory = build_upstream_factory()
    policy = TimeoutPolicy(connect=3.0, first_byte=7.0, total=66.0)

    client = factory(_dummy_channel(), policy)

    assert client.policy is policy
    # 每个通道拿到的客户端都带自己的策略（费曼与问答的总超时不同）。
    feynman_policy = TimeoutPolicy(connect=3.0, first_byte=7.0, total=90.0)
    assert factory(_dummy_channel(), feynman_policy).policy is feynman_policy


def _dummy_channel(*, base_url: str = "https://dummy.test/v1") -> ModelChannel:
    """造一个占位通道，供只需要「有个通道」的断言用。

    Args:
        base_url: 上游根地址。

    Returns:
        ModelChannel: 瞬态实例。
    """
    channel = ModelChannel(
        name="dummy",
        model="m",
        base_url=base_url,
        key_encrypted="k",
        upstream_max_concurrency=30,
    )
    channel.id = uuid.uuid4()
    return channel


async def test_metrics_sink_defaults_to_the_usage_ledger_hook(
    db: AsyncSession, gate_redis: aioredis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """装配出的网关带一个埋点钩子，且它收的是 :class:`RequestRecord`（C7 落库）。

    这里注入一个自定义 sink 只是为了**观察调用**，形状必须与生产实现
    :class:`RedisUsageSink.__call__` 一致（收单个 ``RequestRecord``）—— 否则就是在
    复现 P1-3 那个 bug：自定义 sink 用 ``(channel, tokens)`` 恰好匹配错误契约，把
    生产不匹配掩盖了。真正验证 ``RedisUsageSink`` 本身的是
    ``test_production_usage_sink_records_tokens_without_crashing``。

    断言「钩子被调用且收到完整记录」，防的是「网关压根没接埋点」——那样 token 统计
    永远是 0，而 I16 的用量表与 J9 的 429 率告警都基于它。
    """
    from app.services.ai_gateway.metrics import RequestOutcome, RequestRecord

    await _seed_configured_channel(db, name="wire-metric", model=MODEL_FLASH_250414, upstream=30)
    _env(monkeypatch)

    recorded: list[RequestRecord] = []

    async def _sink(record: RequestRecord) -> None:
        recorded.append(record)

    class _UsageUpstream:
        """吐一个带 usage 的假上游。"""

        async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
            """产出 delta + usage + done。

            Args:
                *args: 忽略。
                **kwargs: 忽略。

            Yields:
                AsyncIterator[Any]: 三个事件。
            """
            from app.services.ai_gateway.stream import EventKind, StreamEvent, TokenUsage

            yield StreamEvent(kind=EventKind.DELTA, text="答")
            yield StreamEvent(
                kind=EventKind.USAGE, usage=TokenUsage(3, 4, 7)
            )
            yield StreamEvent(kind=EventKind.DONE)

    gateway = build_gateway(
        session_factory=lambda: db,
        gate_client=gate_redis,
        upstream_factory=lambda ch, policy: _UsageUpstream(),
        metrics_sink=_sink,
    )
    await _drain(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    assert len(recorded) == 1
    assert recorded[0].model == MODEL_FLASH_250414
    assert recorded[0].outcome is RequestOutcome.OK
    assert (recorded[0].tokens_in, recorded[0].tokens_out) == (3, 4)


def test_env_example_documents_the_new_thresholds() -> None:
    """新增的阈值都写进了 ``.env.example``（A13「不改代码即可线上调整」的可发现性）。

    运营是前端小白（PROJECT_OVERVIEW §8）。一个只在代码里存在的可调项等于不存在：
    没人会去翻 ``config.py`` 找有哪些环境变量。``.env.example`` 是运维唯一的入口，
    所以每个新阈值都必须在里面出现一次。
    """
    from pathlib import Path

    example = Path(__file__).resolve().parents[2] / ".env.example"
    if not example.is_file():
        pytest.skip(".env.example 不存在")
    text = example.read_text(encoding="utf-8", errors="replace")

    expected = (
        "AI_CONNECT_TIMEOUT_SECONDS",
        "AI_FIRST_BYTE_TIMEOUT_SECONDS",
        "AI_TOTAL_TIMEOUT_SECONDS",
        "AI_FEYNMAN_TIMEOUT_SECONDS",
        "AI_BREAKER_FAILURE_THRESHOLD",
        "AI_BREAKER_COOLDOWN_SECONDS",
        "AI_GATEWAY_CONCURRENCY_BUDGET",
        "AI_MAX_RETRIES",
        "AI_QUEUE_WAIT_SECONDS",
    )
    missing = [name for name in expected if name not in text]
    assert not missing, f".env.example 缺少这些阈值的说明: {missing}"


def test_settings_are_reloaded_not_cached_across_tests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``get_settings`` 的 lru_cache 在改环境变量后必须失效。

    这条守住的是上面所有测试的**前提**：若缓存不清，第一个测试之后 Settings 就被
    冻结了，后面每条「改环境变量」的测试都在读同一份旧配置 —— 它们会全部通过，
    但一条都没在测接线。这种假绿比测试失败更糟。
    """
    _env(monkeypatch, AI_MAX_RETRIES="1")
    assert get_settings().ai_max_retries == 1

    _env(monkeypatch, AI_MAX_RETRIES="2")
    assert get_settings().ai_max_retries == 2


async def test_production_usage_sink_records_tokens_without_crashing(
    db: AsyncSession, gate_redis: aioredis.Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """生产装配（``get_gateway`` 的接法）下 token 真的落进计数、且不崩。

    复现 P1-3 遗留缺陷：``ai.py:get_gateway`` 把 ``RedisUsageSink(client)`` 直接当
    ``metrics_sink`` 传给网关，而 ``gateway._relay`` 用 ``(channel, tokens)`` 两个位置
    参数调它 —— 但 ``RedisUsageSink.__call__(record)`` 只收一个 ``RequestRecord``，于是
    生产路径每次成功请求都在收尾抛 ``TypeError``，被 ``ai.py`` 的 ``except Exception``
    吞成一帧「回答中断」，且 ``channel_usage.tokens_in`` 恒为 0。

    tokens_in 恒 0 会让 P1-4 门禁三（连聊 20 轮 tokens_in 不随历史线性膨胀）**假绿**
    （0 当然不膨胀），所以门禁三成立的前提是这条先绿。

    这里**不注入自定义 sink** —— 那正是旧测试
    ``test_metrics_sink_defaults_to_the_usage_ledger_hook`` 的盲区：它传了自己的
    ``_sink(channel, tokens)``，恰好匹配错误契约，从没暴露生产不匹配。
    """
    from datetime import date

    from app.services.ai_gateway.metrics import RedisUsageSink

    day = date(2026, 1, 1)
    channel = await _seed_configured_channel(
        db, name="wire-sink", model=MODEL_FLASH_250414, upstream=30
    )
    _env(monkeypatch)

    class _UsageUpstream:
        """吐 delta + usage(prompt=3, completion=4, total=7) + done 的假上游。"""

        async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
            """产出三个事件。

            Args:
                *args: 忽略。
                **kwargs: 忽略。

            Yields:
                AsyncIterator[Any]: delta / usage / done。
            """
            from app.services.ai_gateway.stream import EventKind, StreamEvent, TokenUsage

            yield StreamEvent(kind=EventKind.DELTA, text="答")
            yield StreamEvent(kind=EventKind.USAGE, usage=TokenUsage(3, 4, 7))
            yield StreamEvent(kind=EventKind.DONE)

    sink = RedisUsageSink(client=gate_redis, clock=lambda: day)
    gateway = build_gateway(
        session_factory=lambda: db,
        gate_client=gate_redis,
        upstream_factory=lambda ch, policy: _UsageUpstream(),
        metrics_sink=sink,
    )
    events = await _drain(gateway.stream(mode=RoutingMode.CHAT, messages=_MESSAGES))

    # 不崩：DONE 正常产出、无 ERROR 帧（TypeError 会中断流，根本到不了 DONE）。
    assert any(e.kind is GatewayEventKind.DONE for e in events), events
    assert not any(e.kind is GatewayEventKind.ERROR for e in events), events

    # token 真的落到 Redis 计数 —— 这才是 channel_usage.tokens_in 的数据来源。
    counters = await sink.read_counters(day, channel.id, MODEL_FLASH_250414)
    assert counters.requests_ok == 1
    assert counters.tokens_in == 3
    assert counters.tokens_out == 4

    # 时序也必须上报：C1 的 p95_first_token_ms / avg_latency_ms 两列、I18 的
    # 「首字 P95/P99」监控项都靠它们。sink 与落库任务早就支持这两个字段，但
    # gateway 的调用点从没传过 —— 于是那两列在库里恒为 NULL。
    assert counters.first_token_ms_count == 1
    assert counters.first_token_ms_sum >= 0
    assert counters.total_ms_count == 1
    assert counters.total_ms_sum >= 0
    assert counters.histogram, "首字延迟直方图没写，P95 无从计算"
