"""Cryptographic primitives: hashing, JWT, codes, signed URLs.

Everything security-sensitive lives here so the rest of the codebase
never re-implements a hash or a signature. All functions are pure and
unit-testable; none of them touch the database or the network.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import math
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal, cast
from uuid import uuid4

import bcrypt
from jose import JWTError, jwt

from app.core.config import Settings, get_settings

__all__ = [
    "ALPHABET_CODE",
    "ALPHABET_CODE_HUPIJIAO",
    "PASSWORD_MAX_LENGTH",
    "PASSWORD_MIN_LENGTH",
    "TOTP_CHALLENGE_ENROL",
    "TOTP_CHALLENGE_LOGIN",
    "TokenType",
    "burn_password_time",
    "create_access_token",
    "create_refresh_token",
    "create_totp_challenge",
    "decode_token",
    "decrypt_secret",
    "derive_fernet_key",
    "derive_totp_fernet_key",
    "email_tail",
    "encrypt_secret",
    "fingerprint_hash",
    "generate_activation_code",
    "generate_pool_code",
    "generate_verification_code",
    "hash_activation_code",
    "hash_password",
    "hash_recovery_code",
    "hash_token",
    "hash_verification_code",
    "normalize_activation_code",
    "random_token",
    "sha256_bytes",
    "sha256_hex",
    "sign_url_payload",
    "user_fingerprint",
    "validate_password_strength",
    "verify_activation_code",
    "verify_password",
    "verify_totp_challenge",
    "verify_url_signature",
    "verify_verification_code",
]

TokenType = Literal["access", "refresh"]

# Ambiguous characters (0/O, 1/I/l, 5/S) are excluded so codes read
# correctly when transcribed by hand or over the phone.
ALPHABET_CODE: Final[str] = "ABCDEFGHJKMNPQRTUVWXY2346789"

# Payment pool alphabet, specified by the operator: the 24 letters minus I and
# O, plus the 8 digits minus 0 and 1 -- 32 characters, none of which can be
# mistaken for another when read aloud or copied. It differs from
# ALPHABET_CODE (which also drops 5/S/Z for even lower confusion risk) because
# the two channels' codes must be visually distinguishable in support tickets,
# and because the operator chose this set explicitly.
#
# Kept as a SEPARATE constant rather than replacing ALPHABET_CODE: existing
# afdian codes were generated from the old alphabet, and changing it would not
# retro-affect them but would make new and old codes look inconsistent. The
# constant name keeps the historical "hupijiao" spelling (v2.2.1 retired that
# gateway) so imports across the codebase stay stable.
ALPHABET_CODE_HUPIJIAO: Final[str] = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

_BCRYPT_MAX_BYTES: Final[int] = 72

#: A bcrypt hash whose plaintext was generated once from the OS CSPRNG and then
#: discarded, so NO password can ever verify against it.
#:
#: Why it exists: bcrypt at cost 12 takes ~250ms. A login for an address that
#: does not exist used to return immediately, while an existing address paid the
#: hash cost -- a timing side channel that reveals which emails are registered,
#: with no rate limit able to hide it. Verifying the submitted password against
#: this dummy makes both paths spend the same ~250ms.
#:
#: This is NOT a backdoor: unlike a hash of a known constant string, the
#: plaintext here is unknowable, so it cannot be used to authenticate even by
#: someone who reads this file. Do not "simplify" it to a hash of a literal.
#:
#: S105 flags any assignment to a name containing "PASSWORD" as a hardcoded
#: credential. This is a false positive: the value is a bcrypt DIGEST, and its
#: plaintext was discarded at generation time, so it grants nothing. Suppressed
#: inline rather than per-file so that a real hardcoded secret elsewhere in this
#: module would still be caught.
_DUMMY_PASSWORD_HASH: Final[str] = "$2b$12$75dcbDMoBYTkX7kF3EA2L.nxnfdaGrfTrjuxFX/a8auk.ZRdPoMFa"


# ---------------------------------------------------------------------
# passwords
# ---------------------------------------------------------------------
def burn_password_time(plain: str) -> None:
    """Spend bcrypt-equivalent time on a password that cannot possibly match.

    Called on login paths where the account does not exist, so the response time
    is indistinguishable from a real password check. The return value is
    deliberately discarded: the point is the time, never the result.

    Args:
        plain: the submitted password, used only as work input.
    """
    if plain:
        # Truncate at a BYTE boundary, matching what bcrypt actually accepts.
        # Slicing by characters would let a multi-byte password (e.g. CJK) still
        # exceed 72 bytes, and verify_password would then raise-and-catch inside
        # bcrypt instead of doing the work -- leaving the short path detectably
        # fast and defeating the entire point.
        encoded = plain.encode("utf-8")[:_BCRYPT_MAX_BYTES]
        # The cut can split a multi-byte character; dropping the partial tail is
        # harmless because bcrypt's cost comes from its rounds, not the input.
        verify_password(encoded.decode("utf-8", errors="ignore"), _DUMMY_PASSWORD_HASH)


#: Minimum password length enforced where an administrator sets one. Chosen
#: above NIST SP 800-63B's floor of 8 because an admin account is the single
#: highest-value credential on the site, while staying below the point where
#: operators start reusing passwords or writing them down.
PASSWORD_MIN_LENGTH: Final[int] = 12

#: Maximum accepted length. bcrypt silently truncates past 72 bytes, so a longer
#: password would appear to work while its tail is ignored -- two different
#: passwords hashing identically. Rejected explicitly instead.
PASSWORD_MAX_LENGTH: Final[int] = 64

#: Passwords that appear at the top of every published breach corpus. A short
#: explicit list rather than a dependency: these are the ones worth blocking
#: outright, and length plus the entropy check below handle the rest.
_COMMON_PASSWORDS: Final[frozenset[str]] = frozenset(
    {
        "123456789012",
        "passwordpassword",
        "qwertyqwerty",
        "1qaz2wsx3edc",
        "adminadminadmin",
        "iloveyouilove",
        "abcabcabcabc",
        "letmeinletmein",
        "welcome12345",
        "changeme1234",
    }
)

#: Substrings that make an otherwise long password guessable. Site-related terms
#: are included because an attacker who has found the console will try them first.
_WEAK_SUBSTRINGS: Final[tuple[str, ...]] = (
    "password",
    "passwort",
    "admin",
    "flute",
    "kbsite",
    "kb-site",
    "qwerty",
    "123456",
    "654321",
    "letmein",
    "welcome",
    "changeme",
)


def validate_password_strength(password: str) -> str | None:
    """Check a proposed password against the admin password policy.

    Returns a human-readable Chinese reason rather than raising, so callers can
    decide between an HTTP 400 and a CLI message. Composition is deliberately
    light -- NIST SP 800-63B advises against forcing character classes, because
    it pushes people toward predictable patterns like ``Password1!``. Length is
    what actually buys entropy, so that is the main rule, plus a floor on
    distinct characters and a check against the most common passwords.

    Args:
        password: the proposed cleartext password.

    Returns:
        str | None: None when acceptable, otherwise the reason to reject it.
    """
    if not password:
        return "密码不能为空"
    length = len(password)
    if length < PASSWORD_MIN_LENGTH:
        return f"密码长度至少 {PASSWORD_MIN_LENGTH} 位，当前 {length} 位"
    if length > PASSWORD_MAX_LENGTH:
        return f"密码长度不能超过 {PASSWORD_MAX_LENGTH} 位"
    # Distinct characters bound entropy regardless of length: "aaaaaaaaaaaa" is
    # 12 characters and about 4 bits of entropy.
    if len(set(password)) < 6:
        return "密码重复字符过多，请增加字符种类"
    lowered = password.lower()
    if lowered in _COMMON_PASSWORDS:
        return "密码过于常见，请更换"
    for weak in _WEAK_SUBSTRINGS:
        if weak in lowered:
            return "密码包含易猜测内容（如站名、admin、password 等），请更换"
    return None


def hash_password(plain: str) -> str:
    """Hash a password with bcrypt.

    Args:
        plain: cleartext password.

    Returns:
        str: bcrypt hash including algorithm, cost and salt.

    Raises:
        ValueError: if the password is empty.
    """
    if not plain:
        raise ValueError("password must not be empty")
    # bcrypt silently truncates at 72 bytes; reject instead of accepting a
    # password whose tail is ignored, which would let two different
    # passwords hash identically.
    if len(plain.encode("utf-8")) > _BCRYPT_MAX_BYTES:
        raise ValueError("password too long (max 72 utf-8 bytes)")
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("ascii")


def verify_password(plain: str, hashed: str) -> bool:
    """Check a password against a bcrypt hash.

    Args:
        plain: candidate cleartext password.
        hashed: stored hash.

    Returns:
        bool: True on match. Never raises on malformed input.
    """
    if not plain or not hashed:
        return False
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        return False


# ---------------------------------------------------------------------
# digests
# ---------------------------------------------------------------------
def sha256_hex(data: str | bytes) -> str:
    """Return the hex SHA-256 of a string or byte payload.

    Args:
        data: text (encoded as UTF-8) or bytes.

    Returns:
        str: 64-character lowercase hex digest.
    """
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def sha256_bytes(data: bytes) -> str:
    """Alias of :func:`sha256_hex` for byte input, kept for call-site clarity.

    Args:
        data: bytes to digest.

    Returns:
        str: hex digest.
    """
    return hashlib.sha256(data).hexdigest()


def hash_token(token: str) -> str:
    """Hash an opaque token for storage.

    Refresh tokens and share passwords are stored only as digests, so a
    database leak does not hand over live sessions.

    Args:
        token: raw token string.

    Returns:
        str: hex digest.
    """
    return sha256_hex(token)


def fingerprint_hash(device_fingerprint: str) -> str:
    """Hash a client device fingerprint for the session table.

    Args:
        device_fingerprint: raw fingerprint collected by the frontend.

    Returns:
        str: hex digest.
    """
    return sha256_hex(device_fingerprint or "unknown")


# ---------------------------------------------------------------------
# verification codes (A1)
# ---------------------------------------------------------------------
def generate_verification_code(length: int = 6) -> str:
    """Generate a numeric verification code.

    Args:
        length: digit count, default 6 per the A1 spec.

    Returns:
        str: zero-padded numeric code.
    """
    if length < 4 or length > 10:
        raise ValueError("verification code length must be between 4 and 10")
    upper = 10**length
    return str(secrets.randbelow(upper)).zfill(length)


def hash_verification_code(email: str, code: str) -> str:
    """Bind a code to its email so a code cannot be replayed elsewhere.

    Args:
        email: recipient address, lower-cased and trimmed.
        code: the numeric code.

    Returns:
        str: hex digest to store in the database.
    """
    return sha256_hex(f"{email.strip().lower()}|{code}")


def verify_verification_code(email: str, code: str, stored_hash: str) -> bool:
    """Compare a submitted code against the stored digest.

    Args:
        email: recipient address.
        code: submitted code.
        stored_hash: digest from :func:`hash_verification_code`.

    Returns:
        bool: True on match. Uses a constant-time comparison.
    """
    if not stored_hash:
        return False
    candidate = hash_verification_code(email, code)
    return hmac.compare_digest(candidate, stored_hash)


# ---------------------------------------------------------------------
# activation codes (A2 / A3)
# ---------------------------------------------------------------------
def generate_activation_code(length: int = 16, prefix: str = "KB") -> str:
    """Generate a human-transcribable activation code.

    Format: ``KB-XXXX-XXXX-XXXX-XXXX`` (groups of 4 after the prefix).

    Args:
        length: count of random characters, excluding prefix and dashes.
        prefix: short site prefix.

    Returns:
        str: formatted activation code.
    """
    if length < 8 or length > 32:
        raise ValueError("activation code length must be between 8 and 32")
    if length % 4 != 0:
        raise ValueError("activation code length must be a multiple of 4")
    body = "".join(secrets.choice(ALPHABET_CODE) for _ in range(length))
    groups = [body[i : i + 4] for i in range(0, length, 4)]
    return f"{prefix}-{'-'.join(groups)}" if prefix else "-".join(groups)


def generate_pool_code(length: int = 16, prefix: str = "") -> str:
    """Generate a payment-pool activation code from the operator-specified alphabet.

    Uses :data:`ALPHABET_CODE_HUPIJIAO` (32 chars) rather than
    :data:`ALPHABET_CODE` (28 chars). Entropy comes from :func:`secrets.choice`,
    which draws from the operating system CSPRNG (``os.urandom``) -- the same
    guarantee Node's ``crypto.randomBytes`` provides. ``Math.random`` and its
    equivalents are never used anywhere in this module.

    Format: ``XXXX-XXXX-XXXX-XXXX`` (groups of 4). With the default 16-character
    body and an empty prefix this is exactly the ``XXXX-XXXX-XXXX-XXXX`` shape
    the operator asked for; a prefix may be added for a support-visible channel
    tag without changing the grouping.

    Args:
        length: count of random characters, excluding prefix and dashes. Must be
            a multiple of 4 so the groups are even.
        prefix: optional short tag prepended before the first group.

    Returns:
        str: the formatted code, in cleartext. Returned exactly once by callers;
        only its digest is persisted.

    Raises:
        ValueError: length is out of range or not a multiple of 4.
    """
    if length < 8 or length > 32:
        raise ValueError("activation code length must be between 8 and 32")
    if length % 4 != 0:
        raise ValueError("activation code length must be a multiple of 4")
    body = "".join(secrets.choice(ALPHABET_CODE_HUPIJIAO) for _ in range(length))
    groups = [body[i : i + 4] for i in range(0, length, 4)]
    return f"{prefix}-{'-'.join(groups)}" if prefix else "-".join(groups)


def hash_activation_code(code: str) -> str:
    """Normalise and hash an activation code for storage.

    Only the digest is stored, so a database leak does not reveal unused
    codes.

    Args:
        code: raw code, may include whitespace or lower-case letters.

    Returns:
        str: hex digest.
    """
    return sha256_hex(normalize_activation_code(code))


def normalize_activation_code(code: str) -> str:
    """Normalise an activation code for comparison.

    Strips every non-alphanumeric character and upper-cases the rest, so
    ``kb-abcd-1234`` and ``KB ABCD 1234`` compare equal to the canonical
    ``KBABCD1234``.

    Deliberately NO fuzzy character mapping (``O``->``0`` and similar).
    :data:`ALPHABET_CODE` already excludes every ambiguous glyph, so a
    correctly transcribed code never contains them. Adding a mapping would
    (a) produce characters outside the alphabet that can never match a
    real code, and (b) make two distinct codes normalise to the same
    string, which breaks the uniqueness guarantee that A3 relies on when
    it reports "already used".

    Args:
        code: raw user input.

    Returns:
        str: canonical code, uppercase alphanumerics only.
    """
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def verify_activation_code(code: str, stored_hash: str) -> bool:
    """Check a submitted activation code against its stored digest.

    Args:
        code: raw code.
        stored_hash: digest from :func:`hash_activation_code`.

    Returns:
        bool: True on match.
    """
    if not stored_hash:
        return False
    return hmac.compare_digest(hash_activation_code(code), stored_hash)


# ---------------------------------------------------------------------
# symmetric encryption (afdian code retrieval)
# ---------------------------------------------------------------------
#
# Activation codes are normally stored as a one-way digest
# (:func:`hash_activation_code`) so a database leak cannot reveal unused
# codes. The afdian channel breaks that assumption on purpose: a buyer must be
# able to look up *their* code by the email they paid with, and a digest cannot
# be reversed to display it.
#
# The resolution is symmetric encryption rather than plaintext. Fernet gives
# authenticated encryption (AES-128-CBC + HMAC-SHA256), so a tampered or
# wrongly-keyed blob fails loudly instead of decrypting to garbage. The key is
# derived from SECRET_KEY, which means a stolen database yields ciphertext --
# the leak property is preserved, only relocated to the key.
#
# Derivation is HKDF-SHA256, not a raw hash: SECRET_KEY is a high-entropy
# string but of arbitrary length, and Fernet needs exactly 32 url-safe
# base64-encoded bytes. HKDF is the standard way to expand a secret into a
# fixed-length key without inventing a scheme.


def derive_fernet_key(secret: str) -> bytes:
    """Derive a stable Fernet key from the application secret.

    Deterministic by design: the same SECRET_KEY must always produce the same
    Fernet key, or codes encrypted before a restart could not be decrypted
    afterwards. That makes SECRET_KEY rotation a re-encryption event, which is
    why rotation is not something to do casually.

    Args:
        secret: the application SECRET_KEY.

    Returns:
        bytes: a 32-byte url-safe base64 key usable by :class:`Fernet`.
    """
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    kdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        # A fixed salt and info string: derivation must be reproducible across
        # processes and restarts, so there is nothing to randomise here.
        salt=b"kbsite-afdian-code",
        info=b"fernet-key-v1",
    )
    return base64.urlsafe_b64encode(kdf.derive(secret.encode("utf-8")))


def encrypt_secret(plaintext: str, key: bytes) -> str:
    """Encrypt a value for reversible storage.

    Args:
        plaintext: the value to protect, e.g. an activation code.
        key: a key from :func:`derive_fernet_key`.

    Returns:
        str: the Fernet token (url-safe base64). Non-deterministic: Fernet
        embeds a timestamp and random IV, so the same input encrypts
        differently each time.
    """
    from cryptography.fernet import Fernet

    return Fernet(key).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str, key: bytes) -> str:
    """Decrypt a value stored by :func:`encrypt_secret`.

    Args:
        token: the Fernet token.
        key: the same key used to encrypt.

    Returns:
        str: the original plaintext.

    Raises:
        cryptography.fernet.InvalidToken: the key is wrong or the token was
        tampered with. Callers treat this as "no code available" rather than
        surfacing it -- a decrypt failure is a data-integrity signal for logs,
        not something to show a buyer.
    """
    from cryptography.fernet import Fernet

    return Fernet(key).decrypt(token.encode("ascii")).decode("utf-8")


def derive_totp_fernet_key(secret: str) -> bytes:
    """Derive the Fernet key that protects stored TOTP secrets.

    Separate from :func:`derive_fernet_key` on purpose. That one protects
    afdian activation codes; this one protects the second factor for the
    admin console. Sharing a single derived key across both would mean that
    one leak (say, an attacker who obtains SECRET_KEY plus a database dump)
    compromises every reversible secret at once. Distinct HKDF ``salt`` and
    ``info`` values give two cryptographically independent keys from the same
    SECRET_KEY -- knowledge of one reveals nothing about the other.

    Deterministic for the same reason as the activation key: a TOTP secret
    encrypted before a restart must still decrypt afterwards, otherwise
    enrolled admins would be locked out. SECRET_KEY rotation is therefore a
    re-encryption event for TOTP secrets too, not something to do casually.

    Args:
        secret: the application SECRET_KEY.

    Returns:
        bytes: a 32-byte url-safe base64 key usable by :class:`Fernet`.
    """
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    kdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"kbsite-admin-totp",
        info=b"totp-fernet-key-v1",
    )
    return base64.urlsafe_b64encode(kdf.derive(secret.encode("utf-8")))


def hash_recovery_code(code: str) -> str:
    """Hash a TOTP recovery code for storage.

    Recovery codes are compared, never recomputed, so they get the stronger
    one-way treatment -- the same SHA-256 digest used for password and
    refresh-token hashes. A database leak therefore does not yield usable
    backup codes.

    Normalisation happens INSIDE this function rather than at the call site.
    Recovery codes are typed by a human reading them off a printed sheet, so
    they arrive with stray spaces, lower-case letters and sometimes missing
    hyphens. If the caller had to normalise first, one call site that forgot
    would silently produce a digest that can never match -- the admin would be
    locked out of their own recovery path with no error to point at it. Both
    generation and verification route through here, so they cannot drift.

    Args:
        code: the recovery code as typed or as generated.

    Returns:
        str: 64-character lowercase hex digest.
    """
    return sha256_hex(normalize_activation_code(code))


# ---------------------------------------------------------------------
# JWT (A4)
# ---------------------------------------------------------------------
def _now() -> datetime:
    """Return the current UTC time.

    Returns:
        datetime: timezone-aware now.
    """
    return datetime.now(UTC)


def create_access_token(
    subject: str,
    *,
    role: str,
    audience: str,
    session_id: str,
    settings: Settings | None = None,
    extra: dict[str, Any] | None = None,
) -> str:
    """Issue a short-lived access token.

    The payload deliberately carries no secrets and no email: only the
    user id, role and session id, so a leaked token reveals nothing
    beyond what the holder already needs.

    Args:
        subject: user id as a string.
        role: ``"user"`` or ``"admin"``.
        audience: JWT audience, separating user and admin tokens.
        session_id: id of the LoginSession row, enabling revocation.
        settings: configuration override, defaults to the singleton.
        extra: additional non-sensitive claims.

    Returns:
        str: encoded JWT.
    """
    cfg = settings or get_settings()
    issued = _now()
    payload: dict[str, Any] = {
        "sub": subject,
        "role": role,
        "aud": audience,
        "iss": cfg.jwt_issuer,
        "sid": session_id,
        "typ": "access",
        "iat": int(issued.timestamp()),
        "exp": int((issued + timedelta(minutes=cfg.access_token_ttl_minutes)).timestamp()),
        "jti": uuid4().hex,
    }
    if extra:
        payload.update(extra)
    return cast(str, jwt.encode(payload, cfg.secret_key, algorithm=cfg.jwt_algorithm))


def create_refresh_token(
    subject: str,
    *,
    role: str,
    audience: str,
    session_id: str,
    settings: Settings | None = None,
) -> str:
    """Issue a long-lived refresh token.

    The raw token is returned to the client and stored **hashed** in
    LoginSession.refresh_token_hash.

    Args:
        subject: user id as a string.
        role: ``"user"`` or ``"admin"``.
        audience: JWT audience.
        session_id: id of the LoginSession row.
        settings: configuration override.

    Returns:
        str: encoded JWT.
    """
    cfg = settings or get_settings()
    issued = _now()
    payload: dict[str, Any] = {
        "sub": subject,
        "role": role,
        "aud": audience,
        "iss": cfg.jwt_issuer,
        "sid": session_id,
        "typ": "refresh",
        "iat": int(issued.timestamp()),
        "exp": int((issued + timedelta(days=cfg.refresh_token_ttl_days)).timestamp()),
        "jti": uuid4().hex,
    }
    return cast(str, jwt.encode(payload, cfg.secret_key, algorithm=cfg.jwt_algorithm))


def decode_token(
    token: str,
    *,
    expected_type: TokenType,
    audience: str,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Decode and validate a JWT.

    Args:
        token: encoded JWT.
        expected_type: ``"access"`` or ``"refresh"``.
        audience: audience this token must have been issued for.
        settings: configuration override.

    Returns:
        dict[str, Any]: decoded claims.

    Raises:
        JWTError: signature invalid, expired, wrong type or wrong audience.
    """
    cfg = settings or get_settings()
    claims = cast(
        dict[str, Any],
        jwt.decode(
            token,
            cfg.secret_key,
            algorithms=[cfg.jwt_algorithm],
            audience=audience,
            issuer=cfg.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "aud", "sid", "typ"]},
        ),
    )
    if claims.get("typ") != expected_type:
        raise JWTError(f"token type mismatch: expected {expected_type}, got {claims.get('typ')}")
    return claims


