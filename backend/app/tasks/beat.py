"""Celery Beat schedule definitions.

This module defines the periodic task schedule for the kb-site worker. It is
loaded by the Beat scheduler via the ``--schedule`` option or by setting
``CELERY_BEAT_SCHEDULE`` in the Celery configuration.

Schedule rationale
------------------
* **Daily maintenance** runs at 03:00 local time (Asia/Shanghai). This is
  after the typical usage peak and before business hours, so any brief lock
  contention from version pruning or log purging affects the fewest users.
* **Git sync** defaults to every 6 hours. The actual interval should be
  configured per-repository in a future enhancement; this is the fallback
  for repositories that don't specify their own cadence.

The schedule uses ``crontab`` expressions rather than ``timedelta`` intervals
so that execution times are predictable and aligned to wall-clock time rather
than drifting from the moment the worker started.
"""

from __future__ import annotations

from celery.schedules import crontab

from app.tasks.celery_app import app

__all__ = ["beat_schedule"]

# ---------------------------------------------------------------------------
# Beat schedule
# ---------------------------------------------------------------------------

beat_schedule = {
    "daily-maintenance": {
        "task": "app.tasks.maintenance_tasks.run_daily_maintenance",
        "schedule": crontab(hour=3, minute=0),
        "options": {"queue": "maintenance"},
    },
    # v1.4: the `periodic-git-sync` entry was REMOVED, not disabled.
    #
    # It scheduled `run_git_sync` every 6 hours with no arguments, but that task
    # requires batch_id/space_id/git_url — so every single run raised, i.e. the
    # deployment produced a failed task four times a day forever. Its own comment
    # admitted it was a placeholder, and nothing in the codebase dispatches git
    # sync with real arguments. A placeholder that fails loudly on a timer is
    # worse than no placeholder: it trains the operator to ignore red tasks.
    # If git sync is ever wired up, add a dispatcher that reads configured repos
    # and enqueues per-repo tasks, then schedule THAT.
    # C1: channel_usage is aggregated "by Celery every hour". Runs at the top of
    # every hour, on the `maintenance` queue the worker already consumes. It is a
    # SNAPSHOT flush (read the day's Redis totals, overwrite that day's row), so
    # a missed run is self-healing -- the next hour re-snapshots the full day.
    "flush-ai-channel-usage": {
        "task": "app.tasks.ai_gateway_tasks.flush_channel_usage",
        "schedule": crontab(minute=0),
        "options": {"queue": "maintenance"},
    },
    # J7: measure disk/memory every minute, publish the degrade state, and act
    # on the watermarks. Every minute rather than every five: a runaway log can
    # add hundreds of MB in five minutes, and the 90% line has to be caught
    # before the disk is actually full. The task itself is cheap (two reads and
    # a directory scan that only runs when a line is crossed).
    "resource-watermarks": {
        "task": "app.tasks.resource_tasks.check_resource_watermarks",
        "schedule": 60.0,
        "options": {"queue": "maintenance"},
    },
    # J6: leftover extraction directories from a SIGKILLed import. The context
    # manager normally cleans up; this catches the case where it never ran.
    "cleanup-import-temp": {
        "task": "app.tasks.maintenance_tasks.cleanup_import_temp",
        "schedule": crontab(hour=4, minute=30),
        "options": {"queue": "maintenance"},
    },
    # Paid-channel balance watchdog. Five minutes: the owner asked for
    # "auto-suspend at <= 1 CNY and auto-resume on recovery", and a prepaid
    # balance can drain fast under load -- hourly would be too slow to protect
    # the budget, and the check itself is one cheap HTTP GET per paid channel.
    "channel-balance-guard": {
        "task": "app.tasks.ai_gateway_tasks.check_channel_balances",
        "schedule": crontab(minute="*/5"),
        "options": {"queue": "maintenance"},
    },
    # v2.0.5 连通性巡检：每 5 分钟对启用的网关通道＋自建库主通道/模型池各发一次
    # 最小非流式请求（max_tokens=1），结果写 Redis 供管理端展示。只观测不处置：
    # 不改启停、不动健康分。五分钟粒度让「上游大面积失败」在用户报障前就可见。
    "channel-connectivity-probe": {
        "task": "app.tasks.ai_gateway_tasks.probe_channels",
        "schedule": crontab(minute="*/5"),
        "options": {"queue": "maintenance"},
    },
    # Activation-code pool watchdog. Ten minutes: an empty pool does not warn
    # anyone -- it shows up as a buyer who PAID and then could not get a code.
    # Ten minutes bounds that exposure while staying far cheaper than the
    # per-minute resource check; the task itself is one indexed COUNT and,
    # only when stock is actually low, one batch insert.
    "code-pool-restock": {
        "task": "app.tasks.maintenance_tasks.restock_code_pool",
        "schedule": crontab(minute="*/10"),
        "options": {"queue": "maintenance"},
    },
    # v1.4 self-build watchdog (v2.0.1: progress-aware). A hard time limit KILLS
    # the worker child, and an OOM kill or container restart does the same -- in
    # those cases no Python handler runs, so the job row stays "running" forever:
    # the UI polls a frozen progress bar and the retry endpoint refuses because the
    # job "is running". Ten minutes keeps that exposure short. The reap is now
    # driven by the per-batch progress heartbeat (selfbuild_stall_minutes, default
    # 30) rather than an absolute wall-clock ceiling, so a slow-but-alive book that
    # keeps heartbeating is never killed; only genuinely silent jobs are freed.
    "reap-stale-parse-jobs": {
        "task": "app.tasks.maintenance_tasks.reap_stale_parse_jobs",
        "schedule": crontab(minute="*/10"),
        "options": {"queue": "maintenance"},
    },
    # v1.9 试用提醒邮件：每日 03:30（Asia/Shanghai）扫描到期前 24h 与
    # 到期当天的账号，去重标记防重发，已激活自动跳过。任务自带分布式锁，
    # 多实例不重复执行；单 worker 部署同样兼容。
    "trial-reminder-scan": {
        "task": "app.tasks.trial_tasks.scan_trial_reminders",
        "schedule": crontab(hour=3, minute=30),
        "options": {"queue": "maintenance"},
    },
    # v1.9 D3 数据保留清理：每日 04:00 逻辑删除到期超 30 天未激活账号的
    # 学习数据；物理清理由后台开关 trial_data_physical_purge 控制。
    "trial-data-purge": {
        "task": "app.tasks.trial_tasks.purge_expired_trial_data",
        "schedule": crontab(hour=4, minute=0),
        "options": {"queue": "maintenance"},
    },
    # V2.0.3 APK 镜像巡检：每 30 分钟读一次 GitHub version.json（一次廉价
    # GET），发现新版才下载 APK 到本站并删旧版；同版跳过、失败不抛。
    # 站主诉求「适当时候自己扫描」——半小时粒度足够及时又不打爆 raw。
    "apk-mirror-sync": {
        "task": "app.tasks.apk_tasks.check_apk_update",
        "schedule": crontab(minute="*/30"),
        "options": {"queue": "maintenance"},
    },
    # V2.3.0 微项目复习提醒：每日 10:00 扫到期卡片，每人 7 天至多一封；
    # 总开关 pbl_review_mail_enabled 默认关，关着时这一跳只读一次配置。
    "pbl-review-reminder": {
        "task": "app.tasks.pbl_tasks.send_review_reminders",
        "schedule": crontab(hour=10, minute=0),
        "options": {"queue": "maintenance"},
    },
}

# Register the schedule on the app so `celery -A app.tasks.celery_app beat`
# picks it up automatically.
app.conf.beat_schedule = beat_schedule
