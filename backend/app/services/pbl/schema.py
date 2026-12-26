"""Shape and quality checks for one Micro PBL content pack.

后台的「导入 / 编辑 / 发布」与代码内置的起步包都走 :func:`validate_micro`，
所以「导得进去」与「发得出来」永远是同一套标准。返回的是**带路径的中文问题
清单**而不是第一个异常：内容是人写的，一次看全部问题才改得动。

错误（error）挡导入；警告（warning）只提醒，不拦。发布另有更严的门禁
（:func:`publish_blockers`）：草稿可以不完整，学生看见的不可以。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Final

__all__ = [
    "BANNED_WORDS",
    "DIFFICULTIES",
    "DIMENSIONS",
    "ENGINEERING_SUBJECTS",
    "LANGS",
    "SOURCE_KINDS",
    "STEP_KINDS",
    "SUBJECTS",
    "MicroDraft",
    "Report",
    "content_fingerprint",
    "domain_of",
    "parse_number",
    "publish_blockers",
    "split_products",
    "validate_micro",
    "validate_path",
    "validate_source",
]

#: 五个能力维度（规划 §2.1）。键进库，值给人看。
DIMENSIONS: Final[dict[str, str]] = {
    "understand": "问题理解",
    "model": "模型构建",
    "compute": "数据与算法",
    "verify": "检验与灵敏度",
    "express": "结果表达",
}
DIFFICULTIES: Final[dict[str, str]] = {"intro": "入门", "standard": "标准", "challenge": "挑战"}
LANGS: Final[dict[str, str]] = {"zh": "中文", "en": "English", "bilingual": "中英双语"}

#: 建议学科。不是白名单——L2/L3 素材层会带来工科学科，加一个不该改代码。
SUBJECTS: Final[tuple[str, ...]] = (
    "高等数学",
    "线性代数",
    "概率统计",
    "运筹优化",
    "数值计算",
    "机器人工程",
)

#: 工程类学科（v3.9.0）：教练换成工程语境的提示词。以后加电子设计、结构设计等，只改这里。
ENGINEERING_SUBJECTS: Final[frozenset[str]] = frozenset(
    {"机器人工程", "电子设计", "机械设计", "结构设计", "自动控制"}
)


def domain_of(subject: str) -> str:
    """``engineering`` for an engineering subject, else ``math``."""
    return "engineering" if subject.strip() in ENGINEERING_SUBJECTS else "math"


STEP_KINDS: Final[dict[str, str]] = {
    "choice": "选择",
    "numeric": "数值",
    "formula": "公式",
    "table": "表格",
    "plot": "图上标点",
    "text": "一句话",
    "sim": "互动实验",
    # v4.0.0
    "explain": "分镜讲解",
    "calc_verify": "先算再验",
    "diagnose": "故障诊断",
    "predict": "先猜再验",
    "formula_sim": "写公式驱动模型",
    "fit": "拟合实测数据",
}

SOURCE_KINDS: Final[dict[str, str]] = {
    "contest": "竞赛真题（只取题目事实）",
    "dataset": "开放数据集",
    "textbook": "开放教材",
    "paper": "论文元数据",
    "repo": "开源代码仓库",
    "original": "平台原创",
    "manual": "人工录入",
}

#: 定位红线（规划 §0.1）：这些词不许出现在任何给学生看的文字里。
BANNED_WORDS: Final[tuple[str, ...]] = (
    "冲刺",
    "押题",
    "获奖率",
    "拿奖",
    "夺奖",
    "赛前特训",
    "备赛",
    "保奖",
)

_CODE_RE: Final = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")
_ID_RE: Final = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_BIG_PREFIX: Final[dict[str, float]] = {"k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}
_SMALL_PREFIX: Final[dict[str, float]] = {
    "m": 1e-3,
    "u": 1e-6,
    "μ": 1e-6,
    "µ": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
}
_FULLWIDTH: Final = str.maketrans("０１２３４５６７８９．－＋％／，（）", "0123456789.-+%/,()")

#: 公式里允许连写的函数名；其余连在一起的字母一律按相乘读。
_FUNCTION_NAMES: Final[frozenset[str]] = frozenset(
    "sin cos tan arcsin arccos arctan sinh cosh tanh ln log exp pi".split()
)

MAX_MINUTES: Final[int] = 30
MAX_KNOWLEDGE: Final[int] = 2
#: 一页内读完的情境。超过就不是「入戏」而是「审题」了。
SCENARIO_SOFT_LIMIT: Final[int] = 700
_LEVELS: Final[int] = 4


@dataclass
class Report:
    """Collected problems for one pack.

    Attributes:
        errors: blocking problems, each ``路径：说明``.
        warnings: non-blocking advice.
    """

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Whether nothing blocks the import."""
        return not self.errors

    def err(self, path: str, msg: str) -> None:
        """Record a blocking problem."""
        self.errors.append(f"{path}：{msg}" if path else msg)

    def warn(self, path: str, msg: str) -> None:
        """Record a non-blocking remark."""
        self.warnings.append(f"{path}：{msg}" if path else msg)


@dataclass
class MicroDraft:
    """One normalised content pack, ready to be written to ``pbl_micros``.

    Attributes mirror the table columns; ``knowledge`` goes to the side table and
    ``source_code`` is resolved to ``source_id`` by the caller.
    """

    code: str
    title: str
    hook: str
    question: str
    scenario_md: str
    subject: str
    dimension: str
    difficulty: str
    lang: str
    minutes: int
    tags: list[str]
    source_code: str
    source_ref: str
    knowledge: list[dict[str, str]]
    content: dict[str, Any]
    demo_md: str


def _strip_unit(text: str, unit: str) -> tuple[str, bool]:
    """Drop the field's own unit from the end of ``text`` (v3.9.0).

    百分号不在此列：``25%`` 一直读作 0.25，带 ``%`` 单位的旧内容依赖这一点。
    """
    unit = unit.strip().replace(" ", "")
    if not unit or unit == "%":
        return text, False
    aliases = {unit}
    if unit in ("°", "度"):
        aliases |= {"°", "度"}
    for alias in sorted(aliases, key=len, reverse=True):
        if text.endswith(alias) and len(text) > len(alias):
            return text[: -len(alias)], True
    return text, False


