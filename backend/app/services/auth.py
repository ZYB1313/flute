"""Authentication and session logic (A1-A4, A6-A8).

This is the decision layer for everything identity-related. It is
transport-agnostic: no ``Request`` or ``Response`` objects appear here, so
the same functions are exercised by the HTTP routers in batch 5 and by the
database-backed tests in batch 13 without a web server.

Design rules that shaped the code:

* **Codes are single-use and bound to their email.** The stored value is a
  digest of ``email|code``, so a code lifted from one row cannot redeem
  another account. Redeeming marks the row ``consumed``.
* **Sessions are rows, not just JWTs.** The access token is short-lived and
  verified by signature; the *refresh* token maps to a ``LoginSession`` row
  that can be revoked. Logout, eviction and rotation all act on that row,
  which is what makes "log out everywhere" and the 3-device cap possible.
* **Nothing secret is logged or returned.** Refresh tokens are stored
  hashed; audit ``detail`` carries only non-sensitive context.
* **Fail closed on ambiguity.** An unknown email, a wrong code and an
  exhausted code all raise; none of them silently succeed.
"""

from __future__ import annotations

import base64
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Final

from jose import JWTError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.cache import Cache, get_cache
from app.core.config import Settings, get_settings
from app.core.errors import (
    Conflict,
    ErrorCode,
    Forbidden,
    NotFound,
    Unauthorized,
)
from app.core.security import (
    TOTP_CHALLENGE_ENROL,
    TOTP_CHALLENGE_LOGIN,
    burn_password_time,
    create_access_token,
    create_refresh_token,
    create_totp_challenge,
    decode_token,
    fingerprint_hash,
    generate_verification_code,
    hash_activation_code,
    hash_token,
    hash_verification_code,
    verify_password,
    verify_totp_challenge,
    verify_verification_code,
)
from app.models.activation import ActivationCode, License
from app.models.afdian import AfdianOrder, AfdianOrderStatus
from app.models.enums import (
    ActivationCodeStatus,
    AuditAction,
    CodeKind,
    LicenseStatus,
    TokenAudience,
    UserRole,
    UserStatus,
)
from app.models.session import LoginSession, VerificationCode
from app.models.user import User
from app.models.user_activation import UserActivation
from app.schemas.auth import (
    CodePurpose,
    TokenPair,
    TotpChallengeOut,
    UserOut,
)
from app.services.audit import write_audit, write_audit_durable
from app.services.email import send_code_with_db_settings
from app.services.email_reputation import canonical_email, is_disposable, is_mainstream
from app.services.totp_service import (
    begin_enrolment as totp_begin_enrolment,
)
from app.services.totp_service import (
    confirm_enrolment as totp_confirm_enrolment,
)
from app.services.totp_service import (
    enrolment_demanded,
    needs_second_factor,
    verify_login_code,
)

__all__ = [
    "AuthContext",
    "admin_login",
    "begin_forced_enrolment",
    "complete_admin_login",
    "create_session_pair",
    "enrol_and_login",
    "evict_excess_sessions",
    "get_user_by_email",
    "license_status_of",
    "login_with_code",
    "logout_session",
    "redeem_activation_code",
    "refresh_session",
    "register_user",
    "resolve_session_by_access",
    "send_verification_code",
    "set_nickname",
    "user_to_out",
    "verify_code_row",
]

logger = logging.getLogger("kbsite.auth")

#: The single message every admin-login rejection returns, regardless of whether
#: the address is unknown, the password is wrong, the account is not an admin, or
#: it is disabled. Returning this one string for all four is what closes the
#: account-enumeration hole -- see :func:`admin_login`. The real reason goes to
#: the audit trail, never to the caller.
_ADMIN_CREDENTIAL_FAILURE: Final[str] = "邮箱或密码不正确"

#: Returned when the second-step challenge is missing, malformed, expired,
#: tampered with, or was issued for enrolment rather than login. One message for
#: all of them: an attacker holding a challenge is precisely the attacker who
#: should not learn which property of their forgery was wrong. The fix is always
#: the same -- log in again -- so distinguishing the cases would help nobody.
_TOTP_CHALLENGE_INVALID: Final[str] = "登录状态已失效，请重新登录"

#: Returned when the TOTP or recovery code is wrong. Deliberately vague, and
#: deliberately NOT "验证码不正确，还剩 N 次": a remaining-attempts counter is a
#: free oracle for guessing. The real signal (repeated failures from one IP) is
#: what the rate limiter and the audit trail are for.
_TOTP_CODE_FAILURE: Final[str] = "验证码不正确"

# Attachment download is the one concrete capability that differs between
# activation-code tiers (decision Q6). Trial codes cannot download.
_TIER_ALLOW_DOWNLOAD: dict[CodeKind, bool] = {
    CodeKind.FULL: True,
    CodeKind.INTERNAL: True,
    CodeKind.TRIAL: False,
}

# Content scoping reads ``user.entitlement.code.batch`` (the activation-code
# batch, F2 gate 4). Eager-loading only ``User.entitlement`` leaves ``code``
# lazy, so touching ``.code`` under asyncio raises ``MissingGreenlet`` -- the
# failure batch 5 hit four times. This single nested loader is the one place
# that declares the full depth; every User load that feeds a content scope
# must use it.
_ENTITLEMENT_LOAD = selectinload(User.entitlement).selectinload(License.code)


class AuthContext:
    """The resolved principal for an authenticated request.

    Bundles everything a protected route needs so dependencies return one
    object instead of a tuple that callers must unpack positionally.

    Attributes:
        user: the authenticated :class:`User`.
        session: the live :class:`LoginSession` backing this request.
        audience: ``kb-site-user`` or ``kb-site-admin``.
    """

    __slots__ = ("audience", "session", "user")

    def __init__(self, user: User, session: LoginSession, audience: str) -> None:
        """Store the resolved principal.

        Args:
            user: authenticated user row.
            session: the session row the access token referred to.
            audience: token audience this context was resolved under.
        """
        self.user = user
        self.session = session
        self.audience = audience

    @property
    def user_id(self) -> uuid.UUID:
        """The authenticated user's id.

        Returns:
            uuid.UUID: user id.
        """
        return self.user.id

    @property
    def is_admin(self) -> bool:
        """Whether this principal is an administrator.

        Returns:
            bool: True for the admin role.
        """
        return self.user.role == UserRole.ADMIN

    @property
    def license(self) -> License | None:
        """The user's entitlement row, if loaded.

        Returns:
            License | None: the entitlement, or None when absent/unloaded.
        """
        return self.user.entitlement


def _now() -> datetime:
    """Timezone-aware current UTC time.

    Returns:
        datetime: now, with tzinfo set.
    """
    return datetime.now(UTC)


def _norm_email(email: str) -> str:
    """Canonicalise an address for storage and lookup.

    Args:
        email: raw address.

    Returns:
        str: trimmed, lower-cased address.
    """
    return email.strip().lower()


def _email_domain(email: str) -> str:
    """Extract the domain part of an address for audit purposes.

    The audit trail must not become a store of addresses that were merely
    *guessed at* -- most of which belong to nobody. Reducing to the domain keeps
    the row useful ("which domain is being attacked") without recording the
    full address.

    Args:
        email: normalised address.

    Returns:
        str: the lower-cased domain, or an empty string when there is no ``@``.
    """
    return email.rsplit("@", 1)[-1].lower() if "@" in email else ""


async def _audit_admin_login_failure(
    session: AsyncSession,
    *,
    reason: str,
    user_id: uuid.UUID | None,
    email_domain: str,
    ip: str | None,
) -> None:
    """Record a failed admin login durably, so a rollback cannot erase it.

    Delegates to :func:`app.services.audit.write_audit_durable`, which opens its
    own session and commits. That is what makes the row survive the rollback
    :func:`app.db.session.get_db` performs when :func:`admin_login` raises.

    ``reason`` distinguishes bad password from not-an-admin from disabled. An
    operator investigating a lockout needs that ("is someone guessing, or is the
    real admin shut out?"), and it is safe to store because it never reaches the
    caller -- :func:`admin_login` returns one identical message for every reason.

    Args:
        session: the caller's session, used only to inherit its database binding.
        reason: machine-readable failure cause, for the audit detail only.
        user_id: the account when one was found, else None.
        email_domain: domain of the address attempted; never the full address.
        ip: client address.
    """
    await write_audit_durable(
        session,
        action=AuditAction.ADMIN_LOGIN_FAILED,
        actor_user_id=user_id,
        target_type="email" if user_id is None else "user",
        target_id=(email_domain or None) if user_id is None else str(user_id),
        ip=ip,
        detail={"reason": reason, "surface": "admin_console"},
    )


