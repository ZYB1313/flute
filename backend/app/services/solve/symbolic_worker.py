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

    from app.services.solve.latex_whitelist import (
        WhitelistError,
        free_symbols_of,
        latex_to_sympy,
    )

    try:
        left = latex_to_sympy(left_latex)
        right = latex_to_sympy(right_latex)
    except WhitelistError:
        print(json.dumps({"verdict": "uncertain", "reason": "outside_whitelist"}))
        return
    except RecursionError:
        print(json.dumps({"verdict": "uncertain", "reason": "too_deep"}))
        return

    import sympy as sp  # type: ignore[import-untyped]  # sympy ships no stubs / py.typed

    symbols = sorted(free_symbols_of(left) + free_symbols_of(right), key=lambda s: str(s))
    symbols = list(dict.fromkeys(symbols))

    _install_compute_alarm(compute_budget)
    try:
        # Exact check first (cheap when it works); any failure falls through
        # to numeric sampling rather than guessing.
        try:
            diff = sp.simplify(left - right)
            if diff == 0:
                print(json.dumps({"verdict": "correct", "reason": "symbolic"}))
                return
            if diff.is_number and diff.is_zero is False:
                print(json.dumps({"verdict": "incorrect", "reason": "symbolic"}))
                return
        except (TypeError, ValueError, RecursionError, NotImplementedError):
            pass

        # Numeric cross-check sampling, not cryptography (S311).
        rng = random.Random(seed)  # noqa: S311
        verdict = _numeric_agree(left, right, symbols, samples, rng)
        print(json.dumps({"verdict": verdict, "reason": "numeric"}))
    except TimeoutError:
        print(json.dumps({"verdict": "uncertain", "reason": "compute_timeout"}))


if __name__ == "__main__":
    main()
