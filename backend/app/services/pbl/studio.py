"""AI Course Studio (v4.0.0): from a one-line brief to a lesson in the review queue.

流程（深化规划 v2 §4，实施计划 §6）::

    create(brief) ──AI 大纲──▶ confirm_outline(改动) ──AI 全文──▶ 修订 1
    message(一句修改意见) ──AI 给 RFC 6902 JSON Patch（不行就给整包）──▶ 新修订
    每个 AI 修订都过一遍 validate_micro；有错误就把错误交回 AI 修，最多 2 轮，每轮一条 repair 修订
    simulate_student()：AI 只看学生端投影（从不看答案）扮演初学者，写一份中文报告
    revert(n) / branch(n) / operator_edit() / save() → admin_ops.save_micro(origin="studio")

保存之前不写 ``pbl_micros``；保存后进既有审核闸门（pending）。模型调用全在 Celery 的
``selfbuild`` 队列上跑（``app.tasks.pbl_studio_tasks``），进度写在 session.progress 里，浏览器
每 2 秒轮询。本模块的函数既给任务用，也给测试直接调（传脚本化网关）。
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, Conflict, NotFound
from app.models.pbl import PblAuthoringMessage, PblAuthoringRevision, PblAuthoringSession, PblMicro

__all__ = [
    "JOBS",
    "PatchError",
    "apply_patch",
    "branch",
    "confirm_outline",
    "contract_text",
    "create",
    "delete",
    "import_pack",
    "operator_edit",
    "post_message",
    "revert",
    "run_job",
    "save",
    "session_view",
    "student_projection",
    "validate_pack",
]

logger = logging.getLogger("kbsite.pbl.studio")

JOBS: Final[frozenset[str]] = frozenset({"outline", "author", "message", "student"})
MAX_REPAIR_ROUNDS: Final[int] = 2
#: v4.0.1：整节课的 JSON 常有上万 token，180s / 6 万字会把它掐成半截（再被当成「格式不对」）。
#: 总时长要盖过 worker 的网关总超时（pbl_studio_tasks.STUDIO_TOTAL_SECONDS）加排队等待。
_TIMEOUT: Final[float] = 560.0
_MAX_REPLY: Final[int] = 200_000
#: 输出上限的梯子：各家模型的单次上限不同（4k / 8k / 16k），超过会被直接拒绝；从高到低试，
#: 试成的那一档记在 :data:`_ceiling` 里，同一个任务后面的调用不再撞墙。None = 不传。
_OUTPUT_LADDER: Final[tuple[int | None, ...]] = (16000, 8000, 4000, None)
_ceiling: dict[str, int] = {"at": 0}
#: 一次回答被截断后，最多接着写几次。
_MAX_CONTINUES: Final[int] = 4
#: 格式不对时带着纠正提示再问（v4.9.0：1 → 2，长 JSON 偶发一次坏掉很常见）。
_FORMAT_RETRIES: Final[int] = 2
#: v4.9.0：框架或某一步整轮失败后，隔一会儿自动再来一轮的次数（上游抖动、排队被挤掉）。
_PART_RETRIES: Final[int] = 1
_PART_RETRY_PAUSE: Final[float] = 8.0
#: v4.9.0：一次任务最多写这么久就把进度存好、重新排队接着写（worker 的软超时是 40 分钟，
#: 慢模型写 6~8 步会被整个杀掉，表现成「全文没有生成出来」）。
_JOB_BUDGET_SECONDS: Final[float] = 25 * 60
#: 单独一步自检不过时，当场让 AI 重写这一步的次数（比整包修复又小又准）。
_STEP_FIXES: Final[int] = 1
#: busy 超过这么久说明 worker 中途被杀（重启、内存不足），不能让会话永远卡在「生成中」。
_STALE_SECONDS: Final[int] = 45 * 60
_RETRY_HINT: Final[str] = (
    "\n\n【重要】上一次的输出无法解析成完整 JSON（可能太长被截断，或夹了说明文字）。"
    "这次只输出一个紧凑的 JSON 对象（不要换行缩进、不要 Markdown 代码块、不要任何其他文字），"
    "情境与讲解写精炼些，确保 JSON 完整闭合。"
)
_CONTINUE_HINT: Final[str] = (
    "你的输出在中途被截断了。请从断开的那个字符开始接着写，直到整个 JSON 完整闭合。"
    "只输出剩下的部分：不要重复已经写过的内容，不要从头开始，不要代码块，不要解释。"
)
_MAX_BRIEF: Final[int] = 2000
_MAX_MESSAGE: Final[int] = 1000


# ---------------------------------------------------------------------------
# RFC 6902 JSON Patch（手写子集：add / remove / replace / move / copy / test）
# ---------------------------------------------------------------------------


class PatchError(ValueError):
    """A patch that cannot be applied (the caller falls back to a full pack)."""


def _pointer(path: Any) -> list[str]:
    if not isinstance(path, str) or (path and not path.startswith("/")):
        raise PatchError(f"路径不合法：{path!r}")
    return [p.replace("~1", "/").replace("~0", "~") for p in path.split("/")[1:]]


def _parent(doc: Any, parts: list[str]) -> tuple[Any, str]:
    if not parts:
        raise PatchError("不能直接替换整个文档")
    node = doc
    for part in parts[:-1]:
        node = _child(node, part)
    return node, parts[-1]


def _child(node: Any, part: str) -> Any:
    if isinstance(node, dict):
        if part not in node:
            raise PatchError(f"找不到「{part}」")
        return node[part]
    if isinstance(node, list):
        index = _index(node, part, allow_end=False)
        return node[index]
    raise PatchError(f"「{part}」上一级不是对象或列表")


def _index(node: list[Any], part: str, *, allow_end: bool) -> int:
    if part == "-" and allow_end:
        return len(node)
    if not part.isdigit() or (len(part) > 1 and part.startswith("0")):
        raise PatchError(f"列表下标不合法：{part}")
    index = int(part)
    if index > len(node) or (index == len(node) and not allow_end):
        raise PatchError(f"列表下标越界：{part}")
    return index


def _get(doc: Any, path: Any) -> Any:
    node = doc
    for part in _pointer(path):
        node = _child(node, part)
    return node


def _add(doc: Any, path: Any, value: Any) -> None:
    parent, key = _parent(doc, _pointer(path))
    if isinstance(parent, dict):
        parent[key] = value
    elif isinstance(parent, list):
        parent.insert(_index(parent, key, allow_end=True), value)
    else:
        raise PatchError("只能往对象或列表里加")


def _remove(doc: Any, path: Any) -> Any:
    parent, key = _parent(doc, _pointer(path))
    if isinstance(parent, dict):
        if key not in parent:
            raise PatchError(f"找不到「{key}」")
        return parent.pop(key)
    if isinstance(parent, list):
        return parent.pop(_index(parent, key, allow_end=False))
    raise PatchError("只能从对象或列表里删")


def apply_patch(doc: dict[str, Any], ops: Any) -> dict[str, Any]:
    """Apply RFC 6902 operations to a copy of ``doc``.

    Raises:
        PatchError: on any malformed or inapplicable operation (nothing is applied).
    """
    if not isinstance(ops, list) or not ops:
        raise PatchError("patch 应为非空的操作列表")
    if len(ops) > 200:
        raise PatchError("一次改动太多了（超过 200 条操作）")
    out = copy.deepcopy(doc)
    for op in ops:
        if not isinstance(op, dict):
            raise PatchError("每条操作应为对象")
        kind, path = op.get("op"), op.get("path")
        if kind == "add":
            _add(out, path, copy.deepcopy(op.get("value")))
        elif kind == "remove":
            _remove(out, path)
        elif kind == "replace":
            _remove(out, path)
            _add(out, path, copy.deepcopy(op.get("value")))
        elif kind == "move":
            value = _remove(out, op.get("from"))
            _add(out, path, value)
        elif kind == "copy":
            _add(out, path, copy.deepcopy(_get(out, op.get("from"))))
        elif kind == "test":
            if _get(out, path) != op.get("value"):
                raise PatchError(f"test 不成立：{path}")
        else:
            raise PatchError(f"不认识的操作：{kind!r}")
    return out


# ---------------------------------------------------------------------------
# 给 AI 的契约与校验
# ---------------------------------------------------------------------------

#: 题型契约（与 schema / kinds_v4 的校验器保持一致；改校验时同步改这里）。
_CONTRACT: Final[str] = """【微项目顶层】code（小写字母数字短横线）、title、hook、question、scenario_md（≤700 字）、subject（机器人工程）、
dimension（understand/model/compute/verify/express）、difficulty（intro/standard/challenge）、lang=zh、minutes（≤30）、tags、
source{code,ref}、knowledge[1~2]{name,brief,recall_q,recall_a}、thread{intro,blocks[3~8]{id,title,detail,knowledge,ask,requires?},
decoys[1~3]{id,title,detail,ask,why}}、steps[2~8]、delivery{prompt,keywords[[同义词...]...],sample}、demo_md。
【每一步共有】id、block（思路卡片 id）、kind、title、prompt_md、success_md、hints[4]，可选 optional:true（挑战步）、
clip{model,fixed,frames}（卡两次后给的动画提示）。
【choice】options[2~6]{text,correct,feedback}，多选写 multi:true。
【numeric】fields[{id,label,unit,answer,tol,tol_type(abs|rel),traps[{value,ask}]}]。
【sim 互动实验】model、fixed{输入:值}、params[{id,min,max,step,start}]、goals[{metric,op(<=|>=|<|>),value,ask}]、
reference{参数:能达标的值}、min_trials、layers[可开的辅助层]、intent{prompt_md,options[{text,correct,feedback}]}（先想后调）。
起始参数必须不达标，reference 必须达标。
【explain 分镜讲解】model、fixed、frames[2~12]{caption_md(≤200字),values{只写变化的输入},layers[],hold_ms(500~8000)}、
check{prompt_md,options}（可选的小选择题）。
【calc_verify 先算再验】model、fixed、params[{id,label,unit,min,max}]、goals、reference、formula_md。学生先算再填，提交前无预览。
【diagnose 故障诊断】model、fixed（出毛病的配置，必须不达标）、cause_prompt、causes[{text,correct,feedback}]、fix_prompt、
fixes[2~5]{text,apply{输入:新值},feedback}（至少一个修法真能达标）、goals、layers。
【predict 先猜再验】model、fixed、change{输入:新值}、mode=choice（observe=指标 id，options）或 mode=curve
（只用于 gimbal_pid 或公式模型，curve_x[3~6 个时刻]）、keywords、sample、placeholder。
【formula_sim 写公式】model（要有公式钩子）、hook、variables[钩子输入名]、cases[1~4]{label,fixed,goals}、
reference_expr（参考式，必须在所有工况达标；写 0 不能全达标）、prefix（如「u =」）。
【fit 拟合数据】target（表达式）、x（自变量名）、constants{名:值}、params[1~4]{id,label,unit,min,max,step,start}、
truth{参数:真实值}、noise、seed、samples[3~40 个 x]、tolerance{"rel":0~0.5} 或 {"rmse":正数}、save_as（名字）。
后面的步骤可以在 fixed 里写 {"from":"名字","default":典型值} 引用拟合结果。
【公式模型】model:"formula" + spec{states[≤6]{id,init},params[{id,label,unit,default,low,high}],derivatives{状态:导数式},
outputs[1~4]{id,label,unit,expr},metrics[{id,label,unit,of,kind(final|max|min|time_to|rmse_to),level?,data?}],dt,duration}，
积分步数 ≤ 20000。AI 自建的公式模型需要开发者复核后才能发布。"""


def contract_text() -> str:
    """Everything the model must know to write a valid pack (contract + catalogues)."""
    from app.services.pbl.expr import language_summary
    from app.services.pbl.sim import catalog_text
    from app.services.pbl.sim.layers import layers_text

    return (
        f"{_CONTRACT}\n\n【可用的仿真模型（只能用这些输入名、指标名与公式钩子）】\n{catalog_text()}\n\n"
        f"【辅助层】\n{layers_text()}\n\n【{language_summary()}】"
    )


def _example() -> dict[str, Any]:
    from app.services.pbl import admin_ops

    return next(
        m for m in admin_ops.bundled_pack("robotics_v2")["micros"] if m["code"] == "robot-pid-2-calc"
    )


def validate_pack(pack: Any) -> dict[str, Any]:
    """Run the same self-check as import / publish; returns ``{ok, errors, warnings}``."""
    from app.services.pbl.schema import validate_micro

    _draft, report = validate_micro(pack)
    return {"ok": report.ok, "errors": report.errors[:60], "warnings": report.warnings[:60]}


def student_projection(pack: dict[str, Any]) -> list[dict[str, Any]]:
    """The learner's view of every step (never answers) — what the simulated student may see."""
    from app.services.pbl.projection import step_view
    from app.services.pbl.schema import validate_micro

    draft, _report = validate_micro(pack)
    if draft is None:
        return []
    out: list[dict[str, Any]] = []
    for step in draft.content["steps"]:
        try:
            out.append(step_view(draft.code or "studio", step, block_title=""))
        except (KeyError, TypeError, ValueError):
            continue
    return out