async def _audit_totp_failure(
    session: AsyncSession,
    *,
    user: User,
    ip: str | None,
    method: str = "",
) -> None:
    """Record a rejected second factor durably, so a rollback cannot erase it.

    Must be durable for the same reason as :func:`_audit_admin_login_failure`:
    :func:`complete_admin_login` raises on a bad code,
    :func:`app.db.session.get_db` rolls the request session back, and an audit
    row written on it would vanish. A wrong second factor is the single clearest
    sign that someone got past the password check -- a leaked password being used
    against the console -- and losing that row would lose the evidence.

    Unlike the login-failure audit this records a real ``user_id`` rather than an
    email domain, because at this point the password has already been verified:
    the account is not a guess, it is a confirmed target.

    Args:
        session: the caller's session, used only to inherit its database binding.
        user: the admin whose second factor was rejected.
        ip: client address.
        method: what was submitted (``"totp"``, ``"recovery"`` or ``""`` when it
            matched nothing). Never the code itself.
    """
    await write_audit_durable(
        session,
        action=AuditAction.ADMIN_TOTP_FAILED,
        actor_user_id=user.id,
        target_type="user",
        target_id=str(user.id),
        ip=ip,
        detail={"method": method or "none", "surface": "admin_console"},
    )


# ---------------------------------------------------------------------
# user lookup
# ---------------------------------------------------------------------
async def get_user_by_email(session: AsyncSession, email: str) -> User | None:
    """Fetch a user by canonical email.

    Args:
        session: database session.
        email: raw address (normalised internally).

    Returns:
        User | None: the row, or None when no such account exists. The
        ``entitlement`` relationship is eager-loaded so callers can read the
        licence (A6 gate) without triggering an async lazy load, which would
        raise ``MissingGreenlet`` outside a greenlet context.
    """
    stmt = select(User).where(User.email == _norm_email(email)).options(_ENTITLEMENT_LOAD)
    return (await session.execute(stmt)).scalar_one_or_none()


def license_status_of(user: User) -> tuple[str, str | None]:
    """Project a user's entitlement into wire values.

    Args:
        user: the account, with ``entitlement`` possibly loaded.

    Returns:
        tuple[str, str | None]: ``(status, expire_at_iso)``. Status is
        ``"none"`` when there is no licence, else the effective status
        value (``active`` / ``expired`` / ``revoked``).
    """
    lic = user.entitlement
    if lic is None:
        return ("none", None)
    expire = lic.expire_at.isoformat() if lic.expire_at else None
    return (lic.effective_status.value, expire)


def user_to_out(user: User) -> UserOut:
    """Build the public user projection (never carries a secret).

    Args:
        user: the account.

    Returns:
        UserOut: serialisable projection.
    """
    status, expire = license_status_of(user)
    return UserOut(
        id=str(user.id),
        email=user.email,
        role=user.role.value,
        license_status=status,
        license_expire_at=expire,
        nickname=user.username,
    )


async def set_nickname(session: AsyncSession, user: User, nickname: str) -> UserOut:
    """Set or clear the account-bound display nickname (v2.1.2).

    The nickname is stored on ``users.username`` (nullable, NOT unique since
    V2.2.0) -- the column B1 created for display names. Binding it to the
    account row is what makes it survive re-login and follow the user across
    devices.

    Rules:
    * Trim surrounding whitespace; empty/whitespace-only clears the nickname
      (NULL), so the client falls back to the email address.
    * V2.2.0（需求⑥）：昵称只是展示名，不同账号可以共用同一个昵称；
      账号隔离一律按 user_id，撞名不做任何查重。
    * Setting the same value the caller already holds is a no-op success.

    Args:
        session: database session (route commits).
        user: the authenticated account, loaded on this session.
        nickname: raw nickname from the request body (schema caps length).

    Returns:
        UserOut: the refreshed public projection, ready for the client to
        adopt without a second /me round-trip.
    """
    value = nickname.strip()
    user.username = value or None
    await session.flush()
    return user_to_out(user)


# ---------------------------------------------------------------------
# verification codes (A1)
# ---------------------------------------------------------------------

#: 演示账号地址。站长要求它只在本地可用。
#:
#: 写死而不是做成配置项：这是一个**已知的公开账号**，做成可配置就等于给线上
#: 留了一个「不小心又打开」的开关。要换演示账号应该改代码并重新部署，而不是
#: 在后台点一下。
_DEMO_ACCOUNT_EMAIL = "demo@example.com"


def _reject_demo_account_offline(addr: str, cfg: Settings) -> None:
    """Reject the demo account outside development.

    为什么按环境判断而不是按账号状态：把 demo 账号置为 disabled 会连本地演示
    一起关掉，站长自己就没法验收了。环境是这里唯一正确的区分维度。

    staging 也算线上：预发环境通常挂着真实数据与真实邮件通道，公开演示账号
    在那里同样是敞开的门。

    Args:
        addr: 规范化后的邮箱地址。
        cfg: 当前配置。

    Raises:
        Forbidden: 非开发环境下使用演示账号。
    """
    if addr == _DEMO_ACCOUNT_EMAIL and cfg.app_env != "development":
        raise Forbidden(
            "演示账号仅供本地体验，线上请使用自己的账号登录",
            code=ErrorCode.ACCOUNT_DISABLED,
        )


async def _reject_disposable(session: AsyncSession, addr: str, cfg: Settings, store: Cache) -> None:
    """Refuse throwaway mailboxes wherever an account can be created.

    提示不暴露判定机制。后台名单与内置名单合并生效，再加 MX 识别。

    Raises:
        Forbidden: the domain is blocked or served by a disposable-mail host.
    """
    from app.services.access_service import trial_config

    extra = (await trial_config(session, cfg)).domain_blacklist
    if await is_disposable(_email_domain(addr), extra=extra, cache=store):
        raise Forbidden("请使用常用邮箱注册", code=ErrorCode.EMAIL_DOMAIN_BLOCKED)


async def _reject_alias_of_trial(session: AsyncSession, addr: str) -> None:
    """Refuse a second trial through an alias of an already used mailbox."""
    target = canonical_email(addr)
    gmail = target.endswith("@gmail.com")
    domain = func.split_part(User.email, "@", 2)
    local = func.split_part(func.split_part(User.email, "@", 1), "+", 1)
    if gmail:
        local = func.replace(local, ".", "")
    domains = ("gmail.com", "googlemail.com") if gmail else (_email_domain(addr),)
    taken = await session.scalar(
        select(User.id)
        .where(
            domain.in_(domains),
            local == target.rsplit("@", 1)[0],
            User.trial_started_at.is_not(None),
        )
        .limit(1)
    )
    if taken is not None:
        raise Conflict("该邮箱已注册，请直接登录", code=ErrorCode.EMAIL_ALREADY_REGISTERED)


