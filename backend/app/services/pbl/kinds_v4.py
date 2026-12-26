"""The v4.0.0 step kinds: 分镜讲解、先算再验、故障诊断、先猜再验、公式驱动、拟合数据.

每种题型在这里集中写四件事：内容校验（``parse_*``）、确定性判题（``check_*``）、学生能看到
的部分（``view``）、看答案时的参考（``answer_md``）。``schema`` / ``judge`` / ``projection`` /
``sessions`` 只做分派。判题全部由服务器上的确定性代码完成，不需要模型；``predict`` 的解释句
与 ``text`` 一样走关键词 / 模型分档（在 ``sessions.evaluate_step`` 里）。

学生输入的式子只经过 :mod:`app.services.pbl.expr` 解析，从不 eval。
"""

from __future__ import annotations

import math
from typing import Any, Final

from app.services.pbl import schema as S
from app.services.pbl.expr import compile_expr
from app.services.pbl.schema import Report, parse_number

__all__ = [
    "NEW_KINDS",
    "PARSERS",
    "answer_md",
    "check",
    "check_links",
    "facts",
    "model_base",
    "parse_clip",
    "parse_intent",
    "parse_layers",
    "predict_reveal",
    "public_choice_scopes",
    "view",
]

NEW_KINDS: Final[dict[str, str]] = {
    "explain": "分镜讲解",
    "calc_verify": "先算再验",
    "diagnose": "故障诊断",
    "predict": "先猜再验",
    "formula_sim": "写公式驱动模型",
    "fit": "拟合实测数据",
}

_FRAMES_MIN: Final[int] = 2
_FRAMES_MAX: Final[int] = 12
_FRAME_MS_MAX: Final[int] = 8000
_TOTAL_MS_SOFT: Final[int] = 60_000
_CURVE_MODELS: Final[frozenset[str]] = frozenset({"gimbal_pid", "formula"})

CORRECT, INCORRECT, UNREADABLE = "correct", "incorrect", "unreadable"