# ---------------------------------------------------------------------------
# 会话状态
# ---------------------------------------------------------------------------


async def _session(db: AsyncSession, session_id: uuid.UUID, *, lock: bool = False) -> PblAuthoringSession:
    stmt = select(PblAuthoringSession).where(PblAuthoringSession.id == session_id)
    if lock:
        stmt = stmt.with_for_update()
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise NotFound("这个创作会话不存在")
    return row


async def _revision(db: AsyncSession, session_id: uuid.UUID, n: int) -> PblAuthoringRevision:
    row = (
        await db.execute(
            select(PblAuthoringRevision).where(
                PblAuthoringRevision.session_id == session_id, PblAuthoringRevision.n == n
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFound(f"第 {n} 版不存在")
    return row


async def _current_pack(db: AsyncSession, row: PblAuthoringSession) -> dict[str, Any]:
    if row.current_revision <= 0:
        return {}
    return dict((await _revision(db, row.id, row.current_revision)).pack)


def _say(db: AsyncSession, row: PblAuthoringSession, role: str, content: str, *, n: int | None = None,
         tokens: int = 0) -> None:
    db.add(PblAuthoringMessage(session_id=row.id, role=role, content=content[:20000], revision_n=n,
                               tokens=tokens))


async def _add_revision(
    db: AsyncSession,
    row: PblAuthoringSession,
    *,
    pack: dict[str, Any],
    source: str,
    note: str,
    patch: Any = None,
) -> PblAuthoringRevision:
    n = int(
        await db.scalar(
            select(func.coalesce(func.max(PblAuthoringRevision.n), 0)).where(
                PblAuthoringRevision.session_id == row.id
            )
        )
        or 0
    ) + 1
    revision = PblAuthoringRevision(
        session_id=row.id,
        n=n,
        pack=pack,
        patch={"ops": patch} if patch is not None else {},
        source=source,
        note=note[:300],
        report=validate_pack(pack),
    )
    db.add(revision)
    row.current_revision = n
    if isinstance(pack.get("title"), str) and pack["title"].strip():
        row.title = pack["title"].strip()[:160]
    await db.flush()
    return revision


def _progress(
    row: PblAuthoringSession, stage: str, text: str, *, done: int | None = None, total: int | None = None
) -> None:
    kept = (row.progress or {}).get("draft")
    row.progress = {
        "stage": stage, "text": text, "at": datetime.now(UTC).isoformat(),
        **({"done": done, "total": total} if total else {}),
        **({"draft": kept} if kept else {}),
    }


def _is_busy(row: PblAuthoringSession) -> bool:
    """Busy, unless the last heartbeat is so old that the worker must have died."""
    if not row.busy:
        return False
    try:
        at = datetime.fromisoformat(str((row.progress or {}).get("at")))
        return (datetime.now(UTC) - at).total_seconds() < _STALE_SECONDS
    except (TypeError, ValueError):
        return True


def _require_idle(row: PblAuthoringSession) -> None:
    if _is_busy(row):
        raise Conflict("AI 还在处理上一条，请等它完成")


async def create(
    db: AsyncSession, *, user_id: uuid.UUID, brief: str, domain: str = "engineering", title: str = ""
) -> PblAuthoringSession:
    """Open a session; the caller enqueues the ``outline`` job."""
    brief = brief.strip()
    if len(brief) < 10:
        raise BadRequest("需求写得具体一点（至少 10 个字）：哪个技术问题、给谁学、想学会什么")
    row = PblAuthoringSession(
        created_by=user_id,
        title=(title.strip() or brief[:40])[:160],
        brief=brief[:_MAX_BRIEF],
        domain=domain if domain in ("engineering", "math") else "engineering",
        status="outline",
        busy=True,
    )
    db.add(row)
    await db.flush()
    _say(db, row, "user", brief)
    _progress(row, "queued", "正在排队生成大纲…")
    return row


async def confirm_outline(db: AsyncSession, session_id: uuid.UUID, outline: dict[str, Any] | None) -> PblAuthoringSession:
    """Accept (possibly edited) outline; the caller enqueues the ``author`` job."""
    row = await _session(db, session_id, lock=True)
    _require_idle(row)
    if not row.outline and not outline:
        raise BadRequest("还没有大纲")
    if isinstance(outline, dict) and outline:
        row.outline = outline
    row.status = "drafting"
    row.busy = True
    _progress(row, "queued", "大纲已确认，正在排队写全文…")
    _say(db, row, "user", "确认大纲，开始写全文。")
    return row


async def post_message(db: AsyncSession, session_id: uuid.UUID, text: str) -> PblAuthoringSession:
    """Record an operator instruction; the caller enqueues the ``message`` job."""
    row = await _session(db, session_id, lock=True)
    _require_idle(row)
    if row.current_revision <= 0:
        raise BadRequest("先确认大纲，生成第一版内容")
    text = text.strip()
    if not text:
        raise BadRequest("先写下要怎么改")
    row.busy = True
    _say(db, row, "user", text[:_MAX_MESSAGE])
    _progress(row, "queued", "正在排队修改…")
    return row


async def request_student(db: AsyncSession, session_id: uuid.UUID) -> PblAuthoringSession:
    """Mark the session busy for a simulated-student run."""
    row = await _session(db, session_id, lock=True)
    _require_idle(row)
    if row.current_revision <= 0:
        raise BadRequest("还没有内容可以试")
    row.busy = True
    _progress(row, "queued", "正在排队模拟学生…")
    return row


async def revert(db: AsyncSession, session_id: uuid.UUID, n: int) -> PblAuthoringRevision:
    """Make revision ``n`` current again (as a new operator revision)."""
    row = await _session(db, session_id, lock=True)
    _require_idle(row)
    old = await _revision(db, row.id, n)
    revision = await _add_revision(db, row, pack=dict(old.pack), source="operator", note=f"回退到第 {n} 版")
    _say(db, row, "system", f"已回退到第 {n} 版（新版本 {revision.n}）。", n=revision.n)
    if row.status == "saved":
        row.status = "ready"
    return revision


async def operator_edit(
    db: AsyncSession, session_id: uuid.UUID, *, pack: dict[str, Any] | None = None,
    block_from: int | None = None, block_path: str | None = None, note: str = ""
) -> PblAuthoringRevision:
    """An operator change: a whole pack, or one block taken back from an older revision."""
    row = await _session(db, session_id, lock=True)
    _require_idle(row)
    if pack is None:
        if block_from is None or not block_path:
            raise BadRequest("要么给整个内容包，要么指明从哪一版取回哪一块")
        current = await _current_pack(db, row)
        older = dict((await _revision(db, row.id, block_from)).pack)
        try:
            value = _get(older, block_path)
        except PatchError:
            ops = [{"op": "remove", "path": block_path}]
            note = note or f"按第 {block_from} 版删掉 {block_path}"
        else:
            try:
                _get(current, block_path)
                ops = [{"op": "replace", "path": block_path, "value": value}]
            except PatchError:
                ops = [{"op": "add", "path": block_path, "value": value}]
            note = note or f"从第 {block_from} 版取回 {block_path}"
        try:
            pack = apply_patch(current, ops)
        except PatchError as exc:
            raise BadRequest(f"这一块取不回来：{exc}") from exc
        revision = await _add_revision(db, row, pack=pack, source="operator", note=note, patch=ops)
    else:
        revision = await _add_revision(db, row, pack=pack, source="operator", note=note or "人工修改")
    if row.status == "saved":
        row.status = "ready"
    return revision


async def branch(db: AsyncSession, session_id: uuid.UUID, n: int, *, user_id: uuid.UUID) -> PblAuthoringSession:
    """Start a new session from revision ``n`` (the old one stays as it is)."""
    row = await _session(db, session_id)
    old = await _revision(db, row.id, n)
    fork = PblAuthoringSession(
        created_by=user_id, title=f"{row.title}（分支自第 {n} 版）"[:160], brief=row.brief,
        domain=row.domain, status="ready", outline=dict(row.outline or {}), busy=False,
    )
    db.add(fork)
    await db.flush()
    await _add_revision(db, fork, pack=dict(old.pack), source="import", note=f"从「{row.title}」第 {n} 版分出")
    _say(db, fork, "system", f"从「{row.title}」第 {n} 版分出的新会话。", n=1)
    return fork


async def import_pack(db: AsyncSession, *, user_id: uuid.UUID, pack: dict[str, Any]) -> PblAuthoringSession:
    """Open a session from an existing pack (proves authored lessons round-trip through the studio)."""
    row = PblAuthoringSession(
        created_by=user_id, title=str(pack.get("title") or "导入的内容包")[:160],
        brief=str(pack.get("question") or "")[:_MAX_BRIEF], domain="engineering", status="ready", busy=False,
    )
    db.add(row)
    await db.flush()
    revision = await _add_revision(db, row, pack=pack, source="import", note="导入")
    _say(db, row, "system", "已导入内容包。", n=revision.n)
    return row


async def save(db: AsyncSession, session_id: uuid.UUID, *, actor_id: uuid.UUID) -> PblMicro:
    """Store the current revision as a micro (lands as pending in the review gate)."""
    from app.services.pbl import admin_ops
    from app.services.pbl.schema import validate_micro

    row = await _session(db, session_id, lock=True)
    _require_idle(row)
    pack = await _current_pack(db, row)
    draft, report = validate_micro(pack)
    if draft is None or report.errors:
        raise BadRequest("还有自检错误，先修好再保存：" + "；".join(report.errors[:3]))
    existing = await db.get(PblMicro, row.saved_micro_id) if row.saved_micro_id else None
    if existing is None:
        taken = await db.scalar(select(PblMicro.id).where(PblMicro.code == draft.code))
        if taken is not None:
            raise BadRequest(f"code「{draft.code}」已被占用，改个 code 再保存")
    micro, _changed = await admin_ops.save_micro(
        db, draft, micro=existing, actor_id=actor_id, origin="studio"
    )
    row.saved_micro_id = micro.id
    row.status = "saved"
    _say(db, row, "system", f"已保存为微项目「{micro.title}」，进入审核队列。", n=row.current_revision)
    return micro


async def delete(db: AsyncSession, session_id: uuid.UUID) -> None:
    row = await _session(db, session_id, lock=True)
    await db.delete(row)


async def session_view(db: AsyncSession, session_id: uuid.UUID) -> dict[str, Any]:
    """Everything the three-column page needs."""
    row = await _session(db, session_id)
    revisions = (
        await db.execute(
            select(PblAuthoringRevision)
            .where(PblAuthoringRevision.session_id == row.id)
            .order_by(PblAuthoringRevision.n)
        )
    ).scalars().all()
    messages = (
        await db.execute(
            select(PblAuthoringMessage)
            .where(PblAuthoringMessage.session_id == row.id)
            .order_by(PblAuthoringMessage.created_at, PblAuthoringMessage.id)
        )
    ).scalars().all()
    current = next((r for r in revisions if r.n == row.current_revision), None)
    return {
        "id": str(row.id),
        "title": row.title,
        "brief": row.brief,
        "domain": row.domain,
        # worker 中途被杀的会话停在 drafting：放回大纲页，才有「确认大纲」可以点。
        "status": "outline" if row.status == "drafting" and not _is_busy(row) else row.status,
        "busy": _is_busy(row),
        "progress": {k: v for k, v in (row.progress or {}).items() if k != "draft"},
        "outline": row.outline or {},
        "current_revision": row.current_revision,
        "saved_micro_id": str(row.saved_micro_id) if row.saved_micro_id else None,
        "pack": dict(current.pack) if current else None,
        "report": dict(current.report) if current else None,
        "revisions": [
            {"n": r.n, "source": r.source, "note": r.note, "ok": bool((r.report or {}).get("ok")),
             "errors": len((r.report or {}).get("errors", [])), "created_at": r.created_at.isoformat()}
            for r in revisions
        ],
        "messages": [
            {"role": m.role, "content": m.content, "revision_n": m.revision_n,
             "created_at": m.created_at.isoformat()}
            for m in messages
        ],
    }


async def revision_pack(db: AsyncSession, session_id: uuid.UUID, n: int) -> dict[str, Any]:
    rev = await _revision(db, session_id, n)
    return {"n": rev.n, "pack": dict(rev.pack), "report": dict(rev.report), "patch": dict(rev.patch)}


# ---------------------------------------------------------------------------
# 模型调用（在 Celery 任务里跑）
# ---------------------------------------------------------------------------


class _Reply:
    """One model reply plus why it failed (``reason`` is ``""`` on success)."""

    __slots__ = ("reason", "text", "tokens")

    def __init__(self, text: str, tokens: int, reason: str = "") -> None:
        self.text = text
        self.tokens = tokens
        self.reason = reason


#: 失败原因 → 给运营看的一句话（不是程序员，要能照着去查）。
_REASONS: Final[dict[str, str]] = {
    "unavailable": "没有可用的模型通道：请到「PBL 设置 → 专属通道池」确认选中的通道已启用、余额充足",
    "timeout": "模型响应超时（内容较长时偶发）",
    "upstream": "模型服务返回了错误",
    "interrupted": "模型写到一半连接中断（已自动重试）",
    "truncated": "模型返回的内容不完整或格式不对（已自动续写并重试）",
    "empty": "模型没有返回内容",
}


def _why(reason: str) -> str:
    return _REASONS.get(reason, _REASONS["truncated"])


async def _ask_once(
    db: AsyncSession, gateway: Any, prompt: str, user: str, *,
    max_tokens: int | None = None, partial: str = "",
) -> _Reply:
    """One buffered reply through the PBL channel.

    ``partial`` is what an earlier, cut-off reply already produced: it is sent back as the
    assistant's own turn and the model is asked to go on from there. ``reason`` is set whenever the
    stream did not end normally, even if some text arrived.
    """
    import asyncio

    from app.services.ai_gateway.gateway import GatewayEventKind
    from app.services.pbl import settings as pbl_settings
    from app.services.pbl.coach import RoutingMode
    from app.services.pbl.prompts import load_prompt

    system, _version = await load_prompt(db, prompt)
    route: dict[str, Any] = await pbl_settings.route_prefs(db)
    prefs = dict(route)
    if max_tokens is not None:
        prefs["max_tokens"] = max_tokens
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    if partial:
        messages += [{"role": "assistant", "content": partial}, {"role": "user", "content": _CONTINUE_HINT}]
    failure = {"reason": ""}
    parts: list[str] = []

    async def _run() -> None:
        try:
            await gateway.ensure_available(RoutingMode.SOLVE, **route)
        except Exception:
            failure["reason"] = "unavailable"
            raise
        size = 0
        async for event in gateway.stream(
            mode=RoutingMode.SOLVE, messages=messages, request_id=uuid.uuid4().hex,
            enable_thinking=False, **prefs,
        ):
            if event.kind is GatewayEventKind.DELTA:
                parts.append(event.text)
                size += len(event.text)
                if size > _MAX_REPLY:
                    break
            elif event.kind is GatewayEventKind.ERROR:
                # 网关把人话写在 event.text 里；已经吐过字的失败是中断，不是「格式不对」。
                failure["reason"] = "interrupted" if parts else "upstream"
                logger.warning("studio 模型流报错（%s，已收 %d 字）：%s", prompt, size, event.text)
                return

    sent = len(system) + len(user) + len(partial)
    try:
        await asyncio.wait_for(_run(), timeout=_TIMEOUT)
    except TimeoutError:
        logger.warning("studio 模型调用超时（%s）", prompt)
        failure["reason"] = "timeout"
    except Exception:
        logger.warning("studio 模型调用失败（%s）", prompt, exc_info=True)
        return _Reply("", sent, failure["reason"] or "unavailable")
    text = "".join(parts)
    reason = failure["reason"] or ("" if text.strip() else "empty")
    return _Reply(text, sent + len(text), reason)


async def _ask_reply(
    db: AsyncSession, gateway: Any, prompt: str, user: str, *, long: bool = False, partial: str = ""
) -> _Reply:
    """Ask with an output ceiling for long jobs, stepping it down while the upstream rejects it."""
    if not long:
        return await _ask_once(db, gateway, prompt, user, partial=partial)
    spent = 0
    for at in range(_ceiling["at"], len(_OUTPUT_LADDER)):
        reply = await _ask_once(db, gateway, prompt, user, max_tokens=_OUTPUT_LADDER[at], partial=partial)
        spent += reply.tokens
        if reply.reason != "upstream":
            _ceiling["at"] = at
            break
    reply.tokens = spent
    return reply


async def _ask(db: AsyncSession, gateway: Any, prompt: str, user: str) -> tuple[str, int]:
    """Back-compat shape: ``(text, tokens)``; ``("", tokens)`` on failure."""
    reply = await _ask_reply(db, gateway, prompt, user)
    return reply.text, reply.tokens


def _joins(head: str, tail: str) -> list[str]:
    """Ways to glue a continuation on: as is, minus a repeated overlap, or the tail alone.

    模型接着写时常常先重复最后几个字，或者干脆从头再来一遍；逐个试，能解析的那个就是对的。
    """
    import re

    tail = re.sub(r"^\s*```[a-zA-Z]*\s*", "", tail)
    out = [head + tail]
    lead = tail.lstrip()
    limit = min(len(head), len(lead), 400)
    out += [head + lead[k:] for k in range(limit, 0, -1) if head.endswith(lead[:k])]
    if lead.startswith("{"):
        out.append(lead)
    return out


async def _ask_json(
    db: AsyncSession, gateway: Any, prompt: str, user: str, *, ok: Any, long: bool = False,
    shape: Any = None,
) -> tuple[dict[str, Any], int, str]:
    """Ask until ``ok(payload)``: a cut-off reply is continued, a malformed one is asked again.

    Returns ``(payload, tokens, reason)``; ``reason`` is ``""`` when ``ok`` passed.
    """
    tokens = 0
    reason = ""

    def _parse(raw: str) -> dict[str, Any]:
        payload = _json(raw)
        return shape(payload) if shape is not None else payload

    for attempt in range(_FORMAT_RETRIES + 1):
        ask = user + (_RETRY_HINT if attempt else "")
        reply = await _ask_reply(db, gateway, prompt, ask, long=long)
        tokens += reply.tokens
        if reply.reason == "unavailable":
            return {}, tokens, reply.reason
        text = _strip_think(reply.text)
        payload = _parse(text)
        if ok(payload):
            return payload, tokens, ""
        reason = reply.reason or "truncated"
        for _ in range(_MAX_CONTINUES):
            if not _cut_off(text):
                break
            more = await _ask_reply(db, gateway, prompt, ask, long=long, partial=text)
            tokens += more.tokens
            if not more.text.strip():
                reason = more.reason or reason
                break
            joined = _joins(text, more.text)
            for candidate in joined:
                payload = _parse(candidate)
                if ok(payload):
                    return payload, tokens, ""
            # 还没写完：重复 8 个字以上才当成重叠去掉，更短的多半是巧合。
            overlap = next((c for c in joined[1:] if len(joined[0]) - len(c) >= 8), None)
            restarted = more.text.lstrip().removeprefix("```json").lstrip().startswith(text.lstrip()[:20])
            text = joined[-1] if restarted else (overlap or joined[0])
        if text:
            logger.info("studio %s 第 %d 次输出不可用（%d 字，结尾：%r）", prompt, attempt + 1,
                        len(text), text[-120:])
    return {}, tokens, reason


def _cut_off(raw: str) -> bool:
    """Whether the reply is a JSON object that started but never closed."""
    start = raw.find("{")
    if start == -1:
        return False
    depth = 0
    quoted = escaped = False
    for ch in raw[start:]:
        if escaped:
            escaped = False
        elif quoted:
            if ch == "\\":
                escaped = True
            elif ch == '"':
                quoted = False
        elif ch == '"':
            quoted = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                return False
    return True


#: v4.9.0：模型常把外壳省掉，直接给出框架或步骤本身；认出来后补上外壳，不当成格式错误。
_FRAME_FIELDS: Final[frozenset[str]] = frozenset({"scenario", "knowledge", "thread", "delivery", "source"})


def _as_frame(payload: dict[str, Any]) -> dict[str, Any]:
    if isinstance(payload.get("pack"), dict) or not payload:
        return payload
    if _FRAME_FIELDS & payload.keys():
        reply = payload.get("reply")
        pack = {k: v for k, v in payload.items() if k != "reply"}
        return {"pack": pack, **({"reply": reply} if reply else {})}
    return payload


def _as_step(payload: dict[str, Any]) -> dict[str, Any]:
    if isinstance(payload.get("step"), dict) or not payload:
        return payload
    steps = payload.get("steps")
    if isinstance(steps, list) and len(steps) == 1 and isinstance(steps[0], dict):
        return {"step": steps[0]}
    if isinstance(payload.get("kind"), str):
        return {"step": {k: v for k, v in payload.items() if k != "reply"}}
    return payload


def _strip_think(raw: str) -> str:
    """Drop ``<think>…</think>`` that some models put in the content even with thinking off."""
    import re

    text = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.DOTALL)
    if "<think>" in text and "</think>" not in text and "{" not in text.split("<think>", 1)[0]:
        return ""  # 还在想就被截断了：没有正文
    return text


def _json(raw: str) -> dict[str, Any]:
    """Parse a JSON reply; tolerant of code fences inside string values."""
    from app.services.pbl.coach import _json as parse

    raw = _strip_think(raw)
    payload = parse(raw)
    if payload:
        return payload
    # coach 的解析会先取第一个 ``` 代码块——内容里夹着代码示例时会截到半截。
    # 只剥掉首尾的围栏，按首个 { 到最后一个 } 再解析一次。
    import re

    text = (raw or "").strip()
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return {}
    from app.services.solve.ai_problem import (
        _double_invalid_escapes,
        _has_control_damage,
        _repair_latex_escapes,
    )

    body = text[start : end + 1]
    # 模型常见的三种小毛病：字符串里直接换行（strict=False）、LaTeX 单反斜杠、最后一项后多个逗号。
    tidy = re.sub(r",(\s*[}\]])", r"\1", body)
    for source, fix in ((body, False), (body, True), (tidy, False), (tidy, True)):
        try:
            payload = json.loads(_double_invalid_escapes(source) if fix else source, strict=False)
            if _has_control_damage(payload):
                payload = json.loads(_repair_latex_escapes(source), strict=False)
        except (ValueError, TypeError):
            continue
        return payload if isinstance(payload, dict) else {}
    return {}


async def _repair(db: AsyncSession, gateway: Any, row: PblAuthoringSession, revision: PblAuthoringRevision) -> PblAuthoringRevision:
    """Hand self-check errors back to the model, at most two rounds."""
    for round_no in range(1, MAX_REPAIR_ROUNDS + 1):
        report = revision.report or {}
        if report.get("ok"):
            return revision
        _progress(row, "repair", f"自检发现 {len(report.get('errors', []))} 处问题，第 {round_no} 轮自动修复…")
        await db.commit()
        user = (
            f"【自检错误】\n" + "\n".join(report.get("errors", [])[:40])
            + f"\n\n【当前内容包】\n{json.dumps(revision.pack, ensure_ascii=False)}"
            + f"\n\n【契约】\n{contract_text()}"
        )
        payload, tokens, reason = await _ask_json(
            db, gateway, "pbl_studio_repair", user, ok=lambda p: isinstance(p.get("patch"), list), long=True
        )
        if reason:
            _say(db, row, "system", f"第 {round_no} 轮自动修复没有成功：{_why(reason)}。", tokens=tokens)
            continue
        try:
            pack = apply_patch(dict(revision.pack), payload.get("patch"))
        except PatchError as exc:
            _say(db, row, "system", f"第 {round_no} 轮自动修复没有成功：{exc}", tokens=tokens)
            continue
        revision = await _add_revision(
            db, row, pack=pack, source="repair", note=f"自动修复第 {round_no} 轮", patch=payload.get("patch")
        )
        _say(db, row, "assistant", str(payload.get("reply") or f"自动修复第 {round_no} 轮。"),
             n=revision.n, tokens=tokens)
    return revision


async def _job_outline(db: AsyncSession, gateway: Any, row: PblAuthoringSession) -> None:
    _progress(row, "outline", "AI 正在拟大纲…")
    await db.commit()
    user = f"【需求】\n{row.brief}\n\n【可用题型与模型】\n{contract_text()}"
    payload, tokens, reason = await _ask_json(
        db, gateway, "pbl_studio_outline", user, ok=lambda p: isinstance(p.get("steps"), list) and bool(p["steps"]), long=True
    )
    if reason:
        _say(db, row, "system", f"大纲没有生成出来：{_why(reason)}。请稍后点「重新拟大纲」。", tokens=tokens)
        row.status = "outline"
        return
    reply = str(payload.pop("reply", "") or "大纲在中间一栏，改好后点「确认大纲」。")
    row.outline = payload
    if isinstance(payload.get("title"), str) and payload["title"].strip():
        row.title = payload["title"].strip()[:160]
    row.status = "outline"
    _say(db, row, "assistant", reply, tokens=tokens)


def _outline_key(row: PblAuthoringSession) -> str:
    """Fingerprint of what a half-written draft was written for."""
    raw = json.dumps([row.brief, row.outline], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def _keep_draft(row: PblAuthoringSession, frame: dict[str, Any], steps: list[dict[str, Any]]) -> None:
    """Remember finished parts, so a failure later on does not throw them away."""
    row.progress = {**(row.progress or {}), "draft": {"key": _outline_key(row), "frame": frame, "steps": steps}}


def _drop_draft(row: PblAuthoringSession) -> None:
    row.progress = {k: v for k, v in (row.progress or {}).items() if k != "draft"}


def _step_errors(frame: dict[str, Any], steps: list[dict[str, Any]]) -> list[str]:
    """Self-check errors that belong to the newest step only."""
    found = validate_pack({**frame, "steps": steps})["errors"]
    mark = f"steps[{len(steps)}]"  # 校验器的路径从 1 数起
    return [e for e in found if mark in e]


def _example_step(kind: str) -> dict[str, Any] | None:
    """An authored step of the same kind — one is enough to learn the format from."""
    from app.services.pbl import admin_ops

    for name in ("robotics_v2", "robotics"):
        for micro in admin_ops.bundled_pack(name)["micros"]:
            for step in micro["steps"]:
                if step["kind"] == kind:
                    return dict(step)
    return None


async def _write_frame(
    db: AsyncSession, gateway: Any, row: PblAuthoringSession
) -> tuple[dict[str, Any], str]:
    """Everything except the steps (scenario, knowledge, thread, delivery)."""
    example = {k: v for k, v in _example().items() if k != "steps"}
    user = (
        f"【需求】\n{row.brief}\n\n【已确认的大纲】\n{json.dumps(row.outline, ensure_ascii=False)}\n\n"
        f"【顶层字段契约】\n{_CONTRACT.split('【每一步共有】')[0]}\n\n【完整示例，只学格式不学内容】\n"
        f"{json.dumps(example, ensure_ascii=False)}"
    )
    payload, tokens, reason = await _ask_json(
        db, gateway, "pbl_studio_frame", user, ok=lambda p: isinstance(p.get("pack"), dict), long=True,
        shape=_as_frame,
    )
    if not reason:
        _say(db, row, "assistant", str(payload.get("reply") or "情境、知识点和思路卡写好了。"), tokens=tokens)
    return dict(payload.get("pack") or {}), reason


async def _write_step(
    db: AsyncSession, gateway: Any, row: PblAuthoringSession, frame: dict[str, Any],
    steps: list[dict[str, Any]], plan: dict[str, Any], total: int,
) -> tuple[dict[str, Any] | None, str]:
    """One step; when it fails its own self-check, it is rewritten on the spot."""
    index = len(steps) + 1
    example = _example_step(str(plan.get("kind") or ""))
    user = (
        f"【要写的这一步】第 {index} 步，共 {total} 步；id 写 s{index}\n{json.dumps(plan, ensure_ascii=False)}\n\n"
        f"【课程框架】\n{json.dumps(frame, ensure_ascii=False)}\n\n"
        f"【已经写好的步骤】\n{json.dumps(steps, ensure_ascii=False)}\n\n"
        f"【题型契约与模型】\n{contract_text()}"
        + (f"\n\n【同题型示例，只学格式不学内容】\n{json.dumps(example, ensure_ascii=False)}" if example else "")
    )
    best: dict[str, Any] | None = None
    note = ""
    for _ in range(_STEP_FIXES + 1):
        payload, tokens, reason = await _ask_json(
            db, gateway, "pbl_studio_step", user + note, ok=lambda p: isinstance(p.get("step"), dict), long=True,
            shape=_as_step,
        )
        if reason:
            # 已经有一版能解析的就先用它，剩下的错误交给整包修复。
            return best, "" if best else reason
        best = {**payload["step"], "id": f"s{index}"}
        errors = _step_errors(frame, [*steps, best])
        if not errors:
            break
        note = (
            f"\n\n【你刚写的这一步】\n{json.dumps(best, ensure_ascii=False)}\n\n【自检没过，改好后重新输出这一步】\n"
            + "\n".join(errors[:12])
        )
    return best, ""


async def _job_author(db: AsyncSession, gateway: Any, row: PblAuthoringSession) -> str | None:
    """Write the lesson in parts: the frame first, then one step per call.

    整节课一次写完是一份几千到上万 token 的 JSON，超过很多模型的单次输出上限，重试多少次都会断在
    同一个地方。拆开后每次只写一小块；写好的部分存在 progress.draft 里，中途失败再点一次「确认大纲」
    就从断的地方接着写。
    """
    plans = [p if isinstance(p, dict) else {"goal": str(p)} for p in (row.outline.get("steps") or [])][:8]
    total = len(plans) + 1
    kept = (row.progress or {}).get("draft") or {}
    if kept.get("key") != _outline_key(row):
        kept = {}
        _drop_draft(row)
    frame: dict[str, Any] = kept.get("frame") or {}
    steps: list[dict[str, Any]] = list(kept.get("steps") or [])

    if len(plans) < 2:
        _say(db, row, "system", "大纲里至少要有 2 步（steps），补上后再点「确认大纲」。")
        row.status = "outline"
        return
    started = time.monotonic()
    wrote = False  # 这一段任务写成过东西才允许接力，保证每段都有进展
    if not frame:
        _progress(row, "author", "AI 正在写情境、知识点和思路卡…", done=0, total=total)
        await db.commit()
        for attempt in range(_PART_RETRIES + 1):
            if attempt:
                _progress(row, "author", "情境和思路卡没写成，自动再试一次…", done=0, total=total)
                await db.commit()
                await asyncio.sleep(_PART_RETRY_PAUSE)
            frame, reason = await _write_frame(db, gateway, row)
            if not reason or reason == "unavailable":
                break
        if reason:
            _say(db, row, "system", f"全文没有生成出来：{_why(reason)}。大纲已保留，可直接再点「确认大纲」重试。")
            row.status = "outline"
            return
        wrote = True
        given = frame.pop("steps", None)
        if isinstance(given, list) and len(given) >= len(plans) and all(isinstance(g, dict) for g in given):
            steps = given  # 模型一口气把步骤也写了，直接用。
        _keep_draft(row, frame, steps)
    while len(steps) < len(plans):
        index = len(steps)
        if wrote and time.monotonic() - started > _JOB_BUDGET_SECONDS:
            _progress(row, "author", f"已写好 {index} 步，换一段接着写第 {index + 1} 步…", done=index + 1, total=total)
            return "more"
        _progress(row, "author", f"AI 正在写第 {index + 1} 步，共 {len(plans)} 步…", done=index + 1, total=total)
        await db.commit()
        for attempt in range(_PART_RETRIES + 1):
            if attempt:
                _progress(row, "author", f"第 {index + 1} 步没写成，自动再试一次…", done=index + 1, total=total)
                await db.commit()
                await asyncio.sleep(_PART_RETRY_PAUSE)
            step, reason = await _write_step(db, gateway, row, frame, steps, plans[index], len(plans))
            if step is not None or reason == "unavailable":
                break
        if step is None:
            _say(db, row, "system",
                 f"写到第 {index + 1} 步时停下了：{_why(reason)}。前面写好的都已保存，"
                 "再点一次「确认大纲」会从这一步接着写，不用重来。")
            row.status = "outline"
            return
        steps = [*steps, step]
        wrote = True
        _keep_draft(row, frame, steps)
    revision = await _add_revision(db, row, pack={**frame, "steps": steps}, source="ai", note="按大纲生成")
    _drop_draft(row)
    _say(db, row, "assistant", f"第一版写好了，共 {len(steps)} 步。", n=revision.n)
    await _repair(db, gateway, row, revision)
    row.status = "ready"
    return None


async def _job_message(db: AsyncSession, gateway: Any, row: PblAuthoringSession, text: str) -> None:
    _progress(row, "message", "AI 正在改…")
    await db.commit()
    current = await _current_pack(db, row)
    user = (
        f"【修改意见】\n{text}\n\n【当前内容包（第 {row.current_revision} 版）】\n"
        f"{json.dumps(current, ensure_ascii=False)}\n\n【题型契约与模型】\n{contract_text()}"
    )
    payload, tokens, reason = await _ask_json(
        db, gateway, "pbl_studio_author", user,
        ok=lambda p: p.get("patch") is not None or isinstance(p.get("pack"), dict), long=True,
    )
    if reason:
        _say(db, row, "system", f"这次没改成：{_why(reason)}。换个说法再试一次？", tokens=tokens)
        return
    pack: dict[str, Any] | None = None
    patch = payload.get("patch")
    note = "按修改意见"
    if patch is not None:
        try:
            pack = apply_patch(current, patch)
        except PatchError as exc:
            logger.info("studio patch 失败，改用整包：%s", exc)
            patch = None
    if pack is None and isinstance(payload.get("pack"), dict):
        pack, note = payload["pack"], "按修改意见（整包）"
    if pack is None:
        _say(db, row, "system", "这次没改成（模型返回的修改用不了），换个说法再试一次？", tokens=tokens)
        return
    revision = await _add_revision(db, row, pack=pack, source="ai", note=f"{note}：{text[:60]}", patch=patch)
    _say(db, row, "assistant", str(payload.get("reply") or "改好了。"), n=revision.n, tokens=tokens)
    await _repair(db, gateway, row, revision)
    row.status = "ready"


async def _job_student(db: AsyncSession, gateway: Any, row: PblAuthoringSession) -> None:
    _progress(row, "student", "AI 正在扮演初学者试做…")
    await db.commit()
    pack = await _current_pack(db, row)
    views = student_projection(pack)
    user = (
        f"【情境】\n{pack.get('scenario_md', '')}\n\n【问题】{pack.get('question', '')}\n\n"
        f"【你能看到的每一步（学生端题面）】\n{json.dumps(views, ensure_ascii=False)[:30000]}"
    )
    raw, tokens = await _ask(db, gateway, "pbl_studio_student", user)
    text = raw.strip() or "模拟学生这次没有跑出来，请稍后再试。"
    _say(db, row, "student", text, n=row.current_revision, tokens=tokens)


async def run_job(db: AsyncSession, gateway: Any, session_id: uuid.UUID, job: str, payload: dict[str, Any] | None = None) -> None:
    """Run one queued studio job to completion; always clears ``busy``."""
    if job not in JOBS:
        raise ValueError(job)
    row = await _session(db, session_id)
    if not row.busy:
        logger.info("studio 任务重复投递，跳过：%s %s", job, session_id)
        return
    _ceiling["at"] = 0
    try:
        if job == "outline":
            await _job_outline(db, gateway, row)
        elif job == "author":
            if await _job_author(db, gateway, row) == "more":
                # 写了很久还没写完：进度已存，保持 busy，重新排队接着写（每段任务都在 worker 超时之内）。
                await db.commit()
                from app.tasks import pbl_studio_tasks

                try:
                    pbl_studio_tasks.enqueue(row.id, "author")
                    return
                except Exception:
                    logger.exception("studio 接力排队失败：%s", session_id)
                    row.status = "outline"
                    _say(db, row, "system", "写到一半暂停了，前面写好的都已保存；再点一次「确认大纲」会接着写。")
        elif job == "message":
            await _job_message(db, gateway, row, str((payload or {}).get("text") or ""))
        else:
            await _job_student(db, gateway, row)
    except Exception:
        logger.exception("studio 任务失败：%s %s", job, session_id)
        await db.rollback()
        row = await _session(db, session_id)
        if job == "author" and row.current_revision <= 0:
            row.status = "outline"  # 否则页面停在「等 AI 写出第一版」，没有按钮可以重试
        _say(db, row, "system", "这一步出错了，请稍后重试。已经写好的部分都还在。")
    row.busy = False
    _progress(row, "idle", "")
    await db.commit()
