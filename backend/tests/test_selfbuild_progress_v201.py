"""v2.0.1: fine-grained progress heartbeat + progress-aware watchdog.

The live report: every self-build job wedged at "parsing 6%" for 150+ minutes,
only occasionally succeeding. These tests pin the fixes:

1. Every transcribed batch advances the coarse bar AND writes a fine-grained
   ``progress_detail`` (pages/batches done, current batch, retries, model) with a
   fresh ``last_progress_at`` heartbeat — the bar never freezes at the 6% floor.
2. The admin list and reader poll projections expose ``progress_detail``.
3. The watchdog is progress-aware: a slow-but-alive job that keeps heartbeating is
   spared; a genuinely silent job is reaped and refunded. The window is configurable
   (``selfbuild_stall_minutes``, default 30) — not an absolute 150-minute guillotine.
4. Transient batch failures retry a BOUNDED number of times (no infinite spin) and
   never re-transcribe finished batches.
5. The slot gate refreshes its TTL only when a slot is actually held, so a leaked
   counter self-heals instead of being kept alive forever by waiting probes.

Everything is mocked: no real AI call, no network, no large-PDF render.
"""

from __future__ import annotations

import io
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.self_build import ParseJob
from app.services import mineru_client, self_build_service
from app.tasks import maintenance_tasks, self_build_tasks
from tests.test_self_build_pool_v124 import _FakeCache, _FakeRedis
from tests.test_self_build_robust_v124 import (  # noqa: F401 - 夹具按名注入
    _config,
    _job,
    _pdf,
    _user,
    client,
    storage_root,
)

_PREFIX = "/api/v1"


class _GetRedis(_FakeRedis):
    """_FakeRedis plus get() and the ex= kwarg the heartbeat mirror uses."""

    async def get(self, key: str) -> Any | None:
        return self.store.get(key)

    async def set(self, key: str, value: Any, ex: int | None = None) -> bool:
        self.store[key] = value
        return True


@pytest.fixture(autouse=True)
def _isolated_pool(monkeypatch: pytest.MonkeyPatch):
    """每条用例独立的池状态；默认无 Redis（fail-open）。"""
    monkeypatch.setattr(self_build_service, "_POOL_STATE", {}, raising=False)
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _FakeCache(None), raising=False
    )


def _stub_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    """用 pypdf 数页 + 占位 PNG 替掉原生渲染（避免 Windows 段错误）。"""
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


def _transcription_fake(calls: list[list[int]]) -> Any:
    """A call_build_model stand-in answering the transcription contract."""

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:  # noqa: F811 - 形参与夹具同名
        messages = kwargs["messages"]
        numbers = [
            int(m.group(1))
            for item in messages[1]["content"]
            if item.get("type") == "text"
            for m in [re.match(r"第 (\d+) 页：", str(item.get("text") or ""))]
            if m
        ]
        calls.append(numbers)
        payload = {"pages": [{"page": n, "markdown": f"第 {n} 页转写正文"} for n in numbers]}
        return json.dumps(payload, ensure_ascii=False), 10, None

    return fake


