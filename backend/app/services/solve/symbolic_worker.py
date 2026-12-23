"""Disposable subprocess entry for symbolic step checking (V-E1 / V-H1).

Protocol: ONE JSON object on stdin -> ONE JSON object on stdout.

    stdin:  {"left": "<latex>", "right": "<latex>", "samples": 12, "seed": 7}
    stdout: {"verdict": "correct|incorrect|uncertain", "reason": "<code>"}

Why a subprocess: sympy simplification is unbounded CPU/memory on adversarial
input. The API worker (single uvicorn process on a 2GB box) must never run it
in-process. The parent enforces a wall-clock timeout; this process additionally
caps its own address space (Linux RLIMIT_AS) so a runaway simplification dies
here instead of eating the box.

User input reaches sympy ONLY through latex_whitelist (closed grammar).
This module never calls sympify/parse_expr/eval on user text.
"""

from __future__ import annotations

import itertools
import json
import random
import sys
from typing import Any


def _cap_memory() -> None:
    """Cap address space at 256MB on Linux (no-op elsewhere)."""
    try:
        if sys.platform == "linux":
            import resource

            limit = 256 * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except (ImportError, ValueError, OSError):
        # Windows has no RLIMIT_AS; the parent's wall-clock timeout is the
        # backstop there. Never fatal.
        pass


