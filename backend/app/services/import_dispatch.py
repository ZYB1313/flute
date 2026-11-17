"""Move zip imports off the request process onto a background worker.

把 zip 导入从请求进程挪到后台 worker。

为什么必须挪
------------
2 核 2G 的机器上只有一个 uvicorn worker。此前上传 zip 是在**接待读者的那个
进程里**当场解压、解析、入库：一个 200MB 的包既把内存顶上去，又让所有读者的
请求排队等它做完 —— 表现就是"站长一上传，全站卡死"。

挪到 Celery 后，重活落在 worker 容器里，那里有独立的内存上限，超限只会杀掉
它自己，不会连带把 API 拖下水。

三条不能省的顺序
----------------
1. **先建批次再派发**：调用方拿到 id 后要能立刻查到，否则前端轮询 404。
2. **文件必须落在共享卷**：worker 是另一个容器，只认共享卷里的路径。写进
   API 容器的本地临时目录，worker 必然 FileNotFoundError。
3. **派发失败要落痕**：broker 挂了不能让批次永远停在 queued 让前端转圈，
   也不能留下没人认领的落盘文件。

同步路径保留
------------
``import_service.import_zip`` 原样不动，测试与小库仍可当场导入。本模块只是
多了一条"落盘 + 建批次 + 派发"的路，不改导入本身的任何语义。
"""

from __future__ import annotations

import hashlib
import logging
import pathlib
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import UploadSource, UploadStatus
from app.models.upload import UploadBatch

__all__ = ["DEFAULT_UPLOAD_DIR", "dispatch_zip_import"]

logger = logging.getLogger("kbsite.import.dispatch")

#: 共享卷内的落盘目录。app 与 worker 都挂载 ``attachments:/data/storage``，
#: 所以这个路径在两个容器里指向同一份文件。**不要**改成 /tmp 之类的容器本地
#: 目录 —— worker 读不到，导入必然失败。
DEFAULT_UPLOAD_DIR = "/data/storage/uploads"


async def dispatch_zip_import(
    session: AsyncSession,
    *,
    space_id: uuid.UUID,
    zip_bytes: bytes,
    label: str | None,
    created_by: uuid.UUID | None,
    publish: bool = True,
    upload_dir: str = DEFAULT_UPLOAD_DIR,
    delay: Callable[[str, str, str], Any] | None = None,
) -> dict[str, Any]:
    """Persist the archive, create its batch, and hand the work to a worker.

    Args:
        session: database session. The batch row is flushed here so the caller
            can query it immediately; the caller owns the commit.
        space_id: target library.
        zip_bytes: the uploaded archive. Already in memory because the upload
            middleware caps the body at ``max_upload_mb``; writing it out is
            what lets a DIFFERENT container read it.
        label: human-readable batch label, usually the filename.
        created_by: acting admin, for the audit trail.
        publish: whether imported nodes are published immediately.
        upload_dir: directory on the SHARED volume. Overridable for tests.
        delay: the task dispatcher. Defaults to the real Celery task; tests
            inject a fake so no broker is needed.

    Returns:
        dict[str, Any]: ``{batch_id, dispatched, message}``. On a dispatch
        failure ``dispatched`` is False and the batch is already marked FAILED,
        so the console shows a real outcome instead of spinning forever.
    """
    if delay is None:
        from app.tasks.import_tasks import run_zip_import

        def delay(batch_id: str, sid: str, file_path: str) -> Any:
            return run_zip_import.delay(batch_id, sid, file_path, publish)

    # 整包幂等：同一个 zip 已经成功导入过这个库，就秒回"无变更"，不排队。
    #
    # 这个检查原本在 import_zip 里（同步路径）。挪到后台后必须在**派发前**也做
    # 一遍：否则重复上传同一本书会每次都建批次、落盘、排队，让 worker 白跑一遍
    # 完整管道 —— 2G 机器上这是纯浪费，而且站长看不到"早就导入过了"。
    digest = hashlib.sha256(zip_bytes).hexdigest()
    prior = (
        await session.execute(
            select(UploadBatch)
            .where(UploadBatch.space_id == space_id)
            .where(UploadBatch.archive_sha256 == digest)
            .where(UploadBatch.status == UploadStatus.SUCCESS)
            .order_by(UploadBatch.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if prior is not None:
        return {
            "batch_id": str(prior.id),
            "dispatched": False,
            "unchanged": True,
            "message": "已导入，无变更",
        }

    batch = UploadBatch(
        id=uuid.uuid4(),
        space_id=space_id,
        source=UploadSource.ZIP,
        status=UploadStatus.QUEUED,
        label=label,
        created_by=created_by,
        archive_sha256=digest,
    )
    session.add(batch)
    # flush, not commit: the caller decides the transaction boundary. The id is
    # queryable within this transaction, which is what the 202 response needs.
    await session.flush()

    directory = pathlib.Path(upload_dir)
    directory.mkdir(parents=True, exist_ok=True)
    # Name by batch id, never by the uploaded filename: a filename can contain
    # path separators or collide with another upload.
    file_path = directory / f"{batch.id}.zip"
    file_path.write_bytes(zip_bytes)

    try:
        delay(str(batch.id), str(space_id), str(file_path))
    except Exception as exc:
        # Broker down / task unregistered. Mark the batch FAILED and remove the
        # orphan file: leaving it queued would make the console spin forever,
        # and leaving the file would slowly fill the shared volume.
        logger.error("import dispatch failed for batch %s: %s", batch.id, type(exc).__name__)
        batch.status = UploadStatus.FAILED
        batch.report_json = {"error": "导入任务派发失败，请稍后重试"}
        await session.flush()
        try:
            file_path.unlink(missing_ok=True)
        except OSError:
            logger.warning("could not remove orphan upload %s", file_path)
        return {
            "batch_id": str(batch.id),
            "dispatched": False,
            "message": "导入任务派发失败，请稍后重试",
        }

    logger.info("import dispatched batch=%s space=%s", batch.id, space_id)
    return {
        "batch_id": str(batch.id),
        "dispatched": True,
        "message": "已加入后台导入队列",
    }