async def send_verification_code(
    session: AsyncSession,
    *,
    email: str,
    purpose: CodePurpose,
    request_ip: str | None,
    cache: Cache | None = None,
    settings: Settings | None = None,
    captcha_verify_param: str = "",
) -> tuple[str | None, int]:
    """Issue a fresh code for ``email`` and dispatch it.

    Enforces these limits before sending:
      * human verification must pass, when the owner has enabled it,
      * registration must be open (for ``register`` purpose),
      * the email domain must be allowed (A7) -- for ``register`` AND
        ``purchase``, since both end in an account being created,
      * the per-hour mail cap for this address must not be exceeded.

    On success the previous unconsumed code for the same (email, purpose)
    is superseded so exactly one code is ever active.

    Args:
        session: database session.
        email: recipient address.
        purpose: ``login``, ``register`` or ``purchase``.
        request_ip: client address for abuse review.
        cache: cache override (for the hourly counter).
        settings: configuration override.
        captcha_verify_param: Aliyun Captcha 2.0 token from the client script,
            forwarded verbatim. Ignored while captcha is disabled; required
            (and rejected when empty) once it is enabled.

    Returns:
        tuple[str | None, int]: ``(dev_code_or_None, resend_after_seconds)``.
        ``dev_code`` is populated only in dev mail mode (A8); it is None in
        production so the code never leaves the mail channel.

    Raises:
        Forbidden: registration disabled or domain not allowed.
        Conflict: the hourly mail cap for this address is reached.
        MailDeliveryError: the mail backend could not accept the message.
    """
    cfg = settings or get_settings()
    store = cache or get_cache(cfg)
    addr = _norm_email(email)

    # 演示账号只允许本地使用。拦在**发码之前**而不是登录那一步：否则任何人都
    # 能拿这个公开地址反复触发发信，把站长的邮件额度烧光，即使他们最终登不进去。
    _reject_demo_account_offline(addr, cfg)

    # 人机验证。放在邮件限流**之前**：机器人不该先消耗掉真实用户的发信额度
    # 再被拒。开关关闭时这一步完全不动作，也不发起任何外部请求。
    from app.services.captcha_service import verify_captcha
    from app.services.config_service import captcha_settings

    captcha_cfg = await captcha_settings(session)
    verdict = await verify_captcha(
        captcha_cfg, verify_param=captcha_verify_param, client_ip=request_ip
    )
    if not verdict.passed:
        raise Forbidden(
            "请先完成安全验证",
            code=ErrorCode.CAPTCHA_REQUIRED,
        )

    if purpose == "register":
        if not cfg.registration_enabled:
            raise Forbidden(
                "当前未开放注册",
                code=ErrorCode.REGISTRATION_DISABLED,
            )
        if not cfg.email_domain_allowed(addr):
            raise Forbidden(
                "该邮箱域名不被允许注册",
                code=ErrorCode.EMAIL_DOMAIN_BLOCKED,
            )
        await _reject_disposable(session, addr, cfg, store)
    elif purpose == "purchase":
        # The domain policy applies, because paying binds a licence to an account
        # this flow creates -- an operator who restricts domains wants that to
        # cover buyers too. Checked HERE, before payment, so a buyer on a blocked
        # domain is refused while it is still free to refuse them.
        #
        # ``registration_enabled`` deliberately does NOT gate this: selling is a
        # separate decision from open self-service registration, and the operator
        # gates it explicitly through ``manual_pay_enabled``.
        if not cfg.email_domain_allowed(addr):
            raise Forbidden(
                "该邮箱域名不被允许购买",
                code=ErrorCode.EMAIL_DOMAIN_BLOCKED,
            )
        await _reject_disposable(session, addr, cfg, store)
    elif purpose == "trial":
        # v1.9 试用发码：总开关 + 注册开关 + 临时邮箱黑名单（D4）。
        # 拦在发信之前，机器人不该先烧掉发信额度再被拒。提示不暴露
        # 黑名单机制本身。IP 24h 上限在建号时计数（只有真注册才占额度）。
        from app.services.access_service import trial_config

        trial_cfg = await trial_config(session, cfg)
        if not trial_cfg.enabled or not cfg.registration_enabled:
            raise Forbidden(
                "当前未开放注册",
                code=ErrorCode.REGISTRATION_DISABLED,
            )
        if not cfg.email_domain_allowed(addr):
            raise Forbidden(
                "请使用常用邮箱注册",
                code=ErrorCode.EMAIL_DOMAIN_BLOCKED,
            )
        await _reject_disposable(session, addr, cfg, store)

    # Hourly mail cap per address. incr returns -1 when Redis is down; a
    # telemetry-grade counter failing open is acceptable here because the
    # authoritative per-endpoint throttle lives in the ratelimit middleware.
    #
    # 上限值数据库优先：站长要能在后台图形界面调，而不是改服务器环境变量再重启。
    from app.services.config_service import get_config

    raw_cap = await get_config(session, "mail_rate_limit_per_hour")
    try:
        cap = int(raw_cap) if raw_cap is not None else cfg.mail_rate_limit_per_hour
    except (TypeError, ValueError):
        cap = cfg.mail_rate_limit_per_hour
    if cap < 1:
        cap = cfg.mail_rate_limit_per_hour

    mail_key = store.key("mailcount", addr)
    used = await store.incr(mail_key, ttl=3600)
    if used > cap:
        raise Conflict(
            "验证码请求过于频繁，请稍后再试",
            code=ErrorCode.RATE_LIMITED,
            detail={"email_domain": addr.rsplit("@", 1)[-1]},
        )

    # Supersede any prior active code so only the newest one validates.
    prior = select(VerificationCode).where(
        VerificationCode.email == addr,
        VerificationCode.purpose == purpose,
        VerificationCode.consumed.is_(False),
    )
    for row in (await session.execute(prior)).scalars().all():
        row.consumed = True
        row.consumed_at = _now()

    code = generate_verification_code(cfg.verify_code_length)
    now = _now()
    # 有效期同样数据库优先：后台改了这个值，码的真实寿命与邮件里写的
    # 分钟数必须同时跟着变，否则邮件就是在说谎。与发信入口共用同一解析器。
    from app.services.config_service import verify_code_ttl_seconds

    ttl_seconds = await verify_code_ttl_seconds(session, cfg)
    session.add(
        VerificationCode(
            email=addr,
            code_hash=hash_verification_code(addr, code),
            purpose=purpose,
            expire_at=now + timedelta(seconds=ttl_seconds),
            created_at=now,
            request_ip=request_ip,
        )
    )
    await session.flush()

    # 走数据库优先的配置：站长在后台填的 SMTP（例如阿里云邮件推送）必须真的生效。
    # 之前这里用进程级缓存的 sender，只读环境变量，后台表单改了等于没改。
    await send_code_with_db_settings(session, addr, code)

    await write_audit(
        session,
        action=AuditAction.CODE_SENT,
        target_type="email",
        target_id=addr.rsplit("@", 1)[-1],  # domain only; never the full address
        ip=request_ip,
        detail={"purpose": purpose},
    )

    # A8: in dev mail mode the code was only logged, so hand it back to the
    # caller for the self-test. The production guard forbids MAIL_BACKEND=dev,
    # so this branch is unreachable in production.
    #
    # 必须读「解析后的」后端，而不是环境变量：本地环境默认 dev，但站长可能在
    # 后台配了真实 smtp。若按环境回码，真实发出的验证码会被明文回给调用方——
    # 任何能调发码接口的人都能据此登录他人邮箱。回码与发信必须同源。
    from app.services.config_service import mail_settings

    resolved_backend = (await mail_settings(session)).backend
    dev_code = code if resolved_backend == "dev" else None
    return (dev_code, cfg.verify_code_resend_interval_seconds)