# ---------------------------------------------------------------------------
# 1. Per-batch progress increments + heartbeat refresh
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_each_batch_advances_progress_and_heartbeat(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    _stub_batches(monkeypatch)
    monkeypatch.setattr(self_build_service, "_VISION_BATCH_PAGES", 2)
    user = await _user(session, "prog")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=6)
    session.add(job)
    await session.flush()

    calls: list[list[int]] = []
    monkeypatch.setattr(self_build_service, "call_build_model", _transcription_fake(calls))

    seen_progress: list[int] = []
    seen_pages: list[int] = []
    seen_batches: list[int] = []
    heartbeats: list[str] = []

    orig_record = self_build_tasks._record_batch_progress

    async def spy_record(session_, job_, **kwargs):
        seen_progress.append(
            self_build_service.progress_for_fraction("parsing", fraction=kwargs["fraction"])
        )
        seen_pages.append(kwargs["pages_done"])
        seen_batches.append(kwargs["batches_done"])
        await orig_record(session_, job_, **kwargs)
        detail = (job_.report_json or {}).get("progress_detail") or {}
        heartbeats.append(detail.get("last_progress_at", ""))

    monkeypatch.setattr(self_build_tasks, "_record_batch_progress", spy_record)

    parts = self_build_service.split_pdf(_pdf(6))
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as ac:
        zips, err = await self_build_tasks._vision_parse_parts_for_file(
            session, job, parts, ac,
            state=state, ref_prefix=f"job:{job.id}:file:0", config=_config(),
        )
    assert err is None
    # 6 pages / batch 2 = 3 batches, each advancing the bar strictly.
    assert calls == [[1, 2], [3, 4], [5, 6]]
    assert seen_pages == [2, 4, 6]
    assert seen_batches == [1, 2, 3]
    assert seen_progress == sorted(seen_progress)
    assert seen_progress[0] > 6, "第一批后必须离开 6% 地板"
    assert seen_progress[-1] == 70
    # Every batch wrote a fresh, parseable heartbeat.
    assert len(heartbeats) == 3
    assert all(h for h in heartbeats)
    detail = (job.report_json or {}).get("progress_detail")
    assert detail["pages_done"] == 6
    assert detail["pages_total"] == 6
    assert detail["batches_done"] == 3
    assert detail["batches_total"] == 3
    assert detail["stage_label"] == "解析"
    assert detail["last_progress_at"]


@pytest.mark.asyncio
async def test_concurrency_uses_max_concurrency_within_part(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    """max_concurrency>1 时同一分片内多批并发，且页序与续跑契约不变。"""
    _stub_batches(monkeypatch)
    monkeypatch.setattr(self_build_service, "_VISION_BATCH_PAGES", 2)
    user = await _user(session, "conc")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=8)
    session.add(job)
    await session.flush()

    active = 0
    peak = 0
    base_fake = _transcription_fake([])

    async def fake(client: Any, **kwargs: Any) -> tuple[str, int, Any]:  # noqa: F811 - 形参与夹具同名
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            import asyncio

            await asyncio.sleep(0.02)
            return await base_fake(client, **kwargs)
        finally:
            active -= 1

    monkeypatch.setattr(self_build_service, "call_build_model", fake)
    parts = self_build_service.split_pdf(_pdf(8))
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as ac:
        zips, err = await self_build_tasks._vision_parse_parts_for_file(
            session, job, parts, ac,
            state=state, ref_prefix=f"job:{job.id}:file:0",
            config=_config(max_concurrency=3),
        )
    assert err is None
    assert peak >= 2, "并发上限 3 时批应并行，而非串行"
    assert peak <= 3
    # Page order preserved despite concurrency.
    assert len(state[0]["texts"]) == 8
    import zipfile

    with zipfile.ZipFile(io.BytesIO(zips[0])) as archive:
        text = archive.read("part-1.md").decode("utf-8")
    for n in range(1, 9):
        assert f"## 第 {n} 页" in text


# ---------------------------------------------------------------------------
# 2. API projections expose progress_detail
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_and_reader_expose_progress_detail(
    session: AsyncSession, client: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    from tests.test_self_build_robust_v124 import _auth

    user = await _user(session, "api")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=10)
    job.status = "running"
    job.stage = "parsing"
    job.progress = 38
    job.report_json = {
        "progress_detail": self_build_service.build_progress_detail(
            stage="parsing", pages_done=5, pages_total=10,
            batches_done=2, batches_total=4, current_batch=3,
            retries=1, last_error="network", model="qwen3.8-flash",
        )
    }
    session.add(job)
    await session.commit()

    headers = await _auth(client, session, user.email)
    resp = await client.get(f"{_PREFIX}/self-build/jobs/{job.id}", headers=headers)
    assert resp.status_code == 200, resp.text
    detail = resp.json()["data"]["progress_detail"]
    assert detail["pages_done"] == 5
    assert detail["pages_total"] == 10
    assert detail["batches_done"] == 2
    assert detail["batches_total"] == 4
    assert detail["current_batch"] == 3
    assert detail["retries"] == 1
    assert detail["last_error"] == "network"
    assert detail["model"] == "qwen3.8-flash"
    assert detail["stage_label"] == "解析"
    assert detail["last_progress_at"]

    # Admin list projection carries the same detail (admin-audience token).
    from tests.test_self_build_admin_ops_v125 import _admin_headers

    admin_headers = await _admin_headers(session)
    aresp = await client.get(f"{_PREFIX}/admin/self-build/jobs", headers=admin_headers)
    assert aresp.status_code == 200, aresp.text
    rows = aresp.json()["data"]["jobs"]
    row = next(r for r in rows if r["id"] == str(job.id))
    assert row["progress_detail"]["pages_done"] == 5
    assert row["progress_detail"]["batches_total"] == 4
    assert row["progress_detail"]["last_progress_at"]


