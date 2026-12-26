"""Declarative formula models: ``model: "formula"`` with an inline ``spec`` (v4.0.0).

作者（或 AI 课程工作室）不写代码，只写几条表达式就能搭一个简单实验::

    {"states": [{"id": "x", "label": "水平位置", "init": "0"}, ...],
     "params": [{"id": "k", "label": "阻力系数", "unit": "1/m", "default": 0.02,
                 "low": 0, "high": 0.2}, ...],
     "derivatives": {"x": "vx", "vx": "-k*sqrt(vx^2+vy^2)*vx", ...},
     "outputs": [{"id": "y", "label": "高度", "unit": "m", "expr": "y"}],
     "metrics": [{"id": "y_end", "label": "终点高度", "unit": "m",
                  "of": "y", "kind": "final"}],
     "dt": 0.001, "duration": 1.0}

前向欧拉定步长积分（与内置模型同一写法），步数 ≤ 20000。表达式全部经过
:mod:`app.services.pbl.expr`；算不出来的值（除零、溢出）让该次运行的指标变成
``-999``，判题据此报「算不出」，从不抛异常。前端 ``frontend/src/sim/formula.ts`` 逐行对应。
"""

from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from typing import Any, Final

from app.services.pbl.expr import Compiled, compile_expr
from app.services.pbl.sim.core import MAX_STEPS, Input, Metric, SimModel

__all__ = [
    "FAILED",
    "METRIC_KINDS",
    "formula_model",
    "run_spec",
    "validate_spec",
]

MAX_STATES: Final[int] = 6
MAX_PARAMS: Final[int] = 8
MAX_OUTPUTS: Final[int] = 4
MAX_METRICS: Final[int] = 6
MAX_DATA: Final[int] = 40
#: 算不出来时指标的取值（与前端一致）。
FAILED: Final[float] = -999.0
METRIC_KINDS: Final[dict[str, str]] = {
    "final": "终值",
    "max": "最大值",
    "min": "最小值",
    "time_to": "首次到达某值的时刻",
    "rmse_to": "与数据的均方根误差",
}
_ID_RE: Final = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,23}$")
_RESERVED: Final[frozenset[str]] = frozenset({"t", "pi", "e"})


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    if isinstance(value, str):
        try:
            parsed = float(value)
        except ValueError:
            return None
        return parsed if math.isfinite(parsed) else None
    return None


def _label(item: dict[str, Any], key: str, limit: int) -> str:
    value = item.get(key)
    return value.strip()[:limit] if isinstance(value, str) else ""


