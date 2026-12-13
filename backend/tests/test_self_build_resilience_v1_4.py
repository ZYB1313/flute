"""v1.4 resilience: queue isolation, time limits, and the stalled-job watchdog.

The three failures these tests exist to prevent
-----------------------------------------------
1. **Login starvation.** The low-memory worker runs at concurrency 1. When the
   self-build task shared its pool, one 30-minute PDF build occupied the only child
   and ``send_verification_code`` could not run — nobody could log in. The fix is a
   separate queue, so these tests pin the ROUTING and the compose queue lists, not
   just the Python.
2. **Hang forever.** httpx timeouts are per socket operation, so an upstream
   dribbling bytes never trips them. Every call is now also wrapped in a total
   timeout, and the task has soft/hard limits.
3. **Zombie job.** A hard time limit KILLS the child; an OOM kill or restart does
   the same. No Python handler runs, so the row stays ``running``: the UI polls a
   frozen bar and retry is refused because the job "is running". The watchdog frees
   it — and must NOT free a job that is legitimately still working.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import UserRole, UserStatus
from app.models.self_build import ParseJob
from app.models.user import User

_BACKEND = Path(__file__).resolve().parent.parent
_DEPLOY = _BACKEND.parent / "deploy"


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    return user


async def _job(
    session: AsyncSession,
    user: User,
    *,
    status: str = "running",
    silent_minutes: int = 0,
    title: str = "书",
) -> ParseJob:
    job = ParseJob(
        user_id=user.id,
        title=title,
        filename="b.pdf",
        storage_key="k",
        status=status,
        stage="parsing",
        error_code="",
        error_detail="",
    )
    session.add(job)
    await session.flush()
    if silent_minutes:
        # TimestampMixin sets updated_at on write; force it into the past to
        # simulate a worker that died without touching the row again.
        job.updated_at = datetime.now(UTC) - timedelta(minutes=silent_minutes)
        await session.flush()
    return job


# ---------------------------------------------------------------------------
# 1. Queue isolation — the login-starvation fix
# ---------------------------------------------------------------------------


def test_self_build_has_its_own_queue() -> None:
    """It must NOT share `import`/`mail`: that is what starved login codes."""
    from app.tasks.celery_app import app as celery

    route = celery.conf.task_routes["app.tasks.self_build_tasks.*"]
    assert route["queue"] == "selfbuild"
    mail = celery.conf.task_routes["app.tasks.mail_tasks.*"]
    assert mail["queue"] != route["queue"]


def test_time_limits_are_configured() -> None:
    """Without these a task can run forever (probed: none existed before)."""
    from app.tasks.celery_app import app as celery

    assert celery.conf.task_soft_time_limit > 0
    assert celery.conf.task_time_limit > celery.conf.task_soft_time_limit
    ann = celery.conf.task_annotations["app.tasks.self_build_tasks.run_self_build"]
    # The build needs longer than a mail send, but still bounded.
    assert ann["soft_time_limit"] > celery.conf.task_soft_time_limit
    assert ann["time_limit"] > ann["soft_time_limit"]


def test_entrypoint_default_queues_include_selfbuild() -> None:
    """A routed queue nobody listens on leaves uploads pending forever, silently."""
    text = (_BACKEND / "entrypoint.sh").read_text(encoding="utf-8")
    assert "default,mail,import,index,maintenance,selfbuild" in text


def test_low_memory_main_worker_excludes_selfbuild() -> None:
    """The concurrency-1 worker must not consume the long-running queue.

    Asserted on the MERGED compose config, not on one file's text: the dedicated
    worker is defined in the base file and only overridden in the low-memory one,
    so a per-file string check would pass while the effective config was wrong.
    """
    import shutil
    import subprocess

    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker not installed")
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [
            docker,
            "compose",
            "-f",
            str(_DEPLOY / "docker-compose.yml"),
            "-f",
            str(_DEPLOY / "docker-compose.low-memory.yml"),
            "--env-file",
            str(_DEPLOY.parent / ".env"),
            "config",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )
    if proc.returncode != 0:
        pytest.skip(f"docker compose unavailable: {proc.stderr[:200]}")
    import yaml

    services = yaml.safe_load(proc.stdout)["services"]
    main = services["worker"]["environment"]
    dedicated = services["worker-selfbuild"]["environment"]
    assert "selfbuild" not in main["CELERY_QUEUES"].split(",")
    assert dedicated["CELERY_QUEUES"] == "selfbuild"
    # Both must still reach the database and broker — a YAML merge key would have
    # dropped these, which is exactly the trap this asserts against.
    for env in (main, dedicated):
        assert env.get("POSTGRES_HOST") == "postgres"
        assert env.get("REDIS_HOST") == "redis"


def test_base_stack_defines_a_dedicated_worker() -> None:
    text = (_DEPLOY / "docker-compose.yml").read_text(encoding="utf-8")
    assert "worker-selfbuild:" in text
    assert "kbsite-worker-selfbuild" in text


def test_watchdog_is_scheduled() -> None:
    from app.tasks.beat import beat_schedule

    entry = beat_schedule["reap-stale-parse-jobs"]
    assert entry["task"] == "app.tasks.maintenance_tasks.reap_stale_parse_jobs"
    assert entry["options"]["queue"] == "maintenance"


# ---------------------------------------------------------------------------
# 2. Total timeouts, not just socket timeouts
# ---------------------------------------------------------------------------


def test_every_upstream_call_is_wrapped_in_a_total_timeout() -> None:
    """httpx's timeout is per-operation; a slow-drip server never trips it."""
    import inspect

    from app.services import mineru_client, self_build_service

    for module, calls in (
        (mineru_client, 4),  # request urls / upload / poll / download
        (self_build_service, 1),  # model call
    ):
        source = inspect.getsource(module)
        assert source.count("asyncio.wait_for") >= calls, module.__name__


