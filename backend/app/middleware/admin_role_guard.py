"""Middleware-level role guard for the admin console (I7 / I8).

I7 requires the guard to be **middleware-level**, not a per-handler check:
"role 不为 admin 一律 403，不得只在单个 handler 里判". The reason is structural.
Every ``/admin/*`` handler currently declares ``CurrentAdmin``, so today the rule
holds -- but it holds because forty-odd handlers each remember to declare it. The
first route added without that annotation is a silent hole in the highest-value
surface on the site, and nothing in the code would flag it. A prefix guard makes
the property true by construction instead of by repetition.

It is defence in depth, NOT a replacement for ``CurrentAdmin``:

* **This middleware** answers the coarse question -- does a *verified* token for
  this path belong to an administrator? It verifies the JWT signature but does not
  consult the database, so it costs no query.
* **``CurrentAdmin``** remains the authority. It resolves the session row, checks
  it is live and not revoked, and re-reads ``user.role`` from the database, so a
  role downgrade takes effect immediately even on an unexpired token.

Keeping both is deliberate: the middleware cannot know about session revocation
without a query, and ``CurrentAdmin`` cannot protect a route nobody annotated.

The 401 / 403 split
-------------------
Two different failures must stay distinguishable, and I7 names the second one
specifically:

* **no credentials → 401** ("not authenticated"). This middleware passes the
  request through so ``CurrentAdmin`` produces it. That preserves the existing
  contract ``tests/test_api_admin_and_public.py`` pins, and keeps ONE place that
  owns the missing-token case.
* **verified non-admin credentials → 403** ("authenticated, not allowed"). This is
  I7's mandated answer, and it is also what the frontend needs: ``adminClient.ts``
  treats 401 as "the console session ended" and signs the operator out, so
  answering 401 here would log out a reader who never had a console session.

Anything this middleware cannot verify -- a missing header, an unparsable token, a
bad signature, an unknown audience -- is passed through rather than rejected. The
handler then answers 401, which is the honest response and avoids two layers
racing to invent different messages for the same malformed input.

Why pure ASGI rather than ``BaseHTTPMiddleware``
------------------------------------------------
Every other middleware in this project subclasses ``BaseHTTPMiddleware``, and this
one deliberately does not. That base class runs the downstream app in a separate
task and proxies the response back through an in-memory stream, which is exactly
the shape that buffers a streaming response. The AI gateway is the next stage and
A1 requires SSE to be forwarded chunk by chunk with no whole-body buffering;
adding another proxy layer right before it would be compounding a known Starlette
limitation for no benefit.

This guard never needs to modify a response -- it either short-circuits with a 403
of its own or passes ``send`` through untouched. So it is written as a plain ASGI
callable: allowed requests pay nothing, and an SSE stream is not relayed through
an extra hop.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, Final

from fastapi.responses import JSONResponse
from jose import JWTError, jwt
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.config import Settings, get_settings
from app.core.errors import ErrorCode
from app.core.trace import get_trace_id

__all__ = ["AdminRoleGuardMiddleware"]

logger = logging.getLogger("kbsite.admin_role_guard")

#: Preflight requests carry no credentials and must never be answered 403, or a
#: browser would report a CORS failure instead of the real problem.
_SKIP_METHODS: Final[frozenset[str]] = frozenset({"OPTIONS", "HEAD"})

#: The claim that carries the account's role. Written into every access token by
#: ``create_access_token``; read here only AFTER the signature is verified, so an
#: attacker cannot set it.
_ROLE_CLAIM: Final[str] = "role"

#: ``aud`` values this guard knows how to verify. A token naming anything else is
#: not ours and is passed through for the handler to reject with 401.
_AUDIENCE_CLAIM: Final[str] = "aud"


class AdminRoleGuardMiddleware:
    """Refuse ``/api/v1/admin/*`` to any verified non-administrator (I7).

    A pure ASGI callable rather than a ``BaseHTTPMiddleware`` subclass -- see the
    module docstring for why that distinction matters for the SSE gateway.
    """

    def __init__(self, app: ASGIApp, settings: Settings | None = None) -> None:
        """Pre-compute the guarded prefix and the verification material.

        Args:
            app: the downstream ASGI application.
            settings: configuration override.
        """
        self._app = app
        cfg = settings or get_settings()
        # Built from api_prefix rather than hard-coded: I8 fixes the *shape*
        # ("/api/admin/* versus /api/*"), and the concrete prefix is a setting.
        self._admin_prefix = f"{cfg.api_prefix.rstrip('/')}/admin"
        self._known_audiences = frozenset({cfg.jwt_audience_user, cfg.jwt_audience_admin})
        self._algorithm = cfg.jwt_algorithm
        self._secret_key = cfg.secret_key
        self._issuer = cfg.jwt_issuer

    def _is_guarded(self, path: str) -> bool:
        """Whether a path falls under the admin API prefix.

        Matching is on a path SEGMENT boundary, not a bare substring. ``/admin``
        as a prefix of ``/administrator-notes`` must not be guarded, or an
        unrelated reader route would start demanding an admin token.

        Note that the admin *login* endpoint is deliberately outside this prefix
        (it lives at ``/auth/admin/login``), because it is the endpoint that
        establishes admin identity and therefore cannot require it.

        Args:
            path: the request path.

        Returns:
            bool: True when the admin role rule applies.
        """
        if not path.startswith(self._admin_prefix):
            return False
        rest = path[len(self._admin_prefix) :]
        return rest == "" or rest.startswith("/")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Enforce the admin role for guarded HTTP requests.

        Args:
            scope: the ASGI scope.
            receive: downstream receive channel.
            send: downstream send channel, passed through untouched when allowed.
        """
        if scope["type"] != "http":
            # Websocket and lifespan events carry no bearer token and are not
            # routed here; forwarding them is the only correct behaviour.
            await self._app(scope, receive, send)
            return

        method = str(scope.get("method", ""))
        path = str(scope.get("path", ""))
        if method in _SKIP_METHODS or not self._is_guarded(path):
            await self._app(scope, receive, send)
            return

        role = self._verified_role(scope)
        if role is not None and role != "admin":
            client = scope.get("client")
            # Logged with the path but never with the token: the token is a
            # bearer credential, and the log is rotated to disk (J3).
            logger.warning(
                "admin_route_refused role=%s path=%s ip=%s",
                role,
                path,
                client[0] if client else "-",
            )
            response = JSONResponse(
                status_code=403,
                content={
                    "code": ErrorCode.FORBIDDEN,
                    "msg": "没有访问后台的权限",
                    "trace_id": get_trace_id(),
                },
                headers={"WWW-Authenticate": "Bearer"},
                media_type="application/json; charset=utf-8",
            )
            await response(scope, receive, send)
            return
        await self._app(scope, receive, send)

    def _verified_role(self, scope: Scope) -> str | None:
        """Return the role claim of a SIGNATURE-VERIFIED token, else None.

        The verification is the whole point. Reading ``role`` from an unverified
        payload would make this guard decorative: anyone could mint a token
        claiming ``role=admin`` with any key. ``jwt.decode`` checks the signature,
        expiry and issuer, so the claim is only trusted once it provably came from
        this server.

        The audience is read unverified first, purely to choose which of the two
        known audiences to verify against -- the verified decode then requires that
        same audience under a correct signature, so a forged ``aud`` cannot help an
        attacker. This mirrors ``_audience_from_refresh`` in the auth service.

        Args:
            scope: the ASGI scope, whose ``headers`` carry the bearer token.

        Returns:
            str | None: the role, or None when the token is absent, malformed,
            forged, expired, or names an unknown audience. None means "this layer
            has no opinion", and the handler's ``CurrentAdmin`` then answers 401.
        """
        token = _bearer_token(scope)
        if token is None:
            return None

        try:
            unverified: dict[str, Any] = jwt.get_unverified_claims(token)
        except JWTError:
            return None
        audience = unverified.get(_AUDIENCE_CLAIM)
        if not isinstance(audience, str) or audience not in self._known_audiences:
            return None

        try:
            claims = jwt.decode(
                token,
                self._secret_key,
                algorithms=[self._algorithm],
                audience=audience,
                issuer=self._issuer,
            )
        except JWTError:
            return None

        role = claims.get(_ROLE_CLAIM)
        return role if isinstance(role, str) else None


def _bearer_token(scope: Scope) -> str | None:
    """Extract a bearer token from raw ASGI headers.

    Args:
        scope: the ASGI scope.

    Returns:
        str | None: the token, or None when the header is absent or malformed.
    """
    for key, value in scope.get("headers", []):
        if key != b"authorization":
            continue
        try:
            header = value.decode("latin-1")
        except (UnicodeDecodeError, AttributeError):
            return None
        parts = header.split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return None
        token = parts[1].strip()
        return token or None
    return None


Handler = Callable[[Scope, Receive, Send], Awaitable[None]]
