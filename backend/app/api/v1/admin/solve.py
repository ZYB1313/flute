"""Admin review of extracted solve problems (V2.0.0, V-A1 content gate).

Heuristic extraction is not trustworthy enough to show students directly:
every problem lands ``needs_review`` and only an explicit publish makes it
visible. Each decision is audited under ``solve_review`` -- "who released
which exercise" is a content-safety question of its own, separate from
document publication.

The admin surface is the ONE place the answer block and reference steps are
shown in full; student projections never carry them (V-F3).
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Query, Request
from sqlalchemy import case, func, select

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession, parse_uuid_param, request_ip
from app.core.errors import BadRequest, ErrorCode, NotFound
from app.models.enums import AuditAction, SolveProblemStatus
from app.models.solve import SolveProblem, SolveRefStep
from app.models.space import Space
from app.schemas.common import ok
from app.services.audit import write_audit

__all__ = ["router"]

router = APIRouter(tags=["admin-solve"])

#: Review actions accepted by the decision endpoint.
_ACTIONS = {"publish": SolveProblemStatus.PUBLISHED, "reject": SolveProblemStatus.REJECTED}


@router.get("/solve/problems", summary="抽取题目审核列表（待审优先）")
async def list_problems(
    session: DbSession,
    current: CurrentAdmin,
    status: str | None = Query(default=None),
    space_id: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    """Paginated problem list, needs_review first by default.

    Args:
        session: request-scoped session.
        current: authenticated admin.
        status: optional status filter (draft/needs_review/published/rejected).
        space_id: optional book filter.
        page: 1-based page.
        size: rows per page.

    Returns:
        dict[str, Any]: paginated rows with book name and reference steps.

    Raises:
        BadRequest: malformed status or space_id.
    """
    if status is not None and status not in {member.value for member in SolveProblemStatus}:
        raise BadRequest("status 不正确", code=ErrorCode.BAD_REQUEST)
    space_uuid = parse_uuid_param(space_id, what="space_id") if space_id else None

    # v4.7.0：删书后为学生保留的题目快照（space_id 为空）不进审核队列。
    stmt = select(SolveProblem).where(SolveProblem.space_id.is_not(None))
    count_stmt = (
        select(func.count()).select_from(SolveProblem).where(SolveProblem.space_id.is_not(None))
    )
    if status is not None:
        stmt = stmt.where(SolveProblem.status == status)
        count_stmt = count_stmt.where(SolveProblem.status == status)
    if space_uuid is not None:
        stmt = stmt.where(SolveProblem.space_id == space_uuid)
        count_stmt = count_stmt.where(SolveProblem.space_id == space_uuid)

    total = int(await session.scalar(count_stmt) or 0)
    # needs_review first, then by creation desc -- the review queue is the job.
    priority = case((SolveProblem.status == SolveProblemStatus.NEEDS_REVIEW, 0), else_=1)
    rows = (
        (
            await session.execute(
                stmt.order_by(priority, SolveProblem.created_at.desc())
                .offset((page - 1) * size)
                .limit(size)
            )
        )
        .scalars()
        .all()
    )
    book_names: dict[uuid.UUID, str] = {}
    if rows:
        spaces = (
            await session.execute(
                select(Space).where(Space.id.in_({row.space_id for row in rows}))
            )
        ).scalars().all()
        book_names = {space.id: space.name for space in spaces}

    items = []
    for row in rows:
        steps = (
            (
                await session.execute(
                    select(SolveRefStep)
                    .where(SolveRefStep.problem_id == row.id)
                    .order_by(SolveRefStep.ordinal)
                )
            )
            .scalars()
            .all()
        )
        items.append(
            {
                "id": str(row.id),
                "space_id": str(row.space_id),
                "book_name": book_names.get(row.space_id, ""),
                "node_id": str(row.node_id),
                "ordinal": row.ordinal,
                "title": row.title,
                "statement_md": row.statement_md,
                "answer_md": row.answer_md,
                "status": row.status.value,
                "first_error_idx": row.first_error_idx,
                "ref_steps": [
                    {"ordinal": step.ordinal, "step_md": step.step_md, "kind": step.kind}
                    for step in steps
                ],
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
        )
    pages = max(1, -(-total // size))
    return ok(
        {"items": items, "meta": {"page": page, "size": size, "total": total, "pages": pages}}
    )


@router.post("/solve/problems/{problem_id}/review", summary="审核抽取题目（发布/驳回）")
async def review_problem(
    problem_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
    action: str = Query(...),
    first_error_idx: int | None = Query(default=None, ge=0, le=60),
) -> dict[str, Any]:
    """Publish or reject one extracted problem; audited as solve_review.

    Args:
        problem_id: the problem row id.
        request: incoming request (audit IP).
        session: request-scoped session.
        current: authenticated admin.
        action: ``publish`` or ``reject``.
        first_error_idx: optional standard first-wrong-step index (0-based),
            stored server-side only; used by the correction flow's step1 gate.

    Returns:
        dict[str, Any]: the updated status.

    Raises:
        BadRequest: unknown action.
        NotFound: no such problem.
    """
    if action not in _ACTIONS:
        raise BadRequest("action 必须是 publish 或 reject", code=ErrorCode.BAD_REQUEST)
    pid = parse_uuid_param(problem_id, what="problem_id")
    problem = await session.get(SolveProblem, pid)
    if problem is None:
        raise NotFound("题目不存在")
    old_status = problem.status.value
    problem.status = _ACTIONS[action]
    if first_error_idx is not None:
        problem.first_error_idx = first_error_idx
    await write_audit(
        session,
        action=AuditAction.SOLVE_REVIEW,
        actor_user_id=current.user.id,
        target_type="solve_problem",
        target_id=str(problem.id),
        ip=request_ip(request),
        detail={
            "action": action,
            "old_status": old_status,
            "new_status": problem.status.value,
            "space_id": str(problem.space_id),
            "first_error_idx": first_error_idx,
        },
    )
    await session.commit()
    return ok({"id": str(problem.id), "status": problem.status.value})


@router.get("/solve/pool-status", summary="大题模型池繁忙度（只读）")
async def pool_status_view(
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Busy-state projection of the dedicated solve model pool (v2.0.4).

    任务分配按「在途 / 权重」挑最闲的条目，冷却中的条目跳过；本端点把同一
    份状态回显给后台表单，让运营看得见「谁在忙、谁在冷却、深度思考开没开」。
    只读，不写审计；**绝不回显** base_url 与 api_key（I19 门禁一口径）。

    Args:
        session: request-scoped session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``{configured, entries:[{label, model, weight,
        inflight, cooldown_remaining, max_concurrency, enable_thinking,
        has_own_endpoint, has_own_key}]}``。
    """
    from app.services.solve.pool import pool_status

    return ok(await pool_status(session))


