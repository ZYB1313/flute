"""v1.2.5：根治「上传阶段平台内部处理异常」——worker 用错数据库引擎。

事故复现
--------
``self_build_tasks`` 曾从 ``app.db.session`` 导入 Web 进程的会话工厂。
Celery 的 ``run_async`` 每个任务用 ``asyncio.run`` 新建事件循环，结束时只
dispose 任务专用引擎；Web 引擎的池化连接绑死在第一个任务的循环上，同一
worker 的**第二个任务**必然拿到死循环连接（"Future attached to a different
loop"），在第一个 ``commit`` 处崩溃——此时 stage 还停在 ``uploaded``，
兜底处理器把它报成 internal_error（"平台内部处理异常，并不是解析服务故障"）。

本文件钉住两件事：

1. 任务模块的会话工厂必须是 ``celery_app.get_task_session_factory``（身份断言，
   防止有人改回 Web 工厂）；并用真实的双循环 ``run_async`` 复现「第二个任务
   必须成功」。
2. 读取上传文件时的磁盘级 OSError 必须归类为 bad_file，而不是逃逸成
   internal_error。

全部打桩：不打真实 AI、不联网；数据库用测试夹具的临时库。
"""

from __future__ import annotations

import asyncio
import io
import uuid
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.models.enums import UserRole, UserStatus
from app.models.self_build import ParseJob
from app.models.user import User
from app.services import config_service, self_build_service
from app.services.credit_service import get_or_create_account
from app.services.storage import get_storage
from app.tasks import celery_app, self_build_tasks
from tests.test_self_build_vision_v123 import _pdf, _pipeline_fake


@pytest.fixture
def storage_root(tmp_path, monkeypatch):
    cfg = get_settings()
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(cfg, "storage_local_root", str(root))
    return root


async def _seed(
    session: AsyncSession, storage_root, *, filename: str, data: bytes, pages: int
) -> ParseJob:
    user = User(
        email=f"sb-engine-{uuid.uuid4().hex[:8]}@example.com",
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
    )
    session.add(user)
    await session.flush()
    await get_or_create_account(session, user_id=user.id)
    key = f"selfbuild/{user.id}/{uuid.uuid4().hex}/{filename}"
    await get_storage().put(key, io.BytesIO(data))
    job = ParseJob(
        user_id=user.id,
        title="引擎用例",
        filename=filename,
        storage_key=key,
        page_count=pages,
        error_code="",
        error_detail="",
    )
    session.add(job)
    await session.commit()
    await config_service.set_config(session, "selfbuild_api_key", "sk-test")
    await session.commit()
    return job


def test_tasks_use_worker_session_factory() -> None:
    """身份钉住：任务模块必须用 worker 引擎的工厂，而不是 Web 引擎的。"""
    assert self_build_tasks.get_session_factory is celery_app.get_task_session_factory


def test_second_task_in_same_worker_survives(
    engine: AsyncEngine, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同一 worker 连续跑两个任务（各自新事件循环），第二个不得崩溃。

    用替身引擎模拟 worker 引擎的生命周期：NullPool 指向测试临时库，
    ``run_async`` 的 finally 会 dispose 它——与生产完全同构。修复前任务
    模块用的是 Web 工厂（池化、跨循环复用），第二个任务必崩。
    """
    from urllib.parse import urlsplit, urlunsplit

    settings = get_settings()
    parts = urlsplit(settings.sqlalchemy_url)
    scratch_url = urlunsplit(
        (parts.scheme, parts.netloc, f"/{engine.url.database}", parts.query, parts.fragment)
    )
    stand_in = create_async_engine(scratch_url, poolclass=NullPool, future=True)
    factory = async_sessionmaker(
        bind=stand_in, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )
    monkeypatch.setattr(celery_app, "_task_engine", stand_in, raising=False)
    monkeypatch.setattr(celery_app, "_task_session_factory", factory, raising=False)

    async def _seed_two() -> list[uuid.UUID]:
        async with factory() as s:
            j1 = await _seed(s, storage_root, filename="一.pdf", data=_pdf(1), pages=1)
            j2 = await _seed(s, storage_root, filename="二.pdf", data=_pdf(1), pages=1)
            return [j1.id, j2.id]

    ids = asyncio.run(_seed_two())
    calls: list[str] = []
    monkeypatch.setattr(self_build_service, "call_build_model", _pipeline_fake(calls))

    outcomes = [celery_app.run_async(self_build_tasks._run(jid)) for jid in ids]
    assert outcomes[0]["ok"] is True, outcomes[0]
    assert outcomes[1]["ok"] is True, (
        f"第二个任务在同一 worker 崩溃（跨循环连接池 bug）：{outcomes[1]}"
    )

    async def _statuses() -> list[str]:
        async with factory() as s:
            return [
                str((await s.get(ParseJob, jid)).status) for jid in ids  # type: ignore[union-attr]
            ]

    assert asyncio.run(_statuses()) == ["success", "success"]


@pytest.mark.asyncio
async def test_storage_oserror_is_bad_file(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    """读上传文件时的磁盘错误应报「文件无法解析」，不是「平台内部处理异常」。"""
    job = await _seed(session, storage_root, filename="坏.pdf", data=_pdf(1), pages=1)

    class _BrokenStorage:
        async def get(self, key: str) -> bytes:
            raise OSError("disk I/O error")

        async def put(self, key: str, stream: Any) -> None:  # pragma: no cover
            raise AssertionError("不应写入")

    monkeypatch.setattr(
        "app.services.storage.get_storage", lambda: _BrokenStorage(), raising=False
    )
    monkeypatch.setattr(
        self_build_tasks, "get_session_factory", lambda: (lambda: session)
    )
    result = await self_build_tasks._run(job.id)
    assert result["ok"] is False
    assert result["reason"] == "file_missing"
    assert job.status == "failed"
    assert job.error_code == "bad_file"
    assert "平台内部处理异常" not in job.error_detail


@pytest.mark.asyncio
async def test_pool_keys_allow_empty_main_key(
    session: AsyncSession, storage_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    """v1.2.5：主 Key 留空、池条目自带 Key 时，任务不得在启动处被拦死。

    用户把 3 把 Key 全部配在模型池里（主通道留空）是合法配置：
    call_pooled_model 按条目路由 Key，启动检查应放行。
    """
    job = await _seed(session, storage_root, filename="池.pdf", data=_pdf(1), pages=1)
    await config_service.set_config(session, "selfbuild_api_key", "")
    await config_service.set_config(
        session,
        "selfbuild_model_pool",
        [{"model": "m1", "label": "甲", "api_key": "sk-pool-one"}],
    )
    await session.commit()
    calls: list[str] = []
    monkeypatch.setattr(self_build_service, "call_build_model", _pipeline_fake(calls))
    monkeypatch.setattr(
        self_build_tasks, "get_session_factory", lambda: (lambda: session)
    )
    result = await self_build_tasks._run(job.id)
    assert result["ok"] is True, result
    assert job.status == "success"
