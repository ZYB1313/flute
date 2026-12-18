"""Auth request/response schemas (A1-A4).

Every field that arrives from the network is validated here, so the
service layer can trust its inputs and never re-checks them. Two rules
shape these models:

* ``EmailStr`` (backed by ``email-validator``) rejects malformed addresses
  before any database work, and the service lower-cases them so
  ``Foo@x.com`` and ``foo@x.com`` are one account.
* Verification codes are constrained to exactly the configured digit count
  and activation codes to a sane length, so a 10 KB body cannot be used as
  a brute-force oracle.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

__all__ = [
    "AdminLoginIn",
    "AdminTotpConfirmIn",
    "AdminTotpDisableIn",
    "AdminTotpEnrolOut",
    "AdminTotpStatusOut",
    "AdminTotpVerifyIn",
    "CodePurpose",
    "LoginIn",
    "LogoutIn",
    "NicknameIn",
    "RedeemIn",
    "RefreshIn",
    "RegisterIn",
    "SendCodeIn",
    "SendCodeOut",
    "TokenPair",
    "TotpChallengeOut",
    "UserOut",
]

#: Flows a verification code may be issued for. Kept as separate purposes so a
#: code requested for one cannot complete another.
#:
#: ``purchase`` is its own purpose rather than reusing ``register`` because the
#: buyer may never register: paying binds a licence to the address and they then
#: sign in. Gating order creation on a code sent to that address is what stops
#: an attacker from draining the activation-code pool with orders addressed to
#: emails they do not control -- the per-IP rate limit alone cannot, since IPs
#: are cheap to rotate.
CodePurpose = Literal["login", "register", "purchase", "trial"]


class _Base(BaseModel):
    """Project-wide Pydantic behaviour for auth models."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class SendCodeIn(_Base):
    """Request a verification code (A1).

    Attributes:
        email: recipient address.
        purpose: ``login``, ``register`` or ``purchase``. Separate purposes keep
            a code requested for one flow from completing the other.
        captcha_verify_param: the ``captchaVerifyParam`` produced by Aliyun
            Captcha 2.0's client script, forwarded verbatim to the server-side
            check. Optional at the schema level because the feature is off by
            default; when it is ON, the service layer rejects an empty value
            rather than skipping the check.
    """

    email: EmailStr = Field(max_length=320)
    purpose: CodePurpose = "login"
    captcha_verify_param: str = Field(default="", max_length=8192)


class SendCodeOut(_Base):
    """Result of requesting a code.

    Attributes:
        sent: whether a code was dispatched (always True on success).
        resend_after: seconds until another code may be requested (A1's
            60-second throttle), echoed so the client can start a countdown.
        dev_code: the code itself, populated ONLY in dev mail mode so a
            local run needs no inbox. Always None in production.
    """

    sent: bool = True
    resend_after: int = 60
    dev_code: str | None = None


class RegisterIn(_Base):
    """Complete registration: code + activation code (A2).

    Attributes:
        email: the address the code was sent to.
        code: the numeric verification code.
        activation_code: the offline-issued code, consumed on success.
    """

    email: EmailStr = Field(max_length=320)
    code: str = Field(min_length=4, max_length=10, pattern=r"^\d+$")
    #: v1.9：mode="trial" 时免激活码（走试用注册路径），此时本字段可空。
    #: 默认 "activation" 保持旧客户端行为零变化（仍强制填码）。
    activation_code: str = Field(default="", max_length=64)
    #: Optional referral code (v1.5). Blank/unknown is ignored, never an error,
    #: so a typo cannot block a paying signup.
    invite_code: str = Field(default="", max_length=16)
    #: 注册模式：activation（激活码注册，默认）| trial（7 天免费试用）。
    mode: Literal["activation", "trial"] = "activation"


class LoginIn(_Base):
    """Passwordless login with a verification code (A1).

    Attributes:
        email: registered address.
        code: the numeric verification code.
    """

    email: EmailStr = Field(max_length=320)
    code: str = Field(min_length=4, max_length=10, pattern=r"^\d+$")


class RedeemIn(_Base):
    """已登录用户用激活码直接兑换开通（v1.9 到期弹窗/查询浮窗闭环）。

    Attributes:
        activation_code: the code as typed/pasted by the signed-in user.
    """

    activation_code: str = Field(min_length=4, max_length=64)


class AdminLoginIn(_Base):
    """Admin console login with a password (A4 / E1).

    Attributes:
        email: admin address.
        password: the admin password.
    """

    email: EmailStr = Field(max_length=320)
    password: str = Field(min_length=1, max_length=200)


