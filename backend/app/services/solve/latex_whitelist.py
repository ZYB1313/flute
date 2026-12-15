r"""Whitelist LaTeX -> sympy conversion (V-H1: never sympify/eval user input).

A recursive-descent parser over a CLOSED grammar: numbers, single-letter
variables, a fixed Greek/function table, ``+ - * / ^``, ``\\frac``, ``\\sqrt``,
parentheses and ``|...|``. Anything outside the grammar raises
:class:`WhitelistError` and the caller degrades to ``uncertain`` (V-D2) --
it never falls back to a general parser, because ``sympify`` on user text
is an arbitrary-code-execution surface (``__import__`` etc.).

The output is a sympy expression built ONLY from constructors this module
calls itself; user text never reaches ``eval``, ``sympify`` or ``parse_expr``.
"""

from __future__ import annotations

import re
from typing import Final

import sympy as sp  # type: ignore[import-untyped]  # sympy ships no stubs / py.typed

__all__ = ["MAX_LATEX_LEN", "WhitelistError", "free_symbols_of", "latex_to_sympy"]

#: Hard input ceiling (V-E1). A step expression longer than this is not a
#: step expression; degrade instead of parsing.
MAX_LATEX_LEN: Final[int] = 2000

#: Depth ceiling for nested groups/fractions -- bounds parser recursion.
_MAX_DEPTH: Final[int] = 24


class WhitelistError(ValueError):
    """Input is outside the closed grammar (caller degrades to uncertain)."""


_GREEK: Final[dict[str, sp.Symbol]] = {
    name: sp.Symbol(name, real=True)
    for name in (
        "alpha",
        "beta",
        "gamma",
        "delta",
        "epsilon",
        "zeta",
        "eta",
        "theta",
        "iota",
        "kappa",
        "lambda",
        "mu",
        "nu",
        "xi",
        "rho",
        "sigma",
        "tau",
        "upsilon",
        "phi",
        "chi",
        "psi",
        "omega",
        "Gamma",
        "Delta",
        "Theta",
        "Lambda",
        "Xi",
        "Pi",
        "Sigma",
        "Phi",
        "Psi",
        "Omega",
    )
}

_FUNCS: Final[dict[str, object]] = {
    "sin": sp.sin,
    "cos": sp.cos,
    "tan": sp.tan,
    "arcsin": sp.asin,
    "arccos": sp.acos,
    "arctan": sp.atan,
    "sinh": sp.sinh,
    "cosh": sp.cosh,
    "tanh": sp.tanh,
    "ln": sp.log,
    "log": sp.log,
    "exp": sp.exp,
}

_CONSTANTS: Final[dict[str, sp.Expr]] = {"pi": sp.pi, "e": sp.E}

#: Commands that are pure typesetting and may be silently dropped.
_DROP_COMMANDS: Final[frozenset[str]] = frozenset(
    {"left", "right", "displaystyle", "textstyle", ",", ";", "!", "quad", "qquad", " "}
)

_NUMBER_RE: Final[re.Pattern[str]] = re.compile(r"\d+(?:\.\d+)?")
_NAME_RE: Final[re.Pattern[str]] = re.compile(r"[a-zA-Z]+")


def _strip_wrappers(text: str) -> str:
    """Remove math delimiters and typesetting-only commands."""
    text = text.strip()
    for wrapper in ("$$", "$", "\\(", "\\)", "\\[", "\\]"):
        if text.startswith(wrapper):
            text = text[len(wrapper) :]
        if text.endswith(wrapper):
            text = text[: -len(wrapper)]
    text = text.replace("\\dfrac", "\\frac").replace("\\tfrac", "\\frac")
    text = text.replace("\\cdot", "*").replace("\\times", "*")
    text = text.replace("\\div", "/")
    return text.strip()


