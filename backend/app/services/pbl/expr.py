"""A tiny, safe expression language for student formulas and formula models (v4.0.0).

学生写的式子（``formula_sim`` 的控制律、``fit`` 的拟合式）和内容里的声明式公式模型都
经过这里。**从不调用 eval / sympify / lambdify**：手写分词 + 递归下降解析出一棵小语法树，
再编译成闭包求值。前端 ``frontend/src/sim/expr.ts`` 逐行对应本文件，两边由共享测试向量
（``scripts/gen_sim_vectors.py``）核对。

语法::

    expr   := sum
    sum    := term (('+' | '-') term)*
    term   := unary (('*' | '/') unary)*
    unary  := '-' unary | '+' unary | power
    power  := atom ('^' unary)?          # 右结合；-x^2 = -(x^2)
    atom   := number | name | name '(' args ')' | '(' expr ')'

限制：≤ 300 字符、≤ 200 个节点、嵌套 ≤ 30 层；只认白名单函数与常量；没有赋值、属性、
下标。除零、定义域错误、溢出一律返回 ``None``（判题报「读不懂 / 算不出」），不抛异常。
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

__all__ = [
    "CONSTANTS",
    "FUNCTIONS",
    "MAX_CHARS",
    "MAX_DEPTH",
    "MAX_NODES",
    "Compiled",
    "compile_expr",
    "evaluate",
    "language_summary",
    "parse",
    "to_latex",
    "variables",
]

MAX_CHARS: Final[int] = 300
MAX_NODES: Final[int] = 200
MAX_DEPTH: Final[int] = 30

#: 函数名 → (最少参数, 最多参数)。
FUNCTIONS: Final[dict[str, tuple[int, int]]] = {
    "sin": (1, 1),
    "cos": (1, 1),
    "tan": (1, 1),
    "sqrt": (1, 1),
    "abs": (1, 1),
    "exp": (1, 1),
    "log": (1, 1),
    "sign": (1, 1),
    "min": (2, 6),
    "max": (2, 6),
    "clamp": (3, 3),
}
CONSTANTS: Final[dict[str, float]] = {"pi": math.pi, "e": math.e}

# 语法树：元组，第一项是种类。
#   ("num", value) ("var", name) ("neg", a) ("bin", op, a, b) ("call", name, (args...))
Node = tuple[Any, ...]

_TOKEN_RE: Final = re.compile(
    r"\s*(?:(?P<num>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)|(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<op>\*\*|[-+*/^(),]))"
)
# 学生常从输入法里打出来的符号，统一成 ASCII。
_ALIASES: Final[dict[str, str]] = {
    "×": "*", "·": "*", "÷": "/", "−": "-", "（": "(", "）": ")", "，": ",", "π": "pi",
}


class ExprError(ValueError):
    """A parse error with a Chinese message for the learner."""


class _Domain(Exception):
    """Internal: a value that cannot be computed (caught, never escapes)."""


def _normalise(text: str) -> str:
    for src, dst in _ALIASES.items():
        text = text.replace(src, dst)
    return text


def _tokens(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    pos = 0
    text = text.rstrip()
    while pos < len(text):
        match = _TOKEN_RE.match(text, pos)
        if match is None or match.end() == pos:
            bad = text[pos:].strip()[:1] or text[pos]
            raise ExprError(f"看不懂「{bad}」：只能用数字、字母变量、+ - * / ^ 和括号")
        kind = match.lastgroup or ""
        value = match.group(kind)
        if kind == "op" and value == "**":
            value = "^"
        out.append((kind, value))
        pos = match.end()
    return out


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.i = 0
        self.nodes = 0

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def take(self, value: str) -> bool:
        tok = self.peek()
        if tok is not None and tok[0] == "op" and tok[1] == value:
            self.i += 1
            return True
        return False

    def node(self, n: Node, depth: int) -> Node:
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise ExprError("式子太长了，化简一下再写")
        if depth > MAX_DEPTH:
            raise ExprError("括号嵌套太深了，化简一下再写")
        return n

    def sum(self, depth: int) -> Node:
        left = self.term(depth + 1)
        while True:
            if self.take("+"):
                left = self.node(("bin", "+", left, self.term(depth + 1)), depth)
            elif self.take("-"):
                left = self.node(("bin", "-", left, self.term(depth + 1)), depth)
            else:
                return left

    def term(self, depth: int) -> Node:
        left = self.unary(depth + 1)
        while True:
            if self.take("*"):
                left = self.node(("bin", "*", left, self.unary(depth + 1)), depth)
            elif self.take("/"):
                left = self.node(("bin", "/", left, self.unary(depth + 1)), depth)
            else:
                tok = self.peek()
                if tok is not None and (tok[0] != "op" or tok[1] == "("):
                    raise ExprError("两个量之间要写乘号 *，例如 2*x、kp*e")
                return left

    def unary(self, depth: int) -> Node:
        if depth > MAX_DEPTH:
            raise ExprError("括号嵌套太深了，化简一下再写")
        if self.take("-"):
            return self.node(("neg", self.unary(depth + 1)), depth)
        if self.take("+"):
            return self.unary(depth + 1)
        return self.power(depth + 1)

    def power(self, depth: int) -> Node:
        base = self.atom(depth + 1)
        if self.take("^"):
            return self.node(("bin", "^", base, self.unary(depth + 1)), depth)
        return base

    def atom(self, depth: int) -> Node:
        if depth > MAX_DEPTH:
            raise ExprError("括号嵌套太深了，化简一下再写")
        tok = self.peek()
        if tok is None:
            raise ExprError("式子没写完")
        kind, value = tok
        if kind == "num":
            self.i += 1
            number = float(value)
            if not math.isfinite(number):
                raise ExprError("数字太大了")
            return self.node(("num", number), depth)
        if kind == "name":
            self.i += 1
            if self.take("("):
                if value not in FUNCTIONS:
                    raise ExprError(f"不认识函数「{value}」")
                args: list[Node] = []
                if not self.take(")"):
                    args.append(self.sum(depth + 1))
                    while self.take(","):
                        args.append(self.sum(depth + 1))
                    if not self.take(")"):
                        raise ExprError("括号没配对")
                low, high = FUNCTIONS[value]
                if not low <= len(args) <= high:
                    want = str(low) if low == high else f"{low}~{high}"
                    raise ExprError(f"{value} 要 {want} 个参数，你写了 {len(args)} 个")
                return self.node(("call", value, tuple(args)), depth)
            if value in FUNCTIONS:
                raise ExprError(f"{value} 后面要跟括号，例如 {value}(x)")
            if value.startswith("_"):
                raise ExprError(f"变量名不能以下划线开头：「{value}」")
            # 常量也按变量解析：环境里有同名变量（例如误差 e）时以变量为准。
            return self.node(("var", value), depth)
        if value == "(":
            self.i += 1
            inner = self.sum(depth + 1)
            if not self.take(")"):
                raise ExprError("括号没配对")
            return inner
        raise ExprError(f"「{value}」前面少了东西")


def parse(text: Any) -> Node:
    """Parse ``text`` into a syntax tree.

    Raises:
        ExprError: with a Chinese message when the text is not a valid expression.
    """
    if not isinstance(text, str):
        raise ExprError("式子应为文字")
    text = _normalise(text).strip()
    if not text:
        raise ExprError("先写出你的式子")
    if len(text) > MAX_CHARS:
        raise ExprError(f"式子太长了（上限 {MAX_CHARS} 个字符）")
    if "=" in text:
        raise ExprError("只写等号右边的式子，不要写「u =」")
    parser = _Parser(_tokens(text))
    tree = parser.sum(0)
    if parser.peek() is not None:
        leftover = parser.peek()
        raise ExprError(
            "括号没配对" if leftover == ("op", ")") else f"「{leftover[1] if leftover else ''}」多余"
        )
    return tree


def variables(tree: Node) -> set[str]:
    """Every variable name the tree reads."""
    kind = tree[0]
    if kind == "var":
        return {tree[1]}
    if kind == "neg":
        return variables(tree[1])
    if kind == "bin":
        return variables(tree[2]) | variables(tree[3])
    if kind == "call":
        out: set[str] = set()
        for arg in tree[2]:
            out |= variables(arg)
        return out
    return set()


def _ok(x: float) -> float:
    if not math.isfinite(x):
        raise _Domain
    return x


def _div(a: float, b: float) -> float:
    if b == 0:
        raise _Domain
    return _ok(a / b)


def _pow(a: float, b: float) -> float:
    if a == 0 and b < 0:
        raise _Domain
    if a < 0 and not float(b).is_integer():
        raise _Domain
    try:
        return _ok(math.pow(a, b))
    except (OverflowError, ValueError) as exc:
        raise _Domain from exc


def _sqrt(a: float) -> float:
    if a < 0:
        raise _Domain
    return math.sqrt(a)


def _log(a: float) -> float:
    if a <= 0:
        raise _Domain
    return math.log(a)


def _exp(a: float) -> float:
    if a > 700:
        raise _Domain
    return math.exp(a)


def _sign(a: float) -> float:
    return 1.0 if a > 0 else -1.0 if a < 0 else 0.0


def _clamp(x: float, lo: float, hi: float) -> float:
    if lo > hi:
        lo, hi = hi, lo
    return lo if x < lo else hi if x > hi else x


_UNARY: Final[dict[str, Callable[[float], float]]] = {
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "sqrt": _sqrt,
    "abs": abs,
    "exp": _exp,
    "log": _log,
    "sign": _sign,
}

Fn = Callable[[dict[str, float]], float]


def _build(tree: Node) -> Fn:
    kind = tree[0]
    if kind == "num":
        value = float(tree[1])
        return lambda env: value
    if kind == "var":
        name = tree[1]

        fallback = CONSTANTS.get(name)

        def read(env: dict[str, float]) -> float:
            if name in env:
                return env[name]
            if fallback is None:
                raise _Domain
            return fallback

        return read
    if kind == "neg":
        inner = _build(tree[1])
        return lambda env: -inner(env)
    if kind == "bin":
        op, a, b = tree[1], _build(tree[2]), _build(tree[3])
        if op == "+":
            return lambda env: _ok(a(env) + b(env))
        if op == "-":
            return lambda env: _ok(a(env) - b(env))
        if op == "*":
            return lambda env: _ok(a(env) * b(env))
        if op == "/":
            return lambda env: _div(a(env), b(env))
        return lambda env: _pow(a(env), b(env))
    name, args = tree[1], [_build(arg) for arg in tree[2]]
    if name in _UNARY:
        fn, arg0 = _UNARY[name], args[0]
        return lambda env: _ok(fn(arg0(env)))
    if name == "min":
        return lambda env: min(f(env) for f in args)
    if name == "max":
        return lambda env: max(f(env) for f in args)
    x, lo, hi = args
    return lambda env: _clamp(x(env), lo(env), hi(env))


@dataclass(frozen=True, slots=True)
class Compiled:
    """A parsed expression ready to evaluate many times."""

    text: str
    tree: Node
    names: frozenset[str]
    _fn: Fn

    def __call__(self, env: dict[str, float]) -> float | None:
        """Evaluate; ``None`` when the value cannot be computed."""
        try:
            return self._fn(env)
        except (_Domain, OverflowError, ValueError, ZeroDivisionError, RecursionError):
            return None

    def latex(self) -> str:
        """LaTeX rendering of the parsed tree."""
        return to_latex(self.tree)


def compile_expr(
    text: Any, allowed: set[str] | frozenset[str] | None = None
) -> tuple[Compiled | None, str]:
    """Parse and compile ``text``; never raises.

    Args:
        text: the expression.
        allowed: variable names that may appear (None = any).

    Returns:
        tuple[Compiled | None, str]: the compiled expression and ``""``, or None and a
        Chinese error message.
    """
    try:
        tree = parse(text)
    except ExprError as exc:
        return None, str(exc)
    except RecursionError:
        return None, "括号嵌套太深了，化简一下再写"
    names = variables(tree)
    if allowed is not None:
        unknown = sorted(names - set(allowed) - set(CONSTANTS))
        if unknown:
            usable = "、".join(sorted(allowed)) or "（无）"
            return None, f"不认识变量「{'、'.join(unknown)}」。这里能用的是：{usable}"
    return Compiled(str(text), tree, frozenset(names), _build(tree)), ""


def evaluate(text: Any, env: dict[str, float]) -> float | None:
    """One-shot parse + evaluate (``None`` on any problem)."""
    compiled, _error = compile_expr(text)
    return compiled(env) if compiled is not None else None


# ---------------------------------------------------------------------------
# LaTeX
# ---------------------------------------------------------------------------

_PREC: Final[dict[str, int]] = {"+": 1, "-": 1, "*": 2, "/": 2, "^": 4}
_GREEK: Final[frozenset[str]] = frozenset(
    "alpha beta gamma delta epsilon zeta eta theta lambda mu nu xi rho sigma tau phi chi psi "
    "omega pi Delta Theta Lambda Phi Omega".split()
)


def _name_tex(name: str) -> str:
    base, _, sub = name.partition("_")
    head = f"\\{base}" if base in _GREEK else base if len(base) == 1 else f"\\mathrm{{{base}}}"
    if sub:
        sub_tex = f"\\{sub}" if sub in _GREEK else sub
        return f"{head}_{{{sub_tex}}}"
    return head


def _num_tex(value: float) -> str:
    if value == math.pi:
        return "\\pi"
    if value == math.e:
        return "e"
    if float(value).is_integer() and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.10g}"


def _prec(tree: Node) -> int:
    if tree[0] == "bin":
        return _PREC[tree[1]]
    if tree[0] == "neg":
        return 3
    return 5


def to_latex(tree: Node) -> str:
    """Render the tree as LaTeX for a live preview (KaTeX)."""
    kind = tree[0]
    if kind == "num":
        return _num_tex(tree[1])
    if kind == "var":
        return "e" if tree[1] == "e" else _name_tex(tree[1])
    if kind == "neg":
        inner = to_latex(tree[1])
        return f"-\\left({inner}\\right)" if _prec(tree[1]) < 3 else f"-{inner}"
    if kind == "call":
        args = ", ".join(to_latex(a) for a in tree[2])
        if tree[1] == "sqrt":
            return f"\\sqrt{{{args}}}"
        if tree[1] == "abs":
            return f"\\left|{args}\\right|"
        if tree[1] in ("sin", "cos", "tan", "exp", "log", "min", "max"):
            fn = "\\ln" if tree[1] == "log" else f"\\{tree[1]}"
            return f"{fn}\\left({args}\\right)"
        return f"\\operatorname{{{tree[1]}}}\\left({args}\\right)"
    op, a, b = tree[1], tree[2], tree[3]
    if op == "/":
        return f"\\frac{{{to_latex(a)}}}{{{to_latex(b)}}}"
    if op == "^":
        base = to_latex(a)
        if _prec(a) <= 4:
            base = f"\\left({base}\\right)"
        return f"{{{base}}}^{{{to_latex(b)}}}"
    left = to_latex(a)
    right = to_latex(b)
    if _prec(a) < _PREC[op]:
        left = f"\\left({left}\\right)"
    if _prec(b) < _PREC[op] or (_prec(b) == _PREC[op] and op == "-"):
        right = f"\\left({right}\\right)"
    sym = {"+": "+", "-": "-", "*": "\\cdot "}[op]
    return f"{left}{sym}{right}"


def language_summary() -> str:
    """What authors and the studio AI may write, in Chinese."""
    fns = " ".join(FUNCTIONS)
    return (
        "表达式语言：数字、变量名（字母开头）、+ - * / ^、括号；"
        f"函数 {fns}（log 是自然对数，clamp(x,下限,上限)）；常量 pi e。"
        "乘号不能省；不能写等号；最长 300 字符。"
    )