async def verify_code_row(
    session: AsyncSession,
    *,
    email: str,
    purpose: CodePurpose,
    code: str,
    settings: Settings | None = None,
) -> VerificationCode:
    """Validate and consume the active code for ``(email, purpose)``.

    Args:
        session: database session.
        email: recipient address.
        purpose: which flow the code was issued for.
        code: submitted digits.
        settings: configuration override.

    Returns:
        VerificationCode: the consumed row.

    Raises:
        NotFound: no code was ever issued for this address/purpose.
        Unauthorized: the code is expired, already consumed, wrong, or its
            attempt budget is exhausted.
    """
    cfg = settings or get_settings()
    addr = _norm_email(email)
    stmt = (
        select(VerificationCode)
        .where(
            VerificationCode.email == addr,
            VerificationCode.purpose == purpose,
        )
        .order_by(VerificationCode.created_at.desc())
        .limit(1)
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise NotFound("请先获取验证码", code=ErrorCode.CODE_NOT_FOUND)

    now = _now()
    if row.consumed:
        raise Unauthorized("验证码已使用，请重新获取", code=ErrorCode.CODE_EXPIRED)
    if row.expire_at <= now:
        raise Unauthorized("验证码已过期，请重新获取", code=ErrorCode.CODE_EXPIRED)
    # 次数必须先记、且记在 Redis：输错会抛异常，get_db 随即回滚本请求的全部写入，
    # 只写 row.attempts 等于从来没记过，6 位验证码可以无限猜。INCR 是原子的，
    # 并发猜测也挤不过去。Redis 故障时（-1）退回数据库计数。
    store = get_cache(cfg)
    tried = await store.incr(
        # 带上创建时间：恢复备份后自增 id 会重复，不能继承旧计数。
        store.key("codetry", f"{row.id}-{row.created_at.timestamp():.6f}"),
        ttl=max(60, int((row.expire_at - now).total_seconds()) + 60),
    )
    attempts = max(tried, row.attempts + 1)
    if attempts > cfg.verify_code_max_attempts:
        raise Unauthorized("验证码错误次数过多，请重新获取", code=ErrorCode.CODE_EXHAUSTED)

    if not verify_verification_code(addr, code, row.code_hash):
        row.attempts = attempts
        await session.flush()
        if attempts >= cfg.verify_code_max_attempts:
            raise Unauthorized(
                "验证码错误次数过多，请重新获取",
                code=ErrorCode.CODE_EXHAUSTED,
            )
        raise Unauthorized("验证码不正确", code=ErrorCode.CODE_WRONG)

    # Burn after reading (A1).
    row.consumed = True
    row.consumed_at = now
    await session.flush()
    return row


# ---------------------------------------------------------------------
# activation codes (A2)
# ---------------------------------------------------------------------
async def redeem_activation_code(
    session: AsyncSession,
    *,
    raw_code: str,
    user: User,
    request_ip: str | None,
) -> License:
    """Consume an activation code and mint the user's licence.

    The code is looked up by digest, checked for redeemability, then marked
    used *in the same transaction* as licence creation, so a code can never
    be consumed without producing a licence or vice versa.

    Args:
        session: database session.
        raw_code: the code as typed by the user.
        user: the account redeeming it (must not already hold a licence).
        request_ip: client address for the audit trail.

    Returns:
        License: the newly created entitlement.

    Raises:
        Conflict: the address already holds a licence (A2: one code per email).
        NotFound: no such code exists.
        Unauthorized: the code is revoked, expired or out of seats.
    """
    # Query the licence explicitly rather than touching ``user.entitlement``.
    # The caller may have just created this user and flushed it, so the
    # relationship is not loaded; reading it here would trigger an async lazy
    # load and raise MissingGreenlet. A direct SELECT is always safe.
    existing_licence = (
        await session.execute(select(License.id).where(License.user_id == user.id).limit(1))
    ).scalar_one_or_none()
    if existing_licence is not None:
        raise Conflict(
            "该邮箱已绑定激活码",
            code=ErrorCode.EMAIL_ALREADY_REGISTERED,
        )

    digest = hash_activation_code(raw_code)
    stmt = select(ActivationCode).where(ActivationCode.code_hash == digest)
    code_row = (await session.execute(stmt)).scalar_one_or_none()
    if code_row is None:
        # Same message as "used" so the endpoint cannot be used to probe
        # which codes exist.
        raise NotFound("激活码无效", code=ErrorCode.ACTIVATION_CODE_INVALID)

    if code_row.is_revoked:
        raise Unauthorized("激活码已被吊销", code=ErrorCode.ACTIVATION_CODE_REVOKED)
    if code_row.is_expired:
        raise Unauthorized("激活码已过期", code=ErrorCode.ACTIVATION_CODE_EXPIRED)
    if code_row.is_not_yet_valid:
        # B2's window has a START as well as an end. Reporting this as plain
        # "invalid" rather than "not yet valid" is deliberate: a distinct message
        # would let a caller probe which codes exist and when they open, and the
        # remedy is the same either way -- come back later or ask the operator.
        raise Unauthorized("激活码无效", code=ErrorCode.ACTIVATION_CODE_INVALID)
    if code_row.is_locked:
        # Reserved by an unpaid payment order. Letting a third party redeem it
        # here would strand the paying buyer -- their callback would find the code
        # already consumed. Surfaced as "used" so this endpoint cannot be used to
        # probe which codes are currently held by a pending order.
        raise Unauthorized("激活码已被使用", code=ErrorCode.ACTIVATION_CODE_USED)
    if code_row.seats_left <= 0:
        raise Unauthorized("激活码已被使用", code=ErrorCode.ACTIVATION_CODE_USED)

    now = _now()
    code_row.seats_used += 1
    code_row.used_at = now
    # Keep the pool status in step with used_at. A payment pool code can reach
    # this path too -- an admin may hand a pool code to someone directly, who then
    # redeems it at registration rather than through a payment. Without this, the
    # code would stay ``available`` in the pool and acquire_code could sell it a
    # second time to a paying buyer. Setting it here closes that double-issue gap
    # for every redemption path, not just the payment one.
    code_row.status = ActivationCodeStatus.USED
    if code_row.seats == 1:
        code_row.used_by_user_id = user.id

    # B4 step 4: grant access to exactly the space the code is bound to. A
    # whole-site code (space_id NULL) keeps space_ids=None, which means "every
    # licensed space" -- the behaviour every pre-existing code relies on. Before
    # this the field was hard-coded to None, so a code an operator scoped to one
    # book silently unlocked the entire library: ``space_ids`` is the input
    # ``scope_from_context`` narrows every content read by, so getting it wrong
    # here leaks every other book.
    granted_space_ids: list[str] | None = (
        [str(code_row.space_id)] if code_row.space_id is not None else None
    )

    licence = License(
        user_id=user.id,
        code_id=code_row.id,
        start_at=now,
        # The code's expire_at doubles as the licence window: it is the only
        # date the offline-issued code carries. None means unlimited.
        expire_at=code_row.expire_at,
        status=LicenseStatus.ACTIVE,
        space_ids=granted_space_ids,
        allow_download=_TIER_ALLOW_DOWNLOAD.get(code_row.kind, True),
    )
    session.add(licence)
    await session.flush()

    # B4 step 3: record the redemption event in the append-only ledger. This is
    # distinct from the licence above and both are needed -- ``licenses`` is the
    # user's CURRENT access state (one row per user, overwritten on renewal),
    # while ``user_activations`` is the immutable history of every redemption.
    # The ledger is what makes "which code did this user redeem, for which book,
    # when" answerable after the fact, and its unique constraint is what stops a
    # duplicate redemption of the same code+space. P1-1 built the table; this is
    # the first and only writer of it.
    session.add(
        UserActivation(
            user_id=user.id,
            code_id=code_row.id,
            space_id=code_row.space_id,
            activated_at=now,
        )
    )
    await session.flush()

    # 爱发电订单回填：码被兑换后订单标 REDEEMED，查码接口（浮窗的数据源）
    # 只返回 ISSUED/MANUAL，于是「注册登录成功进入网站后永不再显示」成立。
    # 与许可证创建同事务，不会出现「码已用但订单仍显示」的窗口。
    afdian_order = await session.scalar(
        select(AfdianOrder).where(AfdianOrder.code_id == code_row.id)
    )
    if afdian_order is not None:
        afdian_order.status = AfdianOrderStatus.REDEEMED
        afdian_order.redeemed_at = now
        await session.flush()

    await write_audit(
        session,
        action=AuditAction.REGISTER,
        actor_user_id=user.id,
        target_type="activation_code",
        target_id=code_row.code_prefix or None,
        ip=request_ip,
        detail={"kind": code_row.kind.value, "batch": code_row.batch},
    )

    # v1.9 D3：保留窗口内激活 → 逻辑删除的学习数据原样恢复。超窗口已
    # 物理清理的数据无从恢复（购买须知不承诺找回超期数据）。
    from app.services.access_service import restore_trial_data

    await restore_trial_data(session, user.id)

    # v1.9 D6：赞助对照表状态派生同步（码已兑换 → redeemed）。
    from app.services.sponsor_service import sync_lookup_status_for_code

    await sync_lookup_status_for_code(session, code_row.id)
    return licence


# ---------------------------------------------------------------------
# registration & login (A1 / A2)
# ---------------------------------------------------------------------
async def register_user(
    session: AsyncSession,
    *,
    email: str,
    code: str,
    activation_code: str,
    request_ip: str | None,
    device_fingerprint: str = "",
    user_agent: str | None = None,
    settings: Settings | None = None,
    invite_code: str = "",
) -> TokenPair:
    """Full registration: verify code, consume activation, create account.

    Args:
        session: database session.
        email: address the code was sent to.
        code: the numeric verification code.
        activation_code: the offline-issued code.
        request_ip: client address.
        device_fingerprint: opaque client id for the session row.
        user_agent: UA string for the admin session list.
        settings: configuration override.

    Returns:
        TokenPair: tokens for the freshly created account.

    Raises:
        Conflict: the address is already registered.
        Unauthorized/NotFound: propagated from code or activation checks.
    """
    cfg = settings or get_settings()
    addr = _norm_email(email)

    existing = await get_user_by_email(session, addr)
    if existing is not None:
        raise Conflict(
            "该邮箱已注册，请直接登录",
            code=ErrorCode.EMAIL_ALREADY_REGISTERED,
        )

    # Verify the email code before touching the activation code, so a wrong
    # code cannot be used to probe activation-code validity.
    await verify_code_row(session, email=addr, purpose="register", code=code, settings=cfg)

    user = User(email=addr, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()

    await redeem_activation_code(
        session, raw_code=activation_code, user=user, request_ip=request_ip
    )
    # Refresh so user.entitlement is populated for the projection.
    await session.refresh(user, ["entitlement"])

    # Optional referral (v1.5). Never fatal: a bad code must not block signup.
    if invite_code:
        try:
            from app.services import invite_service

            await invite_service.apply_invite_at_registration(
                session, user=user, invite_code=invite_code
            )
        except Exception:  # noqa: BLE001 - referral is best-effort
            logger.warning("invite bind failed for %s", addr, exc_info=True)

    return await create_session_pair(
        session,
        user=user,
        audience=TokenAudience.USER.value,
        request_ip=request_ip,
        device_fingerprint=device_fingerprint,
        user_agent=user_agent,
        audit_action=AuditAction.REGISTER,
        settings=cfg,
    )


async def register_trial_user(
    session: AsyncSession,
    *,
    email: str,
    code: str,
    request_ip: str | None,
    device_fingerprint: str = "",
    user_agent: str | None = None,
    settings: Settings | None = None,
    invite_code: str = "",
) -> TokenPair:
    """Free-trial registration: no activation code consumed (v1.9).

    验证码校验通过才建号并写入试用起点——中途流失（没完成验证）不算
    开始试用。trial_started_at 一经写入任何路径不得改写（防重复登录
    重置试用）。防滥用（D4）：临时邮箱域名黑名单 + 同 IP 24h 新注册
    上限，均在验证码校验之前拦截，不消耗验证码。

    Args:
        session: database session.
        email: address the code was sent to.
        code: the numeric verification code (purpose ``trial``).
        request_ip: client address.
        device_fingerprint: opaque client id for the session row.
        user_agent: UA string.
        settings: configuration override.
        invite_code: optional referral code (best-effort, same as register).

    Returns:
        TokenPair: tokens for the freshly created trial account.

    Raises:
        Forbidden: trial disabled, blacklisted domain, or registration closed.
        TooManyRequests: per-IP 24h trial registration cap reached.
        Conflict: the address is already registered.
        Unauthorized/NotFound: propagated from the verification-code check.
    """
    from app.core.errors import Forbidden, TooManyRequests
    from app.core.ratelimit import get_rate_limiter
    from app.services.access_service import compute_trial_end, trial_config

    cfg = settings or get_settings()
    addr = _norm_email(email)
    trial_cfg = await trial_config(session, cfg)
    if not trial_cfg.enabled:
        raise Forbidden("当前未开放免费试用", code=ErrorCode.REGISTRATION_DISABLED)
    if not cfg.registration_enabled:
        raise Forbidden("当前未开放注册", code=ErrorCode.REGISTRATION_DISABLED)

    # D4 临时邮箱：提示不暴露机制本身。
    domain = _email_domain(addr)
    if not cfg.email_domain_allowed(addr):
        raise Forbidden("请使用常用邮箱注册", code=ErrorCode.EMAIL_DOMAIN_BLOCKED)
    await _reject_disposable(session, addr, cfg, get_cache(cfg))

    # D4 同 IP 24h 上限：复用现有 Lua 固定窗口（86400s），第 N+1 个拒绝。
    ip = request_ip or "unknown"
    allowed, _current, retry_after = await get_rate_limiter(cfg).hit(
        "trial_ip", f"ip:{ip}", trial_cfg.ip_register_limit, 86400
    )
    if not allowed:
        raise TooManyRequests(
            "当前网络注册过于频繁，请稍后再试或登录已有账号",
            code=ErrorCode.RATE_LIMITED,
            headers={"Retry-After": str(max(1, retry_after))},
        )

    existing = await get_user_by_email(session, addr)
    if existing is not None:
        raise Conflict(
            "该邮箱已注册，请直接登录",
            code=ErrorCode.EMAIL_ALREADY_REGISTERED,
        )

    await _reject_alias_of_trial(session, addr)
    await verify_code_row(session, email=addr, purpose="trial", code=code, settings=cfg)

    # 小众域名按域名限速，拦住「一个新域名批量开号」。放在验证码之后计数：
    # 只有真收到信的人才占额度，外人没法替别人的域名把额度刷满。
    if not is_mainstream(domain):
        allowed, _current, retry_after = await get_rate_limiter(cfg).hit(
            "trial_domain", f"domain:{domain}", cfg.trial_domain_register_limit, 86400
        )
        if not allowed:
            raise TooManyRequests(
                "该邮箱域名注册过于频繁，请换常用邮箱或稍后再试",
                code=ErrorCode.RATE_LIMITED,
                headers={"Retry-After": str(max(1, retry_after))},
            )

    now = _now()
    user = User(
        email=addr,
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
        trial_started_at=now,
        trial_end=compute_trial_end(now, trial_cfg.days),
    )
    session.add(user)
    await session.flush()
    # 与 register_user 同模式：刷新 entitlement，避免 user_to_out 投影时
    # 触发异步懒加载（试用账号无 licence，刷新后为 None）。
    await session.refresh(user, ["entitlement"])

    if invite_code:
        try:
            from app.services import invite_service

            await invite_service.apply_invite_at_registration(
                session, user=user, invite_code=invite_code
            )
        except Exception:
            logger.warning("invite bind failed for %s", addr, exc_info=True)

    await write_audit(
        session,
        action=AuditAction.TRIAL_REGISTER,
        actor_user_id=user.id,
        target_type="user",
        target_id=str(user.id),
        ip=request_ip,
        detail={"trial_days": trial_cfg.days, "trial_end": user.trial_end.isoformat()},
    )

    return await create_session_pair(
        session,
        user=user,
        audience=TokenAudience.USER.value,
        request_ip=request_ip,
        device_fingerprint=device_fingerprint,
        user_agent=user_agent,
        audit_action=AuditAction.TRIAL_REGISTER,
        settings=cfg,
    )


async def login_with_code(
    session: AsyncSession,
    *,
    email: str,
    code: str,
    request_ip: str | None,
    device_fingerprint: str = "",
    user_agent: str | None = None,
    settings: Settings | None = None,
) -> TokenPair:
    """Passwordless login with a verification code (A1).

    Args:
        session: database session.
        email: registered address.
        code: the numeric verification code.
        request_ip: client address.
        device_fingerprint: opaque client id.
        user_agent: UA string.
        settings: configuration override.

    Returns:
        TokenPair: fresh tokens.

    Raises:
        Unauthorized: unknown address, disabled account, or bad code.
    """
    cfg = settings or get_settings()
    addr = _norm_email(email)
    # 与发码处同一道闸。两处都要有：发码拦截防的是刷邮件，这里防的是拿着
    # 旧验证码或绕过发码直接打登录接口。
    _reject_demo_account_offline(addr, cfg)
    user = await get_user_by_email(session, addr)
    if user is None:
        # Do not reveal whether the address exists until the code is right?
        # A passwordless flow must tell the user to register, so this is an
        # intentional, non-secret disclosure (the address is the identifier
        # the user themselves supplied).
        raise Unauthorized("该邮箱尚未注册", code=ErrorCode.EMAIL_NOT_REGISTERED)
    if user.status != UserStatus.ACTIVE:
        raise Unauthorized("账号已被禁用", code=ErrorCode.ACCOUNT_DISABLED)

    await verify_code_row(session, email=addr, purpose="login", code=code, settings=cfg)
    await _mark_login(session, user=user, request_ip=request_ip)

    return await create_session_pair(
        session,
        user=user,
        audience=TokenAudience.USER.value,
        request_ip=request_ip,
        device_fingerprint=device_fingerprint,
        user_agent=user_agent,
        audit_action=AuditAction.LOGIN,
        settings=cfg,
    )


async def admin_login(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    request_ip: str | None,
    device_fingerprint: str = "",
    user_agent: str | None = None,
    settings: Settings | None = None,
) -> TokenPair | TotpChallengeOut:
    """Admin console login with a password (A4 / E1).

    Issues a token with the **admin** audience, which user routes reject and
    vice versa, so the two session kinds cannot be substituted (E1).

    THREE POSSIBLE OUTCOMES
    -----------------------
    A correct password no longer guarantees a session:

    * **:class:`TokenPair`** -- TOTP is off, or this admin never enrolled and
      enrolment is optional. The pre-existing behaviour.
    * **:class:`TotpChallengeOut` with ``enrolment_required=False``** -- this
      admin HAS a second factor, so the caller must present a code to
      :func:`complete_admin_login`.
    * **:class:`TotpChallengeOut` with ``enrolment_required=True``** --
      ``admin_totp_required`` is on and this admin has no second factor yet.
      The challenge completes ENROLMENT rather than login. This branch is what
      keeps that switch from being a self-inflicted lockout: without it, turning
      the setting on would strand every un-enrolled admin -- including any
      created afterwards -- with no way into the console they administer except
      a manual database edit.

    ACCOUNT ENUMERATION
    -------------------
    Every rejection path -- unknown address, account with no password, an account
    that is not an admin, a disabled account, a wrong password -- returns the
    same message, the same error code, and takes the same time. All three
    properties matter, because an attacker enumerates with whichever channel is
    open:

    * **Message/code.** Saying "该账号不是管理员" or "账号已被禁用" proves the
      address is a real account before a single password is guessed. An earlier
      revision did exactly that, handing out a list of live admin emails.
    * **Time.** bcrypt at cost 12 is ~250ms. Returning immediately for an unknown
      address while a real one pays the hash cost is a timing oracle no rate limit
      can hide. :func:`~app.core.security.burn_password_time` equalises it.

    The REAL reason is still recorded in the audit trail (an operator
    investigating a lockout needs to know whether the password was wrong or the
    account was disabled); it is simply never returned to the caller.

    The role and status checks deliberately run AFTER the password check, not
    before. That ordering is what makes the timing uniform -- every path spends
    one bcrypt verification -- and it also stops an attacker from learning that a
    leaked password belongs to a non-admin account.

    Note that a returned CHALLENGE does disclose that the password was correct.
    That disclosure is unavoidable and not a regression: an attacker who knows a
    valid admin password has already learned everything the enumeration defence
    protects, and the challenge itself grants no session, no role and no data.
    Completing the login still requires a code they cannot produce.

    Args:
        session: database session.
        email: admin address.
        password: admin password.
        request_ip: client address.
        device_fingerprint: opaque client id.
        user_agent: UA string.
        settings: configuration override.

    Returns:
        TokenPair | TotpChallengeOut: fresh admin tokens, or a challenge when a
        second factor is required.

    Raises:
        Unauthorized: credentials rejected, for ANY of the reasons above. The
        caller cannot tell them apart.
    """
    cfg = settings or get_settings()
    addr = _norm_email(email)
    user = await get_user_by_email(session, addr)

    if user is None or user.password_hash is None:
        # Spend the bcrypt cost anyway so this path is indistinguishable from a
        # wrong password on a real account.
        burn_password_time(password)
        await _audit_admin_login_failure(
            session,
            reason="no_such_admin",
            user_id=None,
            email_domain=_email_domain(addr),
            ip=request_ip,
        )
        raise Unauthorized(_ADMIN_CREDENTIAL_FAILURE, code=ErrorCode.UNAUTHENTICATED)

    # Password first: see ACCOUNT ENUMERATION above.
    if not verify_password(password, user.password_hash):
        await _audit_admin_login_failure(
            session,
            reason="bad_password",
            user_id=user.id,
            email_domain=_email_domain(addr),
            ip=request_ip,
        )
        raise Unauthorized(_ADMIN_CREDENTIAL_FAILURE, code=ErrorCode.UNAUTHENTICATED)

    if user.role != UserRole.ADMIN:
        await _audit_admin_login_failure(
            session,
            reason="not_admin",
            user_id=user.id,
            email_domain=_email_domain(addr),
            ip=request_ip,
        )
        raise Unauthorized(_ADMIN_CREDENTIAL_FAILURE, code=ErrorCode.UNAUTHENTICATED)

    if user.status != UserStatus.ACTIVE:
        await _audit_admin_login_failure(
            session,
            reason="disabled",
            user_id=user.id,
            email_domain=_email_domain(addr),
            ip=request_ip,
        )
        raise Unauthorized(_ADMIN_CREDENTIAL_FAILURE, code=ErrorCode.UNAUTHENTICATED)

    # Every credential check has passed. Now decide whether that is ENOUGH.
    #
    # This must come before _mark_login. A challenge is not a completed login: it
    # proves the password was right, and the second factor may still fail. Bumping
    # login_count / last_login_at here would record a login that never happened,
    # which is exactly the signal an operator reads when investigating a
    # compromise -- so an incomplete attempt must not pollute it.
    if needs_second_factor(user, settings=cfg):
        challenge, expires_in = create_totp_challenge(
            str(user.id),
            purpose=TOTP_CHALLENGE_LOGIN,
            ttl_seconds=cfg.admin_totp_challenge_ttl_seconds,
            settings=cfg,
        )
        return TotpChallengeOut(
            challenge=challenge,
            expires_in=expires_in,
            enrolment_required=False,
        )

    if enrolment_demanded(user, settings=cfg):
        # admin_totp_required is on and this admin has no second factor. Hand out
        # an ENROLMENT challenge so they can bind one and reach the console in the
        # same motion. Without this branch, flipping that switch would lock out
        # every un-enrolled admin -- including any created afterwards -- with no
        # way back in except a database edit.
        #
        # The purpose differs from the login challenge above, and that difference
        # is load-bearing: an enrolment challenge can bind a NEW authenticator, so
        # accepting one at the login endpoint (or vice versa) would let an attacker
        # holding only the password install their own second factor and walk in.
        challenge, expires_in = create_totp_challenge(
            str(user.id),
            purpose=TOTP_CHALLENGE_ENROL,
            ttl_seconds=cfg.admin_totp_challenge_ttl_seconds,
            settings=cfg,
        )
        return TotpChallengeOut(
            challenge=challenge,
            expires_in=expires_in,
            enrolment_required=True,
        )

    await _mark_login(session, user=user, request_ip=request_ip)
    return await create_session_pair(
        session,
        user=user,
        audience=TokenAudience.ADMIN.value,
        request_ip=request_ip,
        device_fingerprint=device_fingerprint,
        user_agent=user_agent,
        audit_action=AuditAction.LOGIN,
        settings=cfg,
    )


async def complete_admin_login(
    session: AsyncSession,
    *,
    challenge: str,
    code: str,
    request_ip: str | None,
    device_fingerprint: str = "",
    user_agent: str | None = None,
    settings: Settings | None = None,
) -> TokenPair:
    """Finish an admin login by supplying the second factor.

    This is the second half of :func:`admin_login`. The challenge proves the
    password was verified recently; the code proves the admin holds the
    authenticator. Neither is sufficient alone.

    Args:
        session: database session.
        challenge: the token returned by :func:`admin_login`.
        code: a 6-digit TOTP code or a recovery code.
        request_ip: client address.
        device_fingerprint: opaque client id.
        user_agent: UA string.
        settings: configuration override.

    Returns:
        TokenPair: fresh admin tokens.

    Raises:
        Unauthorized: the challenge is invalid, expired, or was issued for a
        different purpose; the account vanished or was disabled in the interim;
        or the code does not match. All collapse to one message, because an
        attacker who has a valid challenge is exactly the attacker who should
        not learn which of their guesses was wrong.
    """
    cfg = settings or get_settings()

    # Purpose is enforced inside verify_totp_challenge: an ENROLMENT challenge
    # presented here is rejected, so it cannot be spent as a login.
    user_id = verify_totp_challenge(challenge, purpose=TOTP_CHALLENGE_LOGIN, settings=cfg)
    if user_id is None:
        raise Unauthorized(
            _TOTP_CHALLENGE_INVALID,
            code=ErrorCode.TOKEN_INVALID,
        )

    user = await session.get(User, uuid.UUID(user_id), options=[_ENTITLEMENT_LOAD])
    # Re-check status even though admin_login checked it minutes ago. The
    # challenge window is long enough for an operator to disable the account, and
    # a disabled admin must not be able to finish a login that started before the
    # disable. The role is re-checked for the same reason.
    if user is None or user.status != UserStatus.ACTIVE or user.role != UserRole.ADMIN:
        raise Unauthorized(_ADMIN_CREDENTIAL_FAILURE, code=ErrorCode.UNAUTHENTICATED)

    accepted, method = await verify_login_code(session, user=user, code=code, settings=cfg)
    if not accepted:
        await _audit_totp_failure(session, user=user, ip=request_ip, method=method)
        raise Unauthorized(_TOTP_CODE_FAILURE, code=ErrorCode.UNAUTHENTICATED)

    # No separate success audit here: create_session_pair below records the LOGIN
    # row, and that is the authoritative "this admin got in" signal. The method
    # (totp vs recovery) is logged by totp_service when a recovery code is spent,
    # which is the case an operator actually needs to notice -- a shrinking
    # recovery pool means someone bypassed the authenticator.
    await _mark_login(session, user=user, request_ip=request_ip)
    return await create_session_pair(
        session,
        user=user,
        audience=TokenAudience.ADMIN.value,
        request_ip=request_ip,
        device_fingerprint=device_fingerprint,
        user_agent=user_agent,
        audit_action=AuditAction.LOGIN,
        settings=cfg,
    )


async def begin_forced_enrolment(
    session: AsyncSession,
    *,
    challenge: str,
    settings: Settings | None = None,
) -> tuple[str, str, str]:
    """Return provisioning data for a FORCED enrolment, before any session exists.

    WHY THIS EXISTS
    ---------------
    The console's voluntary setup path is authenticated by ``CurrentAdmin``. An
    admin on a ``admin_totp_required`` deployment who has NOT yet enrolled cannot
    have a session -- that is the point of requiring the factor -- so they cannot
    reach it. Without this, forced enrolment is a dead end:
    :func:`enrol_and_login` needs a code read off an authenticator, and there was
    no way to bind one.

    The challenge supplied here is the ENROLMENT one :func:`admin_login` issued,
    so the caller has already proven the password. That is the same bar a
    password-only login met before this feature existed, so handing back
    provisioning data discloses nothing new.

    Args:
        session: database session.
        challenge: an ENROLMENT challenge from :func:`admin_login`.
        settings: configuration override.

    Returns:
        tuple[str, str, str]: ``(secret, provisioning_uri, qr_png)``. The secret
        is returned once and never again; it is persisted encrypted.

    Raises:
        Unauthorized: the challenge is invalid, expired, or was issued for LOGIN
        rather than ENROLMENT; or the account is gone, disabled or not an admin.
        Conflict: the account ALREADY has a second factor. Re-binding here would
        rotate the live secret and discard its recovery codes, silently locking out
        whoever holds the authenticator that is actually bound. An enrolled admin
        gets a LOGIN challenge instead, so this cannot be reached through the
        normal flow -- reaching it means a stale challenge, and refusing is safe.
    """
    cfg = settings or get_settings()

    # Purpose-bound: a LOGIN challenge is rejected here, so an attacker holding
    # only the password cannot spend one to install their own authenticator.
    user_id = verify_totp_challenge(challenge, purpose=TOTP_CHALLENGE_ENROL, settings=cfg)
    if user_id is None:
        raise Unauthorized(_TOTP_CHALLENGE_INVALID, code=ErrorCode.TOKEN_INVALID)

    user = await session.get(User, uuid.UUID(user_id))
    if user is None or user.status != UserStatus.ACTIVE or user.role != UserRole.ADMIN:
        raise Unauthorized(_ADMIN_CREDENTIAL_FAILURE, code=ErrorCode.UNAUTHENTICATED)
    if user.totp_enabled:
        raise Conflict(
            "该账号已绑定两步验证，请使用验证码登录",
            code=ErrorCode.CONFLICT,
        )

    return await totp_begin_enrolment(session, user=user, settings=cfg)


async def enrol_and_login(
    session: AsyncSession,
    *,
    challenge: str,
    code: str,
    request_ip: str | None,
    device_fingerprint: str = "",
    user_agent: str | None = None,
    settings: Settings | None = None,
) -> tuple[list[str], TokenPair]:
    """Complete forced enrolment AND issue the session, in one motion.

    This is the path :func:`admin_login` opens when ``admin_totp_required`` is on
    and the admin has no second factor yet. They arrive with an ENROLMENT
    challenge (proof the password was right) plus a code from the authenticator
    they just scanned. Both are verified, the second factor goes live, and the
    login completes -- so the admin is not bounced back to the login form having
    just proven everything once already.

    Args:
        session: database session.
        challenge: an ENROLMENT challenge from :func:`admin_login`.
        code: a 6-digit code from the authenticator.
        request_ip: client address.
        device_fingerprint: opaque client id.
        user_agent: UA string.
        settings: configuration override.

    Returns:
        tuple[list[str], TokenPair]: the plaintext recovery codes (shown once)
        and the admin session tokens.

    Raises:
        Unauthorized: the challenge is invalid, expired, or was issued for LOGIN
        rather than ENROLMENT; the account is gone, disabled or not an admin; or
        the code does not match.
        Conflict: the account ALREADY has a second factor. That cannot happen
        through the normal flow -- an enrolled admin gets a LOGIN challenge, not
        an enrolment one -- so reaching it means the challenge predates a binding
        that has since happened. Refusing is the safe reading: letting it through
        would rotate the live secret and discard the recovery codes, silently
        locking out whoever holds the authenticator that was just bound.
    """
    cfg = settings or get_settings()

    # The purpose check is what keeps the two challenge kinds apart. A LOGIN
    # challenge presented here is rejected, so a password-only attacker cannot
    # spend one to bind their OWN authenticator -- which would defeat the entire
    # point of the second factor.
    user_id = verify_totp_challenge(challenge, purpose=TOTP_CHALLENGE_ENROL, settings=cfg)
    if user_id is None:
        raise Unauthorized(_TOTP_CHALLENGE_INVALID, code=ErrorCode.TOKEN_INVALID)

    user = await session.get(User, uuid.UUID(user_id), options=[_ENTITLEMENT_LOAD])
    if user is None or user.status != UserStatus.ACTIVE or user.role != UserRole.ADMIN:
        raise Unauthorized(_ADMIN_CREDENTIAL_FAILURE, code=ErrorCode.UNAUTHENTICATED)
    if user.totp_enabled:
        raise Conflict(
            "该账号已绑定两步验证，请使用验证码登录",
            code=ErrorCode.CONFLICT,
        )

    codes = await totp_confirm_enrolment(
        session, user=user, code=code, request_ip=request_ip, settings=cfg
    )

    await _mark_login(session, user=user, request_ip=request_ip)
    pair = await create_session_pair(
        session,
        user=user,
        audience=TokenAudience.ADMIN.value,
        request_ip=request_ip,
        device_fingerprint=device_fingerprint,
        user_agent=user_agent,
        audit_action=AuditAction.LOGIN,
        settings=cfg,
    )
    return (codes, pair)


async def _mark_login(session: AsyncSession, *, user: User, request_ip: str | None) -> None:
    """Bump login counters and record the successful login.

    Args:
        session: database session.
        user: the account that just authenticated.
        request_ip: client address.
    """
    user.last_login_ip = request_ip
    user.last_login_at = _now()
    user.login_count = (user.login_count or 0) + 1
    await session.flush()


# ---------------------------------------------------------------------
# sessions & tokens (A4)
# ---------------------------------------------------------------------
async def create_session_pair(
    session: AsyncSession,
    *,
    user: User,
    audience: str,
    request_ip: str | None,
    device_fingerprint: str = "",
    user_agent: str | None = None,
    audit_action: AuditAction = AuditAction.LOGIN,
    settings: Settings | None = None,
) -> TokenPair:
    """Create a LoginSession row and mint the matching token pair.

    Also enforces the 3-device cap by evicting the oldest sessions.

    Args:
        session: database session.
        user: the authenticating account.
        audience: ``kb-site-user`` or ``kb-site-admin``.
        request_ip: client address.
        device_fingerprint: opaque client id, stored hashed.
        user_agent: UA string, truncated for storage.
        audit_action: the verb to record (login vs register).
        settings: configuration override.

    Returns:
        TokenPair: access + refresh tokens and the user projection.
    """
    cfg = settings or get_settings()
    now = _now()
    row = LoginSession(
        user_id=user.id,
        audience=audience,
        refresh_token_hash="",  # set below once the token exists
        device_fingerprint_hash=fingerprint_hash(device_fingerprint) if device_fingerprint else "",
        user_agent=(user_agent or "")[:300] or None,
        ip=request_ip,
        created_at=now,
        # Seeded rather than left NULL so the idle-timeout check has an
        # unambiguous baseline from the moment the session exists. Without it,
        # _idle_since would have to fall back to created_at, and the two would
        # silently disagree about a session that has never made a request.
        last_used_at=now,
        expired_at=now + timedelta(days=cfg.refresh_token_ttl_days),
    )
    session.add(row)
    await session.flush()  # populates row.id

    refresh = create_refresh_token(
        str(user.id),
        role=user.role.value,
        audience=audience,
        session_id=str(row.id),
        settings=cfg,
    )
    row.refresh_token_hash = hash_token(refresh)
    access = create_access_token(
        str(user.id),
        role=user.role.value,
        audience=audience,
        session_id=str(row.id),
        settings=cfg,
    )
    await session.flush()

    await evict_excess_sessions(session, user=user, audience=audience, settings=cfg)

    await write_audit(
        session,
        action=audit_action,
        actor_user_id=user.id,
        target_type="session",
        target_id=str(row.id),
        ip=request_ip,
        detail={"audience": audience},
    )

    return TokenPair(
        access_token=access,
        refresh_token=refresh,
        expires_in=cfg.access_token_ttl_minutes * 60,
        user=user_to_out(user),
        # The same audience written to the session row and to the audit detail
        # above, so the cookie the browser gets always matches the session the
        # server created. /auth/refresh reads this to choose the cookie name.
        audience=audience,
    )


async def evict_excess_sessions(
    session: AsyncSession,
    *,
    user: User,
    audience: str,
    settings: Settings | None = None,
) -> int:
    """Revoke the oldest sessions beyond the per-user device cap (A4).

    Args:
        session: database session.
        user: the account whose sessions are being capped.
        audience: only sessions of this audience count toward the cap, so a
            user's admin sessions and user sessions are capped separately.
        settings: configuration override.

    Returns:
        int: how many sessions were revoked.
    """
    cfg = settings or get_settings()
    now = _now()
    stmt = (
        select(LoginSession)
        .where(
            LoginSession.user_id == user.id,
            LoginSession.audience == audience,
            LoginSession.revoked_at.is_(None),
            LoginSession.expired_at > now,
        )
        .order_by(LoginSession.created_at.asc())
    )
    live = list((await session.execute(stmt)).scalars().all())
    excess = len(live) - cfg.max_active_sessions
    if excess <= 0:
        return 0
    evicted = 0
    for old in live[:excess]:
        old.revoked_at = now
        evicted += 1
        await write_audit(
            session,
            action=AuditAction.SESSION_KICKED,
            actor_user_id=user.id,
            target_type="session",
            target_id=str(old.id),
            ip=old.ip,
            detail={"reason": "device_cap"},
        )
    await session.flush()
    return evicted


async def refresh_session(
    session: AsyncSession,
    *,
    refresh_token: str,
    request_ip: str | None,
    device_fingerprint: str = "",
    user_agent: str | None = None,
    settings: Settings | None = None,
) -> TokenPair:
    """Rotate a refresh token into a new session + token pair (A4).

    The presented session is revoked and a fresh one is created, so a
    stolen refresh token cannot be replayed indefinitely: the legitimate
    client's next refresh would find its session already revoked.

    Args:
        session: database session.
        refresh_token: the presented refresh token.
        request_ip: client address.
        device_fingerprint: opaque client id.
        user_agent: UA string.
        settings: configuration override.

    Returns:
        TokenPair: new tokens.

    Raises:
        Unauthorized: the token is invalid, expired, revoked, or its
            session no longer exists.
    """
    cfg = settings or get_settings()
    audience = _audience_from_refresh(cfg, refresh_token)
    try:
        claims = decode_token(
            refresh_token,
            expected_type="refresh",
            audience=audience,
            settings=cfg,
        )
    except JWTError as exc:
        raise Unauthorized("登录状态已失效，请重新登录", code=ErrorCode.TOKEN_INVALID) from exc

    user_id = claims.get("sub")
    sid = claims.get("sid")
    row = await _load_session(session, refresh_token=refresh_token, session_id=sid)
    if row is None or not row.is_live:
        raise Unauthorized("登录状态已失效，请重新登录", code=ErrorCode.SESSION_REVOKED)

    user = await session.get(User, uuid.UUID(str(user_id)), options=[_ENTITLEMENT_LOAD])
    if user is None or user.status != UserStatus.ACTIVE:
        raise Unauthorized("账号不可用", code=ErrorCode.ACCOUNT_DISABLED)

    # Idle timeout, checked against the session being presented -- and it MUST
    # come before the rotation below. A successful refresh creates a brand-new
    # session whose last_used_at is "now", so if this ran afterwards (or not at
    # all) a client could keep a console alive indefinitely by waiting for each
    # 15-minute access token to lapse and then refreshing. Enforcing it here makes
    # the 7-day refresh token unable to outlive the idle budget.
    _enforce_idle_timeout(row, settings=cfg)

    # Revoke the presented session (rotation).
    row.revoked_at = _now()
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.TOKEN_REFRESH,
        actor_user_id=user.id,
        target_type="session",
        target_id=str(row.id),
        ip=request_ip,
        detail={"audience": row.audience},
    )

    return await create_session_pair(
        session,
        user=user,
        audience=row.audience,
        request_ip=request_ip,
        device_fingerprint=device_fingerprint or "",
        user_agent=user_agent,
        audit_action=AuditAction.TOKEN_REFRESH,
        settings=cfg,
    )


def _audience_from_refresh(cfg: Settings, token: str) -> str:
    """Best-effort audience hint for decoding a refresh token.

    ``decode_token`` requires an expected audience, but the caller does not
    know yet whether this is a user or admin token. We peek at the unverified
    header/payload purely to pick the right audience, then let
    ``decode_token`` do the *verified* decode (signature + exp + aud). A
    forged ``aud`` here cannot help an attacker: the verified decode still
    requires a correct signature over that same audience.

    Args:
        cfg: settings (for the two known audiences).
        token: the raw refresh token.

    Returns:
        str: the audience to expect; defaults to the user audience.
    """
    try:
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload_b64))
        aud = data.get("aud")
        if aud in (cfg.jwt_audience_user, cfg.jwt_audience_admin):
            return str(aud)
    except (ValueError, IndexError, KeyError):
        pass
    return cfg.jwt_audience_user


