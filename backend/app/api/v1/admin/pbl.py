"""Operator console for 「PBL 与内容源」 (V2.3.0).

内容只有这一个入口：登记来源 → 导入/编辑/AI 草稿 → 人工审核 → 发布。每一次放行、
下架、投诉处理都写审计。后台是**唯一**能看到答案与判据的地方；学生端响应由
``services/pbl/projection.py`` 的白名单产出，与这里没有共用的序列化函数。
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentAdmin
from app.api.v1.ai import Gateway
from app.core.deps import DbSession, parse_uuid_param, request_ip
from app.core.errors import BadRequest, Conflict, NotFound
from app.models.enums import (
    AuditAction,
    PblMicroStatus,
    PblSessionStatus,
    PblSourceStatus,
    PblTakedownStatus,
)
from app.models.pbl import (
    ContentSource,
    PblMicro,
    PblMicroKnowledge,
    PblPath,
    PblSession,
    PblTakedown,
)
from app.models.prompt_template import PromptTemplate, prompt_fingerprint
from app.schemas.common import ok
from app.services.audit import write_audit
from app.services.config_service import set_config
from app.services.pbl import admin_ops, coach, prompts
from app.services.pbl.schema import (
    DIFFICULTIES,
    DIMENSIONS,
    LANGS,
    SOURCE_KINDS,
    STEP_KINDS,
    SUBJECTS,
    validate_micro,
    validate_path,
    validate_source,
)

__all__ = ["router"]

router = APIRouter(prefix="/pbl", tags=["admin-pbl"])

_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PackBody(_Body):
    """A content pack plus how to apply it."""

    payload: Any
    dry_run: bool = True
    update: bool = False


class MicroBody(_Body):
    """One micro as authoring JSON."""

    pack: dict[str, Any]


class ReviewBody(_Body):
    """Batch lifecycle action."""

    ids: list[str] = Field(min_length=1, max_length=200)
    action: Literal["publish", "submit", "reject", "archive"]
    note: str = Field(default="", max_length=500)


class SourceBody(_Body):
    """One content source as authoring JSON."""

    spec: dict[str, Any]


class SourceReviewBody(_Body):
    """Approve or reject one source."""

    action: Literal["approve", "reject"]
    note: str = Field(default="", max_length=500)


class PathBody(_Body):
    """One path as authoring JSON."""

    spec: dict[str, Any]


class DraftBody(_Body):
    """Workbench input: facts of a real problem, never its copyrighted text."""

    brief: str = Field(min_length=30, max_length=6000)
    count: int = Field(default=2, ge=1, le=3)
    source_code: str = Field(default="", max_length=64)
    source_ref: str = Field(default="", max_length=200)
    #: v3.9.0：engineering 出带互动实验（sim）的工程类草稿。
    domain: Literal["math", "engineering"] = "math"


class PromptBody(_Body):
    """A new prompt version."""

    version: str = Field(min_length=1, max_length=32)
    content: str = Field(min_length=20, max_length=6000)
    activate: bool = True


class ActivateBody(_Body):
    """Switch the active version of one prompt."""

    version: str = Field(min_length=1, max_length=32)


class TakedownBody(_Body):
    """Next state of a complaint."""

    status: Literal["suspended", "reviewing", "restored", "removed"]
    note: str = Field(default="", max_length=500)


async def _audit(
    session: AsyncSession,
    request: Request,
    current: CurrentAdmin,
    action: AuditAction,
    target_type: str,
    target_id: str,
    /,
    **detail: Any,
) -> None:
    await write_audit(
        session,
        action=action,
        actor_user_id=current.user.id,
        target_type=target_type,
        target_id=target_id,
        ip=request_ip(request),
        detail=detail,
    )


async def _micro_or_404(session: AsyncSession, micro_id: str) -> PblMicro:
    micro = await session.get(PblMicro, parse_uuid_param(micro_id, what="micro_id"))
    if micro is None:
        raise NotFound("微项目不存在")
    return micro


# ---------------------------------------------------------------------------
# 元数据与看板
# ---------------------------------------------------------------------------


@router.get("/meta", summary="表单选项与计数")
async def meta(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Vocabulary for the forms plus the badge counts of the console tabs."""
    counts = dict(
        (await session.execute(select(PblMicro.status, func.count()).group_by(PblMicro.status)))
        .tuples()
        .all()
    )
    sources_pending = await session.scalar(
        select(func.count())
        .select_from(ContentSource)
        .where(ContentSource.review_status == PblSourceStatus.PENDING)
    )
    cases_open = await session.scalar(
        select(func.count())
        .select_from(PblTakedown)
        .where(
            PblTakedown.status.in_(
                [
                    PblTakedownStatus.RECEIVED,
                    PblTakedownStatus.SUSPENDED,
                    PblTakedownStatus.REVIEWING,
                ]
            )
        )
    )

    def options(table: dict[str, str]) -> list[dict[str, str]]:
        return [{"value": k, "label": v} for k, v in table.items()]

    return ok(
        {
            "format": admin_ops.PACK_FORMAT,
            "subjects": list(SUBJECTS),
            "dimensions": options(DIMENSIONS),
            "difficulties": options(DIFFICULTIES),
            "langs": options(LANGS),
            "step_kinds": options(STEP_KINDS),
            "source_kinds": options(SOURCE_KINDS),
            "counts": {s.value: int(counts.get(s, 0)) for s in PblMicroStatus},
            "sources_pending": int(sources_pending or 0),
            "cases_open": int(cases_open or 0),
        }
    )


