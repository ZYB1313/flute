"""A3 熔断三态 + A7 的 queued 不触发熔断 + A8 的自动降档。

为什么 jitter 要可注入
--------------------
A3 要求「冷却按指数退避加倍并加随机 jitter」。随机数不可注入就没法断言：
测「加倍」会被 jitter 的抖动吃掉，测「有 jitter」又会 flaky。所以
:class:`CircuitBreaker` 收一个 ``rng`` 参数（默认 ``random.random``），测试传入
固定值的假 rng，两边都能钉死。

为什么失败率要有最小样本
----------------------
A3 的两个触发条件是「连续 3 次失败」**或**「60s 内失败率 > 50%」。后者若不限
样本量，那么窗口里只有 1 个请求且它失败了 → 失败率 100% > 50% → 立刻熔断。
一次网络抖动就把一条健康通道关掉，与「连续 3 次」这条规则自相矛盾（同一件事
一边要 3 次、一边要 1 次）。所以失败率维度带最小样本门槛，小样本只由「连续
失败」规则负责。这一条写进了假设清单。
"""

from __future__ import annotations

import time
import uuid

from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.breaker import (
    MIN_FAILURE_RATE_SAMPLES,
    BreakerState,
    CircuitBreaker,
    FailureKind,
)

#: 假 rng：恒返回 0，于是 jitter 为 0，冷却时长可精确断言。
_NO_JITTER = lambda: 0.0  # noqa: E731 - 一行假随机源，写成函数比 mock 更直白


def _channel(*, name: str = "ch", upstream: int = 30) -> ModelChannel:
    """造一个不落库的通道。

    Args:
        name: 通道名。
        upstream: 上游真实并发（A8 降档改的就是它）。

    Returns:
        ModelChannel: 瞬态实例，``id`` 已赋值。
    """
    channel = ModelChannel(
        name=name,
        model=name.lower(),
        upstream_max_concurrency=upstream,
        enabled=True,
        health_score=100,
    )
    channel.id = uuid.uuid4()
    return channel


def _breaker(**kwargs: object) -> CircuitBreaker:
    """造一个默认不抖动的熔断器。

    Args:
        **kwargs: 覆盖默认参数。

    Returns:
        CircuitBreaker: 测试用实例。
    """
    kwargs.setdefault("rng", _NO_JITTER)
    return CircuitBreaker(**kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 三态基本形状
# ---------------------------------------------------------------------------


def test_starts_closed() -> None:
    """新熔断器是 Closed（正常放行）。"""
    assert _breaker().state is BreakerState.CLOSED


def test_three_consecutive_failures_open_the_breaker() -> None:
    """连续 3 次失败进 Open（A3 原文的第一个触发条件）。"""
    breaker = _breaker()

    for _ in range(3):
        breaker.record_failure(FailureKind.UPSTREAM_5XX)

    assert breaker.state is BreakerState.OPEN


def test_two_failures_do_not_open_it() -> None:
    """只有 2 次失败不得熔断 —— 否则 A3 的「3」就成了装饰。"""
    breaker = _breaker()

    breaker.record_failure(FailureKind.UPSTREAM_5XX)
    breaker.record_failure(FailureKind.UPSTREAM_5XX)

    assert breaker.state is BreakerState.CLOSED


def test_a_success_resets_the_consecutive_count() -> None:
    """一次成功把连续计数清零，所以「连续」是真的连续。

    失败-成功-失败-失败 不得熔断：中间那次成功说明通道活着。若不清零，这条
    规则就退化成「累计 3 次」，一条偶尔抖动的通道迟早被误关。
    """
    breaker = _breaker()

    breaker.record_failure(FailureKind.UPSTREAM_5XX)
    breaker.record_failure(FailureKind.UPSTREAM_5XX)
    breaker.record_success()
    breaker.record_failure(FailureKind.UPSTREAM_5XX)
    breaker.record_failure(FailureKind.UPSTREAM_5XX)

    assert breaker.state is BreakerState.CLOSED


def test_open_breaker_refuses_requests() -> None:
    """Open 状态下不放行（A3：冷却期内不接请求）。"""
    breaker = _breaker()
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT)

    assert breaker.allow_request(now=time.time()) is False


