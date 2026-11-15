"""A6 三维本地预判 + A7 queued 语义 + A12 Redis 降级。

这些测试**必须**跑在真实 Redis 上
--------------------------------
A6 的全部价值在于「原子」。用 fakeredis 或 mock 都能让它看起来通过，却测不到
真正会出错的地方：两个并发请求同时读到「在途 = 0」然后双双放行，上游立刻 429
（门禁 7 要的就是上游侧 0 个 429）。所以这里连真 Redis，且并发用例用
``asyncio.gather`` 真实并发，不串行。

键前缀纪律
----------
网关键一律 ``kbsite:aigw:*``。conftest 的 autouse 夹具只清 ``kbsite:rl:*``，
清不到这里 —— 所以本文件自带清理夹具。J8 要求「队列与并发计数的 key 不设过期
时间」（volatile-lru 下才不会被驱逐），因此这些键**故意没有 TTL**，靠 Lua 里按
score 剪枝来保持有界；清理夹具是它们在测试环境里唯一的回收途径。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator

import pytest
import redis.asyncio as aioredis

from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.admission import (
    AdmissionDecision,
    AdmissionGate,
    Outcome,
)
from app.services.ai_gateway.capacity import channel_slots

# 不设 pytestmark：pyproject.toml 里 ``asyncio_mode = "auto"`` 已经会自动接管
# async 测试函数。加模块级 mark 反而会把 asyncio 标记套到本文件里那两个**同步**
# 的 dataclass 测试上，触发 PytestWarning（项目把 warning 视为脏输出）。


def _channel(
    *,
    upstream: int = 30,
    rpm: int = 1800,
    tpm: int = 500_000,
    qps_limit: int | None = None,
    weight: int = 10,
    name: str | None = None,
) -> ModelChannel:
    """造一个不落库的通道对象。

    Args:
        upstream: 上游真实并发。
        rpm: 上游真实每分钟请求数。
        tpm: 上游真实每分钟 token 数。
        qps_limit: 我们自设的每秒请求上限（C1 字段）。``None`` 表示不自设 qps 限制。
        weight: 权重。
        name: 通道名，默认随机（避免多个测试共用一个通道时 Redis 键相撞）。

    Returns:
        ModelChannel: 瞬态实例，``id`` 已赋值以便当 Redis 键的一部分。
    """
    channel = ModelChannel(
        name=name or f"ch-{uuid.uuid4().hex[:8]}",
        model="glm-4-flash-250414",
        upstream_max_concurrency=upstream,
        upstream_max_rpm=rpm,
        upstream_max_tpm=tpm,
        qps_limit=qps_limit,
        weight=weight,
        enabled=True,
    )
    # id 是 UUIDPkMixin 的 Python 侧 default，只在 INSERT 时应用。这里手工赋值，
    # 让瞬态实例也能当 Redis 键用 —— 生产路径上通道总是从库里读出来的，id 必然存在。
    channel.id = uuid.uuid4()
    return channel


@pytest.fixture
async def redis_client() -> AsyncIterator[aioredis.Redis]:
    """连到测试 Redis，并在前后清空 ``kbsite:aigw:*``。

    Yields:
        AsyncIterator[aioredis.Redis]: 已连上的客户端。
    """
    from app.core.config import get_settings

    client = aioredis.from_url(get_settings().redis_dsn, decode_responses=True)
    await _wipe(client)
    try:
        yield client
    finally:
        await _wipe(client)
        await client.aclose()


async def _wipe(client: aioredis.Redis) -> None:
    """删掉本文件可能留下的所有网关键。

    Args:
        client: Redis 客户端。
    """
    async for key in client.scan_iter(match="kbsite:aigw:*", count=500):
        await client.delete(key)


def _gate(client: aioredis.Redis) -> AdmissionGate:
    """造一个用真 Redis 的准入闸。

    Args:
        client: Redis 客户端。

    Returns:
        AdmissionGate: 未降级的闸。
    """
    return AdmissionGate(client=client)


# ---------------------------------------------------------------------------
# 维度一：在途并发（A6 的第一维，也是门禁 7 的主角）
# ---------------------------------------------------------------------------


async def test_one_concurrency_channel_admits_the_first_request(
    redis_client: aioredis.Redis,
) -> None:
    """1 并发通道的第 1 个请求被放行。"""
    channel = _channel(upstream=1)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    decision = await gate.try_acquire(channel, slots=slots, request_id="r1")

    assert decision.outcome is Outcome.ADMITTED


async def test_one_concurrency_channel_queues_the_second_request(
    redis_client: aioredis.Redis,
) -> None:
    """1 并发通道的第 2 个请求被本地拦下记为 queued（A6 + A7）。

    这是门禁 7 的核心：第 2 条**根本不发给上游**，所以上游侧 0 个 429。
    """
    channel = _channel(upstream=1)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    await gate.try_acquire(channel, slots=slots, request_id="r1")
    second = await gate.try_acquire(channel, slots=slots, request_id="r2")

    assert second.outcome is Outcome.QUEUED


async def test_release_frees_the_slot_for_the_next_request(
    redis_client: aioredis.Redis,
) -> None:
    """释放槽位后，下一个请求能进来（在途计数是活的，不是只增不减）。

    没有释放路径的话，第一条请求跑完后通道就永久卡死 —— A10 的「答完一题
    立即释放通道槽」正是靠它。
    """
    channel = _channel(upstream=1)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    await gate.try_acquire(channel, slots=slots, request_id="r1")
    await gate.release(channel, request_id="r1")
    third = await gate.try_acquire(channel, slots=slots, request_id="r3")

    assert third.outcome is Outcome.ADMITTED


async def test_release_is_idempotent(redis_client: aioredis.Redis) -> None:
    """重复释放同一个 request_id 不会把在途数减成负数、也不会多放一个槽。

    这在真实运行中一定会发生：A9 的重试路径与客户端断连（门禁 6）都可能让
    finally 块跑两次。多减一次就等于凭空多出一个槽，在途数会超过上游能力，
    而 A5 明写那种 429「是你自己造成的」。
    """
    channel = _channel(upstream=3)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)
    # 3 × 0.8 = 2.4 → floor → 2。写死这个前提，否则以后有人改公式，这条测试会
    # 因为「槽数变了」而失败，看起来却像释放逻辑坏了。
    assert slots == 2

    await gate.try_acquire(channel, slots=slots, request_id="r1")
    await gate.release(channel, request_id="r1")
    await gate.release(channel, request_id="r1")

    # 只应剩 1 个槽被占满的能力：连拿两个都成功，第三个才排队。
    first = await gate.try_acquire(channel, slots=slots, request_id="a")
    second = await gate.try_acquire(channel, slots=slots, request_id="b")
    third = await gate.try_acquire(channel, slots=slots, request_id="c")
    assert first.outcome is Outcome.ADMITTED
    assert second.outcome is Outcome.ADMITTED
    assert third.outcome is Outcome.QUEUED


async def test_concurrent_acquires_never_exceed_the_slot_count(
    redis_client: aioredis.Redis,
) -> None:
    """25 个请求真实并发抢 1 并发通道的槽，**恰好 1 个**被放行。

    这条是 A6「原子」的唯一真证明。若检查与占用不是同一个原子操作，两个协程会
    同时读到「在途 = 0」而双双放行，放行数就会大于 1 —— 门禁 7 的「上游侧 0 个
    429」当场破产。串行跑测不出这个 bug，所以必须 gather。
    """
    channel = _channel(upstream=1)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)
    assert slots == 1

    decisions = await asyncio.gather(
        *(
            gate.try_acquire(channel, slots=slots, request_id=f"r{i}")
            for i in range(25)
        )
    )

    admitted = [d for d in decisions if d.outcome is Outcome.ADMITTED]
    queued = [d for d in decisions if d.outcome is Outcome.QUEUED]
    assert len(admitted) == 1
    assert len(queued) == 24


async def test_stale_inflight_entries_do_not_block_forever(
    redis_client: aioredis.Redis,
) -> None:
    """进程崩溃留下的在途记录会因超过租约而被回收，通道不会永久卡死。

    uvicorn 单 worker（PROJECT_OVERVIEW §2 的硬约束）被 kill 时，finally 里的
    release 不会执行。若没有租约，那条在途记录会永远占着 1 并发通道的唯一槽位
    —— 之后所有费曼请求全部排队，且**没有任何报错**。租约时长取 A2 的总超时
    上限（90s）再留余量，正常请求绝不会撞上。
    """
    channel = _channel(upstream=1)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    await gate.try_acquire(channel, slots=slots, request_id="ghost")
    # 把那条在途记录的时间戳改到租约之前，模拟「进程早已崩溃」。
    await gate.backdate_inflight(channel, request_id="ghost", seconds_ago=600)

    revived = await gate.try_acquire(channel, slots=slots, request_id="r9")

    assert revived.outcome is Outcome.ADMITTED


# ---------------------------------------------------------------------------
# 维度二：rpm（A6 的第二维）
# ---------------------------------------------------------------------------


async def test_rpm_window_blocks_once_exhausted(
    redis_client: aioredis.Redis,
) -> None:
    """rpm 额度用完后，即使并发槽还空着也拦下（三维任一超限即拒，A6 原文）。

    上游 30 并发但 rpm=5 → 留 20% 余量后额度为 4。第 5 个请求的**在途数是 0**
    （前面每条都立刻释放了），槽位绰绰有余，却仍必须被拦。只测并发维度的话，
    这个「槽够但频次不够」的组合会静默漏过去打上游吃 429。

    数值取 5 而不是 3：``floor(3 × 0.8) = 2``，与下面那条 headroom 测试的口径
    打架（同一个公式不能对 10 向下取整、对 3 却向上）。5 → ``floor(4.0) = 4``
    是整数，两条测试共用一个公式而互不矛盾。
    """
    channel = _channel(upstream=30, rpm=5)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    for i in range(4):
        decision = await gate.try_acquire(channel, slots=slots, request_id=f"r{i}")
        assert decision.outcome is Outcome.ADMITTED
        await gate.release(channel, request_id=f"r{i}")

    fifth = await gate.try_acquire(channel, slots=slots, request_id="r4")

    assert fifth.outcome is Outcome.QUEUED


async def test_rpm_leaves_twenty_percent_headroom(
    redis_client: aioredis.Redis,
) -> None:
    """rpm 预判留 20% 余量（A6 原文「留 20% 余量」）。

    上游 rpm=10 → 我们只用到 8。第 9 个就该被拦，而不是等到第 11 个。
    """
    channel = _channel(upstream=100, rpm=10)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    admitted = 0
    for i in range(12):
        decision = await gate.try_acquire(channel, slots=slots, request_id=f"r{i}")
        if decision.outcome is Outcome.ADMITTED:
            admitted += 1
            await gate.release(channel, request_id=f"r{i}")

    assert admitted == 8


async def test_self_imposed_rpm_limit_wins_when_tighter_than_upstream(
    redis_client: aioredis.Redis,
) -> None:
    """``rpm_limit`` 自设额度比上游能力小时，以小的为准。

    上游 rpm=1800，但运营把 ``rpm_limit`` 设成 1。此时第 2 个请求就该被本地拦下 ——
    预判生效，上游侧基本不再出现 429。取 min 而不是取上游值，是因为 C1 说 ``*_limit``
    是「我们自己愿意用到的额度，可以低于上游能力」。

    注意本条测的是**每分钟**维度；门禁 2 点名的 ``qps_limit``（每秒）是另一个维度，
    由下面那组测试覆盖。两者粒度不同，不能互相替代。
    """
    channel = _channel(upstream=30, rpm=1800)
    channel.rpm_limit = 1
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    first = await gate.try_acquire(channel, slots=slots, request_id="r1")
    await gate.release(channel, request_id="r1")
    second = await gate.try_acquire(channel, slots=slots, request_id="r2")

    assert first.outcome is Outcome.ADMITTED
    assert second.outcome is Outcome.QUEUED


# ---------------------------------------------------------------------------
# 维度二之二：qps（门禁 2 点名的自设每秒额度）
# ---------------------------------------------------------------------------


async def test_self_imposed_qps_limit_blocks_the_second_request(
    redis_client: aioredis.Redis,
) -> None:
    """门禁 2 的核心：``qps_limit=1`` 时，同一秒内的第 2 个请求被本地拦下。

    门禁 2 原文「某通道 qps_limit 设为 1，预判生效、上游侧基本不再出现 429」。要点是
    **请求根本没发给上游** —— 第 2 条在网关本地就被判为 queued，上游那个只会看到 1 个
    请求，因此不可能回 429。这正是 A6「从根源消灭 429」的意思。

    ``qps_limit`` 是 C1 明列的通道字段。它必须真的参与预判：一个能被运营填写、却不
    影响任何行为的阈值，比没有这个字段更糟（运营以为限住了，其实没有）。
    """
    channel = _channel(upstream=30, rpm=1800, qps_limit=1)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    first = await gate.try_acquire(channel, slots=slots, request_id="r1")
    # 释放槽位：并发维度已经空了，所以第 2 条若被拦，只可能是 qps 维度拦的。
    await gate.release(channel, request_id="r1")
    second = await gate.try_acquire(channel, slots=slots, request_id="r2")

    assert first.outcome is Outcome.ADMITTED
    assert second.outcome is Outcome.QUEUED


async def test_qps_window_is_one_second_not_sixty(
    redis_client: aioredis.Redis,
) -> None:
    """qps 窗口是 **1 秒**，不是 60 秒 —— 这才是它与 rpm 维度的真实区别。

    只测上一条是不够的：把 qps 实现成「又一个月度/分钟窗口」也能让第 2 个请求排队，
    那条测试照样绿，而行为是错的（运营设 1 qps，结果变成 1 rpm，通道被限死 60 倍）。

    所以这里等过 1 秒后再发一条：窗口是 1 秒 → 额度已重置 → 放行；窗口误做成 60 秒
    → 仍被拦。这条是区分「qps 真的是每秒」的唯一判据。
    """
    channel = _channel(upstream=30, rpm=1800, qps_limit=1)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    await gate.try_acquire(channel, slots=slots, request_id="r1")
    await gate.release(channel, request_id="r1")
    blocked = await gate.try_acquire(channel, slots=slots, request_id="r2")
    assert blocked.outcome is Outcome.QUEUED

    # 等过 1 秒窗口（留 0.2s 余量，避免刚好卡在边界上 flaky）。
    await asyncio.sleep(1.2)
    after_window = await gate.try_acquire(channel, slots=slots, request_id="r3")

    assert after_window.outcome is Outcome.ADMITTED


async def test_qps_limit_absent_means_no_per_second_constraint(
    redis_client: aioredis.Redis,
) -> None:
    """``qps_limit`` 为空时不加每秒限制（C1：``*_limit`` 可空 = 不自设）。

    空值必须表示「不限制」，而不是被当成 0（那会让通道一个请求都发不出去）。A4 的
    种子数据里 ``qps_limit`` 就是 NULL，所以这条是默认路径，不是边角情况。
    """
    channel = _channel(upstream=30, rpm=1800, qps_limit=None)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    # 同一秒内连发 10 条（每条立刻释放槽位，排除并发维度的干扰）。
    outcomes = []
    for i in range(10):
        decision = await gate.try_acquire(channel, slots=slots, request_id=f"r{i}")
        outcomes.append(decision.outcome)
        await gate.release(channel, request_id=f"r{i}")

    assert outcomes == [Outcome.ADMITTED] * 10


async def test_qps_and_rpm_are_independent_dimensions(
    redis_client: aioredis.Redis,
) -> None:
    """qps 与 rpm 各自独立生效，谁紧谁拦（三维预判的「任一超限即拒」）。

    构造：``qps_limit=5``（宽松）、``rpm_limit=2``（紧）。同一秒内发 3 条：前 2 条
    过（qps 够、rpm 够），第 3 条被 **rpm** 拦下（qps 还剩 3 个额度）。

    这条防的是「两个维度共用一个计数器」的实现错误 —— 那样看起来像两个维度都在
    工作，实际只有一个，而运营调其中任何一个都会得到莫名其妙的结果。
    """
    channel = _channel(upstream=30, rpm=1800, qps_limit=5)
    channel.rpm_limit = 2
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    outcomes = []
    for i in range(3):
        decision = await gate.try_acquire(channel, slots=slots, request_id=f"r{i}")
        outcomes.append(decision.outcome)
        await gate.release(channel, request_id=f"r{i}")

    # rpm_limit=2 → 扣 20% 余量后额度为 max(1, floor(1.6)) = 1。
    # 所以只有第 1 条过。qps 额度（floor(5×0.8)=4）明显更宽，不是拦人的那个。
    assert outcomes == [Outcome.ADMITTED, Outcome.QUEUED, Outcome.QUEUED]


async def test_qps_window_expiry_does_not_wipe_the_rpm_window(
    redis_client: aioredis.Redis,
) -> None:
    """qps 的 1s 窗口过期后，rpm 的 60s 窗口**仍在计数** —— 两个维度必须用两个键。

    这条防的是「qps 与 rpm 共用一个 Redis 键」的实现错误。共用键时它看起来照样工作
    （两个维度都在拦人），但 qps 维度按 1s 剪枝会把**共享键**里那些仍在 rpm 60s 窗口
    内的记录一并删掉 —— 于是 rpm 限制凭空失效，而且只在「请求间隔超过 1 秒」时才显现，
    正是最难复现的那类。

    为什么必须发**三**次请求（初版只发两次，抓不到）
    --------------------------------------------
    Lua 脚本里 rpm **先**剪枝、先计数，qps 的剪枝在其后；且两个维度都用 request_id 作
    member，重复 ZADD 是幂等的。所以共用键在单次调用内完全不可观测 —— 初版发两次
    请求时，第二次调用的 rpm 计数仍在 qps 剪枝**之前**读到旧值，两种实现表现一致，
    变异测试因此假绿。

    差异要到**下一次**调用才显现：第 2 次调用执行的 qps 剪枝（1s 窗口）清掉了共享键，
    第 3 次调用的 rpm 就读到 0 了。

    构造：rpm 额度紧（``rpm_limit=2`` → 扣余量后 1），qps 额度宽（100 → 80）。
    * r1 放行（并写入计数）；
    * 等 1.2s（qps 窗口过期、rpm 窗口远未过期）；
    * r2 被 **rpm** 拦下（rpm 记着 r1），同时它的 qps 剪枝清掉了共享键；
    * r3 立即发：分键 → rpm 仍记着 r1 → 排队；共键 → 键已被 r2 清空 → **放行**。
    """
    channel = _channel(upstream=100, rpm=1800, qps_limit=100)
    channel.rpm_limit = 2  # 扣余量后额度 = max(1, floor(1.6)) = 1
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    first = await gate.try_acquire(channel, slots=slots, request_id="r1")
    assert first.outcome is Outcome.ADMITTED
    await gate.release(channel, request_id="r1")

    # 等过 qps 的 1s 窗口（留余量避免卡在边界上），但远小于 rpm 的 60s 窗口。
    await asyncio.sleep(1.2)

    second = await gate.try_acquire(channel, slots=slots, request_id="r2")
    assert second.outcome is Outcome.QUEUED, "rpm 额度为 1，第二个请求本就该被 rpm 拦下"

    # 第三次才是判据：共用键的话，r2 的 qps 剪枝已把 rpm 的计数一起清掉了。
    third = await gate.try_acquire(channel, slots=slots, request_id="r3")
    assert third.outcome is Outcome.QUEUED, (
        "rpm 窗口被 qps 的剪枝清空了（两个维度共用了同一个 Redis 键）"
    )


def test_qps_budget_keeps_the_twenty_percent_headroom() -> None:
    """qps 额度扣掉 A6 要求的 20% 余量：``qps_limit=10`` → 8。

    这条**直接测额度计算**而不是走 Redis，因为端到端测不到它：常用的 ``qps_limit=1``
    经 ``floor(1 × 0.8) = 0`` 后被「下限 1」兜住，与不扣余量的结果完全相同 —— 实测
    变异测试就因此假绿过一次。要让余量可观测，必须用足够大的额度值。

    余量的意义是 A6 的原文「留 20% 余量」：宁可少发也不要吃上游的 429，因为上游
    429 会计入失败率并触发熔断（A3/A7），等于用自己的乐观把自己关掉。
    """
    # 直接调私有的 _qps_budget 是刻意的：额度公式本身就是被测对象。走端到端的话，
    # 常用的 qps_limit=1 会被「下限 1」兜住，余量的效果完全不可观测（变异测试因此
    # 假绿过一次）。本项目未启用 SLF001，所以不需要 noqa。
    assert AdmissionGate._qps_budget(10) == 8
    assert AdmissionGate._qps_budget(5) == 4
    # 小额度被下限 1 兜住：额度 0 等于把通道关掉，而关掉是 enabled 的职责。
    assert AdmissionGate._qps_budget(1) == 1
    # 未自设 → 不设限（哨兵值），绝不是 0。
    assert AdmissionGate._qps_budget(None) == -1


# ---------------------------------------------------------------------------
# 维度三：tpm（A6 的第三维）
# ---------------------------------------------------------------------------


async def test_tpm_window_blocks_once_token_budget_is_spent(
    redis_client: aioredis.Redis,
) -> None:
    """本分钟已烧掉的 token 超过额度后拦下（A6 第三维）。"""
    channel = _channel(upstream=100, rpm=1000, tpm=1000)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    decision = await gate.try_acquire(channel, slots=slots, request_id="r1")
    assert decision.outcome is Outcome.ADMITTED
    # 真实 usage 来自响应体（C7 禁止自估），这里模拟「上一条请求已完成并报了 900 token」。
    await gate.record_usage(channel, tokens=900)
    await gate.release(channel, request_id="r1")

    second = await gate.try_acquire(channel, slots=slots, request_id="r2")

    assert second.outcome is Outcome.QUEUED


async def test_tpm_leaves_twenty_percent_headroom(
    redis_client: aioredis.Redis,
) -> None:
    """tpm 同样留 20% 余量：上游 tpm=1000 → 我们只用到 800。"""
    channel = _channel(upstream=100, rpm=1000, tpm=1000)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    await gate.record_usage(channel, tokens=800)

    decision = await gate.try_acquire(channel, slots=slots, request_id="r1")

    assert decision.outcome is Outcome.QUEUED


async def test_zero_recorded_tokens_never_blocks(
    redis_client: aioredis.Redis,
) -> None:
    """还没有任何 usage 记录时，tpm 维度不得拦人。

    C7 禁止自估 token，所以**请求发出前我们根本不知道它要花多少 token**。tpm
    维度只能基于「已完成请求的真实 usage」做累计判断。若把「未知」当成「已超」，
    冷启动的第一个请求就会被自己的预判拦死。
    """
    channel = _channel(upstream=100, rpm=1000, tpm=1000)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    decision = await gate.try_acquire(channel, slots=slots, request_id="r1")

    assert decision.outcome is Outcome.ADMITTED


# ---------------------------------------------------------------------------
# A7：queued 与 fail 必须泾渭分明
# ---------------------------------------------------------------------------


async def test_queued_decision_is_not_a_failure(
    redis_client: aioredis.Redis,
) -> None:
    """本地拦下的决定标记为 queued，且明确不是失败（A7）。

    门禁 7 要求「queued 未计入失败率、未触发熔断」。这个区分必须在**决定对象**
    上就成立，而不是靠调用方记得别把它当失败 —— 靠记性的纪律一定会被忘。
    """
    channel = _channel(upstream=1)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    await gate.try_acquire(channel, slots=slots, request_id="r1")
    queued = await gate.try_acquire(channel, slots=slots, request_id="r2")

    assert queued.outcome is Outcome.QUEUED
    assert queued.counts_as_failure is False


async def test_admitted_decision_is_not_a_failure_either(
    redis_client: aioredis.Redis,
) -> None:
    """放行本身也不是失败（失败只可能来自上游或超时，A9）。"""
    channel = _channel(upstream=30)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    decision = await gate.try_acquire(channel, slots=slots, request_id="r1")

    assert decision.counts_as_failure is False


def test_admission_decision_exposes_queue_position_when_known() -> None:
    """能算出前置请求数时给出位次（A5：显示「前面约 N 个请求」）。"""
    decision = AdmissionDecision(Outcome.QUEUED, position=7)

    assert decision.position == 7
    assert decision.counts_as_failure is False


def test_admission_decision_position_is_none_when_unknown() -> None:
    """算不出位次时是 None，由上层显示「正在排队」（A5 禁止编造百分比或秒数）。"""
    decision = AdmissionDecision(Outcome.QUEUED, position=None)

    assert decision.position is None


# ---------------------------------------------------------------------------
# A12：Redis 不可用时降级
# ---------------------------------------------------------------------------


async def test_gate_degrades_to_in_process_limit_when_redis_is_down() -> None:
    """Redis 挂了以后，准入闸降级到进程内保守上限而不是放行一切（A12「绝不裸奔」）。

    连一个不存在的端口。降级后 1 并发通道仍然只放 1 个 —— 这证明降级不是
    「关掉限流」，而是换一套更保守的计数。
    """
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1)
    try:
        gate = AdmissionGate(client=dead)
        channel = _channel(upstream=1)
        slots = channel_slots(channel, budget=64, total_weight=10)

        first = await gate.try_acquire(channel, slots=slots, request_id="r1")
        second = await gate.try_acquire(channel, slots=slots, request_id="r2")

        assert gate.degraded is True
        assert first.outcome is Outcome.ADMITTED
        assert second.outcome is Outcome.QUEUED
    finally:
        await dead.aclose()


async def test_degraded_in_process_budget_is_halved() -> None:
    """降级时进程内上限减半（A12 原文「并发上限减半」）。

    30 并发通道正常拿 24 个槽，降级后只给 12。
    """
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1)
    try:
        gate = AdmissionGate(client=dead)
        channel = _channel(upstream=30)
        slots = channel_slots(channel, budget=64, total_weight=10)
        assert slots == 24

        admitted = 0
        for i in range(30):
            decision = await gate.try_acquire(channel, slots=slots, request_id=f"r{i}")
            if decision.outcome is Outcome.ADMITTED:
                admitted += 1

        assert admitted == 12
    finally:
        await dead.aclose()


async def test_degradation_raises_an_alert_once() -> None:
    """降级会触发告警，且同一次故障只告警一次（A12「同时触发告警」）。

    只告警一次是必要的：Redis 挂掉期间每个请求都会走降级路径，若每次都告警，
    一次故障就是几百条日志 —— J3 的日志总量硬上限 3GB 会被自己吃掉，而 I18 的
    告警历史列表也会被同一条刷屏，真正的新告警反而看不见。
    """
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1)
    try:
        gate = AdmissionGate(client=dead)
        channel = _channel(upstream=30)
        slots = channel_slots(channel, budget=64, total_weight=10)

        await gate.try_acquire(channel, slots=slots, request_id="r1")
        await gate.try_acquire(channel, slots=slots, request_id="r2")

        alerts = gate.alerts
        assert len(alerts) == 1
        assert "redis" in alerts[0].reason.lower()
    finally:
        await dead.aclose()


async def test_alert_carries_a_recovery_signal() -> None:
    """告警记录带「是否已恢复」，供 I18 的告警历史列表展示。

    I18 明列告警历史的三列：时间、触发条件、**当前是否恢复**。
    """
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1)
    try:
        gate = AdmissionGate(client=dead)
        channel = _channel(upstream=30)
        slots = channel_slots(channel, budget=64, total_weight=10)

        await gate.try_acquire(channel, slots=slots, request_id="r1")

        alert = gate.alerts[0]
        assert alert.recovered is False
        assert alert.raised_at <= time.time()
    finally:
        await dead.aclose()


async def test_degraded_gate_does_not_retry_redis_on_every_request() -> None:
    """降级后的一段时间内不再逐请求重连 Redis（否则会放大故障）。

    这是实测出来的真缺陷：Redis 宕机时，若每个 ``try_acquire`` 都重新尝试连接
    并付满 ``socket_connect_timeout``，那么**每个 AI 请求都会白白阻塞数秒**。
    单 worker 下（PROJECT_OVERVIEW §2 的硬约束）这些阻塞是串行的，等于 Redis
    一挂，AI 面板就从「排队」变成「卡死」—— 而 A12 要的是「降级接管、不雪崩」。

    修法：降级后进入一段**静默期**，期内直接走进程内计数、完全不碰 Redis；
    静默期过了才试探一次。这里用「探针函数被调用的次数」来证明，而不是用
    ``sleep`` 去赌时间 —— 后者在慢机器上会 flaky。
    """
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1)
    try:
        gate = AdmissionGate(client=dead)
        channel = _channel(upstream=30)
        slots = channel_slots(channel, budget=64, total_weight=10)

        await gate.try_acquire(channel, slots=slots, request_id="r1")
        assert gate.degraded is True

        # 静默期内的后续请求必须**一次都不试探 Redis**。数 gate 自己的 probe_count
        # （它本就是 I18 想看的观测指标），而不是去 monkeypatch 客户端方法：
        # 后者数的是「哪个方法恰好被调用」，实现换一种写法就会假绿。
        before = gate.probe_count

        for i in range(2, 12):
            await gate.try_acquire(channel, slots=slots, request_id=f"r{i}")

        assert gate.probe_count == before
    finally:
        await dead.aclose()


async def test_degraded_gate_probes_redis_again_after_the_quiet_period() -> None:
    """静默期过后会重新试探 Redis，否则降级将永不自愈（A12 是降级不是弃疗）。

    与上一条配对：只测「不重试」会让实现可以偷懒成「降级后永远不碰 Redis」，
    那样 Redis 恢复了网关也回不来。两条一起才把行为夹住。
    """
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=1)
    try:
        # 静默期设成 0，等于「每次都试探」，用来证明试探路径真的会走。
        gate = AdmissionGate(client=dead, degraded_quiet_seconds=0.0)
        channel = _channel(upstream=30)
        slots = channel_slots(channel, budget=64, total_weight=10)

        await gate.try_acquire(channel, slots=slots, request_id="r1")
        first = gate.probe_count
        await gate.try_acquire(channel, slots=slots, request_id="r2")

        assert gate.probe_count > first
    finally:
        await dead.aclose()


# ---------------------------------------------------------------------------
# A5：队列位次（Redis list）
# ---------------------------------------------------------------------------


async def test_queue_position_counts_requests_ahead(
    redis_client: aioredis.Redis,
) -> None:
    """1 并发通道连排 3 个，第 2、3、4 个的位次分别是 0、1、2（A5「前面约 N 个请求」）。

    第 2 个请求前面有 1 个在跑，所以「前面约 1 个请求」→ position 语义是
    「排在我前面的请求数」，第一个排队者是 1（前面有 1 个在途的那个）。
    """
    channel = _channel(upstream=1)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    await gate.try_acquire(channel, slots=slots, request_id="running")
    second = await gate.try_acquire(channel, slots=slots, request_id="q1")
    third = await gate.try_acquire(channel, slots=slots, request_id="q2")
    fourth = await gate.try_acquire(channel, slots=slots, request_id="q3")

    assert second.position == 1
    assert third.position == 2
    assert fourth.position == 3


async def test_cancelled_queue_entry_frees_the_position(
    redis_client: aioredis.Redis,
) -> None:
    """K2 的「可取消按钮」：取消排队后位次要让出来，后面的人前移。

    不做这条的话，用户点了取消，队列里仍留着一个幽灵条目，后面所有人的位次
    永远多算一个 —— 而 A5 禁止编造数字，位次虚高就是编造。
    """
    channel = _channel(upstream=1)
    gate = _gate(redis_client)
    slots = channel_slots(channel, budget=64, total_weight=10)

    await gate.try_acquire(channel, slots=slots, request_id="running")
    await gate.try_acquire(channel, slots=slots, request_id="q1")
    third = await gate.try_acquire(channel, slots=slots, request_id="q2")
    assert third.position == 2

    await gate.cancel_queue(channel, request_id="q1")
    after = await gate.queue_position(channel, request_id="q2")

    assert after == 1
