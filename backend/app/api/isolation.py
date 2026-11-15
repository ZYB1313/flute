"""HTTP-layer isolation guards (H1 / H2).

Two controls that must live at the request boundary, not in a service:

* :class:`SpaceIsolation` (H1) -- a route dependency that turns a slug in the
  PATH into a space the caller may actually read, and REFUSES a ``space_id``
  smuggled in the request body. H1's rule is "space_id only from a route
  parameter or server context, never from the body"; a dependency that merely
  ignored the body would let a future handler re-read it, so this one inspects
  the body and fails the request when the key is present.
* :func:`require_owned_resource` (H2 / I6) -- the concrete "403, not an empty
  list" rule for direct-id access to a user-owned row.

Kept in ``app.api`` rather than ``app.services`` because both are about the HTTP
contract (a body key, a status code). The reusable, transport-agnostic scope
narrowing lives in :mod:`app.services.isolation`.
"""

from __future__ import annotations

import json
import uuid
from typing import Annotated, Any, Final

from fastapi import Depends, Request

from app.api.deps import CurrentUser
from app.core.deps import DbSession
from app.core.errors import BadRequest, ErrorCode, Forbidden, NotFound
from app.services.content import list_visible_spaces
from app.services.scope import ContentScope, scope_from_context

__all__ = [
    "RequestScope",
    "ResolvedSpace",
    "get_request_scope",
    "require_owned_resource",
    "space_isolation",
]

#: HTTP methods that carry a request body a client could hide ``space_id`` in.
_BODY_METHODS: Final[frozenset[str]] = frozenset({"POST", "PUT", "PATCH"})


async def get_request_scope(current: CurrentUser) -> ContentScope:
    """Resolve the caller's :class:`ContentScope` for space-isolated routes.

    This is the single sanctioned way an isolation route learns what the caller
    may see, so a handler never rebuilds the licence/visibility gates by hand.

    Args:
        current: the authenticated principal.

    Returns:
        ContentScope: the resolved read scope.
    """
    return scope_from_context(current)


#: Dependency alias, so routes declare ``scope: RequestScope`` and FastAPI wires
#: the resolution. Overridable in tests via ``dependency_overrides``.
RequestScope = Annotated[ContentScope, Depends(get_request_scope)]


class ResolvedSpace:
    """A space that passed the H1 checks, ready for a handler to query against.

    Attributes:
        space_id: the resolved library id -- always derived server-side from the
            path slug, never from the request body.
        name: display name, for handlers that echo it back.
    """

    __slots__ = ("name", "space_id")

    def __init__(self, *, space_id: uuid.UUID, name: str) -> None:
        """Store the resolved space.

        Args:
            space_id: the library id.
            name: the display name.
        """
        self.space_id = space_id
        self.name = name


def space_isolation(*, param: str = "slug") -> Any:
    """Build the H1 route dependency for a path parameter carrying a slug.

    Used as ``Depends(space_isolation(param="slug"))``. This is a FACTORY
    returning an ``async def`` closure, not a callable class, and that is
    load-bearing: FastAPI resolves a dependency's parameter annotations with
    ``getattr(call, "__globals__", {})``. A bound instance exposes no
    ``__globals__``, so under ``from __future__ import annotations`` every
    annotation (``Request``, ``DbSession``, ``RequestScope``) fails to resolve and
    silently degrades into a *query* parameter -- the dependency would demand
    ``?request=&session=&scope=`` instead of resolving them. A plain function
    closes over this module's globals, so the annotations resolve correctly.

    Args:
        param: name of the route parameter that carries the slug, e.g. ``slug``.

    Returns:
        Any: an async FastAPI dependency yielding a :class:`ResolvedSpace`.
    """

    async def _resolve(request: Request, session: DbSession, scope: RequestScope) -> ResolvedSpace:
        """Resolve and authorise the space for one request (H1).

        Args:
            request: the incoming request, for path params and the body scan.
            session: database session.
            scope: the caller's resolved read scope.

        Returns:
            ResolvedSpace: the space the caller may read.

        Raises:
            BadRequest: the body carried a ``space_id`` (H1), or the path
                parameter was absent.
            NotFound: no visible space has that slug. 404 rather than 403 so a
                private library is indistinguishable from a nonexistent one --
                matching the existing reader convention in ``api/v1/content.py``.
                (H2's 403-not-empty rule governs user-OWNED rows and is enforced
                by :func:`require_owned_resource`, not here.)
            LicenseExpired: propagated from ``list_visible_spaces`` (A6).
        """
        await _reject_body_space_id(request)

        raw = request.path_params.get(param)
        if not raw:
            raise BadRequest(
                f"缺少路径参数 {param}",
                code=ErrorCode.BAD_REQUEST,
            )

        visible = await list_visible_spaces(session, scope)
        space = next((s for s in visible if s.slug == raw), None)
        if space is None:
            raise NotFound("知识库不存在或无权访问", code=ErrorCode.SPACE_FORBIDDEN)
        return ResolvedSpace(space_id=space.id, name=space.name)

    return _resolve


async def _reject_body_space_id(request: Request) -> None:
    """Fail the request when a body-borne ``space_id`` is present (H1).

    Only inspects methods that carry a body, and tolerates a missing or
    non-JSON body: a GET has nothing to smuggle, and a malformed body is the
    handler's validation problem, not this guard's. Reading via ``request.body()``
    is safe because Starlette caches it, so a handler that also declares a body
    parameter still receives it.

    Args:
        request: the incoming request.

    Raises:
        BadRequest: a top-level ``space_id`` key was found in the JSON body.
    """
    if request.method not in _BODY_METHODS:
        return
    raw = await request.body()
    if not raw:
        return
    try:
        payload = json.loads(raw)
    except ValueError:
        return
    if isinstance(payload, dict) and "space_id" in payload:
        raise BadRequest(
            "space_id 只能来自路径参数，不能由请求体传入",
            code=ErrorCode.BAD_REQUEST,
        )


async def require_owned_resource(
    session: DbSession,
    model: type[Any],
    principal_id: uuid.UUID,
    row_id: uuid.UUID,
) -> Any:
    """Return a user-owned row or raise 403 (H2 / I6 / H5 case 3).

    This is H2 made concrete: asking by id for a row that exists but belongs to
    someone else is 403 -- NOT an empty list, NOT a 404. An empty list would let
    a traversal look like "you have no data yet"; a 404 would be a lie, since the
    row exists. Both non-owned and nonexistent collapse to the same 403 so the
    endpoint cannot be used to probe which ids exist.

    Args:
        session: database session.
        model: ORM class with ``id`` and ``user_id`` columns.
        principal_id: the authenticated caller.
        row_id: the row being requested.

    Returns:
        Any: the row, owned by ``principal_id``.

    Raises:
        Forbidden: the row belongs to another user or does not exist (403).
    """
    from sqlalchemy import select

    row = (await session.execute(select(model).where(model.id == row_id))).scalar_one_or_none()
    if row is None or uuid.UUID(str(row.user_id)) != principal_id:
        raise Forbidden("没有访问该数据的权限", code=ErrorCode.FORBIDDEN)
    return row