async def _load_session(
    session: AsyncSession,
    *,
    refresh_token: str | None = None,
    session_id: str | None = None,
) -> LoginSession | None:
    """Load a session by refresh-token digest or by id.

    Args:
        session: database session.
        refresh_token: raw refresh token (hashed for lookup).
        session_id: session id string.

    Returns:
        LoginSession | None: the row, or None when not found.
    """
    if refresh_token is not None:
        stmt = select(LoginSession).where(
            LoginSession.refresh_token_hash == hash_token(refresh_token)
        )
        return (await session.execute(stmt)).scalar_one_or_none()
    if session_id is not None:
        return await session.get(LoginSession, uuid.UUID(str(session_id)))
    return None


def _idle_since(row: LoginSession, now: datetime) -> timedelta:
    """How long a session has been idle, for the admin idle timeout.

    Args:
        row: the session being checked.
        now: a single clock reading, so the comparison is internally consistent.

    Returns:
        timedelta: idle duration. Falls back to ``created_at`` for a session whose
        ``last_used_at`` is NULL -- which can only be a row created before this
        column was seeded, and treating it as idle-since-creation is the safe
        reading (it never grants more time than the row has existed).
    """
    baseline = row.last_used_at or row.created_at
    if baseline.tzinfo is None:
        # asyncpg returns timezone-aware values for timestamptz, so this is a
        # guard rather than an expected path. Comparing naive against aware
        # raises TypeError, which would turn an idle check into a 500.
        baseline = baseline.replace(tzinfo=UTC)
    return now - baseline


