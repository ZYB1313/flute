"""埋点层：Redis 计数、四种结局的分离、直方图 P95、以及「埋点失败不得影响回答」。

为什么 queued 要单独一条测试
--------------------------
A7 要求本地预判拦下的记为 queued、**不计入失败率**。如果它和 fail 混进同一个计数，
J9 的「429 率 > 10%」告警会被我们自己的限流触发 —— 高峰期排队越多、告警越响，而那
恰恰是系统在正常工作的表现。所以「四种结局落到四个不同字段」不是风格问题，是 A7
的落地形式，必须钉住。

为什么 P95 用直方图而不是存样本
---------------------------
``channel_usage.p95_first_token_ms`` 要算分位数，而分位数需要保留样本。按
PROJECT_OVERVIEW §7 的量级一天可能几千条，全存进 Redis 会吃掉 J10 给 Redis 的
0.5G 预算里不小的一块，也违背 J1 的精神。固定桶直方图让内存 O(桶数) 恒定。
代价是精度只到「桶宽以内」—— 这一取舍写在实现的 docstring 里，测试负责把它
**量化**：断言算出来的 P95 是所在桶的上界（保守方向），而不是假装精确。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import date

import pytest
import redis.asyncio as aioredis

from app.core.config import get_settings
from app.services.ai_gateway.metrics import (
    FIRST_TOKEN_BUCKETS_MS,
    RedisUsageSink,
    RequestOutcome,
    RequestRecord,
    bucket_of,
    p95_from_histogram,
    record_from_channel,
    usage_key,
)

_DAY = date(2026, 11, 12)


@pytest.fixture
async def redis_client() -> AsyncIterator[aioredis.Redis]:
    """连测试 Redis，前后清空网关键（conftest 只清 ``kbsite:rl:*``）。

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
    """删掉网关键。

    Args:
        client: Redis 客户端。
    """
    async for key in client.scan_iter(match="kbsite:aigw:*", count=500):
        await client.delete(key)


def _record(**kwargs: object) -> RequestRecord:
    """造一条埋点记录。

    Args:
        **kwargs: 覆盖字段。

    Returns:
        RequestRecord: 记录。
    """
    base: dict[str, object] = {
        "channel_id": uuid.UUID("11111111-1111-1111-1111-111111111111"),
        "model": "glm-4-flash-250414",
        "outcome": RequestOutcome.OK,
        "tokens_in": 10,
        "tokens_out": 20,
        "first_token_ms": 120,
        "total_ms": 900,
    }
    base.update(kwargs)
    return RequestRecord(**base)  # type: ignore[arg-type]


def _sink(client: aioredis.Redis) -> RedisUsageSink:
    """造一个日期固定的 sink（不随真实时钟跨天，测试才可复现）。

    Args:
        client: Redis 客户端。

    Returns:
        RedisUsageSink: sink。
    """
    return RedisUsageSink(client=client, clock=lambda: _DAY)


# ---------------------------------------------------------------------------
# 四种结局必须落到四个不同的字段（A7）
# ---------------------------------------------------------------------------


async def test_the_four_outcomes_land_in_four_separate_fields(
    redis_client: aioredis.Redis,
) -> None:
    """ok / 429 / fail / queued 各自累加，互不串台（A7）。

    串台的后果是具体的：queued 记进 fail，J9 的 429 率告警就会被我们自己的限流
    触发；fail 记进 ok，I16 的用量表会显示「成功数虚高」，运营据此以为通道很健康。
    """
    sink = _sink(redis_client)
    record = _record()

    for outcome, times in (
        (RequestOutcome.OK, 3),
        (RequestOutcome.RATE_LIMITED, 1),
        (RequestOutcome.FAILED, 2),
        (RequestOutcome.QUEUED, 5),
    ):
        for _ in range(times):
            await sink(_record(outcome=outcome))

    counters = await sink.read_counters(_DAY, record.channel_id, record.model)

    assert counters.requests_ok == 3
    assert counters.requests_429 == 1
    assert counters.requests_fail == 2
    assert counters.requests_queued == 5