class _Parser:
    """Recursive-descent parser over the closed grammar."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0
        self.depth = 0

    # -- low-level helpers -------------------------------------------------

    def _peek(self) -> str:
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def _skip_ws(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos] in " \t\r\n":
            self.pos += 1

    def _eat(self, token: str) -> bool:
        self._skip_ws()
        if self.text.startswith(token, self.pos):
            self.pos += len(token)
            return True
        return False

    def _expect(self, token: str) -> None:
        if not self._eat(token):
            raise WhitelistError(f"expected {token!r} at {self.pos}")

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > _MAX_DEPTH:
            raise WhitelistError("expression nested too deeply")

    def _group(self) -> sp.Expr:
        """Parse a ``{...}`` group or a single atom (frac/sqrt argument)."""
        self._skip_ws()
        if self._eat("{"):
            self._enter()
            expr = self._sum()
            self._expect("}")
            self.depth -= 1
            return expr
        return self._unary()

    # -- grammar -----------------------------------------------------------

    def parse(self) -> sp.Expr:
        expr = self._sum()
        self._skip_ws()
        if self.pos != len(self.text):
            raise WhitelistError(f"trailing input at {self.pos}")
        return expr

    def _sum(self) -> sp.Expr:
        left = self._product()
        while True:
            if self._eat("+"):
                left = left + self._product()
            elif self._eat("-"):
                left = left - self._product()
            else:
                return left

    def _product(self) -> sp.Expr:
        left = self._unary()
        while True:
            if self._eat("*"):
                left = left * self._unary()
            elif self._eat("/"):
                right = self._unary()
                left = left / right
            else:
                self._skip_ws()
                ch = self._peek()
                # Implicit multiplication: 2x, x y, 2\frac{...}, (a)(b).
                if ch and (ch.isalnum() or ch in "\\("):
                    left = left * self._unary()
                else:
                    return left

    def _unary(self) -> sp.Expr:
        if self._eat("-"):
            return -self._unary()
        if self._eat("+"):
            return self._unary()
        return self._power()

    def _power(self) -> sp.Expr:
        base = self._atom()
        if self._eat("^"):
            exponent = self._group()
            # v2.1.1（需求9）：巨幂（如 2^{999999}）会让 sympy 构造/化简
            # 失控——数值指数绝对值超 512 按白名单外降级 uncertain。
            if exponent.is_number and abs(complex(exponent)) > 512:
                raise WhitelistError("exponent too large")
            return base**exponent
        return base

    def _apply_func(self, func: object) -> sp.Expr:
        r"""Apply a function, letting a following '^' power the RESULT.

        ``\\sin(x)^2`` parses as ``(sin(x))^2`` -- the exponent belongs to
        the function value, not to the argument. The argument is therefore
        taken as a single ATOM (braced group or parenthesised expression);
        descending through ``_power`` here would let the argument steal the
        trailing ``^2`` and silently turn the identity into ``sin(x^2)``.
        """
        value = func(self._atom())  # type: ignore[operator]
        if self._eat("^"):
            exponent = self._group()
            return value**exponent
        return value

    def _atom(self) -> sp.Expr:
        self._skip_ws()
        ch = self._peek()
        if not ch:
            raise WhitelistError("unexpected end of expression")
        if ch == "(":
            self.pos += 1
            self._enter()
            expr = self._sum()
            self._expect(")")
            self.depth -= 1
            return expr
        if ch == "|":
            self.pos += 1
            self._enter()
            expr = self._sum()
            self._expect("|")
            self.depth -= 1
            return sp.Abs(expr)
        if ch == "{":
            return self._group()
        if ch == "\\":
            return self._command()
        if ch.isdigit():
            match = _NUMBER_RE.match(self.text, self.pos)
            assert match is not None
            self.pos = match.end()
            return sp.Rational(match.group(0))
        if ch.isalpha():
            match = _NAME_RE.match(self.text, self.pos)
            assert match is not None
            self.pos = match.end()
            name = match.group(0)
            if name in _CONSTANTS:
                return _CONSTANTS[name]
            if name in _FUNCS:
                return self._apply_func(_FUNCS[name])
            if len(name) == 1:
                return sp.Symbol(name, real=True)
            # Multi-letter unknown names are NOT silently split into a
            # product of letters: that would invent semantics. Degrade.
            raise WhitelistError(f"unknown identifier {name!r}")
        raise WhitelistError(f"unexpected character {ch!r}")

    def _command(self) -> sp.Expr:
        self.pos += 1  # consume backslash
        match = _NAME_RE.match(self.text, self.pos)
        if match is None:
            # Escaped punctuation like \{ \} \% -- not in the grammar.
            raise WhitelistError("unsupported escape")
        name = match.group(0)
        self.pos = match.end()
        if name in _DROP_COMMANDS:
            return self._atom()
        if name == "frac":
            numerator = self._group()
            denominator = self._group()
            return numerator / denominator
        if name == "sqrt":
            self._skip_ws()
            if self._eat("["):
                self._enter()
                degree = self._sum()
                self._expect("]")
                self.depth -= 1
                if degree == 0:
                    # v2.1.1（需求9）：0 次根号无意义，且 1/0 会在父进程
                    # 抛 ZeroDivisionError 冒成 500——按白名单外降级。
                    raise WhitelistError("zero root degree")
                radicand = self._group()
                return radicand ** (sp.Rational(1) / degree)
            return sp.sqrt(self._group())
        if name in _GREEK:
            return _GREEK[name]
        if name in _CONSTANTS:
            return _CONSTANTS[name]
        if name in _FUNCS:
            return self._apply_func(_FUNCS[name])
        raise WhitelistError(f"unknown command \\{name}")


def latex_to_sympy(latex: str) -> sp.Expr:
    """Convert a whitelisted LaTeX expression to a sympy expression.

    Args:
        latex: user-supplied step expression (LaTeX subset).

    Returns:
        sp.Expr: expression built only from safe constructors.

    Raises:
        WhitelistError: input too long, outside the grammar, or malformed.
            The caller MUST degrade to ``uncertain`` -- never retry with a
            general parser.
    """
    if not isinstance(latex, str) or len(latex) > MAX_LATEX_LEN:
        raise WhitelistError("input missing or too long")
    cleaned = _strip_wrappers(latex)
    if not cleaned:
        raise WhitelistError("empty expression")
    return _Parser(cleaned).parse()


def free_symbols_of(expr: sp.Expr) -> list[sp.Symbol]:
    """Free symbols of a converted expression (for numeric sampling).

    Args:
        expr: a sympy expression produced by :func:`latex_to_sympy`.

    Returns:
        list[sp.Symbol]: sorted free symbols.
    """
    return sorted(expr.free_symbols, key=lambda s: str(s))
