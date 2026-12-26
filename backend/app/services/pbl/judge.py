"""Deterministic judging for the thread act and the seven step kinds.

零模型（规划 §6.2「判定尽量确定性」）。只有两处会把决定权交出去，且都由调用方
处理：公式题符号判定返回 ``uncertain``、一句话题的语义档位。

反馈纪律：**只追问，不报答案**。每条反馈优先用内容作者写的 ``ask`` / ``feedback``
（他知道学生会错在哪），没有才用通用话术；任何分支都不得把 ``answer`` 拼进文案。
"""

from __future__ import annotations

from typing import Any, Final

from app.services.pbl.schema import parse_number

__all__ = [
    "CORRECT",
    "INCORRECT",
    "TIER_EXCELLENT",
    "TIER_OK",
    "TIER_VAGUE",
    "UNCERTAIN",
    "UNREADABLE",
    "check_sim",
    "check_step",
    "check_thread",
    "format_metric",
    "next_pin",
    "sim_values",
    "text_tier",
    "within",
]

TIER_VAGUE: Final[str] = "vague"
TIER_OK: Final[str] = "ok"
TIER_EXCELLENT: Final[str] = "excellent"

CORRECT: Final[str] = "correct"
INCORRECT: Final[str] = "incorrect"
#: 不是惩罚：判不了就放行，学生继续往下走。
UNCERTAIN: Final[str] = "uncertain"
#: 没看懂输入。不算一次尝试。
UNREADABLE: Final[str] = "unreadable"
#: 交给调用方（符号判定或语义判定）。
DEFER: Final[str] = "defer"


def within(value: float, answer: float, tol: float, tol_type: str) -> bool:
    """Whether ``value`` matches ``answer`` inside the authored tolerance."""
    limit = tol * abs(answer) if tol_type == "rel" and answer else tol
    # 浮点余量随量级缩放（v3.9.0）：旧写法固定给 1e-9 的绝对余量，答案是 1e-10 量级
    # （电容、时间常数）时，学生填 0 也会被判对。
    return abs(value - answer) <= limit + 1e-9 * max(abs(answer), limit)


# ---------------------------------------------------------------------------
# 理思路幕
# ---------------------------------------------------------------------------


def check_thread(thread: dict[str, Any], placed: list[str], excluded: list[str]) -> dict[str, Any]:
    """Check a learner's line of reasoning against the authored partial order.

    任何满足 ``requires`` 偏序的排法都算对——解题顺序往往不唯一，只认作者那一种
    就是在考「猜作者」。一次只回一条追问：同时甩出五个问题等于没有反馈。

    优先级：用了用不上的 → 顺序断裂 → 缺环 → 还有卡片没表态。

    Args:
        thread: the authored ``content["thread"]``.
        placed: card ids in the learner's order (unknown ids already dropped).
        excluded: card ids the learner put aside as 「用不上」.

    Returns:
        dict[str, Any]: ``{passed, code, ask, at, card}``. ``at`` is the index of
        the link that breaks (for the canvas to highlight), ``card`` the id the
        question is about -- only ever a card the learner placed themselves.
    """
    blocks = {b["id"]: b for b in thread["blocks"]}
    decoys = {d["id"]: d for d in thread["decoys"]}
    position = {card: i for i, card in enumerate(placed)}

    for card in placed:
        if card in decoys:
            decoy = decoys[card]
            ask = decoy["ask"] or f"「{decoy['title']}」做完以后，后面哪一步会用到它？"
            return _thread_fail("decoy", ask, at=position[card], card=card)

    for index, card in enumerate(placed):
        block = blocks[card]
        if any(position.get(need, -1) > index for need in block["requires"]):
            ask = block["ask"] or f"走到「{block['title']}」时，它要用的东西你手上都有了吗？"
            return _thread_fail("order", ask, at=index, card=card)

    missing = [b for b in thread["blocks"] if b["id"] not in position]
    if missing:
        # 先问最靠前的缺环：补上它，后面的往往自己就通了。
        gap = missing[0]
        after = max((position[r] + 1 for r in gap["requires"] if r in position), default=0)
        dependants = [
            position[b["id"]]
            for b in thread["blocks"]
            if b["id"] in position and gap["id"] in b["requires"]
        ]
        at = min(dependants) if dependants else min(after, len(placed))
        if gap["id"] in excluded:
            ask = "「用不上」里有一张卡片其实后面会用到——想想哪一步还缺东西？"
            return _thread_fail("excluded", ask, at=at)
        return _thread_fail("gap", _gap_question(blocks, placed, at), at=at)

    if any(d["id"] not in excluded for d in thread["decoys"]):
        return _thread_fail(
            "undecided",
            "思路已经连通了。还有卡片没表态：它用得上吗？用不上就放进「用不上」，并想想为什么。",
            at=None,
        )
    return {"passed": True, "code": "ok", "ask": "", "at": None, "card": None}