def validate_spec(raw: Any) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """Normalise a formula-model spec.

    Returns:
        tuple[dict, list]: the normalised spec and ``(path, message)`` errors.
    """
    errors: list[tuple[str, str]] = []
    if not isinstance(raw, dict):
        return {}, [("spec", "应为对象（公式模型的声明）")]

    def err(path: str, msg: str) -> None:
        errors.append((f"spec.{path}", msg))

    states: list[dict[str, Any]] = []
    params: list[dict[str, Any]] = []
    raw_states = raw.get("states") if isinstance(raw.get("states"), list) else []
    raw_params = raw.get("params") if isinstance(raw.get("params"), list) else []
    if not 1 <= len(raw_states) <= MAX_STATES:
        err("states", f"状态量应为 1~{MAX_STATES} 个")
    if len(raw_params) > MAX_PARAMS:
        err("params", f"参数最多 {MAX_PARAMS} 个")
    for i, item in enumerate(raw_params[:MAX_PARAMS], start=1):
        here = f"params[{i}]."
        if not isinstance(item, dict):
            err(f"params[{i}]", "应为对象")
            continue
        pid = str(item.get("id") or "")
        low, high, default = _num(item.get("low")), _num(item.get("high")), _num(item.get("default"))
        if not _ID_RE.match(pid) or pid in _RESERVED:
            err(f"{here}id", "参数名应为字母开头的字母/数字/下划线，且不能是 t、pi、e")
            continue
        if low is None or high is None or default is None or not low <= default <= high:
            err(here.rstrip("."), "要写 low ≤ default ≤ high 三个数字")
            continue
        params.append(
            {
                "id": pid,
                "label": _label(item, "label", 40) or pid,
                "unit": _label(item, "unit", 12),
                "default": default,
                "low": low,
                "high": high,
            }
        )
    param_ids = {p["id"] for p in params}
    for i, item in enumerate(raw_states[:MAX_STATES], start=1):
        here = f"states[{i}]."
        if not isinstance(item, dict):
            err(f"states[{i}]", "应为对象")
            continue
        sid = str(item.get("id") or "")
        if not _ID_RE.match(sid) or sid in _RESERVED or sid in param_ids:
            err(f"{here}id", "状态名应为字母开头、不与参数重名，且不能是 t、pi、e")
            continue
        init = item.get("init", 0)
        init_text = str(init) if not isinstance(init, str) else init
        compiled, why = compile_expr(init_text, param_ids)
        if compiled is None:
            err(f"{here}init", f"初值表达式有误：{why}")
            continue
        states.append({"id": sid, "label": _label(item, "label", 40) or sid, "init": init_text})
    state_ids = [s["id"] for s in states]
    names = set(state_ids) | param_ids | {"t"}
    if len(set(state_ids)) != len(state_ids) or len(param_ids) != len(params):
        err("states", "状态或参数名重复")
    derivs_raw = raw.get("derivatives") if isinstance(raw.get("derivatives"), dict) else {}
    derivatives: dict[str, str] = {}
    for sid in state_ids:
        text = derivs_raw.get(sid)
        compiled, why = compile_expr(text, names)
        if compiled is None:
            err(f"derivatives.{sid}", f"导数表达式有误：{why}")
            continue
        derivatives[sid] = str(text)
    for extra in sorted(set(derivs_raw) - set(state_ids)):
        err(f"derivatives.{extra}", "没有这个状态量")
    outputs: list[dict[str, Any]] = []
    raw_outputs = raw.get("outputs") if isinstance(raw.get("outputs"), list) else []
    if not 1 <= len(raw_outputs) <= MAX_OUTPUTS:
        err("outputs", f"输出曲线应为 1~{MAX_OUTPUTS} 条")
    for i, item in enumerate(raw_outputs[:MAX_OUTPUTS], start=1):
        here = f"outputs[{i}]."
        if not isinstance(item, dict):
            err(f"outputs[{i}]", "应为对象")
            continue
        oid = str(item.get("id") or "")
        compiled, why = compile_expr(item.get("expr"), names)
        if not _ID_RE.match(oid):
            err(f"{here}id", "输出名不合法")
            continue
        if compiled is None:
            err(f"{here}expr", f"输出表达式有误：{why}")
            continue
        outputs.append(
            {
                "id": oid,
                "label": _label(item, "label", 40) or oid,
                "unit": _label(item, "unit", 12),
                "expr": str(item.get("expr")),
            }
        )
    output_ids = {o["id"] for o in outputs}
    metrics: list[dict[str, Any]] = []
    raw_metrics = raw.get("metrics") if isinstance(raw.get("metrics"), list) else []
    if not 1 <= len(raw_metrics) <= MAX_METRICS:
        err("metrics", f"指标应为 1~{MAX_METRICS} 个")
    for i, item in enumerate(raw_metrics[:MAX_METRICS], start=1):
        here = f"metrics[{i}]."
        if not isinstance(item, dict):
            err(f"metrics[{i}]", "应为对象")
            continue
        mid, of, kind = str(item.get("id") or ""), str(item.get("of") or ""), item.get("kind")
        if not _ID_RE.match(mid):
            err(f"{here}id", "指标名不合法")
            continue
        if of not in output_ids:
            err(f"{here}of", f"应为某条输出的 id：{' / '.join(sorted(output_ids))}")
            continue
        if kind not in METRIC_KINDS:
            err(f"{here}kind", f"应为 {' / '.join(METRIC_KINDS)}")
            continue
        metric: dict[str, Any] = {
            "id": mid,
            "label": _label(item, "label", 40) or mid,
            "unit": _label(item, "unit", 12),
            "of": of,
            "kind": kind,
        }
        if kind == "time_to":
            level = _num(item.get("level"))
            if level is None:
                err(f"{here}level", "time_to 要写 level（到达哪个值）")
                continue
            metric["level"] = level
        if kind == "rmse_to":
            data = item.get("data") if isinstance(item.get("data"), list) else []
            pairs = [
                (_num(p[0]), _num(p[1]))
                for p in data
                if isinstance(p, (list, tuple)) and len(p) == 2
            ]
            clean = [[a, b] for a, b in pairs if a is not None and b is not None]
            if not 2 <= len(clean) <= MAX_DATA or len(clean) != len(data):
                err(f"{here}data", f"rmse_to 要写 2~{MAX_DATA} 个 [t, 值] 数据点")
                continue
            metric["data"] = clean
        metrics.append(metric)
    if len({m["id"] for m in metrics}) != len(metrics):
        err("metrics", "指标名重复")
    dt, duration = _num(raw.get("dt")), _num(raw.get("duration"))
    if dt is None or duration is None or dt <= 0 or duration <= 0:
        err("dt", "要写正数 dt（积分步长）和 duration（观察时长）")
        dt, duration = 0.001, 1.0
    elif duration / dt > MAX_STEPS:
        err("dt", f"duration / dt 不能超过 {MAX_STEPS} 步，请加大步长或缩短时长")
    spec = {
        "states": states,
        "params": params,
        "derivatives": derivatives,
        "outputs": outputs,
        "metrics": metrics,
        "dt": dt,
        "duration": duration,
    }
    return spec, errors


