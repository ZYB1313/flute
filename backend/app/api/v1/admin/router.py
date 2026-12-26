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
    ai_content,
    audit,
    channels,
    config,
    disk_cleanup,
    imports,
    nodes,
    payments,
    pbl,
    pbl_studio,
    security,
    self_build,
    solve,
    spaces,
    sponsor,
    system_status,
    updates,
    users,
    versions,
)

__all__ = ["admin_router"]

admin_router = APIRouter(prefix="/admin")

# Site configuration: the notice board, the afdian credentials and code shape,
# and the reserved AI integration settings (E8).
admin_router.include_router(config.router)

# Sales channel (afdian) — v1.2.4 起可由后台一键启用（afdian_enabled +
# afdian_entry_visible），与收款码渠道并行。路由始终挂载：无论开关状态，
# 历史订单的回调与查询都必须可用，否则关闭入口会让已在途订单掉单。
admin_router.include_router(afdian.router)

# Payment channel (own QR): order list and detail with its callback log, pool
# stock, batch code generation, and manual receipt confirmation.
admin_router.include_router(payments.router)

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

# Audit trail plus its CSV export (E10).
admin_router.include_router(audit.router)

# Activation codes the operator hands out directly (B2 / I17 groundwork):
# revocation. Generation lives in payments.py because that is the sellable pool;
# this module covers codes with no payment channel behind them.
admin_router.include_router(activation_codes.router)

# I16: the THREE operator actions on channels — add, rotate Key, enable/disable —
# plus the read-only per-day usage table. Nothing in this module can change
# routing, degradation or quotas, because those are not operator settings (A11).
admin_router.include_router(channels.router)

# I18: disk / memory watermarks with the actions they triggered, AI counters and
# alert history. Numbers only — no charts and no threshold editors, by decree.
admin_router.include_router(system_status.router)

# v3.7.0 一键清理：只留申请、读结果，真正动手的是宿主机上的 disk_cleaner.sh。
admin_router.include_router(disk_cleanup.router)

# 自建库控制台（v1.3）：MinerU 令牌与拥堵、解析任务监控、用户额度、用量估算。
# 与 channels 同款泄漏纪律：令牌明文/密永不出现在任何响应里。
admin_router.include_router(self_build.router)

# 赞助发码对照（v1.9 D6）：增删查、CSV 批量导入、发放状态一览。
# 凭据明文只在录入请求体里出现，列表只回哈希前 8 位。
admin_router.include_router(sponsor.router)

# 用户发给 AI 的内容（1.2.1 任务B，站主改约 I20）：分页查看 + 签名导出 .md。
# 独立端点，不混进通用后台列表；每次查看/导出写审计。
admin_router.include_router(ai_content.router)

# V2.0.0 抽取题目审核（V-A1）：待审优先列表 + 发布/驳回，每次决定写
# solve_review 审计。答案全文只在这里可见，学生端投影绝不下发（V-F3）。
admin_router.include_router(solve.router)

# V2.3.0「PBL 与内容源」：内容源注册与审核、微项目编辑/导入/发布、路径、提示词
# 版本、投诉下架、试点看板。未经人工发布的内容学生端一律不可见。
admin_router.include_router(pbl.router)
# v4.0.0 AI 课程工作室（/admin/pbl/studio）。
admin_router.include_router(pbl_studio.router)

# v4.0.1 一键更新：只提交申请、读进度；真正执行的是宿主机上的 flute-updater 执行器。
admin_router.include_router(updates.router)