def test_closed_breaker_allows_requests() -> None:
    """Closed 状态放行。"""
    assert _breaker().allow_request(now=time.time()) is True


# ---------------------------------------------------------------------------
# 失败率维度
# ---------------------------------------------------------------------------


def test_high_failure_rate_over_many_samples_opens_the_breaker() -> None:
    """60s 内失败率 > 50% 进 Open（A3 的第二个触发条件）。

    10 次里 6 次失败 = 60% > 50%。故意**交替**排列失败与成功，让「连续失败」
    永远到不了 3 —— 这样本条测试只能由失败率维度触发，证明两个条件是独立的
    「或」而不是只有一条在起作用。
    """
    breaker = _breaker()
    now = time.time()

    # 排成「两个失败 + 一个成功」循环：连续失败永远到不了 3，所以本条只能由
    # 失败率维度触发。11 个样本里 8 次失败 = 72% > 50%。
    pattern = ["F", "F", "S", "F", "F", "S", "F", "F", "S", "F", "F"]
    for mark in pattern:
        if mark == "F":
            breaker.record_failure(FailureKind.UPSTREAM_5XX, now=now)
        else:
            breaker.record_success(now=now)

    assert breaker.state is BreakerState.OPEN


def test_failure_rate_needs_a_minimum_sample_size() -> None:
    """窗口里样本太少时，失败率维度不触发（见模块 docstring）。

    构造「9 个样本、6 次失败 = 67% > 50%，但连续失败最多 2 次」：
    排成 ``F F S`` 循环，连续失败永远到不了 3，所以连续规则不触发；而 9 <
    :data:`MIN_FAILURE_RATE_SAMPLES`，失败率规则也不该触发。

    这个构造是刻意的：只有让**两条规则都不该触发**，才能证明最小样本门槛真的
    在挡。若门槛不存在，67% > 50% 会立刻熔断，本条就红。
    """
    breaker = _breaker()
    now = time.time()

    assert MIN_FAILURE_RATE_SAMPLES > 9
    for mark in ["F", "F", "S"] * 3:
        if mark == "F":
            breaker.record_failure(FailureKind.UPSTREAM_5XX, now=now)
        else:
            breaker.record_success(now=now)

    assert breaker.state is BreakerState.CLOSED


def test_failures_outside_the_window_are_forgotten() -> None:
    """60s 之前的失败不再计入失败率（A3 的窗口是滚动的，不是累计的）。

    构造（两段都不能单独触发熔断，合起来才会 —— 这样才真的在考「窗口滚动」）：

    * **窗口外**（300s 前）：``F F S`` × 3 = 9 个样本、6 次失败。连续失败最多
      2 次 → 连续规则不触发；9 < :data:`MIN_FAILURE_RATE_SAMPLES` → 失败率规则
      也不触发。
    * **窗口内**（现在）：``F S F S S`` = 5 个样本、2 次失败 → 40% < 50%，且
      5 < 10，两条规则都不触发。

    于是：**窗口正确滚动 → CLOSED**（只看窗口内那 5 条）。
    **窗口不滚动 → OPEN**（14 个样本、8 次失败 = 57% > 50% 且 ≥ 10）。

    先前那版构造（窗口外 21 个样本、14 次失败）是错的：它自己在记录过程中就凑够
    了 67% 的失败率，根本没走到「窗口内」那一步，测不到滚动。
    """
    breaker = _breaker()
    old = time.time() - 300
    now = time.time()

    for mark in ["F", "F", "S"] * 3:
        if mark == "F":
            breaker.record_failure(FailureKind.UPSTREAM_5XX, now=old)
        else:
            breaker.record_success(now=old)
    assert breaker.state is BreakerState.CLOSED, "窗口外的样本自己就触发了熔断，构造无效"

    for mark in ["F", "S", "F", "S", "S"]:
        if mark == "F":
            breaker.record_failure(FailureKind.UPSTREAM_5XX, now=now)
        else:
            breaker.record_success(now=now)

    assert breaker.state is BreakerState.CLOSED


# ---------------------------------------------------------------------------
# A7：queued 与本地预判绝不计入失败
# ---------------------------------------------------------------------------