@pytest.mark.asyncio
async def test_total_timeout_maps_to_a_retryable_wait_message() -> None:
    """A timeout must read as "wait and retry", never as a raw traceback."""

    from app.services.mineru_client import explain_error

    info = explain_error(exc=TimeoutError())
    assert info.code == "timeout"
    assert info.retryable is True
    assert "重试" in info.message


# ---------------------------------------------------------------------------
# 3. Watchdog — frees zombies, spares live work
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_watchdog_frees_a_silent_running_job(session: AsyncSession) -> None:
    from app.tasks.maintenance_tasks import _reap_stale_parse_jobs_async

    user = await _user(session, "wd-zombie@example.com")
    job = await _job(session, user, silent_minutes=90)
    result = await _reap_stale_parse_jobs_async(60, session)
    assert result["reaped_count"] == 1
    await session.refresh(job)
    assert job.status == "failed"
    assert job.error_code == "stalled"
    # The message must invite a retry and promise no double charge.
    assert "重试" in job.error_detail
    assert "不会重复计费" in job.error_detail


@pytest.mark.asyncio
async def test_watchdog_spares_a_job_still_making_progress(session: AsyncSession) -> None:
    """Positive control: a live build must never be reaped mid-flight."""
    from app.tasks.maintenance_tasks import _reap_stale_parse_jobs_async

    user = await _user(session, "wd-live@example.com")
    job = await _job(session, user, silent_minutes=5)
    result = await _reap_stale_parse_jobs_async(60, session)
    assert result["reaped_count"] == 0
    await session.refresh(job)
    assert job.status == "running"


@pytest.mark.asyncio
async def test_watchdog_is_progress_aware_not_absolute() -> None:
    """v2.0.1：看门狗按进度心跳判停滞，不再用绝对墙钟阈值误杀慢任务。

    默认窗口由 selfbuild_stall_minutes 配置（缺省 30 分钟），且任务签名不再
    硬编码一个必须大于硬时限的绝对分钟数——活着但慢的任务只要持续心跳就不被回收。
    """
    import inspect

    from app.services.self_build_service import _STALL_MINUTES_DEFAULT
    from app.tasks.maintenance_tasks import reap_stale_parse_jobs

    default_minutes = inspect.signature(reap_stale_parse_jobs).parameters[
        "minutes"
    ].default
    assert default_minutes is None, "默认走可配停滞窗口，而非硬编码绝对阈值"
    assert _STALL_MINUTES_DEFAULT == 30


