"""Admin console API (E-series).

Package marker. The route modules live beside this file and are aggregated by
:mod:`app.api.v1.admin.router`; ``app.api.v1.router`` mounts that aggregate
behind the admin dependency.

Note that admin *login* is deliberately NOT here. It already lives in
:mod:`app.api.v1.auth` as ``POST /auth/admin/login``, because it is the endpoint
that *establishes* admin identity and therefore cannot itself require it.
Duplicating it under ``/admin`` would create two paths to the same session with
two rate-limit buckets to keep in sync.
"""

from __future__ import annotations

__all__: list[str] = []
