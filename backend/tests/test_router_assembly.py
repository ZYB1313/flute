"""Route-assembly regression tests: every implemented router must be mounted.

WHY THIS FILE EXISTS
--------------------
A real defect this suite did not catch, found by end-to-end testing against a
running container: five router modules were fully implemented -- handlers,
schemas, service layer, even service-level unit tests -- and NONE of them was
ever passed to ``include_router``. Every one of their endpoints returned 404:

    /api/v1/assets/sign        /api/v1/views          /api/v1/filters/dimensions
    /api/v1/share/doc/{token}  /api/v1/results

The service tests were green because they call the service functions directly.
The HTTP tests that existed covered auth, content and admin. Nothing looked at
the *wiring*, and wiring is exactly where a module can be complete and still be
unreachable. The consequence was not cosmetic: ``assets`` is the signed-URL
download that the README cites as the defence against attachment hot-linking, so
a documented security capability was silently absent from the deployed API.

What this file pins
-------------------
1. Every router module under ``app/api/v1`` is mounted (discovered by walking the
   package, so a NEW unmounted module fails here rather than shipping broken).
2. A representative endpoint from each previously-missing module is present in
   the live route table.
3. Those endpoints are reachable through the ASGI app with a status that is NOT
   404 -- 401/403/422 all prove routing works and only auth/validation stopped
   it, whereas 404 means no route matched at all.

These tests need no database: they inspect the route table and, for the
reachability check, rely on the auth dependency rejecting the request before any
session is touched. That keeps them fast and makes the failure message about
routing rather than about fixture setup.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from typing import Any

import pytest
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient

import app.api.v1 as v1_package
from app.api.v1 import router as v1_router_module
from app.core.config import get_settings
from app.main import create_app

#: Prefix every v1 route carries, from ``Settings.api_prefix``.
_PREFIX = get_settings().api_prefix

#: Subpackages mounted through an aggregate of their own rather than as
#: ``<name>.router``. ``admin`` gathers its sub-routers in
#: ``app/api/v1/admin/router.py`` and is mounted as ``admin_router``.
_SUBPACKAGES: dict[str, str] = {"admin": "admin_router"}

#: Modules that are part of the aggregation machinery, not feature routers.
_NON_ROUTER_MODULES = {"router", "__init__"}


def _mounted_modules() -> set[str]:
    """Names of the ``app.api.v1`` submodules the aggregate router mounts.

    Returns:
        set[str]: module short-names, e.g. ``{"auth", "content", "admin"}``.

    Notes:
        Reads the SOURCE of the aggregate router rather than ``sys.modules``,
        because an imported-but-unmounted module would appear in ``sys.modules``
        and make this check vacuous -- the defect being pinned is precisely
        "imported somewhere, mounted nowhere".

        Matching is done LINE BY LINE with comments skipped, not by substring
        search over the whole file. A plain substring test cannot tell
        ``api_router.include_router(assets.router)`` from the same text behind a
        ``#`` -- and the commented-out form is exactly what a mutation test (and
        a careless future edit) produces. This was verified: with the mount
        commented out, substring matching still reported the module as mounted.
    """
    src = inspect.getsource(v1_router_module)
    live_lines = [
        line.strip()
        for line in src.splitlines()
        if not line.strip().startswith("#")
    ]
    names: set[str] = set()
    for module_info in pkgutil.iter_modules(v1_package.__path__):
        name = module_info.name
        if name in _NON_ROUTER_MODULES:
            continue
        if module_info.ispkg:
            # A subpackage is mounted through its own aggregate object.
            aggregate = _SUBPACKAGES.get(name)
            target = f"include_router({aggregate})" if aggregate else None
        else:
            target = f"include_router({name}.router)"
        if target and any(target in line for line in live_lines):
            names.add(name)
    return names


def _all_v1_modules() -> set[str]:
    """Every importable router submodule under ``app/api/v1``.

    Returns:
        set[str]: module short-names, excluding the aggregate router itself.
    """
    names: set[str] = set()
    for module_info in pkgutil.iter_modules(v1_package.__path__):
        if module_info.name in _NON_ROUTER_MODULES:
            continue
        names.add(module_info.name)
    return names


def _route_paths() -> set[str]:
    """Every path registered on a fresh app instance.

    Returns:
        set[str]: route paths including the ``/api/v1`` prefix.
    """
    app = create_app()
    return {r.path for r in app.routes if isinstance(r, APIRoute)}


@pytest.mark.parametrize("module_name", sorted(_all_v1_modules()))
def test_every_v1_router_module_is_mounted(module_name: str) -> None:
    """No implemented router module may be left unmounted.

    Args:
        module_name: a submodule of ``app.api.v1``.
    """
    mounted = _mounted_modules()
    assert module_name in mounted, (
        f"app.api.v1.{module_name} defines routes but is never passed to "
        f"include_router in app/api/v1/router.py -- its endpoints will all 404. "
        f"Mounted modules: {sorted(mounted)}"
    )


@pytest.mark.parametrize("module_name", sorted(_all_v1_modules()))
def test_every_router_module_contributes_at_least_one_route(module_name: str) -> None:
    """Each module's own router object must actually carry routes.

    Catches the opposite failure: a module mounted but exporting an empty
    router, which would pass the import check while still serving nothing.

    Args:
        module_name: a submodule of ``app.api.v1``.
    """
    # A subpackage mounts through an aggregate that lives in its OWN `router`
    # submodule (app.api.v1.admin.router.admin_router) and is not re-exported at
    # the package top level; a plain module exports `router` directly.
    if module_name in _SUBPACKAGES:
        attr = _SUBPACKAGES[module_name]
        module = importlib.import_module(f"app.api.v1.{module_name}.router")
    else:
        attr = "router"
        module = importlib.import_module(f"app.api.v1.{module_name}")
    router = getattr(module, attr, None)
    assert router is not None, f"app.api.v1.{module_name} exports no `{attr}`"
    assert router.routes, f"app.api.v1.{module_name}.{attr} has no routes"


#: One endpoint per previously-unmounted module, with the prefix it declares.
#: Paths are written literally rather than derived so a future rename of either
#: the module prefix or the endpoint breaks this test loudly -- which is the
#: point, since a silent rename is how an endpoint goes missing again.
_RESTORED_ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("assets", f"{_PREFIX}/assets/sign"),
    ("assets", f"{_PREFIX}/assets/download"),
    ("views", f"{_PREFIX}/views"),
    ("views", f"{_PREFIX}/views/{{view_id}}"),
    ("views", f"{_PREFIX}/views/{{view_id}}/share"),
    ("share", f"{_PREFIX}/share/view/{{token}}"),
    ("share", f"{_PREFIX}/share/doc/{{token}}"),
    ("filters", f"{_PREFIX}/filters/dimensions"),
    ("filters", f"{_PREFIX}/filters/count"),
    ("results", f"{_PREFIX}/results"),
)


@pytest.mark.parametrize("module_name,path", _RESTORED_ENDPOINTS)
def test_previously_missing_endpoint_is_registered(module_name: str, path: str) -> None:
    """Each endpoint that used to 404 must now be in the route table.

    Args:
        module_name: the owning module, for the failure message.
        path: the expected full route path.
    """
    paths = _route_paths()
    assert path in paths, (
        f"{path} (from app.api.v1.{module_name}) is not registered on the app. "
        f"This endpoint returned 404 in production before the router was mounted."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", f"{_PREFIX}/filters/dimensions"),
        ("GET", f"{_PREFIX}/views"),
        ("POST", f"{_PREFIX}/results"),
        ("POST", f"{_PREFIX}/assets/sign"),
        ("GET", f"{_PREFIX}/share/doc/some-token"),
    ],
)
async def test_previously_missing_endpoint_is_reachable(method: str, path: str) -> None:
    """The route must answer with something other than 404.

    Any of 401 (auth required), 403, 404-from-the-handler's own logic, 422
    (validation) or 429 (rate limit) proves the request reached a handler. A
    routing 404 is what this test exists to catch, so it is asserted against
    explicitly rather than by "did it error".

    Note on ``share``: that route is intentionally UNAUTHENTICATED (a share link
    works for someone with no account), so it reaches its handler and fails on
    the unknown token -- a 404 from the SERVICE, which is indistinguishable by
    status alone. The route-table assertion above is what pins its mounting; here
    we additionally assert the body is the project's error envelope, which only
    a real handler produces.

    Args:
        method: HTTP verb to send.
        path: full route path.
    """
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response: Any = await client.request(method, path, json={})

    body: dict[str, Any] = {}
    try:
        body = response.json()
    except ValueError:
        body = {}

    if path.startswith(f"{_PREFIX}/share"):
        # Must be the standard envelope, i.e. produced by our exception handler.
        assert "code" in body and "msg" in body, (
            f"{path} did not return the project error envelope: {response.text[:200]}"
        )
    else:
        assert response.status_code != 404, (
            f"{method} {path} returned 404 -- no route matched, so the module is "
            f"still unmounted. Got: {response.text[:200]}"
        )