def parse_number(value: Any, unit: str = "") -> float | None:
    """Read a number the way a student types it.

    接受 ``0.25`` / ``25%`` / ``1/4`` / ``3,000`` / ``1.2e3`` / ``1.2×10^3``，全角
    数字与负号也认。读不懂返回 ``None``——「没看懂你写的」和「你写错了」是两句
    不同的话，调用方必须区分。

    v3.9.0：给了 ``unit`` 时，学生顺手写上的单位（``30°``、``0.6MPa``）会被去掉；
    ``k`` / ``M`` / ``G`` 后缀总是认（``4.7k``）；``m`` / ``μ`` / ``n`` / ``p`` 只在
    写了单位之后才当作前缀（``100nF``），免得把「米」读成「毫」。

    Args:
        value: raw input (str / int / float).
        unit: the field's declared unit, if any.

    Returns:
        float | None: the parsed value, or None when unreadable.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        number = float(value)
        return number if number == number and abs(number) < 1e15 else None
    text = str(value).strip()
    if not text or len(text) > 40:
        return None
    text = text.translate(_FULLWIDTH)
    text = text.replace("−", "-").replace("–", "-").replace(" ", "").replace(",", "")
    text, had_unit = _strip_unit(text, unit)
    prefix = 1.0
    if len(text) > 1 and text[-2] in "0123456789.":
        if text[-1] in _BIG_PREFIX:
            text, prefix = text[:-1], _BIG_PREFIX[text[-1]]
        elif had_unit and text[-1] in _SMALL_PREFIX:
            text, prefix = text[:-1], _SMALL_PREFIX[text[-1]]
    text = re.sub(r"[×x*]10\^?\(?([+-]?\d{1,3})\)?$", r"e\1", text)
    scale = 1.0
    if text.endswith("%"):
        text, scale = text[:-1], 0.01
    plain = r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d{1,3})?"
    fraction = re.fullmatch(rf"({plain})/({plain})", text)
    try:
        if fraction:
            bottom = float(fraction.group(2))
            if bottom == 0:
                return None
            result = float(fraction.group(1)) / bottom * scale
        elif re.fullmatch(plain, text):
            result = float(text) * scale
        else:
            return None
    except (ValueError, OverflowError):
        return None
    result *= prefix
    return result if result == result and abs(result) < 1e15 else None


def split_products(latex: str) -> str:
    r"""Read adjacent letters as a product: ``e^{-kt}`` becomes ``e^{-k t}``.

    全站公式白名单要求变量是单个字母，把 ``kt`` 当成一个陌生名字拒绝。可学生写
    「k 乘 t」就是连着写的，判他「看不懂」是平台的错。带反斜杠的命令（``\\theta``）
    与函数名原样保留。

    Args:
        latex: raw LaTeX from a student or an author.

    Returns:
        str: the same expression with implicit products spelled out.
    """

    def spread(match: re.Match[str]) -> str:
        word = match.group(0)
        return word if word.lower() in _FUNCTION_NAMES else " ".join(word)

    return re.sub(r"(?<![\\A-Za-z])[A-Za-z]{2,}", spread, latex)


def content_fingerprint(draft: MicroDraft) -> str:
    """SHA-256 over everything a student can be affected by."""
    body = json.dumps(
        [
            draft.title,
            draft.hook,
            draft.question,
            draft.scenario_md,
            draft.knowledge,
            draft.content,
            draft.demo_md,
            draft.source_code,
            draft.source_ref,
        ],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _text(
    raw: dict[str, Any], key: str, report: Report, path: str, *, limit: int, required: bool = False
) -> str:
    """Fetch a string field, trimming and bounding it."""
    value = raw.get(key)
    if value is None or value == "":
        if required:
            report.err(f"{path}{key}", "必填")
        return ""
    if not isinstance(value, str):
        report.err(f"{path}{key}", "应为文字")
        return ""
    value = value.strip()
    if required and not value:
        report.err(f"{path}{key}", "必填")
    if len(value) > limit:
        report.err(f"{path}{key}", f"过长（{len(value)} 字，上限 {limit}）")
    return value


def _number(raw: dict[str, Any], key: str, report: Report, path: str) -> float | None:
    """Fetch a required finite number."""
    parsed = parse_number(raw.get(key))
    if parsed is None:
        report.err(f"{path}{key}", "应为数字")
    return parsed


def _tolerance(
    raw: dict[str, Any], report: Report, path: str, answer: float | None
) -> dict[str, Any]:
    """Normalise ``tol`` / ``tol_type`` with a forgiving default.

    没写容差时给 1% 相对误差（小整数答案给绝对 1e-6）：学生按两位小数四舍五入是
    正常操作，判错他就是平台的错。
    """
    tol_type = raw.get("tol_type") or ("rel" if raw.get("tol") is None else "abs")
    if tol_type not in ("abs", "rel"):
        report.err(f"{path}tol_type", "只能是 abs（绝对误差）或 rel（相对误差）")
        tol_type = "abs"
    if raw.get("tol") is None:
        if answer is not None and answer.is_integer() and abs(answer) < 1000:
            return {"tol": 1e-6, "tol_type": "abs"}
        return {"tol": 0.01, "tol_type": "rel"}
    tol = parse_number(raw.get("tol"))
    if tol is None or tol < 0:
        report.err(f"{path}tol", "应为不小于 0 的数字")
        tol = 0.0
    if tol_type == "rel" and tol > 0.5:
        report.warn(f"{path}tol", "相对误差超过 50%，几乎任何答案都会判对")
    return {"tol": tol, "tol_type": tol_type}


def _list(raw: dict[str, Any], key: str, report: Report, path: str) -> list[Any]:
    """Fetch a list field, reporting anything else."""
    value = raw.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        report.err(f"{path}{key}", "应为列表")
        return []
    return value


def _objects(
    raw: dict[str, Any], key: str, report: Report, path: str
) -> list[tuple[str, dict[str, Any]]]:
    """Fetch a list of objects as ``(path prefix, object)`` pairs."""
    out: list[tuple[str, dict[str, Any]]] = []
    for index, item in enumerate(_list(raw, key, report, path), start=1):
        here = f"{path}{key}[{index}]"
        if isinstance(item, dict):
            out.append((f"{here}.", item))
        else:
            report.err(here, "应为对象")
    return out


def _traps(raw: dict[str, Any], report: Report, path: str, key: str) -> list[dict[str, Any]]:
    """Known wrong answers with a pointed question each (典型误区)."""
    out: list[dict[str, Any]] = []
    for here, item in _objects(raw, "traps", report, path):
        ask = _text(item, "ask", report, here, limit=300, required=True)
        value: Any = (
            _number(item, key, report, here)
            if key == "value"
            else _text(item, key, report, here, limit=400, required=True)
        )
        out.append({key: value, "ask": ask})
    return out[:3]


def _step_choice(raw: dict[str, Any], report: Report, path: str) -> dict[str, Any]:
    options = [
        {
            "id": str(item.get("id") or f"o{index}"),
            "text": _text(item, "text", report, here, limit=400, required=True),
            "correct": item.get("correct") is True,
            "feedback": _text(item, "feedback", report, here, limit=300),
        }
        for index, (here, item) in enumerate(_objects(raw, "options", report, path), start=1)
    ]
    multi = raw.get("multi") is True
    right = sum(1 for o in options if o["correct"])
    if not 2 <= len(options) <= 6:
        report.err(f"{path}options", "选项应为 2~6 个")
    if right == 0:
        report.err(f"{path}options", "至少一个选项标 correct: true")
    if right > 1 and not multi:
        report.err(f"{path}options", "有多个正确项时要写 multi: true")
    if len({o["id"] for o in options}) != len(options):
        report.err(f"{path}options", "选项 id 重复")
    if any(not o["correct"] and not o["feedback"] for o in options):
        report.warn(f"{path}options", "有错误选项没写 feedback，学生选错时只会看到通用追问")
    return {"options": options, "multi": multi}


def _step_numeric(raw: dict[str, Any], report: Report, path: str) -> dict[str, Any]:
    # 单空的简写：直接把 answer / unit / tol 写在步骤上。
    shorthand = "fields" not in raw and "answer" in raw
    pairs = [(path, {**raw, "id": "f1"})] if shorthand else _objects(raw, "fields", report, path)
    if not pairs:
        report.err(f"{path}fields", "至少一个数值空")
    fields: list[dict[str, Any]] = []
    for index, (here, item) in enumerate(pairs, start=1):
        answer = _number(item, "answer", report, here)
        allowed = _tolerance(item, report, here, answer)
        traps = _traps(item, report, here, "value")
        for trap in traps:
            if answer is None or trap["value"] is None:
                continue
            slack = allowed["tol"] * (abs(answer) if allowed["tol_type"] == "rel" else 1.0)
            if abs(trap["value"] - answer) <= slack:
                report.err(
                    f"{here}traps",
                    f"误区值 {trap['value']:g} 落在正确答案的容差里，学生会被直接判对；"
                    "请收紧 tol 或换一个误区值",
                )
        fields.append(
            {
                "id": str(item.get("id") or f"f{index}"),
                "label": _text(item, "label", report, here, limit=80),
                "unit": _text(item, "unit", report, here, limit=20),
                "answer": answer,
                **allowed,
                "traps": traps,
            }
        )
    if len(fields) > 6:
        report.err(f"{path}fields", "一步最多 6 个空，再多请改用 table")
    if len({f["id"] for f in fields}) != len(fields):
        report.err(f"{path}fields", "空的 id 重复")
    return {"fields": fields}


def _step_formula(raw: dict[str, Any], report: Report, path: str) -> dict[str, Any]:
    from app.services.solve.latex_whitelist import WhitelistError, latex_to_sympy

    answer = _text(raw, "answer", report, path, limit=400, required=True)
    accept = [str(v).strip() for v in _list(raw, "accept", report, path) if str(v).strip()][:5]
    for name, latex in [("answer", answer), *[("accept", v) for v in accept]]:
        if not latex:
            continue
        try:
            latex_to_sympy(split_products(latex))
        except (WhitelistError, RecursionError, ValueError):
            report.err(
                f"{path}{name}",
                f"「{latex}」超出可自动判定的公式范围，"
                "请换成等价的代数写法，或改用 choice / text 题型",
            )
    symbols: list[dict[str, str]] = []
    for index, item in enumerate(_list(raw, "symbols", report, path), start=1):
        entry = {"latex": item} if isinstance(item, str) else item
        here = f"{path}symbols[{index}]."
        if not isinstance(entry, dict):
            report.err(here.rstrip("."), "应为对象")
            continue
        symbols.append(
            {
                "latex": _text(entry, "latex", report, here, limit=80, required=True),
                "label": _text(entry, "label", report, here, limit=60),
            }
        )
    if not symbols:
        report.warn(f"{path}symbols", "没给可用符号，学生端的公式积木只有通用模板")
    return {
        "prefix": _text(raw, "prefix", report, path, limit=80),
        "answer": answer,
        "accept": accept,
        "symbols": symbols[:12],
        "traps": _traps(raw, report, path, "latex"),
    }


def _step_table(raw: dict[str, Any], report: Report, path: str) -> dict[str, Any]:
    columns = [str(c).strip()[:40] for c in _list(raw, "columns", report, path)]
    rows: list[dict[str, Any]] = []
    blanks = 0
    for here, row in _objects(raw, "rows", report, path):
        cells: list[dict[str, Any]] = []
        for c_index, cell in enumerate(_list(row, "cells", report, here), start=1):
            spot = f"{here}cells[{c_index}]."
            if isinstance(cell, dict) and "answer" in cell:
                answer = _number(cell, "answer", report, spot)
                cells.append({"answer": answer, **_tolerance(cell, report, spot, answer)})
                blanks += 1
            elif isinstance(cell, dict):
                cells.append({"given": str(cell.get("given", ""))[:60]})
            else:
                cells.append({"given": str(cell)[:60]})
        if columns and len(cells) != len(columns):
            report.err(here.rstrip("."), f"有 {len(cells)} 格，但表头有 {len(columns)} 列")
        rows.append({"label": _text(row, "label", report, here, limit=60), "cells": cells})
    if not rows or not columns:
        report.err(f"{path}rows", "表格至少要有一行和一列表头")
    if blanks == 0:
        report.err(f"{path}rows", '没有任何待填的格子（待填格写成 {"answer": 数字}）')
    if blanks > 12:
        report.err(f"{path}rows", f"待填 {blanks} 格，超过一步 12 格的上限，请拆成两步")
    if len(rows) > 10 or len(columns) > 8:
        report.err(f"{path}rows", "表格最大 10 行 x 8 列（手机上要看得下）")
    return {
        "corner": _text(raw, "corner", report, path, limit=40),
        "columns": columns,
        "rows": rows,
    }


def _axis(raw: dict[str, Any], key: str, report: Report, path: str) -> dict[str, Any]:
    axis = raw.get(key)
    if not isinstance(axis, dict):
        report.err(f"{path}{key}", "应为对象（min / max / label）")
        return {"min": 0.0, "max": 1.0, "label": "", "step": 0.1}
    here = f"{path}{key}."
    low, high = _number(axis, "min", report, here), _number(axis, "max", report, here)
    low, high = (0.0 if low is None else low), (1.0 if high is None else high)
    if high <= low:
        report.err(f"{path}{key}", "max 必须大于 min")
        high = low + 1
    step = parse_number(axis.get("step")) or (high - low) / 100
    if step <= 0 or (high - low) / step > 2000:
        report.err(f"{here}step", "步长不合理")
        step = (high - low) / 100
    return {
        "min": low,
        "max": high,
        "step": step,
        "label": _text(axis, "label", report, here, limit=40),
    }


def _pair(value: Any, report: Report, path: str) -> list[float]:
    if isinstance(value, list) and len(value) == 2:
        first, second = parse_number(value[0]), parse_number(value[1])
        if first is not None and second is not None:
            return [first, second]
    report.err(path, "应为 [x, y] 两个数字")
    return [0.0, 0.0]


def _handle(
    item: dict[str, Any],
    report: Report,
    here: str,
    axes: tuple[dict[str, Any], dict[str, Any]],
    index: int,
) -> dict[str, Any]:
    """One draggable point: answer reachable, start not already right."""
    x_axis, y_axis = axes
    lock = item.get("lock") or ""
    if lock not in ("", "x", "y"):
        report.err(f"{here}lock", "只能是 x 或 y（锁住哪个坐标不让动）")
        lock = ""
    answer = _pair(item.get("answer"), report, f"{here}answer")
    tol = _pair(item.get("tol"), report, f"{here}tol")
    start = _pair(item.get("start"), report, f"{here}start")
    if min(tol) < 0 or (lock != "x" and tol[0] == 0) or (lock != "y" and tol[1] == 0):
        report.err(f"{here}tol", "可拖动的方向必须给大于 0 的容差——手指没有那么准")
    inside = (
        x_axis["min"] <= answer[0] <= x_axis["max"] and y_axis["min"] <= answer[1] <= y_axis["max"]
    )
    if not inside:
        report.err(f"{here}answer", "答案点落在坐标范围外，学生永远拖不到")
    # 锁住的坐标以 start 为准，答案必须写成同一个值，否则等于出错题。
    for axis, name in enumerate(("x", "y")):
        if lock == name and abs(start[axis] - answer[axis]) > 1e-9:
            report.err(f"{here}answer", f"{name} 坐标已锁定，answer 与 start 的 {name} 必须相同")
    hit_x = lock == "x" or abs(start[0] - answer[0]) <= tol[0]
    hit_y = lock == "y" or abs(start[1] - answer[1]) <= tol[1]
    if hit_x and hit_y:
        report.err(f"{here}start", "起点已经落在正确区域里，不动也会判对")
    return {
        "id": str(item.get("id") or f"h{index}"),
        "label": _text(item, "label", report, here, limit=40, required=True),
        "start": start,
        "answer": answer,
        "tol": tol,
        "lock": lock,
        "ask": _text(item, "ask", report, here, limit=300),
    }


def _step_plot(raw: dict[str, Any], report: Report, path: str) -> dict[str, Any]:
    x_axis, y_axis = _axis(raw, "x", report, path), _axis(raw, "y", report, path)
    series: list[dict[str, Any]] = []
    for here, item in _objects(raw, "series", report, path):
        points = [
            _pair(p, report, f"{here}points[{i}]")
            for i, p in enumerate(_list(item, "points", report, here), start=1)
        ]
        if len(points) > 200:
            report.err(f"{here}points", "单条曲线最多 200 个点")
        series.append(
            {
                "label": _text(item, "label", report, here, limit=40),
                "style": "dots" if item.get("style") == "dots" else "line",
                "points": points[:200],
            }
        )
    handles = [
        _handle(item, report, here, (x_axis, y_axis), index)
        for index, (here, item) in enumerate(_objects(raw, "handles", report, path), start=1)
    ]
    if not 1 <= len(handles) <= 6:
        report.err(f"{path}handles", "可拖动的点应为 1~6 个")
    if len({h["id"] for h in handles}) != len(handles):
        report.err(f"{path}handles", "点的 id 重复")
    return {
        "x": x_axis,
        "y": y_axis,
        "series": series[:6],
        "handles": handles,
        "connect": raw.get("connect") is True,
    }


def _keywords(raw: dict[str, Any], report: Report, path: str) -> list[list[str]]:
    """Synonym groups: each group must be touched at least once."""
    groups: list[list[str]] = []
    for item in _list(raw, "keywords", report, path):
        group = [item] if isinstance(item, str) else item if isinstance(item, list) else []
        cleaned = [str(w).strip() for w in group if str(w).strip()]
        if cleaned:
            groups.append(cleaned[:12])
    if not groups:
        report.warn(
            f"{path}keywords",
            "没写关键词组：AI 不在线时只能按字数判断，建议每个要点给一组同义词",
        )
    return groups[:6]


def _step_text(raw: dict[str, Any], report: Report, path: str) -> dict[str, Any]:
    return {
        "keywords": _keywords(raw, report, path),
        "sample": _text(raw, "sample", report, path, limit=500),
        "placeholder": _text(raw, "placeholder", report, path, limit=120),
    }


#: 互动实验的规模上限：一步最多调 6 个量、核对 5 个目标、要求试 10 次。
_SIM_MAX_PARAMS: Final[int] = 6
_SIM_MAX_GOALS: Final[int] = 5
_SIM_MAX_TRIALS: Final[int] = 10


def _sim_number(value: Any, report: Report, path: str, low: float, high: float) -> float | None:
    """A finite number inside the model's hard bounds."""
    number = parse_number(value)
    if number is None:
        report.err(path, "应为数字")
        return None
    if not low - 1e-9 <= number <= high + 1e-9:
        report.err(path, f"{number:g} 超出模型允许的范围 [{low:g}, {high:g}]")
        return None
    return number


