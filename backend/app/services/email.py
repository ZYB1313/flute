"""Email delivery (A1 / A8).

Three interchangeable backends behind one :class:`EmailSender` facade:

* ``dev``    -- prints the code to the log and returns it, so a fresh clone
  can exercise registration and login with no SMTP account. Gated: the
  production guard in :mod:`app.core.config` refuses to boot with
  ``MAIL_BACKEND=dev``, so this can never leak into production.
* ``smtp``   -- real delivery over SMTP_SSL or STARTTLS.
* ``resend`` -- real delivery over the Resend HTTP API.

The sender is deliberately synchronous-free at the call site: ``send`` is
async. SMTP runs in a worker thread (``asyncio.to_thread``) because
``smtplib`` is blocking and must never stall the event loop.

Nothing here logs a code in non-dev mode and nothing here retries: a
verification code that fails to send should fail fast so the caller can
tell the user to try again, rather than silently queueing a stale code.
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
from abc import ABC, abstractmethod
from email.message import EmailMessage
from typing import TYPE_CHECKING, Final

import httpx

from app.core.config import Settings, get_settings

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

__all__ = [
    "EmailSender",
    "MailDeliveryError",
    "get_email_sender",
    "reset_email_sender",
    "send_code_with_db_settings",
]

logger = logging.getLogger("kbsite.mail")

_DEFAULT_TIMEOUT: Final[float] = 10.0


class MailDeliveryError(RuntimeError):
    """Raised when a real delivery backend cannot hand off the message.

    Carries only a generic message; the underlying exception (which may
    embed hostnames or credentials in its repr) is logged, never raised
    to the client.
    """


class _Backend(ABC):
    """One concrete delivery mechanism."""

    @abstractmethod
    async def send(self, to: str, subject: str, body_text: str) -> None:
        """Deliver a plaintext message.

        Args:
            to: recipient address.
            subject: subject line.
            body_text: plaintext body.

        Raises:
            MailDeliveryError: on any delivery failure.
        """


class _DevBackend(_Backend):
    """Logs the message instead of sending it (A8)."""

    async def send(self, to: str, subject: str, body_text: str) -> None:
        """Print the message to the log.

        Args:
            to: recipient address.
            subject: subject line.
            body_text: plaintext body.
        """
        # DEV_MODE only. The production guard forbids MAIL_BACKEND=dev, so
        # printing the body (which contains the code) is safe here and is
        # the entire point: local debugging without an SMTP account.
        logger.info(
            "[dev-mail] to=%s subject=%r\n%s",
            to,
            subject,
            body_text,
        )


class _SmtpBackend(_Backend):
    """Delivers over SMTP, blocking calls pushed to a worker thread."""

    def __init__(self, cfg: Settings) -> None:
        """Capture the SMTP settings.

        Args:
            cfg: application settings.
        """
        self._cfg = cfg

    async def send(self, to: str, subject: str, body_text: str) -> None:
        """Deliver via SMTP.

        Args:
            to: recipient address.
            subject: subject line.
            body_text: plaintext body.

        Raises:
            MailDeliveryError: when the SMTP handshake or transfer fails.
        """
        await asyncio.to_thread(self._send_sync, to, subject, body_text)

    def _send_sync(self, to: str, subject: str, body_text: str) -> None:
        """Blocking SMTP delivery, run in a worker thread.

        Args:
            to: recipient address.
            subject: subject line.
            body_text: plaintext body.

        Raises:
            MailDeliveryError: wrapping any SMTP/OS error.
        """
        cfg = self._cfg
        msg = EmailMessage()
        msg["From"] = cfg.smtp_from or cfg.smtp_user
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body_text)

        try:
            if cfg.smtp_use_tls and not cfg.smtp_starttls:
                # Implicit TLS (port 465 style): TLS from the first byte.
                with smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=_DEFAULT_TIMEOUT) as s:
                    if cfg.smtp_user:
                        s.login(cfg.smtp_user, cfg.smtp_password)
                    s.send_message(msg)
            else:
                # Plaintext connect then upgrade via STARTTLS (port 587 style).
                with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=_DEFAULT_TIMEOUT) as s:
                    s.ehlo()
                    if cfg.smtp_starttls:
                        s.starttls()
                        s.ehlo()
                    if cfg.smtp_user:
                        s.login(cfg.smtp_user, cfg.smtp_password)
                    s.send_message(msg)
        except (smtplib.SMTPException, OSError) as exc:
            # Log the detail for the operator; surface only a generic error.
            logger.error("SMTP delivery to %s failed: %s", to, exc)
            raise MailDeliveryError("邮件发送失败，请稍后重试") from exc


class _ResendBackend(_Backend):
    """Delivers over the Resend HTTP API."""

    def __init__(self, cfg: Settings) -> None:
        """Capture settings.

        Args:
            cfg: application settings.
        """
        self._cfg = cfg

    async def send(self, to: str, subject: str, body_text: str) -> None:
        """POST the message to Resend.

        Args:
            to: recipient address.
            subject: subject line.
            body_text: plaintext body.

        Raises:
            MailDeliveryError: on HTTP or transport failure.
        """
        cfg = self._cfg
        try:
            async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT) as client:
                resp = await client.post(
                    "https://api.resend.com/emails",
                    headers={
                        "Authorization": f"Bearer {cfg.resend_api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "from": cfg.smtp_from or "no-reply@resend.dev",
                        "to": [to],
                        "subject": subject,
                        "text": body_text,
                    },
                )
                resp.raise_for_status()
        except (httpx.HTTPError, ValueError) as exc:
            logger.error("Resend delivery to %s failed: %s", to, exc)
            raise MailDeliveryError("邮件发送失败，请稍后重试") from exc


class EmailSender:
    """Facade that picks a backend from settings and renders the code mail.

    The facade owns the *template* (subject + body) so the wording lives in
    one place; the backends own only *transport*.
    """

    def __init__(self, cfg: Settings | None = None) -> None:
        """Build the sender for the configured backend.

        Args:
            cfg: settings override, defaults to the singleton.

        Raises:
            MailDeliveryError: when a real backend is selected but its
                credentials are missing (fails at construction, not at send
                time, so misconfiguration is caught early).
        """
        self._cfg = cfg or get_settings()
        self._backend: _Backend = self._build_backend(self._cfg)

    @staticmethod
    def _build_backend(cfg: Settings) -> _Backend:
        """Instantiate the backend named by ``MAIL_BACKEND``.

        Args:
            cfg: application settings.

        Returns:
            _Backend: the selected backend.

        Raises:
            MailDeliveryError: when required credentials are absent.
        """
        kind = cfg.mail_backend
        if kind == "dev":
            return _DevBackend()
        if kind == "smtp":
            if not cfg.smtp_host or not cfg.smtp_from:
                raise MailDeliveryError("SMTP 未正确配置（缺少 host 或 from）")
            return _SmtpBackend(cfg)
        if kind == "resend":
            if not cfg.resend_api_key:
                raise MailDeliveryError("Resend 未正确配置（缺少 api key）")
            return _ResendBackend(cfg)
        # Literal[...] in Settings already constrains this, but be explicit.
        raise MailDeliveryError(f"未知的邮件后端：{kind}")

    async def send_verification_code(self, to: str, code: str) -> None:
        """Send a login/registration verification code.

        Args:
            to: recipient address.
            code: the numeric code (only ever logged in dev mode).

        Raises:
            MailDeliveryError: when delivery fails.
        """
        ttl_min = max(1, self._cfg.verify_code_ttl_seconds // 60)
        subject = f"{self._cfg.site_name} 验证码"
        body = (
            f"你的验证码是：{code}\n\n"
            f"验证码 {ttl_min} 分钟内有效，请勿泄露给他人。\n"
            f"如果你没有请求此验证码，请忽略本邮件。\n\n"
            f"-- {self._cfg.site_name}"
        )
        await self._backend.send(to, subject, body)


def _backend_for(cfg: Settings) -> _Backend:
    """Build a backend from an already-resolved settings snapshot.

    Args:
        cfg: settings whose mail fields have been overridden with the admin's
            database values.

    Returns:
        _Backend: the selected transport.

    Raises:
        MailDeliveryError: when required credentials are absent.
    """
    return EmailSender._build_backend(cfg)


async def send_code_with_db_settings(
    session: AsyncSession, to: str, code: str, *, test_mode: bool = False
) -> None:
    """Send a verification code using the admin's saved mail configuration.

    WHY THIS IS SEPARATE FROM :func:`get_email_sender`
    -------------------------------------------------
    The process-wide sender is built once from environment variables and cached.
    That is right for a deployer who injects SMTP credentials at boot, but it
    means an operator who fills in the console's SMTP form -- e.g. switching on
    Alibaba Cloud DirectMail -- sees "saved" and still gets no mail. This
    function resolves ``site_config`` first and only then builds the transport,
    so the console form actually controls delivery.

    A fresh backend per send is deliberate: it is a cheap object (no connection
    is opened until ``send``), and caching it would reintroduce exactly the
    staleness this function exists to remove.

    Args:
        session: database session, used to read the admin's configuration.
        to: recipient address.
        code: the numeric verification code.
        test_mode: send an explicitly-labelled TEST message instead of a real
            code, so the operator can verify the whole channel with one click.
            The body says it is a test and the digits must not be used.

    Raises:
        MailDeliveryError: when the configuration is incomplete or delivery fails.
    """
    from app.services.config_service import mail_settings

    resolved = await mail_settings(session)
    env = get_settings()
    # Override only the mail fields; everything else (site name, code TTL) keeps
    # coming from Settings, which is where those belong.
    cfg = env.model_copy(
        update={
            "mail_backend": resolved.backend,
            "smtp_host": resolved.host,
            "smtp_port": resolved.port,
            "smtp_user": resolved.user,
            "smtp_password": resolved.password,
            "smtp_from": resolved.sender,
            "smtp_use_tls": resolved.use_tls,
            "smtp_starttls": resolved.starttls,
        }
    )
    sender = EmailSender(cfg)
    if test_mode:
        await sender._backend.send(
            to,
            f"{cfg.site_name} 测试邮件",
            (
                f"这是一封测试邮件，说明 {cfg.site_name} 的邮件通道配置正确。\n\n"
                "收到本邮件即代表验证码可以正常发送，无需任何操作。\n"
                "（本邮件不包含真实验证码。）\n\n"
                f"-- {cfg.site_name}"
            ),
        )
        return
    await sender.send_verification_code(to, code)


_sender: EmailSender | None = None


def get_email_sender(settings: Settings | None = None) -> EmailSender:
    """Return the process-wide sender, building it on first use.

    Args:
        settings: configuration override for the first build.

    Returns:
        EmailSender: shared instance.
    """
    global _sender
    if _sender is None:
        _sender = EmailSender(settings)
    return _sender


def reset_email_sender() -> None:
    """Drop the cached sender so tests can rebuild it with new settings."""
    global _sender
    _sender = None