def _sample(ts: list[float], ys: list[float], t: float) -> float:
    """Linear interpolation of a trace at ``t`` (clamped to the ends)."""
    if t <= ts[0]:
        return ys[0]
    if t >= ts[-1]:
        return ys[-1]
    lo, hi = 0, len(ts) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if ts[mid] <= t:
            lo = mid
        else:
            hi = mid
    span = ts[hi] - ts[lo]
    frac = (t - ts[lo]) / span if span > 0 else 0.0
    return ys[lo] + frac * (ys[hi] - ys[lo])


def run_spec(
    spec: dict[str, Any], values: dict[str, float]
) -> tuple[dict[str, float], dict[str, Any]]:
    """Integrate a normalised spec.

    Returns:
        tuple[dict, dict]: metrics and the trace ``{t: [...], <output id>: [...]}``.
    """
    compiled = _compiled(json.dumps(spec, sort_keys=True))
    inits, derivs, outs = compiled
    env: dict[str, float] = {p["id"]: float(values.get(p["id"], p["default"])) for p in spec["params"]}
    failed = False
    for sid, fn in inits:
        value = fn(env)
        if value is None:
            failed = True
            value = 0.0
        env[sid] = value
    dt = float(spec["dt"])
    steps = min(MAX_STEPS, round(float(spec["duration"]) / dt))
    ts: list[float] = []
    trace: dict[str, list[float]] = {oid: [] for oid, _fn in outs}
    for i in range(steps + 1):
        t = i * dt
        env["t"] = t
        ts.append(t)
        for oid, fn in outs:
            value = fn(env)
            if value is None:
                failed = True
                value = trace[oid][-1] if trace[oid] else 0.0
            trace[oid].append(value)
        if failed or i == steps:
            break
        rates: list[float] = []
        for _sid, fn in derivs:
            rate = fn(env)
            if rate is None:
                failed = True
                rate = 0.0
            rates.append(rate)
        if failed:
            break
        for (sid, _fn), rate in zip(derivs, rates, strict=True):
            env[sid] = env[sid] + rate * dt
            if not math.isfinite(env[sid]):
                failed = True
    metrics: dict[str, float] = {}
    for metric in spec["metrics"]:
        ys = trace[metric["of"]]
        if failed or not ys:
            metrics[metric["id"]] = FAILED
            continue
        kind = metric["kind"]
        if kind == "final":
            value = ys[-1]
        elif kind == "max":
            value = max(ys)
        elif kind == "min":
            value = min(ys)
        elif kind == "time_to":
            level = float(metric["level"])
            rising = ys[0] < level
            value = ts[-1]
            for t, y in zip(ts, ys, strict=True):
                if (rising and y >= level) or (not rising and y <= level):
                    value = t
                    break
        else:
            data = metric["data"]
            total = sum((_sample(ts, ys, float(p[0])) - float(p[1])) ** 2 for p in data)
            value = math.sqrt(total / len(data))
        metrics[metric["id"]] = value
    return metrics, {"t": ts, **trace}


@lru_cache(maxsize=64)
def _compiled(
    key: str,
) -> tuple[
    list[tuple[str, Compiled]], list[tuple[str, Compiled]], list[tuple[str, Compiled]]
]:
    spec = json.loads(key)

    def must(text: str) -> Compiled:
        fn, _why = compile_expr(text)
        if fn is None:  # pragma: no cover - specs are validated before they run
            fn, _why = compile_expr("0")
        assert fn is not None
        return fn

    inits = [(s["id"], must(s["init"])) for s in spec["states"]]
    derivs = [(s["id"], must(spec["derivatives"][s["id"]])) for s in spec["states"]]
    outs = [(o["id"], must(o["expr"])) for o in spec["outputs"]]
    return inits, derivs, outs


def formula_model(spec: dict[str, Any]) -> SimModel:
    """Wrap a normalised spec as a :class:`SimModel` (inputs = params, metrics = metrics)."""
    return SimModel(
        id="formula",
        title="公式模型（内容内声明）",
        inputs=tuple(
            Input(p["id"], p["label"], p["unit"], p["default"], p["low"], p["high"])
            for p in spec["params"]
        ),
        metrics=tuple(Metric(m["id"], m["label"], m["unit"]) for m in spec["metrics"]),
        run=lambda values: run_spec(spec, values)[0],
    )