# ---------------------------------------------------------------------
# opaque tokens
# ---------------------------------------------------------------------
def random_token(nbytes: int = 32) -> str:
    """Generate a URL-safe opaque token.

    Args:
        nbytes: entropy in bytes; 32 bytes = 256 bits.

    Returns:
        str: URL-safe base64 token without padding.
    """
    return secrets.token_urlsafe(nbytes).rstrip("=")


# ---------------------------------------------------------------------
# watermark inputs (F3)
# ---------------------------------------------------------------------
def email_tail(email: str, keep: int = 8) -> str:
    """Return the tail of an email address for watermarking.

    Keeps only the last ``keep`` characters of the local part plus the
    domain, so the watermark identifies the account without printing the
    full address in a screenshot that could be cropped.

    Args:
        email: full address.
        keep: characters of the local part to retain.

    Returns:
        str: masked tail, e.g. ``"...ser@ex.com"``.
    """
    cleaned = (email or "").strip().lower()
    if "@" not in cleaned:
        return cleaned[-keep:] or "unknown"
    local, _, domain = cleaned.partition("@")
    if len(local) <= keep:
        return f"{local}@{domain}"
    return f"...{local[-keep:]}@{domain}"


def user_fingerprint(user_id: str | int) -> str:
    """Derive a short stable per-user watermark fingerprint.

    Args:
        user_id: numeric or string user id.

    Returns:
        str: 8 hex characters.
    """
    return sha256_hex(str(user_id))[:8]