def _enforce_idle_timeout(
    row: LoginSession, *, settings: Settings, now: datetime | None = None
) -> None:
    """Refuse a request when an admin session has been idle too long.

    Applies to admin sessions only, and only when
    ``admin_session_idle_minutes`` is non-zero. Readers are deliberately exempt:
    see the comment on that setting.

    WHY THIS MUST ALSO RUN ON THE REFRESH PATH
    ------------------------------------------
    Enforcing it only in :func:`resolve_session_by_access` would make it
    trivially bypassable. The access token lives 15 minutes and the refresh token
    7 days, so a client that simply waits for the access token to expire and then
    calls ``/auth/refresh`` gets a brand-new session with a fresh
    ``last_used_at`` -- and the idle clock restarts forever. Both paths call this,
    so waiting out the access token buys nothing.

    WHY THE CALLER MUST NOT TOUCH ``last_used_at`` FIRST
    ----------------------------------------------------
    The check reads the OLD value; updating it before checking would reset the
    idle clock on every attempt, including the failed ones, so the window could
    never elapse. Callers therefore invoke this BEFORE bumping
    ``last_used_at``.

    THE LOCKOUT IS SELF-SUSTAINING AND NEEDS NO WRITE
    -------------------------------------------------
    This deliberately does NOT revoke the row. Setting ``revoked_at`` here would
    not persist anyway: the caller raises, :func:`app.db.session.get_db` rolls the
    request session back, and the write disappears -- so claiming revocation would
    be a lie a future reader acts on.

    Nothing durable is needed, because the decision is a pure function of
    ``last_used_at`` and the clock. Both enforcement points bump ``last_used_at``
    only AFTER this check passes, and a rejected request therefore never advances
    it. The next attempt reads the same stale timestamp, computes the same overage,
    and is refused again -- indefinitely. A session past its idle budget cannot
    recover by retrying, and the daily maintenance sweep retires it once its
    ``expired_at`` passes.

    Args:
        row: the session backing this request.
        settings: configuration, for the idle budget.
        now: the reference instant. Defaults to the current time; a caller passes
            it only to make the comparison deterministic. That is not a testing
            concession bolted on afterwards -- the budget is an inequality against
            a moving clock, so without an injectable instant the boundary case
            ("exactly 60 minutes") cannot be asserted at all. The test would
            otherwise measure whatever elapsed while the machine got there.

    Raises:
        Unauthorized: the session sat idle past the budget.
    """
    if row.audience != TokenAudience.ADMIN.value:
        return
    budget_minutes = settings.admin_session_idle_minutes
    if budget_minutes <= 0:
        return

    if _idle_since(row, now or _now()) > timedelta(minutes=budget_minutes):
        raise Unauthorized(
            "长时间未操作，请重新登录",
            code=ErrorCode.SESSION_IDLE_TIMEOUT,
        )