def _result(verdict: str, ask: str = "", wrong: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    return {"verdict": verdict, "ask": ask, "wrong": wrong or [], **extra}


def _fmt(value: float) -> str:
    from app.services.pbl.judge import format_metric

    return format_metric(value)


# ---------------------------------------------------------------------------
# 共用：模型、常量（可引用前面步骤的结果）、辅助层、分镜
# ---------------------------------------------------------------------------


def _empty_base(model_id: str) -> dict[str, Any]:
    return {"model": model_id, "fixed": {}}


def model_base(raw: dict[str, Any], report: Report, path: str) -> tuple[Any, dict[str, Any]]:
    """The model a step runs and its constants.

    ``model`` 是已注册模型的 id，或 ``"formula"``（配 ``spec``，见 ``sim/formula.py``）。
    ``fixed`` 的值可以写成 ``{"from": "<前面某步 save_as 的名字>", "default": 典型值}``，
    运行时换成学生自己算出 / 拟合出的数（:func:`app.services.pbl.sim.resolve_carry`）。

    Returns:
        tuple[SimModel | None, dict]: the model (None on error) and
        ``{model, spec?, spec_reviewed?, fixed, fixed_from}``.
    """
    from app.services.pbl.sim import MODELS
    from app.services.pbl.sim.formula import formula_model, validate_spec

    model_id = str(raw.get("model") or "")
    base: dict[str, Any]
    if model_id == "formula":
        spec, errors = validate_spec(raw.get("spec"))
        for where, msg in errors:
            report.err(f"{path}{where}", msg)
        if errors:
            return None, {**_empty_base("formula"), "spec": {}}
        model = formula_model(spec)
        base = {"model": "formula", "spec": spec, "spec_reviewed": raw.get("spec_reviewed") is True}
    else:
        model = MODELS.get(model_id)
        if model is None:
            names = " / ".join(MODELS)
            report.err(f"{path}model", f"应为已注册的仿真模型之一：{names}（或 formula 公式模型）")
            return None, _empty_base("")
        base = {"model": model.id}
    fixed, links = parse_fixed(raw.get("fixed"), model, report, f"{path}fixed")
    # 规范化后的内容把链接单独存在 fixed_from 里：再校验一次也要认得（存库内容必须能往返）。
    stored = raw.get("fixed_from")
    if isinstance(stored, dict):
        for input_id, key in stored.items():
            if input_id in fixed and S._ID_RE.match(str(key)):
                links.setdefault(str(input_id), str(key))
    base["fixed"] = fixed
    if links:
        # 只在用到时才写这个键：老内容规范化后的结果（与内容指纹）保持不变。
        base["fixed_from"] = links
    return model, base


def parse_fixed(
    raw: Any, model: Any, report: Report, path: str
) -> tuple[dict[str, float], dict[str, str]]:
    """``{input: number | {"from": key, "default": number}}`` → (fixed, fixed_from)."""
    if raw is None:
        return {}, {}
    if not isinstance(raw, dict):
        report.err(path, "应为对象（输入名 → 数值）")
        return {}, {}
    fixed: dict[str, float] = {}
    links: dict[str, str] = {}
    for key, value in raw.items():
        spec = model.input(str(key))
        if spec is None:
            report.err(f"{path}.{key}", f"模型「{model.id}」没有这个输入")
            continue
        if isinstance(value, dict):
            source = str(value.get("from") or "")
            if not S._ID_RE.match(source):
                report.err(f"{path}.{key}.from", "要写前面某一步 save_as 的名字")
                continue
            default = S._sim_number(
                value.get("default"), report, f"{path}.{key}.default", spec.low, spec.high
            )
            if default is None:
                continue
            fixed[spec.id] = default
            links[spec.id] = source
            continue
        number = S._sim_number(value, report, f"{path}.{key}", spec.low, spec.high)
        if number is not None:
            fixed[spec.id] = number
    return fixed, links


def parse_layers(raw: Any, model_id: str, report: Report, path: str) -> list[str]:
    """Layer ids, each registered for the model's scene."""
    from app.services.pbl.sim.layers import LAYERS

    if raw is None:
        return []
    if not isinstance(raw, list):
        report.err(path, "应为辅助层 id 列表")
        return []
    known = LAYERS.get(model_id, {})
    out: list[str] = []
    for item in raw:
        layer = str(item)
        if layer not in known:
            names = " / ".join(known) or "（这个模型没有辅助层）"
            report.err(path, f"「{layer}」不是模型「{model_id}」的辅助层；可用：{names}")
            continue
        if layer not in out:
            out.append(layer)
    return out


def _parse_frames(
    raw: dict[str, Any], model: Any, model_id: str, report: Report, path: str
) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    carried: dict[str, float] = {}
    total = 0
    for here, item in S._objects(raw, "frames", report, path):
        values_raw = item.get("values") or {}
        if not isinstance(values_raw, dict):
            report.err(f"{here}values", "应为对象（输入名 → 数值）")
            values_raw = {}
        for key, value in values_raw.items():
            spec = model.input(str(key))
            if spec is None:
                report.err(f"{here}values.{key}", f"模型「{model_id}」没有这个输入")
                continue
            number = S._sim_number(value, report, f"{here}values.{key}", spec.low, spec.high)
            if number is not None:
                carried[spec.id] = number
        hold = item.get("hold_ms", 4000)
        if not isinstance(hold, int) or isinstance(hold, bool) or not 500 <= hold <= _FRAME_MS_MAX:
            report.err(f"{here}hold_ms", f"每帧停留 500~{_FRAME_MS_MAX} 毫秒")
            hold = 4000
        total += hold
        frames.append(
            {
                "caption_md": S._text(item, "caption_md", report, here, limit=200, required=True),
                # 每帧的值在前一帧基础上累加，作者只写变化的量。
                "values": dict(carried),
                "layers": parse_layers(item.get("layers"), model_id, report, f"{here}layers"),
                "hold_ms": hold,
            }
        )
    if not _FRAMES_MIN <= len(frames) <= _FRAMES_MAX:
        report.err(f"{path}frames", f"分镜应为 {_FRAMES_MIN}~{_FRAMES_MAX} 帧，现在 {len(frames)} 帧")
    if total > _TOTAL_MS_SOFT:
        report.warn(f"{path}frames", f"动画总长 {total / 1000:.0f} 秒，建议控制在 60 秒以内")
    return frames


def _choice(raw: Any, report: Report, path: str, *, need_right: bool = True) -> dict[str, Any]:
    """A choice question nested in another kind (reuses the ``choice`` validator)."""
    if not isinstance(raw, dict):
        report.err(path.rstrip("."), "应为对象（prompt_md + options）")
        return {"prompt_md": "", "options": [], "multi": False}
    inner = Report()
    parsed = S._step_choice(raw, inner, path)
    report.errors.extend(e for e in inner.errors if need_right or "correct" not in e)
    report.warnings.extend(inner.warnings)
    return {"prompt_md": S._text(raw, "prompt_md", report, path, limit=400, required=True), **parsed}


def parse_intent(raw: Any, report: Report, path: str) -> dict[str, Any] | None:
    """「先想后调」：调参前先回答先动哪个参数、为什么（v4.0.0，不阻塞）."""
    if raw is None:
        return None
    parsed = _choice(raw, report, path)
    return {**parsed, "multi": True}


def parse_clip(raw: Any, report: Report, path: str) -> dict[str, Any] | None:
    """A short storyboard offered as a hint after two failed attempts."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        report.err(path.rstrip("."), "应为对象（model + frames）")
        return None
    model, base = model_base(raw, report, path)
    if model is None:
        return None
    if base.get("fixed_from"):
        report.err(f"{path}fixed", "动画提示不能引用前面步骤的结果")
    return {**base, "frames": _parse_frames(raw, model, base["model"], report, path)}


# ---------------------------------------------------------------------------
# 内容校验
# ---------------------------------------------------------------------------


def _parse_explain(raw: dict[str, Any], report: Report, path: str) -> dict[str, Any]:
    """分镜讲解：在模型画面上一帧一帧讲清一个过程，可附一道小选择题."""
    model, base = model_base(raw, report, path)
    if model is None:
        return {**base, "frames": [], "check": None}
    check = raw.get("check")
    return {
        **base,
        "frames": _parse_frames(raw, model, base["model"], report, path),
        "check": _choice(check, report, f"{path}check.") if check is not None else None,
    }


def _bounded_params(
    raw: dict[str, Any], model: Any, report: Report, path: str, fixed: dict[str, float]
) -> list[dict[str, Any]]:
    params = S._sim_params(raw, model, report, path, fixed)
    return [{k: p[k] for k in ("id", "label", "unit", "min", "max")} for p in params]


def _reference(
    raw: dict[str, Any], params: list[dict[str, Any]], report: Report, path: str
) -> dict[str, float]:
    reference_raw = raw.get("reference")
    reference: dict[str, float] = {}
    if not isinstance(reference_raw, dict):
        report.err(f"{path}reference", "必填：一组正确的数，用来自检题目做得出来")
        return reference
    for param in params:
        value = S._sim_number(
            reference_raw.get(param["id"]), report, f"{path}reference.{param['id']}",
            param["min"], param["max"],
        )
        if value is not None:
            reference[param["id"]] = value
    return reference


def _parse_calc_verify(raw: dict[str, Any], report: Report, path: str) -> dict[str, Any]:
    """先算再验：学生用公式算出参数填进去，服务器带进模型跑，所有目标都达到就过.

    不提交前不给预览——要的是「算」，不是「试」。任何一条正确的推导都能过，因为判的是
    目标而不是精确值。
    """
    from app.services.pbl.sim import evaluate

    model, base = model_base(raw, report, path)
    empty = {**base, "params": [], "goals": [], "reference": {}, "formula_md": "", "layers": []}
    if model is None:
        return empty
    params = _bounded_params(raw, model, report, path, base["fixed"])
    goals = S._sim_goals(raw, model, report, path)
    reference = _reference(raw, params, report, path)
    step = {
        **base,
        "params": params,
        "goals": goals,
        "reference": reference,
        "formula_md": S._text(raw, "formula_md", report, path, limit=600),
        "layers": parse_layers(raw.get("layers"), base["model"], report, f"{path}layers"),
    }
    if goals and params and len(reference) == len(params) and not report.errors:
        _metrics, missed = evaluate({**step, "params": _as_sim(params)}, reference)
        if missed:
            labels = "、".join(g["label"] for g in goals if g["id"] in missed)
            report.err(f"{path}reference", f"这组数没有达到：{labels}。题目会做不出来")
    return step


def _as_sim(params: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bounded params in the shape :func:`values_for` reads."""
    return [{**p, "start": p.get("start", p["min"])} for p in params]


def _parse_diagnose(raw: dict[str, Any], report: Report, path: str) -> dict[str, Any]:
    """故障诊断：回放一个出毛病的配置，学生选原因、选修法；修法由模型复算是否真的修好."""
    from app.services.pbl.sim import evaluate

    model, base = model_base(raw, report, path)
    empty = {**base, "causes": [], "fixes": [], "goals": [], "layers": []}
    if model is None:
        return empty
    causes = _choice({"prompt_md": raw.get("cause_prompt") or "毛病出在哪？", "options": raw.get("causes")},
                     report, f"{path}causes.")
    fixes: list[dict[str, Any]] = []
    for index, (here, item) in enumerate(S._objects(raw, "fixes", report, path), start=1):
        apply_raw = item.get("apply")
        applied: dict[str, float] = {}
        if not isinstance(apply_raw, dict) or not apply_raw:
            report.err(f"{here}apply", "要写这个修法改了哪些输入：{输入名: 新数值}")
        else:
            for key, value in apply_raw.items():
                spec = model.input(str(key))
                if spec is None:
                    report.err(f"{here}apply.{key}", f"模型「{model.id}」没有这个输入")
                    continue
                number = S._sim_number(value, report, f"{here}apply.{key}", spec.low, spec.high)
                if number is not None:
                    applied[spec.id] = number
        fixes.append(
            {
                "id": str(item.get("id") or f"f{index}"),
                "text": S._text(item, "text", report, here, limit=200, required=True),
                "apply": applied,
                "feedback": S._text(item, "feedback", report, here, limit=300),
            }
        )
    if not 2 <= len(fixes) <= 5:
        report.err(f"{path}fixes", "修法应为 2~5 个")
    if len({f["id"] for f in fixes}) != len(fixes):
        report.err(f"{path}fixes", "修法 id 重复")
    goals = S._sim_goals(raw, model, report, path)
    step = {
        **base,
        "cause_prompt": causes["prompt_md"],
        "causes": causes["options"],
        "fix_prompt": S._text(raw, "fix_prompt", report, path, limit=300) or "怎么修？",
        "fixes": fixes,
        "goals": goals,
        "layers": parse_layers(raw.get("layers"), base["model"], report, f"{path}layers"),
    }
    if goals and fixes and not report.errors:
        _m, faulty_missed = evaluate({**step, "params": []}, None)
        if not faulty_missed:
            report.err(f"{path}fixed", "出毛病的配置已经达标了：学生看不出毛病")
        if not any(not _fix_run(step, fix)[1] for fix in fixes):
            report.err(f"{path}fixes", "没有一个修法真的能达标，题目做不出来")
    return step


def _fix_run(step: dict[str, Any], fix: dict[str, Any]) -> tuple[dict[str, float], list[str]]:
    from app.services.pbl.sim import evaluate

    return evaluate({**step, "fixed": {**step["fixed"], **fix["apply"]}, "params": []}, None)


def _parse_predict(raw: dict[str, Any], report: Report, path: str) -> dict[str, Any]:
    """先猜再验：先预测改一个量会怎样，再看真实结果，用一句话解释."""
    model, base = model_base(raw, report, path)
    mode = raw.get("mode") or "choice"
    empty = {**base, "mode": mode, "change": {}, "observe": "", "options": [], "multi": False,
             "curve_x": [], "keywords": [], "sample": "", "placeholder": "", "layers": []}
    if model is None:
        return empty
    change: dict[str, float] = {}
    change_raw = raw.get("change")
    if not isinstance(change_raw, dict) or not change_raw:
        report.err(f"{path}change", "要写改了什么：{输入名: 新数值}")
    else:
        for key, value in change_raw.items():
            spec = model.input(str(key))
            if spec is None:
                report.err(f"{path}change.{key}", f"模型「{model.id}」没有这个输入")
                continue
            number = S._sim_number(value, report, f"{path}change.{key}", spec.low, spec.high)
            if number is not None:
                change[spec.id] = number
    step: dict[str, Any] = {
        **empty,
        "change": change,
        "keywords": S._keywords(raw, report, path),
        "sample": S._text(raw, "sample", report, path, limit=500),
        "placeholder": S._text(raw, "placeholder", report, path, limit=100),
        "layers": parse_layers(raw.get("layers"), base["model"], report, f"{path}layers"),
    }
    observe = str(raw.get("observe") or "")
    if mode == "choice":
        if model.metric(observe) is None:
            names = " / ".join(m.id for m in model.metrics)
            report.err(f"{path}observe", f"应为模型的指标之一：{names}")
        parsed = S._step_choice(raw, report, path)
        step.update(observe=observe, options=parsed["options"], multi=parsed["multi"])
    elif mode == "curve":
        if base["model"] not in _CURVE_MODELS:
            report.err(f"{path}mode", "画曲线预测目前只支持云台 PID（gimbal_pid）和公式模型")
        if base["model"] == "formula":
            outputs = {o["id"] for o in base.get("spec", {}).get("outputs", [])}
            if observe not in outputs:
                report.err(f"{path}observe", f"应为公式模型的某条输出：{' / '.join(sorted(outputs))}")
        else:
            observe = "response"
        xs = [parse_number(x) for x in S._list(raw, "curve_x", report, path)]
        clean = [x for x in xs if x is not None and x > 0]
        if not 3 <= len(clean) <= 6 or len(clean) != len(xs) or clean != sorted(set(clean)):
            report.err(f"{path}curve_x", "要写 3~6 个从小到大、大于 0 的时刻")
        step.update(observe=observe, curve_x=clean)
    else:
        report.err(f"{path}mode", "应为 choice（选一个结果）或 curve（画出曲线）")
    return step


def _parse_formula_sim(raw: dict[str, Any], report: Report, path: str) -> dict[str, Any]:
    """写公式驱动模型：学生写的式子替换模型的一部分（钩子），在几种工况下都要达标."""
    from app.services.pbl.sim import evaluate

    model, base = model_base(raw, report, path)
    empty = {**base, "hook": "", "variables": [], "outputs": [], "cases": [], "reference_expr": [],
             "prefix": "", "layers": []}
    if model is None:
        return empty
    hook = model.hook(str(raw.get("hook") or ""))
    if hook is None:
        names = " / ".join(h.id for h in model.hooks) or "（这个模型没有公式钩子）"
        report.err(f"{path}hook", f"应为模型「{model.id}」的公式钩子之一：{names}")
        return empty
    labels = dict(zip(hook.inputs, hook.labels or hook.inputs, strict=False))
    variables: list[dict[str, str]] = []
    for item in S._list(raw, "variables", report, path):
        name = str(item.get("name") if isinstance(item, dict) else item)
        if name not in hook.inputs:
            report.err(f"{path}variables", f"「{name}」不是钩子的输入；可用：{', '.join(hook.inputs)}")
            continue
        label = item.get("label") if isinstance(item, dict) else None
        variables.append({"name": name, "label": str(label or labels.get(name, name))[:40]})
    if not variables:
        report.err(f"{path}variables", "至少给学生一个能用的变量")
    allowed = {v["name"] for v in variables}
    ref_raw = raw.get("reference_expr")
    refs = [ref_raw] if isinstance(ref_raw, str) else ref_raw if isinstance(ref_raw, list) else []
    if len(refs) != len(hook.outputs):
        report.err(f"{path}reference_expr", f"要写 {len(hook.outputs)} 条参考式（{', '.join(hook.outputs)}）")
    for index, text in enumerate(refs, start=1):
        compiled, why = compile_expr(text, allowed)
        if compiled is None:
            report.err(f"{path}reference_expr[{index}]", f"参考式有误：{why}")
    cases: list[dict[str, Any]] = []
    for index, (here, item) in enumerate(S._objects(raw, "cases", report, path), start=1):
        fixed, links = parse_fixed(item.get("fixed"), model, report, f"{here}fixed")
        if links:
            report.err(f"{here}fixed", "工况里的常量不能引用前面步骤的结果")
        cases.append(
            {
                "id": str(item.get("id") or f"c{index}"),
                "label": S._text(item, "label", report, here, limit=40) or f"工况 {index}",
                "fixed": fixed,
                "goals": S._sim_goals(item, model, report, here),
            }
        )
    if not 1 <= len(cases) <= 4:
        report.err(f"{path}cases", "工况应为 1~4 个")
    step = {
        **base,
        "hook": hook.id,
        "hook_label": hook.label,
        "variables": variables,
        "outputs": list(hook.outputs),
        "cases": cases,
        "reference_expr": [str(t) for t in refs],
        "prefix": S._text(raw, "prefix", report, path, limit=20),
        "layers": parse_layers(raw.get("layers"), base["model"], report, f"{path}layers"),
    }
    if cases and not report.errors:
        hooks = _hooks(step, step["reference_expr"])
        assert hooks is not None
        for case in cases:
            _m, missed = evaluate(_case_step(step, case), None, hooks)
            if missed:
                report.err(f"{path}reference_expr", f"参考式在「{case['label']}」下没有达标，题目做不出来")
        zero = _hooks(step, ["0"] * len(hook.outputs))
        assert zero is not None
        if all(not evaluate(_case_step(step, c), None, zero)[1] for c in cases):
            report.err(f"{path}cases", "写 0 也能在所有工况下达标：题目没有区分度")
    return step


def _case_step(step: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
    return {
        "model": step["model"],
        **({"spec": step["spec"]} if "spec" in step else {}),
        "fixed": {**step["fixed"], **case["fixed"]},
        "params": [],
        "goals": case["goals"],
    }


def _hooks(step: dict[str, Any], texts: list[str]) -> dict[str, Any] | None:
    allowed = {v["name"] for v in step["variables"]}
    fns = []
    for text in texts:
        compiled, _why = compile_expr(text, allowed)
        if compiled is None:
            return None
        fns.append(compiled)

    def call(env: dict[str, float]) -> list[float] | None:
        out: list[float] = []
        for fn in fns:
            value = fn(env)
            if value is None:
                return None
            out.append(value)
        return out

    return {step["hook"]: call}


def _parse_fit(raw: dict[str, Any], report: Report, path: str) -> dict[str, Any]:
    """拟合实测数据：调参数让模型曲线贴住带噪声的数据点.

    数据在**校验时**由服务器用 ``truth`` + 固定种子噪声生成，存进内容；``truth`` 永不下发。
    """
    from app.services.pbl.sim.core import Lcg

    x_name = str(raw.get("x") or "t")
    constants: dict[str, float] = {}
    for key, value in (raw.get("constants") or {}).items() if isinstance(raw.get("constants"), dict) else []:
        number = parse_number(value)
        if number is None or not S._ID_RE.match(str(key)):
            report.err(f"{path}constants.{key}", "常量应为 名字: 数字")
            continue
        constants[str(key)] = number
    params: list[dict[str, Any]] = []
    for here, item in S._objects(raw, "params", report, path):
        pid = str(item.get("id") or "")
        low, high = parse_number(item.get("min")), parse_number(item.get("max"))
        if not S._ID_RE.match(pid) or pid in constants or pid == x_name:
            report.err(f"{here}id", "参数名不合法或与常量 / 自变量重名")
            continue
        if low is None or high is None or high <= low:
            report.err(f"{here}max", "要写 min < max")
            continue
        step_v = parse_number(item.get("step")) or (high - low) / 100
        start = parse_number(item.get("start"))
        start = low if start is None or not low <= start <= high else start
        params.append(
            {
                "id": pid,
                "label": S._text(item, "label", report, here, limit=40) or pid,
                "unit": S._text(item, "unit", report, here, limit=12),
                "min": low,
                "max": high,
                "step": step_v,
                "start": start,
            }
        )
    if not 1 <= len(params) <= 4:
        report.err(f"{path}params", "要拟合的参数应为 1~4 个")
    allowed = {p["id"] for p in params} | set(constants) | {x_name}
    target = str(raw.get("target") or "")
    compiled, why = compile_expr(target, allowed)
    if compiled is None:
        report.err(f"{path}target", f"拟合式有误：{why}")
    truth_raw = raw.get("truth") if isinstance(raw.get("truth"), dict) else {}
    truth: dict[str, float] = {}
    for param in params:
        value = parse_number(truth_raw.get(param["id"]))
        if value is None or not param["min"] <= value <= param["max"]:
            report.err(f"{path}truth.{param['id']}", "必填，且要在滑块范围内")
            continue
        truth[param["id"]] = value
    if raw.get("samples") is None and isinstance(raw.get("data"), list):
        # 规范化后的内容只留 data：采样点从数据里取回，数据再由 truth + 种子重算（结果相同）。
        samples = [parse_number(p[0]) if isinstance(p, list) and p else None for p in raw["data"]]
    else:
        samples = [parse_number(x) for x in S._list(raw, "samples", report, path)]
    xs = [x for x in samples if x is not None]
    if not 3 <= len(xs) <= 40 or len(xs) != len(samples):
        report.err(f"{path}samples", "采样点应为 3~40 个数字")
    noise = parse_number(raw.get("noise")) or 0.0
    seed = raw.get("seed", 1)
    if noise < 0 or not isinstance(seed, int) or isinstance(seed, bool):
        report.err(f"{path}noise", "noise 应为不小于 0 的数字，seed 应为整数")
        noise, seed = 0.0, 1
    tol_raw = raw.get("tolerance") if isinstance(raw.get("tolerance"), dict) else {}
    if tol_raw.get("kind") in ("rel", "rmse"):
        tol_raw = {tol_raw["kind"]: tol_raw.get("value")}
    tolerance: dict[str, Any] = {}
    if "rel" in tol_raw and parse_number(tol_raw["rel"]) is not None and 0 < float(tol_raw["rel"]) <= 0.5:
        tolerance = {"kind": "rel", "value": float(tol_raw["rel"])}
    elif "rmse" in tol_raw and parse_number(tol_raw["rmse"]) is not None and float(tol_raw["rmse"]) > 0:
        tolerance = {"kind": "rmse", "value": float(tol_raw["rmse"])}
    else:
        report.err(f"{path}tolerance", "要写 {\"rel\": 0~0.5}（每个参数的相对误差）或 {\"rmse\": 正数}")
    save_raw = raw.get("save_as")
    save: dict[str, str] = {}
    if isinstance(save_raw, str):
        if len(params) != 1:
            report.err(f"{path}save_as", "有多个参数时 save_as 要写成 {名字: 参数 id}")
        elif S._ID_RE.match(save_raw):
            save = {save_raw: params[0]["id"]}
    elif isinstance(save_raw, dict):
        for key, pid in save_raw.items():
            if not S._ID_RE.match(str(key)) or pid not in {p["id"] for p in params}:
                report.err(f"{path}save_as.{key}", "应为 名字: 参数 id")
                continue
            save[str(key)] = str(pid)
    elif save_raw is not None:
        report.err(f"{path}save_as", "应为名字，或 {名字: 参数 id}")
    data: list[list[float]] = []
    if compiled is not None and len(truth) == len(params) and xs and not report.errors:
        rng = Lcg(seed)
        for x in xs:
            clean = compiled({**constants, **truth, x_name: x})
            if clean is None:
                report.err(f"{path}target", f"真实参数在 {x_name}={x:g} 处算不出值")
                break
            data.append([x, round(clean + noise * rng.gauss(), 6)])
    step = {
        "target": target,
        "x": x_name,
        "x_label": S._text(raw, "x_label", report, path, limit=40) or x_name,
        "y_label": S._text(raw, "y_label", report, path, limit=40) or "y",
        "constants": constants,
        "params": params,
        "truth": truth,
        "noise": noise,
        "seed": seed,
        "data": data,
        "tolerance": tolerance,
        "save_as": save,
    }
    if data and tolerance:
        if not _fit_pass(step, truth):
            report.err(f"{path}tolerance", "用真实参数都达不到这个精度：放宽 rmse，或减小噪声")
        if _fit_pass(step, {p["id"]: p["start"] for p in params}):
            report.err(f"{path}params", "起始参数已经达标，学生不用动手就能通过")
    return step


def _fit_rmse(step: dict[str, Any], values: dict[str, float]) -> float | None:
    compiled, _why = compile_expr(step["target"])
    if compiled is None or not step["data"]:
        return None
    total = 0.0
    for x, y in step["data"]:
        got = compiled({**step["constants"], **values, step["x"]: x})
        if got is None:
            return None
        total += (got - y) ** 2
    return math.sqrt(total / len(step["data"]))


def _fit_pass(step: dict[str, Any], values: dict[str, float]) -> bool:
    tol = step["tolerance"]
    if tol.get("kind") == "rel":
        return all(
            abs(values[pid] - truth) <= tol["value"] * max(abs(truth), 1e-12)
            for pid, truth in step["truth"].items()
        )
    rmse = _fit_rmse(step, values)
    return rmse is not None and rmse <= tol.get("value", 0)


PARSERS: Final[dict[str, Any]] = {
    "explain": _parse_explain,
    "calc_verify": _parse_calc_verify,
    "diagnose": _parse_diagnose,
    "predict": _parse_predict,
    "formula_sim": _parse_formula_sim,
    "fit": _parse_fit,
}


def check_links(steps: list[dict[str, Any]], carry_keys: set[str], report: Report) -> None:
    """Every ``{"from": key}`` must name a ``save_as`` of an earlier step or a ``carry_in`` key."""
    known = set(carry_keys)
    for index, step in enumerate(steps, start=1):
        for input_id, key in (step.get("fixed_from") or {}).items():
            if key not in known:
                report.err(
                    f"steps[{index}].fixed.{input_id}",
                    f"「{key}」不是前面任何一步 save_as 的名字，也不在 carry_in 里",
                )
        known |= set((step.get("save_as") or {}).keys())


# ---------------------------------------------------------------------------
# 判题
# ---------------------------------------------------------------------------


def _choice_verdict(spec: dict[str, Any], chosen: list[str]) -> tuple[bool, str, list[str]]:
    """(right, feedback of the first wrong pick, wrong ids)."""
    right = {o["id"] for o in spec["options"] if o["correct"]}
    picked = set(chosen)
    if picked == right:
        return True, "", []
    wrong = sorted(picked - right)
    feedback = next(
        (o["feedback"] for o in spec["options"] if o["id"] in wrong and o["feedback"]), ""
    )
    if not feedback and picked < right:
        feedback = "还有该选的没选上。"
    return False, feedback or "再想想：哪一个才说得通？", wrong


def _ids(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def _metrics_text(step: dict[str, Any], metrics: dict[str, float]) -> str:
    from app.services.pbl.sim import model_for

    model = model_for(step)
    used = {g["metric"] for g in step.get("goals", [])} or {m.id for m in model.metrics}
    return "、".join(
        f"{m.label} {_fmt(metrics[m.id])}{m.unit}" for m in model.metrics if m.id in used
    )


def _check_explain(step: dict[str, Any], answer: Any) -> dict[str, Any]:
    seen = answer.get("seen") if isinstance(answer, dict) else None
    need = len(step["frames"])
    if not isinstance(seen, int) or isinstance(seen, bool) or seen < need:
        left = need - (seen if isinstance(seen, int) and not isinstance(seen, bool) else 0)
        return _result(UNREADABLE, f"先把动画看完：还有 {max(1, left)} 帧没看。")
    if step["check"] is None:
        return _result(CORRECT)
    chosen = _ids(answer.get("check"))
    if not chosen:
        return _result(UNREADABLE, "看完了，回答一下下面的小问题。")
    right, feedback, wrong = _choice_verdict(step["check"], chosen)
    return _result(CORRECT) if right else _result(INCORRECT, feedback, wrong)


def _number_values(step: dict[str, Any], answer: Any) -> tuple[dict[str, float] | None, str]:
    raw = answer.get("values") if isinstance(answer, dict) else None
    if not isinstance(raw, dict):
        return None, "先把算出的数填进去。"
    values: dict[str, float] = {}
    for param in step["params"]:
        number = parse_number(raw.get(param["id"]), param.get("unit", ""))
        if number is None:
            return None, f"「{param['label']}」没读到数字，只填数字（单位可写可不写）。"
        if not param["min"] - 1e-9 <= number <= param["max"] + 1e-9:
            span = f"{_fmt(param['min'])}~{_fmt(param['max'])}{param['unit']}"
            return None, f"「{param['label']}」= {_fmt(number)} 超出了这台设备的范围（{span}），检查一下算式。"
        values[param["id"]] = number
    return values, ""


def _check_calc_verify(step: dict[str, Any], answer: Any) -> dict[str, Any]:
    from app.services.pbl.sim import evaluate

    values, why = _number_values(step, answer)
    if values is None:
        return _result(UNREADABLE, why)
    metrics, missed = evaluate({**step, "params": _as_sim(step["params"])}, values)
    replay = {"values": values, "metrics": metrics, "missed": missed}
    if not missed:
        return _result(CORRECT, f"带进模型跑出来：{_metrics_text(step, metrics)}。", replay=replay)
    goal = next(g for g in step["goals"] if g["id"] == missed[0])
    mine = "、".join(f"{p['label']} = {_fmt(values[p['id']])}{p['unit']}" for p in step["params"])
    head = f"按你算的 {mine}，模型跑出来：{_metrics_text(step, metrics)}，还差「{goal['label']}」。"
    ask = goal.get("ask") or "回到公式检查一下：是哪一步的数代错了，还是公式本身用错了？"
    return _result(INCORRECT, head + ask, missed, replay=replay)


def _check_diagnose(step: dict[str, Any], answer: Any) -> dict[str, Any]:
    if not isinstance(answer, dict):
        return _result(UNREADABLE, "先选出原因和修法。")
    causes = _ids(answer.get("cause"))
    fix_ids = _ids(answer.get("fix"))
    fix = next((f for f in step["fixes"] if fix_ids and f["id"] == fix_ids[0]), None)
    if not causes or fix is None:
        return _result(UNREADABLE, "原因和修法都要选一个。")
    right, cause_feedback, wrong = _choice_verdict({"options": step["causes"]}, causes)
    metrics, missed = _fix_run(step, fix)
    replay = {"values": {**step["fixed"], **fix["apply"]}, "metrics": metrics, "missed": missed,
              "fix": fix["id"]}
    fixed_ok = not missed
    if right and fixed_ok:
        return _result(CORRECT, f"按这个修法改完：{_metrics_text(step, metrics)}，毛病没了。", replay=replay)
    parts: list[str] = []
    if not right:
        parts.append(f"原因没找对。{cause_feedback}")
    if fixed_ok:
        parts.append("你选的修法本身是管用的。")
    else:
        goal = next(g for g in step["goals"] if g["id"] == missed[0])
        parts.append(
            f"按「{fix['text']}」改完再跑：{_metrics_text(step, metrics)}，还是没达到「{goal['label']}」。"
            + (fix["feedback"] or "")
        )
    return _result(INCORRECT, "".join(parts), wrong + ([] if fixed_ok else [fix["id"]]), replay=replay)


def _check_formula_sim(step: dict[str, Any], answer: Any) -> dict[str, Any]:
    from app.services.pbl.sim import evaluate, model_for, run_failed

    texts = answer.get("exprs") if isinstance(answer, dict) else answer
    texts = [texts] if isinstance(texts, str) else texts
    if not isinstance(texts, list) or len(texts) != len(step["outputs"]):
        return _result(UNREADABLE, f"要写 {len(step['outputs'])} 条式子。")
    allowed = {v["name"] for v in step["variables"]}
    for index, text in enumerate(texts):
        compiled, why = compile_expr(text, allowed)
        if compiled is None:
            label = step["outputs"][index] if len(texts) > 1 else "式子"
            return _result(UNREADABLE, f"{label}：{why}")
    hooks = _hooks(step, [str(t) for t in texts])
    assert hooks is not None
    rows: list[dict[str, Any]] = []
    first_fail: tuple[dict[str, Any], dict[str, float], list[str]] | None = None
    for case in step["cases"]:
        case_step = _case_step(step, case)
        metrics, missed = evaluate(case_step, None, hooks)
        failed = run_failed(metrics)
        rows.append({"id": case["id"], "label": case["label"], "metrics": metrics,
                     "missed": missed, "failed": failed})
        if missed and first_fail is None:
            first_fail = (case, metrics, missed)
    replay = {"cases": rows}
    if first_fail is None:
        return _result(CORRECT, f"{len(rows)} 种工况全部达标。", replay=replay)
    case, metrics, missed = first_fail
    case_step = _case_step(step, case)
    if run_failed(metrics):
        head = f"在「{case['label']}」下，你的式子算不出数（多半是除以了 0 或开了负数的根号）。"
    else:
        goal = next(g for g in case["goals"] if g["id"] == missed[0])
        head = (
            f"在「{case['label']}」下跑出来：{_metrics_text(case_step, metrics)}，"
            f"还差「{goal['label']}」。"
        )
    model = model_for(case_step)
    hook = model.hook(step["hook"])
    probe = _probe(step, case_step, hook.inputs if hook else ())
    mine = hooks[step["hook"]](probe)
    if mine is not None:
        shown = "、".join(f"{v['name']}={_fmt(probe[v['name']])}" for v in step["variables"])
        outs = "、".join(f"{name}={_fmt(val)}" for name, val in zip(step["outputs"], mine, strict=True))
        head += f"举个例子：当 {shown} 时，你的式子给出 {outs}。想想这时候设备该怎么动。"
    return _result(INCORRECT, head, [r["id"] for r in rows if r["missed"]], replay=replay)


def _probe(step: dict[str, Any], case_step: dict[str, Any], inputs: tuple[str, ...]) -> dict[str, float]:
    """A sample point for feedback: model constants where names match, first free input = 10."""
    from app.services.pbl.sim import model_for, values_for

    values = values_for(model_for(case_step), case_step)
    env: dict[str, float] = {}
    free_set = False
    for name in inputs:
        if name in values:
            env[name] = values[name]
        elif not free_set:
            env[name] = 10.0
            free_set = True
        else:
            env[name] = 0.0
    return env


def _check_fit(step: dict[str, Any], answer: Any) -> dict[str, Any]:
    raw = answer.get("values") if isinstance(answer, dict) else None
    if not isinstance(raw, dict):
        return _result(UNREADABLE, "拖动滑块让曲线贴住数据点，再提交。")
    values: dict[str, float] = {}
    for param in step["params"]:
        number = parse_number(raw.get(param["id"]))
        if number is None or not param["min"] - 1e-9 <= number <= param["max"] + 1e-9:
            return _result(UNREADABLE, f"「{param['label']}」没读到或超出了滑块范围。")
        values[param["id"]] = number
    rmse = _fit_rmse(step, values)
    if rmse is None:
        return _result(UNREADABLE, "这组参数让曲线算不出值，换一组试试。")
    if _fit_pass(step, values):
        save = {key: values[pid] for key, pid in step["save_as"].items()}
        msg = f"曲线和数据的均方根误差 {_fmt(rmse)}。"
        if save:
            msg += "你拟合出的 " + "、".join(f"{k} = {_fmt(v)}" for k, v in save.items()) + " 会带到后面的步骤里用。"
        return _result(CORRECT, msg, save=save, replay={"rmse": rmse})
    tol = step["tolerance"]
    if tol["kind"] == "rmse":
        head = f"曲线和数据的均方根误差是 {_fmt(rmse)}，要求不超过 {_fmt(tol['value'])}。"
    else:
        head = f"曲线和数据的均方根误差是 {_fmt(rmse)}，还没贴紧。"
    return _result(
        INCORRECT,
        head + "看看曲线在哪一段离数据点最远：开头偏离通常是一个参数的事，末尾偏离通常是另一个。",
        replay={"rmse": rmse},
    )


def check(step: dict[str, Any], answer: Any) -> dict[str, Any]:
    """Deterministic verdict for the new kinds (``predict`` is handled in sessions)."""
    kind = step["kind"]
    if kind == "explain":
        return _check_explain(step, answer)
    if kind == "calc_verify":
        return _check_calc_verify(step, answer)
    if kind == "diagnose":
        return _check_diagnose(step, answer)
    if kind == "formula_sim":
        return _check_formula_sim(step, answer)
    return _check_fit(step, answer)


def _sample_curve(step: dict[str, Any], values: dict[str, float], xs: list[float]) -> list[float] | None:
    from app.services.pbl.sim import model_for
    from app.services.pbl.sim.formula import _sample, run_spec
    from app.services.pbl.sim.models import gimbal_response

    values = {**model_for(step).defaults(), **values}
    if step["model"] == "formula":
        _metrics, trace = run_spec(step["spec"], values)
        ts, ys = trace["t"], trace[step["observe"]]
    else:
        ts, ys = gimbal_response(values)
    if not ts:
        return None
    return [_sample(ts, ys, x) for x in xs]


def predict_reveal(step: dict[str, Any], prediction: Any) -> dict[str, Any] | None:
    """Run before/after and score the prediction (evidence only, never blocks).

    Returns:
        dict | None: None when the prediction is unreadable.
    """
    from app.services.pbl.sim import model_for, values_for

    model = model_for(step)
    before_step = {**step, "params": []}
    before = values_for(model, before_step)
    after = {**before, **step["change"]}
    out: dict[str, Any] = {"before": before, "after": after}
    if step["mode"] == "choice":
        chosen = _ids(prediction)
        if not chosen:
            return None
        right, _fb, _wrong = _choice_verdict(step, chosen)
        out.update(
            prediction=chosen,
            prediction_ok=right,
            metrics_before=model.run(before),
            metrics_after=model.run(after),
        )
        return out
    points = prediction if isinstance(prediction, list) else []
    ys: list[float] = []
    for point in points:
        y = parse_number(point[1] if isinstance(point, (list, tuple)) and len(point) == 2 else point)
        if y is None:
            return None
        ys.append(y)
    if len(ys) != len(step["curve_x"]):
        return None
    actual = _sample_curve(step, after, step["curve_x"])
    if actual is None:
        return None
    scale = max(1e-9, max(abs(a) for a in actual))
    err = sum(abs(a - b) for a, b in zip(actual, ys, strict=True)) / len(ys) / scale
    out.update(prediction=ys, prediction_ok=err <= 0.2, actual=actual,
               metrics_before=model.run(before), metrics_after=model.run(after))
    return out


# ---------------------------------------------------------------------------
# 学生视图与参考答案
# ---------------------------------------------------------------------------


def public_choice_scopes(step: dict[str, Any]) -> dict[str, list[str]]:
    """Option lists whose ids are shown as public ids: ``{scope suffix: authored ids}``."""
    kind = step["kind"]
    out: dict[str, list[str]] = {}
    if kind == "explain" and step.get("check"):
        out["check"] = [o["id"] for o in step["check"]["options"]]
    elif kind == "diagnose":
        out["cause"] = [o["id"] for o in step["causes"]]
        out["fix"] = [f["id"] for f in step["fixes"]]
    elif kind == "predict" and step["mode"] == "choice":
        out["prediction"] = [o["id"] for o in step["options"]]
    if step.get("intent"):
        out["intent"] = [o["id"] for o in step["intent"]["options"]]
    return out


def _scene_face(step: dict[str, Any]) -> dict[str, Any]:
    from app.services.pbl.sim import model_for

    model = model_for(step)
    face: dict[str, Any] = {
        "model": step["model"],
        "fixed": dict(step["fixed"]),
        "metrics": [{"id": m.id, "label": m.label, "unit": m.unit} for m in model.metrics],
        "layers": list(step.get("layers", [])),
    }
    if step["model"] == "formula":
        face["spec"] = step["spec"]
    if step.get("fixed_from"):
        face["carried"] = carried_face(step)
    return face


def carried_face(step: dict[str, Any]) -> list[dict[str, Any]]:
    """Constants that came from the learner's own earlier result (shown so they know which value is in use)."""
    from app.services.pbl.sim import model_for

    model = model_for(step)
    out = []
    for input_id, key in (step.get("fixed_from") or {}).items():
        spec = model.input(input_id)
        out.append(
            {
                "key": key,
                "label": spec.label if spec else input_id,
                "unit": spec.unit if spec else "",
                "value": step["fixed"].get(input_id),
            }
        )
    return out


def _goals_face(goals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: g[k] for k in ("id", "metric", "op", "value", "label")} for g in goals]


def _options_face(code: str, scope: str, options: list[dict[str, Any]]) -> list[dict[str, str]]:
    from app.services.pbl.projection import public_id

    out = [{"id": public_id(code, scope, o["id"]), "text": o["text"]} for o in options]
    out.sort(key=lambda o: o["id"])
    return out


def view(code: str, step: dict[str, Any]) -> dict[str, Any]:
    """What a learner may see of a new-kind step (never references, truths or correct flags)."""
    kind = step["kind"]
    sid = step["id"]
    if kind == "explain":
        face = {**_scene_face(step), "frames": step["frames"]}
        if step["check"]:
            face["check"] = {
                "prompt_md": step["check"]["prompt_md"],
                "options": _options_face(code, f"{sid}.check", step["check"]["options"]),
                "multi": step["check"]["multi"],
            }
        return face
    if kind == "calc_verify":
        return {
            **_scene_face(step),
            "params": [{k: p[k] for k in ("id", "label", "unit", "min", "max")} for p in step["params"]],
            "goals": _goals_face(step["goals"]),
            "formula_md": step["formula_md"],
        }
    if kind == "diagnose":
        return {
            **_scene_face(step),
            "goals": _goals_face(step["goals"]),
            "cause_prompt": step["cause_prompt"],
            "causes": _options_face(code, f"{sid}.cause", step["causes"]),
            "fix_prompt": step["fix_prompt"],
            "fixes": _options_face(code, f"{sid}.fix", step["fixes"]),
        }
    if kind == "predict":
        face = {
            **_scene_face(step),
            "mode": step["mode"],
            "change": dict(step["change"]),
            "observe": step["observe"],
            "placeholder": step["placeholder"],
        }
        if step["mode"] == "choice":
            face["options"] = _options_face(code, f"{sid}.prediction", step["options"])
            face["multi"] = step["multi"]
        else:
            face["curve_x"] = list(step["curve_x"])
        return face
    if kind == "formula_sim":
        return {
            **_scene_face(step),
            "hook": step["hook"],
            "hook_label": step["hook_label"],
            "variables": step["variables"],
            "outputs": step["outputs"],
            "prefix": step["prefix"],
            "cases": [
                {"id": c["id"], "label": c["label"], "fixed": c["fixed"], "goals": _goals_face(c["goals"])}
                for c in step["cases"]
            ],
        }
    return {
        "target": step["target"],
        "x_var": step["x"],
        "x_label": step["x_label"],
        "y_label": step["y_label"],
        "constants": step["constants"],
        "fit_params": step["params"],
        "data": step["data"],
        "tolerance": step["tolerance"],
        "save_as": list(step["save_as"].keys()),
    }


def answer_md(step: dict[str, Any]) -> str:
    """Reference shown after the learner confirms 「看答案」."""
    kind = step["kind"]
    if kind == "explain":
        if not step["check"]:
            return "**这一步是看动画**\n\n把每一帧看完就算完成。"
        right = [o["text"] for o in step["check"]["options"] if o["correct"]]
        return "**正确答案**\n\n" + "\n".join(f"- {t}" for t in right)
    if kind == "calc_verify":
        rows = [f"- {p['label']}：{_fmt(step['reference'][p['id']])}{p['unit']}"
                for p in step["params"] if p["id"] in step["reference"]]
        return "**一组正确的数**\n\n" + "\n".join(rows) + "\n\n能达标的数不止这一组，关键是推导过程。"
    if kind == "diagnose":
        cause = "；".join(o["text"] for o in step["causes"] if o["correct"])
        fixes = [f["text"] for f in step["fixes"] if not _fix_run(step, f)[1]]
        return f"**原因**\n\n{cause}\n\n**管用的修法**\n\n" + "\n".join(f"- {t}" for t in fixes)
    if kind == "predict":
        sample = step["sample"] or "说清楚改动通过什么机制影响了结果。"
        return f"**参考解释**\n\n{sample}"
    if kind == "formula_sim":
        refs = "\n".join(f"- ${name} = {_latex(t)}$" for name, t in zip(step["outputs"], step["reference_expr"], strict=True))
        return f"**参考式**\n\n{refs}\n\n写法不唯一：只要在所有工况下达标都算对。"
    rows = [f"- {p['label']}：{_fmt(step['truth'][p['id']])}{p['unit']}" for p in step["params"]]
    return "**生成数据用的真实参数**\n\n" + "\n".join(rows)


def _latex(text: str) -> str:
    compiled, _why = compile_expr(text)
    return compiled.latex() if compiled is not None else text


def facts(step: dict[str, Any]) -> str:
    """The step in words for the coach: what the learner is asked, never the answer."""
    kind = step["kind"]
    if kind == "explain":
        return f"动画讲解，共 {len(step['frames'])} 帧：" + " / ".join(f["caption_md"] for f in step["frames"][:6])
    if kind in ("calc_verify", "diagnose"):
        goals = "；".join(g["label"] for g in step["goals"])
        if kind == "calc_verify":
            knobs = "、".join(p["label"] for p in step["params"])
            return f"先算再验：学生要算出 {knobs}，带进模型后要满足：{goals}。可用公式提示：{step['formula_md']}"
        causes = " / ".join(o["text"] for o in step["causes"])
        return f"故障诊断：候选原因 {causes}；修好的标准：{goals}"
    if kind == "predict":
        change = "、".join(f"{k}→{_fmt(v)}" for k, v in step["change"].items())
        return f"先猜再验：改动 {change}，预测 {step['observe']} 会怎样，再用一句话解释"
    if kind == "formula_sim":
        names = "、".join(f"{v['name']}（{v['label']}）" for v in step["variables"])
        cases = "；".join(c["label"] for c in step["cases"])
        return f"写公式：{step['hook_label']}，可用变量 {names}；要在这些工况下都达标：{cases}"
    names = "、".join(p["label"] for p in step["params"])
    return f"拟合数据：调 {names}，让 {step['target']} 的曲线贴住 {len(step['data'])} 个带噪声的数据点"
