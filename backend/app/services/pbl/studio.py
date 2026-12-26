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

import copy
import json
import logging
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
#: 写全文 / 修改 / 修复的输出上限；不传时很多供应商默认只给 4k，整包必然被截断。
_LONG_OUTPUT_TOKENS: Final[int] = 16000
#: 格式不对时带着纠正提示再问一次。
_FORMAT_RETRIES: Final[int] = 1
_RETRY_HINT: Final[str] = (
    "\n\n【重要】上一次的输出无法解析成完整 JSON（可能太长被截断，或夹了说明文字）。"
    "这次只输出一个紧凑的 JSON 对象（不要换行缩进、不要 Markdown 代码块、不要任何其他文字），"
    "情境与讲解写精炼些，确保 JSON 完整闭合。"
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


def _progress(row: PblAuthoringSession, stage: str, text: str) -> None:
    row.progress = {"stage": stage, "text": text, "at": datetime.now(UTC).isoformat()}


def _require_idle(row: PblAuthoringSession) -> None:
    if row.busy:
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
        "status": row.status,
        "busy": row.busy,
        "progress": row.progress or {},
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
    "unavailable": "没有可用的模型通道：请到「模型通道」确认 PBL 通道已启用、余额充足",
    "timeout": "模型响应超时（内容较长时偶发）",
    "upstream": "模型服务返回了错误",
    "truncated": "模型输出被截断或格式不对（已自动重试）",
    "empty": "模型没有返回内容",
}


def _why(reason: str) -> str:
    return _REASONS.get(reason, _REASONS["truncated"])


async def _ask_once(
    db: AsyncSession, gateway: Any, prompt: str, user: str, *, max_tokens: int | None = None
) -> _Reply:
    """One buffered reply through the PBL channel; ``text == ""`` on failure."""
    import asyncio

    from app.services.ai_gateway.gateway import GatewayEventKind
    from app.services.pbl import settings as pbl_settings
    from app.services.pbl.coach import RoutingMode
    from app.services.pbl.prompts import load_prompt

    system, _version = await load_prompt(db, prompt)
    channel_id = await pbl_settings.ai_channel_id(db)
    prefs: dict[str, Any] = {"preferred_channel_id": channel_id} if channel_id else {}
    if max_tokens is not None:
        prefs["max_tokens"] = max_tokens
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    failure = {"reason": ""}

    async def _run() -> str:
        try:
            await gateway.ensure_available(RoutingMode.SOLVE, **{k: v for k, v in prefs.items() if k != "max_tokens"})
        except Exception:
            failure["reason"] = "unavailable"
            raise
        parts: list[str] = []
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
                message = str(getattr(event, "message", "") or "")
                failure["reason"] = "timeout" if ("超时" in message or "timeout" in message.lower()) else "upstream"
                logger.warning("studio 模型流报错（%s）：%s", prompt, message)
                return "".join(parts) if parts else ""
        return "".join(parts)

    try:
        text = await asyncio.wait_for(_run(), timeout=_TIMEOUT)
    except TimeoutError:
        logger.warning("studio 模型调用超时（%s）", prompt)
        return _Reply("", len(system) + len(user), "timeout")
    except Exception:
        logger.warning("studio 模型调用失败（%s）", prompt, exc_info=True)
        return _Reply("", len(system) + len(user), failure["reason"] or "unavailable")
    reason = failure["reason"] if not text.strip() else ""
    if not text.strip() and not reason:
        reason = "empty"
    return _Reply(text, len(system) + len(user) + len(text), reason)


async def _ask_reply(
    db: AsyncSession, gateway: Any, prompt: str, user: str, *, long: bool = False
) -> _Reply:
    """Ask with an output ceiling for long jobs; drop it once if the upstream rejects it."""
    reply = await _ask_once(db, gateway, prompt, user, max_tokens=_LONG_OUTPUT_TOKENS if long else None)
    if long and reply.reason == "upstream":
        # 少数供应商的输出上限低于 16k，会直接 400；去掉上限再试一次。
        retry = await _ask_once(db, gateway, prompt, user)
        retry.tokens += reply.tokens
        return retry
    return reply


