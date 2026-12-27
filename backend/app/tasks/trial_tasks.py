"""Daily trial maintenance: reminder mails and data retention purge (v1.9).

两个每日任务，均路由到 maintenance 队列（与既有看门狗同池）：

* ``scan_trial_reminders``：到期前 24h 与到期当天各发一封提醒邮件。
  去重标记走 Redis（SET NX EX，键含用户+类型+北京日期），已激活用户
  自动跳过；多实例不重复执行（consume_nonce 式分布式锁）。
* ``purge_expired_trial_data``：到期超 30 天未激活账号的学习数据逻辑
  删除（D3，highlights/learning_entries.deleted_at）；物理清理留后台
  开关 trial_data_physical_purge，默认只逻辑删除。激活即恢复（redeem
  路径调 restore_trial_data）。

单 worker 约束兼容：任务本身幂等（去重标记 + trial_data_purged_at），
即便 beat 重复派发也不会重复发信/重复清理。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult

from app.core.cache import get_cache
from app.models.enums import AuditAction, UserRole, UserStatus
from app.models.highlight import Highlight
from app.models.learning import LearningEntry
from app.models.sponsor_lookup import DATA_RETENTION_DAYS
from app.models.user import User
from app.services.access_service import beijing_date
from app.services.audit import write_audit
from app.tasks.celery_app import app, run_async, task_session

__all__ = ["purge_expired_trial_data", "scan_trial_reminders"]

logger = logging.getLogger("kbsite.tasks.trial")

#: 提醒去重键 TTL：48h 足够覆盖「到期前 24h」与「到期当天」两个窗口，
#: 且跨天后自然失效不会永久占键。
_MAIL_DEDUP_TTL = 48 * 3600
#: 任务级分布式锁 TTL（秒）：大于任务最长运行时间即可。
_TASK_LOCK_TTL = 600


async def _scan_trial_reminders_async(session: Any = None) -> dict[str, Any]:
    """Scan trial accounts and dispatch reminder mails (需求六).

    Args:
        session: optional injected session (tests).

    Returns:
        dict[str, Any]: counters of dispatched mails per kind.
    """
    from app.models.activation import License
    from app.services.config_service import get_config
    from app.tasks.mail_tasks import send_trial_reminder

    store = get_cache()
    # 多实例锁：拿不到锁直接返回（另一个实例正在跑）。
    if not await store.consume_nonce("trial:reminder:lock", ttl=_TASK_LOCK_TTL):
        return {"skipped": "locked"}

    sent = {"expiring": 0, "expired": 0}
    async with task_session(session) as db:
        cfg_enabled = await get_config(db, "trial_enabled", default=True)
        if cfg_enabled is False:
            return {"skipped": "trial_disabled"}
        # 爱发电关闭（已切到收款码）后，提醒邮件不再引导去爱发电。
        afdian_url = ""
        if await get_config(db, "afdian_enabled", default=False):
            afdian_url = str(await get_config(db, "afdian_home_url", default="") or "")
        from app.core.config import get_settings

        domain = get_settings().trial_mail_domain
        now = datetime.now(UTC)
        today = beijing_date(now)
        rows = (
            (
                await db.execute(
                    select(User).where(
                        User.trial_started_at.is_not(None),
                        User.trial_end.is_not(None),
                        User.status == UserStatus.ACTIVE,
                        User.role != UserRole.ADMIN,
                    )
                )
            )
            .scalars()
            .all()
        )
        for user in rows:
            # 已激活（有 licence）自动跳过。
            has_licence = await db.scalar(
                select(License.id).where(License.user_id == user.id).limit(1)
            )
            if has_licence is not None:
                continue
            trial_end = user.trial_end
            if trial_end is None:
                continue
            end_day = beijing_date(trial_end)
            data_until_dt = trial_end + timedelta(days=DATA_RETENTION_DAYS)
            until_day = beijing_date(data_until_dt)
            data_until = f"{until_day.month} 月 {until_day.day} 日"
            # 到期前 24h：到期日的前一天（北京自然日口径）。
            kind: str | None = None
            days_left = 0
            if today == end_day - timedelta(days=1):
                kind = "expiring"
                days_left = 1
            elif today == end_day:
                kind = "expired"
            if kind is None:
                continue
            dedup_key = store.key("trialmail", str(user.id), kind, today.isoformat())
            if not await store.consume_nonce(dedup_key, ttl=_MAIL_DEDUP_TTL):
                continue  # 今天已发过
            send_trial_reminder.delay(user.email, kind, days_left, data_until, afdian_url, domain)
            sent[kind] += 1
            await write_audit(
                db,
                action=AuditAction.TRIAL_MAIL_SENT,
                target_type="user",
                target_id=str(user.id),
                detail={"kind": kind, "day": today.isoformat()},
            )
        await db.commit()
    logger.info("trial reminder scan done: %s", sent)
    return sent


@app.task(name="app.tasks.trial_tasks.scan_trial_reminders")
def scan_trial_reminders() -> dict[str, Any]:
    """Daily reminder scan (beat 03:30 Asia/Shanghai).

    Returns:
        dict[str, Any]: dispatch counters.
    """
    return run_async(_scan_trial_reminders_async())


async def _purge_expired_trial_data_async(session: Any = None) -> dict[str, Any]:
    """Logically delete learning data of accounts expired > 30 days (D3).

    Args:
        session: optional injected session (tests).

    Returns:
        dict[str, Any]: purged account count and row counts.
    """
    from app.models.activation import License
    from app.services.access_service import trial_config

    store = get_cache()
    if not await store.consume_nonce("trial:purge:lock", ttl=_TASK_LOCK_TTL):
        return {"skipped": "locked"}

    purged_accounts = 0
    purged_rows = {
        "highlights": 0,
        "learning_entries": 0,
        "solve_attempts": 0,
        "solve_error_items": 0,
        "pbl_rows": 0,
        "feynman_sessions": 0,
    }
    async with task_session(session) as db:
        cfg = await trial_config(db)
        now = datetime.now(UTC)
        cutoff = now - timedelta(days=DATA_RETENTION_DAYS)
        rows = (
            (
                await db.execute(
                    select(User).where(
                        User.trial_started_at.is_not(None),
                        User.trial_end.is_not(None),
                        User.trial_end <= cutoff,
                        User.trial_data_purged_at.is_(None),
                        User.status != UserStatus.DELETED,
                    )
                )
            )
            .scalars()
            .all()
        )
        for user in rows:
            has_licence = await db.scalar(
                select(License.id).where(License.user_id == user.id).limit(1)
            )
            if has_licence is not None:
                continue  # 已激活不清理
            hl = await db.execute(
                update(Highlight)
                .where(Highlight.user_id == user.id, Highlight.deleted_at.is_(None))
                .values(deleted_at=now)
            )
            le = await db.execute(
                update(LearningEntry)
                .where(LearningEntry.user_id == user.id, LearningEntry.deleted_at.is_(None))
                .values(deleted_at=now)
            )
            purged_rows["highlights"] += int(hl.rowcount or 0)
            purged_rows["learning_entries"] += int(le.rowcount or 0)
            # V2.0.0（V-C1）：solve 用户态两表同口径逻辑删除。步骤/事件表
            # 无 deleted_at，随 attempt 的软删在查询层一并不可见。
            from app.models.solve import SolveAttempt, SolveErrorItem

            # ``rowcount`` lives on ``CursorResult``; ``execute`` is annotated
            # as the base ``Result`` (same narrowing as mastery_service).
            sa_result = cast(
                "CursorResult[Any]",
                await db.execute(
                    update(SolveAttempt)
                    .where(SolveAttempt.user_id == user.id, SolveAttempt.deleted_at.is_(None))
                    .values(deleted_at=now)
                ),
            )
            sei_result = cast(
                "CursorResult[Any]",
                await db.execute(
                    update(SolveErrorItem)
                    .where(SolveErrorItem.user_id == user.id, SolveErrorItem.deleted_at.is_(None))
                    .values(deleted_at=now)
                ),
            )
            purged_rows["solve_attempts"] += int(sa_result.rowcount or 0)
            purged_rows["solve_error_items"] += int(sei_result.rowcount or 0)
            # V2.3.0：微项目学习记录同口径逻辑删除。解锁与评审记录不动——那是
            # 已经付过的钱（或用掉的免费次数），恢复后不能重新计。
            from app.models.pbl import PblEvent, PblMastery, PblSession

            pbl_rows = 0
            for model in (PblSession, PblMastery):
                gone = await db.execute(
                    update(model)
                    .where(model.user_id == user.id, model.deleted_at.is_(None))
                    .values(deleted_at=now)
                )
                pbl_rows += int(getattr(gone, "rowcount", 0) or 0)
            purged_rows["pbl_rows"] += pbl_rows
            # v3.3.0：费曼对话树同口径逻辑删除（节点随会话不可见）。
            from app.models.feynman_tree import FeynmanSession

            trees = await db.execute(
                update(FeynmanSession)
                .where(FeynmanSession.user_id == user.id, FeynmanSession.deleted_at.is_(None))
                .values(deleted_at=now)
            )
            purged_rows["feynman_sessions"] += int(getattr(trees, "rowcount", 0) or 0)
            user.trial_data_purged_at = now
            purged_accounts += 1
            await write_audit(
                db,
                action=AuditAction.TRIAL_DATA_PURGE,
                target_type="user",
                target_id=str(user.id),
                detail={
                    "highlights": int(hl.rowcount or 0),
                    "learning_entries": int(le.rowcount or 0),
                    "solve_attempts": int(sa_result.rowcount or 0),
                    "solve_error_items": int(sei_result.rowcount or 0),
                    "pbl_rows": pbl_rows,
                    "physical": cfg.physical_purge,
                },
            )
            if cfg.physical_purge:
                # 后台开关打开才物理删除（D3：逻辑删除优先）。
                from sqlalchemy import delete

                from app.models.solve import SolveEvent, SolveStep

                await db.execute(delete(Highlight).where(Highlight.user_id == user.id))
                await db.execute(delete(LearningEntry).where(LearningEntry.user_id == user.id))
                # solve 子表先删（FK 指向 attempts），再删两个用户态主表。
                attempt_ids = select(SolveAttempt.id).where(SolveAttempt.user_id == user.id)
                await db.execute(delete(SolveEvent).where(SolveEvent.attempt_id.in_(attempt_ids)))
                await db.execute(delete(SolveStep).where(SolveStep.attempt_id.in_(attempt_ids)))
                await db.execute(delete(SolveErrorItem).where(SolveErrorItem.user_id == user.id))
                await db.execute(delete(SolveAttempt).where(SolveAttempt.user_id == user.id))
                await db.execute(delete(FeynmanSession).where(FeynmanSession.user_id == user.id))
                await db.execute(delete(PblEvent).where(PblEvent.user_id == user.id))
                await db.execute(delete(PblSession).where(PblSession.user_id == user.id))
                await db.execute(delete(PblMastery).where(PblMastery.user_id == user.id))
        if purged_accounts:
            await db.commit()
    logger.info("trial data purge done: accounts=%s rows=%s", purged_accounts, purged_rows)
    return {"purged_accounts": purged_accounts, **purged_rows}


@app.task(name="app.tasks.trial_tasks.purge_expired_trial_data")
def purge_expired_trial_data() -> dict[str, Any]:
    """Daily retention purge (beat 04:00 Asia/Shanghai).

    Returns:
        dict[str, Any]: purge counters.
    """
    return run_async(_purge_expired_trial_data_async())