def _sim_fixed(raw: dict[str, Any], model: Any, report: Report, path: str) -> dict[str, float]:
    fixed_raw = raw.get("fixed") or {}
    if not isinstance(fixed_raw, dict):
        report.err(f"{path}fixed", "应为对象（输入名 → 数值）")
        return {}
    fixed: dict[str, float] = {}
    for key, value in fixed_raw.items():
        spec = model.input(str(key))
        if spec is None:
            report.err(f"{path}fixed.{key}", f"模型「{model.id}」没有这个输入")
            continue
        number = _sim_number(value, report, f"{path}fixed.{key}", spec.low, spec.high)
        if number is not None:
            fixed[spec.id] = number
    return fixed


def _sim_params(
    raw: dict[str, Any], model: Any, report: Report, path: str, fixed: dict[str, float]
) -> list[dict[str, Any]]:
    params: list[dict[str, Any]] = []
    for here, item in _objects(raw, "params", report, path):
        spec = model.input(str(item.get("id") or ""))
        if spec is None:
            report.err(f"{here}id", f"模型「{model.id}」没有输入「{item.get('id')}」")
            continue
        if spec.id in fixed:
            report.err(f"{here}id", f"「{spec.id}」已写在 fixed 里，不能同时让学生调")
        low = _sim_number(item.get("min", spec.low), report, f"{here}min", spec.low, spec.high)
        high = _sim_number(item.get("max", spec.high), report, f"{here}max", spec.low, spec.high)
        if low is None or high is None:
            continue
        if high <= low:
            report.err(f"{here}max", "max 必须大于 min")
            continue
        step = parse_number(item.get("step")) or (high - low) / 100
        if step <= 0 or (high - low) / step > 10_000:
            report.err(f"{here}step", "步长不合理（应为正数，且一条滑块不超过 10000 格）")
            step = (high - low) / 100
        start = _sim_number(item.get("start", spec.default), report, f"{here}start", low, high)
        params.append(
            {
                "id": spec.id,
                "label": _text(item, "label", report, here, limit=40) or spec.label,
                "unit": _text(item, "unit", report, here, limit=12) or spec.unit,
                "min": low,
                "max": high,
                "step": step,
                "start": spec.default if start is None else start,
            }
        )
    if not 1 <= len(params) <= _SIM_MAX_PARAMS:
        report.err(f"{path}params", f"学生可调的量应为 1~{_SIM_MAX_PARAMS} 个")
    if len({p["id"] for p in params}) != len(params):
        report.err(f"{path}params", "可调的量重复")
    return params


