"""Every model call of the PBL domain, each with an offline fallback.

原则：**模型不在线时，三幕闭环照样走得通**。判定类调用失败 → 回退关键词档位或
``uncertain``（放行）；教练失败 → 固定文案引导学生用分级提示（提示是内容作者写好
存在库里的，不依赖模型）。没有任何一条学习路径会因为上游故障走不下去。

通道分工（规划 §6、§七）：教练与即时判定走 CHAT（免费通道）；路径评审与后台草稿
走大题陪写的付费池 ``_pooled_call``。
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.ai_gateway.gateway import GatewayEventKind
from app.services.ai_gateway.routing import RoutingMode
from app.services.pbl import judge
from app.services.pbl.prompts import PERSONAS, coach_prompt, load_prompt
from app.services.pbl.schema import split_products

__all__ = [
    "COACH_FALLBACK",
    "build_coach_messages",
    "draft_micros",
    "judge_formula",
    "judge_text",
    "pick_persona",
    "write_path_review",
]

logger = logging.getLogger("kbsite.pbl.coach")

#: 教练不可用时的固定回复。诚实，并给出立刻能用的替代路径。
COACH_FALLBACK: Final[str] = (
    "教练暂时不在线。你可以先点「给我一点提示」——提示是按这一步准备好的，不需要等；"
    "进度已经保存，随时可以回来再问。"
)

#: 教练上下文的独立字符预算。裁剪优先级：当前步 > 情境 > 历史。
_COACH_CONTEXT_CHARS: Final[int] = 2600
_HISTORY_TURNS: Final[int] = 4
_JUDGE_TIMEOUT: Final[float] = 12.0
_REVIEW_TIMEOUT: Final[float] = 90.0
_DRAFT_TIMEOUT: Final[float] = 150.0
_MAX_REPLY: Final[int] = 4000


async def _collect(
    gateway: Any,
    messages: list[dict[str, str]],
    *,
    timeout: float,
    mode: RoutingMode = RoutingMode.CHAT,
    channel_id: str | None = None,
) -> str:
    """Buffer one reply through the configured PBL channel; empty on failure."""
    request_id = uuid.uuid4().hex
    prefs: dict[str, Any] = {"preferred_channel_id": channel_id} if channel_id else {}

    async def _run() -> str:
        await gateway.ensure_available(mode, **prefs)
        parts: list[str] = []
        size = 0
        async for event in gateway.stream(
            mode=mode,
            messages=messages,
            request_id=request_id,
            enable_thinking=False,
            **prefs,
        ):
            if event.kind is GatewayEventKind.DELTA:
                parts.append(event.text)
                size += len(event.text)
                if size > _MAX_REPLY:
                    break
            elif event.kind is GatewayEventKind.ERROR:
                return ""
        return "".join(parts)

    try:
        return await asyncio.wait_for(_run(), timeout=timeout)
    except Exception:
        logger.warning("pbl 判定调用失败 request=%s", request_id, exc_info=True)
        return ""


def _json(raw: str) -> dict[str, Any]:
    """Parse a one-shot JSON reply; empty dict when unusable."""
    from app.services.solve.ai_problem import _extract_json

    try:
        payload = _extract_json(raw)
    except (ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _clean_ask(value: Any, forbidden: list[str]) -> str:
    """Bound a model-written question and drop it if it leaks the reference."""
    text = str(value or "").strip()[:160]
    squeezed = text.replace(" ", "")
    if any(f and f.replace(" ", "") in squeezed for f in forbidden):
        return ""
    return text


async def judge_text(
    session: AsyncSession,
    gateway: Any,
    *,
    question: str,
    text: str,
    keywords: list[list[str]],
    sample: str,
    use_model: bool,
) -> dict[str, str]:
    """Three-tier judgement of one sentence.

    Args:
        session: database session (prompt lookup).
        gateway: the AI gateway.
        question: what the learner was asked.
        text: the learner's sentence.
        keywords: authored synonym groups (fallback judge + hint to the model).
        sample: authored reference, never echoed back.
        use_model: False once the per-session model budget is spent.

    Returns:
        dict[str, str]: ``{tier, ask, by}`` with ``by`` in ``model`` / ``rule``.
    """
    fallback = judge.text_tier(text, keywords)
    generic = "这句话换到别的题上也成立吗？补一句：你用了什么、凭什么可以这样用。"
    # 明显没写东西的，不值得花一次模型调用。
    if len("".join(text.split())) < 6:
        return {"tier": judge.TIER_VAGUE, "ask": generic, "by": "rule"}
    if use_model:
        from app.services.pbl import settings as pbl_settings

        channel_id = await pbl_settings.ai_channel_id(session)
        system, _version = await load_prompt(session, "pbl_judge_text")
        points = "；".join("/".join(group[:3]) for group in keywords) or "（无）"
        user = (
            f"【问题】{question[:600]}\n【参考要点】{points[:300]}\n"
            f"【参考说法】{sample[:300] or '（无）'}\n【学生写的】{text[:600]}"
        )
        reply = _json(
            await _collect(
                gateway,
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                timeout=_JUDGE_TIMEOUT,
                channel_id=channel_id,
            )
        )
        tier = reply.get("tier")
        if tier in (judge.TIER_VAGUE, judge.TIER_OK, judge.TIER_EXCELLENT):
            ask = _clean_ask(reply.get("ask"), [sample])
            if tier == judge.TIER_VAGUE and not ask:
                ask = generic
            return {"tier": str(tier), "ask": ask, "by": "model"}
    return {
        "tier": fallback,
        "ask": generic if fallback == judge.TIER_VAGUE else "",
        "by": "rule",
    }


async def judge_formula(
    session: AsyncSession,
    gateway: Any,
    *,
    step: dict[str, Any],
    latex: str,
    use_model: bool,
) -> dict[str, str]:
    """Symbolic check first; a model only breaks an ``uncertain`` tie.

    Returns:
        dict[str, str]: ``{verdict, ask, by}``.
    """
    from app.services.solve.symbolic import check_expressions

    latex = split_products(latex)
    references = [split_products(r) for r in (step["answer"], *step["accept"])]
    verdicts: list[str] = []
    for reference in references:
        result = await check_expressions(latex, reference)
        verdicts.append(str(result["verdict"]))
        if verdicts[-1] == judge.CORRECT:
            return {"verdict": judge.CORRECT, "ask": "", "by": "symbolic"}
    if all(v == judge.INCORRECT for v in verdicts):
        for trap in step["traps"]:
            hit = await check_expressions(latex, split_products(trap["latex"]))
            if hit["verdict"] == judge.CORRECT:
                return {"verdict": judge.INCORRECT, "ask": trap["ask"], "by": "symbolic"}
        ask = "挑一个简单的数代进去试试：你写的式子和题目描述的情形对得上吗？"
        return {"verdict": judge.INCORRECT, "ask": ask, "by": "symbolic"}
    if use_model:
        from app.services.pbl import settings as pbl_settings

        channel_id = await pbl_settings.ai_channel_id(session)
        system, _version = await load_prompt(session, "pbl_judge_formula")
        user = (
            f"【这一步要求】{step['prompt_md'][:500]}\n"
            f"【参考式】{step['answer'][:400]}\n【学生写的】{latex[:400]}"
        )
        reply = _json(
            await _collect(
                gateway,
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                timeout=_JUDGE_TIMEOUT,
                channel_id=channel_id,
            )
        )
        verdict = reply.get("verdict")
        if verdict in (judge.CORRECT, judge.INCORRECT):
            ask = _clean_ask(reply.get("ask"), references)
            return {"verdict": str(verdict), "ask": ask, "by": "model"}
    return {
        "verdict": judge.UNCERTAIN,
        "ask": "这个写法自动核对没有把握，先按你的思路继续；后面的步骤会帮你检验它。",
        "by": "symbolic",
    }


def pick_persona(act: int, requested: str | None) -> str:
    """Persona for this moment: explicit choice wins, else follow the act."""
    if requested in PERSONAS:
        return str(requested)
    return {1: "modeling", 2: "modeling", 3: "solving"}.get(act, "expression")


async def build_coach_messages(
    session: AsyncSession,
    *,
    persona: str,
    facts: dict[str, str],
    history: list[dict[str, Any]],
    question: str,
    subject: str = "",
) -> list[dict[str, str]]:
    """Assemble one coach turn inside the character budget.

    参考答案**不进上下文**：教练拿到的是作者写的分级提示，这些本来就能给学生看。
    上下文里没有答案，就不存在「被学生套出来」这回事。

    Args:
        session: database session.
        persona: resolved persona key.
        facts: ``scenario`` / ``stage`` / ``current`` / ``hints`` / ``prediction``.
        history: previous turns ``[{q, a}]``, oldest first.
        question: what the learner just typed.
        subject: the micro's subject; engineering subjects get the engineering coaches.

    Returns:
        list[dict[str, str]]: messages for the gateway.
    """
    system, _version = await load_prompt(session, coach_prompt(persona, subject))
    head = (
        f"【进行到】{facts['stage']}\n【眼前这一步】{facts['current'][:900]}\n"
        f"【可以用来引导的线索】{facts['hints'][:500] or '（无）'}\n"
        f"【他开始前的预判】{facts['prediction'][:120] or '（没写）'}\n"
    )
    room = max(200, _COACH_CONTEXT_CHARS - len(head))
    context = f"【情境】{facts['scenario'][: min(room, 900)]}\n{head}"
    messages = [{"role": "system", "content": f"{system}\n\n{context}"}]
    budget = max(0, _COACH_CONTEXT_CHARS - len(context))
    turns: list[dict[str, str]] = []
    for turn in reversed(history[-_HISTORY_TURNS:]):
        asked, answered = str(turn.get("q", ""))[:300], str(turn.get("a", ""))[:400]
        budget -= len(asked) + len(answered)
        if budget < 0:
            break
        turns[:0] = [
            {"role": "user", "content": asked},
            {"role": "assistant", "content": answered or "（未回复）"},
        ]
    return [*messages, *turns, {"role": "user", "content": question[:600]}]


async def write_path_review(session: AsyncSession, gateway: Any, *, material: str) -> str:
    """Long-form path review through the paid pool; empty string on failure."""
    from app.services.pbl import settings as pbl_settings

    channel_id = await pbl_settings.ai_channel_id(session)
    system, _version = await load_prompt(session, "pbl_path_review")
    try:
        raw = await _collect(
            gateway,
            [
                {"role": "system", "content": system},
                {"role": "user", "content": material[:9000]},
            ],
            timeout=_REVIEW_TIMEOUT,
            mode=RoutingMode.SOLVE,
            channel_id=channel_id,
        )
    except Exception:
        logger.warning("pbl 路径评审生成失败", exc_info=True)
        return ""
    text = raw.strip()
    return "" if len(text) < 80 else text[:8000]


async def draft_micros(
    session: AsyncSession,
    gateway: Any,
    *,
    brief: str,
    count: int,
    example: dict[str, Any],
    domain: str = "math",
) -> tuple[list[dict[str, Any]], str]:
    """Generate draft packs for the operator's workbench.

    Args:
        session: database session.
        gateway: the AI gateway.
        brief: the operator's description of the real problem (facts only).
        count: how many packs to ask for.
        example: one complete pack, so the model copies field names exactly.
        domain: ``math`` (choice/numeric steps) or ``engineering`` (v3.9.0: interactive
            ``sim`` steps built only from the registered models, listed in the prompt).

    Returns:
        tuple[list[dict], str]: raw packs (unvalidated) and a failure reason.
    """
    from app.services.pbl import settings as pbl_settings

    channel_id = await pbl_settings.ai_channel_id(session)
    engineering = domain == "engineering"
    name = "pbl_card_draft_eng" if engineering else "pbl_card_draft"
    system, _version = await load_prompt(session, name)
    models = ""
    if engineering:
        from app.services.pbl.sim import catalog_text

        models = f"【可用的仿真模型（只能用这些输入名和指标名）】\n{catalog_text()}\n\n"
    user = (
        f"【要拆解的真实问题】\n{brief[:6000]}\n\n【数量】{count} 个\n\n{models}"
        "【字段示例，只学格式不学内容】\n"
        f"{json.dumps(example, ensure_ascii=False)}"
    )
    try:
        raw = await _collect(
            gateway,
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            timeout=_DRAFT_TIMEOUT,
            mode=RoutingMode.SOLVE,
            channel_id=channel_id,
        )
    except Exception:
        logger.warning("pbl 草稿生成失败", exc_info=True)
        return [], "模型暂时不可用，请稍后再试"
    if not raw.strip():
        return [], "模型中途断开，请稍后再试"
    items = _json(raw).get("items")
    packs = [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
    return packs[:count], "" if packs else "模型没有返回可用的内容，请补充更多题目事实后重试"
