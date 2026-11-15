"""Version 1 of the HTTP API.

Routers live in sibling modules and are collected by
:mod:`app.api.v1.router` into a single ``api_router`` that ``main.py``
mounts under the configured ``api_prefix`` (``/api/v1`` by default).
"""

from __future__ import annotations

__all__: list[str] = []
