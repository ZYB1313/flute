"""v1.2.5：管理端可见任务耗时、可取消任务；worker 在分片/分块间响应取消。

钉住的行为：

1. ParseJob 有 started_at/finished_at；成功跑完两者非空；失败也记 finished_at。
2. GET /admin/self-build/jobs 投影含 started_at/finished_at/duration_seconds。
3. POST /admin/self-build/jobs/{id}/cancel：running→cancelled 并记 finished_at；
   success/cancelled 幂等原样返回；不存在→404；写审计。
4. 用户端取消也记 finished_at。
5. worker 取消检查点：视觉分片循环、MinerU 分片循环、建库分块循环——
   取消后不再调用模型/上游，返回 cancelled 而不是 failed。
6. _run 收到 cancelled 错误时不得把任务覆写成 failed。

全部打桩：不打真实 AI、不联网；数据库用测试夹具的临时库。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.main import create_app
from app.models.enums import UserRole, UserStatus
from app.models.log import AuditLog
from app.models.self_build import ParseJob
from app.models.user import User
from app.services import config_service, mineru_client, self_build_service
from app.tasks import self_build_tasks
from tests.test_self_build_vision_v123 import (  # noqa: F401 - storage_root 夹具按名注入
    _pdf,
    _pipeline_fake,
    _seed_job,
    storage_root,
)

_PREFIX = "/api/v1"


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as test_client:
        yield test_client
    app.dependency_overrides.clear()


async def _admin_headers(session: AsyncSession) -> dict[str, str]:
    from app.services.auth import create_session_pair, get_user_by_email

    email = f"sb-admin-ops-{uuid.uuid4().hex[:8]}@example.com"
    session.add(User(email=email, role=UserRole.ADMIN, status=UserStatus.ACTIVE))
    await session.flush()
    admin = await get_user_by_email(session, email)
    assert admin is not None
    pair = await create_session_pair(
        session, user=admin, audience="kb-site-admin", request_ip="127.0.0.1"
    )
    return {"Authorization": f"Bearer {pair.access_token}"}


async def _job(session: AsyncSession, *, status: str = "running") -> ParseJob:
    user = User(
        email=f"sb-ops-{uuid.uuid4().hex[:8]}@example.com",
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    await session.flush()
    job = ParseJob(
        user_id=user.id,
        title="耗时用例",
        filename="书.pdf",
        storage_key="selfbuild/x/y/书.pdf",
        page_count=2,
        status=status,
        error_code="",
        error_detail="",
    )
    session.add(job)
    await session.flush()
    return job


# ---------------------------------------------------------------------------
# 1. 生命周期时间戳
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_records_started_and_finished(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    job = await _seed_job(session, storage_root, filename="书.pdf", data=_pdf(1), pages=1)
    calls: list[str] = []
    monkeypatch.setattr(self_build_service, "call_build_model", _pipeline_fake(calls))
    monkeypatch.setattr(
        self_build_tasks, "get_session_factory", lambda: (lambda: session)
    )
    result = await self_build_tasks._run(job.id)
    assert result["ok"] is True, result
    assert job.started_at is not None, "开跑必须记开始时间"
    assert job.finished_at is not None, "跑完必须记结束时间"
    assert job.finished_at >= job.started_at


@pytest.mark.asyncio
async def test_fail_records_finished_at(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    job = await _seed_job(session, storage_root, filename="书.pdf", data=_pdf(1), pages=1)
    await config_service.set_config(session, "selfbuild_api_key", "")
    await session.commit()
    monkeypatch.setattr(
        self_build_tasks, "get_session_factory", lambda: (lambda: session)
    )
    result = await self_build_tasks._run(job.id)
    assert result["ok"] is False
    assert job.status == "failed"
    assert job.finished_at is not None, "失败也是终态，必须记结束时间"


# ---------------------------------------------------------------------------
# 2. 管理端列表投影
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_jobs_list_exposes_duration(
    client: AsyncClient, session: AsyncSession
) -> None:
    headers = await _admin_headers(session)
    done = await _job(session, status="success")
    started = datetime.now(UTC) - timedelta(seconds=120)
    done.started_at = started
    done.finished_at = started + timedelta(seconds=120)
    running = await _job(session, status="running")
    running.started_at = datetime.now(UTC) - timedelta(seconds=30)
    await session.commit()

    resp = await client.get(f"{_PREFIX}/admin/self-build/jobs", headers=headers)
    assert resp.status_code == 200, resp.text
    jobs = {j["id"]: j for j in resp.json()["data"]["jobs"]}
    assert jobs[str(done.id)]["duration_seconds"] == 120
    assert jobs[str(done.id)]["started_at"] is not None
    assert jobs[str(done.id)]["finished_at"] is not None
    live = jobs[str(running.id)]["duration_seconds"]
    assert live is not None and 25 <= live <= 120, "运行中任务按当前时刻计耗时"


# ---------------------------------------------------------------------------
# 3. 管理端取消
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_cancel_running_job(
    client: AsyncClient, session: AsyncSession
) -> None:
    headers = await _admin_headers(session)
    job = await _job(session, status="running")
    await session.commit()
    resp = await client.post(
        f"{_PREFIX}/admin/self-build/jobs/{job.id}/cancel", headers=headers
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "cancelled"
    assert job.status == "cancelled"
    assert job.error_code == "cancelled"
    assert job.finished_at is not None
    audits = (
        await session.execute(select(AuditLog).where(AuditLog.target_id == str(job.id)))
    ).scalars().all()
    assert audits, "管理员取消必须留审计记录"


@pytest.mark.asyncio
async def test_admin_cancel_terminal_job_is_idempotent(
    client: AsyncClient, session: AsyncSession
) -> None:
    headers = await _admin_headers(session)
    job = await _job(session, status="success")
    await session.commit()
    resp = await client.post(
        f"{_PREFIX}/admin/self-build/jobs/{job.id}/cancel", headers=headers
    )
    assert resp.status_code == 200, resp.text
    assert job.status == "success", "已完成任务不得被取消改写"


@pytest.mark.asyncio
async def test_admin_cancel_missing_job_404(
    client: AsyncClient, session: AsyncSession
) -> None:
    headers = await _admin_headers(session)
    resp = await client.post(
        f"{_PREFIX}/admin/self-build/jobs/{uuid.uuid4()}/cancel", headers=headers
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == 40400


@pytest.mark.asyncio
async def test_user_cancel_records_finished_at(
    client: AsyncClient, session: AsyncSession
) -> None:
    from tests.test_self_build_pool_v124 import _auth

    email = f"sb-ops-user-{uuid.uuid4().hex[:8]}@example.com"
    auth = await _auth(client, session, email)
    from app.services.auth import get_user_by_email

    user = await get_user_by_email(session, email)
    assert user is not None
    job = ParseJob(
        user_id=user.id,
        title="用户取消",
        filename="书.pdf",
        storage_key="selfbuild/x/y/书.pdf",
        page_count=1,
        status="running",
        error_code="",
        error_detail="",
    )
    session.add(job)
    await session.commit()
    resp = await client.post(
        f"{_PREFIX}/self-build/jobs/{job.id}/cancel", headers=auth
    )
    assert resp.status_code == 200, resp.text
    assert job.status == "cancelled"
    assert job.finished_at is not None


# ---------------------------------------------------------------------------
# 4. worker 取消检查点
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_vision_part_loop_stops_on_cancel(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    job = await _seed_job(session, storage_root, filename="书.pdf", data=_pdf(2), pages=2)
    parts = self_build_service.split_pdf(_pdf(2), pages_per_part=1)
    assert len(parts) == 2
    calls = 0

    async def fake_transcribe(
        client: Any, *, config: Any, pages: Any, first_page: int, should_cancel: Any = None,
        usage_sink: dict[str, int] | None = None,
    ):
        nonlocal calls
        calls += 1
        # 第一片转写期间管理员取消：下一片开始前必须看到并停下。
        job.status = "cancelled"
        await session.commit()
        return ["# 第一片"], 5, None

    monkeypatch.setattr(self_build_service, "vision_transcribe_batch", fake_transcribe)
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as client:
        zips, err = await self_build_tasks._vision_parse_parts_for_file(
            session,
            job,
            parts,
            client,
            state=state,
            ref_prefix=f"job:{job.id}",
            config={"vision": True, "pool": [], "max_concurrency": 1},
        )
    assert err is not None and err.code == "cancelled"
    assert calls == 1, "取消后不得再为下一片付模型钱"


@pytest.mark.asyncio
async def test_mineru_part_loop_stops_on_cancel(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    job = await _seed_job(session, storage_root, filename="书.pdf", data=_pdf(2), pages=2)
    parts = self_build_service.split_pdf(_pdf(2), pages_per_part=1)
    calls = 0

    async def fake_pick(session_: Any) -> None:
        nonlocal calls
        calls += 1
        job.status = "cancelled"
        await session.commit()
        return None  # no_token：第一片失败，但取消检查必须先于第二片生效

    monkeypatch.setattr(self_build_tasks, "pick_token", fake_pick)
    state: list[dict[str, Any]] = []
    async with httpx.AsyncClient() as client:
        _zips, err = await self_build_tasks._parse_parts_for_file(
            session,
            job,
            parts,
            client,
            state=state,
            ref_prefix=f"job:{job.id}",
        )
    assert err is not None and err.code == "cancelled"
    assert calls == 1, "取消后不得再尝试下一片"


@pytest.mark.asyncio
async def test_build_chunk_loop_stops_on_cancel(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    job = await _seed_job(session, storage_root, filename="书.pdf", data=_pdf(1), pages=1)
    calls = 0

    async def fake_pooled(
        client: Any, *, config: Any, messages: Any, max_tokens: int = 0,
        should_cancel: Any = None, usage_sink: dict[str, int] | None = None,
    ):
        nonlocal calls
        calls += 1
        job.status = "cancelled"
        await session.commit()
        from tests.test_self_build_vision_v123 import _build_payload_json

        return _build_payload_json(), 5, None

    monkeypatch.setattr(self_build_service, "call_pooled_model", fake_pooled)
    markdown = "第一段材料。\n\n" + "填充内容。\n\n" * 4000  # 超过单块上限，至少两块
    async with httpx.AsyncClient() as client:
        payload, _findings, _tokens, err = await self_build_tasks._build_files(
            session,
            job,
            markdown=markdown,
            image_meta=[],
            config={"vision": False, "pool": [], "max_concurrency": 1, "quality_mode": "off"},
            client=client,
        )
    assert err is not None and err.code == "cancelled"
    assert payload is None
    assert calls == 1, "取消后不得再为下一块付模型钱"


@pytest.mark.asyncio
async def test_run_keeps_cancelled_status(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch  # noqa: F811 - 夹具按名注入
) -> None:
    """取消错误不得被 _fail 覆写成 failed（用户会看到误导性的失败文案）。"""
    job = await _seed_job(session, storage_root, filename="书.pdf", data=_pdf(1), pages=1)

    async def fake_transcribe(
        client: Any, *, config: Any, pages: Any, first_page: int, should_cancel: Any = None,
        usage_sink: dict[str, int] | None = None,
    ):
        job.status = "cancelled"
        await session.commit()
        return None, 0, mineru_client.PARSE_ERRORS["cancelled"]

    monkeypatch.setattr(self_build_service, "vision_transcribe_batch", fake_transcribe)
    monkeypatch.setattr(
        self_build_tasks, "get_session_factory", lambda: (lambda: session)
    )
    result = await self_build_tasks._run(job.id)
    assert result["ok"] is False
    assert result["reason"] == "cancelled"
    assert job.status == "cancelled", "取消的任务不得被改写成 failed"
