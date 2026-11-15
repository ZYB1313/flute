"""A5 双层舱壁的容量计算（纯函数层，不碰 Redis 与数据库）。

为什么单独一个测试文件
--------------------
A5 的公式是本阶段所有并发行为的根：每通道槽算错，A6 的在途维度就跟着错，
门禁 7（1 并发通道连发 3 条、上游 0 个 429）会直接崩。而它是纯函数，可以用
真实 ORM 对象（不落库）在毫秒内测完，不需要容器。

被钉住的既有事实
--------------
P1-1 交接文档第 4 节写着「上游侧槽位和 = 25」。那是按 A4 的两行种子数据
（GLM-4.7-Flash 1 并发、GLM-4-Flash-250414 30 并发，weight 各 10）算出来的：

    floor(min(1  × 0.8, 32)) → floor(0.8) → 0 → 下限 1 → **1**
    floor(min(30 × 0.8, 32)) → floor(24.0)          → **24**
                                                            合计 **25**

``test_seed_channels_global_valve_matches_the_p1_1_record`` 把这个数字钉死。
谁改了公式让全局阀不再是 25，那条测试会立刻红。
"""

from __future__ import annotations

from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.capacity import (
    DEFAULT_CONCURRENCY_BUDGET,
    channel_slots,
    effective_budget,
    global_valve,
)

#: A4 种子的两行。数值与迁移 0010 里的 ``_A4_SEED`` 逐字一致。
_SEED_FLASH_47 = ("GLM-4.7-Flash", 1)
_SEED_FLASH_250414 = ("GLM-4-Flash-250414", 30)


def _channel(
    name: str,
    *,
    upstream: int,
    weight: int = 10,
    enabled: bool = True,
) -> ModelChannel:
    """造一个不落库的通道对象。

    只填容量公式真正读到的列。``ModelChannel`` 的其余列有 Python 侧 default，
    那是 INSERT 时才应用的，瞬态实例上不设也不影响本模块 —— 这正好证明容量
    计算没有偷偷依赖别的列。

    Args:
        name: 通道名。
        upstream: ``upstream_max_concurrency``。
        weight: 权重。
        enabled: 是否启用。

    Returns:
        ModelChannel: 瞬态实例。
    """
    return ModelChannel(
        name=name,
        model=name.lower(),
        upstream_max_concurrency=upstream,
        weight=weight,
        enabled=enabled,
    )


def _seed_channels() -> list[ModelChannel]:
    """A4 的两行种子通道。

    Returns:
        list[ModelChannel]: 两行，weight 均为 10（与迁移 0010 一致）。
    """
    return [
        _channel(_SEED_FLASH_47[0], upstream=_SEED_FLASH_47[1]),
        _channel(_SEED_FLASH_250414[0], upstream=_SEED_FLASH_250414[1]),
    ]


# ---------------------------------------------------------------------------
# 每通道槽
# ---------------------------------------------------------------------------


def test_one_concurrency_channel_gets_exactly_one_slot() -> None:
    """1 并发的通道拿到 1 个槽（A5 的下限 1，A6 的拒绝条件因此成立）。

    ``floor(1 × 0.8) = 0``，若没有下限 1，这条通道会算出 0 个槽 —— 它永远不会
    被选中，费曼与命题模式（A11 优先它）直接无法工作。
    """
    channel = _channel("GLM-4.7-Flash", upstream=1)

    assert channel_slots(channel, budget=DEFAULT_CONCURRENCY_BUDGET, total_weight=20) == 1


def test_thirty_concurrency_channel_takes_eighty_percent() -> None:
    """30 并发的通道拿 24 个槽 = floor(30 × 0.8)。

    A5 的 0.8 就是这 20% 余量：宁可少用也不要吃上游的 429。
    """
    channel = _channel("GLM-4-Flash-250414", upstream=30)

    assert channel_slots(channel, budget=DEFAULT_CONCURRENCY_BUDGET, total_weight=20) == 24


def test_weight_quota_caps_a_channel_below_its_upstream_ability() -> None:
    """weight 额度比上游能力小时，槽数由 weight 额度决定（min 的另一半生效）。

    预算 8、两通道等权 → 各分 4。上游 30 并发也只能拿 4 个槽。
    没有这条，A5 公式里的 min() 就只有一半在起作用，等于白写。
    """
    channel = _channel("GLM-4-Flash-250414", upstream=30)

    assert channel_slots(channel, budget=8, total_weight=20) == 4


def test_zero_weight_channel_still_gets_the_floor_of_one() -> None:
    """weight=0 的通道不会算出 0 个槽。

    运营在 I16 把 weight 填成 0 想「暂停但不禁用」时，公式不得让通道彻底消失
    且无声无息 —— 下限 1 让它仍可用，同时 enabled 开关才是正式的停用手段。
    """
    channel = _channel("odd", upstream=30, weight=0)

    assert channel_slots(channel, budget=DEFAULT_CONCURRENCY_BUDGET, total_weight=10) == 1


