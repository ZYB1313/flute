"""v2.0.0: nine-report fixes for the self-build pipeline (billing + stalls).

Each test pins one v2.0.0 behaviour and fails on the pre-fix code:

1. Retry epochs re-charge finished parts: after a refund, the successful retry
   must charge again (epoch-keyed ``r{n}`` ledger keys), and a second failure
   refunds only the retry's net spend — never the already-refunded attempt.
2. ``_run`` pre-charges cached finished parts when a refund exists (the
   "重试成功却没扣页" bug): done parts are reused for free, so without the
   pre-charge segment a refunded retry silently builds for zero Credits.
3. The slot gate refreshes its TTL on EVERY acquire (a leaked INCR self-heals)
   and a cancelled job stops waiting for a slot immediately.
4. Cancel cleanup: ``reset_pool_state`` clears cooldowns without touching
   in-flight counters; ``reset_slot_gate`` drops the leaked counter key.
5. ``poll_batch`` honours ``should_cancel`` — unfinished parts report
   ``cancelled`` instead of polling to the 18-minute deadline.
6. ``progress_for_fraction`` moves the bar inside a long part (the "stuck at
   6%" report) and clamps/monotonicity hold.
7. Lenient quality mode caps transient build attempts at 2 (strict keeps 3).
8. The watchdog refunds a reaped job's charged pages ("失败不扣" everywhere).
9. The user cancel endpoint clears pool cooldowns and the slot gate.
10. A cancelled job stops before paying for the next build chunk.

Everything is mocked: no real AI call, no network, no large-PDF render.
"""

from __future__ import annotations

import io
import json
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.credit import CreditTransaction
from app.models.self_build import ParseJob
from app.models.user import User
from app.services import credit_service, mineru_client, self_build_service
from app.tasks import maintenance_tasks, self_build_tasks
from tests.test_self_build_pool_v124 import _FakeCache, _FakeRedis
from tests.test_self_build_robust_v124 import (  # noqa: F401 - 夹具按名注入
    _assert_invariant,
    _balance,
    _build_payload_json,
    _config,
    _job,
    _page_numbers,
    _pdf,
    _seed_job,
    _user,
    client,
    storage_root,
)

_PREFIX = "/api/v1"
_GATE_KEY = "kbsite:selfbuild:model_slots"


@pytest.fixture(autouse=True)
def _isolated_pool(monkeypatch: pytest.MonkeyPatch):
    """每条用例独立的池状态；默认无 Redis（fail-open）。"""
    monkeypatch.setattr(self_build_service, "_POOL_STATE", {}, raising=False)
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _FakeCache(None), raising=False
    )


class _CountingRedis(_FakeRedis):
    """记录 expire 次数：钉住「每次 acquire 都刷新 TTL」。"""

    def __init__(self) -> None:
        super().__init__()
        self.expire_calls = 0

    async def expire(self, key: str, ttl: int) -> bool:
        self.expire_calls += 1
        return await super().expire(key, ttl)


async def _always_cancel() -> bool:
    return True


def _stub_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    """用 pypdf 数页 + 占位 PNG 替掉原生渲染。

    Windows 上 pymupdf 原生库在 asyncio 运行中首次导入会访问违例（既有测试
    都在同步用例里先导入）。本文件的集成用例在事件循环内跑 _run，故打桩
    渲染层——计费/退款逻辑不依赖真实像素。
    """
    from pypdf import PdfReader

    def fake_batches(data: bytes, *, batch_size: int = 4):
        count = len(PdfReader(io.BytesIO(data)).pages)
        batch: list[bytes] = []
        for _ in range(count):
            batch.append(b"\x89PNG\r\n\x1a\n")
            if len(batch) >= max(1, batch_size):
                yield batch
                batch = []
        if batch:
            yield batch

    monkeypatch.setattr(self_build_service, "iter_pdf_page_batches", fake_batches)


