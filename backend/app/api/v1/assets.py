"""Asset download with signed-URL validation.

Two endpoints:

* ``POST /assets/sign`` — issue a signed URL for an attachment the user is
  entitled to download.  The signed URL embeds the user's id, a nonce and
  an HMAC so it cannot be forged or replayed.
* ``GET /assets/download`` — serve the attachment after validating the
  signature and consuming the nonce.  This endpoint does NOT require an
  Authorization header; the signature IS the authorization.

Why signed URLs instead of session-based downloads:

The frontend renders markdown that may contain dozens of image references.
Each image fetch would need a full JWT validation round-trip if we used
session auth.  Signed URLs let the BROWSER CACHE those images (nginx passes
the cache headers through), and the single-use nonce prevents a leaked URL
from being shared indefinitely.

Note that the requests still reach this application. An earlier version of this
docstring claimed nginx serves them "without hitting the Python worker at all"
-- it does not, and the deployment says so explicitly:
``deploy/nginx/templates/app.conf.template`` returns **403** for the attachments
location by design (F1: attachments must never be reachable as static files), and
``POST /assets/sign`` builds URLs pointing at ``/api/v1/assets/download`` below.
Believing the old claim is how this endpoint ended up reading whole files into
memory: if nginx were really doing the serving, Python's memory use would be
irrelevant. It is not irrelevant, so the endpoint streams from disk instead.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from fastapi import APIRouter, Query, Response
from fastapi.responses import FileResponse

from app.api.deps import CurrentUser
from app.core.deps import DbSession
from app.core.errors import ErrorCode, NotFound
from app.schemas.common import ok
from app.schemas.import_schema import SignedUrlOut
from app.services import signed_url_service

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.assets")

router = APIRouter(prefix="/assets", tags=["assets"])

#: Longest filename kept in a download header. Long enough for any real document
#: name, short enough that a crafted key cannot inflate the response header past
#: what proxies and browsers will accept.
_MAX_FILENAME: Final[int] = 200


def _safe_filename(name: str) -> str:
    r"""Reduce a storage key's last segment to a header-safe display name.

    The filename comes from the ``key`` query parameter, which the CALLER supplies
    -- ``POST /assets/sign`` accepts any ``resource_key`` string. It is then
    interpolated into ``Content-Disposition``. A key containing a double quote
    ends the quoted-string early; one containing a CR/LF injects additional
    headers. Neither requires a valid file to exist, so this cannot be left to
    "filenames on disk are well behaved".

    What is stripped and why:

    * ``"`` and ``\\`` -- would terminate or escape the quoted-string, letting the
      rest of the value be parsed as header syntax.
    * control characters including CR/LF -- header injection.
    * any ``/`` -- the name is only ever the LAST path segment, and keeping a
      separator would make a browser treat it as a subdirectory on save.

    This constrains the DISPLAYED name only. The storage key used to locate the
    file is untouched, so a legitimately odd key still resolves; it just gets a
    plain name in the download dialog.

    Args:
        name: the raw last segment of the storage key.

    Returns:
        str: a name safe to embed in a quoted header value. Falls back to
        ``attachment`` when nothing usable remains, because an empty filename
        makes some browsers guess one from the URL -- which here is a signed URL
        full of query parameters.
    """
    cleaned = "".join(
        char for char in name if char not in ('"', "\\", "/", "\r", "\n") and char.isprintable()
    ).strip()
    return cleaned[:_MAX_FILENAME] or "attachment"


@router.post("/sign", summary="签发附件签名 URL")
async def sign_asset_url(
    body: dict[str, str],
    session: DbSession,
    current: CurrentUser,
) -> dict[str, Any]:
    """Issue a signed download URL for an attachment.

    Args:
        body: must contain ``resource_key`` (the storage path).
        session: database session.
        current: authenticated user.

    Returns:
        dict[str, Any]: ``ok`` envelope with :class:`SignedUrlOut`.
    """
    resource_key = body.get("resource_key", "")
    if not resource_key:
        raise NotFound("缺少 resource_key", code=ErrorCode.ASSET_NOT_FOUND)

    params = await signed_url_service.issue_signed_url(
        resource_key,
        user_id=str(current.user_id),
    )
    expires_at = int(params["e"])
    # Build the download URL.
    url = (
        f"/api/v1/assets/download?key={resource_key}"
        f"&e={params['e']}&u={params['u']}"
        f"&n={params['n']}&s={params['s']}"
    )
    return ok(SignedUrlOut(url=url, expires_at=expires_at).model_dump())


@router.get("/download", summary="下载附件（校验签名）")
async def download_asset(
    key: str = Query(..., description="storage key"),
    e: int = Query(..., description="expiry timestamp"),
    u: str = Query(..., description="user id"),
    n: str = Query(..., description="nonce"),
    s: str = Query(..., description="signature"),
) -> Response:
    """Serve an attachment after validating the signed URL.

    This endpoint does not require an Authorization header; the signature
    parameters ARE the authorization.

    Args:
        key: storage key.
        e: expiry timestamp.
        u: user id.
        n: nonce.
        s: HMAC signature.

    Returns:
        Response: the file bytes with appropriate content type.

    Raises:
        Forbidden: when the signature is invalid, expired or already consumed.
    """
    await signed_url_service.validate_signed_url(
        key,
        expires=e,
        user_id=u,
        nonce=n,
        signature=s,
    )

    from app.services.storage import get_storage

    storage = get_storage()
    filename = _safe_filename(key.rsplit("/", 1)[-1])

    # PREFER A PATH OVER BYTES.
    #
    # `get()` returns the whole file as bytes, and attachments run up to
    # max_upload_mb (200 by default). That is 200MB resident in this worker for
    # the duration of ONE download, multiplied by however many are in flight --
    # on a 2GB host, two concurrent attachment downloads can have the container
    # OOM-killed, surfacing as an unexplained 502. FileResponse streams from disk
    # in chunks, so the resident cost is the chunk size regardless of file size,
    # and it can still declare Content-Length (a generator response cannot, which
    # would leave every download with an indeterminate progress bar).
    path = await storage.local_path(key)
    if path is not None:
        try:
            return FileResponse(
                path,
                media_type="application/octet-stream",
                filename=filename,
            )
        except RuntimeError:
            # Starlette raises RuntimeError (not FileNotFoundError) when the file
            # vanished between the local_path check and this open. That race is
            # real: an operator can delete a node while a reader is downloading
            # its attachment. Reporting "not found" is the truthful answer, and it
            # is what the fallback below would have produced anyway.
            raise NotFound("附件不存在", code=ErrorCode.ASSET_NOT_FOUND) from None

    # No local filesystem to stream from (an object-store backend). Fall back to
    # the in-memory read: for such a backend the bytes cross the network anyway,
    # and this preserves the pre-existing behaviour rather than failing.
    try:
        data = await storage.get(key)
    except FileNotFoundError:
        raise NotFound("附件不存在", code=ErrorCode.ASSET_NOT_FOUND) from None

    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
