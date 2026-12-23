"""Parent-side driver for the symbolic check subprocess (V-E1 / V-D2).

The API worker NEVER imports sympy: it spawns ``symbolic_worker.py`` as a
disposable child, writes one JSON request, reads one JSON verdict, and kills
the child on timeout. Every failure mode (timeout, crash, malformed output,
whitelist rejection) degrades to ``uncertain`` -- never ``incorrect``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Final

from app.services.solve.latex_whitelist import (
    MAX_LATEX_LEN,
    WhitelistError,
    function_names,
    latex_to_sympy,
    split_relation,
)

__all__ = ["CHECK_TIMEOUT_SECONDS", "check_derivative", "check_expressions"]

logger = logging.getLogger("kbsite.solve.symbolic")

#: Wall-clock ceiling for one check (V-E1), INCLUDING interpreter + sympy
#: cold start (~2s measured on the 2GB Linux box). The COMPUTE phase itself is
#: bounded separately at 1s inside the worker (signal alarm), so a slow
#: import never eats the judgement budget and a runaway simplification
#: never eats the box. Anything undecided at the ceiling is ``uncertain``.
#: ``SOLVE_CHECK_TIMEOUT`` overrides it: Windows dev boxes cold-start sympy
#: in 8-10s (measured), which would degrade EVERY deterministic verdict to
#: uncertain there; the test conftest raises it, production keeps 8.0.
CHECK_TIMEOUT_SECONDS: float = float(os.environ.get("SOLVE_CHECK_TIMEOUT", "8.0"))

#: Compute-phase budget handed to the worker (post-import).
_COMPUTE_BUDGET_SECONDS: Final[float] = 1.0

_BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[3]

#: Input ceiling mirrors the whitelist's; enforced here too so an oversized
#: payload never even reaches the child.
_MAX_INPUT: Final[int] = MAX_LATEX_LEN


async def check_expressions(
    left_latex: str,
    right_latex: str,
    *,
    samples: int = 12,
    seed: int = 0,
    timeout: float = CHECK_TIMEOUT_SECONDS,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Decide whether two steps (expressions, equations, inequalities) agree.

    Args:
        left_latex: the student's step (LaTeX subset).
        right_latex: the reference step (LaTeX subset).
        samples: numeric cross-check sample count.
        seed: RNG seed for reproducible sampling.
        timeout: wall-clock ceiling in seconds.
        extra: additional worker request fields (see :func:`check_derivative`).

    Returns:
        dict[str, Any]: ``{"verdict": "correct|incorrect|uncertain",
        "reason": <code>}``. Every failure path returns ``uncertain``.
    """
    if (
        not isinstance(left_latex, str)
        or not isinstance(right_latex, str)
        or len(left_latex) > _MAX_INPUT
        or len(right_latex) > _MAX_INPUT
        or not left_latex.strip()
        or not right_latex.strip()
    ):
        return {"verdict": "uncertain", "reason": "bad_input"}

    # Pre-validate in the parent through the SAME whitelist (no sympy import
    # here -- latex_to_sympy builds constructors only). Outside-grammar input
    # degrades without paying a subprocess spawn.
    try:
        functions = function_names(left_latex, right_latex)
        for latex in (left_latex, right_latex):
            for side in split_relation(latex)[0]:
                latex_to_sympy(side, functions)
    except WhitelistError:
        return {"verdict": "uncertain", "reason": "outside_whitelist"}
    except RecursionError:
        return {"verdict": "uncertain", "reason": "too_deep"}
    except Exception:
        # v2.1.1（需求9）：白名单构造器在父进程仍可能抛 sympy 内部异常
        # （如 sqrt[0] 的除零、巨幂构造）——任何失败都降级 uncertain，
        # 绝不让 500 冒到提交接口（V-D2：判不了不惩罚）。
        logger.debug("solve whitelist pre-parse failed", exc_info=True)
        return {"verdict": "uncertain", "reason": "parse_error"}

    request = json.dumps(
        {
            "left": left_latex,
            "right": right_latex,
            "samples": samples,
            "seed": seed,
            "compute_budget": _COMPUTE_BUDGET_SECONDS,
            **(extra or {}),
        }
    )
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "app.services.solve.symbolic_worker",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=str(_BACKEND_ROOT),
            env={"PYTHONPATH": str(_BACKEND_ROOT), "PYTHONIOENCODING": "utf-8"},
        )
    except OSError:
        logger.warning("solve symbolic worker spawn failed", exc_info=True)
        return {"verdict": "uncertain", "reason": "spawn_failed"}

    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(request.encode("utf-8")), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return {"verdict": "uncertain", "reason": "timeout"}
    except (OSError, ValueError):
        proc.kill()
        await proc.wait()
        return {"verdict": "uncertain", "reason": "io_error"}

    if proc.returncode != 0:
        return {"verdict": "uncertain", "reason": "worker_crashed"}
    try:
        payload = json.loads(stdout.decode("utf-8"))
        verdict = str(payload.get("verdict", ""))
        if verdict not in ("correct", "incorrect", "uncertain"):
            return {"verdict": "uncertain", "reason": "bad_output"}
        return {"verdict": verdict, "reason": str(payload.get("reason", ""))}
    except (ValueError, UnicodeDecodeError, AttributeError):
        return {"verdict": "uncertain", "reason": "bad_output"}


async def check_derivative(base_latex: str, result_latex: str, *, var: str = "x") -> dict[str, Any]:
    """Decide whether ``result`` is ``base`` differentiated with respect to ``var``.

    Letters that carry a prime in the result (``y'``) are differentiated as
    functions of ``var``, so implicit differentiation is checked exactly.

    Args:
        base_latex: the line the student started from.
        result_latex: the line claimed to be its derivative.
        var: the single-letter variable.

    Returns:
        dict[str, Any]: same shape as :func:`check_expressions`.
    """
    return await check_expressions(
        base_latex, result_latex, extra={"mode": "derivative", "var": var}
    )
