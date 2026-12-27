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
    async def send(self, to: str, subject: str, body_text: str, body_html: str = "") -> None:
        """Deliver a message, with an optional HTML alternative part.

        Args:
            to: recipient address.
            subject: subject line.
            body_text: plaintext body.
            body_html: optional HTML body; transports that support multipart
                attach it, others ignore it.

        Raises:
            MailDeliveryError: on any delivery failure.
        """


class _DevBackend(_Backend):
    """Logs the message instead of sending it (A8)."""

    async def send(self, to: str, subject: str, body_text: str, body_html: str = "") -> None:
        """Print the message to the log.

        Args:
            to: recipient address.
            subject: subject line.
            body_text: plaintext body.
            body_html: HTML alternative; the dev backend logs the text part.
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

    async def send(self, to: str, subject: str, body_text: str, body_html: str = "") -> None:
        """Deliver via SMTP.

        Args:
            to: recipient address.
            subject: subject line.
            body_text: plaintext body.
            body_html: HTML alternative part.

        Raises:
            MailDeliveryError: when the SMTP handshake or transfer fails.
        """
        await asyncio.to_thread(self._send_sync, to, subject, body_text, body_html)

    def _send_sync(self, to: str, subject: str, body_text: str, body_html: str = "") -> None:
        """Blocking SMTP delivery, run in a worker thread.

        Args:
            to: recipient address.
            subject: subject line.
            body_text: plaintext body.
            body_html: HTML alternative part attached when non-empty.

        Raises:
            MailDeliveryError: wrapping any SMTP/OS error.
        """
        cfg = self._cfg
        msg = build_code_message(cfg, to, subject, body_text, body_html)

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

    async def send(self, to: str, subject: str, body_text: str, body_html: str = "") -> None:
        """POST the message to Resend.

        Args:
            to: recipient address.
            subject: subject line.
            body_text: plaintext body.
            body_html: HTML alternative part.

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
                        "html": body_html or None,
                    },
                )
                resp.raise_for_status()
        except (httpx.HTTPError, ValueError) as exc:
            logger.error("Resend delivery to %s failed: %s", to, exc)
            raise MailDeliveryError("邮件发送失败，请稍后重试") from exc


# 站主提供的阿里云邮件推送模板。HTML 属性串天然很长，这里按标签边界拆成
# 相邻字面量拼接，正文与样式逐字保持原样；占位符 {site}/{code}/{ttl} 由
# render_code_mail 填入。
_CODE_HTML_TEMPLATE = (
    "<div style=\"max-width:520px;margin:0 auto;padding:32px 24px;"
    "background:#ffffff;font-family:-apple-system,BlinkMacSystemFont,"
    "'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;"
    "color:#333333;line-height:1.7;\">\n"
    "  <p style=\"margin:0 0 16px 0;font-size:15px;\">你好，</p>\n"
    "  <p style=\"margin:0 0 20px 0;font-size:15px;\">\n"
    "    你正在使用邮箱验证码登录 <b>{site}</b>（面向大学生的AI赋能课业知识库）。\n"
    "  </p>\n"
    "  <div style=\"margin:24px 0;padding:16px;background:#f0f7ff;"
    "border-left:4px solid #1890ff;border-radius:4px;text-align:center;\">\n"
    "    <span style=\"font-size:14px;color:#666666;\">验证码</span><br>\n"
    "    <span style=\"font-size:34px;font-weight:bold;letter-spacing:10px;"
    "color:#1890ff;\">{code}</span>\n"
    "  </div>\n"
    "  <p style=\"margin:0 0 24px 0;font-size:14px;color:#666666;\">"
    "有效期：<b>{ttl} 分钟</b></p>\n"
    "  <p style=\"margin:0 0 8px 0;font-size:14px;color:#666666;\">\n"
    "    如果这不是你本人的操作，说明有人输入了你的邮箱地址，<br>\n"
    "    你可以忽略本邮件，账号不会发生任何变化。\n"
    "  </p>\n"
    "  <p style=\"margin:0 0 24px 0;font-size:14px;color:#666666;\">\n"
    "    验证码请勿转发给他人，Flute 客服不会向你索要验证码。\n"
    "  </p>\n"
    "  <p style=\"margin:0;font-size:14px;color:#999999;\">—— {site}</p>\n"
    "  <hr style=\"margin:28px 0 16px 0;border:none;border-top:1px solid #eeeeee;\">\n"
    "  <p style=\"margin:0;font-size:12px;color:#bbbbbb;\">"
    "此邮件由系统自动发送，请勿直接回复。</p>\n"
    "</div>"
)