# ---------------------------------------------------------------------
# signed URLs (F1)
# ---------------------------------------------------------------------
def _b64url_encode(raw: bytes) -> str:
    """Base64url-encode without padding.

    Args:
        raw: bytes to encode.

    Returns:
        str: URL-safe string.
    """
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    """Decode a padded-less base64url string.

    Args:
        text: URL-safe base64.

    Returns:
        bytes: decoded payload.

    Raises:
        ValueError: malformed input.
    """
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _hmac_sha256(key: str, material: str) -> bytes:
    """Compute an HMAC-SHA256 digest over UTF-8 encoded inputs.

    Shared by :func:`sign_url_payload` and :func:`verify_url_signature` so
    the two can never drift apart -- a mismatch there would silently break
    every signed attachment URL.

    Args:
        key: the secret key.
        material: the message being signed.

    Returns:
        bytes: raw HMAC digest.
    """
    return hmac.new(key.encode("utf-8"), material.encode("utf-8"), hashlib.sha256).digest()


def sign_url_payload(
    resource_key: str,
    *,
    user_id: str,
    ttl_seconds: int,
    nonce: str | None = None,
    settings: Settings | None = None,
) -> dict[str, str]:
    """Build signed URL query parameters for an attachment.

    The signature covers the resource key, the requesting user, the
    expiry and a single-use nonce. Because the user id is part of the
    signed material, a URL leaked by one user cannot be replayed by
    another, and the nonce lets the server enforce single use.

    Args:
        resource_key: storage key of the attachment.
        user_id: id of the user the URL is issued to.
        ttl_seconds: validity window.
        nonce: optional caller-supplied nonce; generated when omitted.
        settings: configuration override.

    Returns:
        dict[str, str]: ``{e, u, n, s}`` query parameters.
    """
    cfg = settings or get_settings()
    expires = int(_now().timestamp()) + max(1, ttl_seconds)
    use_nonce = nonce or secrets.token_hex(8)
    material = f"{resource_key}|{user_id}|{expires}|{use_nonce}"
    digest = _hmac_sha256(cfg.secret_key, material)
    return {
        "e": str(expires),
        "u": user_id,
        "n": use_nonce,
        "s": _b64url_encode(digest),
    }


