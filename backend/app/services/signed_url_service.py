"""Signed URL service: HMAC-signed, time-limited, single-use download links.

This module wraps the low-level :func:`app.core.security.sign_url_payload`
and :func:`app.core.security.verify_url_signature` with two application-level
concerns:

1. **TTL** — defaults to ``SIGNED_URL_TTL_SECONDS`` (300 s) from settings,
   so callers do not have to remember the magic number.
2. **Nonce consumption** — each nonce is stored in Redis with a TTL matching
   the URL expiry.  When the download endpoint validates a URL it atomically
   deletes the nonce key; if the key is already gone the URL has been used
   and the request is rejected.  This prevents replay attacks without
   requiring a database write on every download.

Redis degradation:

If Redis is unreachable the nonce check is skipped and the URL is validated
on signature + expiry alone.  This is a deliberate trade-off: a knowledge
base must stay readable when the cache layer is down, and the signature
already provides tamper protection.  The worst case is that a leaked URL
can be reused until it expires, which is acceptable for a 5-minute window.
"""

from __future__ import annotations

import logging
from typing import Final

from redis.exceptions import RedisError

from app.core.cache import get_cache
from app.core.config import Settings, get_settings
from app.core.errors import ErrorCode, Forbidden
from app.core.security import sign_url_payload, verify_url_signature

__all__ = [
    "DEFAULT_TTL",
    "consume_nonce",
    "export_resource_key",
    "issue_export_url",
    "issue_signed_url",
    "validate_signed_url",
    "verify_export_url",
]

logger = logging.getLogger("kbsite.signed_url")

#: Default signed-URL lifetime in seconds.
DEFAULT_TTL: Final[int] = 300

#: Redis key prefix for consumed nonces.
_NONCE_PREFIX: Final[str] = "nonce"


async def issue_signed_url(
    resource_key: str,
    *,
    user_id: str,
    ttl_seconds: int | None = None,
    settings: Settings | None = None,
) -> dict[str, str]:
    """Issue a signed URL payload for an attachment.

    The nonce is stored in Redis and awaited before returning, so it can be
    consumed exactly once by :func:`validate_signed_url`.

    Why this is ``async`` and awaits the store rather than firing a background
    task: a single-use nonce is only single-use if it is durably recorded
    BEFORE the URL is handed to the client. A fire-and-forget ``create_task``
    races the response -- the browser can present the URL for download before
    the store lands, and :func:`consume_nonce` then deletes nothing and rejects
    a perfectly valid first use as "already used". It also leaves a coroutine
    that may be garbage-collected un-awaited (the ``coroutine was never
    awaited`` warning). Awaiting here makes issue-then-use correct by
    construction. Redis being down still degrades open inside ``_store_nonce``.

    Args:
        resource_key: storage key of the attachment.
        user_id: id of the user the URL is issued to.
        ttl_seconds: validity window; defaults to :data:`DEFAULT_TTL`.
        settings: configuration override.

    Returns:
        dict[str, str]: ``{e, u, n, s}`` query parameters to append to
        the download URL.
    """
    cfg = settings or get_settings()
    ttl = ttl_seconds or DEFAULT_TTL
    params = sign_url_payload(resource_key, user_id=user_id, ttl_seconds=ttl, settings=cfg)

    cache = get_cache()
    key = cache.key(_NONCE_PREFIX, params["n"])
    await _store_nonce(key, ttl)
    return params


async def _store_nonce(key: str, ttl: int) -> None:
    """Record a nonce in Redis so it can be consumed once.

    Args:
        key: the fully-qualified nonce cache key.
        ttl: seconds until the nonce expires; matched to the URL lifetime so a
            used-or-expired nonce never lingers.
    """
    cache = get_cache()
    client = cache.client
    if client is None:
        # Redis disabled or unreachable: nothing to store. Validation degrades
        # open in that case (see consume_nonce), so skipping is consistent.
        return
    try:
        await client.set(key, "1", ex=ttl)
    except RedisError:
        logger.debug("redis nonce store failed", exc_info=True)


