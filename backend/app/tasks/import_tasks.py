"""Import and Git sync background tasks.

Why these are Celery tasks
--------------------------
Zip imports and Git syncs can take minutes for large vaults. Running them in
the request handler would hold the HTTP connection open, risk proxy timeouts,
and block the worker thread. Offloading to Celery gives:

* Immediate 202 Accepted response with a batch id.
* Progress tracking via ``UploadBatch.stats_json`` (updated during import).
* Automatic retry on transient failures (network for git, disk for zip).

Deferred imports
----------------
This module calls the import service via **deferred import** (inside the
function body) so that the Celery app can load and register these tasks
without importing the service layer at module scope.

The contract these tasks rely on:

.. code-block:: python

    from app.services.import_service import import_zip
    from app.services.git_service import clone_and_import

    # import_zip takes a *stream* plus an optional batch_id to reuse, and
    # returns (UploadBatch, ImportReport).
    # clone_and_import takes batch_id/space_id/git_url and returns a report
    # dict ready for UploadBatch.report_json.

Git token safety
----------------
The ``git_url`` stored in ``UploadBatch`` must NEVER contain a token. The
token is passed as a separate parameter and injected into the clone URL only
in memory, inside :func:`app.services.git_service.clone_repo`. This module
enforces that separation: it receives the token as a parameter but never
writes it to the database.
"""

from __future__ import annotations

import logging
import pathlib
import uuid
from typing import Any

from app.tasks.celery_app import app, get_task_session_factory, run_async

__all__ = ["run_git_sync", "run_zip_import"]

logger = logging.getLogger("kbsite.tasks.import")


async def _update_batch_status(
    session: Any,
    batch_id: uuid.UUID,
    status: str,
    report: dict[str, Any] | None = None,
) -> None:
    """Update an UploadBatch row's status and optional report.

    Args:
        session: async database session.
        batch_id: the batch to update.
        status: new status value.
        report: optional report dict to store.
    """
    from sqlalchemy import update

    from app.models.upload import UploadBatch

    values: dict[str, Any] = {"status": status}
    if report is not None:
        values["report_json"] = report
    await session.execute(update(UploadBatch).where(UploadBatch.id == batch_id).values(**values))
    await session.commit()


async def _run_zip_import_async(
    batch_id: uuid.UUID,
    space_id: uuid.UUID,
    file_path: str,
    publish: bool = True,
) -> dict[str, Any]:
    """Execute the zip import pipeline inside an async context.

    The service layer takes a *stream*, not a path, so the file is opened here
    and closed again by the ``with``. It also takes the ``batch_id`` the
    dispatcher already created: passing it back is what keeps one batch per
    import instead of leaving the dispatched row stranded in ``RUNNING``.

    Args:
        batch_id: the UploadBatch row tracking this import.
        space_id: target library.
        file_path: path to the uploaded zip file on disk.
        publish: forwarded to the service. Must NOT be dropped: an operator who
            chose "stage as drafts" would otherwise get published nodes, i.e.
            unreviewed content visible to readers.

    Returns:
        dict[str, Any]: the import report.
    """
    factory = get_task_session_factory()
    async with factory() as session:
        try:
            # Deferred import keeps this module loadable (and its tasks
            # registrable) without importing the service at module scope.
            from app.services.import_service import import_zip

            with open(file_path, "rb") as zip_file:
                _batch, report_obj = await import_zip(
                    session,
                    batch_id=batch_id,
                    space_id=space_id,
                    zip_stream=zip_file,
                    publish=publish,
                )
            report: dict[str, Any] = report_obj.to_dict()
            await session.commit()
            return report
        except FileNotFoundError:
            logger.error("zip file missing for batch %s: %s", batch_id, file_path)
            report = {"error": f"zip 文件不存在：{file_path}"}
            await _update_batch_status(session, batch_id, "failed", report)
            return report
        except Exception as exc:
            logger.exception("zip import failed for batch %s", batch_id)
            await session.rollback()
            report = {"error": str(exc)}
            await _update_batch_status(session, batch_id, "failed", report)
            raise
        finally:
            # 落盘归档用完即删。同步路径用内存流不留文件，异步路径落了盘，
            # 不清理会让共享卷被上传包慢慢塞满（磁盘只有 40GB）。
            # 放在 finally：成功、失败、异常三条路都要清。
            try:
                pathlib.Path(file_path).unlink(missing_ok=True)
            except OSError:
                logger.warning("could not remove uploaded archive %s", file_path)