# ---------------------------------------------------------------------------
# 3. Progress-aware watchdog: spare the alive, reap the dead
# ---------------------------------------------------------------------------


async def _running_job(
    session: AsyncSession, tag: str, *, silent_minutes: int, heartbeat_minutes_ago: int | None
) -> ParseJob:
    user = await _user(session, tag)
    job = _job(user, filename="书.pdf", key="k", pages=10)
    job.status = "running"
    job.stage = "parsing"
    session.add(job)
    await session.flush()
    if heartbeat_minutes_ago is not None:
        hb = (datetime.now(UTC) - timedelta(minutes=heartbeat_minutes_ago)).isoformat()
        job.report_json = {
            "progress_detail": self_build_service.build_progress_detail(
                stage="parsing", pages_done=3, pages_total=10, last_progress_at=hb
            )
        }
    job.updated_at = datetime.now(UTC) - timedelta(minutes=silent_minutes)
    await session.flush()
    return job


@pytest.mark.asyncio
async def test_watchdog_spares_slow_but_alive_job(session: AsyncSession) -> None:
    """Row updated_at looks old, but a fresh heartbeat means alive — spare it."""
    job = await _running_job(session, "alive", silent_minutes=90, heartbeat_minutes_ago=2)
    result = await maintenance_tasks._reap_stale_parse_jobs_async(30, session)
    assert result["reaped_count"] == 0
    await session.refresh(job)
    assert job.status == "running"


@pytest.mark.asyncio
async def test_watchdog_reaps_genuinely_stalled_job(session: AsyncSession) -> None:
    """Both updated_at and heartbeat silent past the window — reap + refund."""
    from app.services.credit_service import get_or_create_account, spend

    job = await _running_job(session, "dead", silent_minutes=90, heartbeat_minutes_ago=80)
    await get_or_create_account(session, user_id=job.user_id)
    await spend(
        session, user_id=job.user_id, amount=100, reason="parse_spend",
        ref_key=f"job:{job.id}:r0:part:0",
    )
    job.charged_pages = 10
    await session.commit()
    # The spend commit refreshed updated_at; force it back into the past so the
    # job reads as genuinely silent (heartbeat is already 80 min old).
    job.updated_at = datetime.now(UTC) - timedelta(minutes=90)
    await session.flush()

    result = await maintenance_tasks._reap_stale_parse_jobs_async(30, session)
    assert result["reaped_count"] == 1
    await session.refresh(job)
    assert job.status == "failed"
    assert job.error_code == "stalled"
    assert "重试" in job.error_detail
    assert "不会重复计费" in job.error_detail
    assert job.charged_pages == 0
    assert "已退还" in job.error_detail