def test_local_queued_rejection_never_counts_as_a_failure() -> None:
    """本地预判拦下（queued）不计入失败率、不触发熔断（A7 + 门禁 7）。

    这是本阶段最重要的一条：没有它，网关的**自我限流**会污染**自己的**熔断率，
    高峰期会把自己关掉。门禁 7 直接断言「queued 未计入失败率、未触发熔断」。
    """
    breaker = _breaker()

    for _ in range(50):
        breaker.record_failure(FailureKind.LOCAL_QUEUED)

    assert breaker.state is BreakerState.CLOSED
    assert breaker.failure_count == 0


def test_local_queued_does_not_reset_the_consecutive_count_either() -> None:
    """queued 也不打断「连续失败」—— 它根本不是一次上游交互。

    若把 queued 当成功处理，那么「失败-排队-失败-排队-失败」就永远凑不满连续 3
    次，熔断器在最该生效的过载场景下反而失效。
    """
    breaker = _breaker()

    breaker.record_failure(FailureKind.UPSTREAM_5XX)
    breaker.record_failure(FailureKind.LOCAL_QUEUED)
    breaker.record_failure(FailureKind.UPSTREAM_5XX)
    breaker.record_failure(FailureKind.LOCAL_QUEUED)
    breaker.record_failure(FailureKind.UPSTREAM_5XX)

    assert breaker.state is BreakerState.OPEN


def test_upstream_429_counts_as_a_failure_but_is_tracked_separately() -> None:
    """上游 429 计入失败（A7 明写它与本地预判不同），且被单独记数供 A8 用。

    上游 429 意味着我们**猜错了上游能力**，A8 要据此降档，所以它必须与 5xx /
    超时区分开 —— 混在一起就无从判断该降哪个维度的数。
    """
    breaker = _breaker()

    breaker.record_failure(FailureKind.UPSTREAM_429)

    assert breaker.state is BreakerState.CLOSED
    assert breaker.rate_limited_count == 1
    assert breaker.failure_count == 1


# ---------------------------------------------------------------------------
# Half-Open：只放 1 个试探请求
# ---------------------------------------------------------------------------


def test_cooldown_expiry_moves_to_half_open() -> None:
    """冷却到期后进 Half-Open（A3 的三态）。"""
    breaker = _breaker(cooldown_seconds=60.0)
    now = time.time()
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now)

    assert breaker.state is BreakerState.OPEN
    assert breaker.allow_request(now=now + 61.0) is True
    assert breaker.state is BreakerState.HALF_OPEN


def test_half_open_admits_exactly_one_probe() -> None:
    """Half-Open 只放 1 个试探请求（A3 原文）。

    放多了等于用真实用户流量去试探一条已知有问题的通道，失败面直接扩大。
    """
    breaker = _breaker(cooldown_seconds=60.0)
    now = time.time()
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now)

    later = now + 61.0
    first = breaker.allow_request(now=later)
    second = breaker.allow_request(now=later)
    third = breaker.allow_request(now=later)

    assert first is True
    assert second is False
    assert third is False


def test_half_open_success_closes_the_breaker() -> None:
    """试探成功 → 回 Closed 并清零计数。"""
    breaker = _breaker(cooldown_seconds=60.0)
    now = time.time()
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now)
    breaker.allow_request(now=now + 61.0)

    breaker.record_success(now=now + 62.0)

    assert breaker.state is BreakerState.CLOSED
    assert breaker.failure_count == 0