def _thread_fail(code: str, ask: str, *, at: int | None, card: str | None = None) -> dict[str, Any]:
    return {"passed": False, "code": code, "ask": ask, "at": at, "card": card}


def _gap_question(blocks: dict[str, dict[str, Any]], placed: list[str], at: int) -> str:
    """Ask about the missing link without naming it."""
    if not placed:
        return "从题目给的东西出发，你第一步能做什么？"
    if at <= 0:
        return f"一上来就做「{blocks[placed[0]]['title']}」，它要用的东西从哪里来？"
    if at >= len(placed):
        return f"做完「{blocks[placed[-1]]['title']}」，题目问的问题回答了吗？还差什么？"
    return (
        f"从「{blocks[placed[at - 1]]['title']}」到「{blocks[placed[at]]['title']}」，"
        "中间是不是跳了一步？"
    )


def next_pin(thread: dict[str, Any], placed: list[str]) -> tuple[list[str], str] | None:
    """Put exactly one card in its right place (求助阶梯最后一级).

    Args:
        thread: the authored thread.
        placed: the learner's current order.

    Returns:
        tuple[list[str], str] | None: the new order and the pinned card id, or
        None when every card already sits correctly.
    """
    blocks = {b["id"]: b for b in thread["blocks"]}
    kept = [c for c in placed if c in blocks]
    done: list[str] = []
    for card in kept:
        if not set(blocks[card]["requires"]) <= set(done):
            break
        done.append(card)
    for block in thread["blocks"]:
        if block["id"] in done or not set(block["requires"]) <= set(done):
            continue
        rest = [c for c in kept[len(done) :] if c != block["id"]]
        return [*done, block["id"], *rest], block["id"]
    return None


# ---------------------------------------------------------------------------
# 落子幕
# ---------------------------------------------------------------------------


def check_step(step: dict[str, Any], answer: Any) -> dict[str, Any]:
    """Judge one step answer, except the parts that need sympy or a model.

    Args:
        step: the authored step.
        answer: the learner's structured answer (shape depends on the kind).

    Returns:
        dict[str, Any]: ``{verdict, ask, wrong}``; ``wrong`` lists the ids of
        fields/cells/handles that are off, so the UI can point without telling.
        ``formula`` / ``text`` return ``"defer"``.
    """
    kind = step["kind"]
    if kind == "choice":
        return _check_choice(step, answer)
    if kind == "numeric":
        return _check_numeric(step, answer)
    if kind == "table":
        return _check_table(step, answer)
    if kind == "plot":
        return _check_plot(step, answer)
    if kind == "sim":
        return check_sim(step, answer)
    if kind in ("explain", "calc_verify", "diagnose", "formula_sim", "fit"):
        from app.services.pbl import kinds_v4

        return kinds_v4.check(step, answer)
    return _result(DEFER)


def _result(verdict: str, ask: str = "", wrong: list[str] | None = None) -> dict[str, Any]:
    return {"verdict": verdict, "ask": ask, "wrong": wrong or []}


def _check_choice(step: dict[str, Any], answer: Any) -> dict[str, Any]:
    known = {o["id"]: o for o in step["options"]}
    raw = answer if isinstance(answer, list) else [answer]
    picked = [p for p in raw if isinstance(p, str) and p in known]
    if not picked:
        return _result(UNREADABLE, "先选一个选项")
    right = {o["id"] for o in step["options"] if o["correct"]}
    if set(picked) == right:
        return _result(CORRECT)
    wrong = [p for p in picked if p not in right]
    if wrong:
        ask = known[wrong[0]]["feedback"] or "如果这样做，题目里哪一条信息就用不上了？"
        return _result(INCORRECT, ask, wrong)
    return _result(INCORRECT, "选中的都站得住，不过还没选全——再过一遍剩下的。")