def verify_url_signature(
    resource_key: str,
    *,
    expires: int,
    user_id: str,
    nonce: str,
    signature: str,
    settings: Settings | None = None,
) -> tuple[bool, str]:
    """Validate signed URL parameters.

    Args:
        resource_key: storage key being accessed.
        expires: unix timestamp from the ``e`` parameter.
        user_id: from the ``u`` parameter.
        nonce: from the ``n`` parameter.
        signature: from the ``s`` parameter.
        settings: configuration override.

    Returns:
        tuple[bool, str]: ``(ok, reason)``. ``reason`` is ``""`` on
        success, otherwise ``"expired"`` / ``"tampered"`` / ``"malformed"``.
    """
    cfg = settings or get_settings()
    if int(_now().timestamp()) > expires:
        return False, "expired"
    try:
        provided = _b64url_decode(signature)
    except (ValueError, TypeError):
        return False, "malformed"
    material = f"{resource_key}|{user_id}|{expires}|{nonce}"
    expected = _hmac_sha256(cfg.secret_key, material)
    if not hmac.compare_digest(provided, expected):
        return False, "tampered"
    return True, ""


# ---------------------------------------------------------------------
# TOTP challenge token
# ---------------------------------------------------------------------
#
# The admin login flow can now stop halfway: a correct password no longer
# guarantees a session when a second factor is enrolled. Something has to carry
# the fact "this password was verified moments ago" over to the second request
# that supplies the TOTP code. That carrier is this challenge token.
#
# It is deliberately NOT a JWT. Adding a third value to the ``typ`` claim would
# widen every place that decodes a token -- ``decode_token``, the logout
# fallback that tries both audiences, and ``_audience_from_refresh`` -- for a
# credential that never needs their machinery. An HMAC over a tiny payload does
# the job, and reuses the same primitives as signed attachment URLs.
#
# The signed material carries a ``totp-challenge`` prefix. That is domain
# separation, not decoration: without it, a signature computed for one purpose
# could be replayed as the other. A signed attachment URL and a TOTP challenge
# both reduce to "HMAC over user_id, expiry and nonce", so an attacker holding
# one could otherwise forge the other by rearranging fields.
#
# WHY THE CHALLENGE ALSO CARRIES A PURPOSE
# ----------------------------------------
# ``login`` and ``enrol`` challenges are NOT interchangeable, and the reason is
# a privilege-escalation path rather than tidiness. Consider an attacker who has
# the admin's PASSWORD but not their phone -- a leaked-credentials scenario,
# which is precisely what 2FA exists for. On a ``totp_required`` deployment that
# admin has no second factor yet, so the login flow issues an ENROLMENT
# challenge: one that can bind a fresh authenticator. If a login challenge were
# also accepted by the enrolment endpoint, the attacker would simply enrol their
# OWN authenticator and walk in -- the second factor would be protecting the
# account against everyone except the person holding its password.
#
# Separating the purposes means each endpoint accepts only the challenge that
# flow issued. Binding a new authenticator requires an already-authenticated
# admin session (``CurrentAdmin``), not a password-only challenge, so a
# password-only attacker cannot rebind anything. The ``purpose`` is inside the
# signed material, so it cannot be rewritten without invalidating the signature.
#
# WHAT A STOLEN CHALLENGE IS WORTH
# --------------------------------
# Almost nothing, and that is the point. It proves a password was correct; it
# grants no session, no role and no data. Completing login with it still requires
# a TOTP code the holder cannot produce. This is why the token is not made
# single-use: the bookkeeping would cost a database write per login, and a replay
# within the window still needs the second factor to achieve anything.

