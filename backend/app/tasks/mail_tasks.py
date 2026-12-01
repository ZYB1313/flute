"""Asynchronous email delivery tasks.

Why a Celery task for mail
--------------------------
The auth service generates a verification code and stores it in the database,
but the actual SMTP/Resend delivery is offloaded to this task so that:

1. A slow SMTP handshake does not block the login/register response.
2. Transient failures (network blip, greylisting) are retried automatically
   without the user having to click "resend".
3. The retry budget (3 attempts, exponential backoff) is declared here rather
   than scattered across call sites.

The task reuses :class:`app.services.email.EmailSender` -- it does NOT
reimplement any transport logic. The sender is constructed fresh inside each
task execution because it holds no state worth caching across worker processes.
"""

from __future__ import annotations

import logging

from app.tasks.celery_app import app, run_async

__all__ = ["send_trial_reminder", "send_verification_code"]

logger = logging.getLogger("kbsite.tasks.mail")


async def _send_verification_code_async(to: str, code: str) -> None:
    """Build a fresh sender and deliver the verification email.

    Args:
        to: recipient address.
        code: the numeric verification code.

    Raises:
        MailDeliveryError: when all delivery attempts within this single
            invocation fail. Celery will retry the whole task.
    """
    from app.services.email import EmailSender

    sender = EmailSender()
    await sender.send_verification_code(to, code)


@app.task(
    bind=True,
    name="app.tasks.mail_tasks.send_verification_code",
    max_retries=3,
    default_retry_delay=30,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=300,
    acks_late=True,
)
def send_verification_code(self: object, to: str, code: str) -> dict[str, str]:
    """Send a verification code email with automatic retry.

    Called by the auth service after generating and storing a code. The task
    bridges into async via :func:`run_async` because ``EmailSender.send`` is
    an async method.

    Args:
        self: Celery task instance (bound).
        to: recipient email address.
        code: the verification code to send.

    Returns:
        dict[str, str]: ``{"status": "sent"}`` on success.

    Raises:
        Exception: propagated to Celery for retry after 3 failed attempts.
    """
    retries = getattr(self, "request", {})
    attempt = retries.get("retries", 0) + 1 if isinstance(retries, dict) else 1
    logger.info(
        "sending verification code to %s (attempt %s)", to, attempt,
    )
    run_async(_send_verification_code_async(to, code))
    logger.info("verification code sent to %s", to)
    return {"status": "sent"}


async def _send_trial_reminder_async(
    to: str, kind: str, days_left: int, data_until: str, afdian_url: str, domain: str
) -> None:
    """Deliver one trial reminder with DB-first mail settings.

    Args:
        to: recipient address.
        kind: expiring | expired.
        days_left: remaining natural days.
        data_until: retention deadline text.
        afdian_url: sponsor homepage (may be empty).
        domain: official domain text.
    """
    from app.services.config_service import get_config
    from app.services.email import send_trial_mail_with_db_settings
    from app.tasks.celery_app import get_task_session_factory

    factory = get_task_session_factory()
    async with factory() as session:
        custom = await get_config(session, f"trial_mail_{kind}_template")
        custom_dict = custom if isinstance(custom, dict) else None
        await send_trial_mail_with_db_settings(
            session,
            to,
            kind=kind,
            days_left=days_left,
            data_until=data_until,
            afdian_url=afdian_url,
            domain=domain,
            custom=custom_dict,
        )


@app.task(
    bind=True,
    name="app.tasks.mail_tasks.send_trial_reminder",
    max_retries=3,
    default_retry_delay=30,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=300,
    acks_late=True,
)
def send_trial_reminder(
    self: object,
    to: str,
    kind: str,
    days_left: int = 0,
    data_until: str = "",
    afdian_url: str = "",
    domain: str = "",
) -> dict[str, str]:
    """Send a trial reminder email with automatic retry (v1.9 需求六).

    由每日扫描任务（trial_tasks.scan_trial_reminders）派发；去重标记在
    扫描侧写，本任务只负责投递与重试。

    Args:
        self: Celery task instance (bound).
        to: recipient email address.
        kind: expiring | expired.
        days_left: remaining natural days.
        data_until: retention deadline text.
        afdian_url: sponsor homepage URL.
        domain: official site domain text.

    Returns:
        dict[str, str]: ``{"status": "sent"}`` on success.
    """
    logger.info("sending trial reminder (%s) to %s", kind, to)
    run_async(_send_trial_reminder_async(to, kind, days_left, data_until, afdian_url, domain))
    logger.info("trial reminder (%s) sent to %s", kind, to)
    return {"status": "sent"}