@pytest.mark.asyncio
async def test_watchdog_leaves_terminal_jobs_alone(session: AsyncSession) -> None:
    from app.tasks.maintenance_tasks import _reap_stale_parse_jobs_async

    user = await _user(session, "wd-terminal@example.com")
    done = await _job(session, user, status="success", silent_minutes=500, title="done")
    cancelled = await _job(
        session, user, status="cancelled", silent_minutes=500, title="cancelled"
    )
    result = await _reap_stale_parse_jobs_async(60, session)
    assert result["reaped_count"] == 0
    await session.refresh(done)
    await session.refresh(cancelled)
    assert done.status == "success"
    assert cancelled.status == "cancelled"


@pytest.mark.asyncio
async def test_watchdog_also_frees_a_never_started_job(session: AsyncSession) -> None:
    """A pending job whose dispatch was lost must not sit queued forever."""
    from app.tasks.maintenance_tasks import _reap_stale_parse_jobs_async

    user = await _user(session, "wd-pending@example.com")
    job = await _job(session, user, status="pending", silent_minutes=120)
    result = await _reap_stale_parse_jobs_async(60, session)
    assert result["reaped_count"] == 1
    await session.refresh(job)
    assert job.status == "failed"


@pytest.mark.asyncio
async def test_watchdog_is_idempotent(session: AsyncSession) -> None:
    from app.tasks.maintenance_tasks import _reap_stale_parse_jobs_async

    user = await _user(session, "wd-twice@example.com")
    await _job(session, user, silent_minutes=90)
    first = await _reap_stale_parse_jobs_async(60, session)
    second = await _reap_stale_parse_jobs_async(60, session)
    assert first["reaped_count"] == 1
    assert second["reaped_count"] == 0


# ---------------------------------------------------------------------------
# 4. Queue/degradation visibility — per-user only
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_queue_ahead_counts_only_the_callers_jobs(session: AsyncSession) -> None:
    """A site-wide depth would leak how many books other people are building."""
    from app.api.v1.self_build import _queue_ahead

    mine = await _user(session, "q-mine@example.com")
    other = await _user(session, "q-other@example.com")
    await _job(session, other, title="theirs-1")
    await _job(session, other, title="theirs-2")
    first = await _job(session, mine, title="mine-1")
    # Make the second job strictly newer so ordering is deterministic.
    second = await _job(session, mine, title="mine-2")
    second.created_at = first.created_at + timedelta(seconds=5)
    await session.flush()

    assert await _queue_ahead(session, second) == 1
    assert await _queue_ahead(session, first) == 0


@pytest.mark.asyncio
async def test_queue_ahead_is_none_for_finished_jobs(session: AsyncSession) -> None:
    from app.api.v1.self_build import _queue_ahead

    user = await _user(session, "q-done@example.com")
    job = await _job(session, user, status="success")
    assert await _queue_ahead(session, job) is None


@pytest.mark.asyncio
async def test_degraded_only_when_every_account_is_out_of_budget(
    session: AsyncSession,
) -> None:
    """One account with headroom means work still goes out at normal priority."""
    from app.api.v1.self_build import _upstream_degraded
    from app.models.self_build import MinerUToken

    today = datetime.now(UTC).date()

    def token(name: str, group: str, used: int) -> MinerUToken:
        return MinerUToken(
            name=name,
            token_encrypted="ct",
            account_group=group,
            daily_priority_pages=2000,
            day_pages=used,
            day_key=today,
            enabled=True,
            last_error="",
        )

    session.add(token("a1", "acct-1", 2000))
    session.add(token("a2", "acct-2", 100))
    await session.flush()
    assert await _upstream_degraded(session) is False

    session.add(token("a3", "acct-2", 1900))
    await session.flush()
    # acct-2 now 2000/2000 as well -> every account exhausted.
    assert await _upstream_degraded(session) is True


@pytest.mark.asyncio
async def test_degraded_is_false_with_no_tokens(session: AsyncSession) -> None:
    """No tokens is a configuration problem, not congestion."""
    from app.api.v1.self_build import _upstream_degraded

    assert await _upstream_degraded(session) is False
