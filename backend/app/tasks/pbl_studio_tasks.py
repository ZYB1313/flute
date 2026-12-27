"""AI Course Studio jobs (v4.0.0), routed to the ``selfbuild`` queue.

模型调用是异步 I/O、可能要一两分钟；放在请求路径上会占住 uvicorn 的单 worker，放在主 worker 上
会让登录邮件排队（低内存档并发为 1）。所以路由到建库专职 worker 已在消费的 ``selfbuild`` 队列
（不新增队列、不改 compose）。进度写在 ``pbl_authoring_sessions.progress``，浏览器每 2 秒轮询。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from app.tasks.celery_app import app, get_task_session_factory, run_async, task_session

__all__ = ["enqueue", "run_studio_job"]

logger = logging.getLogger("kbsite.tasks.pbl_studio")


#: v4.0.1：工作室专用超时。在线问答的 A2 值（首字 6s / 总 60s）是给学生等回答定的；
#: 工作室一次要写完整节课（上万 token 的 JSON），上游首字常要十几秒、全文要几分钟，
#: 套 A2 的值必然中途被掐断，表现成「模型不可用或返回格式不对」。只在后台 worker 上放宽。
STUDIO_FIRST_BYTE_SECONDS = 90.0
STUDIO_TOTAL_SECONDS = 480.0


def _studio_policy(_mode: Any) -> Any:
    from app.core.config import get_settings
    from app.services.ai_gateway.stream import TimeoutPolicy

    return TimeoutPolicy(
        connect=get_settings().ai_connect_timeout_seconds,
        first_byte=STUDIO_FIRST_BYTE_SECONDS,
        total=STUDIO_TOTAL_SECONDS,
    )


def _gateway() -> Any:
    """A gateway bound to this task's event loop (each task runs in its own loop)."""
    from app.core.cache import get_cache
    from app.services.ai_gateway.metrics import RedisUsageSink
    from app.services.ai_gateway.wiring import build_gateway

    client = get_cache().client
    if client is None:
        raise RuntimeError("Redis 客户端不可用，无法装配 AI 网关")
    return build_gateway(
        session_factory=get_task_session_factory(),
        gate_client=client,
        metrics_sink=RedisUsageSink(client=client),
        policy_factory=_studio_policy,
    )


async def _run(session_id: str, job: str, payload: dict[str, Any] | None) -> None:
    from app.services.pbl import studio

    async with task_session(None) as db:
        await studio.run_job(db, _gateway(), uuid.UUID(session_id), job, payload)


@app.task(name="app.tasks.pbl_studio_tasks.run_studio_job", soft_time_limit=2400, time_limit=2460)
def run_studio_job(session_id: str, job: str, payload: dict[str, Any] | None = None) -> None:
    """Run one studio job (outline / author / message / student)."""
    run_async(_run(session_id, job, payload))


def enqueue(session_id: uuid.UUID, job: str, payload: dict[str, Any] | None = None) -> None:
    """Queue a job; tests replace this to run inline with a scripted gateway."""
    run_studio_job.delay(str(session_id), job, payload or {})
