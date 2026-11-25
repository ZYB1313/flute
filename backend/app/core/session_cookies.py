"""Session cookies: where the refresh token lives, and how it is set and read.

WHY THIS MODULE EXISTS
----------------------
Both front-ends used to keep the refresh token in ``localStorage``. Anything in
localStorage is readable by any script on the page, so a single XSS -- a
malicious paste into rendered markdown, a compromised dependency -- turned into a
*permanent* session theft: the attacker reads the refresh token, sends it home,
and can mint fresh access tokens for the next seven days, long after the XSS is
gone.

Moving the refresh token into an HttpOnly cookie does not make XSS harmless, but
it changes what XSS is worth. Script still cannot READ the cookie; it can only
cause the browser to send it, so an attacker is limited to acting *within* the
victim's live session rather than taking the session away for later. The access
token is not persisted by the browser at all -- the client holds it in memory and
re-obtains it from the cookie after a reload.

WHAT THIS MODULE DOES NOT DO
----------------------------
It does not decide WHO may refresh. That stays in
:func:`app.services.auth.refresh_session`, which validates the token's signature,
audience, backing session row and idle budget exactly as before. This module only
moves the token between the wire and the response headers. Keeping the two apart
means the cookie change cannot silently weaken any of those checks.

CSRF
----
There is no CSRF token, and that is a deliberate decision rather than an
omission. ``SameSite`` is what provides the protection:

* the console cookie is ``Strict``, so no cross-site request carries it at all;
* the reader cookie is ``Lax``, which permits the cookie on a top-level GET
  navigation (so a share link opened from a chat app still works) but NOT on a
  cross-site POST -- and every state-changing endpoint here is a POST.

Both refresh and logout are POST, so a cross-site form or ``fetch`` cannot ride
the cookie. Adding a synchroniser token on top would defend against a scenario
SameSite already closes, at the cost of a second piece of state to keep in sync.
"""

from __future__ import annotations

import logging
from typing import Final

from fastapi import Request, Response

from app.core.config import Settings, get_settings

__all__ = [
    "clear_refresh_cookie",
    "read_refresh_cookie",
    "set_refresh_cookie",
]

logger = logging.getLogger("kbsite.session_cookies")

#: Cookie lifetime in seconds. Derived from the refresh token's own TTL at call
#: time rather than hardcoded, because the two must agree: a cookie that outlives
#: the token is dead weight the browser keeps sending, and one that expires first
#: signs the user out early while the server still considers them valid.
_SECONDS_PER_DAY: Final[int] = 86_400


def _forwarded_proto(request: Request | None) -> str | None:
    """The browser-hop scheme nginx reports, or None without a request.

    Args:
        request: the incoming request, when one is available.

    Returns:
        str | None: ``X-Forwarded-Proto`` (``http``/``https``). nginx sets it on
        every proxied location; a direct-to-app call (tests, scripts) has none.
    """
    if request is None:
        return None
    return request.headers.get("x-forwarded-proto")


def _max_age_seconds(cfg: Settings) -> int:
    """The cookie's max age, matching the refresh token's lifetime.

    Args:
        cfg: settings, for ``refresh_token_ttl_days``.

    Returns:
        int: seconds. Never negative or zero: a non-positive Max-Age tells the
        browser to delete the cookie immediately, which would make every login
        set a cookie and then remove it.
    """
    return max(1, cfg.refresh_token_ttl_days * _SECONDS_PER_DAY)


def set_refresh_cookie(
    response: Response,
    *,
    refresh_token: str,
    audience: str,
    settings: Settings | None = None,
    request: Request | None = None,
) -> None:
    """Attach the refresh token as an HttpOnly cookie for one audience.

    Args:
        response: the outgoing response, mutated in place.
        refresh_token: the raw refresh token. It is stored hashed in the database
            and this is the only moment it exists in cleartext on the wire.
        audience: ``kb-site-admin`` or ``kb-site-user``. Selects the cookie name
            and the SameSite policy, so the two sessions cannot overwrite each
            other -- an operator who is also a reader keeps both.
        settings: configuration override.
        request: the incoming request, used to read ``X-Forwarded-Proto`` so the
            ``Secure`` attribute follows the browser's real scheme. Pass it on
            every login/refresh path; without it the auto rule falls back to
            insecure, which is safe on HTTP but would under-protect a TLS hop.
    """
    cfg = settings or get_settings()
    response.set_cookie(
        key=cfg.cookie_name_for(audience),
        value=refresh_token,
        max_age=_max_age_seconds(cfg),
        path=cfg.session_cookie_path,
        # HttpOnly is the entire point: without it, script on the page can read
        # the token and the move to a cookie bought nothing.
        httponly=True,
        # Follows the browser's actual scheme (X-Forwarded-Proto), never
        # hardcoded True and never inferred from APP_ENV alone. A Secure cookie
        # is not sent over plain HTTP, and this site serves HTTP until an
        # operator installs a certificate -- the old "production => secure"
        # rule made the browser drop the cookie on every HTTPS-less deployment,
        # with a failure ("signed in, then signed out on reload") that points
        # nowhere near its cause.
        secure=cfg.cookie_secure_for(_forwarded_proto(request)),
        samesite=cfg.cookie_samesite_for(audience),
    )


def clear_refresh_cookie(
    response: Response,
    *,
    audience: str,
    settings: Settings | None = None,
    request: Request | None = None,
) -> None:
    """Delete one audience's refresh cookie.

    Args:
        response: the outgoing response, mutated in place.
        audience: which session's cookie to remove. Only that one is touched, so
            signing out of the console leaves a reader session in the same browser
            intact.
        settings: configuration override.
        request: the incoming request, for the same scheme-aware ``Secure``
            resolution :func:`set_refresh_cookie` uses.

    Notes:
        ``path`` and ``samesite`` must match what :func:`set_refresh_cookie` used.
        A browser identifies a cookie by name AND path AND domain, so deleting
        with a different path silently does nothing -- the cookie survives sign-out
        and the next page load resumes a session the server believes is over.
        ``secure`` is passed for the same reason: some browsers treat it as part
        of the identity when removing.
    """
    cfg = settings or get_settings()
    response.delete_cookie(
        key=cfg.cookie_name_for(audience),
        path=cfg.session_cookie_path,
        secure=cfg.cookie_secure_for(_forwarded_proto(request)),
        samesite=cfg.cookie_samesite_for(audience),
    )


def read_refresh_cookie(
    request: Request,
    *,
    audience: str,
    settings: Settings | None = None,
) -> str | None:
    """Read one audience's refresh token off the request, if present.

    Args:
        request: the incoming request.
        audience: which session's cookie to read. Reading only the cookie for the
            audience being served is what keeps the two sessions from being
            interchangeable: an admin-audience refresh cannot be presented as a
            reader cookie, and the audience claim inside the token is verified
            downstream regardless.
        settings: configuration override.

    Returns:
        str | None: the raw token, or None when the cookie is absent or empty.
    """
    cfg = settings or get_settings()
    value = request.cookies.get(cfg.cookie_name_for(audience))
    if not value:
        return None
    return value
