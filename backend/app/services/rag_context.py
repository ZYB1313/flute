"""RAG context assembly: retrieval, learning profile, and the C5 token budget.

本模块只做**上下文组装**，不碰网关、不碰 SSE、不碰数据库连接管理。它的输入是
已经查好的检索片段与学习画像文本，输出是**恰好一条**要发给上游的 ``messages``
列表（``[{"role", "content"}, ...]``），且总 token 落在 C5 的预算内。

为什么组装要独立成一层，而不是塞进 ``api/v1/ai.py``
------------------------------------------------
C5 的预算规则（system 压缩提示 + 检索段 + 最近 6 轮 + 学习画像 ≤ 400 token，历史
不累积、检索段每轮重算）是**可单独证伪**的：给它 20 轮历史，它必须只保留最近 6
轮；给它超长的检索段，它必须裁到预算内。把这段逻辑放进端点，就只能靠起一个 ASGI
app、造一个登录态、跑一次 HTTP 才能测，而它本身与 HTTP 毫无关系。独立成纯函数，
门禁三（连聊 20 轮 tokens_in 不线性膨胀）就能直接在函数层钉死。

C5 的「400 token」与 C7 的「token 一律取响应体 usage、禁止自估」不冲突
------------------------------------------------------------------
两者管的是**不同的量**：

* C7 管的是**埋点统计** —— 请求**结束后**记进 ``channel_usage`` 的 tokens_in /
  tokens_out，必须来自上游响应体的 ``usage``，因为那才是要和账单对账的真实值。
* C5 管的是**发送前的入参裁剪** —— 请求**发出前**决定往上下文里塞多少历史与检索
  段。这时上游还没被调用，根本没有 ``usage`` 可读，只能用一个本地估算来决定裁剪
  线。估算偏保守（宁可少塞）不会造成任何账单误差，因为账单只认响应体。

所以 :func:`estimate_tokens` 是一个**只用于裁剪决策**的保守估算，绝不写进
``channel_usage``，也不参与任何计费或对账。

token 估算为什么按字符粗算而不引入 tokenizer
----------------------------------------
J 组的硬约束是 2GB 内存 / 40GB 磁盘。tiktoken 之类要下载并常驻一份 BPE 词表
（几十 MB 磁盘 + 运行时内存），而本模块只需要一个**够用的裁剪线**：估高了顶多
少塞一两句历史（用户无感，模型上下文本就有余量），估低了才会撑爆预算。所以这里
按「CJK 每字 1 token、其余每 4 字符 1 token」粗算，偏保守，零依赖、零磁盘。
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass

__all__ = [
    "CHAT_CONTEXT_BUDGET_TOKENS",
    "CONTEXT_BUDGET_TOKENS",
    "MAX_HISTORY_TURNS",
    "REFUSAL_TEMPLATE",
    "Passage",
    "assemble_feynman_messages",
    "assemble_messages",
    "estimate_tokens",
    "strip_markup",
    "truncate_to_tokens",
]

#: C5：system 压缩提示 + 检索段 + 最近 6 轮历史 + 学习画像的**总**预算。
CONTEXT_BUDGET_TOKENS: int = 400

#: v1.2.4：问答端点的独立预算。B1-B5 安全条款 + 适度联网指引把 system 提示扩到
#: 约 300 token，沿用 400 会把检索段与历史整块挤光（费曼 1.1 踩过的同款根因）。
#: 通用组装器的默认值仍是 C5 的 400（纯函数门禁不动），只有问答端点显式传 900。
CHAT_CONTEXT_BUDGET_TOKENS: int = 900

#: C5：只带最近 6 轮历史。一轮 = 一问一答（user + assistant）两条消息。
MAX_HISTORY_TURNS: int = 6

#: C4：检索为空时的固定拒答模板，逐字来自总纲，禁止模型自由发挥。
REFUSAL_TEMPLATE: str = "本书未收录相关内容，无法回答"

#: 一段被裁掉的检索/画像内容的省略标记。
_ELLIPSIS: str = "…"

_MARK_RE = re.compile(r"<[^>]+>")

#: CJK 字符（含中日韩标点与全角符号）。这些在主流 BPE 下基本都是 1 字 1 token，
#: 而拉丁字母约 4 字符 1 token —— 分开算才不至于把中文预算低估 4 倍。
_CJK_RE = re.compile(
    "[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]"
)

#: 检索段的小标题。写死在代码里（D1：不建 prompt_templates 表，本阶段也不需要）。
_PASSAGE_HEADING: str = "【书内资料】"

#: 学习画像的小标题。
_PROFILE_HEADING: str = "【学习画像】"

#: system 块内各部分（基础提示 / 资料 / 画像）之间的分隔。
_SEP: str = "\n\n"

#: 每插入一个分隔符的 token 成本，预算里要预留，否则会切超。
#:
#: 写成字面量而不是 ``estimate_tokens(_SEP)``：模块级常量在 ``estimate_tokens``
#: **定义之前**求值，那样会在 import 期抛 NameError（实测踩过）。数值 1 = ceil(2/4)
#: 由 :func:`estimate_tokens` 的规则推出，``test_sep_cost_matches_the_estimator``
#: 把它和真实估算钉在一起，改 ``_SEP`` 而忘了改这里就会红。
_SEP_COST: int = 1


@dataclass(frozen=True, slots=True)
class Passage:
    """One retrieved in-book passage fed to the model.

    Attributes:
        title: 文档标题，给模型一点出处语境。
        text: 片段纯文本（已剥掉 ``<mark>`` 与 HTML 转义）。
        score: 相关度，越高越靠前；裁剪时从低分往高分保留。
    """

    title: str
    text: str
    score: float = 0.0
    #: 出处笔记的 id（V3.6.0），只给前端做跳转，不进提示词。
    node_id: str = ""


def estimate_tokens(text: str) -> int:
    """Estimate the token count of ``text`` for budget trimming only.

    Args:
        text: 任意文本。

    Returns:
        int: 保守估算的 token 数（见模块 docstring：只用于裁剪，不用于计费）。
    """
    if not text:
        return 0
    cjk = _CJK_RE.findall(text)
    cjk_count = len(cjk)
    ascii_count = len(text) - cjk_count
    # 中文按每字 1 token；其余按每 4 字符 1 token（向上取整，偏保守）。
    return cjk_count + -(-ascii_count // 4)


def strip_markup(snippet: str) -> str:
    """Strip ``<mark>`` tags and undo HTML escaping from a search snippet.

    Args:
        snippet: :func:`app.services.content._snippet` 产出的高亮片段。

    Returns:
        str: 纯文本，适合直接拼进 prompt。
    """
    return html.unescape(_MARK_RE.sub("", snippet))


def assemble_messages(
    *,
    query: str,
    passages: Sequence[Passage],
    history: Sequence[dict[str, str]],
    profile: str,
    system_prompt: str,
    budget: int = CONTEXT_BUDGET_TOKENS,
) -> list[dict[str, str]]:
    """Assemble one request's messages, trimmed to the C5 budget.

    Args:
        query: 本轮用户问题（**永远保留**，不裁）。
        passages: 检索段，已按相关度降序。
        history: 前端传来的历史，oldest first，可能远超 6 轮。
        profile: 学习画像文本（薄弱概念 + 最近错因），可为空串。
        system_prompt: 压缩版 system 提示（D1），**永远保留**，不裁。
        budget: 总 token 预算。默认 C5 的 400；v1.2.4 问答端点因安全条款扩写
            显式传 :data:`CHAT_CONTEXT_BUDGET_TOKENS`（900）。

    Returns:
        list[dict[str, str]]: ``[system, *最近6轮, user(query)]``，总 token ≤
        ``budget``。裁剪优先级（保留优先级从高到低）：检索段 →
        历史 → 画像；system 与当前 query 永不裁。
    """
    return _assemble(
        query=query,
        passages=passages,
        history=history,
        profile=profile,
        system_prompt=system_prompt,
        budget=budget,
        history_turns=MAX_HISTORY_TURNS,
        history_first=False,
    )


def assemble_feynman_messages(
    *,
    query: str,
    passages: Sequence[Passage],
    history: Sequence[dict[str, str]],
    profile: str,
    system_prompt: str,
    budget: int,
    history_turns: int = 12,
    profile_floor: int = 0,
) -> list[dict[str, str]]:
    """Assemble ONE feynman turn with its own budget and history-first trimming.

    为什么费曼不能复用对话的 400 预算（1.1 根因修复）
    ------------------------------------------------
    费曼 system 提示约一千余 token，远超 C5 的 400。沿用对话组装器时
    ``remaining = max(0, 400 - fixed)`` 恒为 0：资料、历史、画像被整块裁光，
    收尾轮模型只看到「N 题已走完，请输出清单」而没有任何作答证据，只能概率性
    输出 ``{"weaknesses":[]}`` —— 这就是「本章无薄弱点」假象的来源。费曼与命题
    一样是独立形状，预算独立（A13 环境变量 ``AI_FEYNMAN_CONTEXT_BUDGET_TOKENS``）。

    为什么历史优先而不是检索段优先
    ----------------------------
    对话里检索段是回答的直接依据；费曼里**本轮问答记录**才是判定与收尾清单的
    直接依据（D7 的 evidence 必须指明第几题的具体表现）。书内资料只是讲解的
    佐证，所以裁剪顺序反过来：历史 → 检索段 → 画像。历史窗口也放宽到整轮
    ``history_turns``（默认 12，覆盖上限 10 题的一问一答），仍按整轮丢最旧。

    Args:
        query: 本轮指令（**永远保留**，不裁）。
        passages: 检索段，已按相关度降序。
        history: 前端重放的历史，oldest first。
        profile: 学习画像文本，可为空串。
        system_prompt: 压缩版费曼提示（D1），**永远保留**，不裁。
        budget: 总 token 预算（来自配置，非 C5 的 400）。
        history_turns: 最多保留的轮数（一轮 = user + assistant 两条）。
        profile_floor: 画像保底 token（v1.7 需求5：防量化权重被历史整块裁掉）。

    Returns:
        list[dict[str, str]]: ``[system, *历史窗口, user(query)]``。
    """
    return _assemble(
        query=query,
        passages=passages,
        history=history,
        profile=profile,
        system_prompt=system_prompt,
        budget=budget,
        history_turns=history_turns,
        history_first=True,
        profile_floor=profile_floor,
    )


def _assemble(
    *,
    query: str,
    passages: Sequence[Passage],
    history: Sequence[dict[str, str]],
    profile: str,
    system_prompt: str,
    budget: int,
    history_turns: int,
    history_first: bool,
    profile_floor: int = 0,
) -> list[dict[str, str]]:
    """Shared assembly core; the two public wrappers pin their own budgets.

    Args:
        query: 本轮用户问题（永不裁）。
        passages: 检索段。
        history: 前端历史。
        profile: 画像文本。
        system_prompt: system 提示（永不裁）。
        budget: 总预算。
        history_turns: 历史窗口轮数上限。
        history_first: True 时历史先占预算（费曼），False 时检索段先占（对话）。
        profile_floor: 画像保底 token（仅历史优先分支生效；默认 0 保持旧行为）。

    Returns:
        list[dict[str, str]]: 组装好的消息列表。
    """
    window = _trim_history(history, max_turns=history_turns)

    # system 与 query 是「永不裁」的两端，先把它们的开销扣掉，剩下的才是检索段 +
    # 历史 + 画像三家分的预算。
    fixed = estimate_tokens(system_prompt) + estimate_tokens(query)
    remaining = max(0, budget - fixed)

    parts = [system_prompt]

    if history_first:
        # 费曼：本轮问答记录是判定与收尾清单的直接依据，先占预算；资料拿剩余。
        # 注意 remaining 已扣除 system 与 query，这里**不得**再减 used（system），
        # 否则系统提示被扣两次，历史会被错误地整块裁光 —— 正是本次要修的根因形状。
        # v1.7 需求5：profile_floor > 0 时为画像（含量化权重）预留保底预算，
        # 历史先占但不得把画像整块挤掉（综合测试模式传 80）。默认 0 保持旧行为。
        reserve = min(profile_floor, max(0, remaining - _SEP_COST)) if profile else 0
        history_room = max(0, remaining - reserve)
        while window and sum(estimate_tokens(m["content"]) for m in window) > history_room:
            window = _drop_oldest_turn(window)
        history_cost = sum(estimate_tokens(m["content"]) for m in window)
        passage_budget = remaining - history_cost - _SEP_COST - reserve
        passage_block = _render_passages(passages, passage_budget)
        passage_cost = estimate_tokens(passage_block) + _SEP_COST if passage_block else 0
        if passage_block:
            parts.append(passage_block)
        profile_room = max(reserve, remaining - history_cost - passage_cost - _SEP_COST)
        profile_block = _render_profile(profile, profile_room)
    else:
        # 对话：按 C5 的列举顺序分配，检索段是回答问题的直接依据，优先级最高。
        # 反过来（历史先占）会让一场长对话把书内资料整块挤掉，模型只能凭聊天记录
        # 自由发挥 —— 那正是 C4 要禁的形状。
        # remaining 已扣除 system 与 query（「永不裁」的两端），这里**不得**再减
        # used（system），否则系统提示被扣两次：900 预算下资料块拿到的余量凭空少
        # 一整个 system 的开销，历史窗口会被整块裁光 —— 与费曼 1.1 修过的同款
        # 根因形状（见 history_first 分支的同款注释）。
        passage_block = _render_passages(passages, remaining - _SEP_COST)
        passage_cost = estimate_tokens(passage_block) + _SEP_COST if passage_block else 0
        if passage_block:
            parts.append(passage_block)
        history_room = max(0, remaining - passage_cost)
        while window and sum(estimate_tokens(m["content"]) for m in window) > history_room:
            window = _drop_oldest_turn(window)
        history_cost = sum(estimate_tokens(m["content"]) for m in window)
        profile_block = _render_profile(
            profile, remaining - passage_cost - history_cost - _SEP_COST
        )
    if profile_block:
        parts.append(profile_block)

    return [
        {"role": "system", "content": _SEP.join(parts)},
        *window,
        {"role": "user", "content": query},
    ]


def _trim_history(
    history: Sequence[dict[str, str]], *, max_turns: int = MAX_HISTORY_TURNS
) -> list[dict[str, str]]:
    """Keep at most the last ``max_turns`` turns, dropping client ``system``.

    ``ChatMessage.role`` 允许 ``system``，所以前端**能**在历史里夹带 system 消息。
    原样透传等于让任何人注入自己的 system 提示，直接绕过 D1「运行时注入模型的必须
    是压缩版 system 提示」—— 那是越狱的标准入口。所以 system 只能由服务端组装，
    历史里出现的一律丢掉。

    Args:
        history: 前端传来的历史，oldest first。
        max_turns: 轮数上限（默认 C5 的 6；费曼放宽到整轮题数）。

    Returns:
        list[dict[str, str]]: 只剩 user/assistant、最多 ``max_turns*2`` 条、
        且不以 assistant 开头的窗口。
    """
    cleaned = [
        {"role": str(m.get("role", "")), "content": str(m.get("content", ""))}
        for m in history
        if m.get("role") in ("user", "assistant")
    ]
    window = cleaned[-(max_turns * 2) :]
    # 截断可能把窗口切在一轮中间，留下一条没头没尾的回答。按轮对齐：以 assistant
    # 开头就丢掉它。
    if window and window[0]["role"] == "assistant":
        window = window[1:]
    return window


def _drop_oldest_turn(window: list[dict[str, str]]) -> list[dict[str, str]]:
    """Drop the oldest turn (a user/assistant pair) from a history window.

    Args:
        window: 当前历史窗口。

    Returns:
        list[dict[str, str]]: 去掉最旧一轮后的窗口。
    """
    if len(window) >= 2 and window[0]["role"] == "user" and window[1]["role"] == "assistant":
        return window[2:]
    return window[1:]


def _render_passages(passages: Sequence[Passage], max_tokens: int) -> str:
    """Render retrieval passages into one block that fits ``max_tokens``.

    高分优先保留：塞不下时**先丢低分**的，只有连一条都塞不下时才截断那一条。丢低分
    比把每条都截一半更有用 —— 半截的资料容易让模型断章取义。

    Args:
        passages: 检索片段。
        max_tokens: 本块可用的 token 上限（含小标题）。

    Returns:
        str: 拼好的资料块；塞不下任何东西时为空串。
    """
    if not passages or max_tokens <= 0:
        return ""
    ordered = sorted(passages, key=lambda p: -p.score)
    for count in range(len(ordered), 0, -1):
        lines = [
            f"{index}. 《{item.title}》{item.text}"
            for index, item in enumerate(ordered[:count], start=1)
        ]
        block = f"{_PASSAGE_HEADING}\n" + "\n".join(lines)
        if estimate_tokens(block) <= max_tokens:
            return block
        if count == 1:
            return _truncate_single_passage(ordered[0], max_tokens)
    return ""


def _truncate_single_passage(passage: Passage, max_tokens: int) -> str:
    """Truncate the highest-scoring passage so the whole block still fits.

    Args:
        passage: 唯一（也是最高分）的那条片段。
        max_tokens: 本块可用的 token 上限。

    Returns:
        str: 截断后的资料块；连标题都塞不下时为空串。
    """
    prefix = f"{_PASSAGE_HEADING}\n1. 《{passage.title}》"
    room = max_tokens - estimate_tokens(prefix) - estimate_tokens(_ELLIPSIS)
    if room <= 0:
        return ""
    block = prefix + _truncate(passage.text, room)
    return block if estimate_tokens(block) <= max_tokens else ""


def _render_profile(profile: str, max_tokens: int) -> str:
    """Render the learning profile into one block that fits ``max_tokens``.

    Args:
        profile: 画像文本（薄弱概念 + 最近错因），可为空。
        max_tokens: 本块可用的 token 上限（含小标题）。

    Returns:
        str: 拼好的画像块；没有画像或塞不下时为空串。
    """
    if not profile or max_tokens <= 0:
        return ""
    room = max_tokens - estimate_tokens(_PROFILE_HEADING) - _SEP_COST
    if room <= 0:
        return ""
    text = _truncate(profile, room)
    if not text:
        return ""
    block = f"{_PROFILE_HEADING}\n{text}"
    return block if estimate_tokens(block) <= max_tokens else ""


def truncate_to_tokens(text: str, max_tokens: int) -> str:
    """Public wrapper of :func:`_truncate` for API-layer length hard gates.

    v2.0.2 需求2（上下文防溢出）：组装器对 system 与当前 query 的「永不裁」是
    **预算下限保证**（见 test_assemble_never_drops_current_query...），不是允许
    无限长输入。API 层必须在组装**之前**把用户输入与管理员可配提示裁到安全线，
    否则一条 8000 字中文提问（≈8000 token）会把 900 的预算整个撑破，检索段与
    历史被挤光，甚至逼近上游模型的上下文上限。截断统一走这里，省略标记与
    二分切点和组装器内部完全一致。

    Args:
        text: 原文。
        max_tokens: token 上限（含省略号）。

    Returns:
        str: 原文（本就塞得下）或截断后加省略号；上限不足时为空串。
    """
    return _truncate(text, max_tokens)


def _truncate(text: str, max_tokens: int) -> str:
    """Cut ``text`` so its estimate fits ``max_tokens``, marking the cut.

    用二分而不是按比例估算切点：估算函数对长度单调，二分必然收敛到「塞得下的最长
    前缀」，而按比例切在混排文本上会切超或切少。

    Args:
        text: 原文。
        max_tokens: token 上限（含省略号）。

    Returns:
        str: 原文（本就塞得下）或截断后加省略号；上限不足一个省略号时为空串。
    """
    if max_tokens <= 0 or not text:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    mark_cost = estimate_tokens(_ELLIPSIS)
    room = max_tokens - mark_cost
    if room <= 0:
        return ""
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if estimate_tokens(text[:mid]) <= room:
            low = mid
        else:
            high = mid - 1
    return text[:low] + _ELLIPSIS