def test_a_lost_half_open_probe_does_not_lock_the_channel_forever() -> None:
    """试探请求有去无回时，Half-Open 必须能自己解开。

    uvicorn 只有 1 个 worker（PROJECT_OVERVIEW §2）。若这个唯一的试探请求被
    硬中断 —— 进程收到 SIGKILL、或客户端断连导致 ``finally`` 没跑到 ——
    它的成败永远不会上报。此时状态停在 Half-Open 且「试探名额已用掉」，
    ``allow_request`` 会**永远**返回 False：这条通道从此彻底停用，而日志里
    一行报错都没有。

    所以试探名额带租约：超过租约仍无结论就重新开放试探。这与 A6 在途计数的
    租约是同一个理由（进程崩溃不会执行清理），只是这里漏掉的后果更严重 ——
    在途槽漏了会 429，试探名额漏了会永久停摆。
    """
    breaker = _breaker(cooldown_seconds=60.0, probe_lease_seconds=30.0)
    now = time.time()
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now)

    half_open_at = now + 61.0
    assert breaker.allow_request(now=half_open_at) is True
    assert breaker.state is BreakerState.HALF_OPEN
    # 试探请求「失踪」：不上报成败。名额仍被占用。
    assert breaker.allow_request(now=half_open_at + 1) is False

    # 超过租约后必须重新开放试探，而不是永久卡死。
    assert breaker.allow_request(now=half_open_at + 31.0) is True


def test_a_completed_probe_releases_the_lease_immediately() -> None:
    """试探请求正常上报后立刻释放名额，不必等租约到期。

    与上一条配对：只测「租约会过期」会让实现可以偷懒成「干脆每次都说名额可用」，
    那 Half-Open 就退化成了 Closed。两条一起才夹住行为。
    """
    breaker = _breaker(cooldown_seconds=60.0, probe_lease_seconds=30.0)
    now = time.time()
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now)

    half_open_at = now + 61.0
    assert breaker.allow_request(now=half_open_at) is True
    # 试探失败并已上报 → 回 Open，名额随之释放。
    breaker.record_failure(FailureKind.TIMEOUT, now=half_open_at + 1)
    assert breaker.state is BreakerState.OPEN
    assert breaker.allow_request(now=half_open_at + 2) is False


# ---------------------------------------------------------------------------
# 只读可用性查询（供路由排序用）
# ---------------------------------------------------------------------------


def test_can_accept_reports_availability_without_touching_the_state() -> None:
    """``can_accept`` 只读：报告能否接请求，且**不推进状态、不占试探名额**。

    路由排序（A11）要按可用性过滤通道，而 :meth:`allow_request` 是有副作用的 ——
    它会把 OPEN 推进到 HALF_OPEN 并占用那唯一的试探名额。排序时若用它，那些
    「排进候选但最终没被选中」的通道会白白烧掉试探名额，A3 的「只放 1 个试探」
    就名存实亡，且真正的试探永远发不出去。

    所以必须有一个只读版本。这条断言它的**无副作用**，比断言返回值更重要：
    返回值对了但有副作用，功能测试全绿，生产里表现为「熔断的通道永远恢复不了」。
    """
    breaker = _breaker(cooldown_seconds=60.0)
    now = time.time()
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now)
    assert breaker.state is BreakerState.OPEN

    # 冷却已过：can_accept 说「能」，但状态必须原封不动。
    assert breaker.can_accept(now=now + 61.0) is True
    assert breaker.state is BreakerState.OPEN

    # 名额也没被占：真正的试探仍能被放出去。
    assert breaker.allow_request(now=now + 61.0) is True


def test_can_accept_refuses_during_cooldown() -> None:
    """冷却未到时 ``can_accept`` 报「不能」。"""
    breaker = _breaker(cooldown_seconds=60.0)
    now = time.time()
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now)

    assert breaker.can_accept(now=now + 10.0) is False


def test_can_accept_refuses_while_the_probe_is_in_flight() -> None:
    """试探请求正在跑时 ``can_accept`` 报「不能」（A3：只放 1 个试探）。"""
    breaker = _breaker(cooldown_seconds=60.0)
    now = time.time()
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now)
    assert breaker.allow_request(now=now + 61.0) is True

    assert breaker.state is BreakerState.HALF_OPEN
    assert breaker.can_accept(now=now + 62.0) is False


def test_can_accept_accepts_a_closed_breaker() -> None:
    """Closed 状态下 ``can_accept`` 报「能」。"""
    assert _breaker().can_accept(now=time.time()) is True


def test_half_open_failure_reopens_with_a_longer_cooldown() -> None:
    """试探失败 → 回 Open，且冷却**加倍**（A3 的指数退避）。"""
    breaker = _breaker(cooldown_seconds=60.0)
    now = time.time()
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now)
    breaker.allow_request(now=now + 61.0)

    breaker.record_failure(FailureKind.TIMEOUT, now=now + 62.0)

    assert breaker.state is BreakerState.OPEN
    # 基础 60s，一次退避后 120s。
    assert breaker.cooldown_remaining(now=now + 62.0) == 120.0


