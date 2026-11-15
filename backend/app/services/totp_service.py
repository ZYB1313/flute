"""TOTP two-step verification for the admin console.

WHAT THIS ADDS TO THE LOGIN FLOW
--------------------------------
A password stops being sufficient for an enrolled admin. ``admin_login`` now
returns one of three outcomes instead of always returning a session:

1. **Session issued** -- TOTP is off, or this admin never enrolled and enrolment
   is optional.
2. **Challenge issued** -- the password was correct, but a second factor is
   required. The caller gets a short-lived challenge token and must come back to
   ``verify_login_code`` with a code.
3. **Enrolment demanded** -- ``admin_totp_required`` is on and this admin has no
   second factor yet. They get a challenge that can complete ENROLMENT rather
   than login.

Outcome 3 is what keeps ``admin_totp_required`` from being a self-inflicted
lockout. Without it, flipping that switch would strand any admin who had not
enrolled -- including one created afterwards -- with no way back in except a
manual database edit. The challenge path lets them enrol and land in the console
in one motion.

WHY THE SECRET IS ENCRYPTED AND THE RECOVERY CODES ARE HASHED
-------------------------------------------------------------
They are used differently, so they are stored differently.

The TOTP secret must be RECOVERED in plaintext on every verification: the server
computes the code the authenticator app should be showing, and it cannot do that
from a digest. So the column holds Fernet ciphertext under a key derived from
``SECRET_KEY`` with its own HKDF domain (``derive_totp_fernet_key``), separate
from the activation-code key so one leak does not take both.

Recovery codes are only ever COMPARED, never recomputed, so they get the stronger
treatment: SHA-256 digests, same as passwords and refresh tokens.

The honest limit of all this: a database-only leak (stolen dump, escaped backup,
read replica) yields ciphertext for the secret and digests for the codes -- no
working second factors. An attacker holding both the database AND ``SECRET_KEY``
gets the secrets back. Nothing stored server-side prevents that; it is what
protecting ``SECRET_KEY`` is for.

REPLAY PROTECTION
-----------------
``pyotp`` accepts a small window of codes around "now" to tolerate clock drift,
which also means one code works for up to ~90 seconds and could be replayed
within that window. ``totp_last_used_at`` closes it: the accepted time step is
recorded, and any step at or before it is refused. A code seen once is dead.

FAIL CLOSED
-----------
If the stored secret cannot be decrypted -- ``SECRET_KEY`` rotated, column
corrupted -- verification DENIES. An undecryptable secret is never treated as
"no second factor configured", which would silently downgrade an enrolled admin
to password-only. The failure is logged loudly instead, because it means the
operator must re-enrol.
"""

from __future__ import annotations

import base64
import hmac
import io
import logging
import secrets
from datetime import UTC, datetime
from typing import Final

import pyotp
import qrcode
from cryptography.fernet import InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import Conflict, ErrorCode, Unauthorized
from app.core.security import (
    ALPHABET_CODE,
    decrypt_secret,
    derive_totp_fernet_key,
    encrypt_secret,
    hash_recovery_code,
)
from app.models.enums import AuditAction
from app.models.user import User
from app.services.audit import write_audit

__all__ = [
    "begin_enrolment",
    "confirm_enrolment",
    "consume_recovery_code",
    "disable_totp",
    "enrolment_demanded",
    "generate_recovery_codes",
    "needs_second_factor",
    "provisioning_uri",
    "qr_data_uri",
    "totp_status",
    "verify_login_code",
]

logger = logging.getLogger("kbsite.totp")

#: RFC 6238 time step. 30 seconds is what every mainstream authenticator app
#: assumes by default; deviating from it would make provisioning URIs misleading.
_PERIOD_SECONDS: Final[int] = 30

#: How many time steps either side of "now" are accepted, to tolerate clock drift
#: between the server and a phone. 1 means t-1, t and t+1 all validate -- the
#: pyotp default, and the practical minimum: a user who types the code as it
#: rolls over would otherwise be rejected for being a second late.
_VALID_WINDOW: Final[int] = 1