# ---------------------------------------------------------------------------
# 1. Epoch-keyed billing ledger
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_retry_epoch_recharges_and_refunds_net(session: AsyncSession) -> None:
    user = await _user(session, "epoch")
    job_id = uuid.uuid4()
    old_key = f"job:{job_id}:file:0:part:0"
    retry_key = f"job:{job_id}:file:0:r1:part:0"

    assert await credit_service.spend(
        session, user_id=user.id, amount=2000, reason="parse_spend", ref_key=old_key
    )
    assert await _balance(session, user.id) == 13000
    # 第一轮失败退款（epoch 0，旧键）。
    assert await credit_service.refund_job_parse(
        session, user_id=user.id, job_id=job_id
    ) is True
    assert await _balance(session, user.id) == 15000
    # 重试轮用新 epoch 键：同一分片必须再扣（旧固定键会让重试免费）。
    assert await credit_service.spend(
        session, user_id=user.id, amount=2000, reason="parse_spend", ref_key=retry_key
    ) is True
    assert await _balance(session, user.id) == 13000
    # 同轮同键幂等：重复派发不重扣。
    assert await credit_service.spend(
        session, user_id=user.id, amount=2000, reason="parse_spend", ref_key=retry_key
    ) is False
    assert await _balance(session, user.id) == 13000
    # 第二轮失败只退本轮净额（2000），不把已退的第一轮再退一次。
    assert await credit_service.refund_job_parse(
        session, user_id=user.id, job_id=job_id, epoch=1
    ) is True
    assert await _balance(session, user.id) == 15000
    assert await credit_service.refund_job_parse(
        session, user_id=user.id, job_id=job_id, epoch=1
    ) is False
    assert await _balance(session, user.id) == 15000
    await _assert_invariant(session, user.id)


# ---------------------------------------------------------------------------
# 2. _run pre-charges cached parts after a refund (the core billing bug)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_precharge_after_refund_charges_on_success(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    job = await _seed_job(session, storage_root, filename="书.pdf", data=_pdf(2), pages=2)
    _stub_batches(monkeypatch)

    async def failing_build(ac: Any, **kwargs: Any) -> tuple[str, int, Any]:
        system = str(kwargs["messages"][0]["content"])
        if "文档转写引擎" in system:
            numbers = _page_numbers(kwargs["messages"])
            payload = {
                "pages": [{"page": n, "markdown": f"第 {n} 页正文"} for n in numbers]
            }
            return json.dumps(payload, ensure_ascii=False), 10, None
        return "这不是 JSON", 10, None

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(self_build_service, "call_build_model", failing_build)
    monkeypatch.setattr(self_build_tasks.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(
        self_build_tasks, "get_session_factory", lambda: (lambda: session)
    )

    # 第一轮：解析成功扣 2 页，建库契约失败 → 退款、charged_pages 清零。
    first = await self_build_tasks._run(job.id)
    assert first["ok"] is False
    assert job.status == "failed"
    assert job.charged_pages == 0
    assert await _balance(session, job.user_id) == 15000

    # 重试轮：分片已 done（缓存复用不再走 commit_pages），预扣段必须补扣。
    # _run 内部 commit 会过期外层对象；重新查询拿回持久实例再改重试轮次。
    job = await session.get(ParseJob, job.id)
    assert job is not None
    job.retry_count = 1
    job.status = "pending"
    await session.commit()

    async def succeeding_build(ac: Any, **kwargs: Any) -> tuple[str, int, Any]:
        system = str(kwargs["messages"][0]["content"])
        if "文档转写引擎" in system:
            numbers = _page_numbers(kwargs["messages"])
            payload = {
                "pages": [{"page": n, "markdown": f"第 {n} 页正文"} for n in numbers]
            }
            return json.dumps(payload, ensure_ascii=False), 10, None
        return _build_payload_json(), 10, None

    monkeypatch.setattr(self_build_service, "call_build_model", succeeding_build)
    second = await self_build_tasks._run(job.id)
    assert second["ok"] is True, second
    assert job.status == "success"
    assert job.charged_pages == 2, "退款后重试成功必须重新扣页"
    assert job.report_json["charged_pages"] == 2
    # 默认单价 DEFAULT_CREDITS_PER_PAGE=10：2 页补扣 20 Credits。
    assert await _balance(session, job.user_id) == 14980, "成功建库按页数扣费"
    epoch_spends = (
        await session.scalars(
            select(CreditTransaction.ref_key).where(
                CreditTransaction.user_id == job.user_id,
                CreditTransaction.reason == "parse_spend",
                CreditTransaction.ref_key.contains(":r1:"),
            )
        )
    ).all()
    assert epoch_spends, "补扣必须落在本轮 epoch 键上"
    await _assert_invariant(session, job.user_id)


# ---------------------------------------------------------------------------
# 3. Slot gate: TTL refresh on every acquire + cancel interrupts the wait
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_slot_gate_refreshes_ttl_only_when_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """v2.0.1：TTL 只在真正持有槽位时刷新。

    旧实现每次 INCR（含超限被拒的探测）都续 TTL，泄漏计数被等待者永久续命，
    后续调用全部烧满等待上限再裸奔——「全卡死、极偶然成功」的根因之一。
    现在等待者不再续命，泄漏计数会在最后一个真实持有者之后 _SLOT_TTL 内过期。
    """
    fake = _CountingRedis()
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _FakeCache(fake), raising=False
    )
    assert await self_build_service._acquire_slot(1) is True
    assert fake.expire_calls == 1, "持有槽位时刷新一次 TTL"
    # 不释放，模拟占满；第二次 acquire 超限 decr 后因取消立即返回。
    assert (
        await self_build_service._acquire_slot(1, should_cancel=_always_cancel) is False
    )
    assert fake.expire_calls == 1, "超限被拒的探测不得刷新 TTL（否则泄漏计数永不失效）"
    assert int(fake.store[_GATE_KEY]) == 1, "超限的 INCR 必须归还"