def test_cooldown_doubles_repeatedly() -> None:
    """连续试探失败，冷却按 60 → 120 → 240 加倍（指数退避）。"""
    breaker = _breaker(cooldown_seconds=60.0)
    now = time.time()
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now)
    durations = [breaker.cooldown_remaining(now=now)]

    for attempt in range(2):
        probe_at = now + 61.0 + attempt * 300
        breaker.allow_request(now=probe_at)
        breaker.record_failure(FailureKind.TIMEOUT, now=probe_at + 1)
        durations.append(breaker.cooldown_remaining(now=probe_at + 1))

    assert durations == [60.0, 120.0, 240.0]


def test_cooldown_has_an_upper_bound() -> None:
    """冷却有上限，不会退避到天荒地老（否则一次故障永久停用一条通道）。

    A3 没写上限，但「指数退避」不设顶的后果是：几十次退避后冷却长到运营都忘了
    这条通道存在。上限值写进假设清单。
    """
    breaker = _breaker(cooldown_seconds=60.0, max_cooldown_seconds=480.0)
    now = time.time()
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now)

    for attempt in range(10):
        probe_at = now + 1000.0 * (attempt + 1)
        breaker.allow_request(now=probe_at)
        breaker.record_failure(FailureKind.TIMEOUT, now=probe_at + 1)

    assert breaker.cooldown_remaining(now=probe_at + 1) == 480.0


def test_jitter_is_applied_when_the_rng_returns_a_value() -> None:
    """jitter 真的会加到冷却上（A3 原文「加随机 jitter」）。

    rng 恒返回 1.0 时抖动取到最大。若实现忘了乘 jitter，这条会红。
    """
    always_max = CircuitBreaker(cooldown_seconds=60.0, rng=lambda: 1.0, jitter_ratio=0.2)
    now = time.time()
    for _ in range(3):
        always_max.record_failure(FailureKind.TIMEOUT, now=now)

    # 60 + 60 × 0.2 × 1.0 = 72
    assert always_max.cooldown_remaining(now=now) == 72.0


def test_jitter_spreads_simultaneous_openings() -> None:
    """两个同时熔断的通道，冷却时刻因 jitter 而不同（这才是 jitter 的目的）。

    没有 jitter，多条通道会在同一秒同时 Half-Open，一起把试探流量打向上游 ——
    这正是惊群。
    """
    a = CircuitBreaker(cooldown_seconds=60.0, rng=lambda: 0.1, jitter_ratio=0.2)
    b = CircuitBreaker(cooldown_seconds=60.0, rng=lambda: 0.9, jitter_ratio=0.2)
    now = time.time()
    for breaker in (a, b):
        for _ in range(3):
            breaker.record_failure(FailureKind.TIMEOUT, now=now)

    assert a.cooldown_remaining(now=now) != b.cooldown_remaining(now=now)


def test_recovery_resets_the_backoff() -> None:
    """通道恢复后退避倍数清零，下次熔断从基础冷却重新开始。

    否则一条曾经故障过、现已稳定运行数月的通道，会因为历史上退避过几次而
    在下一次抖动时直接冷却几百秒。
    """
    breaker = _breaker(cooldown_seconds=60.0)
    now = time.time()
    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now)
    assert breaker.cooldown_remaining(now=now) == 60.0

    breaker.allow_request(now=now + 61.0)
    breaker.record_success(now=now + 62.0)

    for _ in range(3):
        breaker.record_failure(FailureKind.TIMEOUT, now=now + 200)
    assert breaker.cooldown_remaining(now=now + 200) == 60.0


# ---------------------------------------------------------------------------
# 健康分（I16 的展示列）
# ---------------------------------------------------------------------------


def test_health_score_starts_at_one_hundred() -> None:
    """健康分初始 100（与 model_channels 的 server_default 一致）。"""
    assert _breaker().health_score == 100


