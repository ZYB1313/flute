"""Planning a quiz round: which point each question tests, and no duplicates.

V2.3.0 起，命题不再让模型一次吐出固定 4 题，而是**先排好一张命题清单**再分批生成：

1. 从选定笔记正文里提取重点知识点并打分（纯词面，零模型调用）；
2. 排出 N 个题位，每个题位写明「考哪个知识点、考到什么层次、什么难度、从哪个角度」；
3. 分批（每批至多 4 题）生成，每批只带与这几个题位有关的正文片段；
4. 每道题过契约校验与查重，不合格的题位下一批补。

「不重复」因此有三道保险：题位本身（知识点 × 角度）互不相同；已出题干写进提示；
以及 :class:`DuplicateGuard` 的机器查重——改几个数字也算重复。

单章速测的 N 由用户选（1–12）。综合组卷的 N **由重点知识点数量决定**：每个重点
一题，少于 4 个补到 4 题，多于 20 个时按章节均衡取最重要的 20 个。这条规则与实际
出题走同一个 :func:`build_plan`，所以界面上说几题就是几题。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final

from app.services.quiz_service import QuizQuestion, _clip
from app.services.rag_context import estimate_tokens

__all__ = [
    "BATCH_SIZE",
    "LEVEL_LABELS",
    "MAX_PAPER",
    "MAX_SINGLE",
    "MIN_PAPER",
    "PAPER_RULE",
    "DuplicateGuard",
    "Plan",
    "Slot",
    "build_plan",
    "excerpt_for",
    "is_generic_name",
    "rank_points",
    "round_rules",
    "score_slots",
    "shuffle_options",
    "slot_block",
]

#: 单章速测题量上限。
MAX_SINGLE: Final[int] = 12
#: 综合组卷题量边界。
MIN_PAPER: Final[int] = 4
MAX_PAPER: Final[int] = 20
#: 每批生成几题。与旧的一次 4 题同一体量，单批时延与输出稳定性都是验证过的。
BATCH_SIZE: Final[int] = 4
#: 每章最多取几个重点参与组卷。
_PER_CHAPTER: Final[int] = 8

PAPER_RULE: Final[str] = (
    f"每个重点知识点命一题：不足 {MIN_PAPER} 个时补到 {MIN_PAPER} 题，"
    f"超过 {MAX_PAPER} 个时按笔记均衡取最重要的 {MAX_PAPER} 个。"
)

#: 题位层次。键进 wire 与落库，值给人看。
LEVEL_LABELS: Final[dict[str, str]] = {
    "understand": "概念辨析",
    "apply": "知识应用",
    "integrate": "综合运用",
}
_LEVEL_ORDER: Final[tuple[str, ...]] = ("understand", "apply", "integrate")
_LEVEL_TASK: Final[dict[str, str]] = {
    "understand": "辨析它成立的条件、边界或一种常见误解，不考定义背诵",
    "apply": "给出一个具体情境或数据，要求判断、推算或选择下一步，不点名要用哪个知识点",
    "integrate": "把列出的两个知识点放进同一个情境，必须都用上才能选对",
}
_LEVEL_WEIGHT: Final[dict[str, int]] = {"understand": 3, "apply": 5, "integrate": 7}

#: 同一知识点再次出现时换的角度。
_ANGLES: Final[tuple[str, ...]] = (
    "正面使用：条件齐全时怎么用",
    "换一个生活或工程场景",
    "故意缺一个条件或放错前提，判断还能不能用",
    "给出一段有错的推理，找出错在哪一步",
    "比较两种做法，选出更合适的",
    "改变其中一个量，判断结果怎么变",
    "已知结果，倒推需要什么条件",
    "给出图像或表格的文字描述，读出结论",
    "看起来能用其实不能用的反例",
    "把几步做法排出先后，或指出漏掉的一步",
    "估一个数量级，判断给出的结果合不合理",
    "向同学解释一个现象，选出说得通的那一种",
)

_DIFFICULTY: Final[dict[str, tuple[str, ...]]] = {
    # 诊断 4:4:2；专项 0:3:7；复习均匀。按题位循环取，题量多少都保持配比。
    "diagnostic": ("easy", "medium", "easy", "medium", "hard"),
    "specialized": ("hard", "medium", "hard", "hard", "medium", "hard", "hard"),
    "review": ("easy", "medium", "hard"),
}
_DIFFICULTY_LABEL: Final[dict[str, str]] = {"easy": "容易", "medium": "中等", "hard": "困难"}

# ---------------------------------------------------------------------------
# 重点知识点提取
# ---------------------------------------------------------------------------

_HEADING_RE: Final = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_BOLD_RE: Final = re.compile(r"\*\*([^*\n]{2,40})\*\*")
_DEFINE_RE: Final = re.compile(
    r"(?:^|[。；，,\s])([一-鿿A-Za-z][一-鿿A-Za-z0-9·\-]{1,14}?)"
    r"(?:是指|定义为|称为|指的是)"
)
_CALLED_RE: Final = re.compile(r"(?:称为|叫做|称作|记作)\s*\**([一-鿿]{2,12})\**")
_NUMBERING_RE: Final = re.compile(
    r"^(?:第\s*[\d一二三四五六七八九十百]+\s*[章节讲部分篇]+|[\d.]+[\s、.．)）]*|"
    r"[一二三四五六七八九十]+[、.．]|[（(][\d一二三四五六七八九十]+[)）]|[①-⑳])\s*"
)
_STATEMENT_RE: Final = re.compile(
    r"^(?:定义|定理|性质|命题|推论|引理|法则|公式|概念|例题?|注意?|重点|难点|考点)\s*[\d.\-]*\s*"
    r"[:：、.（(]?\s*"
)
#: 结构性小标题，不是知识点。
_GENERIC_RE: Final = re.compile(
    r"^(?:定义|定理|性质|证明|证|解|解法|解答|解析|分析|例题?|示例|注|注意|注释|说明|小结|总结|"
    r"本[章节讲].*|引言|前言|导言|导读|概述|概览|简介|思考题?|练习.*|习题.*|参考.*|目录|附录.*|"
    r"学习目标|目标|复习.*|要点.*|重点.*|难点.*|考点.*|易错.*|常见错误.*|常见误区.*|核心.{0,4}|"
    r"知识点.*|知识.{0,4}|关键.{0,3}|步骤.*|方法|思路|结论|答案.*|提示|背景|应用|应用举例|补充.*|"
    r"拓展.*|延伸.*|前置.*|后续.*|相关.*|图示|公式|速记.*|口诀.*|记忆.*|.*笔记|正文|条件|内容|特点|"
    r"总览.*|.*对比表|.*一览.*|.*清单|.*速查.*|.*引例.*|典型.{0,4}|使用.{0,4}|运算法则|元素|一句话.*|常考.*|必背.*|应用题|典型题.*|题型.*|"
    r".*(?:怎么|如何|为什么|为何|哪些|什么).*)$"
)
#: 加粗常用来强调「不存在」「两个」这类词；只有长得像术语的才算知识点。
_TERM_RE: Final = re.compile(
    r"(?:定理|定律|法则|公式|原理|准则|方程|函数|数列|极限|导数|积分|微分|级数|向量|矩阵|模型|"
    r"方法|效应|反应|结构|系统|算法|协议|分布|检验|估计|概率|方差|期望|机制|策略|余项|换元|展开|"
    r"[性率量式法则律点线面角域集值力能功热熵酸碱盐键体波场])$"
)
_KEYWORDS_RE: Final = re.compile(
    r"^(?:keywords|关键词|知识点|key_points)\s*[:：]\s*(.+)$", re.M | re.I
)
_FRONT_RE: Final = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.S)
_TAIL_RE: Final = re.compile(r"的(?:定义|概念|含义|意义|介绍|引入)$")


@dataclass(frozen=True, slots=True)
class Point:
    """One key point found in a note.

    Attributes:
        chapter: the note it comes from.
        name: the phrase shown to the learner.
        weight: higher = more central (headings and definitions over bold text).
    """

    chapter: str
    name: str
    weight: float


def _clean(raw: str, chapter: str) -> str:
    """Reduce a heading / bold span to the name of a knowledge point."""
    text = re.sub(r"[（(【\[〔][^（(【\[〔]*?[)）】\]〕]", "", raw)
    text = re.sub(r"[*_`#]|\[\[|\]\]", "", text).strip()
    for _ in range(2):
        text = _NUMBERING_RE.sub("", text).strip()
    stripped = _STATEMENT_RE.sub("", text).strip()
    text = (stripped or text).strip("：:。.，,、；;（）()【】[] ")
    text = _TAIL_RE.sub("", text)
    if not 2 <= len(text) <= 24 or _GENERIC_RE.match(text) or text == chapter.strip():
        return ""
    # 句子、问句、公式片段都不是「知识点的名字」。
    if re.search(r"[。；！？?!=<>\\$|]", text) or not re.search(r"[一-鿿]{2}|[A-Za-z]{3}", text):
        return ""
    if re.match(r"^(?:这|它|其|该|此|我们|你|如果|因为|所以|但是|当|若|既|也|不是|一个)", text):
        return ""
    return text


def is_generic_name(name: str) -> bool:
    """Whether a phrase is a structural label (练习 / 总结 / 目录 …), not a key point."""
    return bool(_GENERIC_RE.match(name))


def rank_points(bodies: Mapping[str, str]) -> list[Point]:
    """Extract and rank the key points of every note.

    纯词面。来源按可信度：笔记属性里的 ``keywords`` 5 分、二级标题 4 分、更深的标题与
    定义句主语 3 分、像术语的加粗 2 分；再按正文出现次数加分（封顶 2 分）。前几类已经
    够 3 个时不再用加粗凑数。同一篇里互相包含的名字只留一个，跨篇同名归先出现的那篇。

    Args:
        bodies: note title -> markdown (frontmatter included when there is one).

    Returns:
        list[Point]: in note order, best first inside each note, at most
        ``_PER_CHAPTER`` per note.
    """
    taken: set[str] = set()
    out: list[Point] = []
    for chapter, raw in bodies.items():
        found = _candidates(chapter, raw)
        solid = {name: w for name, w in found.items() if w >= 3}
        if len(solid) >= 3:
            found = solid
        order = {name: index for index, name in enumerate(found)}
        scored = [
            Point(chapter, name, weight + min(max(raw.count(name) - 1, 0), 4) * 0.5)
            for name, weight in found.items()
            if name not in taken
        ]
        scored.sort(key=lambda p: (-p.weight, order[p.name]))
        kept: list[Point] = []
        for point in scored:
            if len(kept) == _PER_CHAPTER:
                break
            mine = point.name.replace(" ", "")
            others = [k.name.replace(" ", "") for k in kept]
            if not any(mine in other or other in mine for other in others):
                kept.append(point)
        taken.update(p.name for p in kept)
        out.extend(kept)
    return out


def _candidates(chapter: str, raw: str) -> dict[str, float]:
    """Candidate names of one note with their source weight."""
    found: dict[str, float] = {}

    def add(text: str, weight: float) -> None:
        name = _clean(text, chapter)
        if name:
            found[name] = max(found.get(name, 0.0), weight)

    body = raw
    front = _FRONT_RE.match(raw)
    if front:
        body = raw[front.end() :]
        for line in _KEYWORDS_RE.findall(front.group(1)):
            for word in re.split(r"[,，、;；]", line.strip("[] ")):
                add(word.strip(" \"'"), 5.0)
    in_code = False
    for line in body[:40000].splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            depth = len(heading.group(1))
            if depth >= 2:
                add(heading.group(2), 4.0 if depth == 2 else 3.0)
            continue
        for match in (*_DEFINE_RE.finditer(line), *_CALLED_RE.finditer(line)):
            add(match.group(1), 3.0)
        for match in _BOLD_RE.finditer(line):
            if _TERM_RE.search(match.group(1).strip()):
                add(match.group(1), 2.0)
    return found


# ---------------------------------------------------------------------------
# 排题位
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Slot:
    """One question to be written.

    Attributes:
        number: 1-based position on the paper.
        chapter: the note it is written from.
        point: the knowledge point under test.
        level: ``understand`` / ``apply`` / ``integrate``.
        difficulty: ``easy`` / ``medium`` / ``hard``.
        angle: how to look at the point (differs when a point repeats).
        partner: second point for ``integrate`` slots.
        partner_chapter: where the partner comes from.
        score: marks on a 100-point paper (0 for a quick test).
    """

    number: int
    chapter: str
    point: str
    level: str
    difficulty: str
    angle: str = ""
    partner: str = ""
    partner_chapter: str = ""
    score: int = 0


@dataclass(slots=True)
class Plan:
    """The whole round before anything is generated."""

    slots: list[Slot]
    points: list[Point] = field(default_factory=list)
    found: int = 0

    @property
    def sections(self) -> list[dict[str, Any]]:
        """Counts per level, in paper order."""
        rows = []
        for level in _LEVEL_ORDER:
            own = [s for s in self.slots if s.level == level]
            if own:
                rows.append(
                    {
                        "level": level,
                        "label": LEVEL_LABELS[level],
                        "count": len(own),
                        "score": sum(s.score for s in own),
                    }
                )
        return rows


def _level_counts(total: int, pairs: int) -> dict[str, int]:
    """Split ``total`` into levels; at least 60% ask to use the knowledge.

    Args:
        total: number of questions.
        pairs: how many distinct points exist (an integrated question needs two).
    """
    understand = int(total * 0.3)
    integrate = round(total * 0.2) if total >= 6 and pairs >= 2 else 0
    return {
        "understand": understand,
        "apply": total - understand - integrate,
        "integrate": integrate,
    }


def _balanced(points: Sequence[Point], limit: int) -> list[Point]:
    """Take up to ``limit`` points round-robin across notes, best first."""
    by_chapter: dict[str, list[Point]] = {}
    for point in points:
        by_chapter.setdefault(point.chapter, []).append(point)
    picked: list[Point] = []
    depth = 0
    while len(picked) < limit and any(depth < len(v) for v in by_chapter.values()):
        for own in by_chapter.values():
            if depth < len(own) and len(picked) < limit:
                picked.append(own[depth])
        depth += 1
    return picked


def score_slots(slots: Sequence[Slot], total: int = 100) -> list[Slot]:
    """Distribute ``total`` marks by level weight (largest remainder)."""
    weights = [_LEVEL_WEIGHT[s.level] for s in slots]
    unit = total / sum(weights) if weights else 0
    marks = [int(w * unit) for w in weights]
    rest = total - sum(marks)
    order = sorted(range(len(slots)), key=lambda i: (-(weights[i] * unit - marks[i]), i))
    for index in order[:rest]:
        marks[index] += 1
    return [replace(slot, score=mark) for slot, mark in zip(slots, marks, strict=True)]


def build_plan(
    bodies: Mapping[str, str],
    *,
    session_type: str,
    count: int | None = None,
    focus: Sequence[str] = (),
) -> Plan:
    """Lay out every question of the round.

    Args:
        bodies: note title -> markdown body, in the learner's order.
        session_type: decides the difficulty mix.
        count: explicit size (single note). None means a paper, whose size
            follows from the number of key points.
        focus: weak concepts to put first (专项训练).

    Returns:
        Plan: deterministic for the same input, so the size announced in the UI is
        the size that gets generated.
    """
    ranked = rank_points(bodies)
    chapters = list(bodies)
    if count is None:
        chosen = _balanced(ranked, MAX_PAPER)
        total = max(MIN_PAPER, len(chosen))
    else:
        total = max(1, min(MAX_SINGLE, count))
        chosen = _balanced(ranked, MAX_SINGLE)
    targets = list(chosen)
    home = chapters[0] if chapters else ""
    weak = [f for f in dict.fromkeys(focus) if f]
    if weak and count is not None:
        # 薄弱概念最多占一半题位，另一半仍覆盖本章其余重点。
        head = [
            next((p for p in ranked if p.name == name), Point(home, name, 9.0))
            for name in weak[: max(1, total // 2)]
        ]
        names = {p.name for p in head}
        targets = [*head, *[p for p in chosen if p.name not in names]]
    if not targets:
        # 没有标题也没有加粗的笔记：按章名出题，靠角度区分题位。
        targets = [Point(c, c, 1.0) for c in chapters] or [Point("", "本章内容", 1.0)]

    levels = _level_counts(total, len({p.name for p in targets}))
    laid: list[Slot] = []
    mix = _DIFFICULTY.get(session_type, _DIFFICULTY["diagnostic"])
    # 最核心的重点给综合与应用题，边缘的放进概念辨析。
    sequence = [
        *["integrate"] * levels["integrate"],
        *["apply"] * levels["apply"],
        *["understand"] * levels["understand"],
    ]
    for index, level in enumerate(sequence):
        point = targets[index % len(targets)]
        partner = _partner(targets, point, index) if level == "integrate" else None
        laid.append(
            Slot(
                number=0,
                chapter=point.chapter,
                point=point.name,
                level=level,
                difficulty="",
                partner=partner.name if partner else "",
                partner_chapter=partner.chapter if partner else "",
            )
        )
    laid.sort(key=lambda s: _LEVEL_ORDER.index(s.level))
    slots = [
        replace(slot, number=i + 1, difficulty=_difficulty(slot.level, mix[i % len(mix)]))
        for i, slot in enumerate(laid)
    ]
    slots = _unique_angles(slots)
    if count is None:
        slots = score_slots(slots)
    return Plan(slots=slots, points=chosen, found=len(ranked))


def _difficulty(level: str, wanted: str) -> str:
    """An integrated question is never an easy one."""
    return "medium" if level == "integrate" and wanted == "easy" else wanted


def _partner(points: Sequence[Point], point: Point, index: int) -> Point | None:
    """The other half of an integrated question, from another note if possible."""
    others = [p for p in points if p.name != point.name]
    away = [p for p in others if p.chapter != point.chapter]
    pool = away or others
    return pool[index % len(pool)] if pool else None


def _unique_angles(slots: list[Slot]) -> list[Slot]:
    """Give repeated points different angles so no two slots ask the same thing."""
    used: dict[str, set[str]] = {}
    out: list[Slot] = []
    totals: dict[str, int] = {}
    for slot in slots:
        totals[slot.point] = totals.get(slot.point, 0) + 1
    for slot in slots:
        if totals[slot.point] == 1:
            out.append(replace(slot, angle=""))
            continue
        seen = used.setdefault(slot.point, set())
        angle = next((a for a in _ANGLES if a not in seen), _ANGLES[len(seen) % len(_ANGLES)])
        seen.add(angle)
        out.append(replace(slot, angle=angle))
    return out


# ---------------------------------------------------------------------------
# 提示词材料
# ---------------------------------------------------------------------------


def slot_block(slots: Sequence[Slot]) -> str:
    """The 【命题清单】 block: one line per question of this batch."""
    lines = []
    for index, slot in enumerate(slots, start=1):
        target = f"「{slot.point}」"
        if slot.partner:
            target += f" + 「{slot.partner}」"
            if slot.partner_chapter != slot.chapter:
                target += f"（《{slot.partner_chapter}》）"
        line = (
            f"{index}. 《{slot.chapter}》{target}｜{LEVEL_LABELS[slot.level]}"
            f"｜{_DIFFICULTY_LABEL[slot.difficulty]}｜{_LEVEL_TASK[slot.level]}"
        )
        if slot.angle:
            line += f"；角度：{slot.angle}"
        lines.append(line)
    return "【命题清单】\n" + "\n".join(lines)


def round_rules(size: int) -> str:
    """Code-appended rules that an edited prompt cannot remove.

    Args:
        size: how many questions this batch must contain.
    """
    return (
        "\n【本批命题纪律，优先于前文的题量要求】"
        f"本批恰好出 {size} 道题，questions 恰好 {size} 项，与【命题清单】逐条对应、顺序一致，"
        "concept_name 写清单里的知识点名。"
        "注重应用：除概念辨析外，题干必须给出具体情境、数据或一段推理，让人用知识点解决它，"
        "不得问「某某的定义是什么」「下列关于某某的说法正确的是」这类背诵题；"
        "需要计算时先自己算一遍，保证唯一正确项。"
        "不得重复：任何两题不得同题换数字、同情境换问法，也不得与【已出题目】相同或近似。"
        "讲解不要用 A/B/C/D 或「第几项」指代选项，直接说内容。"
    )


def excerpt_for(body: str, names: Sequence[str], max_tokens: int) -> str:
    """Cut the part of a note that talks about the given points.

    命题清单已经点名要考什么，所以不再对全章均匀采样，而是取每个知识点第一次出现
    的段落及其后文。找不到时全章均匀采样。

    Args:
        body: the note's markdown.
        names: points asked in this batch.
        max_tokens: budget of the excerpt.
    """
    body = _FRONT_RE.sub("", body, count=1)
    if estimate_tokens(body) <= max_tokens:
        return body
    blocks = [b for b in re.split(r"\n\s*\n", body) if b.strip()]
    wanted = [n for n in dict.fromkeys(names) if n]
    share = max(60, max_tokens // max(1, len(wanted)))
    keep: dict[int, str] = {}
    for name in wanted:
        hits = [i for i, b in enumerate(blocks) if name in b]
        if not hits:
            continue
        # 标题里出现的那一处最有料：后文就是它的讲解。
        start = next((i for i in hits if blocks[i].lstrip().startswith("#")), hits[0])
        left = share
        for index in range(start, len(blocks)):
            if index in keep:
                continue
            piece = _fit(blocks[index], left)
            if not piece:
                break
            keep[index] = piece
            left -= estimate_tokens(piece) + 1
            if left < 20:
                break
    if not keep:
        # 没有可定位的知识点：退回全章均匀采样，章末内容也要有机会被考到。
        return _clip(body, max_tokens)
    return _fit("\n…\n".join(keep[i] for i in sorted(keep)), max_tokens)


def _fit(text: str, max_tokens: int) -> str:
    """Longest prefix inside the budget."""
    if max_tokens <= 0:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if estimate_tokens(text[:mid]) <= max_tokens:
            low = mid
        else:
            high = mid - 1
    return text[:low]


# ---------------------------------------------------------------------------
# 查重
# ---------------------------------------------------------------------------

_FILLER_RE: Final = re.compile(
    r"下列|以下|下面|关于|说法|叙述|正确的?是|错误的?是|不正确的?是|哪一?项|哪一?个|哪种|"
    r"请问|根据|资料|选择|应该|可以|某|一个|的|是|在|了|和|与"
)


def _normal(text: str) -> str:
    """Drop digits, punctuation and filler so that 「换数字」 stays a duplicate."""
    text = re.sub(r"\\[A-Za-z]+", "", text.lower())
    text = re.sub(r"[\d\W_]+", "", text)
    return _FILLER_RE.sub("", text)


def _grams(text: str) -> set[str]:
    return {text[i : i + 2] for i in range(len(text) - 1)} or ({text} if text else set())


def _similar(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


class DuplicateGuard:
    """Rejects questions too close to ones already accepted.

    两个口径任一命中即重复：题干去掉数字与套话后高度相似；或四个选项基本一样且
    题干也相近。历史题（用户最近做过的）用同一口径，但调用方可以选择放行。
    """

    def __init__(self, history: Sequence[str] = ()) -> None:
        """Start from the learner's recent stems.

        Args:
            history: stems answered before, most recent first.
        """
        self._history = [_grams(_normal(s)) for s in history if s]
        self._stems: list[tuple[set[str], set[str]]] = []

    def clashes(self, question: QuizQuestion) -> str:
        """``"round"`` / ``"history"`` when it repeats something, else ``""``."""
        stem = _grams(_normal(question.stem))
        options = _grams(_normal("".join(sorted(question.options))))
        for seen_stem, seen_options in self._stems:
            likeness = _similar(stem, seen_stem)
            if likeness >= 0.72:
                return "round"
            if likeness >= 0.4 and _similar(options, seen_options) >= 0.7:
                return "round"
        if any(_similar(stem, old) >= 0.8 for old in self._history):
            return "history"
        return ""

    def add(self, question: QuizQuestion) -> None:
        """Remember an accepted question."""
        self._stems.append(
            (_grams(_normal(question.stem)), _grams(_normal("".join(sorted(question.options)))))
        )


#: 讲解或选项里用位置指代选项时不能打乱顺序。
_POSITIONAL_RE: Final = re.compile(
    r"选项\s*[A-Da-d一二三四1-4]|[A-D]\s*[项选]|第[一二三四1-4]\s*[个项]|(?<![A-Za-z])[A-D]\s*(?:正确|错误|对|错)"
    r"|以上|上述|前两|后两"
)


def shuffle_options(question: QuizQuestion) -> QuizQuestion:
    """Re-seat the correct option by a stable hash of the stem.

    模型偏爱把正确项放在固定位置。换座由代码做，分布就不依赖它自觉；讲解里用
    「选项 A」这类位置指代时原样返回，避免讲解对不上。
    """
    if _POSITIONAL_RE.search(question.explain + "".join(question.options)):
        return question
    digest = hashlib.sha256(question.stem.encode("utf-8")).digest()
    target = digest[0] % 4
    options = list(question.options)
    right = options.pop(question.correct_index)
    options.insert(target, right)
    return replace(
        question,
        options=(options[0], options[1], options[2], options[3]),
        correct_index=target,
    )