def _sim_goals(raw: dict[str, Any], model: Any, report: Report, path: str) -> list[dict[str, Any]]:
    from app.services.pbl.sim import GOAL_OPS

    goals: list[dict[str, Any]] = []
    for index, (here, item) in enumerate(_objects(raw, "goals", report, path), start=1):
        metric = model.metric(str(item.get("metric") or ""))
        if metric is None:
            names = " / ".join(m.id for m in model.metrics)
            report.err(f"{here}metric", f"应为模型「{model.id}」的指标之一：{names}")
            continue
        op = item.get("op")
        if op not in GOAL_OPS:
            report.err(f"{here}op", f"应为 {' / '.join(GOAL_OPS)}")
            continue
        value = _number(item, "value", report, here)
        if value is None:
            continue
        unit = metric.unit
        default_label = f"{metric.label}{GOAL_OPS[op]} {value:g}{unit}"
        goals.append(
            {
                "id": str(item.get("id") or f"g{index}"),
                "metric": metric.id,
                "op": op,
                "value": value,
                "label": _text(item, "label", report, here, limit=60) or default_label,
                "ask": _text(item, "ask", report, here, limit=300),
            }
        )
    if not 1 <= len(goals) <= _SIM_MAX_GOALS:
        report.err(f"{path}goals", f"达标条件应为 1~{_SIM_MAX_GOALS} 条")
    if len({g["id"] for g in goals}) != len(goals):
        report.err(f"{path}goals", "达标条件的 id 重复")
    return goals