async def _ask(db: AsyncSession, gateway: Any, prompt: str, user: str) -> tuple[str, int]:
    """Back-compat shape: ``(text, tokens)``; ``("", tokens)`` on failure."""
    reply = await _ask_reply(db, gateway, prompt, user)
    return reply.text, reply.tokens


async def _ask_json(
    db: AsyncSession, gateway: Any, prompt: str, user: str, *, ok: Any, long: bool = False
) -> tuple[dict[str, Any], int, str]:
    """Ask until ``ok(payload)``; retries once with a format nudge.

    Returns ``(payload, tokens, reason)``; ``reason`` is ``""`` when ``ok`` passed.
    """
    tokens = 0
    reason = ""
    for attempt in range(_FORMAT_RETRIES + 1):
        reply = await _ask_reply(db, gateway, prompt, user + (_RETRY_HINT if attempt else ""), long=long)
        tokens += reply.tokens
        if reply.reason in ("unavailable",):
            return {}, tokens, reply.reason
        payload = _json(reply.text)
        if ok(payload):
            return payload, tokens, ""
        reason = reply.reason or "truncated"
        if reply.text:
            logger.info("studio %s 第 %d 次输出不可用（%d 字，结尾：%r）", prompt, attempt + 1,
                        len(reply.text), reply.text[-120:])
    return {}, tokens, reason


def _json(raw: str) -> dict[str, Any]:
    """Parse a JSON reply; tolerant of code fences inside string values."""
    from app.services.pbl.coach import _json as parse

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
    from app.services.solve.ai_problem import _double_invalid_escapes

    body = text[start : end + 1]
    payload: Any = None
    for candidate in (body, _double_invalid_escapes(body)):
        try:
            payload = json.loads(candidate)
            break
        except (ValueError, TypeError):
            continue
    return payload if isinstance(payload, dict) else {}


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
        db, gateway, "pbl_studio_outline", user, ok=lambda p: bool(p.get("steps"))
    )
    if reason:
        _say(db, row, "system", f"大纲没有生成出来：{_why(reason)}。请稍后点「重试」。", tokens=tokens)
        row.status = "outline"
        return
    reply = str(payload.pop("reply", "") or "大纲在中间一栏，改好后点「确认大纲」。")
    row.outline = payload
    if isinstance(payload.get("title"), str) and payload["title"].strip():
        row.title = payload["title"].strip()[:160]
    row.status = "outline"
    _say(db, row, "assistant", reply, tokens=tokens)


async def _job_author(db: AsyncSession, gateway: Any, row: PblAuthoringSession) -> None:
    _progress(row, "author", "AI 正在按大纲写全文…")
    await db.commit()
    user = (
        f"【需求】\n{row.brief}\n\n【已确认的大纲】\n{json.dumps(row.outline, ensure_ascii=False)}\n\n"
        f"【题型契约与模型】\n{contract_text()}\n\n【完整示例，只学格式不学内容】\n"
        f"{json.dumps(_example(), ensure_ascii=False)}"
    )
    payload, tokens, reason = await _ask_json(
        db, gateway, "pbl_studio_author", user, ok=lambda p: isinstance(p.get("pack"), dict), long=True
    )
    pack = payload.get("pack")
    if reason or not isinstance(pack, dict):
        _say(db, row, "system", f"全文没有生成出来：{_why(reason)}。大纲已保留，可直接再点「确认大纲」重试。",
             tokens=tokens)
        row.status = "outline"
        return
    revision = await _add_revision(db, row, pack=pack, source="ai", note="按大纲生成")
    _say(db, row, "assistant", str(payload.get("reply") or "第一版写好了。"), n=revision.n, tokens=tokens)
    await _repair(db, gateway, row, revision)
    row.status = "ready"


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
    try:
        if job == "outline":
            await _job_outline(db, gateway, row)
        elif job == "author":
            await _job_author(db, gateway, row)
        elif job == "message":
            await _job_message(db, gateway, row, str((payload or {}).get("text") or ""))
        else:
            await _job_student(db, gateway, row)
    except Exception:
        logger.exception("studio 任务失败：%s %s", job, session_id)
        await db.rollback()
        row = await _session(db, session_id)
        _say(db, row, "system", "这一步出错了，请稍后重试。")
    row.busy = False
    _progress(row, "idle", "")
    await db.commit()
