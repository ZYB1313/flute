"""A5 bulkhead capacity maths: per-channel slots and the dynamic global valve.

公式（A5 原文，逐字对应）
------------------------
::

    每通道槽 = min(upstream_max_concurrency × 0.8, 按 weight 分配的额度)，取整且下限 1
    全局阀   = 所有 enabled 通道槽位之和（动态计算，不是固定值）

「按 weight 分配的额度」在 A5 里没有展开，本模块取的解释是
``budget × weight / 所有 enabled 通道的 weight 之和``，其中 ``budget`` 是站点自己
愿意同时打开的并发数（A13：走环境变量，不改代码可调）。

为什么必须有这个解释
------------------
A5 说全局阀「不是固定值」，那 weight 就一定要跟某个总量去分配，否则「按 weight
分配的额度」无从计算。两种候选：

* **候选 A（本模块采用）**：额度 = ``budget × weight / Σweight``，``budget`` 来自
  环境变量。全局阀 = Σ min(上游能力 × 0.8, 额度)。
* 候选 B：额度 = ``Σ上游能力 × weight / Σweight``（用上游能力总和当预算）。

选 A 的理由是它让 A5 的两句话同时成立且互不打架：

1. 「加一行通道自动放宽、删一行自动收紧」—— 删掉一行后 Σweight 变小，剩下的
   通道**分得更多**额度，于是阀值只被那条通道自己的上游能力（× 0.8）压住。
   在候选 B 下删一行会同时缩小预算，出现「删一行反而把留下的通道也勒紧」的
   反直觉结果。
2. 「任何时刻在途请求数必须小于等于各通道能力之和」—— A 里 ``budget`` 是运营
   拍的意图值，``min()`` 用上游客观能力封顶，事实永远赢。

对 A4 的两行种子数据（1 并发 / 30 并发，weight 各 10），A 算出 ``1 + 24 = 25``，
与 P1-1 交接文档第 4 节记录的「上游侧槽位和 = 25」逐字一致。这不是巧合验证，
而是本模块选 A 的依据之一：既有事实已经用这个口径写过账。

取整方向：一律向下
----------------
``floor`` 而非四舍五入。上游 7 并发 → ``5.6`` → **5**。向上取整意味着有 1/7 的
概率让在途数超过上游能力，而 A5 明写那种 429「是你自己造成的」。

下限 1 的两个后果
---------------
``max(1, ...)`` 让 ``floor(1 × 0.8) = 0`` 的 1 并发通道仍能工作（否则 A11 优先
路由的 GLM-4.7-Flash 会永远选不中，费曼与命题直接瘫痪），也让 ``weight = 0`` 的
通道不至于无声消失。正式的停用手段是 ``enabled`` 开关（I16 的三个可操作项之
一），不是把 weight 填 0。

A12 的降级
----------
Redis 不可用时并发预算减半，但**至少为 1**。A12 的原话是「绝不裸奔」，裸奔的
反面是保守，不是关停 —— 预算变 0 会让全局阀变 0、所有请求被拒，那是故障不是
降级。
"""

from __future__ import annotations

import math

from app.models.ai_channel import ModelChannel

__all__ = [
    "DEFAULT_CONCURRENCY_BUDGET",
    "UPSTREAM_SAFETY_RATIO",
    "channel_slots",
    "effective_budget",
    "global_valve",
]

#: 站点默认愿意同时打开的并发数。A13 要求可线上调整，所以这只是**默认值**，
#: 真正的取值来自 ``Settings.ai_gateway_concurrency_budget``（见 :mod:`app.core.config`）。
#:
#: 64 的依据：PROJECT_OVERVIEW §7 说「常态同时问 AI 的人不超过 5 个」，而 A4 两行
#: 种子的上游能力合计才 31。64 足够宽，让 ``min()`` 在常态下总是由**上游能力**
#: 封顶而不是由预算封顶 —— 这正是 A5「在途数必须小于等于各通道能力之和」想要的
#: 生效方向。设小了反而会让 weight 额度成为瓶颈，把上游能力白白浪费。
DEFAULT_CONCURRENCY_BUDGET: int = 64

