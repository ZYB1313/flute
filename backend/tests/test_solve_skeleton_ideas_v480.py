"""v4.8.0 骨架作答：思路行、连着读、说人话.

来自客户真实测试截图：学生写「f(x)=2-3/(x+2)」后接「然后判断单调性」「求导吗？」
「变小，会让整个分式变大」「这就是我的方向」，旧版每一行都亮黄点「我没把握，先不算错」，
下面还露出「不判 ok 也不判 wrong」「判 unsure，不计分」这种批改内部用语。

这里不连数据库：模型调用和符号判定都换成替身，只测 ``check_lines`` 的逻辑。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.services.solve import skeleton

SCREENSHOT = [
    "f(x) = 2 - \\frac{3}{x+2}",
    "然后判断单调性",
    "求导吗？",
    "变小，会让整个分式变大",
    "这就是我的方向",
]

_PROBLEM = SimpleNamespace(
    statement_md="判断 $f(x)=2-\\frac{3}{x+2}$ 在 $(-2,+\\infty)$ 上的单调性。",
    answer_md="单调递增",
    meta={"solution_md": "x 增大时 3/(x+2) 减小，故 f 递增。"},
)


class _Model:
    """替身：记下每次收到的提示词，按预设返回。"""

    def __init__(self, reply: dict[str, Any] | None) -> None:
        self.reply = reply
        self.users: list[str] = []
        self.systems: list[str] = []

    async def __call__(self, gateway: Any, session: Any, *, system: str, user: str, **_: Any):
        self.systems.append(system)
        self.users.append(user)
        return self.reply


@pytest.fixture(autouse=True)
def _no_sympy(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _never(prev: str, cur: str) -> bool:
        return False

    monkeypatch.setattr(skeleton, "symbolic_follows", _never)


def _state(texts: list[str]) -> skeleton.SkeletonState:
    state = skeleton.SkeletonState(lines=[])
    skeleton.merge_lines(state, texts)
    return state


async def _check(state: skeleton.SkeletonState, dirty: list[int]) -> None:
    await skeleton.check_lines(
        None,
        None,
        problem=_PROBLEM,
        state=state,
        dirty=dirty,
        request_id="t",
        timeout=5,  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["然后判断单调性", "求导吗？", "这就是我的方向", "接下来怎么做", "要不要换元", "先求导"],
)
def test_plans_and_questions_look_like_ideas(text: str) -> None:
    assert skeleton.looks_like_idea(text)


@pytest.mark.parametrize(
    "text",
    [
        "变小，会让整个分式变大",  # 口语写的推理，要交给模型按推导判
        "所以单调递增",
        "f 递增吗？",  # 带数学记号，交给模型
        "x+2>0",
        "写不清的一行",
        "",
    ],
)
def test_reasoning_and_formulas_are_not_ideas(text: str) -> None:
    assert not skeleton.looks_like_idea(text)


@pytest.mark.parametrize(
    "leaky",
    [
        "这一行只是过渡语，不判 ok 也不判 wrong。",
        "因此判 unsure，不计分。",
        "该行是自我提问，无法判断。",
        "期末阅卷时这类话不构成得分点。",
    ],
)
def test_jargon_never_reaches_students(leaky: str) -> None:
    assert skeleton.student_text(leaky) == ""


def test_plain_reply_passes_and_is_trimmed() -> None:
    plain = "方向对，试试看 x 变大时分母怎么变。"
    assert skeleton.student_text(f"  {plain} ") == plain
    assert len(skeleton.student_text("好" * 500)) == 120


# ---------------------------------------------------------------------------
# check_lines
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_screenshot_case_ideas_get_replies_and_reasoning_is_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = _Model(
        {
            "lines": [
                {"n": 1, "verdict": "ok"},
                {"n": 2, "verdict": "idea", "reply": "方向对。可以求导，也可以直接看分式。"},
                {"n": 3, "verdict": "idea", "reply": "不求导也行：x 变大时，3/(x+2) 会怎样？"},
                {
                    "n": 4,
                    "verdict": "ok",
                    "reply": "这句不该出现",
                    "exam_required": True,
                    "note": "考试要写清：x 增大时 x+2 增大，3/(x+2) 减小，所以 f(x) 增大",
                    "points": 2,
                },
                # 模型又犯老毛病：把思路行判成没把握，还漏出内部用语。
                {"n": 5, "verdict": "unsure", "reply": "该行不构成得分点，判 unsure。"},
            ]
        }
    )
    monkeypatch.setattr(skeleton, "_call_json", model)
    state = _state(SCREENSHOT)
    await _check(state, [0, 1, 2, 3, 4])

    verdicts = [line["verdict"] for line in state.lines]
    assert verdicts == ["ok", "idea", "idea", "ok", "idea"]
    assert state.lines[2]["reply"].startswith("不求导也行")
    assert state.lines[3]["reply"] == "", "成立的行不多说话"
    assert state.lines[3]["exam_required"] and state.lines[3]["points"] == 2
    assert state.lines[4]["reply"] == "", "漏内部用语的话整句丢掉"
    assert all(not line["exam_required"] for line in state.lines if line["verdict"] == "idea")
    assert len(model.users) == 1, "五行一次批完"
    assert "连起来读" in model.systems[0] and "思路行" in model.systems[0]


@pytest.mark.asyncio
async def test_model_down_plans_become_ideas_not_yellow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(skeleton, "_call_json", _Model(None))
    state = _state(SCREENSHOT)
    await _check(state, [1, 2, 3])
    assert [line["verdict"] for line in state.lines[1:4]] == ["idea", "idea", "unsure"]
    assert state.lines[3]["reply"] == skeleton._UNSURE_FALLBACK, "黄点要说清楚怎么改写"


@pytest.mark.asyncio
async def test_new_line_rechecks_earlier_unsure_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    """后文补全了意思：前面的黄点跟着重批，同一次调用."""
    state = _state(["f(x) = 2 - \\frac{3}{x+2}", "变小"])
    first = _Model({"lines": [{"n": 2, "verdict": "unsure", "reply": "是谁变小？写清楚我再看。"}]})
    monkeypatch.setattr(skeleton, "_call_json", first)
    await _check(state, [1])
    assert state.lines[1]["verdict"] == "unsure"

    more = ["f(x) = 2 - \\frac{3}{x+2}", "变小", "x 增大时 3/(x+2) 变小，所以 f 增大"]
    dirty = skeleton.merge_lines(state, more)
    assert dirty == [2]
    second = _Model({"lines": [{"n": 2, "verdict": "ok"}, {"n": 3, "verdict": "ok"}]})
    monkeypatch.setattr(skeleton, "_call_json", second)
    await _check(state, dirty)
    assert "第 2 行、第 3 行" in second.users[0]
    assert [line["verdict"] for line in state.lines[1:]] == ["ok", "ok"]
    assert state.lines[1]["reply"] == ""


@pytest.mark.asyncio
async def test_symbolic_check_skips_idea_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str]] = []

    async def _follows(prev: str, cur: str) -> bool:
        seen.append((prev, cur))
        return True

    monkeypatch.setattr(skeleton, "symbolic_follows", _follows)
    monkeypatch.setattr(skeleton, "_call_json", _Model({"lines": [{"n": 2, "verdict": "idea"}]}))
    state = _state(["x^2 - 4 = 0", "然后因式分解", "(x-2)(x+2) = 0"])
    await _check(state, [1, 2])
    assert seen == [("x^2 - 4 = 0", "(x-2)(x+2) = 0")], "和往上最近的推导行比，不和思路行比"
    assert state.lines[2]["verdict"] == "ok" and state.lines[2]["by"] == "symbolic"
    assert state.lines[1]["verdict"] == "idea"