@router.get("/stats", summary="试点看板")
async def stats(
    session: DbSession, current: CurrentAdmin, days: int = Query(default=30, ge=1, le=365)
) -> dict[str, Any]:
    """Pilot metrics aggregated from the existing tables."""
    return ok(await admin_ops.pilot_stats(session, days=days))


# ---------------------------------------------------------------------------
# 微项目
# ---------------------------------------------------------------------------


@router.get("/micros", summary="微项目列表（待审优先）")
async def list_micros(
    session: DbSession,
    current: CurrentAdmin,
    status: str | None = Query(default=None),
    q: str = Query(default="", max_length=60),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    """Paginated list with knowledge points and completion counts."""
    stmt = select(PblMicro)
    if status is not None:
        if status not in {s.value for s in PblMicroStatus}:
            raise BadRequest("status 不正确")
        stmt = stmt.where(PblMicro.status == status)
    if q.strip():
        needle = "%" + re.sub(r"([\\%_])", r"\\\1", q.strip()) + "%"
        stmt = stmt.where(
            or_(
                PblMicro.title.ilike(needle, escape="\\"),
                PblMicro.code.ilike(needle, escape="\\"),
                PblMicro.id.in_(
                    select(PblMicroKnowledge.micro_id).where(
                        PblMicroKnowledge.name.ilike(needle, escape="\\")
                    )
                ),
            )
        )
    total = int(await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = (
        (
            await session.execute(
                stmt.order_by(
                    case((PblMicro.status == PblMicroStatus.PENDING, 0), else_=1),
                    PblMicro.updated_at.desc(),
                    PblMicro.code,
                )
                .offset((page - 1) * size)
                .limit(size)
            )
        )
        .scalars()
        .all()
    )
    ids = [m.id for m in rows]
    names: dict[uuid.UUID, list[str]] = {}
    for micro_id, name in (
        await session.execute(
            select(PblMicroKnowledge.micro_id, PblMicroKnowledge.name)
            .where(PblMicroKnowledge.micro_id.in_(ids))
            .order_by(PblMicroKnowledge.ordinal)
        )
    ).all():
        names.setdefault(micro_id, []).append(name)
    usage = {
        micro_id: (int(starts), int(done or 0))
        for micro_id, starts, done in (
            await session.execute(
                select(
                    PblSession.micro_id,
                    func.count(),
                    func.sum(case((PblSession.status == PblSessionStatus.COMPLETED, 1), else_=0)),
                )
                .where(PblSession.micro_id.in_(ids))
                .group_by(PblSession.micro_id)
            )
        ).all()
    }
    sources = {
        s.id: s
        for s in (
            await session.execute(
                select(ContentSource).where(
                    ContentSource.id.in_({m.source_id for m in rows if m.source_id})
                )
            )
        ).scalars()
    }
    items = []
    for micro in rows:
        source = sources.get(micro.source_id) if micro.source_id else None
        starts, done = usage.get(micro.id, (0, 0))
        items.append(
            {
                "id": str(micro.id),
                "code": micro.code,
                "title": micro.title,
                "subject": micro.subject,
                "dimension": DIMENSIONS.get(micro.dimension, micro.dimension),
                "difficulty": DIFFICULTIES.get(micro.difficulty, micro.difficulty),
                "minutes": micro.minutes,
                "knowledge": names.get(micro.id, []),
                "tags": list(micro.tags or []),
                "source": f"{source.title} {micro.source_ref}".strip() if source else "",
                "source_status": source.review_status.value if source else None,
                "status": micro.status.value,
                "review_note": micro.review_note,
                "origin": micro.origin,
                "version": micro.version,
                "starts": starts,
                "completed": done,
                "updated_at": micro.updated_at.isoformat(),
            }
        )
    return ok(
        {
            "items": items,
            "meta": {
                "page": page,
                "size": size,
                "total": total,
                "pages": max(1, -(-total // size)),
            },
        }
    )


@router.get("/micros/{micro_id}", summary="微项目详情（含答案）")
async def get_micro(micro_id: str, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Full authoring JSON plus what still blocks publication."""
    micro = await _micro_or_404(session, micro_id)
    pack = await admin_ops.pack_of(session, micro)
    _draft, report = validate_micro(pack)
    return ok(
        {
            "id": str(micro.id),
            "status": micro.status.value,
            "version": micro.version,
            "origin": micro.origin,
            "review_note": micro.review_note,
            "pack": pack,
            "warnings": report.warnings,
            "blockers": await admin_ops.blockers_for(session, micro),
        }
    )


@router.post("/validate", summary="校验一个微项目（不落库）")
async def validate(body: MicroBody, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Dry validation for the editor."""
    _draft, report = validate_micro(body.pack)
    return ok({"ok": report.ok, "errors": report.errors, "warnings": report.warnings})


@router.post("/preview-steps", summary="按学生视图预览每一步（不落库）")
async def preview_steps(body: MicroBody, session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """v4.0.0：每一步的学生视图 + 参考答案，用与学生端完全相同的投影生成。

    新题型（分镜、先算再验、诊断、先猜再验、写公式、拟合）的预览都靠它；判题仍要「校验」。
    """
    from app.services.pbl.projection import answer_view, step_view

    draft, report = validate_micro(body.pack)
    steps: list[dict[str, Any]] = []
    if draft is not None:
        code = draft.code or "preview"
        titles = {b["id"]: b["title"] for b in draft.content["thread"]["blocks"]}
        for step in draft.content["steps"]:
            try:
                face = step_view(code, step, block_title=titles.get(step["block"], ""))
                answer = answer_view(code, step)
            except (KeyError, TypeError, ValueError):
                # 有校验错误的步骤可能缺字段：跳过它，错误清单里会写清楚。
                continue
            steps.append({"face": face, "answer_md": answer})
    return ok({"ok": report.ok, "errors": report.errors, "warnings": report.warnings, "steps": steps})


@router.post("/micros", summary="新建微项目")
async def create_micro(
    body: MicroBody, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Create one micro; it lands in the review queue."""
    draft, report = validate_micro(body.pack)
    if draft is None or report.errors:
        return ok({"ok": False, "errors": report.errors, "warnings": report.warnings})
    taken = await session.scalar(select(PblMicro.id).where(PblMicro.code == draft.code))
    if taken is not None:
        return ok({"ok": False, "errors": [f"code：「{draft.code}」已被占用"], "warnings": []})
    micro, _changed = await admin_ops.save_micro(
        session, draft, micro=None, actor_id=current.user.id, origin="manual"
    )
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_MICRO_EDIT,
        "pbl_micro",
        str(micro.id),
        code=micro.code,
        created=True,
    )
    await session.commit()
    return ok({"ok": True, "id": str(micro.id), "errors": [], "warnings": report.warnings})


@router.put("/micros/{micro_id}", summary="保存微项目")
async def update_micro(
    micro_id: str, body: MicroBody, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Save edits. A published micro stays live only while it still qualifies."""
    micro = await _micro_or_404(session, micro_id)
    draft, report = validate_micro(body.pack)
    errors = list(report.errors)
    if draft is not None and draft.code != micro.code:
        errors.append("code 是学习记录与路径的引用键，建好后不能改")
    if draft is None or errors:
        return ok({"ok": False, "errors": errors, "warnings": report.warnings})
    _row, changed = await admin_ops.save_micro(
        session, draft, micro=micro, actor_id=current.user.id, origin=micro.origin
    )
    warnings = list(report.warnings)
    if micro.status == PblMicroStatus.PUBLISHED:
        blockers = await admin_ops.blockers_for(session, micro)
        if blockers:
            micro.status = PblMicroStatus.PENDING
            warnings = [*blockers, "已自动转为待审核，学生端暂时看不到", *warnings]
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_MICRO_EDIT,
        "pbl_micro",
        str(micro.id),
        code=micro.code,
        changed=changed,
        version=micro.version,
    )
    await session.commit()
    return ok({"ok": True, "id": str(micro.id), "errors": [], "warnings": warnings})


@router.delete("/micros/{micro_id}", summary="删除微项目")
async def delete_micro(
    micro_id: str, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Delete an unpublished micro nobody has studied; otherwise archive it."""
    micro = await _micro_or_404(session, micro_id)
    if micro.status == PblMicroStatus.PUBLISHED:
        raise Conflict("已发布的微项目请先下架")
    used = await session.scalar(
        select(PblSession.id).where(PblSession.micro_id == micro.id).limit(1)
    )
    if used is not None:
        raise Conflict("已有学生的学习记录挂在它上面，只能下架，不能删除")
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_MICRO_EDIT,
        "pbl_micro",
        str(micro.id),
        code=micro.code,
        deleted=True,
    )
    await session.delete(micro)
    await session.commit()
    return ok({"deleted": True})


@router.post("/micros/review", summary="批量审核：发布 / 退回 / 下架")
async def review_micros(
    body: ReviewBody, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Apply one lifecycle action to many micros, each on its own merits."""
    results = []
    for raw_id in dict.fromkeys(body.ids):
        micro = await _micro_or_404(session, raw_id)
        before = micro.status.value
        reasons = await admin_ops.apply_review(session, micro, body.action, note=body.note)
        results.append(
            {
                "id": raw_id,
                "title": micro.title,
                "ok": not reasons,
                "reasons": reasons,
                "status": micro.status.value,
            }
        )
        if not reasons:
            await _audit(
                session,
                request,
                current,
                AuditAction.PBL_MICRO_REVIEW,
                "pbl_micro",
                str(micro.id),
                code=micro.code,
                action=body.action,
                before=before,
                after=micro.status.value,
                note=body.note,
            )
    await session.commit()
    done = sum(1 for r in results if r["ok"])
    return ok({"results": results, "done": done, "blocked": len(results) - done})


# ---------------------------------------------------------------------------
# 内容包
# ---------------------------------------------------------------------------


@router.post("/import", summary="导入内容包（默认只校验）")
async def import_pack(
    body: PackBody, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Validate or import one JSON pack."""
    report = await admin_ops.import_pack(
        session, body.payload, actor_id=current.user.id, dry_run=body.dry_run, update=body.update
    )
    if body.dry_run:
        await session.rollback()
        return ok(report)
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_IMPORT,
        "pbl_pack",
        "import",
        summary=report["summary"],
        update=body.update,
    )
    await session.commit()
    return ok(report)


@router.post("/starter-pack", summary="装载内置的内容包")
async def install_starter(
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
    pack: Literal["starter", "robotics", "robotics_v2"] = "starter",
) -> dict[str, Any]:
    """Load a built-in pack (math starter, the v3.9.0 robotics lessons, or the v4.0.0 deepening).

    深化包要把两条老路径改为引用新课，所以以「覆盖已有 code」方式装载；内容源内容相同时不会变动。
    """
    report = await admin_ops.import_pack(
        session,
        admin_ops.bundled_pack(pack),
        actor_id=current.user.id,
        dry_run=False,
        update=pack == "robotics_v2",
        origin="starter",
    )
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_IMPORT,
        "pbl_pack",
        pack,
        summary=report["summary"],
    )
    await session.commit()
    return ok(report)


@router.get("/export", summary="导出内容包")
async def export_pack(
    session: DbSession, current: CurrentAdmin, codes: str = Query(default="", max_length=8000)
) -> dict[str, Any]:
    """Export selected micros, or the whole library."""
    wanted = [c.strip() for c in codes.split(",") if c.strip()]
    return ok(await admin_ops.export_pack(session, wanted or None))


@router.get("/template", summary="内容包模板")
async def template(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """A working example: the first starter micro with its source."""
    pack = admin_ops.starter_pack()
    first = pack["micros"][0]
    code = first.get("source", {}).get("code")
    return ok(
        {
            "format": admin_ops.PACK_FORMAT,
            "sources": [s for s in pack["sources"] if s["code"] == code],
            "micros": [first],
            "paths": [],
        }
    )


@router.get("/sim-models", summary="互动实验可用的仿真模型")
async def sim_models(current: CurrentAdmin) -> dict[str, Any]:
    """Registered models with inputs, bounds and metrics: what a ``sim`` step may use."""
    from app.services.pbl.sim import catalog

    return ok({"items": catalog()})


@router.post("/drafts", summary="卡点拆解工作台：AI 出草稿")
async def make_drafts(
    body: DraftBody, request: Request, gateway: Gateway, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Generate draft packs; nothing is stored until the operator saves them."""
    bundle = "robotics" if body.domain == "engineering" else "starter"
    example = admin_ops.bundled_pack(bundle)["micros"][0]
    packs, reason = await coach.draft_micros(
        session, gateway, brief=body.brief, count=body.count, example=example, domain=body.domain
    )
    items = []
    for pack in packs:
        pack["source"] = {"code": body.source_code, "ref": body.source_ref}
        _draft, report = validate_micro(pack)
        items.append({"pack": pack, "errors": report.errors, "warnings": report.warnings})
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_IMPORT,
        "pbl_pack",
        "draft",
        wanted=body.count,
        got=len(items),
        domain=body.domain,
    )
    await session.commit()
    return ok({"items": items, "reason": reason})


# ---------------------------------------------------------------------------
# 内容源
# ---------------------------------------------------------------------------


@router.get("/sources", summary="内容源注册表（待审优先）")
async def list_sources(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Every registered source with how many micros cite it."""
    used = dict(
        (
            await session.execute(
                select(PblMicro.source_id, func.count()).group_by(PblMicro.source_id)
            )
        )
        .tuples()
        .all()
    )
    rows = (
        (
            await session.execute(
                select(ContentSource).order_by(
                    case((ContentSource.review_status == PblSourceStatus.PENDING, 0), else_=1),
                    ContentSource.code,
                )
            )
        )
        .scalars()
        .all()
    )
    return ok(
        {
            "items": [
                {
                    "id": str(s.id),
                    **admin_ops.source_spec(s),
                    "kind_label": SOURCE_KINDS.get(s.kind, s.kind),
                    "review_status": s.review_status.value,
                    "micros": int(used.get(s.id, 0)),
                }
                for s in rows
            ]
        }
    )


@router.post("/sources", summary="登记内容源")
async def create_source(
    body: SourceBody, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Register one source as pending."""
    spec, report = validate_source(body.spec)
    if report.ok:
        taken = await session.scalar(
            select(ContentSource.id).where(ContentSource.code == spec["code"])
        )
        if taken is not None:
            report.err("code", f"「{spec['code']}」已被占用")
    if not report.ok:
        return ok({"ok": False, "errors": report.errors, "warnings": report.warnings})
    source = ContentSource(**spec)
    session.add(source)
    await session.flush()
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_SOURCE_REVIEW,
        "content_source",
        str(source.id),
        code=source.code,
        action="create",
    )
    await session.commit()
    return ok({"ok": True, "id": str(source.id), "errors": [], "warnings": report.warnings})


async def _source_or_404(session: AsyncSession, source_id: str) -> ContentSource:
    source = await session.get(ContentSource, parse_uuid_param(source_id, what="source_id"))
    if source is None:
        raise NotFound("内容源不存在")
    return source


@router.put("/sources/{source_id}", summary="修改内容源")
async def update_source(
    source_id: str, body: SourceBody, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Edit a source. Changing licence or link sends it back to review."""
    source = await _source_or_404(session, source_id)
    spec, report = validate_source(body.spec)
    if report.ok and spec["code"] != source.code:
        report.err("code", "内容包靠它引用来源，建好后不能改")
    if not report.ok:
        return ok({"ok": False, "errors": report.errors, "warnings": report.warnings})
    sensitive = ("url", "license_spdx", "license_tier", "attribution", "kind")
    warnings = list(report.warnings)
    if any(getattr(source, k) != spec[k] for k in sensitive):
        if source.review_status == PblSourceStatus.APPROVED:
            warnings.append("许可或链接有改动，需要重新审核；已发布的微项目不受影响")
        source.review_status = PblSourceStatus.PENDING
    for key, value in spec.items():
        setattr(source, key, value)
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_SOURCE_REVIEW,
        "content_source",
        str(source.id),
        code=source.code,
        action="edit",
    )
    await session.commit()
    return ok({"ok": True, "id": str(source.id), "errors": [], "warnings": warnings})


@router.post("/sources/{source_id}/review", summary="审核内容源")
async def review_source(
    source_id: str,
    body: SourceReviewBody,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Approve or reject one source."""
    source = await _source_or_404(session, source_id)
    if body.action == "approve" and not source.url:
        raise BadRequest("先补上官方链接再通过：学生端页脚要能点到出处")
    source.review_status = (
        PblSourceStatus.APPROVED if body.action == "approve" else PblSourceStatus.REJECTED
    )
    source.reviewed_by = current.user.id
    source.reviewed_at = datetime.now(UTC)
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_SOURCE_REVIEW,
        "content_source",
        str(source.id),
        code=source.code,
        action=body.action,
        note=body.note,
    )
    await session.commit()
    return ok({"id": str(source.id), "review_status": source.review_status.value})


@router.delete("/sources/{source_id}", summary="删除内容源")
async def delete_source(
    source_id: str, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Delete a source nothing cites."""
    source = await _source_or_404(session, source_id)
    used = await session.scalar(
        select(func.count()).select_from(PblMicro).where(PblMicro.source_id == source.id)
    )
    if used:
        raise Conflict(f"还有 {used} 个微项目引用它，不能删除")
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_SOURCE_REVIEW,
        "content_source",
        str(source.id),
        code=source.code,
        action="delete",
    )
    await session.delete(source)
    await session.commit()
    return ok({"deleted": True})


# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------


@router.get("/paths", summary="路径列表")
async def list_paths(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Every path with the state of its items."""
    micros = {
        code: (title, status.value)
        for code, title, status in (
            await session.execute(select(PblMicro.code, PblMicro.title, PblMicro.status))
        ).all()
    }
    rows = (
        (await session.execute(select(PblPath).order_by(PblPath.ordinal, PblPath.code)))
        .scalars()
        .all()
    )
    return ok(
        {
            "items": [
                {
                    "id": str(p.id),
                    **admin_ops.path_spec(p),
                    "micros": [
                        {
                            "code": c,
                            "title": micros.get(c, (c, "missing"))[0],
                            "status": micros.get(c, (c, "missing"))[1],
                        }
                        for c in p.items
                    ],
                }
                for p in rows
            ]
        }
    )


@router.post("/paths", summary="保存路径（按 code 新建或覆盖）")
async def save_path(
    body: PathBody, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Create or overwrite one path by code."""
    spec, report = validate_path(body.spec)
    if report.ok:
        known = set(
            (await session.execute(select(PblMicro.code).where(PblMicro.code.in_(spec["items"]))))
            .scalars()
            .all()
        )
        lost = [c for c in spec["items"] if c not in known]
        if lost:
            report.err("items", f"微项目不存在：{'、'.join(lost)}")
    if not report.ok:
        return ok({"ok": False, "errors": report.errors, "warnings": report.warnings})
    path = (
        await session.execute(select(PblPath).where(PblPath.code == spec["code"]))
    ).scalar_one_or_none()
    if path is None:
        path = PblPath(**spec)
        session.add(path)
    else:
        for key, value in spec.items():
            setattr(path, key, value)
    await session.flush()
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_PATH_EDIT,
        "pbl_path",
        str(path.id),
        code=path.code,
        published=path.published,
    )
    await session.commit()
    return ok({"ok": True, "id": str(path.id), "errors": [], "warnings": report.warnings})


@router.delete("/paths/{path_id}", summary="删除路径")
async def delete_path(
    path_id: str, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Delete a path; paid reviews hang off it, so a reviewed path only goes offline."""
    path = await session.get(PblPath, parse_uuid_param(path_id, what="path_id"))
    if path is None:
        raise NotFound("路径不存在")
    from app.models.pbl import PblPathReview

    used = await session.scalar(
        select(PblPathReview.id).where(PblPathReview.path_id == path.id).limit(1)
    )
    if used is not None:
        raise Conflict("已有学生在这条路径上做过付费评审，请改为下线而不是删除")
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_PATH_EDIT,
        "pbl_path",
        str(path.id),
        code=path.code,
        deleted=True,
    )
    await session.delete(path)
    await session.commit()
    return ok({"deleted": True})


# ---------------------------------------------------------------------------
# 提示词版本
# ---------------------------------------------------------------------------


@router.get("/prompts", summary="提示词与版本")
async def list_prompts(
    session: DbSession,
    current: CurrentAdmin,
    domain: Literal["math", "engineering", "studio"] = "math",
) -> dict[str, Any]:
    """PBL prompts of one domain, their versions and which one is live.

    v3.9.0 起工程类学科有自己的一组教练提示词，后台按「数学 / 工程」分开列。
    """
    active = await prompts.active_versions(session)
    rows = (
        (
            await session.execute(
                select(PromptTemplate)
                .where(PromptTemplate.name.in_(list(prompts.PROMPTS)))
                .order_by(PromptTemplate.name, PromptTemplate.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    items = []
    wanted = domain if domain in ("engineering", "studio") else "math"
    for name, default in prompts.PROMPTS.items():
        if prompts.prompt_domain(name) != wanted:
            continue
        own = [r for r in rows if r.name == name and r.version != prompts.DEFAULT_VERSION]
        guard = prompts.guard_for(name)
        items.append(
            {
                "name": name,
                "label": prompts.PROMPT_LABELS[name],
                "active": active.get(name, prompts.DEFAULT_VERSION),
                "guard": guard.strip(),
                "versions": [
                    *[
                        {
                            "version": r.version,
                            "content": r.content,
                            "created_at": r.created_at.isoformat(),
                            "builtin": False,
                        }
                        for r in own
                    ],
                    {
                        "version": prompts.DEFAULT_VERSION,
                        "content": default,
                        "created_at": None,
                        "builtin": True,
                    },
                ],
            }
        )
    return ok({"items": items})


def _prompt_name(name: str) -> str:
    if name not in prompts.PROMPTS:
        raise NotFound("没有这个提示词")
    return name


@router.post("/prompts/{name}", summary="新增提示词版本")
async def add_prompt(
    name: str, body: PromptBody, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Versions are immutable: changing a prompt means adding a version."""
    _prompt_name(name)
    if not _VERSION_RE.match(body.version):
        raise BadRequest("版本号只能用字母、数字、点、横线和下划线")
    taken = await session.scalar(
        select(PromptTemplate.id).where(
            PromptTemplate.name == name, PromptTemplate.version == body.version
        )
    )
    if taken is not None or body.version == prompts.DEFAULT_VERSION:
        raise Conflict("这个版本号已经用过，版本一经保存不可修改，请换一个号")
    content = body.content.strip()
    session.add(
        PromptTemplate(
            name=name,
            version=body.version,
            content=content,
            content_hash=prompt_fingerprint(content),
            source_ref="admin console",
        )
    )
    await session.flush()
    if body.activate:
        active = await prompts.active_versions(session)
        await set_config(session, prompts.ACTIVE_KEY, {**active, name: body.version})
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_PROMPT_UPDATE,
        "prompt",
        name,
        version=body.version,
        activate=body.activate,
    )
    await session.commit()
    return ok({"name": name, "version": body.version, "active": body.activate})


@router.post("/prompts/{name}/activate", summary="切换生效版本")
async def activate_prompt(
    name: str, body: ActivateBody, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Roll forward or back to any stored version."""
    _prompt_name(name)
    if body.version != prompts.DEFAULT_VERSION:
        exists = await session.scalar(
            select(PromptTemplate.id).where(
                PromptTemplate.name == name, PromptTemplate.version == body.version
            )
        )
        if exists is None:
            raise NotFound("没有这个版本")
    active = await prompts.active_versions(session)
    await set_config(session, prompts.ACTIVE_KEY, {**active, name: body.version})
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_PROMPT_UPDATE,
        "prompt",
        name,
        version=body.version,
        activate=True,
    )
    await session.commit()
    return ok({"name": name, "active": body.version})


# ---------------------------------------------------------------------------
# 版权投诉
# ---------------------------------------------------------------------------


@router.get("/takedowns", summary="版权投诉单")
async def list_takedowns(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Open cases first."""
    closed = [PblTakedownStatus.RESTORED, PblTakedownStatus.REMOVED]
    rows = (
        (
            await session.execute(
                select(PblTakedown)
                .order_by(
                    case((PblTakedown.status.in_(closed), 1), else_=0),
                    PblTakedown.created_at.desc(),
                )
                .limit(200)
            )
        )
        .scalars()
        .all()
    )
    return ok(
        {
            "items": [
                {
                    "id": str(c.id),
                    "micro_title": c.micro_title,
                    "contact": c.contact,
                    "reason": c.reason,
                    "status": c.status.value,
                    "history": list(c.history or []),
                    "created_at": c.created_at.isoformat(),
                }
                for c in rows
            ]
        }
    )


@router.post("/takedowns/{case_id}", summary="推进投诉处理")
async def move_takedown(
    case_id: str, body: TakedownBody, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Advance one complaint; suspension hides the micro immediately."""
    record = await session.get(
        PblTakedown, parse_uuid_param(case_id, what="case_id"), with_for_update=True
    )
    if record is None:
        raise NotFound("投诉单不存在")
    before = record.status.value
    await admin_ops.advance_takedown(
        session, record, PblTakedownStatus(body.status), note=body.note, actor=str(current.user.id)
    )
    await _audit(
        session,
        request,
        current,
        AuditAction.PBL_TAKEDOWN,
        "pbl_takedown",
        str(record.id),
        before=before,
        after=body.status,
        note=body.note,
    )
    await session.commit()
    return ok({"id": str(record.id), "status": record.status.value})