def render_code_mail(cfg: Settings, code: str) -> tuple[str, str, str]:
    """Render the verification-code mail as subject + plaintext + HTML.

    WHY BOTH PARTS
    --------------
    The HTML template (blue card, oversized code) is what the owner designed.
    The plaintext part stays because a few mail clients -- and every
    spam/forensics tool -- render only text; dropping it makes the mail
    undeliverable-looking in exactly the clients least able to complain.

    The TTL is rendered FROM CONFIG, not copied from the template source. The
    template the owner pasted says "10 minutes" because that was their draft;
    the real lifetime is ``verify_code_ttl_seconds``. Hardcoding it would make
    the mail promise a validity the code does not have.

    Args:
        cfg: resolved settings (site name, TTL).
        code: the numeric verification code.

    Returns:
        tuple[str, str, str]: ``(subject, text_body, html_body)``.
    """
    from html import escape

    ttl_min = max(1, cfg.verify_code_ttl_seconds // 60)
    site = escape(cfg.site_name)
    subject = f"{cfg.site_name} 验证码"
    text = (
        f"你的验证码是：{code}\n\n"
        f"验证码 {ttl_min} 分钟内有效，请勿泄露给他人。\n"
        f"如果你没有请求此验证码，请忽略本邮件。\n\n"
        f"-- {cfg.site_name}"
    )
    html_body = _CODE_HTML_TEMPLATE.format(site=site, code=escape(code), ttl=ttl_min)
    return subject, text, html_body


def build_code_message(
    cfg: Settings, to: str, subject: str, text: str, html: str
) -> EmailMessage:
    """Assemble a multipart/alternative mail so every client shows something.

    Args:
        cfg: resolved settings (sender address).
        to: recipient address.
        subject: subject line.
        text: plaintext body.
        html: HTML body.

    Returns:
        EmailMessage: ready to hand to a transport.
    """
    msg = EmailMessage()
    msg["From"] = cfg.smtp_from or cfg.smtp_user
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    return msg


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
        subject, text, html = render_code_mail(self._cfg, code)
        await self._backend.send(to, subject, text, html)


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
    from app.services.config_service import mail_settings, verify_code_ttl_seconds

    resolved = await mail_settings(session)
    env = get_settings()
    ttl_seconds = await verify_code_ttl_seconds(session, env)
    # Override only the mail fields; the code TTL is resolved database-first so
    # the mail's stated validity matches the code's real lifetime.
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
            "verify_code_ttl_seconds": ttl_seconds,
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


# ---------------------------------------------------------------------
# 试用提醒邮件（v1.9 需求六）：复用同一套 HTML 规范（蓝色卡片 #1890ff、
# multipart/alternative 纯文本兜底、落款与页脚）。占位符由 render 填入。
# ---------------------------------------------------------------------
_TRIAL_HTML_TEMPLATE = (
    "<div style=\"max-width:520px;margin:0 auto;padding:32px 24px;"
    "background:#ffffff;font-family:-apple-system,BlinkMacSystemFont,"
    "'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;"
    "color:#333333;line-height:1.7;\">\n"
    "  <p style=\"margin:0 0 16px 0;font-size:15px;\">你好，</p>\n"
    "  <div style=\"margin:24px 0;padding:16px;background:#f0f7ff;"
    "border-left:4px solid #1890ff;border-radius:4px;\">\n"
    "    <span style=\"font-size:15px;color:#333333;\">{body_html}</span>\n"
    "  </div>\n"
    "  <p style=\"margin:0;font-size:14px;color:#999999;\">—— {site}</p>\n"
    "  <hr style=\"margin:28px 0 16px 0;border:none;border-top:1px solid #eeeeee;\">\n"
    "  <p style=\"margin:0;font-size:12px;color:#bbbbbb;\">"
    "此邮件由系统自动发送，请勿直接回复。</p>\n"
    "</div>"
)


def render_trial_mail(
    cfg: Settings,
    *,
    kind: str,
    days_left: int,
    data_until: str,
    afdian_url: str,
    domain: str,
    custom: dict[str, str] | None = None,
) -> tuple[str, str, str]:
    """Render a trial reminder mail (expiring / expired) as subject+text+HTML.

    Args:
        cfg: resolved settings (site name).
        kind: ``expiring`` (到期前 24h) or ``expired`` (到期当天).
        days_left: remaining natural days (expiring only).
        data_until: data retention deadline, human-readable Beijing date.
        afdian_url: sponsor homepage URL (may be empty → domain text only).
        domain: official site domain text (无链接则给域名文本).
        custom: optional admin-authored {subject, body} override (需求七.5).

    Returns:
        tuple[str, str, str]: ``(subject, text_body, html_body)``.
    """
    from html import escape

    site = escape(cfg.site_name)
    buy_line = (
        f"购买方式：前往爱发电主页 {afdian_url} 赞助后凭订单号/邮箱查询激活码；"
        if afdian_url
        else f"购买方式：访问官网 {domain} 了解激活码购买；"
    )
    if kind == "expiring":
        default_subject = f"{cfg.site_name} 试用即将结束"
        default_body = (
            f"你的 {cfg.site_name} 免费试用将在约 {days_left} 天后结束。"
            f"试用期间产生的学习数据将保留 30 天（至 {data_until}），"
            "期间任意时刻激活即可原样恢复。"
            f"{buy_line}也可在登录后通过「已赞助，查询激活码」找回已购激活码。"
        )
    else:
        default_subject = f"{cfg.site_name} 试用已结束 · 数据保留至 {data_until}"
        default_body = (
            f"你的 {cfg.site_name} 免费试用已结束。"
            f"学习数据保留至 {data_until}，期间激活即可原样恢复；超期将自动清理。"
            f"{buy_line}已赞助的用户可在赞助页或到期弹窗点「已赞助，查询激活码」，"
            "凭赞助时的订单号/邮箱精确查询并一键激活。"
        )
    subject = default_subject
    body = default_body
    if custom:
        if custom.get("subject"):
            subject = str(custom["subject"]).format(
                site=cfg.site_name, days_left=days_left, data_until=data_until,
                afdian_url=afdian_url, domain=domain,
            )
        if custom.get("body"):
            body = str(custom["body"]).format(
                site=cfg.site_name, days_left=days_left, data_until=data_until,
                afdian_url=afdian_url, domain=domain,
            )
    text = f"{body}\n\n-- {cfg.site_name}"
    html_body = _TRIAL_HTML_TEMPLATE.format(site=site, body_html=escape(body).replace("\n", "<br>"))
    return subject, text, html_body


async def send_trial_mail_with_db_settings(
    session: AsyncSession,
    to: str,
    *,
    kind: str,
    days_left: int,
    data_until: str,
    afdian_url: str,
    domain: str,
    custom: dict[str, str] | None = None,
) -> None:
    """Send a trial reminder using the admin's saved mail configuration.

    与 send_code_with_db_settings 同款 DB 优先解析，复用 mail 队列任务调用。

    Args:
        session: database session.
        to: recipient address.
        kind: expiring | expired.
        days_left: remaining days.
        data_until: retention deadline text.
        afdian_url: sponsor homepage (may be empty).
        domain: official domain text.
        custom: optional admin template override.

    Raises:
        MailDeliveryError: when configuration is incomplete or delivery fails.
    """
    from app.services.config_service import mail_settings

    resolved = await mail_settings(session)
    env = get_settings()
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
    subject, text, html = render_trial_mail(
        cfg, kind=kind, days_left=days_left, data_until=data_until,
        afdian_url=afdian_url, domain=domain, custom=custom,
    )
    sender = EmailSender(cfg)
    await sender._backend.send(to, subject, text, html)


async def send_plain_with_db_settings(
    session: AsyncSession, to: str, *, subject: str, text: str, html: str
) -> None:
    """Send one ready-made message with the admin's saved mail configuration.

    Args:
        session: database session.
        to: recipient address.
        subject: mail subject.
        text: plain-text body.
        html: HTML body.

    Raises:
        MailDeliveryError: when configuration is incomplete or delivery fails.
    """
    from app.services.config_service import mail_settings

    resolved = await mail_settings(session)
    cfg = get_settings().model_copy(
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
    await EmailSender(cfg)._backend.send(to, subject, text, html)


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
