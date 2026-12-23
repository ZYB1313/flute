"""Authentication routes (A1-A4).

Thin by construction: each handler validates its body with a Pydantic
schema, resolves the client IP, calls into :mod:`app.services.auth`, and
wraps the result in the shared ``ok`` envelope. No JWT parsing, no role
checks and no business rules live here -- they live in the service and the
``CurrentUser`` / ``CurrentAdmin`` dependencies, which keeps every
authorization decision in one auditable place.

Rate limits (F5) are applied per-endpoint via the ``ratelimit`` dependency
rather than in nginx, because only the application knows which email and
which flow a request belongs to.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentAccount, CurrentAdmin, CurrentUser
from app.core.config import get_settings
from app.core.deps import DbSession, request_ip
from app.core.errors import BadRequest, ErrorCode, NotFound, TooManyRequests, Unauthorized
from app.core.ratelimit import (
    check_not_blocked,
    check_rate,
    clear_failures,
    get_rate_limiter,
    record_failure,
)
from app.core.session_cookies import (
    clear_refresh_cookie,
    read_refresh_cookie,
    set_refresh_cookie,
)
from app.models.enums import AuditAction, TokenAudience
from app.schemas.auth import (
    AdminLoginIn,
    AdminTotpEnrolOut,
    AdminTotpVerifyIn,
    LoginIn,
    LogoutIn,
    NicknameIn,
    RedeemIn,
    RefreshIn,
    RegisterIn,
    SendCodeIn,
    SendCodeOut,
    SessionOut,
    TokenPair,
    TotpChallengeOut,
)
from app.schemas.common import ok
from app.services.audit import write_audit_durable
from app.services.auth import (
    admin_login,
    begin_forced_enrolment,
    complete_admin_login,
    enrol_and_login,
    login_with_code,
    logout_session,
    redeem_activation_code,
    refresh_session,
    register_trial_user,
    register_user,
    send_verification_code,
    set_nickname,
    user_to_out,
)

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.auth")

router = APIRouter(prefix="/auth", tags=["auth"])


def _fingerprint(request: Request) -> str:
    """Derive a coarse device fingerprint for the session row (A4).

    Not a security boundary -- only a hint for the admin "active sessions"
    list and for recognising repeat logins from one device. Built from the
    User-Agent, which is the only stable-ish client signal available without
    JavaScript.

    Args:
        request: the incoming request.

    Returns:
        str: a fingerprint string, possibly empty.
    """
    return request.headers.get("user-agent", "")[:200]


def _session_response(
    response: Response,
    pair: TokenPair,
    *,
    audience: str,
    request: Request | None = None,
) -> dict[str, Any]:
    """Set the refresh cookie and project a token pair into a browser body.

    Every endpoint that issues a session goes through here, so the cookie
    attributes and the response shape cannot drift apart between login, register,
    the two admin two-step paths and refresh. One implementation, five callers.

    Args:
        response: the outgoing response; the cookie is attached to it in place.
        pair: the full token pair from the service layer. Its ``refresh_token`` is
            used ONLY to set the cookie and is deliberately absent from the
            returned body.
        audience: ``kb-site-admin`` or ``kb-site-user``. Chooses the cookie name
            and its SameSite policy, so the console and the reader sessions cannot
            overwrite each other in one browser.
        request: the incoming request, forwarded so the cookie's ``Secure``
            attribute follows the browser's real scheme (X-Forwarded-Proto).

    Returns:
        dict[str, Any]: the ``ok``-envelope payload -- access token, expiry and
        user projection, with no refresh token.
    """
    set_refresh_cookie(
        response, refresh_token=pair.refresh_token, audience=audience, request=request
    )
    body = SessionOut(
        access_token=pair.access_token,
        expires_in=pair.expires_in,
        user=pair.user,
    )
    return body.model_dump()


async def _rate_send_code(request: Request) -> None:
    """Throttle verification-code dispatch (F5).

    Args:
        request: the incoming request.

    Raises:
        TooManyRequests: when the per-IP send-code limit is exceeded.
    """
    await check_rate("send_code", request, "rate_limit_send_code")
    await check_rate("send_code_hourly", request, "rate_limit_send_code_hourly")


#: 同一邮箱、同一用途两次发码的最短间隔。前端倒计时更长，正常用户碰不到；
#: 服务端不限的话，直接调接口就能轰炸别人的邮箱，还会不断作废对方刚收到的码。
_RESEND_SECONDS = 55


async def _rate_login(request: Request) -> None:
    """Throttle login attempts (F5).

    Args:
        request: the incoming request.

    Raises:
        TooManyRequests: when the per-IP login limit is exceeded.
    """
    await check_rate("login", request, "rate_limit_login")


#: Redis key namespace for activation brute-force tracking. Two identifiers are
#: tracked under it -- the client IP and the submitted email -- so an attack is
#: caught whether it rotates one or the other.
_ACTIVATION_BUCKET = "activation"

#: Separate namespace for admin-console login. Keeping it apart from
#: ``_ACTIVATION_BUCKET`` means an attacker burning through activation guesses
#: cannot get the console blocked (or vice versa), and the two surfaces can carry
#: different thresholds -- the console is stricter, since there are only a few
#: admin accounts and a legitimate admin mistypes once or twice, not five times.
_ADMIN_LOGIN_BUCKET = "admin_login"


async def _rate_admin_login(request: Request) -> None:
    """Throttle admin console login attempts.

    The sliding window bounds raw request RATE. The consecutive-failure block in
    :func:`admin_login_route` bounds repeated WRONG GUESSES. Both are needed: a
    window alone lets a patient attacker stay under the per-minute cap forever,
    and a block alone does not stop a burst of attempts that each use a fresh
    identity.

    Args:
        request: the incoming request.

    Raises:
        TooManyRequests: when the per-IP admin login limit is exceeded.
    """
    await check_rate("admin_login", request, "rate_limit_admin_login")


async def _rate_register(request: Request) -> None:
    """Throttle activation-code registration (F5).

    A coarse per-IP sliding window, layered under the consecutive-failure block
    in :func:`register`. The window bounds raw request rate; the block bounds
    repeated wrong guesses. Both are needed: a window alone lets a slow guesser
    stay under the per-minute cap indefinitely.

    Args:
        request: the incoming request.

    Raises:
        TooManyRequests: when the per-IP limit is exceeded.
    """
    await check_rate("register", request, "rate_limit_activation")


async def _audit_brute_force_block(
    session: AsyncSession, ip: str | None, email_domain: str
) -> None:
    """Record a brute-force block in the audit trail, durably.

    This runs on a request whose session is about to be rolled back -- the failed
    register attempt raises, and :func:`app.db.session.get_db` rolls back
    everything written on it, including any audit row flushed there. A block is
    exactly the event an operator must be able to see later ("was this IP
    hammering activation codes?"), so it must not depend on the request's
    transaction. :func:`~app.services.audit.write_audit_durable` commits on its
    own session for that reason.

    The email is reduced to its domain: the audit trail must not become a store
    of addresses that were merely *guessed at*, most of which belong to nobody.

    Args:
        session: the request session, used only to inherit its database binding.
        ip: the blocked client address.
        email_domain: the domain part of the address that was being attacked.
    """
    await write_audit_durable(
        session,
        action=AuditAction.ACTIVATION_BRUTE_FORCE_BLOCKED,
        target_type="activation",
        target_id=email_domain or None,
        ip=ip,
        detail={"bucket": _ACTIVATION_BUCKET},
    )
    logger.error("activation brute-force block triggered: ip=%s domain=%s", ip, email_domain)


async def _audit_admin_brute_force_block(
    session: AsyncSession, ip: str | None, email_domain: str
) -> None:
    """Record an admin-console brute-force block, durably.

    Same reason as :func:`_audit_brute_force_block`: the login handler raises on
    failure, :func:`app.db.session.get_db` rolls back the request session, and an
    audit row written there would vanish. A block on the console is the single
    most important security event this site produces -- it means someone was
    actively attacking the admin account -- so it must survive the rollback.

    Separate from the activation block above so an operator can filter "attacks on
    the console" without wading through reader-side noise.

    Args:
        session: the request session, used only to inherit its database binding.
        ip: the blocked client address.
        email_domain: domain part of the address being attacked; never the full
        address, since most guessed addresses belong to nobody.
    """
    await write_audit_durable(
        session,
        action=AuditAction.ADMIN_BRUTE_FORCE_BLOCKED,
        target_type="admin_login",
        target_id=email_domain or None,
        ip=ip,
        detail={"bucket": _ADMIN_LOGIN_BUCKET},
    )
    logger.error("ADMIN console brute-force block triggered: ip=%s domain=%s", ip, email_domain)


@router.post(
    "/send-code",
    summary="发送邮箱验证码",
    dependencies=[Depends(_rate_send_code)],
)
async def send_code(
    payload: SendCodeIn,
    request: Request,
    session: DbSession,
) -> dict[str, Any]:
    """Send a login or registration verification code (A1).

    Args:
        payload: email and purpose.
        request: the incoming request (for IP resolution).
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with :class:`SendCodeOut` data. In
        dev mail mode the code is echoed for local testing; in production
        ``dev_code`` is null.
    """
    limiter = get_rate_limiter()
    actor = f"{str(payload.email).strip().lower()}:{payload.purpose}"
    if await limiter.remaining("resend", actor, 1, _RESEND_SECONDS) <= 0:
        raise TooManyRequests(
            "验证码刚刚发送过，请稍后再试",
            code=ErrorCode.CODE_RESEND_TOO_SOON,
            headers={"Retry-After": str(_RESEND_SECONDS)},
        )
    dev_code, resend_after = await send_verification_code(
        session,
        email=str(payload.email),
        purpose=payload.purpose,
        request_ip=request_ip(request),
        captcha_verify_param=payload.captcha_verify_param,
    )
    # 发送成功才开始计时：被验证码或域名规则拒绝的用户可以马上改正重试。
    await limiter.hit("resend", actor, 1, _RESEND_SECONDS)
    body = SendCodeOut(sent=True, resend_after=resend_after, dev_code=dev_code)
    return ok(body.model_dump())


@router.post(
    "/register",
    response_model=None,
    summary="激活码注册",
    dependencies=[Depends(_rate_register)],
)
async def register(
    payload: RegisterIn,
    request: Request,
    response: Response,
    session: DbSession,
) -> dict[str, Any]:
    """Register with an email code plus an activation code (A2).

    This is the endpoint that consumes an activation code, so it is the one an
    attacker would brute-force to guess a valid code. Two defences layer on top
    of the per-IP window from :func:`_rate_register`:

    * **Consecutive-failure block.** A wrong guess (bad email code, or a bad /
      used / expired / revoked / locked activation code) increments a Redis
      counter keyed by BOTH the IP and the email, so rotating either does not
      reset progress. Past ``activation_max_failures`` the caller is blocked for
      ``activation_block_minutes``. A success clears both counters.
    * **Block survives rollback.** The block itself lives in Redis (independent of
      the request's database session), and the audit row is written on a separate
      committed session, because this handler raises on failure and
      :func:`app.db.session.get_db` rolls back everything on the request session.

    Args:
        payload: email, verification code and activation code.
        request: the incoming request.
        response: the outgoing response; the refresh cookie is attached to it.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with a :class:`SessionOut` -- the access
        token and user projection. The refresh token is delivered as an HttpOnly
        cookie rather than in the body.

    Raises:
        TooManyRequests: the caller is currently blocked for repeated failures.
        Unauthorized / NotFound / Conflict: propagated from registration; a
        credential failure also counts toward the block.
    """
    ip = request_ip(request)
    email = str(payload.email)
    email_domain = email.rsplit("@", 1)[-1].lower() if "@" in email else ""

    # v1.9：试用注册免激活码，走独立服务路径（D4 防滥用在服务层：
    # 黑名单 + 同 IP 24h 上限）。不消耗激活码，也不进激活码防爆破计数。
    if payload.mode == "trial":
        trial_pair: TokenPair = await register_trial_user(
            session,
            email=email,
            code=payload.code,
            request_ip=ip,
            device_fingerprint=_fingerprint(request),
            user_agent=request.headers.get("user-agent"),
            invite_code=payload.invite_code,
        )
        return ok(
            _session_response(response, trial_pair, audience=trial_pair.audience, request=request)
        )

    # 激活码注册（默认模式）：保持旧强校验——码必填且必须有效。
    if len(payload.activation_code.strip()) < 4:
        raise BadRequest("请填写激活码", code=ErrorCode.VALIDATION_FAILED)

    # Reject a blocked caller before touching the database or consuming a code.
    await check_not_blocked(_ACTIVATION_BUCKET, f"ip:{ip}")
    await check_not_blocked(_ACTIVATION_BUCKET, f"email:{email}")

    try:
        pair: TokenPair = await register_user(
            session,
            email=email,
            code=payload.code,
            activation_code=payload.activation_code,
            request_ip=ip,
            device_fingerprint=_fingerprint(request),
            user_agent=request.headers.get("user-agent"),
            invite_code=payload.invite_code,
        )
    except (Unauthorized, NotFound):
        # A wrong guess. Count it under both identifiers; if either tips over the
        # threshold, record the block. Re-raise unchanged so the caller sees the
        # real reason (and cannot distinguish "no such code" from "used code").
        blocked_ip = await record_failure(_ACTIVATION_BUCKET, f"ip:{ip}")
        blocked_email = await record_failure(_ACTIVATION_BUCKET, f"email:{email}")
        if blocked_ip or blocked_email:
            await _audit_brute_force_block(session, ip, email_domain)
        raise

    # Success: clear both counters so a legitimate user is never blocked by
    # earlier typos.
    await clear_failures(_ACTIVATION_BUCKET, f"ip:{ip}")
    await clear_failures(_ACTIVATION_BUCKET, f"email:{email}")
    return ok(_session_response(response, pair, audience=pair.audience, request=request))


@router.post(
    "/login",
    response_model=None,
    summary="邮箱验证码登录",
    dependencies=[Depends(_rate_login)],
)
async def login(
    payload: LoginIn,
    request: Request,
    response: Response,
    session: DbSession,
) -> dict[str, Any]:
    """Passwordless login with an email verification code (A1).

    Args:
        payload: email and verification code.
        request: the incoming request.
        response: the outgoing response; the refresh cookie is attached to it.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with a :class:`SessionOut` -- the access
        token and user projection, with the refresh token delivered as an HttpOnly
        cookie instead.
    """
    pair = await login_with_code(
        session,
        email=str(payload.email),
        code=payload.code,
        request_ip=request_ip(request),
        device_fingerprint=_fingerprint(request),
        user_agent=request.headers.get("user-agent"),
    )
    return ok(_session_response(response, pair, audience=pair.audience, request=request))


@router.post(
    "/admin/login",
    response_model=None,
    summary="管理员登录",
    dependencies=[Depends(_rate_admin_login)],
)
async def admin_login_route(
    payload: AdminLoginIn,
    request: Request,
    response: Response,
    session: DbSession,
) -> dict[str, Any]:
    """Admin console login with a password (A4 / E1).

    Three layers defend this endpoint, and each covers what the others cannot:

    * **Sliding window** (:func:`_rate_admin_login`) bounds raw request rate.
    * **Consecutive-failure block** below bounds repeated wrong guesses. A window
      alone is useless against a patient attacker who stays under it; the block is
      what actually stops credential stuffing. Counted under BOTH the IP and the
      submitted email so rotating either one does not reset progress.
    * **Uniform failure response** from :func:`app.services.auth.admin_login`,
      which returns one identical message and takes one identical amount of time
      for every rejection reason, so the endpoint cannot be used to enumerate
      which addresses are registered admins.

    The block lives in Redis, not the database, so it survives the rollback that
    :func:`app.db.session.get_db` performs when this handler raises; the audit row
    is written on its own committed session for the same reason.

    Args:
        payload: admin email and password.
        request: the incoming request.
        response: the outgoing response; the refresh cookie is attached to it, but
            ONLY when a session is actually issued -- never on the challenge path.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with either a :class:`SessionOut` (signed
        in) or a :class:`TotpChallengeOut` (second factor required). The refresh
        token is delivered as an HttpOnly cookie rather than in the body.

    Raises:
        TooManyRequests: the caller is currently blocked for repeated failures.
        Unauthorized: credentials rejected.
    """
    ip = request_ip(request)
    email = str(payload.email)
    email_domain = email.rsplit("@", 1)[-1].lower() if "@" in email else ""
    cfg = get_settings()

    # Reject a blocked caller before touching the database or spending ~250ms on
    # bcrypt. Checking the IP first is what makes a distributed attack expensive:
    # without it, each new address would get a fresh budget.
    await check_not_blocked(_ADMIN_LOGIN_BUCKET, f"ip:{ip}")
    await check_not_blocked(_ADMIN_LOGIN_BUCKET, f"email:{email}")

    try:
        result = await admin_login(
            session,
            email=email,
            password=payload.password,
            request_ip=ip,
            device_fingerprint=_fingerprint(request),
            user_agent=request.headers.get("user-agent"),
            settings=cfg,
        )
    except Unauthorized:
        # A wrong guess. Count it under both identifiers using the console's
        # stricter thresholds; if either tips over, audit the block. Re-raised
        # unchanged so the caller still sees the single uniform message.
        blocked_ip = await record_failure(
            _ADMIN_LOGIN_BUCKET,
            f"ip:{ip}",
            settings=cfg,
            max_failures=cfg.admin_login_max_failures,
            block_minutes=cfg.admin_login_block_minutes,
        )
        blocked_email = await record_failure(
            _ADMIN_LOGIN_BUCKET,
            f"email:{email}",
            settings=cfg,
            max_failures=cfg.admin_login_max_failures,
            block_minutes=cfg.admin_login_block_minutes,
        )
        if blocked_ip or blocked_email:
            await _audit_admin_brute_force_block(session, ip, email_domain)
        raise

    # Success: clear both counters so a legitimate admin who mistyped earlier is
    # not blocked by their own typos.
    await clear_failures(_ADMIN_LOGIN_BUCKET, f"ip:{ip}")
    await clear_failures(_ADMIN_LOGIN_BUCKET, f"email:{email}")

    # A correct password no longer always yields a session. When the account has a
    # second factor -- or the deployment requires one -- the service returns a
    # TotpChallengeOut instead of a TokenPair, and the console must come back to
    # /admin/login/totp (or /admin/login/enrol) with a code.
    if isinstance(result, TotpChallengeOut):
        # NO COOKIE ON THIS BRANCH, and that is the load-bearing part. A challenge
        # proves the password was correct but the login is NOT complete. Setting a
        # refresh cookie here would hand out a renewable session to anyone who
        # knows the password alone -- which is precisely what the second factor
        # exists to prevent, and it would silently reopen the hole the TOTP work
        # closed.
        return ok(result.model_dump())

    return ok(_session_response(response, result, audience=result.audience, request=request))


@router.post(
    "/admin/login/totp",
    response_model=None,
    summary="管理员两步验证",
    dependencies=[Depends(_rate_admin_login)],
)
async def admin_totp_route(
    payload: AdminTotpVerifyIn,
    request: Request,
    response: Response,
    session: DbSession,
) -> dict[str, Any]:
    """Complete an admin login by supplying the second factor.

    The second half of :func:`admin_login_route`. Rate-limited under the SAME
    window as the password step, deliberately: an attacker who holds a valid
    challenge (because they know the password) is now guessing 6-digit codes, and
    without a shared budget they would get a fresh allowance per attempt.

    A wrong code also feeds the consecutive-failure block, using the same bucket
    as the password step. TOTP is 10^6 per 30-second window -- brute-forceable in
    principle, and the block is what makes it infeasible in practice. The block is
    keyed by IP here; there is no email in this request, and the challenge already
    binds it to one account, so IP is the only rotating identifier left to cover.

    Args:
        payload: the challenge and the submitted code.
        request: the incoming request.
        response: the outgoing response; the refresh cookie is attached to it.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with a :class:`SessionOut`. The refresh
        token arrives as an HttpOnly cookie, not in the body.

    Raises:
        TooManyRequests: the caller is currently blocked for repeated failures.
        Unauthorized: the challenge is invalid or the code is wrong.
    """
    ip = request_ip(request)
    cfg = get_settings()

    await check_not_blocked(_ADMIN_LOGIN_BUCKET, f"ip:{ip}")

    try:
        pair = await complete_admin_login(
            session,
            challenge=payload.challenge,
            code=payload.code,
            request_ip=ip,
            device_fingerprint=_fingerprint(request),
            user_agent=request.headers.get("user-agent"),
            settings=cfg,
        )
    except Unauthorized:
        blocked = await record_failure(
            _ADMIN_LOGIN_BUCKET,
            f"ip:{ip}",
            settings=cfg,
            max_failures=cfg.admin_login_max_failures,
            block_minutes=cfg.admin_login_block_minutes,
        )
        if blocked:
            await _audit_admin_brute_force_block(session, ip, "")
        raise

    await clear_failures(_ADMIN_LOGIN_BUCKET, f"ip:{ip}")
    return ok(_session_response(response, pair, audience=pair.audience, request=request))


@router.post(
    "/admin/login/enrol/setup",
    response_model=None,
    summary="强制绑定时获取二维码",
    dependencies=[Depends(_rate_admin_login)],
)
async def admin_enrol_setup_route(
    payload: AdminTotpVerifyIn,
    session: DbSession,
) -> dict[str, Any]:
    """Return the provisioning QR for a FORCED enrolment, before any session exists.

    WHY THIS ENDPOINT EXISTS
    ------------------------
    The console's own ``POST /admin/security/totp/setup`` needs an authenticated
    session. An admin on a ``admin_totp_required`` deployment who has NOT yet
    enrolled cannot get one -- that is the whole point of requiring the second
    factor -- so they cannot reach the settings screen to obtain a QR code. The
    forced-enrolment flow would be a dead end: ``/admin/login/enrol`` needs a code
    from an authenticator, but there was no way to bind one.

    This closes the gap. The login response already carried an ENROLMENT
    challenge; presenting it here yields the provisioning data, and the admin then
    scans it and posts the code to ``/admin/login/enrol``.

    WHAT THE CHALLENGE GUARDS
    -------------------------
    The challenge proves the password was correct minutes ago, which is the same
    bar the password-only login held before this feature -- so this endpoint
    discloses no more than a successful password login already did. Two checks
    keep it from being abused beyond that:

    * The purpose must be ENROLMENT. A LOGIN challenge is refused, so an attacker
      with only a password (the leaked-credentials case) cannot use the ordinary
      login challenge to bind their OWN authenticator -- which would defeat the
      second factor entirely.
    * The account must NOT already be enrolled. Re-binding here would rotate a
      live secret and discard its recovery codes, silently locking out whoever
      holds the authenticator that is actually bound. An enrolled admin gets a
      LOGIN challenge, not an enrolment one, so this cannot be reached through the
      normal flow -- reaching it means a stale challenge, and refusing is safe.

    Args:
        payload: the enrolment challenge; ``code`` is ignored here.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with an :class:`AdminTotpEnrolOut`.

    Raises:
        Unauthorized: the challenge is invalid, expired, or issued for login.
        Conflict: the account already has a second factor.
    """
    secret, uri, qr = await begin_forced_enrolment(
        session,
        challenge=payload.challenge,
        settings=get_settings(),
    )
    body = AdminTotpEnrolOut(secret=secret, provisioning_uri=uri, qr_png=qr)
    return ok(body.model_dump())


@router.post(
    "/admin/login/enrol",
    response_model=None,
    summary="强制绑定两步验证并登录",
    dependencies=[Depends(_rate_admin_login)],
)
async def admin_enrol_route(
    payload: AdminTotpVerifyIn,
    request: Request,
    response: Response,
    session: DbSession,
) -> dict[str, Any]:
    """Finish FORCED enrolment and sign in, when the deployment requires TOTP.

    This is the escape hatch that keeps ``admin_totp_required`` from being a
    self-inflicted lockout. When that switch is on and an admin has no second
    factor, :func:`admin_login_route` returns a challenge with
    ``enrolment_required=True``; this endpoint consumes it. The admin scans the QR
    from the settings screen, types the code their app now shows, and lands in the
    console -- instead of being stranded outside a console they administer.

    The challenge is purpose-bound: a LOGIN challenge is rejected here and an
    ENROLMENT challenge is rejected at :func:`admin_totp_route`. That separation is
    what stops a password-only attacker from spending a login challenge to bind
    their OWN authenticator, which would defeat the second factor entirely.

    The response carries the plaintext recovery codes exactly once. They are
    stored only as digests, so an admin who dismisses this response has lost them
    and must re-enrol to get a new set.

    Args:
        payload: the enrolment challenge and the code from the app.
        request: the incoming request.
        response: the outgoing response; the refresh cookie is attached to it.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with a :class:`SessionOut` plus the
        ``recovery_codes`` list. The refresh token travels as an HttpOnly cookie;
        the recovery codes are in the body because they have nowhere else to go --
        they exist once, here, and only as digests afterwards.

    Raises:
        TooManyRequests: the caller is currently blocked for repeated failures.
        Unauthorized: the challenge is invalid or the code is wrong.
        Conflict: the account already has a second factor, so this path does not
            apply -- they must use the normal TOTP step.
    """
    ip = request_ip(request)
    cfg = get_settings()

    await check_not_blocked(_ADMIN_LOGIN_BUCKET, f"ip:{ip}")

    try:
        codes, pair = await enrol_and_login(
            session,
            challenge=payload.challenge,
            code=payload.code,
            request_ip=ip,
            device_fingerprint=_fingerprint(request),
            user_agent=request.headers.get("user-agent"),
            settings=cfg,
        )
    except Unauthorized:
        blocked = await record_failure(
            _ADMIN_LOGIN_BUCKET,
            f"ip:{ip}",
            settings=cfg,
            max_failures=cfg.admin_login_max_failures,
            block_minutes=cfg.admin_login_block_minutes,
        )
        if blocked:
            await _audit_admin_brute_force_block(session, ip, "")
        raise

    await clear_failures(_ADMIN_LOGIN_BUCKET, f"ip:{ip}")
    # Session body via the shared projection (sets the cookie, omits the refresh
    # token), with the recovery codes merged on top. Those codes are returned
    # exactly once and exist nowhere else afterwards -- only digests are stored --
    # so they must ride along here even though everything else about the session
    # now travels out-of-band.
    body = _session_response(response, pair, audience=pair.audience, request=request)
    body["recovery_codes"] = codes
    return ok(body)


@router.post("/admin/logout", summary="管理员登出")
async def admin_logout_route(
    request: Request,
    response: Response,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Revoke the current ADMIN session (A4 / E1).

    Separate from ``POST /auth/logout`` rather than a flag on it: that route
    authenticates via ``CurrentUser``, which decodes a **user**-audience token.
    An admin-audience token presented there fails the dependency outright, so
    without this route the console could only sign out client-side — dropping
    its tokens while leaving the server-side session live until expiry. That is
    a real gap, not a cosmetic one: a session row that is still valid is a
    session that can be resumed from a stolen refresh token.

    ``CurrentAdmin`` supplies the resolved session, which is authoritative — it
    is exactly the session this request arrived on, so there is nothing for the
    caller to name and no way to revoke somebody else's.

    Args:
        request: the incoming request, for the audit IP.
        response: the outgoing response; the admin refresh cookie is deleted on it.
        session: request-scoped database session.
        current: the authenticated admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope; ``data.revoked`` reports whether a
        session row was actually revoked.
    """
    revoked = await logout_session(
        session,
        current_session=current.session,
        request_ip=request_ip(request),
    )
    # Delete the ADMIN cookie only. An operator who is also a reader in this
    # browser keeps their reading session -- the two have separate cookies
    # precisely so that one sign-out cannot evict the other.
    #
    # Revoking the row is not sufficient on its own: the browser would still hold
    # a refresh token whose session is dead, so the next load would attempt a
    # refresh, fail, and land back on the login page. That works, but it presents
    # as a broken session rather than a clean sign-out, and the dead token sits in
    # the jar until it expires.
    clear_refresh_cookie(response, audience=TokenAudience.ADMIN.value, request=request)
    return ok({"revoked": revoked})


@router.post("/refresh", response_model=None, summary="刷新令牌")
async def refresh(
    request: Request,
    response: Response,
    session: DbSession,
    payload: RefreshIn | None = None,
    audience: str = Query(default=TokenAudience.USER.value),
) -> dict[str, Any]:
    """Rotate a refresh token into a new session and token pair (A4).

    WHERE THE TOKEN COMES FROM
    --------------------------
    The HttpOnly cookie first, the request body only as a fallback. Both are
    accepted for two reasons: a browser signed in before this change still holds
    its token in localStorage and must not be dropped mid-work by a deploy, and a
    non-browser client has no cookie jar at all. When both are present the COOKIE
    wins, because the body is the channel a script on the page can populate with
    an arbitrary value while the cookie is attached by the browser itself.

    WHY THE CALLER MUST NAME THE AUDIENCE
    -------------------------------------
    One browser can legitimately hold BOTH cookies: an operator who is also a
    reader is signed into the console and the reading site at the same time, and
    the two sessions are deliberately independent. This endpoint serves both, so
    "which session am I refreshing" cannot be inferred -- picking a cookie at
    random would hand the reader client an admin-audience access token, which every
    content route then rejects. The failure would look like a mysterious sign-out
    on the reading site. An unknown audience is therefore rejected rather than
    guessed at, and the value is NOT trusted for anything but selecting the cookie:
    the audience actually issued comes from the session row the service resolves.

    WHAT THE SERVICE STILL CHECKS
    -----------------------------
    Signature, expiry, audience claim, that the backing session row is live, that
    the account is active, and the idle budget. Nothing here relaxes any of it --
    this function only moves the token between the wire and the cookie.

    Args:
        request: the incoming request.
        response: the outgoing response; the rotated cookie is attached to it.
        session: request-scoped database session.
        payload: optional body carrying a refresh token, for migration and for
            clients with no cookie jar.
        audience: ``kb-site-user`` or ``kb-site-admin`` -- selects which cookie to
            read. Defaults to the reader audience so existing readers keep working.

    Returns:
        dict[str, Any]: ``ok`` envelope with a :class:`SessionOut`. The rotated
        refresh token is delivered as a cookie, never in the body.

    Raises:
        Unauthorized: no token was presented on either channel, or the audience is
        not one of the two known values.
    """
    cfg = get_settings()

    if audience not in (cfg.jwt_audience_user, cfg.jwt_audience_admin):
        # Do not fall back to a default here. Guessing would turn a client bug
        # into a silently-refreshed wrong session, which is far harder to diagnose
        # than an outright 401.
        raise Unauthorized("登录状态已失效，请重新登录", code=ErrorCode.TOKEN_INVALID)

    presented = read_refresh_cookie(request, audience=audience, settings=cfg)
    if not presented and payload is not None:
        presented = payload.refresh_token
    if not presented:
        raise Unauthorized("登录状态已失效，请重新登录", code=ErrorCode.TOKEN_INVALID)

    pair = await refresh_session(
        session,
        refresh_token=presented,
        request_ip=request_ip(request),
        device_fingerprint=_fingerprint(request),
        user_agent=request.headers.get("user-agent"),
        settings=cfg,
    )
    # Cookie name comes from the AUDIENCE THE SERVICE RESOLVED, not the one the
    # caller asked for. The service reads it off the session row, so this cannot
    # drift -- and a caller that asked for the wrong audience gets its own session
    # refreshed under the correct cookie name rather than a mismatched pair.
    return ok(_session_response(response, pair, audience=pair.audience, request=request))


@router.post("/logout", summary="登出")
async def logout(
    payload: LogoutIn,
    request: Request,
    response: Response,
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Revoke the current session (A4).

    Requires a valid access token so an anonymous caller cannot revoke
    arbitrary sessions. The session is taken from the authenticated
    ``CurrentUser`` (authoritative -- it is exactly the session this request
    came in on), so a logout with an empty body still revokes correctly. An
    optional refresh token is accepted only to let a client name a *different*
    device session to drop; it can never widen the caller's authority.

    Args:
        payload: optional refresh token.
        request: the incoming request.
        response: the outgoing response; this browser's refresh cookie is deleted
            on it.
        session: request-scoped database session.
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope; ``data.revoked`` reports whether a
        session was actually revoked.
    """
    revoked = await logout_session(
        session,
        current_session=current.session,
        refresh_token=payload.refresh_token,
        request_ip=request_ip(request),
    )
    # Clear THIS browser's cookie, for the audience of the session it just
    # authenticated on. That is the authoritative value -- the route is shared by
    # both audiences in principle, but ``CurrentUser`` only ever resolves a
    # user-audience session, so this deletes the reader cookie and leaves an
    # operator's console cookie in the same browser untouched.
    #
    # The optional refresh_token in the payload may name a DIFFERENT device to
    # revoke server-side; that has nothing to do with which cookie this browser
    # holds, so the two stay independent by design.
    clear_refresh_cookie(response, audience=current.session.audience, request=request)
    return ok({"revoked": revoked})


@router.get("/me", summary="当前用户")
async def me(current: CurrentUser) -> dict[str, Any]:
    """Return the authenticated user's projection.

    Args:
        current: the authenticated principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with a :class:`UserOut`.
    """
    return ok(user_to_out(current.user).model_dump())


@router.post("/me/nickname", summary="设置昵称")
async def update_nickname(
    payload: NicknameIn,
    current: CurrentUser,
    session: DbSession,
) -> dict[str, Any]:
    """Set or clear the account-bound display nickname (v2.1.2).

    首页大字「今天做些什么，{昵称}？」的数据源。昵称绑定在账号行
    （users.username，可空），跨设备跟随；空串清除后前端回退邮箱。
    V2.2.0 起昵称只是展示名，不同账号可共用同一昵称（不做查重）；
    长度上限在 schema（20 字符，引导取短名）。

    Args:
        payload: the raw nickname (trimmed server-side; empty clears).
        current: the authenticated principal.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with the refreshed user projection.
    """
    out = await set_nickname(session, current.user, payload.nickname)
    return ok(out.model_dump())


@router.post(
    "/redeem",
    response_model=None,
    summary="已登录用户兑换激活码",
    dependencies=[Depends(_rate_register)],
)
async def redeem(
    payload: RedeemIn,
    current: CurrentAccount,
    request: Request,
    session: DbSession,
) -> dict[str, Any]:
    """Redeem an activation code for the signed-in account (v1.9).

    到期弹窗「购买激活码」与「已赞助，查询激活码」的闭环出口：试用中
    购买立即升级完整版（剩余天数不补，须知已写明）；到期后激活恢复
    全部功能，保留窗口内的学习数据原样回归（redeem 服务内处理）。

    与注册同样的连续失败防爆破（IP + 账号双键），白名单接口——到期
    账号必须能走到这里，所以本端点不做访问状态拦截。

    Args:
        payload: the activation code as typed/pasted.
        current: the authenticated principal.
        request: the incoming request.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with the refreshed user projection.

    Raises:
        Conflict: the account already holds a licence.
        Unauthorized / NotFound: invalid / used / expired / revoked code.
        TooManyRequests: blocked for repeated failures.
    """
    ip = request_ip(request)
    email = current.user.email
    await check_not_blocked(_ACTIVATION_BUCKET, f"ip:{ip}")
    await check_not_blocked(_ACTIVATION_BUCKET, f"email:{email}")
    try:
        await redeem_activation_code(
            session, raw_code=payload.activation_code, user=current.user, request_ip=ip
        )
    except (Unauthorized, NotFound):
        blocked_ip = await record_failure(_ACTIVATION_BUCKET, f"ip:{ip}")
        blocked_email = await record_failure(_ACTIVATION_BUCKET, f"email:{email}")
        if blocked_ip or blocked_email:
            await _audit_brute_force_block(session, ip, email.rsplit("@", 1)[-1].lower())
        raise
    await clear_failures(_ACTIVATION_BUCKET, f"ip:{ip}")
    await clear_failures(_ACTIVATION_BUCKET, f"email:{email}")
    # v1.9 专用审计动词：已登录用户兑换（试用中购买/到期后激活的闭环）。
    from app.models.enums import AuditAction
    from app.services.audit import write_audit

    await write_audit(
        session,
        action=AuditAction.TRIAL_REDEEM,
        actor_user_id=current.user.id,
        target_type="user",
        target_id=str(current.user.id),
        ip=ip,
    )
    await session.refresh(current.user, ["entitlement"])
    return ok(user_to_out(current.user).model_dump())


@router.get("/admin/me", summary="当前管理员")
async def admin_me(current: CurrentAdmin) -> dict[str, Any]:
    """Return the authenticated admin's projection (E1).

    The console counterpart of ``GET /auth/me``, and it exists for the same
    reason: on boot the admin store holds an access token in localStorage, but a
    stored token may be revoked, expired past the refresh window, or belong to a
    disabled account — none of that is knowable offline. The store confirms the
    session here before rendering the console, and signs out on failure.

    Separate route rather than a flag on ``/me``: ``/me`` authenticates via
    ``CurrentUser`` (user audience), which rejects an admin token outright, so
    the two audiences cannot share one endpoint. ``CurrentAdmin`` additionally
    re-checks ``role == admin`` here, so a user-audience token cannot reach this
    route and an admin token cannot reach ``/me``.

    Args:
        current: the authenticated admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with a :class:`UserOut`.
    """
    return ok(user_to_out(current.user).model_dump())
