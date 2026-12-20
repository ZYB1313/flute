"""Weekly recall reminder for Micro PBL learners (V2.3.0, off by default).

规划 §8.1 把提醒定位成「按遗忘曲线，不按日历事件」，并且克制：

* 总开关 ``pbl_review_mail_enabled`` 默认关，运营确认文案与发信额度后再开；
* 每人每 7 天至多一封（``pbl_mastery.reminded_at``，落库而不是 Redis，重启不丢）；
* 只提醒确实有到期卡片、账号正常的人；一封信只说有几张、大约几分钟。

任务本身幂等：先写 ``reminded_at`` 并提交，再发信。宁可漏发一封，不可重发。
"""

from __future__ import annotations

import html
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update

from app.core.cache import get_cache
from app.models.enums import UserStatus
from app.models.pbl import PblMastery
from app.models.user import User
from app.tasks.celery_app import app, run_async, task_session

__all__ = ["render_review_mail", "send_review_mail", "send_review_reminders"]

logger = logging.getLogger("kbsite.tasks.pbl")

_GAP = timedelta(days=7)
_BATCH = 500


def render_review_mail(names: list[str], total: int, url: str) -> tuple[str, str, str]:
    """Build ``(subject, text, html)`` for one reminder.

    Args:
        names: up to three due knowledge points.
        total: how many cards are due.
        url: link to the review page ("" hides the link).

    Returns:
        tuple[str, str, str]: subject, plain text and HTML bodies.
    """
    listed = "、".join(names)
    subject = f"有 {total} 个知识点到了该回想的时候"
    lead = f"你之前在微项目里学过的 {listed}{' 等' if total > len(names) else ''}，隔了一段时间，"
    body = f"{lead}现在回想一下记得最牢。每张卡片大约半分钟。"
    tail = "这封信每周最多一封，没有到期的内容就不会发。"
    text = f"{body}\n\n{url}\n\n{tail}" if url else f"{body}\n\n{tail}"
    link = f'<p><a href="{html.escape(url)}">去复习</a></p>' if url else ""
    page = f"<p>{html.escape(body)}</p>{link}<p style='color:#888'>{tail}</p>"
    return subject, text, page


async def _send_review_reminders_async(session: Any = None) -> dict[str, Any]:
    """Pick learners with due cards and queue at most one mail each per week."""
    from app.core.config import get_settings
    from app.services.config_service import get_config

    if not await get_cache().consume_nonce("pbl:review-mail:lock", ttl=600):
        return {"skipped": "locked"}
    sent = 0
    async with task_session(session) as db:
        if await get_config(db, "pbl_review_mail_enabled", default=False) is not True:
            return {"skipped": "disabled"}
        if await get_config(db, "pbl_enabled", default=True) is False:
            return {"skipped": "pbl_disabled"}
        now = datetime.now(UTC)
        is_due = PblMastery.due_at <= now
        rows = (
            await db.execute(
                select(
                    User.id,
                    User.email,
                    func.count().filter(is_due),
                    func.array_agg(PblMastery.knowledge).filter(is_due),
                )
                .join(PblMastery, PblMastery.user_id == User.id)
                .where(User.status == UserStatus.ACTIVE, PblMastery.deleted_at.is_(None))
                .group_by(User.id, User.email)
                .having(
                    func.count().filter(is_due) > 0,
                    func.coalesce(func.max(PblMastery.reminded_at), now - _GAP) <= now - _GAP,
                )
                .limit(_BATCH)
            )
        ).all()
        domain = get_settings().trial_mail_domain
        url = f"https://{domain}/app/project/review" if domain else ""
        queue: list[tuple[str, tuple[str, str, str]]] = []
        for user_id, email, total, names in rows:
            await db.execute(
                update(PblMastery).where(PblMastery.user_id == user_id).values(reminded_at=now)
            )
            queue.append((email, render_review_mail(sorted(names)[:3], int(total), url)))
        await db.commit()
        for email, (subject, text, page) in queue:
            send_review_mail.delay(email, subject, text, page)
            sent += 1
    logger.info("pbl review reminders queued: %s", sent)
    return {"queued": sent}


async def _deliver(to: str, subject: str, text: str, page: str) -> None:
    from app.services.email import send_plain_with_db_settings
    from app.tasks.celery_app import get_task_session_factory

    async with get_task_session_factory()() as session:
        await send_plain_with_db_settings(session, to, subject=subject, text=text, html=page)


@app.task(name="app.tasks.pbl_tasks.send_review_mail", max_retries=0)
def send_review_mail(to: str, subject: str, text: str, page: str) -> dict[str, str]:
    """Deliver one reminder; a failed one is dropped, next week brings another."""
    run_async(_deliver(to, subject, text, page))
    return {"status": "sent"}


@app.task(name="app.tasks.pbl_tasks.send_review_reminders")
def send_review_reminders() -> dict[str, Any]:
    """Daily scan (beat 10:00 Asia/Shanghai); the weekly cap lives in the query."""
    return run_async(_send_review_reminders_async())
