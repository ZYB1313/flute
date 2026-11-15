"""Request-scoped trace identifier.

A trace_id is generated once per request, stored in a contextvar, and
attached to every log record and error response so a browser-side
failure can be located in the server log by a single string.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar, Token
from typing import Final

__all__ = [
    "TRACE_HEADER",
    "current_trace_id",
    "get_actor",
    "get_trace_id",
    "new_trace_id",
    "set_actor",
    "set_trace_id",
    "use_trace_id",
]

TRACE_HEADER: Final[str] = "X-Request-Id"

_trace_id_var: ContextVar[str] = ContextVar("trace_id", default="-")
_user_id_var: ContextVar[str] = ContextVar("trace_user_id", default="-")


def new_trace_id() -> str:
    """Generate a fresh 32-hex trace identifier.

    Returns:
        str: trace id without dashes.
    """
    return uuid.uuid4().hex


def get_trace_id() -> str:
    """Return the trace id bound to the current context.

    Returns:
        str: the active trace id, or ``"-"`` when none is set.
    """
    return _trace_id_var.get()


def set_trace_id(value: str) -> Token[str]:
    """Bind a trace id to the current context.

    Args:
        value: trace id supplied by an upstream proxy or newly generated.

    Returns:
        Token[str]: reset token, pass it back to :func:`use_trace_id`.
    """
    return _trace_id_var.set(value or new_trace_id())


def use_trace_id(token: Token[str]) -> None:
    """Restore the previous trace id.

    Args:
        token: token returned by :func:`set_trace_id`.
    """
    _trace_id_var.reset(token)


def current_trace_id() -> str:
    """Alias of :func:`get_trace_id` for readability in handlers.

    Returns:
        str: the active trace id.
    """
    return _trace_id_var.get()


def set_actor(user_id: str | int | None) -> Token[str]:
    """Bind the acting user id to the current context for log enrichment.

    Args:
        user_id: authenticated user id, or None for anonymous requests.

    Returns:
        Token[str]: reset token.
    """
    return _user_id_var.set("-" if user_id is None else str(user_id))


def get_actor() -> str:
    """Return the acting user id bound to the current context.

    Returns:
        str: user id, or ``"-"`` when anonymous.
    """
    return _user_id_var.get()