@pytest.mark.asyncio
async def test_watchdog_default_window_is_configurable(session: AsyncSession) -> None:
    """No explicit minutes → config row, else 30; a fresh heartbeat is spared."""
    from app.models.site_config import SiteConfig

    # Default 30: a job silent 40 min (no heartbeat) is reaped.
    job = await _running_job(session, "cfg-default", silent_minutes=40, heartbeat_minutes_ago=None)
    result = await maintenance_tasks._reap_stale_parse_jobs_async(None, session)
    assert result["stall_minutes"] == 30
    assert result["reaped_count"] == 1
    await session.refresh(job)
    assert job.status == "failed"

    # Config row widens the window to 120: a job silent 40 min is now spared.
    session.add(SiteConfig(key="selfbuild_stall_minutes", value_json=120))
    await session.commit()
    job2 = await _running_job(session, "cfg-wide", silent_minutes=40, heartbeat_minutes_ago=None)
    result2 = await maintenance_tasks._reap_stale_parse_jobs_async(None, session)
    assert result2["stall_minutes"] == 120
    assert result2["reaped_count"] == 0
    await session.refresh(job2)
    assert job2.status == "running"


@pytest.mark.asyncio
async def test_watchdog_reads_redis_heartbeat_mirror(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fresh Redis heartbeat spares a job even when the DB detail is absent."""
    fake = _GetRedis()
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _FakeCache(fake), raising=False
    )
    job = await _running_job(session, "redis-hb", silent_minutes=90, heartbeat_minutes_ago=None)
    hb = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    fake.store[self_build_service.progress_key(job.id)] = json.dumps(
        self_build_service.build_progress_detail(stage="parsing", last_progress_at=hb)
    )
    result = await maintenance_tasks._reap_stale_parse_jobs_async(30, session)
    assert result["reaped_count"] == 0
    await session.refresh(job)
    assert job.status == "running"


# ---------------------------------------------------------------------------
# 4. Bounded batch retry — no infinite spin, no re-pay of finished batches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_batch_transient_retry_is_bounded(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    _stub_batches(monkeypatch)
    monkeypatch.setattr(self_build_service, "_VISION_BATCH_PAGES", 2)
    user = await _user(session, "bounded")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=2)
    session.add(job)
    await session.flush()

    calls: list[int] = []

    async def always_network(client: Any, **kwargs: Any) -> tuple[str, int, Any]:  # noqa: F811 - 形参与夹具同名
        calls.append(1)
        return "", 0, mineru_client.PARSE_ERRORS["network"]

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(self_build_service, "call_build_model", always_network)
    monkeypatch.setattr(self_build_tasks.asyncio, "sleep", no_sleep)

    parts = self_build_service.split_pdf(_pdf(2))
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as ac:
        _zips, err = await self_build_tasks._vision_parse_parts_for_file(
            session, job, parts, ac,
            state=state, ref_prefix=f"job:{job.id}:file:0", config=_config(),
        )
    assert err is not None and err.code == "network"
    # Exactly the bounded budget — no infinite loop, no whole-part re-run on top.
    assert len(calls) == self_build_tasks._VISION_BATCH_ATTEMPTS
    assert state[0]["done"] is False
    detail = (job.report_json or {}).get("progress_detail") or {}
    assert detail.get("retries", 0) >= 1
    assert detail.get("last_error") == "network"


@pytest.mark.asyncio
async def test_batch_retry_does_not_repay_finished_batches(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    """A later batch's transient blip must not re-transcribe earlier finished ones."""
    _stub_batches(monkeypatch)
    monkeypatch.setattr(self_build_service, "_VISION_BATCH_PAGES", 2)
    user = await _user(session, "norepay")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=4)
    session.add(job)
    await session.flush()

    calls: list[list[int]] = []
    base_fake = _transcription_fake(calls)
    failures_left = [1]

    async def flaky(client: Any, **kwargs: Any) -> tuple[str, int, Any]:  # noqa: F811 - 形参与夹具同名
        messages = kwargs["messages"]
        numbers = [
            int(m.group(1))
            for item in messages[1]["content"]
            if item.get("type") == "text"
            for m in [re.match(r"第 (\d+) 页：", str(item.get("text") or ""))]
            if m
        ]
        if numbers == [3, 4] and failures_left[0] > 0:
            failures_left[0] -= 1
            calls.append(numbers)
            return "", 0, mineru_client.PARSE_ERRORS["network"]
        return await base_fake(client, **kwargs)

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(self_build_service, "call_build_model", flaky)
    monkeypatch.setattr(self_build_tasks.asyncio, "sleep", no_sleep)

    parts = self_build_service.split_pdf(_pdf(4))
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as ac:
        _zips, err = await self_build_tasks._vision_parse_parts_for_file(
            session, job, parts, ac,
            state=state, ref_prefix=f"job:{job.id}:file:0", config=_config(),
        )
    assert err is None
    # [1,2] once; [3,4] fails then retries; [1,2] NEVER re-paid.
    assert calls == [[1, 2], [3, 4], [3, 4]]
    assert state[0]["done"] is True