def _step_sim(raw: dict[str, Any], report: Report, path: str) -> dict[str, Any]:
    """An interactive experiment: the learner tunes a model until the goals are met.

    内容自检（v3.9.0）：``reference`` 必须真的达标，起始参数必须**不**达标——前者防止
    出了一道做不出来的题，后者防止学生什么都不动就通过。两件事都由服务器上的同一个
    模型判，和学生作答时一模一样。
    """
    from app.services.pbl import kinds_v4
    from app.services.pbl.sim import evaluate

    model, base = kinds_v4.model_base(raw, report, path)
    if model is None:
        empty: dict[str, Any] = {"fixed": {}, "params": [], "goals": [], "reference": {}}
        return {**base, **empty, "min_trials": 1}
    fixed = base["fixed"]
    params = _sim_params(raw, model, report, path, fixed)
    goals = _sim_goals(raw, model, report, path)
    trials = raw.get("min_trials", 1)
    whole = isinstance(trials, int) and not isinstance(trials, bool)
    if not whole or not 1 <= trials <= _SIM_MAX_TRIALS:
        report.err(f"{path}min_trials", f"应为 1~{_SIM_MAX_TRIALS} 的整数")
        trials = 1
    reference_raw = raw.get("reference")
    reference: dict[str, float] = {}
    if not isinstance(reference_raw, dict):
        report.err(f"{path}reference", "必填：一组能达标的参数，用来自检题目做得出来")
    else:
        for param in params:
            value = _sim_number(
                reference_raw.get(param["id"]),
                report,
                f"{path}reference.{param['id']}",
                param["min"],
                param["max"],
            )
            if value is not None:
                reference[param["id"]] = value
    step = {
        **base,
        "params": params,
        "goals": goals,
        "reference": reference,
        "min_trials": trials,
    }
    layers = kinds_v4.parse_layers(raw.get("layers"), base["model"], report, f"{path}layers")
    if layers:
        step["layers"] = layers
    intent = kinds_v4.parse_intent(raw.get("intent"), report, f"{path}intent.")
    if intent is not None:
        step["intent"] = intent
    if goals and params and len(reference) == len(params) and not report.errors:
        _metrics, missed = evaluate(step, reference)
        if missed:
            labels = "、".join(g["label"] for g in goals if g["id"] in missed)
            report.err(f"{path}reference", f"这组参数没有达到：{labels}。题目会做不出来")
        _start_metrics, start_missed = evaluate(step, None)
        if not start_missed:
            report.err(f"{path}params", "起始参数已经全部达标，学生不用动手就能通过")
    return step


