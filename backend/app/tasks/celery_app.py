"""Celery application instance and sync/async bridge.

Why this module exists
----------------------
Celery workers run in synchronous processes, but every database operation in
this project uses async SQLAlchemy (``asyncpg`` driver). The two worlds cannot
share an event loop or a connection pool:

* A Celery worker has **no running asyncio loop** at task execution time.
* Even if one were started, the request-scoped ``AsyncSession`` from
  :func:`app.db.session.get_db` is bound to the FastAPI event loop and would
  raise ``RuntimeError`` on a different thread.

The solution implemented here is deliberately simple:

1. Each task function creates its **own** ``AsyncEngine`` and
   ``async_sessionmaker`` via :func:`_get_task_engine`. This engine is
   process-global within the worker (created once, reused across tasks) so
   connection pooling still works, but it is completely independent of the
   web server's engine.
2. Tasks call :func:`run_async` which wraps ``asyncio.run()`` to execute an
   async coroutine in a fresh event loop. Each call gets its own loop, which
   is fine because ``asyncio.run()`` tears down the loop cleanly.
3. The session created inside ``run_async`` is always committed/rolled back
   within the same ``asyncio.run()`` call, so no session leaks across loops.

Dead-letter recording
---------------------
When a task exhausts its retries, the ``on_failure`` handler logs the failure
with full context. A future enhancement could write these to a persistent
dead-letter table; for now structured logging is sufficient because the
worker's log aggregator captures them.

Configuration
-------------
Broker and result backend URLs come from
:attr:`app.core.config.Settings.broker_dsn` and
:attr:`app.core.config.Settings.result_backend_dsn`, both defaulting to the
cache Redis instance when not explicitly set.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Coroutine
from contextlib import asynccontextmanager
from typing import Any, TypeVar

from celery import Celery
from celery.signals import task_failure
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings

__all__ = ["app", "get_task_session_factory", "run_async", "task_session"]

logger = logging.getLogger("kbsite.celery")

T = TypeVar("T")

# ---------------------------------------------------------------------------
# Celery instance
# ---------------------------------------------------------------------------

_cfg = get_settings()

app = Celery(
    "kbsite",
    broker=_cfg.broker_dsn,
    backend=_cfg.result_backend_dsn,
)

app.conf.update(
    # Serialisation: JSON is safe and debuggable; avoid pickle.
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    # Timezone awareness.
    timezone=_cfg.timezone,
    enable_utc=True,
    # Retry policy for transient broker failures.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    # Result expiry: keep results for 24 h, then let Redis evict.
    result_expires=86400,
    # Worker prefetch: one task at a time per worker process, so a long
    # import does not starve mail delivery.
    worker_prefetch_multiplier=1,
    # Task routes: separate queues so maintenance never blocks mail.
    task_routes={
        "app.tasks.mail_tasks.*": {"queue": "mail"},
        "app.tasks.import_tasks.*": {"queue": "import"},
        "app.tasks.maintenance_tasks.*": {"queue": "maintenance"},
        "app.tasks.index_tasks.*": {"queue": "index"},
        # AI gateway usage flush. Routed to `maintenance` — a queue entrypoint.sh's
        # worker actually consumes (default,mail,import,index,maintenance). A
        # task routed to a queue nobody listens on sits pending forever with no
        # error anywhere; reusing a live queue avoids inventing a dead one.
        "app.tasks.ai_gateway_tasks.*": {"queue": "maintenance"},
        # v1.4: self-built library gets its OWN queue, NOT `import`.
        #
        # Why this changed: a PDF build can legitimately run 30+ minutes (MinerU
        # queues upstream), and the low-memory profile runs the main worker at
        # concurrency 1. Sharing a pool meant ONE upload occupied the only child
        # process, so ``send_verification_code`` could not run at all -- nobody
        # could log in while somebody else's book was parsing. The old comment
        # here optimised for "a queue nobody listens on"; the fix for that is to
        # ADD the listener (entrypoint default + a dedicated worker service),
        # not to share a pool with login mail.
        "app.tasks.self_build_tasks.*": {"queue": "selfbuild"},
        # V2.0.0 solve 抽取：离线批处理，复用 selfbuild 专职 worker（V-D4：
        # 运行时不调模型，抽取也不占请求路径）。不新增队列/不改 compose。
        "app.tasks.solve_tasks.*": {"queue": "selfbuild"},
        # v1.9 试用维护（提醒邮件扫描 + 数据保留清理）：路由到 maintenance，
        # 与既有看门狗同池，entrypoint 默认队列已消费它。
        "app.tasks.trial_tasks.*": {"queue": "maintenance"},
        # V2.0.3 APK 镜像巡检：低频网络任务，同走 maintenance 池。
        "app.tasks.apk_tasks.*": {"queue": "maintenance"},
        # V2.3.0 微项目复习提醒：每日一扫、每人每周至多一封，默认关。
        "app.tasks.pbl_tasks.*": {"queue": "maintenance"},
        # v4.0.0 AI 课程工作室：模型调用一两分钟，不能占主 worker（低内存档并发 1，会让
        # 登录邮件排队）。复用 selfbuild 队列——建库专职 worker 已在消费它，不改 compose。
        "app.tasks.pbl_studio_tasks.*": {"queue": "selfbuild"},
    },
    # Default queue for anything unrouted.
    task_default_queue="default",
    # ---- Time limits (v1.4) ----
    # Without these a task can run forever: the MinerU poller waits on upstream,
    # and httpx's timeouts are SOCKET-level (a server dribbling one byte every
    # 50s never trips a read timeout). A hard ceiling turns "stuck forever" into
    # a visible, retryable failure.
    #
    # soft comes first and raises SoftTimeLimitExceeded inside the task, so it can
    # mark the job failed with a plain-language reason; hard is the backstop that
    # kills a child which ignores the soft signal.
    task_soft_time_limit=1500,  # 25 min
    task_time_limit=1680,  # 28 min
)

#: Per-task overrides. The self-build pipeline needs far more wall-clock than a
#: mail send, but it must still be bounded — and its own internal budgets
#: (per-part poll ceiling) are tightened to fit inside this envelope.
app.conf.task_annotations = {
    "app.tasks.self_build_tasks.run_self_build": {
        # v1.2.4: 120 min soft / 130 min hard. A 1000-page book needs ~50 min of
        # transcription plus ~80 min of chunked building; the old 45/50 envelope
        # killed large books mid-flight. Batch/chunk-level resume makes a soft
        # limit restart cheap, and the watchdog silence ceiling (150 min) stays
        # above this hard limit so live builds are never reaped.
        "soft_time_limit": 7200,
        "time_limit": 7800,
    },
}

#: Modules imported when a worker or the beat scheduler starts.
#:
#: Importing a module is what RUNS its ``@app.task`` decorators, so this list is
#: the difference between a worker that can execute tasks and one that starts
#: cleanly with an empty registry. It replaced ``autodiscover_tasks(["app.tasks"])``,
#: which looked for a module literally named ``tasks.py`` INSIDE each listed
#: package -- i.e. ``app/tasks/tasks.py``, which has never existed. That call
#: therefore registered nothing at all: the worker booted, printed an empty
#: ``[tasks]`` section, and silently refused every task it was sent.
#:
#: ``app.tasks.beat`` is listed too, not because it defines tasks, but because
#: importing it is what assigns ``app.conf.beat_schedule``. Without it the
#: scheduler starts with an EMPTY schedule and no periodic task ever fires --
#: again with no error anywhere.
#:
#: Kept as strings (not imports) so this module stays import-cycle-free: several
#: of these modules import ``app`` back from here.
app.conf.imports = (
    "app.tasks.mail_tasks",
    "app.tasks.import_tasks",
    "app.tasks.index_tasks",
    "app.tasks.maintenance_tasks",
    "app.tasks.ai_gateway_tasks",
    "app.tasks.self_build_tasks",
    "app.tasks.solve_tasks",
    "app.tasks.trial_tasks",
    "app.tasks.apk_tasks",
    "app.tasks.pbl_tasks",
    "app.tasks.pbl_studio_tasks",
    # v2.0.5 修复：resource_tasks 一直缺席这份清单——beat 每分钟调度
    # check_resource_watermarks，worker 却从未 import 它，日志每分钟报
    # unregistered task（线上实锤）。任务定义、调度条目都在，唯独漏了注册。
    "app.tasks.resource_tasks",
    "app.tasks.beat",
)


# ---------------------------------------------------------------------------
# Sync / async bridge
# ---------------------------------------------------------------------------

_task_engine: AsyncEngine | None = None
_task_session_factory: async_sessionmaker[AsyncSession] | None = None


def _get_task_engine() -> AsyncEngine:
    """Return a worker-process-global async engine.

    Created lazily on first use within a worker process. Independent of the
    web server's engine so the two never share connections or event loops.

    Returns:
        AsyncEngine: engine configured for the task worker.
    """
    global _task_engine
    if _task_engine is None:
        cfg = get_settings()
        _task_engine = create_async_engine(
            cfg.sqlalchemy_url,
            echo=cfg.db_echo,
            future=True,
            pool_pre_ping=True,
            # Sized from configuration, not literals. Every process that touches
            # the database holds its OWN pool -- each uvicorn worker and each
            # celery child process -- and the sum has to stay under postgres
            # ``max_connections``. A 2GB host runs few of both; with these numbers
            # hardcoded there was no way to keep the total down without editing
            # source, which is how a pool that is individually reasonable becomes
            # collectively fatal.
            pool_size=cfg.task_db_pool_size,
            max_overflow=cfg.task_db_max_overflow,
            pool_recycle=1800,
        )
        # Logged with the resolved values: when a deployment hits "too many
        # clients", the first question is what each process thinks its pool is,
        # and the answer should be in the log rather than inferred from config.
        logger.info(
            "task worker engine created (pool_size=%d max_overflow=%d)",
            cfg.task_db_pool_size,
            cfg.task_db_max_overflow,
        )
    return _task_engine


def get_task_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return a session factory bound to the task worker engine.

    Returns:
        async_sessionmaker[AsyncSession]: factory for task-scoped sessions.
    """
    global _task_session_factory
    if _task_session_factory is None:
        _task_session_factory = async_sessionmaker(
            bind=_get_task_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return _task_session_factory


@asynccontextmanager
async def task_session(
    session: AsyncSession | None = None,
) -> AsyncGenerator[AsyncSession, None]:
    """Yield the session a unit of task work should use.

    Two callers, two lifetimes, one code path:

    * **A Celery worker** passes ``None`` and gets a fresh session bound to the
      worker's own engine, closed when the block exits.
    * **A test** passes the session from its own fixture, so the task sees the
      rows the test just inserted inside the fixture's transaction. The session
      is *not* closed on exit -- the caller owns it.

    Passing a session explicitly rather than monkey-patching the factory is
    deliberate. A factory override would hand the task a SECOND session bound to
    the same underlying connection as the test's, and asyncpg connections do not
    tolerate two concurrent users; the failure would surface as an opaque
    "connection is closed" rather than as the ownership problem it is.

    Args:
        session: an existing session to reuse, or None to open a new one.

    Yields:
        AsyncGenerator[AsyncSession, None]: the session to use. Commits are the
        caller's business; this wrapper never commits or rolls back, because a
        task that has already committed part of its work must not have that
        undone on the way out.
    """
    if session is not None:
        yield session
        return
    factory = get_task_session_factory()
    async with factory() as owned:
        yield owned


def run_async(coro: Coroutine[Any, Any, T]) -> T:
    """Execute an async coroutine from synchronous Celery task code.

    Creates a fresh event loop via ``asyncio.run()``, executes the coroutine,
    and tears the loop down. Each call is self-contained: no loop or session
    state leaks between calls.

    WHY THE ENGINE POOL MUST BE DISPOSED HERE
    -----------------------------------------
    The task engine is a process-global cache, but its asyncpg pool holds
    connections bound to the loop that OPENED them. ``asyncio.run`` closes that
    loop on the way out, so the next task in the same worker process would reuse
    dead-loop connections and fail with::

        got Future ... attached to a different loop

    That is not a rare race: it is EVERY second task. It stayed hidden only
    because the zip-import task had no caller until imports were moved off the
    request path. Disposing inside the still-running loop returns the pool to a
    clean state, so the next ``asyncio.run`` builds fresh connections on its own
    loop. ``dispose(close=False)`` would leak the sockets; the default waits for
    them properly.

    Args:
        coro: the coroutine to execute.

    Returns:
        T: the coroutine's return value.

    Raises:
        Exception: re-raises whatever the coroutine raises.
    """

    async def _runner() -> T:
        try:
            return await coro
        finally:
            # Only touch the engine if this task actually created one: a task
            # that never queried the database must not pay for a dispose.
            if _task_engine is not None:
                await _task_engine.dispose()

    return asyncio.run(_runner())


# ---------------------------------------------------------------------------
# Dead-letter / failure logging
# ---------------------------------------------------------------------------


@task_failure.connect
def _log_task_failure(
    sender: Any,
    task_id: str,
    exception: BaseException,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    traceback: str,
    **extra: Any,
) -> None:
    """Log exhausted retries as a structured dead-letter record.

    Args:
        sender: the task instance.
        task_id: Celery task id.
        exception: the final exception.
        args: positional arguments the task was called with.
        kwargs: keyword arguments the task was called with.
        traceback: formatted traceback string.
        extra: additional signal kwargs (unused).
    """
    logger.error(
        "DEAD_LETTER task=%s id=%s exc=%s args=%s kwargs=%s\n%s",
        sender.name,
        task_id,
        exception,
        args,
        kwargs,
        traceback,
    )