async def test_queued_does_not_pollute_the_failure_counts(
    redis_client: aioredis.Redis,
) -> None:
    """只排队、不失败时，失败相关计数必须为 0（A7 的正面检验）。

    上一条测「四个字段各自正确」，这条测「排队的量不会漏进失败」。高峰期可能
    一天几千条 queued 而零条失败，若这里漏加，J9 会整天误报。
    """
    sink = _sink(redis_client)
    record = _record()

    for _ in range(100):
        await sink(_record(outcome=RequestOutcome.QUEUED))

    counters = await sink.read_counters(_DAY, record.channel_id, record.model)

    assert counters.requests_queued == 100
    assert counters.requests_fail == 0
    assert counters.requests_429 == 0
    assert counters.requests_ok == 0


# ---------------------------------------------------------------------------
# C7：token 只记响应体给的数
# ---------------------------------------------------------------------------


async def test_tokens_are_accumulated_as_given(redis_client: aioredis.Redis) -> None:
    """token 数原样累加，不做任何估算或修正（C7 禁止自估）。"""
    sink = _sink(redis_client)
    record = _record()

    await sink(_record(tokens_in=11, tokens_out=7))
    await sink(_record(tokens_in=5, tokens_out=3))

    counters = await sink.read_counters(_DAY, record.channel_id, record.model)

    assert counters.tokens_in == 16
    assert counters.tokens_out == 10


async def test_a_record_without_usage_contributes_no_tokens(
    redis_client: aioredis.Redis,
) -> None:
    """上游没给 usage 时记 0，**不编一个数**（C7）。

    上游未开 ``stream_options.include_usage`` 或返回体缺 usage 时会走到这里。
    此时正确做法是让 tokens 保持 0（宁缺毋假），因为假数字会一路写进
    ``channel_usage``，而 I16 的用量表与 J9 的告警都读那张表 —— 一次自估会污染到
    运营决策，且再也查不出来是哪天开始错的。
    """
    sink = _sink(redis_client)
    record = _record()

    await sink(_record(tokens_in=0, tokens_out=0))

    counters = await sink.read_counters(_DAY, record.channel_id, record.model)

    assert counters.tokens_in == 0
    assert counters.tokens_out == 0
    # 但请求本身仍然计了数：没 usage 不等于没发生。
    assert counters.requests_ok == 1


# ---------------------------------------------------------------------------
# 延迟与直方图
# ---------------------------------------------------------------------------


async def test_latency_sums_and_counts_are_tracked(redis_client: aioredis.Redis) -> None:
    """首字与总耗时的 sum/count 都被记下来，供算平均值（C1 的 avg_latency_ms）。"""
    sink = _sink(redis_client)
    record = _record()

    await sink(_record(first_token_ms=100, total_ms=800))
    await sink(_record(first_token_ms=300, total_ms=1200))

    counters = await sink.read_counters(_DAY, record.channel_id, record.model)

    assert counters.first_token_ms_sum == 400
    assert counters.first_token_ms_count == 2
    assert counters.total_ms_sum == 2000
    assert counters.total_ms_count == 2


async def test_a_request_that_emitted_nothing_has_no_first_token_sample(
    redis_client: aioredis.Redis,
) -> None:
    """一个字都没吐就失败的请求，不参与首字统计（否则会把 0ms 混进样本）。

    首字延迟的定义是「到第一个 chunk 的时间」。没吐出内容的请求没有这个量，若按 0
    计入，P95 会被大量 0 拉低，I18 显示出一个假的「首字很快」，而真实情况是上游
    一直在超时 —— 恰好把要报的信号抹掉。
    """
    sink = _sink(redis_client)
    record = _record()

    await sink(_record(outcome=RequestOutcome.FAILED, first_token_ms=None, total_ms=6000))

    counters = await sink.read_counters(_DAY, record.channel_id, record.model)

    assert counters.first_token_ms_count == 0
    assert counters.histogram is None
    # 总耗时仍然记：它衡量的是「用户等了多久才失败」，对排查有用。
    assert counters.total_ms_count == 1


def test_bucket_boundaries_are_inclusive_at_the_upper_edge() -> None:
    """延迟恰好等于桶上界时归入该桶，不进下一个。

    边界归属必须是确定的：``<=`` 而不是 ``<``，否则 50ms 这个值会落进 100 桶，
    而 P95 因此系统性偏高一个桶。
    """
    assert bucket_of(1) == 50
    assert bucket_of(50) == 50
    assert bucket_of(51) == 100
    assert bucket_of(FIRST_TOKEN_BUCKETS_MS[-1]) == FIRST_TOKEN_BUCKETS_MS[-1]


