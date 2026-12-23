r"""Whitelist LaTeX -> sympy conversion (V-H1: never sympify/eval user input).

A recursive-descent parser over a CLOSED grammar: numbers, single-letter
variables, a fixed Greek/function table, ``+ - * / ^``, ``\\frac``, ``\\sqrt``,
parentheses and ``|...|``; since v3.5.0 also subscripts, primes, derivatives,
integrals, limits and sums. Anything outside the grammar raises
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

__all__ = [
    "MAX_LATEX_LEN",
    "WhitelistError",
    "free_symbols_of",
    "function_names",
    "latex_to_sympy",
    "split_relation",
]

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
    "cot": sp.cot,
    "sec": sp.sec,
    "csc": sp.csc,
    "arcsin": sp.asin,
    "arccos": sp.acos,
    "arctan": sp.atan,
    "arccot": sp.acot,
    "sinh": sp.sinh,
    "cosh": sp.cosh,
    "tanh": sp.tanh,
    "ln": sp.log,
    "log": sp.log,
    "exp": sp.exp,
}

#: Spelling variants of the same letter.
_GREEK_ALIASES: Final[dict[str, str]] = {
    "varphi": "phi",
    "varepsilon": "epsilon",
    "vartheta": "theta",
    "varrho": "rho",
    "varsigma": "sigma",
}

#: Letters that MAY be function names (``f(x)``). Whether they are is decided
#: per comparison by :func:`function_names`: in ``mg(H-h)`` the g is a factor.
_FUNCTION_LETTERS: Final[str] = "fghFG"

#: Run-together words that hide a function name (``sinx``): never split those.
_HIDDEN_NAMES: Final[tuple[str, ...]] = ("sin", "cos", "tan", "ln", "log", "exp", "lim", "pi")

#: ``xy`` is x times y; anything longer is a word, not a product.
_MAX_PRODUCT_WORD: Final[int] = 4

#: Two-letter arguments that read as one phase: ``\\sin \\omega t``, ``\\sin nx``.
_COEFFICIENT_NAMES: Final[frozenset[str]] = frozenset({"omega", "n", "k", "m", "a", "b"})
_VARIABLE_NAMES: Final[frozenset[str]] = frozenset({"x", "t", "y", "u", "theta", "phi", "pi"})

_CONSTANTS: Final[dict[str, sp.Expr]] = {"pi": sp.pi, "e": sp.E}

#: Commands that are pure typesetting and may be silently dropped.
_DROP_COMMANDS: Final[frozenset[str]] = frozenset({"displaystyle", "textstyle", "quad", "qquad"})

#: Typesetting wrappers removed before parsing. The look-ahead matters:
#: ``\\left`` must not eat the head of ``\\leftarrow``, nor ``\\cdot`` of ``\\cdots``.
_SIZING_RE: Final[re.Pattern[str]] = re.compile(
    r"\\(?:left|right|big|Big|bigg|Bigg|bigl|bigr|limits|nolimits)(?![a-zA-Z])"
)
_SPACING_RE: Final[re.Pattern[str]] = re.compile(r"\\[,;:! ]|~")

_NUMBER_RE: Final[re.Pattern[str]] = re.compile(r"\d+(?:\.\d+)?")
_NAME_RE: Final[re.Pattern[str]] = re.compile(r"[a-zA-Z]+")
_D: Final[str] = r"(?:\\(?:mathrm|text|rm)\s*\{\s*d\s*\}|\\mathrm\s+d|d)"
#: ``dx`` closing an integral.
_DIFFERENTIAL_RE: Final[re.Pattern[str]] = re.compile(
    _D + r"\s*(\\[a-zA-Z]+|[a-zA-Z])(?![a-zA-Z])"
)
#: ``\\frac{dy}{dx}`` and ``\\frac{d}{dx}`` (first order only).
_LEIBNIZ_RE: Final[re.Pattern[str]] = re.compile(
    r"\s*\{\s*" + _D + r"\s*([a-zA-Z]?)\s*\}\s*\{\s*" + _D + r"\s*([a-zA-Z])\s*\}"
)
_PRIME_RE: Final[re.Pattern[str]] = re.compile(r"'+|\^\s*\{\s*((?:\\prime\s*)+)\}|\^\s*\\prime")
_SUBSCRIPT_RE: Final[re.Pattern[str]] = re.compile(
    r"\s*_\s*(?:\{\s*([A-Za-z0-9+\-, ]{1,12})\s*\}|([A-Za-z0-9]))"
)


def _upright(match: re.Match[str]) -> str:
    name = match.group(1)
    return f"\\{name} " if name in _FUNCS else match.group(0)


def _strip_wrappers(text: str) -> str:
    """Remove math delimiters and typesetting-only commands."""
    text = text.strip()
    for wrapper in ("$$", "$", "\\(", "\\)", "\\[", "\\]"):
        if text.startswith(wrapper):
            text = text[len(wrapper) :]
        if text.endswith(wrapper):
            text = text[: -len(wrapper)]
    text = _SPACING_RE.sub(" ", _SIZING_RE.sub("", text))
    text = re.sub(r"\\[dt]frac(?![a-zA-Z])", r"\\frac", text)
    text = re.sub(r"\\(?:cdot|times)(?![a-zA-Z])", "*", text)
    text = re.sub(r"\\div(?![a-zA-Z])", "/", text)
    text = re.sub(r"\\[lr]vert(?![a-zA-Z])", "|", text)
    # Upright e and upright function names are the same objects.
    text = re.sub(r"\\mathrm\s*(?:\{\s*e\s*\}|\s+e(?![a-zA-Z]))", " e ", text)
    text = re.sub(r"\\(?:operatorname|mathrm)\s*\{\s*([a-z]{2,6})\s*\}", _upright, text)
    return text.strip()


_RELATIONS: Final[tuple[tuple[str, str], ...]] = (
    ("\\leqslant", "<="),
    ("\\geqslant", ">="),
    ("\\leq", "<="),
    ("\\geq", ">="),
    ("\\le", "<="),
    ("\\ge", ">="),
    ("\\lt", "<"),
    ("\\gt", ">"),
    ("=", "="),
    ("<", "<"),
    (">", ">"),
)


def split_relation(latex: str) -> tuple[list[str], list[str]]:
    r"""Split ``A = B \\leq C`` at its top-level relation signs.

    Purely textual: every side still has to pass :func:`latex_to_sympy`.
    Signs inside braces belong to a sub-expression (``\\sum_{n=1}``).

    Args:
        latex: one step as written.

    Returns:
        tuple[list[str], list[str]]: the sides and the operators between them;
        a plain expression yields one side and no operator.

    Raises:
        WhitelistError: a side is empty, or there are too many sides.
    """
    text = _strip_wrappers(latex).rstrip("。.，, ")
    sides: list[str] = []
    ops: list[str] = []
    depth = start = pos = 0
    while pos < len(text):
        ch = text[pos]
        depth += (ch == "{") - (ch == "}")
        if depth == 0:
            hit = next(
                (
                    (token, op)
                    for token, op in _RELATIONS
                    if text.startswith(token, pos)
                    and not (token[0] == "\\" and text[pos + len(token) :][:1].isalpha())
                ),
                None,
            )
            if hit is not None:
                sides.append(text[start:pos].strip())
                ops.append(hit[1])
                pos += len(hit[0])
                start = pos
                continue
        pos += 1
    sides.append(text[start:].strip())
    if len(sides) > 1 and (len(sides) > 8 or not all(sides)):
        raise WhitelistError("malformed relation")
    return sides, ops


def function_names(*latex: str) -> frozenset[str]:
    """Letters used ONLY as ``f(...)`` across everything being compared.

    One bare occurrence (``mgH``) proves the letter is a quantity, so
    ``mg(H-h)`` keeps meaning a product.

    Args:
        latex: every expression taking part in one comparison.

    Returns:
        frozenset[str]: letters to read as undefined functions.
    """
    text = " ; ".join(_strip_wrappers(item) for item in latex)
    text = re.sub(r"\\[a-zA-Z]+", ";", re.sub(r"\^\s*\{\s*(?:\\prime\s*)+\}", "'", text))
    names = set()
    for letter in _FUNCTION_LETTERS:
        uses = re.findall(rf"{letter}('*\s*\(|)", text)
        if uses and all(uses):
            names.add(letter)
    return frozenset(names)


class _Parser:
    """Recursive-descent parser over the closed grammar."""

    def __init__(self, text: str, functions: frozenset[str] = frozenset()) -> None:
        self.text = text
        self.pos = 0
        self.depth = 0
        self.functions = functions
        #: One entry per open integral: its variable once ``dx`` was read.
        self.integrals: list[sp.Symbol | None] = []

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
                if self._differential_ahead():
                    return left
                if ch and (ch.isalnum() or ch in "\\([") and not self._closing_ahead():
                    left = left * self._unary()
                else:
                    return left

    def _differential_ahead(self) -> re.Match[str] | None:
        if not self.integrals or self.integrals[-1] is not None:
            return None
        self._skip_ws()
        return _DIFFERENTIAL_RE.match(self.text, self.pos)

    def _closing_ahead(self) -> bool:
        return self.text.startswith("\\}", self.pos)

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
        exponent = None
        if self._eat("^"):  # \\sin^2 x
            exponent = self._group()
            if exponent == -1:
                raise WhitelistError("inverse-function notation is ambiguous")
        self._skip_ws()
        if self._peek() in ("(", "{", "[", "|"):
            value = func(self._atom())  # type: ignore[operator]
            if exponent is None and self._eat("^"):
                exponent = self._group()
        else:
            value = func(self._bare_argument())  # type: ignore[operator]
        return value if exponent is None else value**exponent

    def _bare_argument(self) -> sp.Expr:
        r"""Argument written without parentheses: ``\\sin 2x``, ``\\ln x^2``.

        Numbers bind to the variable that follows. Two or more letters are
        only accepted as coefficient + variable (``\\sin \\omega t``): whether
        ``\\sin x y`` means sin(xy) is a guess, and a guess can fail a student.
        """
        factors: list[sp.Expr] = []
        letters: list[sp.Expr] = []
        while True:
            self._skip_ws()
            ch = self._peek()
            if not (ch and (ch.isalnum() or ch == "\\")) or self._differential_ahead():
                break
            if ch == "\\" or ch.isalpha():
                name_at = self.pos + (ch == "\\")
                match = _NAME_RE.match(self.text, name_at)
                if match and match.group(0) in {*_FUNCS, "int", "sum", "lim", "lg"}:
                    break
            factor = self._power()
            factors.append(factor)
            if factor.free_symbols or factor.has(sp.E):
                letters.append(factor)
        if not factors:
            raise WhitelistError("function without argument")
        if len(letters) > 1:
            names = [str(item) for item in letters]
            head = names[0] in _COEFFICIENT_NAMES
            if len(letters) > 2 or not head or names[1] not in _VARIABLE_NAMES:
                raise WhitelistError("ambiguous function argument")
        return sp.Mul(*factors)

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
        if ch == "[":
            self.pos += 1
            self._enter()
            expr = self._sum()
            self._expect("]")
            self.depth -= 1
            return expr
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
            name = match.group(0)
            if name in _FUNCS or name in _CONSTANTS:
                self.pos = match.end()
                if name in _FUNCS:
                    return self._apply_func(_FUNCS[name])
                return _CONSTANTS[name]
            if len(name) > _MAX_PRODUCT_WORD or any(hid in name for hid in _HIDDEN_NAMES):
                # A long or function-like word is NOT a product of letters:
                # that would invent semantics. Degrade.
                raise WhitelistError(f"unknown identifier {name!r}")
            self.pos += 1  # xy = x*y: one letter now, the rest multiplies in
            return self._letter(ch)
        raise WhitelistError(f"unexpected character {ch!r}")

    def _letter(self, name: str) -> sp.Expr:
        """A letter with its subscript, primes and, for functions, argument."""
        subscript = _SUBSCRIPT_RE.match(self.text, self.pos)
        if subscript:
            self.pos = subscript.end()
            index = (subscript.group(1) or subscript.group(2)).replace(" ", "")
            name = f"{name}_{index}"
        primes = 0
        mark = _PRIME_RE.match(self.text, self.pos)
        if mark:
            self.pos = mark.end()
            primes = mark.group(0).count("'") or mark.group(0).count("prime")
        if name in self.functions:
            self._skip_ws()
            if self._peek() != "(":
                raise WhitelistError("function without argument")
            return sp.Function(name + "'" * primes)(self._atom())
        if primes:
            return sp.Symbol(name + "'" * primes, real=True)
        if name in _CONSTANTS:
            return _CONSTANTS[name]
        return sp.Symbol(name, real=True)

    def _bound(self) -> sp.Expr:
        r"""One TeX argument: a braced group or a single character (``\frac12``)."""
        self._skip_ws()
        ch = self._peek()
        if ch.isalnum():  # \\int_0^1x: only one character belongs to the bound
            self.pos += 1
            return sp.Integer(ch) if ch.isdigit() else self._letter(ch)
        return self._group()

    def _bounds(self) -> tuple[sp.Expr | None, sp.Expr | None]:
        low = high = None
        for _ in range(2):
            if low is None and self._eat("_"):
                low = self._bound()
            elif high is None and self._eat("^"):
                high = self._bound()
        if (low is None) != (high is None):
            raise WhitelistError("one-sided bounds")
        return low, high

    def _integral(self) -> sp.Expr:
        # Bounds are outside the integrand: a "d" there is a plain letter.
        self.integrals.append(sp.Symbol("_"))
        low, high = self._bounds()
        self.integrals[-1] = None
        self._enter()
        body = sp.Integer(1) if self._differential_ahead() else self._sum()
        tail = self._differential_ahead()
        if tail:
            self.pos = tail.end()
            self.integrals[-1] = self._variable(tail.group(1))
        self.depth -= 1
        var = self.integrals.pop()
        if var is None:
            raise WhitelistError("integral without differential")
        return sp.Integral(body, var if low is None else (var, low, high))

    def _variable(self, token: str) -> sp.Symbol:
        name = token.lstrip("\\")
        if token.startswith("\\"):
            name = _GREEK_ALIASES.get(name, name)
            if name not in _GREEK:
                raise WhitelistError("not a variable")
            return _GREEK[name]
        return sp.Symbol(name, real=True)

    def _limit(self) -> sp.Expr:
        self._expect("_")
        self._expect("{")
        var = self._atom()
        if not isinstance(var, sp.Symbol) or not (self._eat("\\to") or self._eat("\\rightarrow")):
            raise WhitelistError("malformed limit")
        point = self._sum()
        side = "+-"
        if self._eat("^"):
            braced = self._eat("{")
            side = "+" if self._eat("+") else "-" if self._eat("-") else ""
            if not side or (braced and not self._eat("}")):
                raise WhitelistError("malformed limit side")
        self._expect("}")
        return sp.Limit(self._product(), var, point, side)

    def _summation(self) -> sp.Expr:
        self._expect("_")
        self._expect("{")
        var = self._atom()
        if not isinstance(var, sp.Symbol):
            raise WhitelistError("malformed sum")
        self._expect("=")
        low = self._sum()
        self._expect("}")
        self._expect("^")
        return sp.Sum(self._product_after(self._bound()), (var, low, self._last_bound))

    def _product_after(self, bound: sp.Expr) -> sp.Expr:
        self._last_bound = bound
        return self._product()

    def _fraction(self) -> sp.Expr:
        leibniz = _LEIBNIZ_RE.match(self.text, self.pos)
        if leibniz and not self.integrals:
            self.pos = leibniz.end()
            top, var = leibniz.group(1), leibniz.group(2)
            if top:
                name = f"{top}'" if var == "x" else f"d{top}/d{var}"
                return sp.Symbol(name, real=True)
            body = self._product()
            symbol = sp.Symbol(var, real=True)
            if {str(s) for s in body.free_symbols} & {"y", "u", "v", "z"} - {var}:
                raise WhitelistError("derivative of a dependent variable")
            return sp.Derivative(body, symbol).doit()
        if self.integrals and self.integrals[-1] is None:
            numerator = self._integrand_numerator()
        else:
            numerator = self._bound()
        denominator = self._bound()
        return numerator / denominator

    def _integrand_numerator(self) -> sp.Expr:
        r"""``\\int \\frac{dx}{x}``: the differential may sit in the numerator."""
        if not self._eat("{"):
            return self._bound()
        self._enter()
        value = sp.Integer(1) if self._differential_ahead() else self._sum()
        tail = self._differential_ahead()
        if tail:
            self.pos = tail.end()
            self.integrals[-1] = self._variable(tail.group(1))
        self._expect("}")
        self.depth -= 1
        return value

    def _command(self) -> sp.Expr:
        self.pos += 1  # consume backslash
        if self._eat("{"):
            self._enter()
            expr = self._sum()
            self._expect("\\}")
            self.depth -= 1
            return expr
        match = _NAME_RE.match(self.text, self.pos)
        if match is None:
            # Escaped punctuation like \{ \} \% -- not in the grammar.
            raise WhitelistError("unsupported escape")
        name = match.group(0)
        self.pos = match.end()
        if name in _DROP_COMMANDS:
            return self._atom()
        if name == "frac":
            return self._fraction()
        if name == "int":
            return self._integral()
        if name == "lim":
            return self._limit()
        if name == "sum":
            return self._summation()
        if name == "infty":
            return sp.oo
        if name in ("log", "lg"):
            base = sp.Integer(10) if name == "lg" else None
            if name == "log" and self._eat("_"):
                base = self._bound()
            if base is not None:
                return self._apply_func(lambda arg: sp.log(arg) / sp.log(base))
        name = _GREEK_ALIASES.get(name, name)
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
            return sp.sqrt(self._bound())
        if name in _GREEK:
            return self._letter(name)
        if name in _CONSTANTS:
            return _CONSTANTS[name]
        if name in _FUNCS:
            return self._apply_func(_FUNCS[name])
        raise WhitelistError(f"unknown command \\{name}")


def latex_to_sympy(latex: str, functions: frozenset[str] = frozenset()) -> sp.Expr:
    """Convert a whitelisted LaTeX expression to a sympy expression.

    Args:
        latex: user-supplied step expression (LaTeX subset), no relation sign.
        functions: letters to read as undefined functions, from
            :func:`function_names`; every other letter is a quantity.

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
    return _Parser(cleaned, functions).parse()


def free_symbols_of(expr: sp.Expr) -> list[sp.Symbol]:
    """Free symbols of a converted expression (for numeric sampling).

    Args:
        expr: a sympy expression produced by :func:`latex_to_sympy`.

    Returns:
        list[sp.Symbol]: sorted free symbols.
    """
    return sorted(expr.free_symbols, key=lambda s: str(s))