#: Recovery-code shape: 4 groups of 4 characters from the unambiguous alphabet.
#: 16 characters of ~4.8 bits each is ~76 bits of entropy per code -- far more
#: than a 6-digit TOTP, which matters because recovery codes do not expire and
#: the list is printed on paper that could sit in a drawer for years.
_RECOVERY_GROUPS: Final[int] = 4
_RECOVERY_GROUP_LEN: Final[int] = 4


def _now() -> datetime:
    """Timezone-aware current UTC time.

    Returns:
        datetime: now, with tzinfo set.
    """
    return datetime.now(UTC)


def _fernet_key(cfg: Settings) -> bytes:
    """Derive the Fernet key protecting stored TOTP secrets.

    Args:
        cfg: settings, for ``secret_key``.

    Returns:
        bytes: the key. Recomputed per call rather than cached, matching
        :func:`app.services.afdian_service._fernet_key` -- ``get_settings()`` is
        the single source of truth and tests may swap ``SECRET_KEY`` between
        cases. HKDF costs microseconds, which is noise next to the bcrypt the
        login path already pays.
    """
    return derive_totp_fernet_key(cfg.secret_key)


# ---------------------------------------------------------------------
# provisioning
# ---------------------------------------------------------------------
def provisioning_uri(secret: str, *, account: str, issuer: str) -> str:
    """Build the ``otpauth://`` URI an authenticator app scans.

    Args:
        secret: the base32 TOTP secret.
        account: the admin's email, shown as the account label.
        issuer: the entry name shown above it.

    Returns:
        str: a URI of the form
        ``otpauth://totp/ISSUER:ACCOUNT?secret=...&issuer=...``.

    Notes:
        The issuer is embedded in BOTH the path label and the ``issuer``
        parameter. That duplication is the spec's, not ours: some apps read one,
        some read the other, and omitting either yields an entry with a missing
        or duplicated label.
    """
    return pyotp.TOTP(secret).provisioning_uri(name=account, issuer_name=issuer)


def qr_data_uri(payload: str) -> str:
    """Render a payload as a PNG data URI, so the console needs no image host.

    Serving the enrolment QR as an inline data URI rather than a URL matters
    here: the payload contains the TOTP secret, and routing it through an image
    endpoint would put that secret in access logs, proxy caches and browser
    history. Inline, it never becomes a request.

    Args:
        payload: the text to encode, normally a provisioning URI.

    Returns:
        str: ``data:image/png;base64,...``.
    """
    qr = qrcode.QRCode(
        box_size=6,
        border=2,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def generate_recovery_codes(count: int) -> list[str]:
    """Mint one-shot recovery codes, grouped for readability.

    Args:
        count: how many to generate.

    Returns:
        list[str]: plaintext codes like ``ABCD-EFGH-JKMN-PQRT``. These are
        returned exactly once, at enrolment; only their digests are persisted.
    """
    codes: list[str] = []
    for _ in range(max(1, count)):
        groups = [
            "".join(secrets.choice(ALPHABET_CODE) for _ in range(_RECOVERY_GROUP_LEN))
            for _ in range(_RECOVERY_GROUPS)
        ]
        codes.append("-".join(groups))
    return codes


async def begin_enrolment(
    session: AsyncSession,
    *,
    user: User,
    settings: Settings | None = None,
) -> tuple[str, str, str]:
    """Start enrolment: store a pending secret and return the provisioning data.

    Writes ``totp_secret_enc`` but leaves ``totp_enabled`` false. The second
    factor is not live until :func:`confirm_enrolment` proves the admin can
    actually read a code from it -- otherwise a typo in the authenticator app, or
    a scan that silently failed, would lock them out of an account the server
    believes is protected.

    Calling this again overwrites any pending secret, which is the right
    behaviour for "I lost the first QR code".

    Args:
        session: database session.
        user: the admin enrolling.
        settings: configuration override.

    Returns:
        tuple[str, str, str]: ``(secret, provisioning_uri, qr_data_uri)``. The
        secret is returned in the clear because it must be shown once for manual
        entry; it is never returned again afterwards.
    """
    cfg = settings or get_settings()
    secret = pyotp.random_base32()
    user.totp_secret_enc = encrypt_secret(secret, _fernet_key(cfg))
    await session.flush()

    uri = provisioning_uri(secret, account=user.email, issuer=cfg.admin_totp_issuer)
    return (secret, uri, qr_data_uri(uri))


async def confirm_enrolment(
    session: AsyncSession,
    *,
    user: User,
    code: str,
    request_ip: str | None,
    settings: Settings | None = None,
) -> list[str]:
    """Activate a pending secret once a real code proves it works.

    Args:
        session: database session.
        user: the admin confirming.
        code: a 6-digit code from their authenticator app.
        request_ip: client address for the audit trail.
        settings: configuration override.

    Returns:
        list[str]: the plaintext recovery codes. Shown once and never
        retrievable again -- the database keeps only digests.

    Raises:
        Conflict: no enrolment was started, so there is no pending secret.
        Unauthorized: the submitted code does not match.
    """
    cfg = settings or get_settings()
    secret = _load_secret(user, cfg)
    if secret is None:
        raise Conflict(
            "请先获取绑定二维码",
            code=ErrorCode.BAD_REQUEST,
        )

    # Deliberately NOT replay-guarded here. confirm_enrolment runs before
    # totp_last_used_at means anything, and refusing the very first code because
    # the clock stepped during the exchange would strand the admin mid-enrolment
    # with no clearer error than "wrong code".
    if not _code_matches(secret, code, _now()):
        raise Unauthorized("验证码不正确", code=ErrorCode.UNAUTHENTICATED)

    now = _now()
    codes = generate_recovery_codes(cfg.admin_totp_recovery_codes)
    user.totp_enabled = True
    user.totp_enabled_at = now
    # Reassign a NEW list rather than mutating in place: SQLAlchemy compares
    # JSON columns by identity, so an in-place append would not be flagged as a
    # change and the codes would silently never persist.
    user.totp_recovery_hashes = [hash_recovery_code(c) for c in codes]
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.ADMIN_TOTP_ENABLED,
        actor_user_id=user.id,
        target_type="user",
        target_id=str(user.id),
        ip=request_ip,
        # Counts only. Never the codes themselves, and never the secret.
        detail={"recovery_codes_issued": len(codes)},
    )
    return codes