# ---------------------------------------------------------------------------
# 5. Slot gate TTL only on held slot (leak self-heals)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_slot_gate_leak_self_heals(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRedis()
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _FakeCache(fake), raising=False
    )

    async def always_cancel() -> bool:
        return True

    # A leaked counter (worker died holding slots) sits above the limit.
    fake.store["kbsite:selfbuild:model_slots"] = 5
    # A waiter probes (INCR→over limit→DECR) and must NOT refresh the TTL.
    assert await self_build_service._acquire_slot(1, should_cancel=always_cancel) is False
    assert int(fake.store["kbsite:selfbuild:model_slots"]) == 5, "探测必须归还计数"


# ---------------------------------------------------------------------------
# 6. enable_thinking=False reaches the vision call body
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_inflight_wave_refreshes_heartbeat(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    """v2.0.1：慢批在途持续续 Redis 心跳（不并发写库）——看门狗据此不误杀。"""
    _stub_batches(monkeypatch)
    monkeypatch.setattr(self_build_service, "_VISION_BATCH_PAGES", 2)
    monkeypatch.setattr(self_build_service, "_HEARTBEAT_INTERVAL", 0.01, raising=False)
    fake = _GetRedis()
    monkeypatch.setattr(
        self_build_service, "get_cache", lambda: _FakeCache(fake), raising=False
    )
    user = await _user(session, "inflight")
    job = _job(user, filename="书.pdf", key="selfbuild/x/book.pdf", pages=2)
    session.add(job)
    await session.flush()

    base_fake = _transcription_fake([])
    beats: list[str] = []

    async def slow(client: Any, **kwargs: Any) -> tuple[str, int, Any]:  # noqa: F811 - 形参与夹具同名
        import asyncio

        await asyncio.sleep(0.05)
        return await base_fake(client, **kwargs)

    orig_write = self_build_service.write_progress_heartbeat

    async def spy_write(job_id, detail):
        beats.append(detail.get("last_progress_at", ""))
        await orig_write(job_id, detail)

    monkeypatch.setattr(self_build_service, "write_progress_heartbeat", spy_write)
    monkeypatch.setattr(self_build_service, "call_build_model", slow)

    parts = self_build_service.split_pdf(_pdf(2))
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as ac:
        _zips, err = await self_build_tasks._vision_parse_parts_for_file(
            session, job, parts, ac,
            state=state, ref_prefix=f"job:{job.id}:file:0", config=_config(),
        )
    assert err is None
    assert state[0]["done"] is True
    # More heartbeats than the batch-start + batch-done pair → in-flight refresh ran.
    assert len(beats) >= 3, "慢批在途必须持续续心跳"
    assert all(b for b in beats)
    # The Redis mirror survives with a fresh, parseable heartbeat for the watchdog.
    mirrored = json.loads(fake.store[self_build_service.progress_key(job.id)])
    assert mirrored["last_progress_at"]


@pytest.mark.asyncio
async def test_vision_call_disables_thinking(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"pages":[{"page":1,"markdown":"x"}]}'}}],
                "usage": {"total_tokens": 5},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as ac:
        pages, _tokens, err = await self_build_service.vision_transcribe_batch(
            ac, config=_config(), pages=[b"png"], first_page=1
        )
    assert err is None and pages == ["x"]
    assert seen["enable_thinking"] is False
    assert seen["stream"] is False