async def resolve_session_by_access(
    session: AsyncSession,
    *,
    access_token: str,
    audience: str,
    settings: Settings | None = None,
) -> AuthContext:
    """Resolve an access token into a live :class:`AuthContext`.

    Verifies the signature/type/audience, then confirms the backing session
    row still exists and is live. A revoked session therefore invalidates an
    otherwise-valid access token immediately, which is what makes logout and
    the device cap actually bite before the 15-minute expiry.

    Args:
        session: database session.
        access_token: the presented bearer token.
        audience: expected audience (user vs admin).
        settings: configuration override.

    Returns:
        AuthContext: the resolved principal.

    Raises:
        Unauthorized: token invalid/expired, session revoked, or user inactive.
    """
    cfg = settings or get_settings()
    try:
        claims = decode_token(access_token, expected_type="access", audience=audience, settings=cfg)
    except JWTError as exc:
        raise Unauthorized("登录状态已失效，请重新登录", code=ErrorCode.TOKEN_INVALID) from exc

    sid = claims.get("sid")
    user_id = claims.get("sub")
    row = await _load_session(session, session_id=sid)
    if row is None or not row.is_live:
        raise Unauthorized("登录状态已失效，请重新登录", code=ErrorCode.SESSION_REVOKED)

    user = await session.get(User, uuid.UUID(str(user_id)), options=[_ENTITLEMENT_LOAD])
    if user is None or user.status != UserStatus.ACTIVE:
        raise Unauthorized("账号不可用", code=ErrorCode.ACCOUNT_DISABLED)

    # Idle timeout is enforced BEFORE last_used_at is touched. Reversing these two
    # lines would let a rejected request reset the idle clock, making the budget
    # unreachable. See _enforce_idle_timeout.
    _enforce_idle_timeout(row, settings=cfg)

    # Touch last_used: it feeds the idle check above and the admin session list.
    row.last_used_at = _now()
    return AuthContext(user=user, session=row, audience=audience)


