"""Request body size limits (F6).

nginx caps bodies at the edge, but the API must also defend itself:
during development there is no nginx in front, and a misconfigured or
bypassed proxy would otherwise let an unbounded upload reach the
application. Reading only ``Content-Length`` keeps this O(1) -- the body
is never buffered here, the endpoint's own reader enforces the streaming
limit for chunked requests.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.core.config import Settings, get_settings
from app.core.errors import ErrorCode
from app.core.trace import get_trace_id

__all__ = ["BodyLimitMiddleware"]

logger = logging.getLogger("kbsite.body_limit")

# Prefixes allowed to carry large payloads. Everything else gets the
# small default cap, so a bug or an attack cannot smuggle a 200 MB body
# through an ordinary JSON endpoint.
_UPLOAD_PREFIXES: tuple[str, ...] = (
    "/api/v1/notes/images",  # 端点自己限 5 MB
    "/api/v1/admin/imports",
    "/api/v1/admin/assets",
    # v1.6 需求7：自建库 PDF 上传原来吃 1MB 默认帽 → 413。端点自身仍按
    # selfbuild_max_upload_mb 校验真实大小，这里只放行到统一上传上限。
    "/api/v1/self-build",
)


class BodyLimitMiddleware(BaseHTTPMiddleware):
    """Reject over-sized requests before the handler reads the body."""

    def __init__(self, app: object, settings: Settings | None = None) -> None:
        """Pre-compute the two byte caps from configuration.

        Args:
            app: ASGI application.
            settings: configuration override.
        """
        super().__init__(app)  # type: ignore[arg-type]
        cfg = settings or get_settings()
        self._default_limit = cfg.max_body_bytes
        self._upload_limit = cfg.max_upload_bytes

    def _limit_for(self, path: str) -> int:
        """Pick the byte cap that applies to a path.

        Args:
            path: request path.

        Returns:
            int: maximum allowed body size in bytes.
        """
        for prefix in _UPLOAD_PREFIXES:
            if path.startswith(prefix):
                return self._upload_limit
        return self._default_limit

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        """Enforce the cap using the declared Content-Length.

        A request without Content-Length (chunked transfer) is allowed
        through here; the endpoint's streaming reader applies the same
        cap incrementally, so the total is still bounded.

        Args:
            request: incoming request.
            call_next: downstream handler.

        Returns:
            Response: the downstream response, or a 413 when too large.
        """
        raw_length = request.headers.get("content-length")
        if raw_length is not None:
            try:
                length = int(raw_length)
            except ValueError:
                length = -1
            limit = self._limit_for(request.url.path)
            if length > limit:
                logger.warning(
                    "body_too_large path=%s declared=%s limit=%s",
                    request.url.path,
                    length,
                    limit,
                )
                return JSONResponse(
                    status_code=413,
                    content={
                        "code": ErrorCode.PAYLOAD_TOO_LARGE,
                        "msg": f"请求内容过大，单个文件不得超过 {limit // (1024 * 1024)} MB",
                        "trace_id": get_trace_id(),
                    },
                )
        return await call_next(request)


Handler = Callable[[Request], Awaitable[Response]]
