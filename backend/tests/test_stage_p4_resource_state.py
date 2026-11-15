"""J7 资源状态在热路径上的生效与失效（P4）。

热路径不能每次请求都读 /proc/meminfo（那是每 token 一次 syscall，
而这台机器本来就缺内存）。所以由定时任务测一次、发布到 resource_state，
热路径读缓存。这组用例钉住三件事：

1. 降级发布后，网关的全局阀**真的**变成 2；
2. 降级发布后，用量记录**真的**不再写 Redis；
3. 测量过期后**自动解除**——守护任务挂了不该把站点永久卡在 2 并发。
"""

from __future__ import annotations

import time

import pytest

from app.services import resource_state
from app.services.resource_guard import evaluate_disk, evaluate_memory


@pytest.fixture(autouse=True)
def _clear_state() -> None:
    """每个用例前后清空全局快照，避免互相污染。"""
    resource_state.publish(None)  # type: ignore[arg-type]
    yield
    resource_state.publish(None)  # type: ignore[arg-type]


def _snapshot(available_mb: int | None, *, taken_at: float | None = None):
    return resource_state.ResourceSnapshot(
        disk=evaluate_disk(used_fraction=0.1),
        memory=evaluate_memory(available_mb=available_mb),
        taken_at=time.monotonic() if taken_at is None else taken_at,
    )


def test_no_state_means_no_override() -> None:
    """没测过就不设上限，不能凭空降级。"""
    assert resource_state.current_state() is None


def test_published_low_memory_is_visible() -> None:
    resource_state.publish(_snapshot(100))
    state = resource_state.current_state()
    assert state is not None
    assert state.memory.degrade is True
    assert state.memory.ai_concurrency_cap == 2


def test_stale_state_is_ignored() -> None:
    """过期快照作废：守护任务挂了不该把站点永久卡在 2 并发。"""
    old = time.monotonic() - resource_state.STALE_AFTER_SECONDS - 10
    resource_state.publish(_snapshot(100, taken_at=old))
    assert resource_state.current_state() is None


def test_fresh_state_survives() -> None:
    recent = time.monotonic() - resource_state.STALE_AFTER_SECONDS + 30
    resource_state.publish(_snapshot(100, taken_at=recent))
    assert resource_state.current_state() is not None


def test_unmeasurable_memory_does_not_degrade() -> None:
    """非 Linux 读不到内存时不降级，否则开发机永远只有 2 并发。"""
    resource_state.publish(_snapshot(None))
    state = resource_state.current_state()
    assert state is not None
    assert state.memory.degrade is False
    assert state.memory.ai_concurrency_cap is None


# ---------------------------------------------------------------------------
# 热路径联动
# ---------------------------------------------------------------------------


def _record():
    import uuid

    from app.services.ai_gateway.metrics import RequestOutcome, RequestRecord

    return RequestRecord(
        channel_id=uuid.uuid4(),
        model="m",
        outcome=RequestOutcome.OK,
        tokens_in=10,
        tokens_out=20,
        first_token_ms=100,
        total_ms=500,
    )


@pytest.mark.asyncio
async def test_usage_sink_skips_writes_when_degraded() -> None:
    """降级时用量埋点直接返回，不碰 Redis（J7 的「暂停用量统计写入」）。"""
    from app.services.ai_gateway.metrics import RedisUsageSink

    class _SpyClient:
        def __init__(self) -> None:
            self.calls = 0

        def hincrby(self, *a, **k):
            self.calls += 1
            raise AssertionError("降级时不应写 Redis")

    client = _SpyClient()
    sink = RedisUsageSink(client=client)
    resource_state.publish(_snapshot(100))

    await sink(_record())
    assert client.calls == 0


@pytest.mark.asyncio
async def test_usage_sink_writes_when_healthy() -> None:
    """正对照：健康时必须照常写，否则「暂停」这条断言是空跑。"""
    from app.services.ai_gateway.metrics import RedisUsageSink

    class _SpyClient:
        def __init__(self) -> None:
            self.calls = 0

        def hincrby(self, *a, **k):
            self.calls += 1

            async def _ok() -> int:
                return 1

            return _ok()

    client = _SpyClient()
    sink = RedisUsageSink(client=client)
    resource_state.publish(_snapshot(2048))

    await sink(_record())
    assert client.calls > 0