async def consume_nonce(nonce: str) -> bool:
    """Atomically consume a nonce, returning whether it was still available.

    The nonce is deleted in one round trip; a deletion that removed a key means
    this was the first (valid) use, while removing nothing means the nonce was
    already spent or was never issued. When Redis is unavailable the check
    degrades open -- see the module docstring for why that trade is acceptable
    for a 5-minute window whose signature already prevents forgery.

    Args:
        nonce: the nonce string from the signed URL.

    Returns:
        bool: True if the nonce was present and has now been consumed (or Redis
        is unavailable), False if it was already used or never issued.
    """
    cache = get_cache()
    client = cache.client
    if client is None:
        # Redis down: allow the request (degrade open).
        return True
    try:
        key = cache.key(_NONCE_PREFIX, nonce)
        deleted = await client.delete(key)
        return bool(deleted)
    except RedisError:
        logger.debug("redis nonce consume failed", exc_info=True)
        return True  # degrade open


async def validate_signed_url(
    resource_key: str,
    *,
    expires: int,
    user_id: str,
    nonce: str,
    signature: str,
    settings: Settings | None = None,
) -> None:
    """Validate a signed URL and consume its nonce.

    Raises :class:`Forbidden` when the URL is expired, tampered, or has
    already been used.

    Args:
        resource_key: storage key being accessed.
        expires: unix timestamp from the ``e`` parameter.
        user_id: from the ``u`` parameter.
        nonce: from the ``n`` parameter.
        signature: from the ``s`` parameter.
        settings: configuration override.

    Raises:
        Forbidden: when validation fails.
    """
    ok, reason = verify_url_signature(
        resource_key,
        expires=expires,
        user_id=user_id,
        nonce=nonce,
        signature=signature,
        settings=settings,
    )
    if not ok:
        if reason == "expired":
            raise Forbidden("签名链接已过期", code=ErrorCode.SIGNED_URL_EXPIRED)
        raise Forbidden("签名链接无效", code=ErrorCode.SIGNED_URL_INVALID)

    # Consume the nonce.
    consumed = await consume_nonce(nonce)
    if not consumed:
        raise Forbidden("签名链接已被使用", code=ErrorCode.SIGNED_URL_INVALID)


def export_resource_key(route: str, query: str) -> str:
    """Bind an export signature to its exact query string.

    A signed export URL must not be replayable with different filters: the
    HMAC covers ``route?query`` so swapping ``book``/``q``/``ids`` invalidates
    it. The route prefix keeps a highlights signature from authorising a
    learning export (or vice versa).

    Args:
        route: the export path without query (e.g. ``/highlights/export``).
        query: the urlencoded query string, exactly as it will be sent.

    Returns:
        str: the resource key to sign / verify.
    """
    return f"export:{route}?{query}"


async def issue_export_url(
    route: str,
    query: str,
    *,
    user_id: str,
    ttl_seconds: int | None = None,
) -> str:
    """Issue a single-use signed download URL for an export endpoint.

    Args:
        route: export path without query.
        query: urlencoded query string the browser will send.
        user_id: id of the user the URL is issued to.
        ttl_seconds: validity window; defaults to :data:`DEFAULT_TTL`.

    Returns:
        str: absolute API path with ``e/u/n/s`` signature parameters.
    """
    params = await issue_signed_url(
        export_resource_key(route, query), user_id=user_id, ttl_seconds=ttl_seconds
    )
    suffix = f"?{query}&" if query else "?"
    return (
        f"/api/v1{route}{suffix}e={params['e']}&u={params['u']}"
        f"&n={params['n']}&s={params['s']}"
    )


async def verify_export_url(
    route: str,
    query: str,
    *,
    expires: int,
    user_id: str,
    nonce: str,
    signature: str,
) -> None:
    """Validate a signed export URL, re-binding the live query string.

    Args:
        route: export path without query.
        query: the query string actually received (signature params excluded).
        expires: unix timestamp from the ``e`` parameter.
        user_id: from the ``u`` parameter.
        nonce: from the ``n`` parameter.
        signature: from the ``s`` parameter.

    Raises:
        Forbidden: expired, tampered, replayed with other filters, or reused.
    """
    await validate_signed_url(
        export_resource_key(route, query),
        expires=expires,
        user_id=user_id,
        nonce=nonce,
        signature=signature,
    )