_STEP_PARSERS: Final[dict[str, Callable[[dict[str, Any], Report, str], dict[str, Any]]]] = {
    "choice": _step_choice,
    "numeric": _step_numeric,
    "formula": _step_formula,
    "table": _step_table,
    "plot": _step_plot,
    "text": _step_text,
    "sim": _step_sim,
}


def _thread(raw: dict[str, Any], report: Report) -> dict[str, Any]:
    """Validate the thread act: blocks, partial order, decoys."""
    thread = raw.get("thread")
    if not isinstance(thread, dict):
        report.err("thread", "必填（理思路幕的思路卡片）")
        return {"intro": "", "blocks": [], "decoys": []}
    blocks: list[dict[str, Any]] = []
    for here, item in _objects(thread, "blocks", report, "thread."):
        requires = item.get("requires")
        if requires is None:
            # 没写依赖就按书写顺序成链：最常见的写法不该多写一行。
            requires = [blocks[-1]["id"]] if blocks else []
        if not isinstance(requires, list):
            report.err(f"{here}requires", "应为卡片 id 列表")
            requires = []
        blocks.append(
            {
                "id": str(item.get("id") or ""),
                "title": _text(item, "title", report, here, limit=60, required=True),
                "detail": _text(item, "detail", report, here, limit=200),
                "knowledge": _text(item, "knowledge", report, here, limit=80),
                "requires": [str(r) for r in requires],
                "ask": _text(item, "ask", report, here, limit=300),
            }
        )
    decoys = [
        {
            "id": str(item.get("id") or ""),
            "title": _text(item, "title", report, here, limit=60, required=True),
            "detail": _text(item, "detail", report, here, limit=200),
            "ask": _text(item, "ask", report, here, limit=300),
            "why": _text(item, "why", report, here, limit=300),
        }
        for here, item in _objects(thread, "decoys", report, "thread.")
    ]
    ids = [c["id"] for c in [*blocks, *decoys]]
    for card_id in ids:
        if not _ID_RE.match(card_id):
            report.err("thread", f"卡片 id「{card_id}」不合法（字母、数字、- 和 _）")
    if len(set(ids)) != len(ids):
        report.err("thread", "卡片 id 重复")
    if not 3 <= len(blocks) <= 8:
        report.err("thread.blocks", f"思路卡片应为 3~8 张，现在 {len(blocks)} 张")
    if len(decoys) > 3:
        report.err("thread.decoys", "干扰卡片最多 3 张")
    if not decoys:
        report.warn("thread.decoys", "没有干扰卡片，理思路幕会退化成排序题")
    known = {b["id"] for b in blocks}
    for block in blocks:
        for need in block["requires"]:
            if need not in known:
                report.err(f"thread.blocks「{block['title']}」", f"requires 里的「{need}」不存在")
    if _has_cycle(blocks):
        report.err("thread.blocks", "requires 形成了环，没有任何顺序能满足它")
    return {
        "intro": _text(thread, "intro", report, "thread.", limit=300),
        "blocks": blocks,
        "decoys": decoys,
    }


def _has_cycle(blocks: list[dict[str, Any]]) -> bool:
    """Kahn's algorithm over ``requires``."""
    left = {b["id"]: set(b["requires"]) for b in blocks}
    while left:
        free = [k for k, needs in left.items() if not needs & left.keys()]
        if not free:
            return True
        for key in free:
            del left[key]
    return False