@router.post("/solve/pool-probe", summary="实时检测大题模型池健康")
async def pool_probe(
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Probe every solve pool entry live (v2.0.6 需求⑧).

    探测证明恢复健康的条目立即解除冷却，马上重新参与调度；走默认网关的
    条目由通道巡检覆盖，这里只标注。结果只含固定分类文案与延迟，绝不回显
    base_url 与 api_key。

    Args:
        session: request-scoped session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``items``（label/model＋探测形状）。
    """
    from app.services.channel_probe import probe_solve_pool

    return ok(await probe_solve_pool(session))


@router.get("/solve/pool-probes", summary="大题模型池健康缓存")
async def pool_probes(
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Cached solve pool probe results (no upstream calls).

    Args:
        session: request-scoped session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``items``；未检测过的条目缺席。
    """
    from app.services.channel_probe import read_solve_pool_probes

    return ok({"items": await read_solve_pool_probes(session)})


@router.get("/solve/ink-status", summary="手写识别是否可用及原因")
async def solve_ink_status(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Tell the operator whether the switch or the credentials are missing.

    Args:
        session: request-scoped session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``{switched_on, has_credentials}``; never the values.
    """
    from app.services.solve.ink_billing import ink_status

    return ok(await ink_status(session))


@router.get("/solve/economics", summary="大题陪写商业化看板：定价明细与最近 30 天利润率")
async def solve_economics(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """v4.6.0：每道题成本、按目标利润率算出的价格、通行证报价与最近 30 天利润率.

    成本有估计与实测两种口径；30 天利润率含免费题与通行证。只读。
    """
    from app.services.solve.billing import economics

    return ok(await economics(session))


@router.post("/solve/apk-check", summary="手动检查并镜像最新 APK 安装包")
async def apk_check(
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Force one GitHub scan + mirror sync (V2.0.3 后台「检查更新」按钮).

    与定时巡检同一服务函数，忽略巡检开关；慢网下先返回 ``pending``，下载在后台继续。任何网络失败
    都渲染成带人话 message 的正常响应（不 5xx），已镜像旧版继续可用。

    Args:
        request: incoming request (audit IP).
        session: request-scoped session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``{latest_version, current_version, update_available,
        message}``（前端 ApkCheckOut 契约），成功镜像时另带 filename。
    """
    from app.services.apk_mirror import sync_with_patience

    result = await sync_with_patience()
    await write_audit(
        session,
        action=AuditAction.CONFIG_UPDATE,
        actor_user_id=current.user.id,
        target_type="apk_mirror",
        target_id=None,
        ip=request_ip(request),
        detail=result,
    )
    await session.commit()
    return ok(result)
