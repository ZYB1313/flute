"""Aggregate router for API v1.

``main.py`` imports ``api_router`` from here and mounts it under the
configured ``api_prefix``. Each feature contributes a sub-router; adding a
batch of routes means adding one ``include_router`` line, never editing
``main.py``.

The import is intentionally at module top-level rather than lazy: a broken
router import should fail loudly at startup, not silently 404 at request
time.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import (
    afdian,
    ai,
    ai_charts,
    assets,
    auth,
    content,
    feynman,
    feynman_tree,
    filters,
    highlights,
    invite,
    learning,
    me,
    notes,
    payments,
    pbl,
    projects,
    public,
    quiz,
    results,
    self_build,
    share,
    shop,
    solve,
    solve_skeleton,
    sponsor,
    views,
    welfare,
)
from app.api.v1.admin.router import admin_router

__all__ = ["api_router"]

api_router = APIRouter()

# Public / auth surface (A1-A4). No global auth dependency here: these
# endpoints are the ones that *establish* identity, and the protected routes
# declare their own CurrentUser / CurrentAdmin dependencies individually.
api_router.include_router(auth.router)

# Content read surface (B1-B6, B9). Every route requires CurrentUser; the
# visibility decision itself lives in app.services.scope, never in a handler.
api_router.include_router(content.router)

# Unauthenticated public surface: the login/register page configuration, the
# notice board, and buyer code retrieval by email. Serves the `/site` URL
# prefix alongside the robots.txt route that main.py registers directly on the
# app; the paths do not overlap. The module is named `public` rather than
# `site` so it does not shadow the standard-library `site` module.
api_router.include_router(public.router)

# Afdian webhook. Public and UNSIGNED by the platform, so its own module
# documents why it acknowledges every delivery with a 200.
#
# v1.2.4 起爱发电渠道可由后台启用，与收款码渠道并行。路由始终挂载：无论开关状态，
# 历史订单的回调仍须能被处理，否则关闭入口会导致已在途订单掉单。
# 前端入口由 afdian_entry_visible 控制。
api_router.include_router(afdian.router)

# Own-QR payment channel (v2.2.1): buyer ordering and status polling, both
# rate-limited. There is no gateway callback -- settlement is confirmed by an
# admin in the console. See the module docstring.
api_router.include_router(payments.router)

# Attachment access (F1 / G6): signed URL issuance plus the download itself.
# Every route requires CurrentUser, and the signature carries a single-use nonce,
# so this is what makes "no static hot-linking" true rather than merely asserted.
api_router.include_router(assets.router)

# Saved filter views (C-series). All routes require CurrentUser; a view belongs
# to the user who saved it and is invisible to everyone else until shared.
api_router.include_router(views.router)

# Public share pages (D4). Deliberately UNAUTHENTICATED: a share link is meant to
# work for someone with no account at all. Safety comes from the opaque token, the
# four server-side invalidation conditions, and a dedicated rate limit -- not from
# identity. Do not "fix" this by adding CurrentUser; it would break every share.
api_router.include_router(share.router)

# Filter dimensions and the filtered result set (C1-C2). Both require CurrentUser.
api_router.include_router(filters.router)
api_router.include_router(results.router)

# AI gateway reader surface (A1): the SSE streaming Q&A endpoint. Requires
# CurrentUser; the whole A-group policy (routing, bulkhead, breaker, retry) lives
# in app.services.ai_gateway, never in the handler -- this only translates
# gateway events into SSE frames and does the pre-stream availability check.
api_router.include_router(ai.router)
api_router.include_router(ai_charts.router)

# E 组命题模式：出题是 AI 入口（SSE，A1），与对话共用同一套网关策略与 H1 依赖。
api_router.include_router(quiz.router)

# D 组费曼模式：**每轮一条 SSE**（A10），答完即关流释放通道槽，用户思考期间不占槽。
# 与命题是不同路由、不同请求契约、不同前端状态机（D8）。
api_router.include_router(feynman.router)
# v3.3.0 费曼对话树：会话存服务端，前端改走这组接口；上一行只为旧页面保留。
api_router.include_router(feynman_tree.router)

# V2.0.0 大题刷题与改错题（V-A1）：判定是确定性符号检查（V-D4 零模型调用），
# 只有改错第二步的解释走 SSE 小模型。与问答/命题/费曼是第四套独立状态机（D8）。
api_router.include_router(solve.router)
# v4.6.0「你写骨架，AI 补间隙」与新计费（每日免费、考试季通行证）。
api_router.include_router(solve_skeleton.router)

# V2.3.0 Micro PBL：从真实问题里学一两个知识点的三幕微项目。判定以确定性为主，
# 教练是唯一的自由问答入口（SSE）；内容不归属任何一本书，故不走 H1 按书隔离。
api_router.include_router(pbl.router)
api_router.include_router(projects.router)

# V3.6.0 我的笔记：每个账号一本可编辑的私有书，AI 结果另存、不覆盖原文。
api_router.include_router(notes.router)

# 学习数据面（E4/E5/C8）：作答落库、复习队列、掌握度看板。不是 AI 入口，
# 不走 SSE；H1 依赖与 ai.py 共享同一对象。
api_router.include_router(learning.router)

# I 组画线与批注（I1-I6）：按书的走 H1 依赖（space_id 只从 slug 解析），
# 按行的走 require_owned_resource（越权 403 而不是空列表）。导出是流式附件。
api_router.include_router(highlights.router)

# 自建库（v1.3）：读者上传 PDF → MinerU 解析 → 模型建库 → 自己的私有书。
# 每个 handler 自己声明 CurrentUser；任务读写一律按 user_id 过滤（C3），
# 别人的任务一律 404 而不是 403，避免泄漏存在性。
api_router.include_router(self_build.router)

# 订阅（v1.4）：Credits 余额、页数与 Credits 对照表、加量包目录。
# 费率表由后端下发，与计费读同一份配置，避免展示与实际扣费口径漂移。
api_router.include_router(shop.router)

# 邀请推广（v1.5）：我的邀请码与战绩。handler 自声明 CurrentUser。
api_router.include_router(invite.router)

# 账号访问状态（v1.9）：GET /me/access，前端一切试用/到期 UI 的唯一数据源。
# 用 CurrentAccount（只鉴权不锁），到期账号必须能读到自己的状态。
api_router.include_router(me.router)

# 赞助发码查询（v1.9 D6）：公开端点，凭据哈希精确匹配 + 同 IP 每日限流，
# 绝不模糊匹配、绝不返回「存在但不匹配」的暗示。
api_router.include_router(sponsor.router)

# 发福利：登录用户查看当前活动并领取 Credits；每轮每人只发一次。
api_router.include_router(welfare.router)

# Admin console (E-series). Every handler declares CurrentAdmin itself, so the
# requirement is visible at each call site rather than inherited silently.
api_router.include_router(admin_router)

# Future batches append their routers here, e.g.:
#   api_router.include_router(imports.router)     # E2 zip import