def _steps(raw: dict[str, Any], report: Report, block_ids: set[str]) -> list[dict[str, Any]]:
    """Validate the act-three steps."""
    steps: list[dict[str, Any]] = []
    for index, (here, item) in enumerate(_objects(raw, "steps", report, ""), start=1):
        kind = item.get("kind")
        if not isinstance(kind, str) or kind not in _STEP_PARSERS:
            report.err(f"{here}kind", f"应为 {' / '.join(STEP_KINDS)}")
            continue
        step_id = str(item.get("id") or f"s{index}")
        if not _ID_RE.match(step_id):
            report.err(f"{here}id", "不合法（字母、数字、- 和 _）")
        block = str(item.get("block") or "")
        if block and block not in block_ids:
            report.err(f"{here}block", f"思路卡片「{block}」不存在")
        hints = [str(h).strip() for h in _list(item, "hints", report, here) if str(h).strip()]
        if len(hints) > _LEVELS:
            report.err(f"{here}hints", "最多 4 条：L0 提问 / L1 定位 / L2 类比 / L3 拆解")
        elif len(hints) < _LEVELS:
            report.warn(f"{here}hints", f"只写了 {len(hints)} 条提示，求助阶梯会提前见底")
        built = {
            "id": step_id,
            "block": block,
            "kind": kind,
            "title": _text(item, "title", report, here, limit=60, required=True),
            "prompt_md": _text(item, "prompt_md", report, here, limit=1200, required=True),
            "success_md": _text(item, "success_md", report, here, limit=600),
            "hints": hints[:_LEVELS],
            **_STEP_PARSERS[kind](item, report, here),
        }
        # v4.0.0：挑战步（可跳过）与「卡两次后给动画提示」。
        if item.get("optional") is True:
            built["optional"] = True
        if item.get("clip") is not None:
            from app.services.pbl import kinds_v4

            clip = kinds_v4.parse_clip(item.get("clip"), report, f"{here}clip.")
            if clip is not None:
                built["clip"] = clip
        steps.append(built)
    if not 2 <= len(steps) <= 8:
        report.err("steps", f"落子步骤应为 2~8 步，现在 {len(steps)} 步")
    if steps and all(s.get("optional") for s in steps):
        report.err("steps", "不能每一步都是挑战步")
    if len({s["id"] for s in steps}) != len(steps):
        report.err("steps", "步骤 id 重复")
    return steps


def _carry_in(raw: dict[str, Any], report: Report) -> dict[str, dict[str, Any]]:
    """Values brought in from an earlier lesson (v4.0.0 跨课传值).

    ``{"tau": {"from_micro": "robot-pid-3-real", "from_key": "tau", "default": 0.08}}``：开课时
    取学习者在那一课最近一次完成的运行里 ``save_as`` 存下的值，没做过就用 ``default``。
    """
    value = raw.get("carry_in")
    if value is None:
        return {}
    if not isinstance(value, dict):
        report.err("carry_in", "应为对象（名字 → {from_micro, from_key, default}）")
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, item in value.items():
        here = f"carry_in.{key}."
        if not _ID_RE.match(str(key)) or not isinstance(item, dict):
            report.err(f"carry_in.{key}", "名字不合法或不是对象")
            continue
        source = str(item.get("from_micro") or "")
        if not _CODE_RE.match(source):
            report.err(f"{here}from_micro", "应为另一个微项目的 code")
            continue
        default = _number(item, "default", report, here)
        if default is None:
            continue
        out[str(key)] = {
            "from_micro": source,
            "from_key": str(item.get("from_key") or key),
            "default": default,
            "label": _text(item, "label", report, here, limit=40),
        }
    return out


def validate_micro(raw: Any) -> tuple[MicroDraft | None, Report]:
    """Check one content pack and normalise it.

    Args:
        raw: the decoded JSON object.

    Returns:
        tuple[MicroDraft | None, Report]: the normalised draft (None when the
        pack is not even an object) and every problem found.
    """
    report = Report()
    if not isinstance(raw, dict):
        report.err("", "内容包应为一个 JSON 对象")
        return None, report
    code = _text(raw, "code", report, "", limit=64, required=True)
    if code and not _CODE_RE.match(code):
        report.err("code", "只能用小写字母、数字和短横线，3~64 位，例如 price-elasticity")
    for key, table in (("dimension", DIMENSIONS), ("difficulty", DIFFICULTIES)):
        if raw.get(key) not in table:
            report.err(key, f"应为 {' / '.join(f'{k}（{v}）' for k, v in table.items())}")
    lang = raw.get("lang") or "zh"
    if lang not in LANGS:
        report.err("lang", f"应为 {' / '.join(LANGS)}")
    minutes = raw.get("minutes", 25)
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not 5 <= minutes <= MAX_MINUTES:
        report.err("minutes", f"应为 5~{MAX_MINUTES} 的整数（单元时长硬上限 {MAX_MINUTES} 分钟）")
        minutes = MAX_MINUTES

    knowledge = [
        {
            "name": _text(item, "name", report, here, limit=80, required=True),
            "brief": _text(item, "brief", report, here, limit=600),
            "recall_q": _text(item, "recall_q", report, here, limit=400),
            "recall_a": _text(item, "recall_a", report, here, limit=600),
        }
        for here, item in _objects(raw, "knowledge", report, "")
    ]
    if not 1 <= len(knowledge) <= MAX_KNOWLEDGE:
        report.err("knowledge", f"每个微项目只挂 1~{MAX_KNOWLEDGE} 个知识点（认知负荷约束）")
    names = {k["name"] for k in knowledge}
    if len(names) != len(knowledge):
        report.err("knowledge", "知识点重复")

    thread = _thread(raw, report)
    used = {b["knowledge"] for b in thread["blocks"] if b["knowledge"]}
    for name in sorted(used - names):
        report.err("thread.blocks", f"卡片引用的知识点「{name}」不在 knowledge 里")
    for name in sorted(names - used):
        report.warn("thread.blocks", f"没有任何卡片标注知识点「{name}」，学生看不出它用在哪")
    steps = _steps(raw, report, {b["id"] for b in thread["blocks"]})
    carry_in = _carry_in(raw, report)
    from app.services.pbl import kinds_v4

    kinds_v4.check_links(steps, set(carry_in), report)

    delivery_raw = raw.get("delivery")
    delivery_raw = delivery_raw if isinstance(delivery_raw, dict) else {}
    delivery = {
        "prompt": _text(delivery_raw, "prompt", report, "delivery.", limit=300),
        "keywords": _keywords(delivery_raw, report, "delivery."),
        "sample": _text(delivery_raw, "sample", report, "delivery.", limit=500),
    }
    source = raw.get("source")
    source = source if isinstance(source, dict) else {}
    tags = list(
        dict.fromkeys(str(t).strip()[:24] for t in _list(raw, "tags", report, "") if str(t).strip())
    )
    scenario = _text(raw, "scenario_md", report, "", limit=3000, required=True)
    if len(scenario) > SCENARIO_SOFT_LIMIT:
        report.warn(
            "scenario_md", f"{len(scenario)} 字，建议 {SCENARIO_SOFT_LIMIT} 字以内、一页读完"
        )

    draft = MicroDraft(
        code=code,
        title=_text(raw, "title", report, "", limit=120, required=True),
        hook=_text(raw, "hook", report, "", limit=200),
        question=_text(raw, "question", report, "", limit=300, required=True),
        scenario_md=scenario,
        subject=_text(raw, "subject", report, "", limit=32, required=True),
        dimension=str(raw.get("dimension") or ""),
        difficulty=str(raw.get("difficulty") or ""),
        lang=str(lang),
        minutes=minutes,
        tags=tags[:8],
        source_code=_text(source, "code", report, "source.", limit=64),
        source_ref=_text(source, "ref", report, "source.", limit=200),
        knowledge=knowledge,
        content={
            "thread": thread,
            "steps": steps,
            "delivery": delivery,
            **({"carry_in": carry_in} if carry_in else {}),
        },
        demo_md=_text(raw, "demo_md", report, "", limit=6000),
    )
    flat = json.dumps(raw, ensure_ascii=False)
    for word in BANNED_WORDS:
        if word in flat:
            report.err("", f"出现了定位红线词「{word}」——Flute 不是备赛平台，请改写")
    return draft, report