def _numeric_agree(
    left: Any, right: Any, symbols: list[Any], samples: int, rng: random.Random
) -> str:
    """Cross-check two expressions by random numeric sampling.

    Returns ``correct`` / ``incorrect`` / ``uncertain``. A sample where either
    side is undefined (division by zero, log of nonpositive, ...) is skipped;
    too few usable samples degrades to uncertain rather than guessing.
    """
    usable = 0
    for _ in range(samples * 3):
        if usable >= samples:
            break
        point = {sym: rng.uniform(-4.0, 4.0) for sym in symbols}
        try:
            lv = complex(left.evalf(subs=point, maxn=40))
            rv = complex(right.evalf(subs=point, maxn=40))
        except (TypeError, ValueError, ZeroDivisionError, AttributeError):
            continue
        # An undefined sample (oo / NaN / un-evaluated) is NOT a
        # counterexample -- skip it, or a true identity gets framed.
        if any(
            part != part or part in (float("inf"), float("-inf"))
            for part in (lv.real, lv.imag, rv.real, rv.imag)
        ):
            continue
        if not (abs(lv) < 1e12 and abs(rv) < 1e12):
            continue
        usable += 1
        scale = max(1.0, abs(lv), abs(rv))
        if abs(lv - rv) > 1e-6 * scale:
            return "incorrect"
    if usable < max(3, samples // 2):
        return "uncertain"
    return "correct"


def _heavy(expr: Any) -> bool:
    """Contains an operator that simplify should not be let loose on."""
    import sympy as sp  # type: ignore[import-untyped]

    return bool(expr.has(sp.Integral, sp.Sum, sp.Limit))


def _stand_in(name: str, arg: Any) -> Any:
    """A concrete smooth function for ``f``; ``f'`` is its true derivative."""
    import sympy as sp

    base = name.rstrip("'")
    seed = sp.Rational(sum(ord(ch) for ch in base) % 17 + 3, 10)
    t = sp.Symbol("_t", real=True)
    body = sp.sin(seed * t) + seed * t**2 / 5 + sp.exp(t / 7)
    return sp.diff(body, t, len(name) - len(base)).subs(t, arg)


def _prepare(expr: Any) -> Any:
    """Make an expression evaluable: concrete functions, resolved limits/sums."""
    import sympy as sp
    from sympy.core.function import AppliedUndef  # type: ignore[import-untyped]

    expr = expr.replace(
        lambda e: isinstance(e, AppliedUndef), lambda e: _stand_in(e.func.__name__, e.args[0])
    )
    return expr.replace(lambda e: isinstance(e, sp.Limit | sp.Sum), lambda e: e.doit())


def _has_undefined(*exprs: Any) -> bool:
    from sympy.core.function import AppliedUndef

    return any(expr.atoms(AppliedUndef) for expr in exprs)


def _indefinite_variables(expr: Any) -> set[Any]:
    import sympy as sp

    return {i.limits[0][0] for i in expr.atoms(sp.Integral) if len(i.limits[0]) == 1}


def compare(left: Any, right: Any, samples: int, rng: random.Random) -> tuple[str, str]:
    """Decide whether two expressions are equal; ``(verdict, reason)``.

    Indefinite integrals are compared by derivative, so the integration
    constant never decides a verdict.
    """
    import sympy as sp

    if left == right:
        return "correct", "identical"
    opaque = _has_undefined(left, right)
    variables = _indefinite_variables(left) | _indefinite_variables(right)
    if len(variables) > 1:
        return "uncertain", "many_variables"
    left, right = _prepare(left), _prepare(right)
    if variables:
        var = variables.pop()
        left, right = sp.diff(left, var), sp.diff(right, var)
    heavy = _heavy(left) or _heavy(right)
    if not heavy and not opaque:
        try:
            diff = sp.simplify(left - right)
            if diff == 0:
                return "correct", "symbolic"
            if diff.is_number and diff.is_zero is False:
                return "incorrect", "symbolic"
        except (TypeError, ValueError, RecursionError, NotImplementedError):
            pass
    symbols = sorted(left.free_symbols | right.free_symbols, key=str)
    verdict = _numeric_agree(left, right, symbols, 4 if heavy else samples, rng)
    if verdict == "incorrect" and heavy and (left.has(sp.oo) or right.has(sp.oo)):
        # Improper quadrature can be silently wrong: never fail a student on it.
        return "uncertain", "improper"
    return verdict, "numeric"


def _ratio(left: Any, right: Any, rng: random.Random) -> float | None:
    """Constant nonzero ``left/right`` over random points, else None."""
    left, right = _prepare(left), _prepare(right)
    symbols = sorted(left.free_symbols | right.free_symbols, key=str)
    ratios: list[complex] = []
    for _ in range(24):
        if len(ratios) >= 8:
            break
        point = {sym: rng.uniform(-4.0, 4.0) for sym in symbols}
        try:
            lv, rv = complex(left.evalf(subs=point)), complex(right.evalf(subs=point))
            value = lv / rv
        except (TypeError, ValueError, ZeroDivisionError, AttributeError):
            continue
        if value != value or abs(value) in (0.0, float("inf")):
            continue
        ratios.append(value)
    if len(ratios) < 4 or abs(ratios[0].imag) > 1e-9:
        return None
    if any(abs(r - ratios[0]) > 1e-6 * max(1.0, abs(ratios[0])) for r in ratios):
        return None
    return ratios[0].real


def judge(
    left: tuple[list[Any], list[str]],
    right: tuple[list[Any], list[str]],
    samples: int,
    rng: random.Random,
) -> tuple[str, str]:
    """Judge a student's step against the reference step.

    Args:
        left: the student's sides and relation operators.
        right: the reference's sides and relation operators.
        samples: numeric sample count.
        rng: seeded generator.

    Returns:
        tuple[str, str]: verdict and reason. ``incorrect`` is reserved for
        cases where the two steps demonstrably claim different things;
        whatever is merely "not shown equal" stays ``uncertain``.
    """
    import sympy as sp

    (ls, lops), (rs, rops) = left, right
    if not lops and not rops:
        return compare(ls[0], rs[0], samples, rng)
    if not lops or not rops:  # "2x+1" against "y = 2x+1"
        single, sides, ops = (ls[0], rs, rops) if not lops else (rs[0], ls, lops)
        if set(ops) != {"="}:
            return "uncertain", "shape"
        verdict, _ = compare(single, sides[-1], samples, rng)
        return ("correct", "value") if verdict == "correct" else ("uncertain", "shape")
    if set(lops) == set(rops) == {"="}:
        # Every link of the student's own chain that is an identity must hold.
        same_end = compare(ls[-1], rs[-1], samples, rng)[0]
        same_start = compare(ls[0], rs[0], samples, rng)[0]
        if len(ls) > 2:
            middle = [compare(a, b, samples, rng)[0] for a, b in itertools.pairwise(ls[1:])]
            if "incorrect" in middle:
                return "uncertain", "chain_gap"
        if same_end == same_start == "correct":
            return "correct", "both_sides"
        reference_identity = compare(rs[0], rs[-1], samples, rng)[0] == "correct"
        if reference_identity:
            # A computation (∫… = 1/3): what counts is the value reached.
            if same_end == "correct" and compare(ls[0], ls[-1], samples, rng)[0] == "correct":
                return "correct", "value"
            if same_start == "correct" and same_end == "incorrect":
                return "incorrect", "value"
            return "uncertain", "identity"
        if compare(ls[0], ls[-1], samples, rng)[0] == "correct":
            return "uncertain", "tautology"
        if _ratio(ls[0] - ls[-1], rs[0] - rs[-1], rng) is not None:
            return "correct", "equivalent_equation"
        head = rs[0]
        solved = isinstance(head, sp.Symbol) and head not in (
            rs[-1].free_symbols | ls[-1].free_symbols
        )
        if solved and same_start == "correct" and same_end == "incorrect":
            return "incorrect", "solved_for"
        return "uncertain", "equation"
    if len(lops) == len(rops) == 1 and "=" not in (*lops, *rops):
        factor = _ratio(ls[0] - ls[1], rs[0] - rs[1], rng)
        if factor is None or ("=" in lops[0]) != ("=" in rops[0]):
            return "uncertain", "inequality"
        same_way = lops[0][0] == rops[0][0]
        if (factor > 0) == same_way:
            return "correct", "inequality"
        return "incorrect", "direction"
    return "uncertain", "shape"


def differentiate(sides: list[Any], var: Any, dependents: set[str]) -> list[Any]:
    """Differentiate each side, treating ``dependents`` as functions of ``var``."""
    import sympy as sp

    out = []
    for side in sides:
        total = sp.diff(side, var)
        for sym in side.free_symbols:
            if str(sym) in dependents:
                total += sp.diff(side, sym) * sp.Symbol(f"{sym}'", real=True)
        out.append(total)
    return out


def _install_compute_alarm(seconds: float) -> None:
    """Bound the COMPUTE phase (not interpreter/import startup).

    sympy's cold import alone costs ~2s on this box; charging it against the
    compute budget would degrade every check to uncertain. The parent's
    wall-clock timeout is the outer backstop; this alarm is the inner one.
    Linux signal.alarm; on Windows the parent timeout is the only bound.
    """
    try:
        import signal

        def _on_alarm(signum: int, frame: Any) -> None:
            raise TimeoutError("compute budget exceeded")

        if sys.platform == "linux":
            signal.signal(signal.SIGALRM, _on_alarm)
            signal.setitimer(signal.ITIMER_REAL, seconds)
    except (ImportError, AttributeError, ValueError, OSError):
        pass


def main() -> None:
    """Read one request, write one verdict. Always exits 0 on handled paths."""
    _cap_memory()
    try:
        request = json.loads(sys.stdin.read() or "{}")
        left_latex = str(request.get("left", ""))
        right_latex = str(request.get("right", ""))
        samples = int(request.get("samples", 12))
        seed = int(request.get("seed", 0))
        compute_budget = float(request.get("compute_budget", 1.0))
    except (ValueError, TypeError):
        print(json.dumps({"verdict": "uncertain", "reason": "bad_request"}))
        return

    from app.services.solve import latex_whitelist as wl

    functions = wl.function_names(left_latex, right_latex)

    def parse(latex: str, names: frozenset[str]) -> tuple[list[Any], list[str]]:
        sides, ops = wl.split_relation(latex)
        if not names:
            return [wl.latex_to_sympy(side) for side in sides], ops
        return [wl.latex_to_sympy(side, names) for side in sides], ops

    try:
        left, right = parse(left_latex, functions), parse(right_latex, functions)
    except wl.WhitelistError:
        print(json.dumps({"verdict": "uncertain", "reason": "outside_whitelist"}))
        return
    except RecursionError:
        print(json.dumps({"verdict": "uncertain", "reason": "too_deep"}))
        return

    import sympy as sp

    # Numeric cross-check sampling, not cryptography (S311).
    rng = random.Random(seed)  # noqa: S311
    _install_compute_alarm(compute_budget)
    try:
        if request.get("mode") == "derivative":
            var = sp.Symbol(str(request.get("var") or "x")[:1], real=True)
            primed = {str(s) for side in right[0] for s in side.free_symbols if str(s)[-1] == "'"}
            sides = differentiate(left[0], var, {name[:-1] for name in primed})
            left = (sides, left[1])
        verdict, reason = judge(left, right, samples, rng)
        if verdict == "incorrect" and functions:
            # "f(a+b)" may still have been meant as a product.
            plain = frozenset[str]()
            if judge(parse(left_latex, plain), parse(right_latex, plain), samples, rng)[0] == (
                "correct"
            ):
                verdict, reason = "uncertain", "function_or_product"
        print(json.dumps({"verdict": verdict, "reason": reason}))
    except TimeoutError:
        print(json.dumps({"verdict": "uncertain", "reason": "compute_timeout"}))
    except Exception:  # sympy internals: undecidable is never the student's fault
        print(json.dumps({"verdict": "uncertain", "reason": "compute_error"}))


if __name__ == "__main__":
    main()
