"""Reusable signed URLs for in-book pictures (1.2).

Why a separate mechanism from ``signed_url_service``
----------------------------------------------------
Attachment downloads use a **single-use** nonce: one URL, one fetch, then the
nonce is consumed. That is right for a download dialog but wrong for an inline
``<img>``:

* an ``<img>`` cannot send an ``Authorization`` header, so the session-authenticated
  asset endpoint alone returns 401 and the picture never loads (``naturalWidth=0``);
* a picture is re-fetched on scroll-back, on re-render, and from the browser cache
  revalidation — a single-use nonce would 403 the second load.

So in-book pictures get a **reusable**, short-lived HMAC signature with NO nonce
consumption. The signature covers the storage key, the issuing user and the
expiry; the asset endpoint still re-checks the caller's live visibility scope on
every request, so a revoked licence or a hidden node stops serving immediately
even while a URL is still within its TTL. The URL is bound to the user it was
issued to (the ``u`` parameter), so a leaked URL cannot be replayed by another
account against a book that account cannot see.

The TTL (``asset_url_ttl_seconds``, default 1h) is longer than the attachment
download TTL because a reading session outlives a single download.
"""

from __future__ import annotations

from urllib.parse import urlencode

from app.core.config import get_settings
from app.core.security import sign_url_payload, verify_url_signature

__all__ = ["build_asset_url", "verify_asset_url"]


def build_asset_url(*, slug: str, path: str, resource_key: str, user_id: str) -> str:
    """Build a reusable signed URL for one in-book picture.

    Args:
        slug: the space identifier (URL path segment).
        path: the asset's vault-relative ``Node.path`` (query parameter).
        resource_key: the storage key (``{space_id}/{path}``) the signature covers.
        user_id: id of the user the URL is issued to.

    Returns:
        str: a relative ``/api/v1/spaces/{slug}/asset?...`` URL an ``<img>`` can
        load directly. The ``key`` parameter carries the signed storage key so
        the endpoint can verify the signature without re-deriving it from a
        possibly-renamed path.
    """
    cfg = get_settings()
    params = sign_url_payload(
        resource_key,
        user_id=user_id,
        ttl_seconds=cfg.asset_url_ttl_seconds,
        # A fixed, non-secret nonce label: this mechanism is deliberately NOT
        # single-use, so there is nothing to consume. The signature still binds
        # key+user+expiry, which is what authorises the request.
        nonce="img",
        settings=cfg,
    )
    query = urlencode({"path": path, "key": resource_key, **params})
    return f"/api/v1/spaces/{slug}/asset?{query}"


def verify_asset_url(
    *, resource_key: str, expires: int, user_id: str, signature: str
) -> tuple[bool, str]:
    """Validate a reusable picture signature (expiry + HMAC, no nonce consumption).

    Args:
        resource_key: the storage key from the ``key`` parameter.
        expires: unix timestamp from ``e``.
        user_id: from ``u``.
        signature: from ``s``.

    Returns:
        tuple[bool, str]: ``(ok, reason)``; reason is "" on success, else
        "expired" / "tampered" / "malformed".
    """
    return verify_url_signature(
        resource_key,
        expires=expires,
        user_id=user_id,
        nonce="img",
        signature=signature,
    )