def publish_blockers(draft: MicroDraft, *, source_status: str | None, source_url: str) -> list[str]:
    """Extra conditions before students may see a micro.

    Args:
        draft: the normalised pack.
        source_status: review state of the bound source, None when unbound.
        source_url: the bound source's official link.

    Returns:
        list[str]: human-readable reasons; empty means publishable.
    """
    reasons: list[str] = []
    if source_status is None:
        reasons.append("还没绑定内容源：出处必须能在页脚看到")
    elif source_status != "approved":
        reasons.append("绑定的内容源尚未审核通过")
    elif not source_url:
        reasons.append("内容源缺少官方链接")
    if source_status is not None and not draft.source_ref:
        reasons.append("没写出处说明（例如「2023 年 C 题」）")
    for item in draft.knowledge:
        if not item["recall_q"] or not item["recall_a"]:
            reasons.append(f"知识点「{item['name']}」缺少复习问答（recall_q / recall_a）")
        if not item["brief"]:
            reasons.append(f"知识点「{item['name']}」缺少一句话说明（brief）")
    for index, step in enumerate(draft.content["steps"], start=1):
        if not step["hints"]:
            reasons.append(f"第 {index} 步没有任何提示：AI 不在线时学生会卡死")
        # v4.0.0：内容里自建的公式模型（多半来自 AI 课程工作室）必须由开发者复核过物理再发布。
        for where in (step, step.get("clip") or {}):
            if where.get("model") == "formula" and not where.get("spec_reviewed"):
                reasons.append(f"第 {index} 步用了 AI 自建的公式模型，需开发者复核后勾选「已复核」（spec_reviewed）")
                break
    return reasons


def validate_source(raw: Any) -> tuple[dict[str, Any], Report]:
    """Check one content source registration."""
    report = Report()
    if not isinstance(raw, dict):
        report.err("", "内容源应为一个 JSON 对象")
        return {}, report
    code = _text(raw, "code", report, "", limit=64, required=True)
    if code and not _CODE_RE.match(code):
        report.err("code", "只能用小写字母、数字和短横线，3~64 位")
    kind = raw.get("kind") or "manual"
    if kind not in SOURCE_KINDS:
        report.err("kind", f"应为 {' / '.join(SOURCE_KINDS)}")
    tier = raw.get("license_tier") or "T2"
    if tier not in ("T1", "T2", "T3"):
        report.err("license_tier", "应为 T1（原创）/ T2（公开许可）/ T3（用户自有）")
    url = _text(raw, "url", report, "", limit=500)
    if url and not re.match(r"^https?://", url):
        report.err("url", "必须以 http:// 或 https:// 开头")
    spec = raw.get("fetch_spec")
    if spec is not None and not isinstance(spec, dict):
        report.err("fetch_spec", "应为对象")
        spec = None
    license_spdx = _text(raw, "license_spdx", report, "", limit=64)
    if tier == "T2" and not license_spdx:
        report.warn("license_spdx", "T2 内容要登记许可；只取题目事实时写 FACTS-ONLY")
    return (
        {
            "code": code,
            "kind": str(kind),
            "title": _text(raw, "title", report, "", limit=200, required=True),
            "url": url,
            "license_spdx": license_spdx,
            "license_tier": str(tier),
            "attribution": _text(raw, "attribution", report, "", limit=500, required=True),
            "notes": _text(raw, "notes", report, "", limit=2000),
            "fetch_spec": spec or {},
        },
        report,
    )


def validate_path(raw: Any) -> tuple[dict[str, Any], Report]:
    """Check one learning path definition."""
    report = Report()
    if not isinstance(raw, dict):
        report.err("", "路径应为一个 JSON 对象")
        return {}, report
    code = _text(raw, "code", report, "", limit=64, required=True)
    if code and not _CODE_RE.match(code):
        report.err("code", "只能用小写字母、数字和短横线，3~64 位")
    items = [str(i).strip() for i in _list(raw, "items", report, "") if str(i).strip()]
    if not 2 <= len(items) <= 12:
        report.err("items", "一条路径应串 2~12 个微项目")
    if len(set(items)) != len(items):
        report.err("items", "微项目重复")
    title = _text(raw, "title", report, "", limit=120, required=True)
    intro = _text(raw, "intro", report, "", limit=1000)
    for word in BANNED_WORDS:
        if word in title + intro:
            report.err("", f"出现了定位红线词「{word}」")
    ordinal = raw.get("ordinal", 0)
    return (
        {
            "code": code,
            "title": title,
            "intro": intro,
            "items": items,
            "ordinal": ordinal if isinstance(ordinal, int) else 0,
            "published": raw.get("published") is True,
        },
        report,
    )


# v4.0.0 的新题型集中在 kinds_v4（它反过来用到本模块的校验小工具，所以放在文件末尾导入）。
from app.services.pbl.kinds_v4 import PARSERS as _V4_PARSERS  # noqa: E402

_STEP_PARSERS.update(_V4_PARSERS)
