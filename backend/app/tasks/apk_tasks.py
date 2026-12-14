"""V2.0.3 periodic APK mirror check (GitHub scan → local cache → prune old).

路由到 maintenance 队列（与既有看门狗同池，entrypoint 默认消费）。
任务本身幂等：同版且本地文件在时直接跳过；下载先 .part 后 rename，
失败不抛（check_and_sync 返回带人话 message 的结果），beat 重复派发
也不会重复下载/误删。手动入口是后台 POST /admin/solve/apk-check。
"""

from __future__ import annotations

import logging
from typing import Any

from app.tasks.celery_app import app, run_async, task_session

__all__ = ["check_apk_update"]

logger = logging.getLogger("kbsite.tasks.apk")


async def _check_async(session: Any = None) -> dict[str, Any]:
    """Run one mirror sync inside a task session and commit config writes.

    Args:
        session: optional injected session (tests).

    Returns:
        dict[str, Any]: the check_and_sync result (never raises on network).
    """
    from app.services.apk_mirror import check_and_sync

    async with task_session(session) as db:
        result = await check_and_sync(db)
        await db.commit()
    return result


@app.task(name="app.tasks.apk_tasks.check_apk_update")
def check_apk_update() -> dict[str, Any]:
    """Scan GitHub for a newer APK and mirror it onto this server."""
    return run_async(_check_async())