def _check_numeric(step: dict[str, Any], answer: Any) -> dict[str, Any]:
    values = answer if isinstance(answer, dict) else {}
    parsed: dict[str, float] = {}
    unreadable: list[str] = []
    for spec in step["fields"]:
        number = parse_number(values.get(spec["id"]), str(spec.get("unit") or ""))
        if number is None:
            unreadable.append(spec["id"])
        else:
            parsed[spec["id"]] = number
    if unreadable:
        return _result(
            UNREADABLE, "还有空没填，或者写法没看懂。可以写 0.25、1/4 或 25%。", unreadable
        )
    wrong: list[str] = []
    ask = ""
    for spec in step["fields"]:
        value = parsed[spec["id"]]
        if within(value, spec["answer"], spec["tol"], spec["tol_type"]):
            continue
        wrong.append(spec["id"])
        ask = ask or _trap_ask(spec, value) or _scale_ask(spec, value)
    if not wrong:
        return _result(CORRECT)
    ask = ask or "这个数的量级和你的直觉一致吗？把代入的每个数和单位重新核一遍。"
    right_count = len(step["fields"]) - len(wrong)
    if right_count:
        ask = f"对了 {right_count} 个。{ask}"
    return _result(INCORRECT, ask, wrong)


def _trap_ask(spec: dict[str, Any], value: float) -> str:
    for trap in spec.get("traps", []):
        if trap["value"] is not None and within(value, trap["value"], 0.01, "rel"):
            return str(trap["ask"])
    return ""


def _scale_ask(spec: dict[str, Any], value: float) -> str:
    """Recognise the two slips that are about writing, not about maths."""
    answer = float(spec["answer"])
    if answer and within(value, -answer, spec["tol"], spec["tol_type"]):
        return "数值的大小对了，方向（正负号）再想一下：它应该增加还是减少？"
    for factor in (100.0, 0.01, 1000.0, 0.001):
        if answer and within(value, answer * factor, spec["tol"], spec["tol_type"]):
            return "数字的样子很像，但差了整百或整千倍——检查单位或百分号。"
    return ""


def _check_table(step: dict[str, Any], answer: Any) -> dict[str, Any]:
    values = answer if isinstance(answer, dict) else {}
    unreadable: list[str] = []
    wrong: list[str] = []
    total = 0
    for r_index, row in enumerate(step["rows"]):
        for c_index, cell in enumerate(row["cells"]):
            if "answer" not in cell:
                continue
            total += 1
            key = f"{r_index}-{c_index}"
            number = parse_number(values.get(key))
            if number is None:
                unreadable.append(key)
            elif not within(number, cell["answer"], cell["tol"], cell["tol_type"]):
                wrong.append(key)
    if unreadable:
        return _result(UNREADABLE, "还有格子没填，或者写法没看懂。", unreadable)
    if not wrong:
        return _result(CORRECT)
    return _result(
        INCORRECT,
        f"{total} 格里对了 {total - len(wrong)} 格。标出来的几格，"
        "挑一格从头手算一遍，看是哪一步走岔的。",
        wrong,
    )


def _check_plot(step: dict[str, Any], answer: Any) -> dict[str, Any]:
    values = answer if isinstance(answer, dict) else {}
    wrong: list[str] = []
    ask = ""
    for handle in step["handles"]:
        point = values.get(handle["id"])
        pair = point if isinstance(point, list) and len(point) == 2 else [None, None]
        x, y = parse_number(pair[0]), parse_number(pair[1])
        if x is None or y is None:
            return _result(UNREADABLE, "把图上的点都拖到你认为的位置再提交。", [handle["id"]])
        off_x = handle["lock"] != "x" and abs(x - handle["answer"][0]) > handle["tol"][0] + 1e-9
        off_y = handle["lock"] != "y" and abs(y - handle["answer"][1]) > handle["tol"][1] + 1e-9
        if off_x or off_y:
            wrong.append(handle["id"])
            ask = ask or handle["ask"]
    if not wrong:
        return _result(CORRECT)
    return _result(INCORRECT, ask or "标出来的点还不在位：它应该满足图上的哪个条件？", wrong)