async def disable_totp(
    session: AsyncSession,
    *,
    user: User,
    request_ip: str | None,
) -> bool:
    """Remove the second factor from an admin account.

    Clears every TOTP field, including the recovery-code digests, so a disabled
    account holds no residual second-factor material.

    Args:
        session: database session.
        user: the admin being downgraded.
        request_ip: client address for the audit trail.

    Returns:
        bool: True when something was actually cleared, False when the account
        had no second factor to begin with. Idempotent, so a double-click cannot
        produce a confusing error.
    """
    had_factor = bool(user.totp_enabled or user.totp_secret_enc)
    user.totp_enabled = False
    user.totp_secret_enc = None
    user.totp_recovery_hashes = None
    user.totp_last_used_at = None
    user.totp_enabled_at = None
    await session.flush()

    if had_factor:
        await write_audit(
            session,
            action=AuditAction.ADMIN_TOTP_DISABLED,
            actor_user_id=user.id,
            target_type="user",
            target_id=str(user.id),
            ip=request_ip,
        )
    return had_factor


def totp_status(user: User, *, settings: Settings | None = None) -> dict[str, bool]:
    """Project an admin's second-factor state for the console UI.

    Args:
        user: the admin.
        settings: configuration override.

    Returns:
        dict[str, bool]: ``enabled`` (this admin has a live second factor),
        ``required`` (the deployment demands one), ``feature_enabled`` (the
        master switch), ``pending`` (enrolment started but unconfirmed).
    """
    cfg = settings or get_settings()
    return {
        "enabled": bool(user.totp_enabled),
        "required": bool(cfg.admin_totp_enabled and cfg.admin_totp_required),
        "feature_enabled": bool(cfg.admin_totp_enabled),
        "pending": bool(user.totp_secret_enc) and not bool(user.totp_enabled),
    }