@pytest.mark.asyncio
async def test_slot_wait_stops_when_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRedis()
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _FakeCache(fake), raising=False
    )
    sleeps: list[float] = []

    async def no_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(self_build_service.asyncio, "sleep", no_sleep)
    answers = iter([False, True])

    async def cancel_soon() -> bool:
        return next(answers)

    # limit=0 恒超限：等待循环里查到取消必须立刻退出，而不是烧满 10 分钟。
    assert await self_build_service._acquire_slot(0, should_cancel=cancel_soon) is False
    assert len(sleeps) == 1, "取消后不应继续轮询等待"


# ---------------------------------------------------------------------------
# 4. Cancel cleanup helpers
# ---------------------------------------------------------------------------


def test_reset_pool_state_clears_cooldown_keeps_inflight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = {"inflight": 2, "cooldown_until": time.monotonic() + 30}
    monkeypatch.setattr(
        self_build_service, "_POOL_STATE", {"m": state}, raising=False
    )
    self_build_service.reset_pool_state()
    assert state["cooldown_until"] == 0.0
    assert state["inflight"] == 2, "在途调用仍在跑，计数不能动"


@pytest.mark.asyncio
async def test_reset_slot_gate_deletes_leaked_counter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeRedis()
    fake.store[_GATE_KEY] = 5
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _FakeCache(fake), raising=False
    )
    await self_build_service.reset_slot_gate()
    assert _GATE_KEY not in fake.store
    # 无 Redis 时静默放行，不抛异常。
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _FakeCache(None), raising=False
    )
    await self_build_service.reset_slot_gate()


# ---------------------------------------------------------------------------
# 5. poll_batch cancel
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_poll_batch_cancel_reports_cancelled_parts() -> None:
    async with httpx.AsyncClient() as ac:
        results = await mineru_client.poll_batch(
            ac,
            token="t",
            batch_id="b",
            part_count=2,
            should_cancel=_always_cancel,
        )
    assert len(results) == 2
    for item in results:
        assert item.ok is False
        assert item.state == "cancelled"
        assert item.error is not None and item.error.code == "cancelled"


# ---------------------------------------------------------------------------
# 6. Fractional progress inside a part
# ---------------------------------------------------------------------------


def test_progress_for_fraction_moves_within_part() -> None:
    assert self_build_service.progress_for_fraction("parsing", fraction=0.0) == 6
    assert self_build_service.progress_for_fraction("parsing", fraction=0.5) == 38
    assert self_build_service.progress_for_fraction("parsing", fraction=1.0) == 70
    assert self_build_service.progress_for_fraction("parsing", fraction=-1.0) == 6
    assert self_build_service.progress_for_fraction("parsing", fraction=2.0) == 70
    assert self_build_service.progress_for_fraction("done", fraction=0.0) == 100
    series = [
        self_build_service.progress_for_fraction("parsing", fraction=i / 10)
        for i in range(11)
    ]
    assert series == sorted(series), "阶段内进度必须单调"
    assert series[0] == 6 and series[-1] == 70


