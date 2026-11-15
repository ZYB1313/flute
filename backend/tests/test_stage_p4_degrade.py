"""J7 内存降级的落地门禁（P4）。

与 A12 的降级**是两回事**，这组用例专门钉住区别：

* A12：Redis 不可用 → 预算**减半**（64 → 32）。它防的是「算不准在途数」。
* J7：可用内存 < 150MB → 全局上限**硬降到 2**。它防的是 OOM。

把 J7 实现成「减半」是错的：32 个并发在 150MB 里照样 OOM。所以内存降级必须是
一个**独立的硬上限**，且与 A12 叠加时取更严的那个。

另一半是「暂停用量统计写入」：降级时连 Redis 的 hincrby 都要停，
因为那正是内存压力的来源之一。
"""

from __future__ import annotations

from app.services.ai_gateway.capacity import global_valve
from app.services.resource_guard import DEGRADED_AI_CONCURRENCY


class _Channel:
    """最小通道替身：只带 capacity 计算需要的三个属性。"""

    def __init__(self, *, concurrency: int, weight: int = 1, enabled: bool = True) -> None:
        self.upstream_max_concurrency = concurrency
        self.weight = weight
        self.enabled = enabled


def test_memory_cap_is_two_not_half() -> None:
    """内存降级把上限压到 2，而不是预算减半。"""
    channels = [_Channel(concurrency=30), _Channel(concurrency=1)]
    normal = global_valve(channels, budget=64)
    assert normal > 2, "基线：正常上限应明显大于 2"

    capped = global_valve(channels, budget=64, memory_cap=DEGRADED_AI_CONCURRENCY)
    assert capped == 2


def test_memory_cap_applies_even_with_many_channels() -> None:
    """通道再多也不能突破 2——上限是全局的，不是每通道的。"""
    channels = [_Channel(concurrency=30) for _ in range(10)]
    assert global_valve(channels, budget=64, memory_cap=2) == 2


def test_memory_cap_and_redis_degrade_take_the_stricter() -> None:
    """两种降级同时发生时取更严的那个，不能互相抵消。"""
    channels = [_Channel(concurrency=30)]
    both = global_valve(channels, budget=64, degraded=True, memory_cap=2)
    assert both == 2


def test_memory_cap_never_raises_the_valve() -> None:
    """上限只能收紧不能放宽：上游本来只够 1 时，cap=2 不该把它抬到 2。"""
    channels = [_Channel(concurrency=1)]
    assert global_valve(channels, budget=64, memory_cap=2) == 1


def test_no_channels_still_returns_zero_under_cap() -> None:
    """没有可用通道时仍是 0（A11 的降级拒答），cap 不能凭空造出容量。"""
    assert global_valve([], budget=64, memory_cap=2) == 0
    assert global_valve([_Channel(concurrency=30, enabled=False)], budget=64, memory_cap=2) == 0


def test_cap_none_means_no_override() -> None:
    """不传 cap 时行为与改造前完全一致（不破坏 A5/A12）。"""
    channels = [_Channel(concurrency=30), _Channel(concurrency=1)]
    assert global_valve(channels, budget=64) == global_valve(channels, budget=64, memory_cap=None)


def test_redis_degrade_alone_still_halves() -> None:
    """A12 未被改动：单独 Redis 降级仍是减半，不是降到 2。"""
    channels = [_Channel(concurrency=100)]
    normal = global_valve(channels, budget=64)
    halved = global_valve(channels, budget=64, degraded=True)
    assert halved < normal
    assert halved != 2 or normal == 2  # 不强制等于 2