#: A5 的 0.8。留 20% 余量，与 A6 三维预判要求的余量是同一个数、同一个理由：
#: 宁可少用也不要吃上游的 429 —— 上游 429 会计入失败率并触发熔断（A3/A7），
#: 等于用自己的乐观把自己关掉。
UPSTREAM_SAFETY_RATIO: float = 0.8

#: A12 降级时预算减半。
_DEGRADED_DIVISOR: int = 2


def channel_slots(channel: ModelChannel, *, budget: int, total_weight: int) -> int:
    """Return how many concurrent requests one channel may hold (A5).

    Args:
        channel: 通道行。只读 ``upstream_max_concurrency`` 与 ``weight`` 两列。
        budget: 站点侧并发预算（已按 A12 降级处理过，见 :func:`effective_budget`）。
        total_weight: **所有 enabled 通道**的 weight 之和。传进来而不是在函数内
            重算，是为了让调用方一次求和、多次复用（每请求都要算，A5 的热路径）。

    Returns:
        int: 槽位数，恒 ``>= 1``。
    """
    # total_weight <= 0 时不给任何额度：全部通道 weight 都是 0 是运营的配置错误，
    # 此时靠下面的下限 1 让每条通道仍可用，而不是抛 ZeroDivisionError 把请求打挂。
    quota = (budget * channel.weight) / total_weight if total_weight > 0 else 0.0
    upstream_cap = channel.upstream_max_concurrency * UPSTREAM_SAFETY_RATIO
    # floor 向下取整 + 下限 1，两者都是 A5 的原话，见模块 docstring。
    return max(1, math.floor(min(upstream_cap, quota)))


def effective_budget(budget: int, *, degraded: bool) -> int:
    """Halve the concurrency budget while Redis is unavailable (A12).

    Args:
        budget: 正常预算。
        degraded: Redis 是否不可用。

    Returns:
        int: 生效预算。降级时为一半，但恒 ``>= 1``。
    """
    if not degraded:
        return budget
    return max(1, budget // _DEGRADED_DIVISOR)


def global_valve(
    channels: list[ModelChannel],
    *,
    budget: int = DEFAULT_CONCURRENCY_BUDGET,
    degraded: bool = False,
    memory_cap: int | None = None,
) -> int:
    """Sum the slots of every enabled channel: the dynamic global valve (A5).

    「动态」的意思是它**不是**一个存在某处的数字，而是每次由当前 enabled 通道集
    算出来。I16 加一行它自动放宽、关掉一行自动收紧，无需改代码也无需改配置 ——
    这正是 A5 与 A13 合起来要的效果。

    Args:
        channels: 候选通道行。``enabled=False`` 的会被忽略，且**不参与** weight
            归一化（否则禁用一行会连累留下的通道分得更少，见模块 docstring）。
        budget: 站点侧并发预算。
        degraded: Redis 是否不可用（A12）。
        memory_cap: J7 内存降级时的**硬上限**（可用内存 < 150MB 时传 2）。
            与 ``degraded`` 是两回事：A12 减半防的是「算不准在途数」，
            J7 硬上限防的是 OOM —— 64 减半还有 32，在 150MB 里照样会被 OOM kill。
            两者同时生效时自然取更严的那个（先减半再封顶）。

    Returns:
        int: 全局阀。没有可用通道时为 ``0``，让上层如实得出「降级拒答」（A11），
        而不是拿一个兜底正数对着空通道表裸奔。
    """
    enabled = [channel for channel in channels if channel.enabled]
    if not enabled:
        return 0
    total_weight = sum(channel.weight for channel in enabled)
    active_budget = effective_budget(budget, degraded=degraded)
    valve = sum(
        channel_slots(channel, budget=active_budget, total_weight=total_weight)
        for channel in enabled
    )
    if memory_cap is not None:
        # min 而不是赋值：上游本来只够 1 时，cap=2 不该把它抬到 2。
        # 上限的语义是「最多」，永远只能收紧。
        return min(valve, max(0, memory_cap))
    return valve