#: The two purposes a challenge can be issued for. Kept as a module constant
#: because ``verify_totp_challenge`` must compare against the same strings the
#: issuer signs with, and a typo on either side would silently reject every
#: legitimate challenge.
TOTP_CHALLENGE_LOGIN: Final[str] = "login"
TOTP_CHALLENGE_ENROL: Final[str] = "enrol"


def create_totp_challenge(
    user_id: str,
    *,
    purpose: str,
    ttl_seconds: int,
    settings: Settings | None = None,
) -> tuple[str, int]:
    """Issue a short-lived challenge for one step of the admin TOTP flow.

    Args:
        user_id: the account whose password was just verified.
        purpose: ``"login"`` (complete a login) or ``"enrol"`` (confirm a new
            binding). Signed, so it cannot be swapped after issue.
        ttl_seconds: validity window.
        settings: configuration override.

    Returns:
        tuple[str, int]: ``(challenge, expires_in)``. The challenge is
        ``user_id.purpose.expiry.nonce.signature`` in url-safe base64.
    """
    cfg = settings or get_settings()
    expires = int(_now().timestamp()) + max(1, ttl_seconds)
    nonce = secrets.token_hex(8)
    material = f"totp-challenge|{purpose}|{user_id}|{expires}|{nonce}"
    signature = _b64url_encode(_hmac_sha256(cfg.secret_key, material))
    return (f"{user_id}.{purpose}.{expires}.{nonce}.{signature}", ttl_seconds)


