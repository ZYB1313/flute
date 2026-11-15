"""P2-2 acceptance: A10 按轮开关流 — the thinking-period in-flight gate.

The stage prompt's wording is the assertion: **在 1 并发通道上跑费曼，用户思考期间
通道在途数回落到 0**. That is the only way to prove the round is not one long
connection squatting on the slot while the reader thinks for thirty seconds.

Why this needs a real gateway and real Redis
--------------------------------------------
The whole claim is about the admission gate's in-flight counter, and that counter
lives in Redis with atomic acquire/release. A mocked gate would let a test assert
"released" against a mock's own bookkeeping -- proving the mock works, not the
system. So this module borrows the harness pattern from
``test_ai_gateway_orchestration.py``: fake upstream via httpx transport, fake
channel loader, REAL Redis, real :class:`AIGateway`.

The channel is deliberately **1 concurrency** (GLM-4.7-Flash's real ability per
A4). On such a channel a squatted slot is not a subtle inefficiency: the second
reader cannot get in at all, so the gate doubles as a regression test for the
product's most constrained configuration.

Samples are taken at three points and all three are asserted, because any one
alone can pass for the wrong reason:

* during generation  -> must be 1 (proves the sample is meaningful at all);
* after the turn ends, while the reader "thinks" -> must be 0 (the actual gate);
* on the next turn   -> must be 1 again (proves the slot is re-acquired, not
  permanently released by a bug that simply never acquires).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import redis.asyncio as aioredis

from app.core.config import get_settings
from app.models.ai_channel import ModelChannel
from app.services.ai_gateway.admission import AdmissionGate
from app.services.ai_gateway.gateway import (
    AIGateway,
    ChannelSnapshot,
    GatewayEvent,
    GatewayEventKind,
)
from app.services.ai_gateway.routing import RoutingMode
from app.services.ai_gateway.stream import (
    TimeoutPolicy,
    UpstreamClient,
    sse_delta,
    sse_done,
)

_FAST = TimeoutPolicy(connect=1.0, first_byte=1.0, total=5.0)


class _FakeStream(httpx.AsyncByteStream):
    """Yields scripted chunks, optionally pausing between them.

    The pause is what makes the "during generation" sample possible: without it
    the whole reply lands in one event-loop tick and there is no window in which
    to observe an in-flight request.

    The project's ``sse_delta``/``sse_done`` return ``str``, while httpx's byte
    stream contract yields ``bytes`` -- the encode happens here, at the boundary,
    so the shared helpers stay reusable.
    """

    def __init__(self, script: tuple[str, ...], delay: float) -> None:
        self._script = script
        self._delay = delay
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._script:
            if self._delay:
                await asyncio.sleep(self._delay)
            yield chunk.encode("utf-8")

    async def aclose(self) -> None:
        self.closed = True


@dataclass
class FakeUpstream:
    """A scriptable upstream that records how many requests it received."""

    script: tuple[str, ...] = (sse_delta("好"), sse_done())
    delay: float = 0.0
    calls: int = 0
    streams: list[_FakeStream] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        stream = _FakeStream(self.script, self.delay)
        self.streams.append(stream)
        return httpx.Response(200, stream=stream)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def _one_concurrency_channel() -> ModelChannel:
    """GLM-4.7-Flash with its real 1-concurrency ability (A4).

    Returns:
        ModelChannel: transient instance with an id, as the loader would return.
    """
    channel = ModelChannel(
        name="glm-4.7-flash",
        provider="zhipu",
        model="glm-4.7-flash",
        base_url="https://glm.test/v1",
        key_encrypted="key-test",
        upstream_max_concurrency=1,
        upstream_max_rpm=1800,
        upstream_max_tpm=500_000,
        weight=10,
        enabled=True,
        health_score=100,
    )
    channel.id = uuid.uuid4()
    return channel


@pytest.fixture
async def gate_redis() -> AsyncIterator[aioredis.Redis]:
    """Real Redis, wiped before and after (the counter must start at zero).

    Yields:
        AsyncIterator[aioredis.Redis]: connected client.
    """
    client = aioredis.from_url(get_settings().redis_dsn, decode_responses=True)
    await _wipe(client)
    try:
        yield client
    finally:
        await _wipe(client)
        await client.aclose()


async def _wipe(client: aioredis.Redis) -> None:
    """Delete every gateway key so tests cannot inherit each other's counters.

    Args:
        client: Redis client.
    """
    keys = [key async for key in client.scan_iter(match="kbsite:aigw:*")]
    if keys:
        await client.delete(*keys)


def _build_gateway(
    channel: ModelChannel, upstream: FakeUpstream, gate: AdmissionGate
) -> AIGateway:
    """Assemble a real gateway over one channel and a fake upstream.

    Args:
        channel: the single 1-concurrency channel.
        upstream: scriptable upstream.
        gate: admission gate on real Redis.

    Returns:
        AIGateway: ready to stream.
    """
    snapshot = ChannelSnapshot(channel=channel, api_key=channel.key_encrypted)

    async def _load() -> list[ChannelSnapshot]:
        return [snapshot]

    def _client_for(_channel: ModelChannel, _policy: TimeoutPolicy) -> UpstreamClient:
        return UpstreamClient(transport=upstream.transport(), policy=_FAST)

    async def _sink(_record: Any) -> None:
        return None

    return AIGateway(
        loader=_load,
        upstream_factory=_client_for,
        metrics_sink=_sink,
        gate=gate,
        concurrency_budget=8,
        queue_wait_seconds=1.0,
        queue_poll_seconds=0.01,
    )


async def _drain(stream: AsyncIterator[GatewayEvent]) -> list[GatewayEvent]:
    """Consume a gateway stream to completion.

    Args:
        stream: the event stream.

    Returns:
        list[GatewayEvent]: every event, in order.
    """
    return [event async for event in stream]


# ---------------------------------------------------------------------------
# The gate itself
# ---------------------------------------------------------------------------


async def test_inflight_returns_to_zero_while_the_reader_thinks(
    gate_redis: aioredis.Redis,
) -> None:
    """A10: after a feynman turn ends, the 1-concurrency channel is free.

    Three samples, each with a reason it exists:

    1. **during** generation the counter is 1 -- otherwise the probe is blind and
       a broken counter would make samples 2 and 3 pass vacuously;
    2. **after** the turn, while the reader thinks, it is 0 -- the actual gate;
    3. on the **next** turn it is 1 again -- proving the slot is re-acquired
       rather than never acquired at all.
    """
    channel = _one_concurrency_channel()
    upstream = FakeUpstream(
        script=(sse_delta("第 1 题："), sse_delta("什么是极限？"), sse_done()),
        delay=0.05,
    )
    gate = AdmissionGate(client=gate_redis)
    gateway = _build_gateway(channel, upstream, gate)

    samples: dict[str, int] = {}

    # ---- turn 1: sample DURING generation ----
    stream = gateway.stream(
        mode=RoutingMode.FEYNMAN,
        messages=[{"role": "user", "content": "我准备好了"}],
        request_id="turn-1",
    )
    iterator = stream.__aiter__()
    first = await iterator.__anext__()
    assert first.kind in {GatewayEventKind.DELTA, GatewayEventKind.QUEUED}
    # Let the stream get properly under way before sampling.
    await asyncio.sleep(0.06)
    samples["during_turn_1"] = await gate.inflight_count(channel)
    rest = [event async for event in iterator]
    assert any(e.kind is GatewayEventKind.DONE for e in rest)

    # ---- the reader thinks: no request is open, so the slot must be free ----
    samples["thinking_after_turn_1"] = await gate.inflight_count(channel)

    # ---- turn 2: the reader submits their explanation, slot re-acquired ----
    upstream.script = (sse_delta("你说对了一半。"), sse_done())
    upstream.delay = 0.05
    stream2 = gateway.stream(
        mode=RoutingMode.FEYNMAN,
        messages=[{"role": "user", "content": "极限就是无限接近"}],
        request_id="turn-2",
    )
    iterator2 = stream2.__aiter__()
    await iterator2.__anext__()
    await asyncio.sleep(0.06)
    samples["during_turn_2"] = await gate.inflight_count(channel)
    _ = [event async for event in iterator2]
    samples["thinking_after_turn_2"] = await gate.inflight_count(channel)

    print(f"[A10 思考期在途数采样] {samples}")

    assert samples["during_turn_1"] == 1, f"生成期应当占 1 个槽，实际 {samples}"
    assert samples["thinking_after_turn_1"] == 0, (
        f"A10 违反：用户思考期间通道在途数未回落到 0，实际 {samples}"
    )
    assert samples["during_turn_2"] == 1, f"下一轮应当重新抢槽，实际 {samples}"
    assert samples["thinking_after_turn_2"] == 0, f"A10 违反：第二轮结束后未释放，实际 {samples}"
    assert upstream.calls == 2, "两轮应当各发一次上游请求（每轮独立开流）"


async def test_a_second_reader_can_use_the_slot_while_the_first_thinks(
    gate_redis: aioredis.Redis,
) -> None:
    """The consequence of A10: reader B is not blocked by reader A's thinking.

    This is the user-visible form of the same gate. On a 1-concurrency channel,
    a squatted slot means reader B queues for as long as reader A takes to think.
    Asserting B's request SUCCEEDS (not merely that a counter read 0) proves the
    released slot is genuinely usable.
    """
    channel = _one_concurrency_channel()
    upstream = FakeUpstream(script=(sse_delta("好"), sse_done()), delay=0.01)
    gate = AdmissionGate(client=gate_redis)
    gateway = _build_gateway(channel, upstream, gate)

    # Reader A finishes a turn.
    await _drain(
        gateway.stream(
            mode=RoutingMode.FEYNMAN,
            messages=[{"role": "user", "content": "A 的第一轮"}],
            request_id="a-1",
        )
    )
    assert await gate.inflight_count(channel) == 0

    # Reader B, while A is thinking, must get through rather than queue.
    events_b = await _drain(
        gateway.stream(
            mode=RoutingMode.FEYNMAN,
            messages=[{"role": "user", "content": "B 的第一轮"}],
            request_id="b-1",
        )
    )
    kinds = [e.kind for e in events_b]
    assert GatewayEventKind.DONE in kinds
    assert GatewayEventKind.ERROR not in kinds, "B 不应因 A 思考而被拒"
    assert not any(e.kind is GatewayEventKind.QUEUED for e in events_b), (
        "A 已释放槽位，B 不该排队"
    )
    assert await gate.inflight_count(channel) == 0


async def test_client_disconnect_mid_turn_also_releases_the_slot(
    gate_redis: aioredis.Redis,
) -> None:
    """A9's abandon path releases too: closing the stream frees the slot.

    A reader who navigates away mid-answer must not leak the only slot. The
    gateway's ``finally`` is what guarantees this; the test pins it for the
    feynman mode specifically, since that is the mode with the longest turns.
    """
    channel = _one_concurrency_channel()
    upstream = FakeUpstream(
        script=(sse_delta("第 1 题"), sse_delta("很长的问题"), sse_done()), delay=0.05
    )
    gate = AdmissionGate(client=gate_redis)
    gateway = _build_gateway(channel, upstream, gate)

    stream = gateway.stream(
        mode=RoutingMode.FEYNMAN,
        messages=[{"role": "user", "content": "开始"}],
        request_id="abandon",
    )
    iterator = stream.__aiter__()
    await iterator.__anext__()
    await asyncio.sleep(0.06)
    assert await gate.inflight_count(channel) == 1
    await iterator.aclose()

    assert await gate.inflight_count(channel) == 0, "客户端中断也必须释放槽位"