# ---------------------------------------------------------------------
# login-time policy and verification
# ---------------------------------------------------------------------
def needs_second_factor(user: User, *, settings: Settings | None = None) -> bool:
    """Whether a password-only login must be held back for a TOTP code.

    Args:
        user: the admin whose password just verified.
        settings: configuration override.

    Returns:
        bool: True when the caller must supply a second factor.

    Notes:
        The master switch short-circuits everything. When
        ``admin_totp_enabled`` is false, even an enrolled admin signs in with a
        password alone -- that is the documented escape hatch for "every admin
        lost their phone at once", and it would be useless if enrolled accounts
        still demanded a code.

        Requiring BOTH ``totp_enabled`` and a stored secret guards against a
        half-written row: an enrolment that set the flag but failed before
        persisting the secret would otherwise lock the admin out permanently,
        with no code that could ever validate.
    """
    cfg = settings or get_settings()
    if not cfg.admin_totp_enabled:
        return False
    return bool(user.totp_enabled and user.totp_secret_enc)


def enrolment_demanded(user: User, *, settings: Settings | None = None) -> bool:
    """Whether this admin must enrol before they can reach the console.

    Args:
        user: the admin whose password just verified.
        settings: configuration override.

    Returns:
        bool: True when ``admin_totp_required`` is on and no second factor
        exists yet.
    """
    cfg = settings or get_settings()
    if not (cfg.admin_totp_enabled and cfg.admin_totp_required):
        return False
    return not bool(user.totp_enabled and user.totp_secret_enc)


def _load_secret(user: User, cfg: Settings) -> str | None:
    """Decrypt the stored TOTP secret, or None when unusable.

    Args:
        user: the admin.
        cfg: settings, for ``secret_key``.

    Returns:
        str | None: the base32 secret, or None when absent or undecryptable.

    Notes:
        An ``InvalidToken`` means the ciphertext was written under a different
        ``SECRET_KEY`` -- rotation without re-encryption, or a corrupted column.
        This is logged at ERROR because the consequence is severe: the admin
        cannot produce a code that will ever validate, and only re-enrolment (or
        a database edit) recovers the account. It returns None rather than
        raising so the caller can apply its fail-closed policy.
    """
    if not user.totp_secret_enc:
        return None
    try:
        return decrypt_secret(user.totp_secret_enc, _fernet_key(cfg))
    except InvalidToken:
        logger.error(
            "TOTP secret undecryptable for user %s -- SECRET_KEY rotated without "
            "re-encryption? Re-enrolment required.",
            user.id,
        )
        return None


def _code_matches(secret: str, code: str, now: datetime) -> int | None:
    """Find which time step, if any, a code belongs to.

    Args:
        secret: the base32 TOTP secret.
        code: the 6 digits submitted.
        now: the reference instant.

    Returns:
        int | None: the matched step index (``timecode``), or None when the code
        matches no step in the accepted window.

    Notes:
        Implemented as an explicit loop over offsets rather than
        ``pyotp.TOTP.verify(..., valid_window=1)`` because verification here must
        also identify WHICH step matched -- that index is what the replay guard
        records. ``verify`` returns only a bool, so using it would force a second
        pass to rediscover the offset.

        Comparison is ``hmac.compare_digest``, not ``==``. A code is 6 digits, so
        a naive comparison that returns on the first differing character leaks
        its prefix through timing. The window is small and the payload is tiny,
        which makes this hard to exploit -- but the fix costs nothing, and
        "hard to exploit" is not the bar for a credential check.
    """
    candidate = code.strip()
    if not candidate.isdigit():
        return None
    totp = pyotp.TOTP(secret, interval=_PERIOD_SECONDS)
    base_step = totp.timecode(now)
    for offset in range(-_VALID_WINDOW, _VALID_WINDOW + 1):
        step = base_step + offset
        # pyotp's TOTP.at takes an INSTANT, not a step offset (the ``counter``
        # argument belongs to HOTP). Converting the step back to its start time
        # is exact rather than approximate: timecode(start_of_step) == step, so
        # this selects precisely the step under test.
        expected = str(totp.at(_step_start(step)))
        if hmac.compare_digest(expected, candidate):
            return step
    return None