def verify_totp_challenge(
    challenge: str,
    *,
    purpose: str,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> str | None:
    """Validate a challenge token for a specific purpose.

    Args:
        challenge: the token from :func:`create_totp_challenge`.
        purpose: the purpose this endpoint accepts -- ``"login"`` or ``"enrol"``.
            A challenge issued for any other purpose is rejected here, which is
            what stops a password-only attacker from using a login challenge to
            rebind their own authenticator (see the module comment above).
        settings: configuration override.
        now: the reference instant for the expiry check. Defaults to the current
            time. A caller passes it only to make the boundary deterministic --
            the same reason :func:`app.services.auth._enforce_idle_timeout`
            accepts one. Expiry is an inequality against a moving clock, so
            without an injectable instant the exact-boundary case cannot be
            asserted at all; a test would instead measure whatever elapsed while
            the machine got there.

    Returns:
        str | None: the user id on success, else None. Every failure mode --
        malformed, expired, tampered, wrong purpose -- collapses to None, because
        the caller has nothing useful to do with the distinction: the answer is
        "log in again" either way, and reporting which check failed would help an
        attacker probing the format.
    """
    cfg = settings or get_settings()
    parts = challenge.split(".")
    if len(parts) != 5:
        return None
    user_id, token_purpose, expires_raw, nonce, signature = parts
    if token_purpose != purpose:
        return None
    try:
        expires = int(expires_raw)
        provided = _b64url_decode(signature)
    except (ValueError, TypeError):
        return None
    if int((now or _now()).timestamp()) > expires:
        return None
    material = f"totp-challenge|{token_purpose}|{user_id}|{expires}|{nonce}"
    expected = _hmac_sha256(cfg.secret_key, material)
    if not hmac.compare_digest(provided, expected):
        return None
    return user_id


def content_hash_chunks(chunks: list[bytes]) -> str:
    """Compute a SHA-256 over an ordered list of byte chunks.

    Used by the import pipeline to detect changed files by content rather
    than by mtime, which is unreliable across zip extraction.

    Args:
        chunks: ordered byte chunks.

    Returns:
        str: hex digest.
    """
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(chunk)
    return digest.hexdigest()


def pagination_offset(page: int, size: int) -> int:
    """Compute a SQL offset from 1-based page numbers.

    Args:
        page: 1-based page number.
        size: page size.

    Returns:
        int: zero-based offset.
    """
    return max(0, (max(1, page) - 1) * max(1, size))


def estimate_pages(total: int, size: int) -> int:
    """Compute the page count for a result set.

    Args:
        total: number of rows.
        size: page size.

    Returns:
        int: at least 1 page.
    """
    if total <= 0 or size <= 0:
        return 1
    return max(1, math.ceil(total / size))
