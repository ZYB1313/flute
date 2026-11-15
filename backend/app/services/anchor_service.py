"""画线锚点的归一化、构建与回找（I2 / F6）.

本模块是**纯函数层**：不碰数据库、不碰文件系统、不认识 HTTP。数据库那一半
（固化 chapter_path、状态翻转、越权过滤）在 :mod:`app.services.highlight_service`。
分开的理由与 ``markdown_service`` / ``parse_pipeline`` 一致——纯函数可以不建库
就把「同一句话出现多次」「原文被改写」「公式换了写法」这些真正会出错的分支测干净。

与前端 ``composables/useAnchor.ts`` 的关系
----------------------------------------
:func:`normalize_anchor` 与前端 ``normalizeAnchor`` **必须逐字同口径**。两侧算出
不同的归一化结果，就等于「画线时存的锚点」和「回找时算的锚点」永远对不上，
表现为整章画线无故标灰。两处的正则与替换顺序刻意保持一致，改动其一时必须同步
另一处，``tests/test_stage_p3_2_anchor.py`` 与前端 ``vault-normalise.spec.ts``
共同钉住这条契约。

为什么消歧要用编辑距离而不是相等比较
----------------------------------
I2 明写「用前后上下文做编辑距离消歧」。作者修订一个错别字、把句号改成叹号，
上下文就不再逐字相等；若用相等比较，一次标点修订会让整章画线全部标灰。
但编辑距离**只用于在多个候选之间排序**，不是「总能找到点什么」的兜底：
低于 :data:`MIN_CONTEXT_SIMILARITY` 或最优不唯一时一律 mismatch。
「不假装在原位」比「总能挂上去」重要得多。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

__all__ = [
    "CONTEXT_CHARS",
    "Anchor",
    "AnchorHit",
    "build_anchor",
    "markdown_plain_text",
    "normalize_anchor",
    "resolve_anchor",
]

#: I2 规定的上下文字数：前后各 50 字。
CONTEXT_CHARS: Final[int] = 50

#: 上下文相似度的接受下限。低于它说明候选位置周围的文字已经和落库时面目全非，
#: 此时「最像的那个」也只是矮子里拔将军，挂上去等于骗用户。
#: 0.6 的含义是「至少六成字符还对得上」，足以容忍标点与错别字修订，
#: 又不至于让整段被替换后仍然命中。
MIN_CONTEXT_SIMILARITY: Final[float] = 0.6

#: 最优与次优的最小差距。差距小于它就算**并列**，按 I2「无唯一命中」判 mismatch。
#: 不留这个容差的话，两个几乎一样好的候选会因为一个字符的偶然差异被强行分出
#: 胜负，而那个差异完全可能来自与语义无关的排版改动。
TIE_MARGIN: Final[float] = 0.05

_ZERO_WIDTH: Final = re.compile(r"[\u200b-\u200d\ufeff]")
_UNICODE_SPACE: Final = re.compile(r"[\u00a0\u2000-\u200a\u202f\u205f\u3000]")
_WHITESPACE: Final = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class Anchor:
    """一条画线的锚点四要素（不含 node_id 与 chapter_path，那两项由服务层补）.

    Attributes:
        anchor_text: 归一化后的锚点文本，用于匹配与消歧。
        context_before: 锚点前最多 :data:`CONTEXT_CHARS` 字，已归一化。
        context_after: 锚点后最多 :data:`CONTEXT_CHARS` 字，已归一化。
        highlighted_text: **原样**选中文本，给用户看与导出用（I4 的「语句」）。
    """

    anchor_text: str
    context_before: str
    context_after: str
    highlighted_text: str


@dataclass(frozen=True, slots=True)
class AnchorHit:
    """一次回找的结果.

    Attributes:
        status: ``active`` 或 ``mismatch``。mismatch 是诚实态而非错误态。
        index: 命中位置，**下标口径是归一化后的 haystack**；mismatch 时为 -1。
            它只在服务端内部用于取上下文，不作为锚点的一部分落库——I2 禁止
            使用字符位置做锚点，位置只是本次匹配的临时产物。
    """

    status: str
    index: int


def normalize_anchor(text: str) -> str:
    """把文本收敛成可比较的锚点形式（与前端 ``normalizeAnchor`` 同口径）.

    只做**不改变语义**的收敛：零宽字符、各类 Unicode 空格、连续空白，
    以及 LaTeX 的等价写法。刻意不做大小写折叠或标点删除——那会让两段不同的话
    误判成同一段，而误判比失配更危险。

    Args:
        text: 原始文本。

    Returns:
        str: 归一化结果。幂等：``normalize_anchor(normalize_anchor(x))`` 与之相等。
    """
    out = text or ""
    out = _ZERO_WIDTH.sub("", out)
    out = _UNICODE_SPACE.sub(" ", out)
    out = out.replace("\\dfrac", "\\frac").replace("\\tfrac", "\\frac")
    out = out.replace("\\left", "").replace("\\right", "")
    out = re.sub(r"\\[,;!:> ]", "", out)
    out = out.replace("\\quad", " ").replace("\\qquad", " ")
    return _WHITESPACE.sub(" ", out).strip()


def build_anchor(body: str, *, start: int, end: int) -> Anchor:
    """从正文与选区偏移构建锚点四要素.

    偏移只在这里用一次——**它是构建期的输入，不是落库的锚点**。I2 禁止用字符
    位置做锚点，落库的是文本与上下文；位置一旦存下来，公式渲染或排版微调就会
    让它失效。

    越界偏移被夹紧而不是抛异常：前端选区可能跨越被组件替换掉的节点，算出的
    偏移未必落在正文范围内。抛异常会让「画线」这个高频操作变成 500，
    而夹紧最多损失一点上下文。

    Args:
        body: 正文纯文本（调用方负责先做 markdown 投影或取自渲染结果）。
        start: 选区起点。
        end: 选区终点。

    Returns:
        Anchor: 四要素。``context_*`` 取原始窗口后再归一化，因此实际长度可能
        略短于 50（空白被折叠），这是诚实的——补空格凑长度等于伪造原文。
    """
    size = len(body)
    lo = max(0, min(start, size))
    hi = max(lo, min(end, size))
    return Anchor(
        anchor_text=normalize_anchor(body[lo:hi]),
        context_before=normalize_anchor(body[max(0, lo - CONTEXT_CHARS) : lo]),
        context_after=normalize_anchor(body[hi : hi + CONTEXT_CHARS]),
        highlighted_text=body[lo:hi],
    )


def _similarity(left: str, right: str) -> float:
    """两段文本的归一化编辑距离相似度，落在 [0, 1].

    两行滚动数组的 Levenshtein，空间 O(min(n, m))。上下文最长 50 字，
    单次比较最多 2500 个格子——在 J7 的 150MB 降级线附近这点开销可忽略，
    但**不能**改成保存整个 n×m 矩阵：重定位一篇文档要对几十条画线各算两次。

    Args:
        left: 一段文本。
        right: 另一段文本。

    Returns:
        float: 1 表示完全相同，0 表示毫无共同字符。两个空串视为 1（都「没有
        上下文」是一致状态，不是差异）。
    """
    if left == right:
        return 1.0
    if not left or not right:
        return 0.0
    # 让较短的那条当列，滚动数组更省。
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for i, lc in enumerate(left, start=1):
        current = [i]
        for j, rc in enumerate(right, start=1):
            current.append(
                min(
                    previous[j] + 1,  # 删除
                    current[j - 1] + 1,  # 插入
                    previous[j - 1] + (lc != rc),  # 替换
                )
            )
        previous = current
    return 1.0 - previous[-1] / len(left)


def _context_score(
    haystack: str,
    start: int,
    end: int,
    before: str,
    after: str,
) -> float:
    """一个候选位置的上下文得分.

    比较的是**等长窗口**：拿落库上下文的长度去截当前正文紧邻锚点的那一段，
    而不是拿 50 字窗口去比 8 字上下文——后者会因为长度差本身就产生巨大距离，
    让所有候选一律低分，消歧彻底失效。

    Args:
        haystack: 归一化后的当前正文。
        start: 候选锚点起点。
        end: 候选锚点终点。
        before: 落库时的前上下文（可空）。
        after: 落库时的后上下文（可空）。

    Returns:
        float: 两侧相似度的均值；只给了一侧就取那一侧；两侧都空返回 0。
    """
    scores: list[float] = []
    if before:
        scores.append(_similarity(before, haystack[max(0, start - len(before)) : start]))
    if after:
        scores.append(_similarity(after, haystack[end : end + len(after)]))
    return sum(scores) / len(scores) if scores else 0.0


def resolve_anchor(
    *,
    anchor_text: str,
    haystack: str,
    context_before: str = "",
    context_after: str = "",
) -> AnchorHit:
    """在正文里回找锚点（I2 三段式）.

    1. **精确匹配**：在归一化正文里找全部出现位置。唯一命中直接 active。
    2. **上下文消歧**：多个候选时用前后上下文的编辑距离打分，要求最优者
       既达到 :data:`MIN_CONTEXT_SIMILARITY`，又领先次优 :data:`TIE_MARGIN` 以上。
    3. **仍无唯一命中** → mismatch，index=-1，调用方保留数据并标灰。

    不做「模糊找一段最像的文字」：那会在原文被整段替换后仍然返回 active，
    正是 I2 要禁止的「假装在原位」。锚点本身必须精确出现，编辑距离只用于
    在**已经精确命中的多个位置**之间做选择。

    Args:
        anchor_text: 落库的锚点（未归一化也可，内部会再归一化一次）。
        haystack: 当前正文纯文本（同样内部归一化，不依赖调用方自觉）。
        context_before: 落库时的前上下文，可空。
        context_after: 落库时的后上下文，可空。

    Returns:
        AnchorHit: active + 归一化正文中的下标，或 mismatch + -1。
    """
    needle = normalize_anchor(anchor_text)
    if not needle:
        # 空锚点绝不能匹配到位置 0：那会把批注挂到文档开头，是最坏的假命中。
        return AnchorHit(status="mismatch", index=-1)
    hay = normalize_anchor(haystack)

    candidates: list[int] = []
    cursor = hay.find(needle)
    while cursor != -1:
        candidates.append(cursor)
        cursor = hay.find(needle, cursor + 1)

    if not candidates:
        return AnchorHit(status="mismatch", index=-1)
    if len(candidates) == 1:
        return AnchorHit(status="active", index=candidates[0])

    before = normalize_anchor(context_before)
    after = normalize_anchor(context_after)
    if not before and not after:
        # 多候选且无上下文可依 → 无唯一命中。取第一个就是「假装在原位」。
        return AnchorHit(status="mismatch", index=-1)

    scored = [
        (_context_score(hay, pos, pos + len(needle), before, after), pos)
        for pos in candidates
    ]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    best_score, best_pos = scored[0]
    runner_up = scored[1][0]

    if best_score < MIN_CONTEXT_SIMILARITY:
        return AnchorHit(status="mismatch", index=-1)
    if best_score - runner_up < TIE_MARGIN:
        return AnchorHit(status="mismatch", index=-1)
    return AnchorHit(status="active", index=best_pos)


# ---------------------------------------------------------------------------
# Markdown → 纯文本投影（服务端重定位用）
# ---------------------------------------------------------------------------

_FRONTMATTER: Final = re.compile(r"\A---\r?\n.*?\r?\n---[ \t]*\r?\n?", re.DOTALL)
_CALLOUT_DECL: Final = re.compile(r"^[ \t]*>[ \t]*\[![^\]]+\][+-]?[ \t]*", re.MULTILINE)
_QUOTE_PREFIX: Final = re.compile(r"^[ \t]*>[ \t]?", re.MULTILINE)
_WIKILINK: Final = re.compile(r"\[\[([^\[\]]+?)\]\]")
_IMAGE: Final = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MDLINK: Final = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_EMPHASIS: Final = re.compile(r"(\*\*|__|\*|_|~~|`)")
_HEADING: Final = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+", re.MULTILINE)
_LIST_BULLET: Final = re.compile(r"^[ \t]*(?:[-*+]|\d+\.)[ \t]+(?:\[[ xX]\][ \t]+)?", re.MULTILINE)
_TABLE_DELIM: Final = re.compile(r"^[ \t]*\|?[ \t:|-]{3,}\|[ \t:|-]*$", re.MULTILINE)


def markdown_plain_text(source: str) -> str:
    """把 Markdown 源码投影成纯文本，供服务端重定位使用.

    **这是一个近似投影，不是渲染器**。它与前端渲染后的纯文本在公式上必然不同：
    前端拿到的是 KaTeX 渲染出的可视字符，服务端没有 KaTeX，只能保留 LaTeX 源码。
    因此本函数的结果**只用于保守恢复**（见
    :func:`app.services.highlight_service.relocate_node_highlights`）：
    服务端只在能精确命中时把 mismatch 恢复成 active，**绝不**据此把 active 判成
    mismatch——那会因为投影口径差异产生大片假标灰。权威判定始终在前端，
    它手里有真正渲染后的 DOM。

    剥离顺序与前端渲染管线一致：frontmatter → callout 声明 → 引用前缀 →
    wikilink 与链接 → 强调标记 → 标题与列表符号。

    Args:
        source: Markdown 源码（可含 frontmatter）。

    Returns:
        str: 投影出的纯文本，**未归一化**（调用方按需过 :func:`normalize_anchor`）。
    """
    text = (source or "").replace("\r\n", "\n").replace("\r", "\n")
    text = _FRONTMATTER.sub("", text, count=1)
    text = _CALLOUT_DECL.sub("", text)
    text = _QUOTE_PREFIX.sub("", text)
    text = _WIKILINK.sub(lambda m: m.group(1).split("|")[-1], text)
    text = _IMAGE.sub(r"\1", text)
    text = _MDLINK.sub(r"\1", text)
    text = _TABLE_DELIM.sub("", text)
    text = _HEADING.sub("", text)
    text = _LIST_BULLET.sub("", text)
    text = _EMPHASIS.sub("", text)
    return text.replace("|", " ")