def test_a_latency_beyond_the_highest_bucket_goes_to_an_overflow_bucket() -> None:
    """超过最高桶的样本进溢出桶，**不**被硬塞进最高桶。

    若把它塞进 6400 桶，一个 10 秒的异常样本会把 P95 算低 —— 而 P95 正是用来看
    「有没有异常慢」的，把它算低等于抹掉要报的信号。溢出桶的存在让「慢得离谱」
    与「接近超时」可区分。
    """
    assert bucket_of(FIRST_TOKEN_BUCKETS_MS[-1] + 1) == FIRST_TOKEN_BUCKETS_MS[-1] * 2
    assert bucket_of(60_000) == FIRST_TOKEN_BUCKETS_MS[-1] * 2


def test_p95_returns_the_upper_bound_of_the_bucket_containing_it() -> None:
    """P95 取「第 95 百分位样本所在桶的上界」（保守方向）。

    取上界而不是桶中点：宁可把 P95 报得略高、让运营更早去查，也不要报低了掩盖一条
    正在变慢的通道。100 个样本里 95 个在 100ms 桶、5 个在 6400 桶 → 第 95 个仍在
    100 桶 → P95 = 100。
    """
    histogram = {100: 95, 6400: 5}

    assert p95_from_histogram(histogram) == 100


def test_p95_moves_to_the_slow_bucket_once_enough_samples_are_slow() -> None:
    """慢样本够多时 P95 真的会跳到慢桶（证明它不是恒返回某个固定桶）。"""
    histogram = {100: 90, 6400: 10}

    assert p95_from_histogram(histogram) == 6400


def test_p95_of_an_empty_histogram_is_none_not_zero() -> None:
    """没有样本时返回 ``None``，不是 0。

    ``channel_usage.p95_first_token_ms`` 是可空列。返回 0 会被 I18 显示成「首字
    0ms」—— 那是一个假的好消息，比空白更糟（空白至少诚实地说「没数据」）。
    """
    assert p95_from_histogram({}) is None
    assert p95_from_histogram({100: 0, 200: 0}) is None


async def test_p95_is_computed_from_the_recorded_histogram(
    redis_client: aioredis.Redis,
) -> None:
    """端到端：记 100 条延迟 → 读回直方图 → 算出 P95（C1 的 p95 列的数据来源）。"""
    sink = _sink(redis_client)
    record = _record()

    for _ in range(95):
        await sink(_record(first_token_ms=80))  # 落在 100 桶
    for _ in range(5):
        await sink(_record(first_token_ms=3000))  # 落在 3200 桶

    counters = await sink.read_counters(_DAY, record.channel_id, record.model)

    assert counters.histogram == {100: 95, 3200: 5}
    assert p95_from_histogram(counters.histogram or {}) == 100


# ---------------------------------------------------------------------------
# 键纪律（J8）与聚合边界
# ---------------------------------------------------------------------------


async def test_counters_are_keyed_per_day_channel_and_model(
    redis_client: aioredis.Redis,
) -> None:
    """计数按「天 × 通道 × model」分开，正好对上 C1 的唯一约束。

    键的形状必须与 ``uq_channel_usage_date_channel_model`` 一致，否则 Celery 落库时
    要么把两天的量并成一行，要么把两个 model 的量并成一行 —— 前者让 I16 的按天
    用量表失真，后者让「哪个模型在吃 429」看不出来。
    """
    sink = _sink(redis_client)
    channel_a = uuid.UUID("11111111-1111-1111-1111-111111111111")
    channel_b = uuid.UUID("22222222-2222-2222-2222-222222222222")

    await sink(_record(channel_id=channel_a, model="m1"))
    await sink(_record(channel_id=channel_b, model="m1"))
    await sink(_record(channel_id=channel_a, model="m2"))

    a_m1 = await sink.read_counters(_DAY, channel_a, "m1")
    b_m1 = await sink.read_counters(_DAY, channel_b, "m1")
    a_m2 = await sink.read_counters(_DAY, channel_a, "m2")

    assert (a_m1.requests_ok, b_m1.requests_ok, a_m2.requests_ok) == (1, 1, 1)
    # 键里同时含三者，互不覆盖。
    distinct = {
        usage_key(_DAY, channel_a, "m1"),
        usage_key(_DAY, channel_b, "m1"),
        usage_key(_DAY, channel_a, "m2"),
    }
    assert len(distinct) == 3