async def verify_login_code(
    session: AsyncSession,
    *,
    user: User,
    code: str,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Verify the second factor for an admin login: TOTP code or recovery code.

    Args:
        session: database session.
        user: the admin completing login.
        code: what they typed -- either 6 digits or a recovery code. The two are
            distinguished by shape, not by a flag, so one input box serves both
            and an admin with a dead phone is not stuck looking for a different
            form.
        settings: configuration override.
        now: reference instant, injectable so the drift-window and replay
            boundaries can be asserted deterministically. Defaults to the
            current time.

    Returns:
        tuple[bool, str]: ``(accepted, method)`` where method is ``"totp"``,
        ``"recovery"`` or ``""`` when rejected. The method goes to the audit
        trail only, never to the caller -- telling an attacker "that was a valid
        recovery code but it was already used" would be a free oracle.

    Notes:
        FAILS CLOSED. An admin with no decryptable secret is rejected rather than
        waved through; see :func:`_load_secret`.
    """
    cfg = settings or get_settings()
    instant = now or _now()

    secret = _load_secret(user, cfg)
    if secret is not None:
        step = _code_matches(secret, code, instant)
        if step is not None:
            if not _step_is_replay(user, step):
                user.totp_last_used_at = _step_start(step)
                await session.flush()
                return (True, "totp")

    if await consume_recovery_code(session, user=user, code=code):
        return (True, "recovery")

    return (False, "")


def _step_start(step: int) -> datetime:
    """Convert a TOTP step index back to the instant it began.

    Args:
        step: the step index from :func:`_code_matches`.

    Returns:
        datetime: timezone-aware start of that step.
    """
    return datetime.fromtimestamp(step * _PERIOD_SECONDS, UTC)


def _step_is_replay(user: User, step: int) -> bool:
    """Whether a step has already been accepted for this admin.

    Args:
        user: the admin.
        step: the step index the submitted code matched.

    Returns:
        bool: True when this step was used before and must be refused.

    Notes:
        The comparison is ``<=``, not ``<``. Equal means the very same 30-second
        window is being presented twice -- the replay this guard exists for. A
        strictly-earlier step is also refused: with a ``valid_window`` of 1 a
        code from t-1 still validates, so an attacker who captured the t-1 code
        during the t window would otherwise have a second chance.

        A NULL ``totp_last_used_at`` means no code has ever been accepted, so
        nothing can be a replay. Naive timestamps (only possible on a column
        written before it was timezone-aware) get UTC attached rather than raising
        -- a TypeError here would turn a replay check into a 500.
    """
    last = user.totp_last_used_at
    if last is None:
        return False
    if last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    return _step_start(step) <= last


async def consume_recovery_code(
    session: AsyncSession,
    *,
    user: User,
    code: str,
) -> bool:
    """Spend one recovery code, if it is still unused.

    Args:
        session: database session.
        user: the admin.
        code: the code as typed; formatting is normalised away.

    Returns:
        bool: True when a code matched and was removed from the pool.

    Notes:
        Single-use by removal, and the removal is the security property: an
        attacker who learns a code gets exactly one login from it, after which
        the legitimate admin can see the pool shrinking.

        The list is REBUILT rather than mutated in place. SQLAlchemy tracks JSON
        columns by identity, so ``list.remove()`` would leave the change
        undetected and the code would remain valid forever -- a silent,
        permanent hole. Reassigning a fresh list cannot miss.

        Digests are compared with ``compare_digest`` over the whole list instead
        of short-circuiting on the first match, so a wrong code takes the same
        time regardless of how early it differs. The list is at most ~8 entries,
        so the cost is negligible.
    """
    stored = user.totp_recovery_hashes
    if not stored:
        return False

    digest = hash_recovery_code(code)
    matched = False
    remaining: list[str] = []
    for entry in stored:
        candidate = str(entry)
        if hmac.compare_digest(candidate, digest):
            matched = True
        else:
            remaining.append(candidate)

    if not matched:
        return False

    user.totp_recovery_hashes = remaining
    await session.flush()

    # Logged for the operator, not the caller: a shrinking recovery pool is worth
    # noticing, and "recovery code used" on an account nobody expected is the
    # signal that a second factor was bypassed.
    logger.warning(
        "TOTP recovery code consumed for user %s; %d remaining",
        user.id,
        len(remaining),
    )
    return True