@app.task(
    bind=True,
    name="app.tasks.import_tasks.run_zip_import",
    max_retries=1,
    default_retry_delay=60,
    acks_late=True,
)
def run_zip_import(
    self: object,
    batch_id: str,
    space_id: str,
    file_path: str,
    publish: bool = True,
) -> dict[str, Any]:
    """Import a zip archive into a library.

    Args:
        self: Celery task instance (bound).
        batch_id: UUID of the UploadBatch row.
        space_id: UUID of the target Space.
        file_path: absolute path to the zip file on disk.
        publish: publish imported nodes immediately, or stage them as drafts.

    Returns:
        dict[str, Any]: the import report.
    """
    bid = uuid.UUID(batch_id)
    sid = uuid.UUID(space_id)
    logger.info("starting zip import batch=%s space=%s publish=%s", bid, sid, publish)
    return run_async(_run_zip_import_async(bid, sid, file_path, publish))


async def _run_git_sync_async(
    batch_id: uuid.UUID,
    space_id: uuid.UUID,
    git_url: str,
    git_branch: str,
    git_token: str | None = None,
) -> dict[str, Any]:
    """Clone/pull a Git repository and import its contents.

    The token is used ONLY for the clone operation and is never persisted.

    Args:
        batch_id: the UploadBatch row tracking this sync.
        space_id: target library.
        git_url: repository URL (without token).
        git_branch: branch to sync.
        git_token: optional authentication token, injected into the clone
            URL in memory only.

    Returns:
        dict[str, Any]: the import report.
    """
    factory = get_task_session_factory()
    async with factory() as session:
        try:
            from app.services.git_service import clone_and_import

            report = await clone_and_import(
                session,
                batch_id=batch_id,
                space_id=space_id,
                git_url=git_url,
                git_branch=git_branch,
                git_token=git_token,
            )
            await _update_batch_status(session, batch_id, "success", report)
            return report
        except Exception as exc:
            logger.exception("git sync failed for batch %s", batch_id)
            report = {"error": str(exc)}
            await _update_batch_status(session, batch_id, "failed", report)
            raise


@app.task(
    bind=True,
    name="app.tasks.import_tasks.run_git_sync",
    max_retries=2,
    default_retry_delay=120,
    retry_backoff=True,
    acks_late=True,
)
def run_git_sync(
    self: object,
    batch_id: str,
    space_id: str,
    git_url: str,
    git_branch: str = "main",
    git_token: str | None = None,
) -> dict[str, Any]:
    """Synchronise a library from a Git repository.

    The ``git_token`` parameter is passed through to the git service for
    authentication but is **never written to the database**. The
    ``UploadBatch.git_url`` column stores the URL without credentials.

    Args:
        self: Celery task instance (bound).
        batch_id: UUID of the UploadBatch row.
        space_id: UUID of the target Space.
        git_url: repository URL (without embedded token).
        git_branch: branch to check out.
        git_token: optional auth token for private repositories.

    Returns:
        dict[str, Any]: the sync report.
    """
    bid = uuid.UUID(batch_id)
    sid = uuid.UUID(space_id)
    logger.info("starting git sync batch=%s repo=%s branch=%s", bid, git_url, git_branch)
    return run_async(_run_git_sync_async(bid, sid, git_url, git_branch, git_token))
