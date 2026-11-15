"""Admin self-service two-step verification endpoints.

Four operations, all scoped to the CALLING admin -- there is deliberately no
endpoint here for managing somebody else's second factor:

* **GET /admin/security/totp** -- current state, for rendering the settings pane.
* **POST /admin/security/totp/setup** -- mint a pending secret and return the QR.
* **POST /admin/security/totp/confirm** -- activate it once a real code proves the
  admin can read their authenticator.
* **POST /admin/security/totp/disable** -- turn it off, which re-demands the
  password.

WHY DISABLE RE-AUTHENTICATES WITH THE PASSWORD
---------------------------------------------
``CurrentAdmin`` already proves the caller holds a valid session, so the password
check on ``/disable`` is redundant in the happy path and that is exactly why it is
there. Disabling the second factor is a security downgrade, and the threat model
is not a remote attacker forging a request -- it is an UNATTENDED CONSOLE. A
browser left open on an admin's desk, or a session cookie lifted from a machine
that also has the cookie jar, is enough to reach every other admin endpoint. If
turning 2FA off needed nothing more than that, stealing a session would be a
one-step path to permanently removing the account's second factor. Requiring the
password means a session thief gets a session, not a downgrade.

The same reasoning is why there is no "disable another admin's TOTP" endpoint. An
operator locked out of their own account is a real scenario, but the fix is a
database edit or the ``scripts/`` CLI -- not an API surface that lets any admin
strip the second factor from any other. Keeping that capability off the network
means it cannot be reached by a stolen session at all.

WHY SETUP IS NOT CHALLENGE-AUTHENTICATED HERE
---------------------------------------------
The forced-enrolment path (an admin with no second factor on a
``admin_totp_required`` deployment) is handled by
``POST /auth/admin/login/enrol``, which consumes an ENROLMENT challenge from the
login flow. These endpoints are the VOLUNTARY path, reached from inside the
console with a live session. Two different entry points for two different
authorisation facts: a session, versus a password verified minutes ago.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession, request_ip
from app.core.errors import ErrorCode, Unauthorized
from app.core.security import verify_password
from app.models.enums import AuditAction
from app.schemas.auth import (
    AdminTotpConfirmIn,
    AdminTotpDisableIn,
    AdminTotpEnrolOut,
    AdminTotpStatusOut,
)
from app.schemas.common import ok
from app.services.audit import write_audit_durable
from app.services.totp_service import (
    begin_enrolment,
    confirm_enrolment,
    disable_totp,
    totp_status,
)

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.admin.security")

router = APIRouter(prefix="/security", tags=["admin-security"])

#: Returned when the password re-check on ``/disable`` fails. Says nothing about
#: which admin or why -- the caller is already authenticated, so the only
#: informative content would be "your password is wrong", which they can infer
#: from the status code.
#:
#: Named without the word "password" on purpose. This is a user-facing message,
#: not a credential, and bandit's S105 flags any assignment to a name containing
#: that word. Rather than suppress the finding inline -- which a future reader
#: would have to re-verify -- the name simply describes what it is: the reply for
#: a rejected re-authentication.
_REAUTH_REJECTED = "密码不正确"


@router.get("/totp", summary="两步验证状态")
async def get_totp_status(
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Return the calling admin's second-factor state.

    Args:
        current: the authenticated admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with an :class:`AdminTotpStatusOut`.
        ``recovery_codes_left`` is a COUNT, never the codes -- they are stored as
        digests and cannot be recovered, so there is nothing to return even in
        principle.
    """
    status = totp_status(current.user)
    remaining = current.user.totp_recovery_hashes or []
    body = AdminTotpStatusOut(
        enabled=status["enabled"],
        required=status["required"],
        feature_enabled=status["feature_enabled"],
        pending=status["pending"],
        recovery_codes_left=len(remaining),
    )
    return ok(body.model_dump())


@router.post("/totp/setup", response_model=None, summary="获取两步验证绑定二维码")
async def begin_totp_setup(
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Mint a pending secret and return the provisioning data.

    Leaves ``totp_enabled`` false: the second factor is not live until
    :func:`confirm_totp_setup` proves the admin can actually read a code from it.
    Calling this again replaces any pending secret, which is the right behaviour
    for "I lost the first QR code".

    The secret is returned ONCE, here. It is persisted encrypted under a key
    derived from ``SECRET_KEY``, and no endpoint ever returns it again -- an admin
    who navigates away without scanning must start over.

    Args:
        session: request-scoped database session.
        current: the authenticated admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope with an :class:`AdminTotpEnrolOut`.
    """
    secret, uri, qr = await begin_enrolment(session, user=current.user)
    body = AdminTotpEnrolOut(secret=secret, provisioning_uri=uri, qr_png=qr)
    return ok(body.model_dump())


@router.post(
    "/totp/confirm",
    response_model=None,
    summary="确认绑定两步验证",
)
async def confirm_totp_setup(
    payload: AdminTotpConfirmIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Activate the pending second factor and return the recovery codes.

    Requires a code that actually validates, so a scan that silently failed -- or
    a typo in the manual-entry secret -- cannot leave the account protected by a
    secret nobody holds.

    Args:
        payload: the 6-digit code from the authenticator app.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: the authenticated admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope whose ``recovery_codes`` are the
        plaintext one-shot codes. Shown exactly once: only SHA-256 digests are
        persisted, so an admin who dismisses this response has lost them and must
        re-enrol to get a new set.

    Raises:
        Conflict: no enrolment was started, so there is no pending secret.
        Unauthorized: the code does not match.
    """
    codes = await confirm_enrolment(
        session,
        user=current.user,
        code=payload.code,
        request_ip=request_ip(request),
    )
    return ok({"recovery_codes": codes})


@router.post("/totp/disable", summary="停用两步验证")
async def disable_totp_route(
    payload: AdminTotpDisableIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Turn off the calling admin's second factor, after re-checking the password.

    See the module docstring for why the password is demanded again despite an
    authenticated session. The short version: an unattended console tab, or a
    stolen session cookie, must not be enough to permanently strip a second
    factor from an account.

    A wrong password is audited DURABLY. The request raises, the session rolls
    back, and an audit row written on it would vanish -- but a failed attempt to
    downgrade an account's security is precisely the event an operator needs to
    see afterwards, especially one that repeats.

    Args:
        payload: the admin password, re-supplied.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: the authenticated admin principal.

    Returns:
        dict[str, Any]: ``ok`` envelope; ``data.disabled`` reports whether a
        second factor was actually removed (false when there was none, so a
        double-click is not an error).

    Raises:
        Unauthorized: the password does not match, or the account has no password
        at all.
    """
    ip = request_ip(request)
    stored = current.user.password_hash

    # ``verify_password`` returns False on an empty hash rather than raising, so
    # the two conditions collapse into one rejection: an account with no password
    # cannot satisfy a password re-check, and must not be able to use that to
    # skip it.
    if not stored or not verify_password(payload.password, stored):
        await write_audit_durable(
            session,
            action=AuditAction.ADMIN_TOTP_DISABLED,
            actor_user_id=current.user.id,
            target_type="user",
            target_id=str(current.user.id),
            ip=ip,
            # "attempted" and not "failed": the row records that somebody tried to
            # downgrade this account and could not prove they own it. Never the
            # submitted password, and never a hint at how close it was.
            detail={"outcome": "password_recheck_failed"},
        )
        raise Unauthorized(_REAUTH_REJECTED, code=ErrorCode.UNAUTHENTICATED)

    disabled = await disable_totp(session, user=current.user, request_ip=ip)
    return ok({"disabled": disabled})