#: A second-factor code, either form. The two shapes are distinguished by
#: content, not by a flag, so one input box serves both -- an admin whose phone
#: is dead types a recovery code into the same field.
#:
#: The recovery branch deliberately accepts the 16 alphanumerics WITHOUT
#: hyphens, and with stray spaces, because :func:`hash_recovery_code` normalises
#: away every separator before digesting. If this pattern were stricter than that
#: normalisation, the service's tolerance would be dead code: an admin who typed
#: ``ABCDEFGHJKMNPQRT`` from a printed sheet would be rejected at the door with a
#: 422 for a code the server would have accepted.
#:
#: Constrained rather than a free string for the reason every code field in this
#: module is: an unbounded body turns the endpoint into a brute-force oracle that
#: also burns server time on oversized input. The length ceiling is what provides
#: that, not the character set.
_TOTP_CODE_PATTERN = r"^(\d{6}|[A-Za-z0-9][A-Za-z0-9 \-]{6,30}[A-Za-z0-9])$"


class TotpChallengeOut(_Base):
    """Returned instead of tokens when a second factor is required.

    Attributes:
        status: always ``totp_required``, so the console can branch on it rather
            than inferring from the absence of an access token.
        challenge: short-lived proof that the password was correct. Grants no
            session on its own -- completing login still needs a code.
        expires_in: seconds the challenge stays valid.
        enrolment_required: True when the deployment demands a second factor and
            this admin has none yet. The console must show the enrolment flow
            (QR code + confirmation) instead of the code box; the challenge
            completes ENROLMENT, not login.
    """

    status: Literal["totp_required"] = "totp_required"
    challenge: str = Field(min_length=16, max_length=512)
    expires_in: int = Field(ge=1, le=3600)
    enrolment_required: bool = False


class AdminTotpVerifyIn(_Base):
    """Complete an admin login by supplying the second factor.

    Attributes:
        challenge: the token from the login response.
        code: a 6-digit TOTP code or a recovery code.
    """

    challenge: str = Field(min_length=16, max_length=512)
    code: str = Field(min_length=6, max_length=24, pattern=_TOTP_CODE_PATTERN)


class AdminTotpConfirmIn(_Base):
    """Finish enrolment by proving a real code can be read from the app.

    Attributes:
        code: a 6-digit code from the authenticator.
    """

    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class AdminTotpDisableIn(_Base):
    """Turn the second factor off, which requires re-authenticating.

    Attributes:
        password: the admin password, demanded again even though the caller is
            already authenticated. Disabling 2FA is a security downgrade, and an
            unattended console tab must not be enough to perform one -- a stolen
            session cookie or a walked-away browser should not silently strip the
            second factor from the account.
    """

    password: str = Field(min_length=1, max_length=200)


class AdminTotpEnrolOut(_Base):
    """Provisioning data for the enrolment screen.

    Attributes:
        secret: the base32 secret, for manual entry when scanning is impossible.
            Returned ONCE, here and nowhere else -- it is stored encrypted and
            can never be read back.
        provisioning_uri: the ``otpauth://`` payload, so the console can render
            the QR itself or hand it to a renderer.
        qr_png: the same payload as an inline PNG data URI. Served inline rather
            than as an image URL on purpose: the payload contains the secret, and
            a URL would put it in access logs, proxy caches and browser history.
    """

    secret: str = Field(min_length=16, max_length=64)
    provisioning_uri: str = Field(min_length=16, max_length=1024)
    qr_png: str = Field(min_length=64)


class AdminTotpStatusOut(_Base):
    """An admin's second-factor state, for rendering the settings screen.

    Attributes:
        enabled: this admin has a live second factor.
        required: the deployment demands one, so it cannot be turned off without
            an operator changing configuration.
        feature_enabled: the master switch is on.
        pending: enrolment was started but never confirmed, so a QR code was
            generated and the admin has not yet proved they can read it.
        recovery_codes_left: how many one-shot codes remain. Never the codes
            themselves -- they exist only as digests and cannot be recovered.
    """

    enabled: bool = False
    required: bool = False
    feature_enabled: bool = True
    pending: bool = False
    recovery_codes_left: int = Field(default=0, ge=0)


class RefreshIn(_Base):
    """Exchange a refresh token for a new access token (A4).

    Attributes:
        refresh_token: OPTIONAL. The preferred channel is now the HttpOnly cookie
            set at login, which script running in the page cannot read. This field
            is kept for two reasons:

            * **Migration.** A browser signed in before the cookie change still
              holds its token in localStorage. Honouring the body means that
              session survives the deploy instead of being signed out mid-work;
              the response sets the cookie, so the client moves over on its next
              refresh and the field stops being used.
            * **Non-browser clients.** A script or mobile client has no cookie jar
              and needs some way to present the token.

            When both are supplied the COOKIE wins. That ordering is what stops a
            page from being talked into refreshing a different session than the one
            its browser cookie belongs to.
    """

    refresh_token: str | None = Field(default=None, min_length=16, max_length=4096)


