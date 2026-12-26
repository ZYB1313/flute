"""Operator side: import/export, publish gate, starter pack, takedowns, stats.

「后续数据通过管理员后台加到平台上」的落点。一个内容包就是一个 JSON 文件
（:data:`PACK_FORMAT`），可以同时带内容源、微项目和路径；导入先干跑出报告，再落库。

闸门只有一条且没有旁路：**任何新增或被改动过的内容都先进待审核**，学生端只看
``published``。批量导入、AI 草稿、起步内容包都不例外。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, Conflict, NotFound
from app.models.enums import (
    PblMicroStatus,
    PblSessionStatus,
    PblSourceStatus,
    PblTakedownStatus,
)
from app.models.pbl import (
    ContentSource,
    PblEvent,
    PblL4Unlock,
    PblMastery,
    PblMicro,
    PblMicroKnowledge,
    PblPath,
    PblPathReview,
    PblSession,
    PblTakedown,
)
from app.services.pbl.schema import (
    MicroDraft,
    content_fingerprint,
    publish_blockers,
    validate_micro,
    validate_path,
    validate_source,
)

__all__ = [
    "BUNDLED_PACKS",
    "PACK_FORMAT",
    "advance_takedown",
    "apply_review",
    "blockers_for",
    "bundled_pack",
    "export_pack",
    "import_pack",
    "pack_of",
    "pilot_stats",
    "save_micro",
    "starter_pack",
]

PACK_FORMAT: Final[str] = "flute-pbl/1"
MAX_PACK_ITEMS: Final[int] = 200
_CONTENT: Final[Path] = Path(__file__).resolve().parents[2] / "content" / "pbl"
#: 内置内容包。``starter`` 是数学建模起步包（「示例模板」取它的第一个微项目）；
#: ``robotics`` 是 v3.9.0 的机器人互动课。后台分别装载，互不覆盖。
BUNDLED_PACKS: Final[dict[str, tuple[str, str]]] = {
    "starter": ("starter_pack.json", "数学建模起步包"),
    "robotics": ("robotics_pack.json", "机器人互动课"),
    # v4.0.0：云台 PID、弹道补偿各三节的深化课；需先装载 robotics（路径引用了那里的课）。
    "robotics_v2": ("robotics_v2_pack.json", "机器人深化课（PID 与弹道）"),
}
_BEIJING: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")

#: 投诉状态机：当前状态 -> 允许的下一步。
_TAKEDOWN_NEXT: Final[dict[PblTakedownStatus, frozenset[PblTakedownStatus]]] = {
    PblTakedownStatus.RECEIVED: frozenset(
        {PblTakedownStatus.SUSPENDED, PblTakedownStatus.RESTORED}
    ),
    PblTakedownStatus.SUSPENDED: frozenset({PblTakedownStatus.REVIEWING}),
    PblTakedownStatus.REVIEWING: frozenset({PblTakedownStatus.RESTORED, PblTakedownStatus.REMOVED}),
    PblTakedownStatus.RESTORED: frozenset(),
    PblTakedownStatus.REMOVED: frozenset(),
}


def bundled_pack(name: str) -> dict[str, Any]:
    """One built-in content pack by name (see :data:`BUNDLED_PACKS`)."""
    filename, _label = BUNDLED_PACKS[name]
    return dict(json.loads((_CONTENT / filename).read_text(encoding="utf-8")))


def starter_pack() -> dict[str, Any]:
    """The built-in first batch of content."""
    return bundled_pack("starter")


async def _knowledge_rows(session: AsyncSession, micro_id: uuid.UUID) -> list[PblMicroKnowledge]:
    return list(
        (
            await session.execute(
                select(PblMicroKnowledge)
                .where(PblMicroKnowledge.micro_id == micro_id)
                .order_by(PblMicroKnowledge.ordinal)
            )
        )
        .scalars()
        .all()
    )


async def pack_of(session: AsyncSession, micro: PblMicro) -> dict[str, Any]:
    """Rebuild the authoring JSON of one stored micro (round-trips the validator)."""
    source = await session.get(ContentSource, micro.source_id) if micro.source_id else None
    return {
        "code": micro.code,
        "title": micro.title,
        "hook": micro.hook,
        "question": micro.question,
        "scenario_md": micro.scenario_md,
        "subject": micro.subject,
        "dimension": micro.dimension,
        "difficulty": micro.difficulty,
        "lang": micro.lang,
        "minutes": micro.minutes,
        "tags": list(micro.tags or []),
        "source": {"code": source.code if source else "", "ref": micro.source_ref},
        "knowledge": [
            {"name": k.name, "brief": k.brief, "recall_q": k.recall_q, "recall_a": k.recall_a}
            for k in await _knowledge_rows(session, micro.id)
        ],
        "thread": micro.content.get("thread", {}),
        "steps": micro.content.get("steps", []),
        "delivery": micro.content.get("delivery", {}),
        "demo_md": micro.demo_md,
        # v4.0.0 跨课传值；没有时不写这个键，老内容的往返结果不变。
        **({"carry_in": micro.content["carry_in"]} if micro.content.get("carry_in") else {}),
    }


async def _source_by_code(session: AsyncSession, code: str) -> ContentSource | None:
    if not code:
        return None
    return (
        await session.execute(select(ContentSource).where(ContentSource.code == code))
    ).scalar_one_or_none()


async def save_micro(
    session: AsyncSession,
    draft: MicroDraft,
    *,
    micro: PblMicro | None,
    actor_id: uuid.UUID | None,
    origin: str,
) -> tuple[PblMicro, bool]:
    """Write a validated draft into a new or existing row.

    Args:
        session: database session (caller commits).
        draft: the normalised pack.
        micro: the row to overwrite, or None to insert.
        actor_id: the operator.
        origin: ``manual`` / ``import`` / ``ai`` / ``starter``.

    Returns:
        tuple[PblMicro, bool]: the row and whether anything changed.

    Raises:
        BadRequest: the referenced source code does not exist.
    """
    source = await _source_by_code(session, draft.source_code)
    if draft.source_code and source is None:
        raise BadRequest(f"内容源「{draft.source_code}」还没登记，请先在内容源里添加")
    digest = content_fingerprint(draft)
    meta = (draft.subject, draft.dimension, draft.difficulty, draft.lang, draft.minutes)
    if micro is not None and micro.content_hash == digest:
        old = (micro.subject, micro.dimension, micro.difficulty, micro.lang, micro.minutes)
        if old == meta and list(micro.tags or []) == draft.tags:
            return micro, False
    if micro is None:
        micro = PblMicro(
            code=draft.code,
            status=PblMicroStatus.PENDING,
            origin=origin,
            created_by=actor_id,
            version=0,
        )
        session.add(micro)
    micro.title, micro.hook, micro.question = draft.title, draft.hook, draft.question
    micro.scenario_md, micro.demo_md = draft.scenario_md, draft.demo_md
    micro.subject, micro.dimension, micro.difficulty, micro.lang, micro.minutes = meta
    micro.tags = draft.tags
    micro.source_id = source.id if source else None
    micro.source_ref = draft.source_ref
    micro.content = draft.content
    micro.content_hash = digest
    micro.version += 1
    await session.flush()
    await session.execute(delete(PblMicroKnowledge).where(PblMicroKnowledge.micro_id == micro.id))
    session.add_all(
        PblMicroKnowledge(micro_id=micro.id, ordinal=index, **item)
        for index, item in enumerate(draft.knowledge)
    )
    await session.flush()
    return micro, True


async def blockers_for(session: AsyncSession, micro: PblMicro) -> list[str]:
    """Why this micro cannot be shown to students yet (empty = ready)."""
    draft, report = validate_micro(await pack_of(session, micro))
    if draft is None or report.errors:
        return report.errors
    source = await session.get(ContentSource, micro.source_id) if micro.source_id else None
    reasons = publish_blockers(
        draft,
        source_status=source.review_status.value if source else None,
        source_url=source.url if source else "",
    )
    open_case = await session.scalar(
        select(PblTakedown.id)
        .where(
            PblTakedown.micro_id == micro.id,
            PblTakedown.status.in_(
                [
                    PblTakedownStatus.SUSPENDED,
                    PblTakedownStatus.REVIEWING,
                    PblTakedownStatus.REMOVED,
                ]
            ),
        )
        .limit(1)
    )
    if open_case is not None:
        reasons.append("有未结束的版权投诉，处理完才能重新发布")
    return reasons


async def apply_review(
    session: AsyncSession, micro: PblMicro, action: str, *, note: str = ""
) -> list[str]:
    """Move one micro through its lifecycle.

    Args:
        session: database session (caller commits and audits).
        micro: the row.
        action: ``publish`` / ``submit`` / ``reject`` / ``archive``.
        note: reviewer remark, kept for ``reject``.

    Returns:
        list[str]: blocking reasons; empty when the transition happened.

    Raises:
        BadRequest: unknown action.
    """
    if action == "publish":
        reasons = await blockers_for(session, micro)
        if reasons:
            return reasons
        micro.status = PblMicroStatus.PUBLISHED
        micro.published_at = micro.published_at or datetime.now(UTC)
        micro.review_note = ""
    elif action == "submit":
        micro.status = PblMicroStatus.PENDING
    elif action == "reject":
        micro.status = PblMicroStatus.DRAFT
        micro.review_note = note[:500]
    elif action == "archive":
        micro.status = PblMicroStatus.ARCHIVED
    else:
        raise BadRequest("不支持的操作")
    await session.flush()
    return []


# ---------------------------------------------------------------------------
# 内容包导入导出
# ---------------------------------------------------------------------------


def _as_items(payload: Any) -> tuple[list[Any], list[Any], list[Any]]:
    """Accept a full pack, a bare list of micros, or one micro."""
    if isinstance(payload, list):
        return [], payload, []
    if not isinstance(payload, dict):
        raise BadRequest("内容包应为 JSON 对象或数组")
    if "micros" in payload or "sources" in payload or "paths" in payload:
        declared = payload.get("format")
        if declared not in (None, PACK_FORMAT):
            raise BadRequest(f"内容包版本是 {declared}，当前平台只认 {PACK_FORMAT}")
        parts = [payload.get(k) or [] for k in ("sources", "micros", "paths")]
        if not all(isinstance(p, list) for p in parts):
            raise BadRequest("sources / micros / paths 都应为数组")
        return parts[0], parts[1], parts[2]
    return [], [payload], []


async def import_pack(
    session: AsyncSession,
    payload: Any,
    *,
    actor_id: uuid.UUID | None,
    dry_run: bool,
    update: bool,
    origin: str = "import",
) -> dict[str, Any]:
    """Import one content pack and report on every item.

    每一项独立成败：一百个里坏了两个，另外九十八个照样进库，报告写清楚是哪两个、
    坏在哪。干跑与真跑走同一段代码，只差最后要不要写。

    Args:
        session: database session (caller commits when not a dry run).
        payload: the decoded JSON.
        actor_id: the operator.
        dry_run: validate and report only.
        update: overwrite items whose code already exists (else skip them).
        origin: stored on new micros.

    Returns:
        dict[str, Any]: ``{dry_run, summary, items}``.
    """
    sources, micros, paths = _as_items(payload)
    if len(sources) + len(micros) + len(paths) > MAX_PACK_ITEMS:
        raise BadRequest(f"一次最多导入 {MAX_PACK_ITEMS} 项，请拆成几个文件")
    items: list[dict[str, Any]] = []
    pending_sources: set[str] = set()
    pending_micros: set[str] = set()

    def note(
        kind: str, code: str, title: str, result: str, errors: list[str], warnings: list[str]
    ) -> None:
        items.append(
            {
                "kind": kind,
                "code": code,
                "title": title,
                "result": result,
                "errors": errors,
                "warnings": warnings,
            }
        )

    for raw in sources:
        spec, report = validate_source(raw)
        code, title = spec.get("code", ""), spec.get("title", "")
        if report.errors:
            note("source", code, title, "invalid", report.errors, report.warnings)
            continue
        pending_sources.add(code)
        existing = await _source_by_code(session, code)
        if existing is not None and not update:
            note("source", code, title, "skipped", [], ["已存在，未改动"])
            continue
        changed = existing is None or any(getattr(existing, k) != v for k, v in spec.items())
        if not changed:
            note("source", code, title, "unchanged", [], report.warnings)
            continue
        if not dry_run:
            if existing is None:
                session.add(ContentSource(**spec, review_status=PblSourceStatus.PENDING))
            else:
                for key, value in spec.items():
                    setattr(existing, key, value)
                existing.review_status = PblSourceStatus.PENDING
            await session.flush()
        note(
            "source", code, title, "created" if existing is None else "updated", [], report.warnings
        )

    seen: set[str] = set()
    for raw in micros:
        draft, report = validate_micro(raw)
        code = draft.code if draft else ""
        title = draft.title if draft else ""
        errors = list(report.errors)
        if code and code in seen:
            errors.append("这个 code 在同一个文件里出现了两次")
        seen.add(code)
        if draft is not None and draft.source_code and draft.source_code not in pending_sources:
            if await _source_by_code(session, draft.source_code) is None:
                errors.append(f"source.code：内容源「{draft.source_code}」还没登记")
        if draft is None or errors:
            note("micro", code, title, "invalid", errors, report.warnings)
            continue
        pending_micros.add(code)
        row = (
            await session.execute(select(PblMicro).where(PblMicro.code == code))
        ).scalar_one_or_none()
        warnings = list(report.warnings)
        if row is not None and not update:
            note("micro", code, title, "skipped", [], ["已存在，未改动"])
            continue
        result = "created" if row is None else "updated"
        if row is not None and row.content_hash == content_fingerprint(draft):
            result = "unchanged"
        elif row is not None and row.status == PblMicroStatus.PUBLISHED:
            warnings.append("内容有改动，已转为待审核，审核通过前学生端看不到")
        if not dry_run:
            saved, changed = await save_micro(
                session, draft, micro=row, actor_id=actor_id, origin=origin
            )
            if row is not None and changed and result == "updated":
                saved.status = PblMicroStatus.PENDING
                await session.flush()
        note("micro", code, title, result, [], warnings)

    for raw in paths:
        spec, report = validate_path(raw)
        code, title = spec.get("code", ""), spec.get("title", "")
        if report.errors:
            note("path", code, title, "invalid", report.errors, report.warnings)
            continue
        known = set(
            (await session.execute(select(PblMicro.code).where(PblMicro.code.in_(spec["items"]))))
            .scalars()
            .all()
        )
        lost = [c for c in spec["items"] if c not in known | pending_micros]
        if lost:
            note("path", code, title, "invalid", [f"items：微项目不存在 {'、'.join(lost)}"], [])
            continue
        row_path = (
            await session.execute(select(PblPath).where(PblPath.code == code))
        ).scalar_one_or_none()
        if row_path is not None and not update:
            note("path", code, title, "skipped", [], ["已存在，未改动"])
            continue
        if not dry_run:
            if row_path is None:
                session.add(PblPath(**spec))
            else:
                for key, value in spec.items():
                    setattr(row_path, key, value)
            await session.flush()
        note("path", code, title, "created" if row_path is None else "updated", [], report.warnings)

    summary = {k: 0 for k in ("created", "updated", "unchanged", "skipped", "invalid")}
    for item in items:
        summary[item["result"]] += 1
    return {"dry_run": dry_run, "summary": summary, "items": items}


async def export_pack(session: AsyncSession, codes: list[str] | None = None) -> dict[str, Any]:
    """Export micros with the sources they cite and every path."""
    stmt = select(PblMicro).order_by(PblMicro.code)
    if codes:
        stmt = stmt.where(PblMicro.code.in_(codes))
    micros = (await session.execute(stmt)).scalars().all()
    used = {m.source_id for m in micros if m.source_id}
    sources = (
        (
            await session.execute(
                select(ContentSource)
                .where(ContentSource.id.in_(used) if codes else ContentSource.id.is_not(None))
                .order_by(ContentSource.code)
            )
        )
        .scalars()
        .all()
    )
    paths = (await session.execute(select(PblPath).order_by(PblPath.ordinal))).scalars().all()
    kept = {m.code for m in micros}
    return {
        "format": PACK_FORMAT,
        "sources": [source_spec(s) for s in sources],
        "micros": [await pack_of(session, m) for m in micros],
        "paths": [path_spec(p) for p in paths if not codes or set(p.items) <= kept],
    }


def source_spec(source: ContentSource) -> dict[str, Any]:
    """Authoring JSON of one source."""
    keys = (
        "code",
        "kind",
        "title",
        "url",
        "license_spdx",
        "license_tier",
        "attribution",
        "notes",
        "fetch_spec",
    )
    return {k: getattr(source, k) for k in keys}


def path_spec(path: PblPath) -> dict[str, Any]:
    """Authoring JSON of one path."""
    keys = ("code", "title", "intro", "items", "ordinal", "published")
    return {k: getattr(path, k) for k in keys}


# ---------------------------------------------------------------------------
# 版权投诉
# ---------------------------------------------------------------------------


async def advance_takedown(
    session: AsyncSession, case: PblTakedown, target: PblTakedownStatus, *, note: str, actor: str
) -> None:
    """Move one complaint forward and apply its effect on the micro.

    下架（suspended）立即生效：学生端下一次请求就看不到，包括正在做的人。

    Raises:
        Conflict: the transition is not allowed from the current state.
        NotFound: the micro vanished before it could be restored.
    """
    if target not in _TAKEDOWN_NEXT[case.status]:
        raise Conflict(f"当前状态「{case.status.value}」不能直接改成「{target.value}」")
    micro = await session.get(PblMicro, case.micro_id) if case.micro_id else None
    if target in (PblTakedownStatus.SUSPENDED, PblTakedownStatus.REMOVED) and micro is not None:
        micro.status = PblMicroStatus.ARCHIVED
    if target == PblTakedownStatus.RESTORED and case.status == PblTakedownStatus.REVIEWING:
        if micro is None:
            raise NotFound("对应的微项目已经不存在")
        # 恢复 = 回到待审核，再由人点一次发布；不自动上架。
        micro.status = PblMicroStatus.PENDING
    case.history = [
        *list(case.history or []),
        {
            "from": case.status.value,
            "to": target.value,
            "note": note[:500],
            "by": actor,
            "at": datetime.now(UTC).isoformat(),
        },
    ]
    case.status = target
    await session.flush()


# ---------------------------------------------------------------------------
# 试点看板（规划 §8.4，全部由既有表聚合，不新增埋点体系）
# ---------------------------------------------------------------------------


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


async def pilot_stats(session: AsyncSession, *, days: int) -> dict[str, Any]:
    """Aggregate the pilot metrics over the last ``days`` days."""
    now = datetime.now(UTC)
    since = now - timedelta(days=days)

    runs = (
        await session.execute(
            select(
                PblSession.user_id,
                PblSession.micro_id,
                PblSession.act,
                PblSession.status,
                PblSession.help_count,
                PblSession.created_at,
                PblSession.completed_at,
            ).where(PblSession.created_at >= since)
        )
    ).all()
    completed = [r for r in runs if r.status == PblSessionStatus.COMPLETED]
    browsers = int(
        await session.scalar(
            select(func.count(func.distinct(PblEvent.user_id))).where(
                PblEvent.kind == "browse", PblEvent.created_at >= since
            )
        )
        or 0
    )
    funnel = [
        {"key": "browse", "label": "逛库的人", "value": browsers},
        {"key": "start", "label": "开始的微项目", "value": len(runs)},
        {"key": "predict", "label": "写下预判", "value": sum(1 for r in runs if r.act >= 2)},
        {"key": "thread", "label": "思路理通", "value": sum(1 for r in runs if r.act >= 3)},
        {"key": "complete", "label": "交付完成", "value": len(completed)},
    ]

    learners = {r.user_id for r in runs}
    done_by_user: dict[uuid.UUID, set[uuid.UUID]] = {}
    for run in completed:
        done_by_user.setdefault(run.user_id, set()).add(run.micro_id)
    starts_by_user: dict[uuid.UUID, set[Any]] = {}
    for run in runs:
        starts_by_user.setdefault(run.user_id, set()).add(
            run.created_at.astimezone(_BEIJING).date()
        )
    today = now.astimezone(_BEIJING).date()
    finish_days = {
        (r.user_id, r.completed_at.astimezone(_BEIJING).date()) for r in completed if r.completed_at
    }
    # 今天刚完成的人还没有「次日」，不进分母。
    eligible = {(u, d) for u, d in finish_days if d < today}
    came_back = sum(1 for u, d in eligible if d + timedelta(days=1) in starts_by_user.get(u, set()))

    unlocks = (
        await session.execute(
            select(
                PblL4Unlock.user_id, PblL4Unlock.micro_id, PblL4Unlock.free, PblL4Unlock.credits
            ).where(PblL4Unlock.created_at >= since)
        )
    ).all()
    started_pairs = {(r.user_id, r.micro_id) for r in runs}
    unlocked_pairs = {(u.user_id, u.micro_id) for u in unlocks}
    review_credits = int(
        await session.scalar(
            select(func.coalesce(func.sum(PblPathReview.credits), 0)).where(
                PblPathReview.status == "done", PblPathReview.created_at >= since
            )
        )
        or 0
    )

    mastery = (
        await session.execute(
            select(PblMastery.baseline, PblMastery.state, func.count())
            .where(PblMastery.due_at.is_not(None), PblMastery.deleted_at.is_(None))
            .group_by(PblMastery.baseline, PblMastery.state)
        )
    ).all()
    weak = sum(n for base, _state, n in mastery if base != "green")
    lifted = sum(n for base, state, n in mastery if base != "green" and state == "green")

    checks = (
        await session.execute(
            select(PblEvent.session_id, PblEvent.payload).where(
                PblEvent.kind == "thread_check", PblEvent.created_at >= since
            )
        )
    ).all()
    first_pass = sum(1 for _s, p in checks if p.get("passed") and p.get("n") == 1)
    thread_tries = [int(p.get("n", 0)) for _s, p in checks if p.get("passed")]
    helps: dict[str, int] = {f"L{i}": 0 for i in range(4)}
    for (payload,) in (
        await session.execute(
            select(PblEvent.payload).where(PblEvent.kind == "help", PblEvent.created_at >= since)
        )
    ).all():
        key = f"L{min(int(payload.get('level', 0)), 3)}"
        helps[key] += 1
    helps["L4"] = len(unlocks)

    firsts = (
        await session.execute(
            select(PblSession.user_id, func.min(PblSession.created_at)).group_by(PblSession.user_id)
        )
    ).all()
    lasts = dict(
        (
            await session.execute(
                select(PblEvent.user_id, func.max(PblEvent.created_at)).group_by(PblEvent.user_id)
            )
        )
        .tuples()
        .all()
    )
    month = timedelta(days=30)
    cohort = [(u, first) for u, first in firsts if now - first >= month]
    stayed = sum(1 for u, first in cohort if u in lasts and lasts[u] - first >= month)

    titles = dict((await session.execute(select(PblMicro.id, PblMicro.title))).tuples().all())
    per_micro: dict[uuid.UUID, dict[str, Any]] = {}
    for run in runs:
        row = per_micro.setdefault(
            run.micro_id,
            {
                "title": titles.get(run.micro_id, ""),
                "starts": 0,
                "completed": 0,
                "helps": 0,
                "minutes": [],
            },
        )
        row["starts"] += 1
        row["helps"] += run.help_count
        if run.status == PblSessionStatus.COMPLETED:
            row["completed"] += 1
            if run.completed_at:
                row["minutes"].append((run.completed_at - run.created_at).total_seconds() / 60)
    micro_rows = sorted(per_micro.values(), key=lambda r: -r["starts"])[:50]
    for row in micro_rows:
        spent = sorted(row.pop("minutes"))
        row["median_minutes"] = round(spent[len(spent) // 2], 1) if spent else None
        row["helps_per_run"] = round(row.pop("helps") / row["starts"], 2)
        row["completion"] = _ratio(row["completed"], row["starts"])

    cases = (
        await session.execute(
            select(
                PblMicro.title, PblSession.prediction, PblSession.delivery, PblSession.completed_at
            )
            .join(PblMicro, PblMicro.id == PblSession.micro_id)
            .where(
                PblSession.status == PblSessionStatus.COMPLETED,
                PblSession.delivery_tier != "vague",
                PblSession.prediction != "",
                PblSession.deleted_at.is_(None),
            )
            .order_by(PblSession.completed_at.desc())
            .limit(10)
        )
    ).all()

    return {
        "days": days,
        "learners": len(learners),
        "funnel": funnel,
        "metrics": [
            {
                "key": "completion",
                "label": "单微完成率",
                "value": _ratio(len(completed), len(runs)),
                "target": 0.55,
                "better": "high",
                "hint": "走完三幕 / 开始",
            },
            {
                "key": "next_day",
                "label": "次日再开率",
                "value": _ratio(came_back, len(eligible)),
                "target": 0.25,
                "better": "high",
                "hint": "完成后第二天又开了一个",
            },
            {
                "key": "path",
                "label": "路径渗透",
                "value": _ratio(
                    sum(1 for s in done_by_user.values() if len(s) >= 3), len(learners)
                ),
                "target": 0.20,
                "better": "high",
                "hint": "完成 3 个及以上的学生占比",
            },
            {
                "key": "lift",
                "label": "知识点转绿",
                "value": _ratio(lifted, weak),
                "target": 0.40,
                "better": "high",
                "hint": "自评红/黄的知识点，现在是绿的比例",
            },
            {
                "key": "l4",
                "label": "示范触发率",
                "value": _ratio(len(unlocked_pairs & started_pairs), len(started_pairs)),
                "target": 0.25,
                "better": "low",
                "hint": "越低说明分级提示越有效",
            },
            {
                "key": "retention",
                "label": "30 日留存",
                "value": _ratio(stayed, len(cohort)),
                "target": 0.30,
                "better": "high",
                "hint": "首个微项目 30 天后仍在学",
            },
        ],
        "thread": {
            "first_pass": _ratio(first_pass, len(thread_tries)),
            "avg_checks": round(sum(thread_tries) / len(thread_tries), 2) if thread_tries else None,
        },
        "helps": [{"level": k, "count": v} for k, v in helps.items()],
        "credits": {
            "demo": sum(u.credits for u in unlocks),
            "demo_free": sum(1 for u in unlocks if u.free),
            "review": review_credits,
        },
        "micros": micro_rows,
        "cases": [
            {"title": t, "prediction": p, "delivery": d, "at": at.isoformat() if at else None}
            for t, p, d, at in cases
        ],
    }
