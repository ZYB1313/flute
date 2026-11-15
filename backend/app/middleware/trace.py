"""Trace-id middleware.

Establishes one identifier per request and makes it available to logs
(via contextvars) and to the client (via the ``X-Request-Id`` response
header). nginx forwards its own ``$request_id`` when present, so a single
value spans the proxy and the application.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.core.trace import TRACE_HEADER, get_trace_id, new_trace_id, set_trace_id, use_trace_id

__all__ = ["TraceMiddleware"]

# An upstream id is only trusted if it looks like one. Without this
# filter a client could inject a 4 KB header, or one containing a newline,
# and have it echoed back and written into our logs (log injection).
_VALID_TRACE_ID = re.compile(r"^[A-Za-z0-9._-]{8,128}$")


class TraceMiddleware(BaseHTTPMiddleware):
    """Bind a trace id to every request."""

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        """Process one request.

        The contextvar is reset only after ``call_next`` returns, never in
        a ``finally`` before it. Exception handlers registered in
        :mod:`app.core.errors` run *inside* ``call_next`` and call
        ``get_trace_id()`` to stamp the error body; resetting earlier
        would leave every error response with ``trace_id: "-"``, which
        defeats the whole point of having one.

        Args:
            request: incoming request.
            call_next: downstream handler.

        Returns:
            Response: the response, with the trace id header attached.
        """
        supplied = request.headers.get(TRACE_HEADER, "").strip()
        trace_id = supplied if _VALID_TRACE_ID.match(supplied) else new_trace_id()

        # Also stash it on request.state. The contextvar covers everything
        # that runs *inside* this middleware, but Starlette routes a
        # completely unhandled Exception to its ServerErrorMiddleware,
        # which sits OUTSIDE the user middleware stack -- by then the
        # contextvar is gone. Handlers therefore read request.state first
        # and fall back to the contextvar.
        request.state.trace_id = trace_id

        token = set_trace_id(trace_id)
        try:
            response = await call_next(request)
            response.headers[TRACE_HEADER] = trace_id
            return response
        finally:
            use_trace_id(token)


def current_trace_id() -> str:
    """Convenience re-export for callers that only need the id.

    Returns:
        str: active trace id or ``"-"``.
    """
    return get_trace_id()


Handler = Callable[[Request], Awaitable[Response]]
