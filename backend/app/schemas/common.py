"""Shared response envelopes and pagination schemas.

Every endpoint returns one of these so the frontend has a single shape to
unwrap: ``{code, msg, data}`` on success, ``{code, msg, trace_id}`` on
failure (the failure half is produced by :mod:`app.core.errors`).
"""

from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["ErrorBody", "HealthBody", "Ok", "Page", "PageMeta", "ok", "page_of"]

T = TypeVar("T")


class _Model(BaseModel):
    """Base with the project-wide Pydantic settings.

    ``populate_by_name`` lets a schema field carry an alias (for a wire
    name that is not a valid Python identifier) while still being
    constructible by field name in Python. ``extra="forbid"`` is set
    per-model where it matters rather than globally, because some request
    bodies legitimately carry unknown keys that must be ignored.
    """

    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class Ok(_Model, Generic[T]):
    """Standard success envelope.

    Attributes:
        code: always ``0``. The frontend checks this rather than the HTTP
            status, because a 200 can still carry a business-level failure.
        msg: human-readable summary.
        data: the payload.
    """

    code: int = 0
    msg: str = "ok"
    data: T | None = None


class PageMeta(_Model):
    """Pagination metadata returned alongside a page of results (G3).

    Attributes:
        page: current 1-based page.
        size: page size actually applied (may be clamped).
        total: total matching rows.
        pages: total page count, at least 1.
    """

    page: int = Field(ge=1)
    size: int = Field(ge=1)
    total: int = Field(ge=0)
    pages: int = Field(ge=1)

    @property
    def has_next(self) -> bool:
        """Whether a further page exists.

        Returns:
            bool: True when ``page`` is below ``pages``.
        """
        return self.page < self.pages

    @property
    def has_prev(self) -> bool:
        """Whether a previous page exists.

        Returns:
            bool: True when ``page`` is above 1.
        """
        return self.page > 1


class Page(_Model, Generic[T]):
    """A page of results plus its metadata.

    Attributes:
        items: the rows for this page.
        meta: pagination metadata.
    """

    items: list[T] = Field(default_factory=list)
    meta: PageMeta


class ErrorBody(_Model):
    """The failure envelope, documented here for OpenAPI completeness.

    Instances are built by :func:`app.core.errors._json_error`, not by
    handlers; this class exists so generated API docs show the error shape.

    Attributes:
        code: business error code, see :class:`app.core.errors.ErrorCode`.
        msg: user-facing message.
        trace_id: correlation id, also sent as ``X-Request-Id``.
    """

    code: int
    msg: str
    trace_id: str


class HealthBody(_Model):
    """Shape of the ``/health`` payload.

    Attributes:
        status: ``ok`` when every dependency is reachable, else ``degraded``.
        service / version / environment: deployment identity.
        dev_mode: echoed so a misconfigured production box is obvious from
            the health response alone.
        uptime_seconds: process age.
        checks: per-dependency probe results.
        access_queue: telemetry queue depth and drop counters.
        startup_error: non-null only if boot validation failed.
    """

    status: str
    service: str
    version: str
    environment: str
    dev_mode: bool
    uptime_seconds: float
    checks: dict[str, str] = Field(default_factory=dict)
    access_queue: dict[str, int] = Field(default_factory=dict)
    startup_error: str | None = None


def ok(data: Any = None, msg: str = "ok") -> dict[str, Any]:
    """Build a success envelope as a plain dict.

    Handlers return this directly; FastAPI serialises it. Using a helper
    instead of constructing ``Ok`` keeps the common case to one call and
    guarantees the ``code: 0`` contract is never forgotten.

    Args:
        data: payload, or None.
        msg: summary message.

    Returns:
        dict[str, Any]: ``{"code": 0, "msg": ..., "data": ...}``.
    """
    return {"code": 0, "msg": msg, "data": data}


def page_of(items: list[Any], *, page: int, size: int, total: int) -> dict[str, Any]:
    """Build a paginated success envelope.

    Args:
        items: rows for this page.
        page: 1-based page number.
        size: page size.
        total: total matching rows.

    Returns:
        dict[str, Any]: ``ok`` envelope whose ``data`` is ``{items, meta}``.
    """
    pages = max(1, -(-total // size)) if size > 0 else 1
    return ok(
        {
            "items": items,
            "meta": {"page": page, "size": size, "total": total, "pages": pages},
        }
    )
