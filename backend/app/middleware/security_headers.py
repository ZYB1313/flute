"""Security response headers (F6).

Set by the application rather than only by nginx for two reasons:

* During development the API is reached directly on :8000 with no nginx
  in front, so nginx-only headers would not exist at all locally.
* The Content-Security-Policy depends on runtime site config (a custom
  logo origin, share pages, inline styles emitted by KaTeX/Mermaid),
  which nginx cannot know about.

Where nginx also sets a header, the values are identical, so the
duplicated header is harmless. nginx is configured to NOT send CSP or
HSTS precisely to avoid two different values being combined by the
browser into their intersection -- see
deploy/nginx/snippets/security-headers.conf.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.core.config import Settings, get_settings

__all__ = ["SecurityHeadersMiddleware", "build_csp"]

# KaTeX injects <style> and Mermaid renders inline SVG, both of which
# need 'unsafe-inline' for styles. Scripts stay strict: no inline script,
# no eval. This is the realistic floor for a Markdown renderer that
# supports math and diagrams.
_CSP_BASE: list[tuple[str, list[str]]] = [
    ("default-src", ["'self'"]),
    ("script-src", ["'self'"]),
    ("style-src", ["'self'", "'unsafe-inline'"]),
    ("font-src", ["'self'", "data:"]),
    ("img-src", ["'self'", "data:", "blob:"]),
    ("media-src", ["'self'", "blob:"]),
    ("connect-src", ["'self'"]),
    ("frame-ancestors", ["'self'"]),
    ("base-uri", ["'self'"]),
    ("form-action", ["'self'"]),
    ("object-src", ["'none'"]),
    ("frame-src", ["'self'", "blob:"]),
    ("worker-src", ["'self'", "blob:"]),
]


def build_csp(settings: Settings | None = None) -> str:
    """Assemble the Content-Security-Policy header value.

    Args:
        settings: configuration override.

    Returns:
        str: a semicolon-joined policy string.
    """
    cfg = settings or get_settings()
    directives: list[str] = []
    extra_scripts = [s.strip() for s in cfg.csp_extra_script_src.split() if s.strip()]
    for name, values in _CSP_BASE:
        parts = list(values)
        if name == "script-src" and extra_scripts:
            parts.extend(extra_scripts)
        if name == "img-src" and cfg.site_logo_url.startswith("http"):
            # A remotely hosted logo must be fetchable without opening up
            # img-src to all of https:.
            origin = "/".join(cfg.site_logo_url.split("/")[:3])
            if origin not in parts:
                parts.append(origin)
        directives.append(f"{name} {' '.join(parts)}")
    # NOTE: `upgrade-insecure-requests` is deliberately NOT emitted. It
    # would rewrite every http:// subresource to https://, which breaks
    # local development outright and is wrong behind a terminating proxy
    # that already presents https to the browser.
    return "; ".join(directives)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach security headers to every response, including errors."""

    def __init__(self, app: object, settings: Settings | None = None) -> None:
        """Store configuration and pre-render the static header set.

        Args:
            app: ASGI application.
            settings: configuration override.
        """
        super().__init__(app)  # type: ignore[arg-type]
        cfg = settings or get_settings()
        self._csp = build_csp(cfg)
        self._csp_report_only = cfg.csp_report_only
        self._hsts_enabled = cfg.hsts_enabled
        self._hsts_max_age = cfg.hsts_max_age
        self._is_production = cfg.is_production

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        """Add headers to the downstream response.

        Headers are applied with ``setdefault`` semantics so a handler
        that deliberately sets one (e.g. a share page overriding CSP)
        keeps its own value.

        Args:
            request: incoming request.
            call_next: downstream handler.

        Returns:
            Response: the response with security headers attached.
        """
        response = await call_next(request)
        headers = response.headers

        csp_name = "Content-Security-Policy"
        if self._csp_report_only:
            csp_name = "Content-Security-Policy-Report-Only"
        if csp_name not in headers:
            headers[csp_name] = self._csp

        if "X-Content-Type-Options" not in headers:
            headers["X-Content-Type-Options"] = "nosniff"
        if "X-Frame-Options" not in headers:
            # frame-ancestors in the CSP is the modern equivalent; this
            # header keeps older browsers covered.
            headers["X-Frame-Options"] = "SAMEORIGIN"
        if "Referrer-Policy" not in headers:
            headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if "Permissions-Policy" not in headers:
            headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
        if "Cross-Origin-Opener-Policy" not in headers:
            headers["Cross-Origin-Opener-Policy"] = "same-origin"

        # HSTS over plain HTTP is meaningless and browsers ignore it, so
        # only emit it for https requests, and only once the operator has
        # turned it on. Default max-age is deliberately small (300s) --
        # see deploy/nginx/templates/app.conf.template for why a large
        # value is dangerous before the certificate workflow is proven.
        hsts_absent = "Strict-Transport-Security" not in headers
        if self._hsts_enabled and request.url.scheme == "https" and hsts_absent:
            headers["Strict-Transport-Security"] = f"max-age={self._hsts_max_age}"

        if self._is_production and "Server" in headers:
            # Starlette's MutableHeaders has no .pop(); del is the
            # supported removal. uvicorn already suppresses this header,
            # so this is a belt-and-braces measure for other servers.
            del headers["Server"]
        return response


Handler = Callable[[Request], Awaitable[Response]]
