"""Structured logging.

Emits one JSON object per line so logs can be shipped to any collector
and filtered on fields instead of grepping free text. Every record
carries the request ``trace_id`` and, when authenticated, the acting
``user_id`` -- pulled from the contextvars set by the trace middleware,
so handlers never have to pass them around manually.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any, Final

from app.core.trace import get_actor, get_trace_id

__all__ = ["JsonFormatter", "TraceContextFilter", "get_logger", "setup_logging"]

_RESERVED: Final[frozenset[str]] = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "taskName",
        "message",
        "asctime",
        "trace_id",
        "user_id",
    }
)


class TraceContextFilter(logging.Filter):
    """Stamp the live trace_id / user_id onto every record.

    A filter is used instead of relying on ``Formatter(defaults=...)``
    because those defaults are static: they would render ``trace_id`` as
    ``"-"`` on every line regardless of the request, defeating the whole
    point of correlating a browser error with the server log. The filter
    reads the contextvars at emit time, so text and JSON formatters both
    see the real values.

    Records that already carry an explicit ``trace_id`` (e.g. from a
    background task that set one) are left untouched.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Attach trace context to a record.

        Args:
            record: the log record being emitted.

        Returns:
            bool: always True; this filter only enriches, never drops.
        """
        if not hasattr(record, "trace_id"):
            record.trace_id = get_trace_id()
        if not hasattr(record, "user_id"):
            record.user_id = get_actor()
        return True


class JsonFormatter(logging.Formatter):
    """Render log records as single-line JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        """Format one record.

        Args:
            record: the log record.

        Returns:
            str: a JSON line, never containing a literal newline.
        """
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "trace_id": get_trace_id(),
            "user_id": get_actor(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        if record.stack_info:
            payload["stack"] = self.formatStack(record.stack_info)
        # Surface any extra= kwargs (e.g. path, status, duration_ms)
        # without letting them collide with the standard fields.
        for key, value in record.__dict__.items():
            if key in _RESERVED or key in payload or key.startswith("_"):
                continue
            try:
                json.dumps(value, default=str)
                payload[key] = value
            except (TypeError, ValueError):
                payload[key] = str(value)
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(level: str = "INFO", *, as_json: bool = True) -> None:
    """Configure root logging for the process.

    Idempotent: re-running replaces the handler rather than stacking
    duplicates, which would otherwise double every log line after a
    reload.

    Args:
        level: level name, e.g. ``"INFO"`` / ``"DEBUG"``.
        as_json: emit JSON when True, human-readable text when False
            (handy for local ``dev.ps1 logs``).
    """
    root = logging.getLogger()
    root.setLevel(level.upper())
    for handler in list(root.handlers):
        root.removeHandler(handler)

    stream = logging.StreamHandler(sys.stdout)
    # One filter on the handler feeds trace_id/user_id to BOTH formatters,
    # so the text mode used for local `dev.ps1 logs` shows the same real
    # trace id the client received in X-Request-Id.
    stream.addFilter(TraceContextFilter())
    if as_json:
        stream.setFormatter(JsonFormatter())
    else:
        stream.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)-7s %(name)s "
                "[trace=%(trace_id)s user=%(user_id)s] %(message)s"
            )
        )
    root.addHandler(stream)

    # Quieten chatty third-party loggers.
    for noisy in ("uvicorn.access", "sqlalchemy.engine", "celery", "asyncio", "httpx"):
        logging.getLogger(noisy).setLevel(max(root.level, logging.WARNING))
    # SQLAlchemy echoes SQL at INFO when DB_ECHO is on; keep its own
    # logger honouring that choice instead of being clamped above.
    if logging.getLogger("sqlalchemy.engine").isEnabledFor(logging.INFO):
        logging.getLogger("sqlalchemy.engine").setLevel(logging.INFO)


def get_logger(name: str) -> logging.Logger:
    """Return a namespaced logger.

    Args:
        name: logger name, conventionally ``"kbsite.<area>"``.

    Returns:
        logging.Logger: configured logger.
    """
    return logging.getLogger(name)