def test_health_score_drops_on_failure_and_recovers_on_success() -> None:
    """失败扣分、成功回补，且恒在 0-100 之间。"""
    breaker = _breaker()

    breaker.record_failure(FailureKind.UPSTREAM_5XX)
    after_failure = breaker.health_score
    assert after_failure < 100

    for _ in range(200):
        breaker.record_success()
    assert breaker.health_score == 100

    for _ in range(200):
        breaker.record_failure(FailureKind.UPSTREAM_5XX)
    assert breaker.health_score == 0


def test_queued_does_not_lower_the_health_score() -> None:
    """本地排队不扣健康分（A7 的延伸：queued 在 I16 的表里也不该看起来像故障）。"""
    breaker = _breaker()

    for _ in range(50):
        breaker.record_failure(FailureKind.LOCAL_QUEUED)

    assert breaker.health_score == 100


# ---------------------------------------------------------------------------
# A8：实测 429 自动降档
# ---------------------------------------------------------------------------


def test_real_429_downgrades_the_channels_declared_concurrency() -> None:
    """首次探测到真实 429 就把上游能力降档（A8 原文）。

    A8 说「以首次探测到的真实 429 行为为准自动降档」：数据库里写的
    ``upstream_max_concurrency`` 是我们**以为**的能力，上游用 429 告诉我们猜错了，
    那就以事实为准。
    """
    channel = _channel(upstream=30)
    breaker = _breaker()

    downgraded = breaker.downgrade_on_429(channel)

    assert downgraded < 30
    assert downgraded >= 1


def test_downgrade_never_reaches_zero() -> None:
    """反复降档也至少保留 1，否则通道被永久关闭而无人知晓。

    A8 的自愈路径要的是「改小数字 + 提示运营去后台改数」，不是悄悄停用。
    """
    channel = _channel(upstream=1)
    breaker = _breaker()

    for _ in range(10):
        value = breaker.downgrade_on_429(channel)
        channel.upstream_max_concurrency = value

    assert channel.upstream_max_concurrency == 1


def test_repeated_429_at_the_same_level_is_reported_once() -> None:
    """同一档位反复收到 429 只提示一次（A8「写日志提示我到后台改数」）。

    两次调用之间通道值没有落库（``downgrade_on_429`` 只**算**出新值、由调用方
    持久化），所以两次看到的是同一个档位 30 → 24。同一个转变记两条日志毫无信息
    量，而一次配额故障会连着来几十个 429 —— 逐条打提示的话，运营看到第一条就会
    忽略后面的，与 A12 告警只记一次是同一个理由。
    """
    channel = _channel(upstream=30)
    breaker = _breaker()

    first = breaker.downgrade_on_429(channel)
    second = breaker.downgrade_on_429(channel)

    assert first == 24
    assert second == first
    notices = breaker.downgrade_notices
    assert len(notices) == 1
    assert "30" in notices[0]
    assert "24" in notices[0]


def test_a_further_downgrade_is_reported_again() -> None:
    """降到新档位时要再提示一次 —— 去重是按档位，不是永久闭嘴。

    与上一条配对：只测「同一档位只报一次」会让实现可以偷懒成「一辈子只报一次」，
    那通道从 30 一路降到 1 的过程中运营只会看到第一档，后面的全靠猜。
    """
    channel = _channel(upstream=30)
    breaker = _breaker()

    channel.upstream_max_concurrency = breaker.downgrade_on_429(channel)  # 30 → 24
    channel.upstream_max_concurrency = breaker.downgrade_on_429(channel)  # 24 → 19

    # floor(24 × 0.8) = floor(19.2) = 19
    assert channel.upstream_max_concurrency == 19
    assert len(breaker.downgrade_notices) == 2


def test_a_channel_at_minimum_concurrency_stops_downgrading() -> None:
    """已在最低档（1）时再收到 429 不再降档，但仍要记录。

    429 在 1 并发下仍出现，说明问题不在并发维度（可能是 rpm/tpm 或账号被封），
    继续降档没有意义，但运营必须知道 —— 所以记 notice 而不改数字。
    """
    channel = _channel(upstream=1)
    breaker = _breaker()

    value = breaker.downgrade_on_429(channel)

    assert value == 1
    assert len(breaker.downgrade_notices) == 1