# ---------------------------------------------------------------------------
# 互动实验（v3.9.0）
# ---------------------------------------------------------------------------


def format_metric(value: float) -> str:
    """A metric the way a learner reads it: at most three significant decimals."""
    if abs(value - round(value)) < 1e-9 and abs(value) < 1e9:
        return str(round(value))
    digits = 1 if abs(value) >= 100 else 2 if abs(value) >= 1 else 3
    return f"{value:.{digits}f}".rstrip("0").rstrip(".")


def sim_values(step: dict[str, Any], answer: Any) -> dict[str, float] | None:
    """The learner's values for the step's params, or None when any is missing / out of range."""
    raw = answer.get("values") if isinstance(answer, dict) else None
    if not isinstance(raw, dict):
        return None
    values: dict[str, float] = {}
    for param in step["params"]:
        number = parse_number(raw.get(param["id"]))
        if number is None:
            return None
        if not param["min"] - 1e-9 <= number <= param["max"] + 1e-9:
            return None
        values[param["id"]] = number
    return values


def check_sim(step: dict[str, Any], answer: Any) -> dict[str, Any]:
    """Re-run the model on the server and check every goal.

    浏览器里的曲线只是预览；这里用服务器上的同一套公式复算，结果是唯一裁决。反馈报的
    是**学生自己这次的结果**（「你这次超调 23.4%」），从不给出能达标的参数。
    """
    from app.services.pbl.sim import evaluate

    values = sim_values(step, answer)
    if values is None:
        return _result(UNREADABLE, "参数没读到或超出了滑块范围，拖一下滑块再提交。")
    if step.get("intent"):
        picked = answer.get("intent") if isinstance(answer, dict) else None
        if not picked:
            return _result(UNREADABLE, "先回答上面的小问题：你打算先动哪个参数、为什么？")
    trials = answer.get("trials") if isinstance(answer, dict) else 0
    tried = trials if isinstance(trials, int) and not isinstance(trials, bool) else 0
    need = int(step.get("min_trials", 1))
    if tried < need:
        return _result(
            UNREADABLE,
            f"这一步要多试几组再交：至少试 {need} 组，你现在试了 {max(tried, 0)} 组。"
            "每次松开滑块都会记一组，看看结果怎么随参数变化。",
        )
    metrics, missed = evaluate(step, values)
    if not missed:
        return _result(CORRECT)
    from app.services.pbl.sim import model_for

    model = model_for(step)
    goal = next(g for g in step["goals"] if g["id"] == missed[0])
    spec = model.metric(goal["metric"])
    unit = spec.unit if spec else ""
    mine = format_metric(metrics[goal["metric"]])
    head = f"还差「{goal['label']}」：你这次是 {mine}{unit}。"
    passed = len(step["goals"]) - len(missed)
    if passed:
        head = f"{len(step['goals'])} 条里达到了 {passed} 条。{head}"
    ask = goal.get("ask") or "先想清楚：要让这个指标往那个方向走，该动哪个参数？"
    return _result(INCORRECT, f"{head}{ask}", missed)


def text_tier(text: str, keywords: list[list[str]], *, min_chars: int = 10) -> str:
    """Keyword-based tier, the fallback when no model answers.

    三档的含义与提示词一致：空泛 = 换到任何一道题上都成立；合格 = 说出了用什么、
    为什么；优秀 = 要点齐全且提到了依据。

    Args:
        text: the learner's sentence.
        keywords: synonym groups authored with the content.
        min_chars: below this the sentence cannot carry a reason.

    Returns:
        str: one of the three tier constants.
    """
    body = "".join(text.split())
    if len(body) < min_chars or len(set(body)) < 5:
        return TIER_VAGUE
    if not keywords:
        return TIER_OK if len(body) >= 2 * min_chars else TIER_VAGUE
    lowered = body.lower()
    hit = sum(1 for group in keywords if any(w.lower().replace(" ", "") in lowered for w in group))
    if hit == len(keywords):
        return TIER_EXCELLENT
    return TIER_OK if hit * 2 >= len(keywords) else TIER_VAGUE