async def test_the_clock_is_injectable_so_day_boundaries_are_testable(
    redis_client: aioredis.Redis,
) -> None:
    """跨天的两条记录落到不同的键（日期由注入的 clock 决定）。

    23:59:59 的请求必须记进当天而不是次日，否则每天凌晨的用量会凭空少一批、
    前一天多一批。clock 可注入让这个边界可测 —— 否则只能等到半夜跑测试。
    """
    day_one = date(2026, 11, 12)
    day_two = date(2026, 11, 13)
    current = {"day": day_one}
    sink = RedisUsageSink(client=redis_client, clock=lambda: current["day"])
    record = _record()

    await sink(_record())
    current["day"] = day_two
    await sink(_record())

    first = await sink.read_counters(day_one, record.channel_id, record.model)
    second = await sink.read_counters(day_two, record.channel_id, record.model)

    assert (first.requests_ok, second.requests_ok) == (1, 1)


async def test_usage_keys_have_no_ttl(redis_client: aioredis.Redis) -> None:
    """计数键**不设过期时间**（J8 的字面要求）。

    J8 说「队列与并发计数的 key 不设过期时间（volatile-lru 下才不会被驱逐）」。
    若带 TTL 且 Redis 配了 volatile-lru，这些键会被优先驱逐 —— 被驱逐的后果是
    Celery 下次读到 0，那一小时的用量**静默消失**，而 I16 的表与 J9 的告警都基于
    它，运营会以为「昨天没人用 AI」。有界性由落库后显式删除保证，不靠过期。
    """
    sink = _sink(redis_client)
    record = _record()

    await sink(_record())

    ttl = await redis_client.ttl(usage_key(_DAY, record.channel_id, record.model))
    # -1 = 键存在但无 TTL；-2 = 键不存在。两种都不是我们要的「带 TTL」。
    assert ttl == -1


async def test_clear_counters_removes_both_the_counter_and_the_histogram(
    redis_client: aioredis.Redis,
) -> None:
    """落库后清理会同时删掉计数键与直方图键。

    只删计数不删直方图的话，直方图会无限累积（每天一个键、永不回收），而 J10 给
    Redis 的预算只有 0.5G。这是「键不设 TTL 但仍有界」的另一半。
    """
    sink = _sink(redis_client)
    record = _record()

    await sink(_record())
    before = await sink.read_counters(_DAY, record.channel_id, record.model)
    assert before.requests_ok == 1

    await sink.clear_counters(_DAY, record.channel_id, record.model)
    after = await sink.read_counters(_DAY, record.channel_id, record.model)

    assert after.requests_ok == 0
    assert after.histogram is None


# ---------------------------------------------------------------------------
# 埋点失败不得影响回答（观测层降级）
# ---------------------------------------------------------------------------


async def test_a_redis_failure_in_the_sink_does_not_raise() -> None:
    """Redis 挂了时埋点**静默失败**，绝不抛给调用方。

    埋点是观测，不是业务。若它抛异常，「Redis 故障」就会被放大成「AI 不可用」——
    而 A12 的精神恰恰是 Redis 挂了要降级接管、非 AI 部分仍可访问。让用户拿不到
    已经生成好的回答，只为了记一笔统计，是把优先级搞反了。
    """
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1)
    try:
        sink = RedisUsageSink(client=dead, clock=lambda: _DAY)

        # 不应抛任何异常。
        await sink(_record())
    finally:
        await dead.aclose()


async def test_reading_counters_from_a_dead_redis_raises_for_the_caller() -> None:
    """但**读取**计数时失败要抛 —— 那是 Celery 落库任务在读，它必须知道没读到。

    与上一条的区别是有意的：写失败可以丢一笔（观测），读失败若静默返回全 0，
    落库任务会把 0 写进 ``channel_usage``，覆盖掉真实数字。所以读路径让异常传出，
    由任务自己决定重试还是跳过。

    断言指名 ``RedisError`` 而不是 ``Exception``：后者连 ``TypeError``、
    ``AttributeError`` 都会放过，那样这条测试在「读路径写错了变量名」时也是绿的
    —— 它要证明的是「Redis 故障被如实上报」，不是「某个异常被抛出」。
    """
    from redis.exceptions import RedisError

    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1)
    try:
        sink = RedisUsageSink(client=dead, clock=lambda: _DAY)

        with pytest.raises(RedisError):
            await sink.read_counters(_DAY, uuid.uuid4(), "m")
    finally:
        await dead.aclose()


