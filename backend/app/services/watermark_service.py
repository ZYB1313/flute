"""Server-side watermark parameter generation (F3).

The frontend renders a translucent canvas overlay using parameters
supplied by the API. This module computes those parameters from the
current user's identity and the site configuration.

Why server-side rather than client-computed:

* The email tail and user fingerprint are derived from authenticated
  identity. A client-side computation would trust the browser, which is
  exactly the threat model watermarks defend against.
* The template string lives in :class:`app.core.config.Settings`, so an
  admin can change it without deploying new frontend code.
* Export and share pages need a static watermark baked into the HTML;
  that text must be generated server-side regardless.

The watermark is a **deterrent**, not a cryptographic seal. A determined
attacker can remove it from the DOM. Its value is attribution: a leaked
screenshot carries enough information to identify the leaker, which is
what makes leaks traceable and therefore less likely.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from app.core.config import Settings, get_settings
from app.core.security import email_tail, user_fingerprint

__all__ = [
    "build_watermark_params",
    "build_watermark_text",
]

logger = logging.getLogger("kbsite.watermark")


def build_watermark_params(
    *,
    user_email: str,
    user_id: str | int,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Build the watermark rendering parameters for an authenticated user.

    Returns a dict the frontend uses to draw the canvas overlay. When
    watermarks are disabled in configuration, returns an empty dict so
    the frontend skips rendering entirely.

    Args:
        user_email: the user's email address.
        user_id: the user's primary key.
        settings: optional config override; defaults to process singleton.

    Returns:
        dict[str, Any]: watermark parameters including ``enabled``, ``text``,
        and component parts for custom rendering.
    """
    cfg = settings or get_settings()
    if not cfg.watermark_enabled:
        return {"enabled": False}

    tail = email_tail(user_email)
    today = datetime.now(UTC).date().isoformat()
    fp = user_fingerprint(str(user_id))

    text = cfg.watermark_text_template.format(
        email_tail=tail,
        date=today,
        user_fp=fp,
    )

    return {
        "enabled": True,
        "text": text,
        "email_tail": tail,
        "date": today,
        "user_fp": fp,
    }


def build_watermark_text(
    *,
    user_email: str | None = None,
    user_id: str | int | None = None,
    label: str | None = None,
    settings: Settings | None = None,
) -> str | None:
    """Generate a static watermark string for exports and share pages.

    Unlike the interactive canvas overlay, exports and shares need a fixed
    string baked into the HTML. This function produces that string.

    When no user context is available (e.g. an anonymous share page), the
    watermark falls back to a generic provenance line.

    Args:
        user_email: the viewer's email, if authenticated.
        user_id: the viewer's id, if authenticated.
        label: optional context label (view name, document title).
        settings: optional config override.

    Returns:
        str | None: the watermark text, or None when watermarks are off.
    """
    cfg = settings or get_settings()
    if not cfg.watermark_enabled:
        return None

    if user_email and user_id is not None:
        tail = email_tail(user_email)
        today = datetime.now(UTC).date().isoformat()
        fp = user_fingerprint(str(user_id))
        text = cfg.watermark_text_template.format(
            email_tail=tail,
            date=today,
            user_fp=fp,
        )
    else:
        # Anonymous context: use a generic provenance line.
        text = "来自知识库"

    if label:
        text = f"{text} · {label}"

    return text
