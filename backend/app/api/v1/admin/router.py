"""Aggregate router for the admin console API.

Mirrors :mod:`app.api.v1.router`: each feature contributes a sub-router and
adding one means a single ``include_router`` line here, never an edit to
``main.py`` or to the v1 aggregate.

Auth lives in two places on purpose. ``CurrentAdmin`` is declared per handler
rather than as a router-level dependency, matching how ``content.py`` does it: a
router-level dependency is invisible at the call site, and the day someone adds
a route here that should be public (a health check, say) they would have to
remember that the parent imposes one. Declaring it on each handler keeps the
requirement visible in the signature that the reader is already looking at.

Admin *login* is not here. It is ``POST /auth/admin/login`` in
:mod:`app.api.v1.auth`, because it is the endpoint that establishes admin
identity and therefore cannot require it. Mounting a second copy under
``/admin`` would give one session two paths and two rate-limit buckets to keep
in sync.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.admin import (
    activation_codes,
    afdian,
    ai_status,
    audit,
    channels,
    config,
    dashboard,
    health,
    imports,
    nodes,
    payments,
    security,
    spaces,
    system_status,
    users,
    versions,
    views,
)

__all__ = ["admin_router"]

admin_router = APIRouter(prefix="/admin")

# Site configuration: the notice board, the afdian credentials and code shape,
# and the reserved AI integration settings (E8).
admin_router.include_router(config.router)

# Sales channel (afdian) — 暂不启用：渠道已由虎皮椒替代，前端入口由
# afdian_entry_visible 隐藏。路由保持挂载：历史订单的回调与查询仍须可用，
# 否则关闭爱发电入口会让已在途订单掉单。
admin_router.include_router(afdian.router)

# Payment channel (hupijiao): order list and detail with its callback log, pool
# stock, batch code generation, and a gateway recheck for dropped callbacks.
admin_router.include_router(payments.router)

# Console landing page: the aggregate counts an operator checks first (E9).
admin_router.include_router(dashboard.router)

# Reader accounts: status changes, licence extensions and forced sign-out
# (E-admin). Deliberately separate from the afdian routes above: those mint
# codes, these govern the accounts that redeemed them.
admin_router.include_router(users.router)

# The calling admin's OWN second factor: enrolment, confirmation and disable.
# Scoped to self on purpose -- there is no endpoint for managing another admin's
# TOTP, so a stolen session cannot strip a second factor from an account it does
# not own.
admin_router.include_router(security.router)

# Library contents: list nodes, flip publication state, move and delete (E4).
admin_router.include_router(nodes.router)

# Library picker for the import screen (E2). Deliberately NOT the reader's
# ``GET /spaces``: that one enforces the A6 licence gate and filters by scope,
# which an admin token — having no licence at all — would fail.
admin_router.include_router(spaces.router)

# Zip upload and the immutable import reports behind it (E2).
admin_router.include_router(imports.router)

# Per-document version history, diffs and rollback (E5).
admin_router.include_router(versions.router)

# Shared saved views an operator can revoke (D4).
admin_router.include_router(views.router)

# Audit trail plus its CSV export (E10).
admin_router.include_router(audit.router)

# Dependency health as the console sees it (E6/E7).
admin_router.include_router(health.router)

# Activation codes the operator hands out directly (B2 / I17 groundwork):
# revocation. Generation lives in payments.py because that is the sellable pool;
# this module covers codes with no payment channel behind them.
admin_router.include_router(activation_codes.router)

# Read-only AI gateway status (I16 channel table + I18 monitoring + gate 1's
# "failure count visible in the console"). No edits here: per I16/I20 routing,
# fallback and quotas are hard-coded, so this surface only reports state.
admin_router.include_router(ai_status.router)

# I16: the THREE operator actions on channels — add, rotate Key, enable/disable —
# plus the read-only per-day usage table. Kept apart from ai_status so the
# read-only surface stays obviously read-only: nothing in this module can change
# routing, degradation or quotas, because those are not operator settings (A11).
admin_router.include_router(channels.router)

# I18: disk / memory watermarks with the actions they triggered, AI counters and
# alert history. Numbers only — no charts and no threshold editors, by decree.
admin_router.include_router(system_status.router)
