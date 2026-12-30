"""Deterministic concept-level perturbations for auto-generated corrections.

V2.0.0 supplementary requirement: the correction mode auto-composes problems
by turning a KEY reference step into a *conceptual* error the student must
spot. Low-level arithmetic slips (2+3=6) or simplification slips are banned:
every rule below flips a mathematical relationship, not a digit.

Discipline:

* **Zero model calls** (V-D4): pure regex/string rules, fully reproducible.
* Only steps classified ``key`` are eligible; a step whose expression is
  purely numeric is skipped (perturbing numbers would be an arithmetic slip).
* The mutated expression MUST differ from the original; each rule carries a
  conceptual ``reason`` in plain Chinese for the server-side judgement.
* Rules are tried in a fixed order; the first applicable one wins, so the
  same step always yields the same mutation (idempotent auto-composition).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Final

__all__ = ["RULE_LABELS", "Perturbation", "classify_own_error", "perturb_step"]

#: v4.5.0：每条规则对应的错因名（学生看得懂的叫法）。学生自己的错能对上某条规则时，
#: 改错题就优先造同一类错，两种改错互相串起来。
RULE_LABELS: Final[dict[str, str]] = {
    "inequality_flip": "不等号方向",
    "fraction_add": "分式相加",
    "fraction_swap": "分子分母颠倒",
    "exponent_sign_flip": "指数正负号",
    "sqrt_sum_split": "根号拆和",
    "sqrt_drop": "漏掉根号",
    "equiv_infinitesimal_in_sum": "等价无穷小用错地方",
    "trig_sum_split": "三角函数拆和",
    "trig_swap": "正弦余弦混淆",
    "log_sum_split": "对数拆和",
    "power_of_power": "幂的乘方",
    "chem_coefficient_drop": "化学计量数",
    "move_term_no_sign_flip": "移项不变号",
}

#: Same ceiling as solve_service.step_latex_from_md (whitelist input cap).
_STEP_LATEX_MAX: Final[int] = 2000


def _first_math_expression(step_md: str) -> str:
    """Extract the first math expression (mirror of step_latex_from_md).

    Kept local so this module never imports solve_service (which imports
    back into the solve package for auto-composition -- a cycle).
    """
    text = step_md.strip()
    for opener, closer in (("$$", "$$"), ("\\(", "\\)"), ("\\[", "\\]"), ("$", "$")):
        start = text.find(opener)
        if start == -1:
            continue
        end = text.find(closer, start + len(opener))
        if end > start:
            return text[start + len(opener) : end].strip()[:_STEP_LATEX_MAX]
    return text[:_STEP_LATEX_MAX]


#: A purely numeric expression (digits/operators/braces only) is not eligible:
#: changing it would be a low-level calculation error, which is banned.
_NUMERIC_ONLY_RE: Final[re.Pattern[str]] = re.compile(r"^[\d\s+\-*/=().,^{}]+$")

#: \frac{...}{...} with brace-balanced groups (no nested braces inside).
_FRAC_RE: Final[re.Pattern[str]] = re.compile(r"\\frac\{([^{}]+)\}\{([^{}]+)\}")
#: \sqrt{...}
_SQRT_RE: Final[re.Pattern[str]] = re.compile(r"\\sqrt\{([^{}]+)\}")
#: x^{-2} / x^{+2} (explicit sign inside the exponent braces).
_EXP_SIGN_RE: Final[re.Pattern[str]] = re.compile(r"\^\{([+-])([^{}]+)\}")
#: Bare exponent x^-2 / x^+2.
_EXP_BARE_RE: Final[re.Pattern[str]] = re.compile(r"\^([+-])(\w)")

_INEQUALITY_FLIPS: Final[tuple[tuple[str, str], ...]] = (
    ("\\leq", "\\geq"),
    ("\\geq", "\\leq"),
    ("\\le", "\\ge"),
    ("\\ge", "\\le"),
    ("<", ">"),
    (">", "<"),
)


class Perturbation:
    """One conceptual mutation of a reference step.

    Attributes:
        wrong_latex: the mutated expression (never equal to the original).
        reason: conceptual explanation of what relationship was flipped
            (server-side only; V-F3 keeps it out of student projections).
        rule: stable rule identifier for tests/audit.
    """

    __slots__ = ("reason", "rule", "wrong_latex")

    def __init__(self, wrong_latex: str, reason: str, rule: str) -> None:
        """Build a perturbation record."""
        self.wrong_latex = wrong_latex
        self.reason = reason
        self.rule = rule


def _flip_inequality(expr: str) -> Perturbation | None:
    """Reverse an inequality direction (conceptual: order relation flipped)."""
    for old, new in _INEQUALITY_FLIPS:
        if old in expr:
            return Perturbation(
                expr.replace(old, new, 1),
                "不等号方向被反转：大小关系是概念性约束，方向反了结论就整体颠倒，"
                "而不是算错了一个数。",
                "inequality_flip",
            )
    return None


def _swap_fraction(expr: str) -> Perturbation | None:
    """Swap numerator and denominator (conceptual: ratio inverted)."""
    match = _FRAC_RE.search(expr)
    if match is None:
        return None
    swapped = (
        expr[: match.start()]
        + f"\\frac{{{match.group(2)}}}{{{match.group(1)}}}"
        + expr[match.end() :]
    )
    if swapped == expr:
        return None
    return Perturbation(
        swapped,
        "分子与分母被颠倒：比值关系被倒置，属于对公式结构的误解，不是化简失误。",
        "fraction_swap",
    )


def _flip_exponent_sign(expr: str) -> Perturbation | None:
    """Flip the sign of an exponent (conceptual: growth/decay reversed)."""
    for pattern in (_EXP_SIGN_RE, _EXP_BARE_RE):
        match = pattern.search(expr)
        if match is None:
            continue
        flipped = "-" if match.group(1) == "+" else "+"
        if pattern is _EXP_SIGN_RE:
            mutated = (
                expr[: match.start()] + f"^{{{flipped}{match.group(2)}}}" + expr[match.end() :]
            )
        else:
            mutated = expr[: match.start()] + f"^{flipped}{match.group(2)}" + expr[match.end() :]
        if mutated != expr:
            return Perturbation(
                mutated,
                "指数的正负号被反转：增减/幂次方向是概念性判断，符号反了性质就变了，不是数值算错。",
                "exponent_sign_flip",
            )
    return None


def _drop_sqrt(expr: str) -> Perturbation | None:
    """Remove a square root (conceptual: root relationship lost)."""
    match = _SQRT_RE.search(expr)
    if match is None:
        return None
    mutated = expr[: match.start()] + match.group(1) + expr[match.end() :]
    if mutated == expr:
        return None
    return Perturbation(
        mutated,
        "根号被去掉：开方关系丢失，量纲与数量级都会失真，属于对运算概念的误解。",
        "sqrt_drop",
    )


#: V2.2.0 典型错误：等价无穷小替换（sin x / tan x / ln(1+x) / e^x-1 / 1-cos x）。
_EQUIV_INF_RE: Final[re.Pattern[str]] = re.compile(
    r"\\sin\s*x|\\tan\s*x|\\ln\s*\(\s*1\s*\+\s*x\s*\)|e\^\{?x\}?\s*-\s*1|1\s*-\s*\\cos\s*x"
)
def _equivalent_infinitesimal_in_sum(expr: str) -> Perturbation | None:
    """V2.2.0: replace an equivalent infinitesimal inside a SUM (conceptual).

    Equivalent-infinitesimal substitution is only valid for multiplicative
    factors; using it on additive terms drops higher-order terms and changes
    the limit. Fires only when the expression contains +/- AND a recognised
    infinitesimal pattern, so products alone are never perturbed this way.
    """
    if "+" not in expr and "-" not in expr:
        return None
    match = _EQUIV_INF_RE.search(expr)
    if match is None:
        return None
    token = match.group(0)
    if token.startswith("\\sin"):
        mutated = expr[: match.start()] + "x" + expr[match.end() :]
    elif token.startswith("\\tan"):
        mutated = expr[: match.start()] + "x" + expr[match.end() :]
    elif token.startswith("\\ln"):
        mutated = expr[: match.start()] + "x" + expr[match.end() :]
    elif token.startswith("e^"):
        # e^x - 1 → x（把整个 e^x-1 换成 x）
        mutated = expr[: match.start()] + "x" + expr[match.end() :]
    else:
        # 1 - cos x → x^2/2 是正确等价；错误版本是换成 x（丢阶）。
        mutated = expr[: match.start()] + "x" + expr[match.end() :]
    if mutated == expr:
        return None
    return Perturbation(
        mutated,
        "等价无穷小只能作为乘除因子替换，在加减项中直接替换会丢掉高阶项、"
        "改变极限值，这是对等价无穷小适用条件的概念性误用。",
        "equiv_infinitesimal_in_sum",
    )


def _swap_trig(expr: str) -> Perturbation | None:
    """Swap sin and cos (conceptual: opposite/adjacent roles confused)."""
    if "\\sin" in expr:
        return Perturbation(
            expr.replace("\\sin", "\\cos", 1),
            "正弦被换成了余弦：对边与邻边的角色被混淆，是三角概念错误，不是计算失误。",
            "trig_swap",
        )
    if "\\cos" in expr:
        return Perturbation(
            expr.replace("\\cos", "\\sin", 1),
            "余弦被换成了正弦：对边与邻边的角色被混淆，是三角概念错误，不是计算失误。",
            "trig_swap",
        )
    return None


def _move_term_without_sign(expr: str) -> Perturbation | None:
    """Move a term across '=' without flipping its sign (conceptual)."""
    if "=" not in expr:
        return None
    left, _, right = expr.partition("=")
    match = re.search(r"([+-])\s*([^+\-=]+)$", right.strip())
    if match is None:
        return None
    sign, term = match.group(1), match.group(2).strip()
    if not term:
        return None
    flipped = "-" if sign == "+" else "+"
    moved_right = right.strip()[: match.start()].strip()
    mutated = f"{left.strip()} {flipped} {term} = {moved_right}".strip()
    if mutated == expr or not moved_right:
        return None
    return Perturbation(
        mutated,
        "移项没有变号：等式两边搬运项必须反号，这是等式性质的概念错误，不是加减算错。",
        "move_term_no_sign_flip",
    )


# ---------------------------------------------------------------------------
# V2.2.1（需求②）：跨学科典型错误规则。每条只替换第一处命中，中文错因、
# 稳定 rule id；固定序首命中，保证同一步骤永远得到同一变异。
# ---------------------------------------------------------------------------

#: \ln(a+b) / \log(a+b)：括号内恰为两个相加项（不含嵌套括号）。
_LOG_SUM_RE: Final[re.Pattern[str]] = re.compile(r"\\(ln|log)\(([^(){}]+)\+([^(){}]+)\)")
#: \sqrt{a+b}：根号内恰为两个相加项（_SQRT_RE 组内无嵌套花括号）。
_SQRT_SUM_RE: Final[re.Pattern[str]] = re.compile(r"\\sqrt\{([^{}+]+)\+([^{}]+)\}")
#: \sin(a+b) / \cos(a+b) / \tan(a+b)：括号内恰为两个相加项。
_TRIG_SUM_RE: Final[re.Pattern[str]] = re.compile(
    r"\\(sin|cos|tan)\(([^(){}]+)\+([^(){}]+)\)"
)
#: (a^m)^n：幂的乘方（底数与两层指数均为简单记号）。
_POWER_POWER_RE: Final[re.Pattern[str]] = re.compile(r"\(([A-Za-z]\^\{?[A-Za-z0-9]\}?)\)\^\{?([A-Za-z0-9])\}?")
#: \frac{a}{b} + \frac{c}{d}：两个分式相加（中间只允许空白）。
_FRAC_ADD_RE: Final[re.Pattern[str]] = re.compile(
    r"\\frac\{([^{}]+)\}\{([^{}]+)\}\s*\+\s*\\frac\{([^{}]+)\}\{([^{}]+)\}"
)
#: 化学方程式的前置计量系数（如 2H_2），出现在等号/箭头之前。
_CHEM_COEFF_RE: Final[re.Pattern[str]] = re.compile(r"(?<![A-Za-z0-9_^{}\\])(\d+)(?=[A-Z])")


def _log_sum_split(expr: str) -> Perturbation | None:
    """Split log of a sum into sum of logs (conceptual: log law misused)."""
    match = _LOG_SUM_RE.search(expr)
    if match is None:
        return None
    fn, a, b = match.group(1), match.group(2).strip(), match.group(3).strip()
    mutated = expr[: match.start()] + f"\\{fn} {a} + \\{fn} {b}" + expr[match.end() :]
    if mutated == expr:
        return None
    return Perturbation(
        mutated,
        "对数的和被拆成了对数的和：ln(a+b)≠ln a+ln b，对数运算法则只对乘积成立，"
        "这是对对数性质的概念性误用。",
        "log_sum_split",
    )


def _sqrt_sum_split(expr: str) -> Perturbation | None:
    """Split root of a sum into sum of roots (conceptual: root law misused)."""
    match = _SQRT_SUM_RE.search(expr)
    if match is None:
        return None
    a, b = match.group(1).strip(), match.group(2).strip()
    mutated = (
        expr[: match.start()] + f"\\sqrt{{{a}}} + \\sqrt{{{b}}}" + expr[match.end() :]
    )
    if mutated == expr:
        return None
    return Perturbation(
        mutated,
        "根号内的和被逐项开方：√(a+b)≠√a+√b，开方对加法不满足分配律，"
        "这是对根式运算性质的概念性误用。",
        "sqrt_sum_split",
    )


def _trig_sum_split(expr: str) -> Perturbation | None:
    """Split trig of a sum into sum of trigs (conceptual: addition formula ignored)."""
    match = _TRIG_SUM_RE.search(expr)
    if match is None:
        return None
    fn, a, b = match.group(1), match.group(2).strip(), match.group(3).strip()
    mutated = expr[: match.start()] + f"\\{fn} {a} + \\{fn} {b}" + expr[match.end() :]
    if mutated == expr:
        return None
    return Perturbation(
        mutated,
        "三角函数的和被逐项展开：sin(a+b)≠sin a+sin b，和角必须用两角和公式，"
        "这是对三角恒等式的概念性误用。",
        "trig_sum_split",
    )


def _power_of_power(expr: str) -> Perturbation | None:
    """Add exponents in a power of a power (conceptual: exponent law confused)."""
    match = _POWER_POWER_RE.search(expr)
    if match is None:
        return None
    base = match.group(1)
    inner = base[2:].strip("{}")
    outer = match.group(2)
    mutated = expr[: match.start()] + f"{base[0]}^{{{inner}+{outer}}}" + expr[match.end() :]
    if mutated == expr:
        return None
    return Perturbation(
        mutated,
        "幂的乘方把指数相加了：(a^m)^n=a^{mn} 而不是 a^{m+n}，指数相乘与相加"
        "两条法则被混淆，属于幂运算的概念错误。",
        "power_of_power",
    )


def _fraction_add(expr: str) -> Perturbation | None:
    """Add fractions by adding tops and bottoms (conceptual: common denominator lost)."""
    match = _FRAC_ADD_RE.search(expr)
    if match is None:
        return None
    a, b, c, d = (match.group(i).strip() for i in range(1, 5))
    mutated = expr[: match.start()] + f"\\frac{{{a}+{c}}}{{{b}+{d}}}" + expr[match.end() :]
    if mutated == expr:
        return None
    return Perturbation(
        mutated,
        "分式相加把分子分母分别相加：a/b+c/d≠(a+c)/(b+d)，必须先通分，"
        "这是对分式加法法则的概念性误用。",
        "fraction_add",
    )


def _chem_coefficient_drop(expr: str) -> Perturbation | None:
    """Drop a stoichiometric coefficient in a chemical equation (conceptual)."""
    if "=" not in expr and "\\rightarrow" not in expr and "\\to" not in expr:
        return None
    if "_" not in expr:
        return None
    match = _CHEM_COEFF_RE.search(expr)
    if match is None:
        return None
    mutated = expr[: match.start()] + expr[match.end() :]
    if mutated == expr:
        return None
    return Perturbation(
        mutated,
        "化学方程式的计量系数被删掉：原子不再守恒，方程式失去配平关系，"
        "这是对质量守恒定律的概念性误用，不是算错了一个数。",
        "chem_coefficient_drop",
    )


_RULES: Final[tuple[Callable[[str], Perturbation | None], ...]] = (
    _flip_inequality,
    _fraction_add,
    _swap_fraction,
    _flip_exponent_sign,
    _sqrt_sum_split,
    _drop_sqrt,
    _equivalent_infinitesimal_in_sum,
    _trig_sum_split,
    _swap_trig,
    _log_sum_split,
    _power_of_power,
    _chem_coefficient_drop,
    _move_term_without_sign,
)


def perturb_step(step_md: str, *, kind: str, prefer: str | None = None) -> Perturbation | None:
    """Try to turn one reference step into a conceptual error.

    Args:
        step_md: the reference step markdown.
        kind: the step classification; only ``key`` steps are eligible.
        prefer: v4.5.0 优先试的规则（学生自己常犯的那类错）；用不上就按固定顺序。

    Returns:
        Perturbation | None: the mutation, or None when no rule applies
        (routine step, pure arithmetic, or no conceptual anchor found).
    """
    if kind != "key":
        return None
    expr = _first_math_expression(step_md)
    if not expr or _NUMERIC_ONLY_RE.match(expr):
        return None
    for rule in _RULES:
        if prefer is None:
            break
        result = rule(expr)
        if result is not None and result.rule == prefer and result.wrong_latex != expr:
            return result
    for rule in _RULES:
        result = rule(expr)
        if result is not None and result.wrong_latex != expr:
            return result
    return None


def _squash(expr: str) -> str:
    r"""比较用：去空白和 \left/\right、统一 \le/\leq 写法."""
    text = re.sub(r"\\(left|right)(?![a-zA-Z])", "", expr)
    text = re.sub(r"\\leq(?![a-zA-Z])", r"\\le", text)
    text = re.sub(r"\\geq(?![a-zA-Z])", r"\\ge", text)
    return re.sub(r"\s+", "", text)


def classify_own_error(wrong_latex: str, ref_step_md: str) -> str | None:
    """v4.5.0：学生自己写错的式子属于哪一类概念错.

    把参考式按每条规则变一遍，和学生写的一致就是这一类。零模型调用；对不上返回 None，
    宁可说不出类别，也不乱贴标签。
    """
    wrong = _squash(wrong_latex)
    if not wrong:
        return None
    expr = _first_math_expression(ref_step_md)
    if not expr or _squash(expr) == wrong:
        return None
    for rule in _RULES:
        result = rule(expr)
        if result is not None and _squash(result.wrong_latex) == wrong:
            return result.rule
    return None