class LogoutIn(_Base):
    """Revoke the current session (A4).

    Attributes:
        refresh_token: the session to revoke. When omitted, the session is
            resolved from the access token's ``sid`` claim instead.
    """

    refresh_token: str | None = Field(default=None, max_length=4096)


class UserOut(_Base):
    """Public user projection -- never carries a secret or a token.

    Attributes:
        id: user id.
        email: canonical (lower-cased) address.
        role: ``user`` or ``admin``.
        license_status: effective entitlement state, driving the A6 gate.
        license_expire_at: expiry timestamp, or None for unlimited.
        nickname: display name bound to the account (v2.1.2), or None when
            unset -- the client then falls back to the email address.
    """

    id: str
    email: EmailStr
    role: str
    license_status: str
    license_expire_at: str | None = None
    nickname: str | None = None


class NicknameIn(_Base):
    """Set or clear the account-bound display nickname (v2.1.2).

    The nickname lives on ``users.username`` (nullable, NOT unique since
    V2.2.0 -- different accounts may share one display name). An empty
    string clears it so the client falls back to the email address. The cap
    is deliberately short: the nickname is rendered inside the home hero
    headline, where a long string would break the layout. Trimming lives in
    the service layer.

    Attributes:
        nickname: raw nickname; trimmed server-side. Empty/whitespace clears.
    """

    nickname: str = Field(max_length=20)


class SessionOut(_Base):
    """What a login or refresh returns to the browser (hybrid cookie session).

    A :class:`TokenPair` minus the refresh token. The refresh token still exists
    and is still validated and rotated -- it simply travels as an HttpOnly cookie
    on the response rather than as a field the page can read.

    WHY A SEPARATE MODEL RATHER THAN MAKING ``refresh_token`` OPTIONAL
    ------------------------------------------------------------------
    An optional field on :class:`TokenPair` would keep compiling everywhere while
    silently becoming None in some responses, and any client that still expected a
    string would fail at runtime with no type error to point at it. A distinct
    model makes "this response carries no refresh token" a fact the type checker
    enforces at every call site.

    The service layer still returns a full :class:`TokenPair` because it needs the
    raw token to set the cookie; only the ROUTE decides what reaches the body.

    Attributes:
        access_token: short-lived JWT, held in memory by the client only.
        token_type: always ``bearer``.
        expires_in: access-token lifetime in seconds. The client uses it to
            schedule a refresh BEFORE expiry, so a reload mid-session does not
            cost a failed request.
        user: the authenticated user projection.
    """

    access_token: str
    # OAuth 2.0 Bearer token type indicator (RFC 6750). S105 flags the name
    # `token_type` as a possible secret assignment, but "bearer" is the fixed
    # protocol constant every HTTP client expects here, not a credential -- the
    # same suppression :class:`TokenPair` carries, for the same reason.
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserOut


class TokenPair(_Base):
    """The tokens returned by any successful authentication (A4).

    This is the SERVICE layer's result object. Routes project it into a
    :class:`SessionOut` for the browser, so ``refresh_token`` never reaches a
    response body -- it is written to an HttpOnly cookie instead (see
    ``app.core.session_cookies``). The pair still carries it because the route
    needs the cleartext token in order to set that cookie.

    Attributes:
        access_token: short-lived JWT for API calls.
        refresh_token: long-lived token to mint new access tokens. Carried here
            for the route to cookie-ify; deliberately absent from SessionOut.
        token_type: always ``bearer``.
        expires_in: access-token lifetime in seconds, for client scheduling.
        user: the authenticated user projection.
        audience: which session this is -- ``kb-site-admin`` or ``kb-site-user``.
            Present because ``/auth/refresh`` serves BOTH audiences and must know
            which cookie name to write, and the audience cannot be inferred from
            ``user.role``: an administrator may also hold a reader-audience
            session in the same browser, and the two are deliberately independent.
            The value comes from the session row the service already resolved.
    """

    access_token: str
    refresh_token: str
    # OAuth 2.0 Bearer token type indicator (RFC 6750). S105 flags the name
    # `token_type` as a possible secret assignment, but "bearer" is the fixed
    # protocol constant every HTTP client expects here, not a credential.
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserOut
    # Required, not defaulted. An empty audience would make /auth/refresh pick the
    # wrong cookie name and the session would silently fail to renew -- a
    # "logged out for no reason" bug with nothing in the logs to point at it.
    audience: str