def test_slots_never_exceed_upstream_ability_even_with_a_huge_budget() -> None:
    """预算再大也不能突破上游真实能力（A4：数值来自官方，A5：min 封顶）。

    这是 429 的根源防线：预算是运营拍的，上游能力是客观事实，事实必须赢。
    """
    channel = _channel("GLM-4-Flash-250414", upstream=30)

    assert channel_slots(channel, budget=10_000, total_weight=10) == 24


def test_fractional_eighty_percent_floors_down() -> None:
    """非整数一律向下取整，不四舍五入。

    上游 7 并发 → 5.6 → **5** 而不是 6。向上取整意味着有 1/7 的概率超出上游
    能力，而 A5 的原话是「任何时刻在途请求数必须小于等于各通道能力之和，
    否则 429 是你自己造成的」。
    """
    channel = _channel("seven", upstream=7)

    assert channel_slots(channel, budget=DEFAULT_CONCURRENCY_BUDGET, total_weight=10) == 5


# ---------------------------------------------------------------------------
# 全局阀（A5：动态求和，不是固定值）
# ---------------------------------------------------------------------------


def test_seed_channels_global_valve_matches_the_p1_1_record() -> None:
    """A4 两行种子算出的全局阀 = 25，与 P1-1 交接文档记录的数字一致。

    这条是整个公式的「已知正确答案」校验：1 + 24 = 25。
    """
    assert global_valve(_seed_channels()) == 25


def test_global_valve_ignores_disabled_channels() -> None:
    """关掉一行自动收紧全局阀（A5 原文）。

    只留 30 并发那行 → 24，而不是仍然 25。
    """
    channels = _seed_channels()
    channels[0].enabled = False

    assert global_valve(channels) == 24


def test_global_valve_grows_when_a_channel_is_added() -> None:
    """加一行通道自动放宽全局阀（A5 原文）。

    A13 要求「后期加付费模型只是加一行、不改代码」—— 全局阀必须跟着涨，
    否则新通道的容量永远被旧的固定阀吃掉。
    """
    channels = _seed_channels()
    baseline = global_valve(channels)

    channels.append(_channel("paid-extra", upstream=10, weight=0))

    assert global_valve(channels) == baseline + 1


def test_global_valve_of_no_usable_channel_is_zero() -> None:
    """一行都没有时全局阀为 0，而不是某个兜底正数。

    0 才能让上层如实得出「无可用通道 → 降级拒答」（A11），任何兜底值都会
    让网关对着空通道表裸奔。
    """
    assert global_valve([]) == 0
    assert global_valve([_channel("off", upstream=30, enabled=False)]) == 0


def test_weight_is_renormalised_after_a_channel_is_disabled() -> None:
    """禁用一行后，剩下的通道按新的总权重重新分配额度。

    三行等权、预算 30：全开时每行分 10；禁用一行后另两行各分 15。
    若仍用旧的总权重 30 去除，剩两行只能各拿 10，预算凭空少用 1/3 ——
    这正是 A5「删一行自动收紧」要收紧的对象是**上游能力**、而不是自己的预算。
    """
    channels = [
        _channel("a", upstream=100, weight=10),
        _channel("b", upstream=100, weight=10),
        _channel("c", upstream=100, weight=10),
    ]
    assert global_valve(channels, budget=30) == 30

    channels[2].enabled = False

    assert global_valve(channels, budget=30) == 30


# ---------------------------------------------------------------------------
# A12 Redis 不可用时的保守预算
# ---------------------------------------------------------------------------


def test_degraded_budget_is_halved() -> None:
    """Redis 不可用时并发上限减半（A12 原文「并发上限减半」）。"""
    assert effective_budget(64, degraded=True) == 32


def test_degraded_budget_never_reaches_zero() -> None:
    """减半后仍至少为 1，否则降级等于全站停摆。

    A12 的原话是「绝不裸奔」，裸奔的反面是保守，不是关停。预算 1 减半得 0
    会让全局阀变 0、所有请求被拒 —— 那不是降级，那是故障。
    """
    assert effective_budget(1, degraded=True) == 1


def test_healthy_budget_is_unchanged() -> None:
    """Redis 正常时预算原样使用。"""
    assert effective_budget(64, degraded=False) == 64


def test_degradation_actually_tightens_the_seed_valve() -> None:
    """降级真的会收紧种子通道的全局阀（把上面三层串起来的端到端断言）。

    只测 ``effective_budget`` 减半是不够的：得证明减半**传导**到了阀值上，
    否则「降级」可能只是一个被算出来却没人用的数字。
    """
    healthy = global_valve(_seed_channels())
    degraded = global_valve(_seed_channels(), degraded=True)

    assert degraded < healthy
