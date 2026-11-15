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

__all__ = ["send_verification_code"]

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
