r"""V3.5.0 判定地基：真实教材写法要判得动，判错学生的写法一条都不许有。

全部走 worker 的真实判定代码（进程内），不需要数据库与模型。
"""

from __future__ import annotations

import io
import json
import sys
from typing import Any

import pytest

from app.services.solve import symbolic_worker
from app.services.solve.latex_whitelist import WhitelistError, function_names, latex_to_sympy


def _judge(left: str, right: str, **extra: Any) -> str:
    request = json.dumps({"left": left, "right": right, "samples": 12, "seed": 0, **extra})
    old = sys.stdin, sys.stdout
    sys.stdin, sys.stdout = io.StringIO(request), io.StringIO()
    try:
        symbolic_worker.main()
        return str(json.loads(sys.stdout.getvalue())["verdict"])
    finally:
        sys.stdin, sys.stdout = old


@pytest.mark.parametrize(
    ("student", "reference"),
    [
        # 回归：\sin 2x 曾被读成 x·sin(2)，把正确答案判错。
        (r"\sin(2x)", r"\sin 2x"),
        (r"2\sin(x)\cos(x)", r"\sin 2x"),
        (r"\sin x\cos x", r"\frac{1}{2}\sin 2x"),
        (r"\sin^{2} x+\cos^2 x", "1"),
        (r"\sin \omega t", r"\sin(\omega t)"),
        (r"\left(x+1\right)^{2}", "(x+1)^2"),
        (r"\frac12 x", r"\frac{x}{2}"),
        ("2xy", "2 x y"),
        ("xe^{x}", r"x \cdot e^x"),
        (r"\log_{2} 8", "3"),
        (r"\lg 100", "2"),
        (r"x_1+x_{2}", r"x_{2}+x_{1}"),
        (r"\sqrt{x^2}", "|x|"),
        # 等式
        ("y=2x+1", "y=1+2x"),
        ("2x+1", "y=2x+1"),
        ("y-1=2x", "y=2x+1"),
        ("2x+2yy'=0", "x+yy'=0"),
        (r"\frac{dy}{dx}=2x", "y'=2x"),
        (r"x \geq 1", r"2x \ge 2"),
        (r"1 \leq x", r"x \geq 1"),
        # 积分 / 极限 / 求和
        (r"\int_{0}^{1} x\sqrt{1-x^2}\,\mathrm{d}x", r"-\frac12\int_{1}^{0}\sqrt{u}\,du"),
        (r"\int_0^1 x\sqrt{1-x^{2}}dx=\frac{1}{3}", r"\frac{1}{3}"),
        (r"\int 2x\,dx", r"x^2+C"),
        (r"\int \frac{dx}{x}", r"\ln x"),
        (r"\lim_{x \to 0} \frac{\sin x}{x}", "1"),
        (r"\lim_{x\to 0}\frac{\sin x}{x}=1", r"\lim_{x\to 0}\frac{\sin x}{x}=1"),
        (r"\sum_{n=1}^{5} n", "15"),
        # 未定义函数
        ("f(x)+g(x)", "g(x)+f(x)"),
        (r"\frac{f(b)-f(a)}{b-a}=f'(c)", r"f'(c)=\frac{f(b)-f(a)}{b-a}"),
        # g 在别处单独出现，就是重力加速度，不是函数。
        ("mg(H-h)", "mgH-mgh"),
        (r"2h\tan(\frac{\theta}{2})", r"2 h \tan(\frac{\theta}{2})"),
    ],
)
def test_equivalent_steps_are_accepted(student: str, reference: str) -> None:
    assert _judge(student, reference) == "correct"


@pytest.mark.parametrize(
    ("student", "reference"),
    [
        ("y=2x+2", "y=2x+1"),
        (r"\cos 2x", r"\sin 2x"),
        (r"\frac{1}{2}\int_{0}^{1}\sqrt{u}\,du", r"\frac12\int_{1}^{0}\sqrt{u}\,du"),
        (r"\int_0^1 x\,dx=1", r"\int_0^1 x\,dx=\frac{1}{2}"),
        (r"x \leq 1", r"x \geq 1"),
        ("f(x)-g(x)", "f(x)+g(x)"),
        (r"\lim_{x\to 0}\frac{\sin x}{x}=0", r"\lim_{x\to 0}\frac{\sin x}{x}=1"),
    ],
)
def test_wrong_steps_are_rejected(student: str, reference: str) -> None:
    assert _judge(student, reference) == "incorrect"


@pytest.mark.parametrize(
    ("student", "reference"),
    [
        ("x^2=1", "x=1"),  # 不等价，但可能是合理的前一步
        ("1=1", "x=1"),  # 恒等式不算推进
        (r"\sin x y", r"\sin(xy)"),  # 参数范围有歧义
        ("sinx", r"\sin x"),
        (r"\begin{pmatrix}1\end{pmatrix}", "1"),
        ("x=", "x=1"),
    ],
)
def test_undecidable_steps_stay_uncertain(student: str, reference: str) -> None:
    assert _judge(student, reference) == "uncertain"


def test_derivative_mode_catches_the_missing_y_prime() -> None:
    mode = {"mode": "derivative", "var": "x"}
    assert _judge("x^2+y^2=1", "2x+2yy'=0", **mode) == "correct"
    assert _judge("x^2+y^2=1", "2x+2y=0", **mode) != "correct"
    assert _judge("y=x^3", "y'=3x^2", **mode) == "correct"
    assert _judge("y=x^3", "y'=2x^2", **mode) == "incorrect"
    assert _judge("x^3", "3x^2", **mode) == "correct"


def test_function_letters_need_consistent_use() -> None:
    assert function_names("f(x)", "f'(c)") == {"f"}
    assert function_names("mg(H-h)", "mgH-mgh") == frozenset()


@pytest.mark.parametrize("evil", ["__import__('os')", "eval('1')", r"\input{x}", "lambda: 1"])
def test_grammar_stays_closed(evil: str) -> None:
    with pytest.raises(WhitelistError):
        latex_to_sympy(evil)