async def logout_session(
    session: AsyncSession,
    *,
    current_session: LoginSession | None = None,
    refresh_token: str | None = None,
    access_token: str | None = None,
    request_ip: str | None = None,
    settings: Settings | None = None,
) -> bool:
    """Revoke a session (A4).

    The caller normally passes ``current_session``: the LoginSession already
    resolved by the ``CurrentUser`` dependency, which is authoritative and
    needs no re-decoding. ``refresh_token`` / ``access_token`` remain as
    fallbacks for callers that hold only a token (e.g. a client-side
    "log out this device" action). Precedence is current_session first,
    because a request must never be able to revoke a *different* session
    than the one it authenticated with.

    Revoking is idempotent: logging out twice returns True.

    Args:
        session: database session.
        current_session: the already-resolved session for this request.
        refresh_token: fallback selector when only a refresh token is held.
        access_token: fallback selector when only an access token is held.
        request_ip: client address.
        settings: configuration override.

    Returns:
        bool: True when a session was revoked (or already revoked).
    """
    cfg = settings or get_settings()
    row: LoginSession | None = current_session
    if row is None and refresh_token:
        row = await _load_session(session, refresh_token=refresh_token)
    elif row is None and access_token:
        try:
            # Decode without audience enforcement: logout must work for both
            # user and admin tokens, and we only need the sid.
            claims = decode_token(
                access_token,
                expected_type="access",
                audience=cfg.jwt_audience_user,
                settings=cfg,
            )
        except JWTError:
            try:
                claims = decode_token(
                    access_token,
                    expected_type="access",
                    audience=cfg.jwt_audience_admin,
                    settings=cfg,
                )
            except JWTError:
                return False
        row = await _load_session(session, session_id=claims.get("sid"))

    if row is None:
        return False
    if row.revoked_at is None:
        row.revoked_at = _now()
        await session.flush()
        await write_audit(
            session,
            action=AuditAction.LOGOUT,
            actor_user_id=row.user_id,
            target_type="session",
            target_id=str(row.id),
            ip=request_ip,
        )
    return True