# ---------------------------------------------------------------------------
# 7. Lenient transient budget
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_lenient_transient_budget_is_two_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    sleeps: list[float] = []

    async def always_network(ac: Any, **kwargs: Any) -> tuple[str, int, Any]:
        calls.append(1)
        return "", 0, mineru_client.PARSE_ERRORS["network"]

    async def no_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(self_build_service, "call_build_model", always_network)
    monkeypatch.setattr(self_build_tasks.asyncio, "sleep", no_sleep)

    async with httpx.AsyncClient() as ac:
        _text, _used, err = await self_build_tasks._call_build_transient(
            ac, config=_config(), messages=[{"role": "user", "content": "x"}]
        )
    assert err is not None and err.code == "network"
    assert len(calls) == self_build_tasks._BUILD_TRANSIENT_ATTEMPTS_LENIENT == 2
    assert len(sleeps) == 1

    calls.clear()
    sleeps.clear()
    async with httpx.AsyncClient() as ac:
        _text, _used, err = await self_build_tasks._call_build_transient(
            ac,
            config=_config(quality_mode="strict"),
            messages=[{"role": "user", "content": "x"}],
        )
    assert err is not None and err.code == "network"
    assert len(calls) == 3, "严格档保持 3 次"
    assert len(sleeps) == 2


# ---------------------------------------------------------------------------
# 8. Watchdog refund
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_watchdog_refunds_reaped_job(session: AsyncSession) -> None:
    user = await _user(session, "watchdog")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=2)
    job.status = "running"
    job.charged_pages = 2
    session.add(job)
    await session.flush()
    await credit_service.spend(
        session,
        user_id=user.id,
        amount=2000,
        reason="parse_spend",
        ref_key=f"job:{job.id}:file:0:part:0",
    )
    assert await _balance(session, user.id) == 13000
    job.updated_at = datetime.now(UTC) - timedelta(minutes=90)
    await session.flush()

    result = await maintenance_tasks._reap_stale_parse_jobs_async(60, session)
    assert result["reaped_count"] == 1
    assert job.status == "failed"
    assert job.error_code == "stalled"
    assert job.charged_pages == 0, "收割后已扣页数清零，展示与账本一致"
    assert "已退还" in job.error_detail
    assert await _balance(session, user.id) == 15000
    await _assert_invariant(session, user.id)


# ---------------------------------------------------------------------------
# 9. Cancel endpoint cleanup
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancel_endpoint_clears_pool_and_gate(
    client: AsyncClient,  # noqa: F811 - 夹具按名注入
    session: AsyncSession,
    storage_root,  # noqa: F811 - 夹具按名注入
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_self_build_robust_v124 import _auth

    job = await _seed_job(session, storage_root, filename="书.pdf", data=_pdf(2), pages=2)
    email = await session.scalar(select(User.email).where(User.id == job.user_id))
    assert email is not None
    headers = await _auth(client, session, email)

    fake = _FakeRedis()
    fake.store[_GATE_KEY] = 3
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _FakeCache(fake), raising=False
    )
    cooling = {"inflight": 0, "cooldown_until": time.monotonic() + 30}
    self_build_service._POOL_STATE["m"] = cooling

    resp = await client.post(
        f"{_PREFIX}/self-build/jobs/{job.id}/cancel", headers=headers
    )
    assert resp.status_code == 200, resp.text
    status = await session.scalar(
        select(ParseJob.status).where(ParseJob.id == job.id)
    )
    assert status == "cancelled"
    assert cooling["cooldown_until"] == 0.0, "取消后模型冷却必须立刻清除"
    assert _GATE_KEY not in fake.store, "取消后闸门泄漏计数必须清除"


# ---------------------------------------------------------------------------
# 10. Cancelled job stops before paying for the next chunk
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancelled_job_stops_before_build_calls(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    user = await _user(session, "cancelchunk")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=2)
    job.status = "cancelled"
    session.add(job)
    await session.flush()

    calls: list[int] = []

    async def fake(ac: Any, **kwargs: Any) -> tuple[str, int, Any]:
        calls.append(1)
        return _build_payload_json(), 10, None

    monkeypatch.setattr(self_build_service, "call_build_model", fake)
    async with httpx.AsyncClient() as ac:
        payload, _findings, _tokens, err = await self_build_tasks._build_files(
            session,
            job,
            markdown="# 极限\n\n正文。\n",
            image_meta=[],
            config=_config(),
            client=ac,
        )
    assert payload is None
    assert err is not None and err.code == "cancelled"
    assert calls == [], "已取消的任务不得再为下一个分片付费"
