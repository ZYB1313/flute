"""Shared FastAPI dependencies: DB session, pagination, sorting, IP."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Final, Literal, TypeVar

from fastapi import Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest
from app.core.ratelimit import client_ip
from app.db.session import get_db

__all__ = [
    "MAX_PAGE_SIZE",
    "DbSession",
    "Page",
    "Pagination",
    "SortOrder",
    "enum_value",
    "pagination_dep",
    "parse_datetime_param",
    "parse_enum_param",
    "parse_uuid_param",
    "request_ip",
]

MAX_PAGE_SIZE: Final[int] = 200
DEFAULT_PAGE_SIZE: Final[int] = 20

SortOrder = Literal["asc", "desc"]

_EnumT = TypeVar("_EnumT", bound=Enum)


# ---------------------------------------------------------------------
# request-parameter parsing
# ---------------------------------------------------------------------
#
# These exist because several admin endpoints took a raw query/path string and
# handed it straight to a constructor -- ``uuid.UUID(raw)``, ``UserStatus(raw)``,
# ``datetime.fromisoformat(raw)``. Each of those raises ValueError on bad input,
# and ValueError is not an AppError, so it falls through to the last-resort
# handler and answers 500 "服务器开小差了". Two consequences, both bad:
#
#   * A typo in a URL is reported as a SERVER fault, so it shows up in error
#     monitoring as though the application were broken.
#   * The operator gets no actionable message. "status 取值无效，可选：active,
#     disabled, deleted" tells them what to type; a 500 tells them nothing.
#
# They live here rather than in one router module because more than one admin
# router needs them, and a copy in each file is how one of them ends up missing
# -- which is exactly what happened when this was first written per-module.


def parse_uuid_param(raw: str, *, what: str) -> uuid.UUID:
    """Parse a path or query parameter that must be a UUID.

    Args:
        raw: the submitted string.
        what: what the value identifies, used in the error message.

    Returns:
        uuid.UUID: the parsed id.

    Raises:
        BadRequest: the string is not a UUID.
    """
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise BadRequest(f"{what} 不是合法的 UUID") from None


def parse_enum_param(raw: str, enum_type: type[_EnumT], *, what: str) -> _EnumT:
    """Parse a parameter that must be a member of ``enum_type``.

    Args:
        raw: the submitted string.
        enum_type: the enum to resolve against.
        what: what the value names, used in the error message.

    Returns:
        _EnumT: the resolved member.

    Raises:
        BadRequest: no member carries that value. The message lists the valid
        ones, because the caller cannot see the enum definition.
    """
    try:
        return enum_type(raw)
    except ValueError:
        allowed = ", ".join(str(member.value) for member in enum_type)
        raise BadRequest(f"{what} 取值无效，可选：{allowed}") from None


def parse_datetime_param(raw: str, *, what: str) -> datetime:
    """Parse an ISO-8601 timestamp parameter.

    Args:
        raw: the submitted string.
        what: what the value represents, used in the error message.

    Returns:
        datetime: the parsed instant.

    Raises:
        BadRequest: the string is not ISO-8601.
    """
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        raise BadRequest(f"{what} 不是合法的 ISO-8601 时间") from None


def enum_value(value: Any) -> Any:
    """Reduce an enum member or datetime to something JSON can carry.

    Args:
        value: an enum member, a datetime, a plain value, or None.

    Returns:
        Any: the member's ``.value``, an ISO-8601 string for a datetime, or the
        value unchanged when it is neither. None passes through as None.

    Notes:
        This replaces an inlined pattern -- ``x.value if hasattr(x, "value") else
        str(x)`` -- that appeared in several endpoints. That spelling had two
        defects: it rendered a datetime as a Python repr instead of ISO-8601, and
        it turned a legitimate None into the string ``"None"``, which reads as a
        value rather than as an absence of one once it lands in an audit payload.
    """
    if value is None:
        return None
    if hasattr(value, "value"):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    return value


class Page:
    """Validated pagination parameters.

    Attributes:
        page: 1-based page number.
        size: rows per page, capped at :data:`MAX_PAGE_SIZE`.
    """

    __slots__ = ("page", "size")

    def __init__(self, page: int = 1, size: int = DEFAULT_PAGE_SIZE) -> None:
        """Store clamped pagination values.

        Args:
            page: requested page; values below 1 become 1.
            size: requested page size; clamped to ``[1, MAX_PAGE_SIZE]``.
        """
        self.page = max(1, page)
        self.size = max(1, min(size, MAX_PAGE_SIZE))

    @property
    def offset(self) -> int:
        """SQL OFFSET for this page.

        Returns:
            int: zero-based offset.
        """
        return (self.page - 1) * self.size

    @property
    def limit(self) -> int:
        """SQL LIMIT for this page.

        Returns:
            int: page size.
        """
        return self.size


async def pagination_dep(
    page: Annotated[int, Query(ge=1, le=100_000, description="1-based page number")] = 1,
    size: Annotated[
        int, Query(ge=1, le=MAX_PAGE_SIZE, description="rows per page")
    ] = DEFAULT_PAGE_SIZE,
) -> Page:
    """Parse and clamp pagination query parameters.

    Args:
        page: requested page.
        size: requested page size.

    Returns:
        Page: validated pagination.
    """
    return Page(page=page, size=size)


DbSession = Annotated[AsyncSession, Depends(get_db)]
Pagination = Annotated[Page, Depends(pagination_dep)]


def request_ip(request: Request) -> str:
    """Resolve the client IP for audit logging.

    Args:
        request: incoming request.

    Returns:
        str: client IP.
    """
    return client_ip(request)