class _ExplodingClient:
    """一个 ``hincrby`` 必定抛指定异常的假客户端。

    用来直接测「sink 如何分类异常」，而不必把 :class:`RequestRecord` 造成非法形状。

    Attributes:
        exc: 要抛的异常实例。
    """

    def __init__(self, exc: Exception) -> None:
        """建假客户端。

        Args:
            exc: ``hincrby`` 被调用时抛的异常。
        """
        self.exc = exc

    def hincrby(self, *args: object, **kwargs: object) -> object:
        """必定抛异常。

        Args:
            *args: 忽略。
            **kwargs: 忽略。

        Returns:
            object: 永不返回。

        Raises:
            Exception: 构造时给定的异常。
        """
        raise self.exc


async def test_an_infrastructure_failure_is_logged_as_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Redis 连不上属**基础设施故障**：WARNING 级、不抛、不谎称是代码 bug。

    这类故障是常态（重启、网络抖动），A12 也要求降级接管。用 WARNING 是恰当的，
    用 ERROR 会让每次 Redis 重启都触发 J9 的告警，狼来了几次之后真告警就没人看了。
    """
    from redis.exceptions import ConnectionError as RedisConnectionError

    sink = RedisUsageSink(
        client=_ExplodingClient(RedisConnectionError("connection refused")),
        clock=lambda: _DAY,
    )

    with caplog.at_level("WARNING", logger="kbsite.ai.gateway"):
        await sink(_record())

    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert not errors, "连接故障不该记成 ERROR"
    assert warnings


async def test_a_data_error_is_logged_as_an_error_not_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """传了非法值（``DataError``）属**程序 bug**：必须 ERROR 级，且消息可定位。

    ``DataError`` 是 ``RedisError`` 的子类，所以一句 ``except RedisError`` 会把它和
    连接故障混成同一条 WARNING。后果是具体的：将来有人改坏了某个字段（例如把
    ``None`` 传进 ``hincrby``），用量数字会静默缺失，而日志里只有一堆例行的
    「Redis 抖动」warning —— 排查「为什么昨天的 tokens_in 是 0」时，没人会想到
    那是个类型错误。实测就是被变异测试的日志（``err=DataError``）撞出来的。

    两种失败都**不抛**（埋点不该影响回答），区别只在可观测性：一个 WARNING、
    一个 ERROR，且 ERROR 带上异常原文——``DataError`` 的消息是我们自己传的值的
    描述，不含 DSN，所以可以安全地记全文（连接类异常的消息可能含 DSN 与密码，
    那类只记类型名）。
    """
    from redis.exceptions import DataError

    sink = RedisUsageSink(
        client=_ExplodingClient(DataError("Invalid input of type: 'NoneType'")),
        clock=lambda: _DAY,
    )

    with caplog.at_level("WARNING", logger="kbsite.ai.gateway"):
        await sink(_record())

    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert errors, "程序 bug 被降级成了 WARNING，会与例行 Redis 抖动混在一起"
    # 消息里要能看出是哪种错误，否则 ERROR 也只是个响铃。
    assert "NoneType" in errors[0].getMessage()


# ---------------------------------------------------------------------------
# 便捷构造
# ---------------------------------------------------------------------------


def test_record_from_channel_takes_id_and_model_from_the_same_row() -> None:
    """``record_from_channel`` 的 id 与 model 取自**同一行**。

    这两个字段必须成对：拿了 A 通道的 id 配 B 通道的 model，用量就会记到错误的行
    上，而 I16 的表看不出任何异常（数字都对，只是归错了通道）。这个便捷函数存在的
    唯一理由就是消除那种写歪的机会。
    """
    from app.models.ai_channel import ModelChannel

    channel = ModelChannel(
        name="ch",
        model="glm-4.7-flash",
        base_url="https://x.test/v1",
        key_encrypted="k",
        upstream_max_concurrency=1,
    )
    channel.id = uuid.uuid4()

    record = record_from_channel(channel, outcome=RequestOutcome.OK, tokens_in=3)

    assert record.channel_id == channel.id
    assert record.model == "glm-4.7-flash"
    assert record.tokens_in == 3
