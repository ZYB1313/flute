"""Generate, validate, price and persist interactive learning diagrams.

The model is treated as an untrusted author of **semantic data**, never markup.
Every output is parsed as JSON and passed through a strict per-kind validator;
trusted Vue components draw it. Function samples are computed here from a tiny
whitelisted arithmetic AST, so a model cannot smuggle arbitrary JavaScript or
hand-invent a curve's coordinates.
"""

from __future__ import annotations

import ast
import json
import logging
import math
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AiChartTrialLimit, BadRequest, Conflict, NotFound, ServiceUnavailable
from app.models.ai_chart import AiChart
from app.models.credit import CreditAccount, CreditTransaction
from app.models.user import User
from app.services import credit_service
from app.services.config_service import get_config
from app.services.rag_context import estimate_tokens, truncate_to_tokens

__all__ = [
    "CHART_KINDS",
    "DEFAULT_CHART_PRICE",
    "DEFAULT_TRIAL_CHART_LIMIT",
    "HTML_KINDS",
    "INTERACTIVE_KIND",
    "OWN_HTML_KIND",
    "ChartGenerationError",
    "ChartPricing",
    "ChartTrialQuota",
    "ChartUnsupportedError",
    "ChartValidationError",
    "build_chart_messages",
    "chart_detail",
    "chart_pricing",
    "chart_summary",
    "chart_trial_quota",
    "clean_html",
    "create_chart",
    "expire_stale_charts",
    "fallback_chart_kind",
    "get_chart",
    "list_charts",
    "mark_chart_failed",
    "mark_chart_ready",
    "parse_chart_response",
    "save_own_html",
    "validate_chart_spec",
]

logger = logging.getLogger("kbsite.ai_charts")

#: Public whitelist. Order is also the chooser order in the UI.
CHART_KINDS: Final[dict[str, str]] = {
    "concept_map": "概念关系图",
    "comparison_table": "对比表",
    "flowchart": "分步流程图",
    "function_plot": "参数 / 函数图像",
    "geometry": "几何探索",
}

#: V3.6.0：AI 写的整页 HTML，只在无同源权限、禁网络的沙箱里运行（见 api/v1/ai_charts 的
#: 沙箱外壳）。不进 CHART_KINDS：那是「生图演示」的可选类型清单。
INTERACTIVE_KIND: Final[str] = "interactive_html"
#: 用户自己粘贴的 HTML：不收费，也不占试用次数。
OWN_HTML_KIND: Final[str] = "own_html"
HTML_KINDS: Final[dict[str, str]] = {
    INTERACTIVE_KIND: "可交互模块",
    OWN_HTML_KIND: "自己写的模块",
}
_ALL_KINDS: Final[dict[str, str]] = {**CHART_KINDS, **HTML_KINDS}
MAX_HTML_BYTES: Final[int] = 80_000
DEFAULT_INTERACTIVE_OUTPUT_TOKENS: Final[int] = 5000

#: When the model declines the proposed kind (or cannot satisfy its stricter
#: validator), the last attempt retries with a more general diagram instead
#: of refunding immediately. Concept maps are the most permissive; a failed
#: concept map gets a flowchart as its second chance.
CHART_FALLBACK_KINDS: Final[dict[str, str]] = {
    "concept_map": "flowchart",
    "comparison_table": "concept_map",
    "flowchart": "concept_map",
    "function_plot": "concept_map",
    "geometry": "concept_map",
}


def fallback_chart_kind(kind: str) -> str:
    """Return the most general fallback diagram kind for ``kind``."""
    if kind == INTERACTIVE_KIND:
        return kind
    return CHART_FALLBACK_KINDS.get(kind, "concept_map")

DEFAULT_CHART_PRICE: Final[int] = 70
DEFAULT_INPUT_COST_PER_M: Final[float] = 2.0
DEFAULT_OUTPUT_COST_PER_M: Final[float] = 8.0
DEFAULT_TARGET_MARGIN: Final[float] = 0.45
DEFAULT_MAX_INPUT_TOKENS: Final[int] = 7000
DEFAULT_MAX_OUTPUT_TOKENS: Final[int] = 1600
DEFAULT_MAX_ATTEMPTS: Final[int] = 2
DEFAULT_TRIAL_CHART_LIMIT: Final[int] = 3
_STALE_AFTER: Final[timedelta] = timedelta(minutes=5)
_FALLBACK_YUAN_PER_CREDIT: Final[float] = 9.90 / 5000
_MAX_GENERATED_CHARTS_PER_USER: Final[int] = 200


class ChartGenerationError(Exception):
    """A safe, user-facing chart failure (the caller refunds Credits)."""


class ChartValidationError(ChartGenerationError):
    """The model output could not be accepted by the whitelist validator."""


class ChartUnsupportedError(ChartGenerationError):
    """The model judged this reply unsuitable for the requested visual kind."""


@dataclass(frozen=True, slots=True)
class ChartPricing:
    """Price and conservative per-attempt cost ceiling for one chart.

    Attributes:
        price: Credits charged up front.
        max_input_tokens: Input ceiling used in the worst-case calculation.
        max_output_tokens: Output ceiling passed to the gateway.
        attempts: Maximum number of model calls for one generation.
        target_margin: Required gross margin after estimated model cost.
        estimated_cost_cny: Worst-case model cost for all attempts.
        break_even_credits: Minimum Credits that preserves ``target_margin``.
        below_cost: True when the configured price is below that floor.
        yuan_per_credit: Conservative revenue value of one Credit.
    """

    price: int
    max_input_tokens: int
    max_output_tokens: int
    attempts: int
    target_margin: float
    estimated_cost_cny: float
    break_even_credits: int
    below_cost: bool
    yuan_per_credit: float


@dataclass(frozen=True, slots=True)
class ChartTrialQuota:
    """Lifetime AI-chart allowance visible to one trial account.

    Attributes:
        limit: configured maximum number of charts for the trial account.
        used: delivered charts plus still-generating reservations.
        remaining: ``max(0, limit - used)`` for display.
    """

    limit: int
    used: int
    remaining: int

    def as_dict(self) -> dict[str, int]:
        """Wire shape used by ``GET /ai/charts/meta``."""
        return {"limit": self.limit, "used": self.used, "remaining": self.remaining}


def _cfg_int(raw: Any, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(raw)))
    except (TypeError, ValueError):
        return default


def _cfg_float(raw: Any, default: float, low: float, high: float) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value):
        return default
    return max(low, min(high, value))


async def _yuan_per_credit(session: AsyncSession) -> float:
    """Use the cheapest catalogue pack as a conservative revenue base."""
    from app.services import shop_service

    best: float | None = None
    try:
        for product in await shop_service.catalogue(session):
            pack_credits = int(product.get("credits") or 0)
            try:
                price = float(product.get("price") or 0)
            except (TypeError, ValueError):
                continue
            if pack_credits > 0 and price > 0:
                unit = price / pack_credits
                if best is None or unit < best:
                    best = unit
    except Exception:  # pragma: no cover - defensive catalogue fallback
        logger.debug("ai_chart: catalogue read failed", exc_info=True)
    return best if best and best > 0 else _FALLBACK_YUAN_PER_CREDIT


async def chart_pricing(session: AsyncSession, kind: str = "") -> ChartPricing:
    """Read the operator-tunable price and cost knobs.

    The guard deliberately assumes every input token costs the input price and
    every output token costs the output price for the full cap, and multiplies
    by the allowed number of attempts. Price below that floor pauses new charts
    rather than silently selling at a loss.

    Args:
        session: database session used for configuration.
        kind: chart kind; interactive modules have their own price and output cap.

    Returns:
        ChartPricing: effective price and break-even calculation.
    """
    interactive = kind == INTERACTIVE_KIND
    price = await credit_service.price_for(
        session,
        feature=credit_service.FEATURE_INTERACTIVE
        if interactive
        else credit_service.FEATURE_AI_CHART,
    )
    max_in = _cfg_int(
        await get_config(session, "ai_chart_max_input_tokens", default=DEFAULT_MAX_INPUT_TOKENS),
        DEFAULT_MAX_INPUT_TOKENS,
        1000,
        20_000,
    )
    max_out = _cfg_int(
        await get_config(session, "ai_chart_max_output_tokens", default=DEFAULT_MAX_OUTPUT_TOKENS),
        DEFAULT_MAX_OUTPUT_TOKENS,
        300,
        4000,
    )
    if interactive:
        max_out = _cfg_int(
            await get_config(
                session,
                "interactive_max_output_tokens",
                default=DEFAULT_INTERACTIVE_OUTPUT_TOKENS,
            ),
            DEFAULT_INTERACTIVE_OUTPUT_TOKENS,
            1500,
            8000,
        )
    attempts = _cfg_int(
        await get_config(session, "ai_chart_max_attempts", default=DEFAULT_MAX_ATTEMPTS),
        DEFAULT_MAX_ATTEMPTS,
        1,
        2,
    )
    in_cost = _cfg_float(
        await get_config(session, "ai_chart_input_cost_per_m", default=DEFAULT_INPUT_COST_PER_M),
        DEFAULT_INPUT_COST_PER_M,
        0.0,
        1000.0,
    )
    out_cost = _cfg_float(
        await get_config(session, "ai_chart_output_cost_per_m", default=DEFAULT_OUTPUT_COST_PER_M),
        DEFAULT_OUTPUT_COST_PER_M,
        0.0,
        1000.0,
    )
    margin = _cfg_float(
        await get_config(session, "ai_chart_target_margin", default=DEFAULT_TARGET_MARGIN),
        DEFAULT_TARGET_MARGIN,
        0.20,
        0.70,
    )
    ypc = await _yuan_per_credit(session)
    cost = (max_in / 1_000_000 * in_cost + max_out / 1_000_000 * out_cost) * attempts
    break_even = math.ceil(cost / ypc / (1.0 - margin)) if ypc > 0 else price
    return ChartPricing(
        price=price,
        max_input_tokens=max_in,
        max_output_tokens=max_out,
        attempts=attempts,
        target_margin=margin,
        estimated_cost_cny=cost,
        break_even_credits=break_even,
        below_cost=price < break_even,
        yuan_per_credit=ypc,
    )


async def chart_trial_quota(
    session: AsyncSession, user: User
) -> ChartTrialQuota | None:
    """Return the trial account's lifetime chart allowance, or ``None``.

    The access state is derived by :func:`access_service.get_access`, the
    single authority for trial/activated/expired. Activated, admin and legacy
    accounts are unlimited (``None``). For a trial account the quota is
    counted from the user's own chart rows created since the trial started:

    * ``ready`` — a delivered learning experience; counts against the quota.
    * ``generating`` — an in-flight reservation; counts so concurrent tabs
      cannot overrun it. Failed generations move to ``failed`` and stop
      counting, so a model/validation failure never burns a trial slot.

    Args:
        session: database session used for the access lookup and count.
        user: the authenticated account.

    Returns:
        ChartTrialQuota | None: quota for trial accounts, otherwise ``None``.
    """
    from app.services.access_service import STATE_TRIAL, get_access

    info = await get_access(session, user)
    if info.state != STATE_TRIAL:
        return None
    limit = _cfg_int(
        await get_config(
            session, "ai_chart_trial_limit", default=DEFAULT_TRIAL_CHART_LIMIT
        ),
        DEFAULT_TRIAL_CHART_LIMIT,
        0,
        1000,
    )
    stmt = (
        select(func.count())
        .select_from(AiChart)
        .where(
            AiChart.user_id == user.id,
            AiChart.status.in_(("generating", "ready")),
            AiChart.kind != OWN_HTML_KIND,
        )
    )
    started = getattr(user, "trial_started_at", None)
    if started is not None:
        stmt = stmt.where(AiChart.created_at >= started)
    used = int(await session.scalar(stmt) or 0)
    return ChartTrialQuota(limit=limit, used=used, remaining=max(0, limit - used))


# ---------------------------------------------------------------------------
# Validators. They normalise into a fresh dict, so unknown model fields never
# reach storage (and therefore never reach the renderer).
# ---------------------------------------------------------------------------


def _clean_text(
    value: Any, name: str, *, max_len: int, min_len: int = 1, truncate: bool = True
) -> str:
    if not isinstance(value, str):
        raise ChartValidationError(f"{name} 必须是文字")
    text = " ".join(value.strip().split())
    if len(text) < min_len:
        raise ChartValidationError(f"{name} 不能为空")
    if len(text) > max_len:
        if not truncate:
            raise ChartValidationError(f"{name} 超过 {max_len} 字（实际 {len(text)} 字）")
        # A verbose model label is a presentation issue, not a reason to throw
        # away an otherwise valid diagram and refund the user. Keep the full
        # safe payload and clip the single overflowing string.
        text = text[: max_len - 1].rstrip() + "…" if max_len > 1 else text[:max_len]
    return text


def _opt_text(value: Any, name: str, *, max_len: int) -> str:
    if value is None or value == "":
        return ""
    return _clean_text(value, name, max_len=max_len)


def _number(
    value: Any,
    name: str,
    *,
    low: float,
    high: float,
) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ChartValidationError(f"{name} 必须是数字")
    number = float(value)
    if not math.isfinite(number) or number < low or number > high:
        raise ChartValidationError(f"{name} 超出范围（允许 {low} 到 {high}）")
    return round(number, 6)


def _list(value: Any, name: str, *, low: int, high: int) -> list[Any]:
    if not isinstance(value, list):
        raise ChartValidationError(f"{name} 必须是数组，数量在 {low} 到 {high} 之间")
    if not (low <= len(value) <= high):
        raise ChartValidationError(
            f"{name} 数量必须在 {low} 到 {high} 之间（实际 {len(value)} 个）"
        )
    return value


def _object(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ChartValidationError(f"{name} 必须是对象")
    return value


def _identifier(value: Any, name: str) -> str:
    # IDs only index JSON objects and compare by equality in the renderer. Names
    # such as A' or B' are natural in geometry proofs, so allow a prime too.
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_'-]{1,24}", value):
        raise ChartValidationError(f"{name} 标识不合法")
    return value


def _base(raw: dict[str, Any]) -> tuple[str, str]:
    title = _clean_text(raw.get("title"), "标题", max_len=40)
    summary = _opt_text(raw.get("summary"), "图注", max_len=160)
    return title, summary


def _validate_concept_map(raw: dict[str, Any]) -> dict[str, Any]:
    title, summary = _base(raw)
    nodes: list[dict[str, str]] = []
    ids: set[str] = set()
    for item in _list(raw.get("nodes"), "节点", low=3, high=8):
        node = _object(item, "节点")
        node_id = _identifier(node.get("id"), "节点")
        if node_id in ids:
            raise ChartValidationError("节点 id 重复")
        ids.add(node_id)
        nodes.append(
            {
                "id": node_id,
                "label": _clean_text(node.get("label"), "节点名称", max_len=24),
                "detail": _opt_text(node.get("detail"), "节点说明", max_len=110),
            }
        )
    edges: list[dict[str, str]] = []
    touched: set[str] = set()
    raw_edges = raw.get("edges")
    if not isinstance(raw_edges, list):
        raise ChartValidationError("关系 必须是数组，数量在 2 到 14 之间")
    for item in raw_edges[:14]:
        edge = _object(item, "关系")
        source = _identifier(edge.get("from"), "关系起点")
        target = _identifier(edge.get("to"), "关系终点")
        if source not in ids or target not in ids or source == target:
            # Drop one dangling model-drawn edge instead of rejecting the map.
            continue
        touched.update((source, target))
        edges.append(
            {
                "from": source,
                "to": target,
                "label": _clean_text(edge.get("label"), "关系词", max_len=24),
            }
        )
    if len(edges) < 2:
        raise ChartValidationError("有效关系不足 2 条")
    if touched != ids:
        nodes = [node for node in nodes if node["id"] in touched]
    if len(nodes) < 3:
        raise ChartValidationError("有关系的节点不足 3 个")
    return {"title": title, "summary": summary, "nodes": nodes, "edges": edges}


def _validate_comparison(raw: dict[str, Any]) -> dict[str, Any]:
    title, summary = _base(raw)
    columns = [
        _clean_text(item, "比较对象", max_len=24)
        for item in _list(raw.get("columns"), "比较对象", low=2, high=3)
    ]
    rows: list[dict[str, Any]] = []
    for item in _list(raw.get("rows"), "比较行", low=2, high=7):
        row = _object(item, "比较行")
        raw_cells = row.get("cells")
        if not isinstance(raw_cells, list) or not raw_cells:
            raise ChartValidationError("比较单元格 必须是数组")
        cells = raw_cells[: len(columns)]
        clean_cells = [_clean_text(cell, "比较内容", max_len=90) for cell in cells]
        clean_cells.extend(["—"] * (len(columns) - len(clean_cells)))
        rows.append(
            {
                "label": _clean_text(row.get("label"), "比较维度", max_len=18),
                "cells": clean_cells,
            }
        )
    return {"title": title, "summary": summary, "columns": columns, "rows": rows}


def _validate_flowchart(raw: dict[str, Any]) -> dict[str, Any]:
    title, summary = _base(raw)
    steps: list[dict[str, str]] = []
    for item in _list(raw.get("steps"), "步骤", low=3, high=7):
        step = _object(item, "步骤")
        steps.append(
            {
                "title": _clean_text(step.get("title"), "步骤标题", max_len=30),
                "detail": _clean_text(step.get("detail"), "步骤说明", max_len=130),
                "tip": _opt_text(step.get("tip"), "步骤提示", max_len=50),
            }
        )
    return {"title": title, "summary": summary, "steps": steps}


_FUNCS: Final[dict[str, Any]] = {
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "sqrt": math.sqrt,
    "abs": abs,
    "exp": math.exp,
    "log": math.log,
}
_BINOPS: Final[dict[type[ast.operator], Any]] = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.Pow: lambda a, b: a**b,
}
_UNARY: Final[dict[type[ast.unaryop], Any]] = {
    ast.UAdd: lambda a: a,
    ast.USub: lambda a: -a,
}


def _eval_node(node: ast.AST, names: dict[str, float]) -> float:
    """Evaluate the whitelisted arithmetic AST without ``eval``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id in names:
            return float(names[node.id])
        raise ValueError("unknown name")
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return float(_UNARY[type(node.op)](_eval_node(node.operand, names)))
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        left = _eval_node(node.left, names)
        right = _eval_node(node.right, names)
        if isinstance(node.op, ast.Pow) and abs(right) > 12:
            raise ValueError("exponent too large")
        return float(_BINOPS[type(node.op)](left, right))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        fn = _FUNCS.get(node.func.id)
        if fn is None or node.keywords or len(node.args) != 1:
            raise ValueError("unsupported call")
        return float(fn(_eval_node(node.args[0], names)))
    raise ValueError("unsupported expression")


def _compile_expression(expression: str, variables: set[str]) -> ast.Expression:
    expression = expression.strip()
    if not expression or len(expression) > 100:
        raise ChartValidationError("函数表达式长度不合法")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ChartValidationError("函数表达式语法不正确") from exc
    allowed_nodes = (
        ast.Expression,
        ast.Constant,
        ast.Name,
        ast.Load,
        ast.UnaryOp,
        ast.UAdd,
        ast.USub,
        ast.BinOp,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.Div,
        ast.Pow,
        ast.Call,
    )
    if sum(1 for _ in ast.walk(tree)) > 70:
        raise ChartValidationError("函数表达式过于复杂")
    for node in ast.walk(tree):
        if not isinstance(node, allowed_nodes):
            raise ChartValidationError("函数表达式包含不支持的运算")
        if (
            isinstance(node, ast.Name)
            and node.id not in variables
            and node.id not in {"pi", "e"}
            and node.id not in _FUNCS
        ):
            raise ChartValidationError(f"函数表达式包含未知变量 {node.id}")
        if isinstance(node, ast.Call) and (
            not isinstance(node.func, ast.Name) or node.func.id not in _FUNCS or node.keywords
        ):
            raise ChartValidationError("函数表达式包含不支持的函数")
    return tree


def _sample_frames(
    expression: str,
    *,
    symbol: str | None,
    values: list[float],
    x_min: float,
    x_max: float,
    y_min: float,
    y_max: float,
) -> list[dict[str, Any]]:
    variables = {"x", "pi", "e"}
    if symbol:
        variables.add(symbol)
    tree = _compile_expression(expression, variables)
    points = 61
    break_limit = max(abs(y_min), abs(y_max)) * 4.0 + 20.0
    frames: list[dict[str, Any]] = []
    for value in values:
        names: dict[str, float] = {"pi": math.pi, "e": math.e}
        if symbol:
            names[symbol] = value
        segments: list[list[list[float]]] = []
        segment: list[list[float]] = []
        for index in range(points):
            x = x_min + (x_max - x_min) * index / (points - 1)
            names["x"] = x
            try:
                y = _eval_node(tree.body, names)
                valid = math.isfinite(y) and abs(y) <= break_limit
            except (ArithmeticError, ValueError, OverflowError):
                valid = False
                y = 0.0
            if not valid:
                if len(segment) >= 2:
                    segments.append(segment)
                segment = []
                continue
            segment.append([round(x, 4), round(y, 4)])
        if len(segment) >= 2:
            segments.append(segment)
        frames.append({"value": round(value, 6) if symbol else None, "segments": segments})
    return frames


_PARAM_FRAME_LIMIT: Final[int] = 9


def _parameter_values(
    low: float, high: float, step: float, default: float
) -> tuple[list[float], float]:
    """Return at most nine slider stops that include both ends and the default.

    Hand-written parameter ranges such as 0..1 in steps of 0.1 naturally
    produce eleven stops. Rejecting those wastes a valid chart, so the grid is
    sampled evenly down to :data:`_PARAM_FRAME_LIMIT` stops instead; the
    renderer only needs ordered values and picks the stop nearest to
    ``parameter.default``.

    Args:
        low: parameter minimum.
        high: parameter maximum (may equal ``low``).
        step: positive requested grid step.
        default: requested default, already inside ``[low, high]``.

    Returns:
        tuple[list[float], float]: ordered stops (<= 9) and the effective
        default, always present in the stops.
    """
    if high <= low + 1e-9:
        return [round(low, 6)], round(low, 6)

    span = high - low
    grid_size = max(2, int(math.floor(span / step + 1e-9)) + 1)

    def grid_value(index: int) -> float:
        if index >= grid_size - 1:
            return round(high, 6)
        return round(min(high, low + index * step), 6)

    if grid_size <= _PARAM_FRAME_LIMIT:
        values = [grid_value(index) for index in range(grid_size)]
        if abs(values[-1] - high) > 1e-6:
            if len(values) >= _PARAM_FRAME_LIMIT:
                values[-1] = round(high, 6)
            else:
                values.append(round(high, 6))
    else:
        last = _PARAM_FRAME_LIMIT - 1
        picks = [
            round(index * (grid_size - 1) / last)
            for index in range(_PARAM_FRAME_LIMIT)
        ]
        values = [grid_value(index) for index in picks]
        values[-1] = round(high, 6)

    values = sorted({round(value, 6) for value in values})
    default = round(default, 6)
    if not any(abs(value - default) <= 1e-6 for value in values):
        if len(values) < _PARAM_FRAME_LIMIT:
            values = sorted({*values, default})
        else:
            interior = list(range(1, len(values) - 1))
            if interior:
                nearest = min(interior, key=lambda index: abs(values[index] - default))
                values[nearest] = default
                values = sorted(set(values))
    effective_default = min(values, key=lambda value: abs(value - default))
    return values[:_PARAM_FRAME_LIMIT], effective_default


def _validate_function_plot(raw: dict[str, Any]) -> dict[str, Any]:
    title, summary = _base(raw)
    expression = _clean_text(raw.get("expression"), "函数表达式", max_len=100, truncate=False)
    parameter_raw = raw.get("parameter")
    symbol: str | None = None
    config: dict[str, Any] | None = None
    values: list[float]
    if parameter_raw is not None:
        param = _object(parameter_raw, "参数")
        symbol = _clean_text(param.get("symbol"), "参数名", max_len=1, truncate=False)
        if not re.fullmatch(r"[A-Za-z]", symbol) or symbol in {"x", "e"}:
            raise ChartValidationError("参数名只能是一个字母，且不能是 x 或 e")
        low = _number(param.get("min"), "参数下界", low=-100, high=100)
        high = _number(param.get("max"), "参数上界", low=-100, high=100)
        step = _number(param.get("step"), "参数步长", low=1e-6, high=50)
        default = _number(param.get("default"), "参数默认值", low=low, high=high)
        if high < low or high - low > 50:
            raise ChartValidationError("参数范围不合法")
        values, default = _parameter_values(low, high, step, default)
        symbol = symbol or ""
        config = {"symbol": symbol, "min": low, "max": high, "step": step, "default": default}
    else:
        values = [0.0]
    x_min = _number(raw.get("x_min"), "x 下界", low=-1000, high=1000)
    x_max = _number(raw.get("x_max"), "x 上界", low=-1000, high=1000)
    y_min = _number(raw.get("y_min"), "y 下界", low=-1000, high=1000)
    y_max = _number(raw.get("y_max"), "y 上界", low=-1000, high=1000)
    if x_min >= x_max or x_max - x_min > 1000:
        raise ChartValidationError("x 范围不合法")
    if y_min >= y_max or y_max - y_min > 1000:
        raise ChartValidationError("y 范围不合法")
    frames = _sample_frames(
        expression,
        symbol=symbol or None,
        values=values,
        x_min=x_min,
        x_max=x_max,
        y_min=y_min,
        y_max=y_max,
    )
    marks: list[dict[str, Any]] = []
    for item in list(raw.get("marks") or [])[:3]:
        mark = _object(item, "标记")
        x = _number(mark.get("x"), "标记 x", low=x_min, high=x_max)
        marks.append({"x": x, "label": _clean_text(mark.get("label"), "标记文字", max_len=20)})
    return {
        "title": title,
        "summary": summary,
        "expression": expression,
        "formula": f"y = {expression.replace('**', '^')}",
        "x_label": _opt_text(raw.get("x_label"), "横轴名", max_len=16) or "x",
        "y_label": _opt_text(raw.get("y_label"), "纵轴名", max_len=16) or "y",
        "x_min": x_min,
        "x_max": x_max,
        "y_min": y_min,
        "y_max": y_max,
        "parameter": config,
        "frames": frames,
        "marks": marks,
    }


def _validate_geometry(raw: dict[str, Any]) -> dict[str, Any]:
    title, summary = _base(raw)
    raw_elements = _list(raw.get("elements"), "图形元素", low=2, high=14)
    points: dict[str, tuple[float, float]] = {}
    ids: set[str] = set()
    for item in raw_elements:
        element = _object(item, "图形元素")
        element_id = _identifier(element.get("id"), "元素")
        if element_id in ids:
            raise ChartValidationError("元素 id 重复")
        ids.add(element_id)
        if element.get("type") == "point":
            points[element_id] = (
                _number(element.get("x"), "点 x", low=0, high=100),
                _number(element.get("y"), "点 y", low=0, high=100),
            )
    clean: list[dict[str, Any]] = []
    for item in raw_elements:
        element = _object(item, "图形元素")
        element_id = _identifier(element.get("id"), "元素")
        kind = element.get("type")
        base: dict[str, Any] = {
            "id": element_id,
            "type": kind,
            "label": _opt_text(element.get("label"), "元素标签", max_len=18),
            "detail": _opt_text(element.get("detail"), "元素说明", max_len=120),
        }
        if kind == "point":
            x, y = points[element_id]
            base.update({"x": x, "y": y})
        elif kind == "segment":
            start = _identifier(element.get("from"), "线段起点")
            end = _identifier(element.get("to"), "线段终点")
            if start not in points or end not in points or start == end:
                raise ChartValidationError("线段端点无效")
            base.update({"from": start, "to": end, "dashed": bool(element.get("dashed"))})
        elif kind == "circle":
            base.update(
                {
                    "cx": _number(element.get("cx"), "圆心 x", low=0, high=100),
                    "cy": _number(element.get("cy"), "圆心 y", low=0, high=100),
                    "r": _number(element.get("r"), "半径", low=1, high=60),
                }
            )
        elif kind == "polygon":
            polygon_points = _list(element.get("points"), "多边形顶点", low=3, high=8)
            vertex_ids = [_identifier(item, "多边形顶点") for item in polygon_points]
            if any(vertex not in points for vertex in vertex_ids) or len(set(vertex_ids)) < 3:
                raise ChartValidationError("多边形顶点无效")
            base.update({"points": vertex_ids})
        elif kind == "angle":
            vertex = _identifier(element.get("vertex"), "角的顶点")
            start = _identifier(element.get("from"), "角的边")
            end = _identifier(element.get("to"), "角的边")
            if vertex not in points or start not in points or end not in points:
                raise ChartValidationError("角的顶点无效")
            if len({vertex, start, end}) < 3:
                raise ChartValidationError("角的三点不能重合")
            base.update({"vertex": vertex, "from": start, "to": end})
        else:
            raise ChartValidationError("不支持的图形元素")
        clean.append(base)
    steps: list[dict[str, Any]] = []
    for item in _list(raw.get("steps"), "探索步骤", low=2, high=5):
        step = _object(item, "探索步骤")
        element_ids = _list(step.get("element_ids"), "步骤元素", low=1, high=8)
        clean_ids = [_identifier(item, "步骤元素") for item in element_ids]
        if any(item not in ids for item in clean_ids):
            raise ChartValidationError("探索步骤引用了不存在的元素")
        steps.append(
            {
                "title": _clean_text(step.get("title"), "步骤标题", max_len=28),
                "text": _clean_text(step.get("text"), "步骤说明", max_len=180),
                "element_ids": clean_ids,
            }
        )
    # A segment is not an arc or a square. Refuse otherwise-valid specs that
    # would teach a false picture, and let the one repair attempt add real
    # polygon vertices or drop the fake shape.
    has_square_polygon = any(
        element["type"] == "polygon"
        and any(word in element.get("label", "") for word in ("正方形", "矩形"))
        for element in clean
    )
    for element in clean:
        if element["type"] != "segment":
            continue
        if "弧" in element.get("label", ""):
            raise ChartValidationError("线段不能当作弧线使用；请删去假弧线，只在步骤文字中说明")
        if (
            any(
                word in element.get("label", "") + element.get("detail", "")
                for word in ("正方形", "矩形")
            )
            and not has_square_polygon
        ):
            raise ChartValidationError("不能只用一个线段标签表示正方形或矩形；请画出 polygon 顶点")
    # A picture that names a square / rectangle / right triangle must have
    # coordinates that actually satisfy it. This catches pretty JSON that would
    # still teach a false diagram (for example a 35×20 rectangle labelled a²).
    for element in clean:
        if element["type"] != "polygon":
            continue
        vertex_ids = element.get("points", [])
        coords = [points[item] for item in vertex_ids]
        # Only the polygon's own label/detail is a shape claim. Step narration
        # often mentions squares/rectangles while explaining a proof around a
        # non-special polygon; treating those words as a claim rejected correct
        # diagrams. A wrong coordinate claim on the polygon itself still fails.
        claimed = element.get("label", "") + element.get("detail", "")
        if any(word in claimed for word in ("正方形", "矩形", "长方形", "菱形", "直角三角形")):
            if len(coords) < 3 or len(set(vertex_ids)) != len(vertex_ids):
                raise ChartValidationError("标注了特殊四边形的 polygon 顶点不合法")
            sides = [
                math.dist(coords[index], coords[(index + 1) % len(coords)])
                for index in range(len(coords))
            ]
            if min(sides) <= 1e-6:
                raise ChartValidationError("特殊四边形的顶点重合，无法画出真实形状")
            dots = []
            for index in range(len(coords)):
                prev = coords[(index - 1) % len(coords)]
                here = coords[index]
                nxt = coords[(index + 1) % len(coords)]
                dots.append(
                    (prev[0] - here[0]) * (nxt[0] - here[0])
                    + (prev[1] - here[1]) * (nxt[1] - here[1])
                )
            if any(word in claimed for word in ("正方形", "矩形", "长方形")):
                if len(coords) != 4 or any(
                    abs(dot) > max(1.5, 0.06 * max(sides) ** 2) for dot in dots
                ):
                    raise ChartValidationError(
                        "标为正方形或矩形的 polygon 实际四角不全是直角；请修正顶点坐标"
                    )
            if "正方形" in claimed or "菱形" in claimed:
                if max(sides) - min(sides) > max(0.8, 0.04 * max(sides)):
                    raise ChartValidationError(
                        "标为正方形或菱形的 polygon 实际边长不相等；请修正顶点坐标"
                    )
            if "菱形" in claimed:
                if len(coords) != 4 or any(
                    abs(sides[i] - sides[(i + 2) % 4]) > max(0.8, 0.04 * max(sides))
                    or abs(sides[(i + 1) % 4] - sides[(i + 3) % 4]) > max(0.8, 0.04 * max(sides))
                    for i in range(2)
                ):
                    raise ChartValidationError("标为菱形的 polygon 实际对边不相等；请修正顶点坐标")
            if "直角三角形" in claimed:
                if not any(
                    abs(dot) <= max(1.2, 0.06 * sides[i] * sides[(i - 1) % len(sides)])
                    for i, dot in enumerate(dots)
                ):
                    raise ChartValidationError(
                        "标为直角三角形的 polygon 实际没有直角；请修正顶点坐标"
                    )
    return {"title": title, "summary": summary, "elements": clean, "steps": steps}


_VALIDATORS: Final[dict[str, Any]] = {
    "concept_map": _validate_concept_map,
    "comparison_table": _validate_comparison,
    "flowchart": _validate_flowchart,
    "function_plot": _validate_function_plot,
    "geometry": _validate_geometry,
}


def validate_chart_spec(kind: str, raw: Any) -> dict[str, Any]:
    """Validate and normalise one parsed model object.

    Args:
        kind: one of :data:`CHART_KINDS`.
        raw: parsed JSON object from the model.

    Returns:
        dict[str, Any]: a fresh, renderer-safe specification.

    Raises:
        ChartValidationError: the object fails any whitelist rule.
    """
    validator = _VALIDATORS.get(kind)
    if validator is None:
        raise ChartValidationError("不支持的图解类型")
    return validator(_object(raw, "图解"))


def clean_html(text: str, *, title: str = "") -> dict[str, Any]:
    """Normalise one HTML module into ``{"title", "html"}``.

    The markup is not sanitised: it is meant to run scripts. Safety comes from
    where it runs -- an opaque-origin sandbox whose CSP forbids every network
    request, so it can read neither the session nor the page around it.

    Args:
        text: raw model reply or pasted source, optionally fenced.
        title: explicit title; falls back to ``<title>`` or the first heading.

    Raises:
        ChartValidationError: empty, not HTML, cut off, or too large.
    """
    fence = re.search(r"```(?:html)?\s*\n(.*?)(?:```|\Z)", text, re.DOTALL | re.IGNORECASE)
    html = (fence.group(1) if fence else text).strip()
    start = re.search(
        r"<(?:!doctype|html|head|body|style|script|div|section|main|svg|canvas|h[1-6]|p|button|table)\b",
        html,
        re.IGNORECASE,
    )
    if start is None:
        raise ChartValidationError("没有找到 HTML 内容")
    html = html[start.start() :]
    if len(html.encode("utf-8")) > MAX_HTML_BYTES:
        raise ChartValidationError(f"HTML 超过 {MAX_HTML_BYTES // 1000}KB，请精简")
    if len(re.findall(r"<script\b", html, re.IGNORECASE)) != len(
        re.findall(r"</script\s*>", html, re.IGNORECASE)
    ):
        raise ChartValidationError("HTML 不完整，脚本没有写完，请精简后完整输出")
    if re.search(r"<html\b", html, re.IGNORECASE) and not re.search(
        r"</html\s*>", html, re.IGNORECASE
    ):
        raise ChartValidationError("HTML 不完整，缺少结尾，请精简后完整输出")
    found = re.search(r"<(title|h[1-3])[^>]*>(.*?)</\1>", html, re.DOTALL | re.IGNORECASE)
    name = title.strip() or (re.sub(r"<[^>]+>", "", found.group(2)).strip() if found else "")
    return {"title": (" ".join(name.split()) or "可交互模块")[:80], "html": html}


def parse_chart_response(kind: str, text: str) -> dict[str, Any]:
    """Parse a model reply (optionally fenced) and validate it.

    Args:
        kind: chart kind requested from the model.
        text: raw concatenated model text.

    Returns:
        dict[str, Any]: validated spec.

    Raises:
        ChartGenerationError: malformed output or an explicit unsupported reply.
        ChartValidationError: output is JSON but fails the schema.
    """
    if kind == INTERACTIVE_KIND:
        return clean_html(text)
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        raw = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise ChartValidationError("模型没有返回 JSON 对象") from None
        try:
            raw = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ChartValidationError("模型返回的 JSON 无法解析") from exc
    if isinstance(raw, dict) and raw.get("unsupported") is True:
        reason = raw.get("reason")
        raise ChartUnsupportedError(
            reason if isinstance(reason, str) and len(reason) <= 80 else "这份回答不适合生成图解"
        )
    return validate_chart_spec(kind, raw)


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------

_GENERAL_RULES: Final[str] = (
    "你是 Flute 的学习图解设计师。把给定的 AI 回答转换成一张可交互的学习图解。"
    "只能使用回答里已有的知识、公式、数字和结论；不得添加回答没有的数据、出处或新事实。"
    "默认应当直接产出图解：从回答中选取最核心的 3-5 个要点，省略不确定或次要的细节。"
    "只有回答是拒答、报错，或与知识学习完全无关且没有任何可讲内容时，才输出 "
    '{"unsupported":true,"reason":"一句不超过40字的原因"}。'
    "拿不准类型是否完美适配时，也要按当前类型的规则尽量生成，不要轻易返回 unsupported。"
    "只输出一个 JSON 对象，不要 Markdown 代码围栏，不要解释文字，不要 HTML、CSS、JavaScript、"
    "SVG 代码、链接或图片地址。所有文字用简体中文，公式只用给定语法。"
    "所有文字按字符计数：标题不超过40字，图注不超过160字；本类型另有更严格上限的，"
    "按本类型说明执行。超长文字会被自动截断，数量、引用和数值约束仍需遵守。"
)

_KIND_RULES: Final[dict[str, str]] = {
    "concept_map": (
        '输出形状：{"title":"标题","summary":"一句图注","nodes":[{"id":"n1","label":"短名称","detail":"点开可见的解释"}],'
        '"edges":[{"from":"n1","to":"n2","label":"有方向的关系词"}]}。'
        "nodes 3到8个、id 唯一且只用字母数字下划线；每个节点都要有关系连接。"
        "edges 至少2条、最多14条，from/to 必须是节点 id，label 写清方向"
        "（如“决定”“是…的条件”），不要自环。"
        "节点标签不超过16字，detail 不超过70字，关系词不超过14字。"
    ),
    "comparison_table": (
        '输出形状：{"title":"标题","summary":"一句图注","columns":["对象A","对象B"],'
        '"rows":[{"label":"比较维度","cells":["A在该维度的内容","B在该维度的内容"]}]}。'
        "columns 2到3个，rows 2到7行；每行 cells 长度必须等于 columns。"
        "只比较回答中确实提到的对象和维度；每格不超过45字，维度不超过12字。"
    ),
    "flowchart": (
        '输出形状：{"title":"标题","summary":"一句图注","steps":[{"title":"步骤名","detail":"这一步做什么","tip":"可选提醒"}]}。'
        "steps 3到7步，顺序必须符合回答中的步骤或因果。"
        "标题不超过20字，detail 不超过80字，tip 可空且不超过30字。"
    ),
    "function_plot": (
        '输出形状：{"title":"标题","summary":"一句图注",'
        '"expression":"a*sin(x)","x_min":-6.28,"x_max":6.28,'
        '"y_min":-3,"y_max":3,"x_label":"x","y_label":"y",'
        '"parameter":{"symbol":"a","min":0.5,"max":2,"step":0.5,"default":1},'
        '"marks":[]}。expression 只写等号右边，不超过100字符，变量必须是 x，可用 + - * / ** 和 '
        "sin cos tan asin acos atan sqrt abs exp log 与 pi、e；"
        "乘方写 **（不要写 ^），乘法写 2*x（不要写 2x），不要用 LaTeX。"
        "可含一个参数字母（不能是 x 或 e），参数对象给出 min、max、step、default："
        "min/max 在 -100 到 100 之间、跨度不超过 50；step 为正且不超过 50；"
        "default 在 min 与 max 之间。"
        "系统会把参数档位等距抽稀到最多 9 档（始终包含两端与 default），按自然步长填写即可，"
        "不必为了凑档数改步长；若不需要参数可省略 parameter。"
        "x_min、x_max、y_min、y_max 必须在 -1000 到 1000 之间，上下界之差不超过 1000 且范围不为空；"
        "坐标范围必须能看见回答讨论的关键形状。"
        "x_label、y_label 不超过16字；标题不超过40字，图注不超过160字。"
        "不要自己输出采样点或曲线坐标，系统会计算。"
        'marks 可为空或最多3个 {"x":数字,"label":"标记"}；'
        "x 必须在 x_min 到 x_max 之间，label 不超过20字。"
        "如回答没有明确的函数或参数关系，可返回 unsupported，系统会换用更通用的概念图继续生成。"
    ),
    "geometry": (
        '输出形状：{"title":"标题","summary":"一句图注","elements":['
        '{"id":"A","type":"point","x":20,"y":80,"label":"A"},'
        '{"id":"AB","type":"segment","from":"A","to":"B","label":"边","detail":"说明"},'
        '{"id":"O","type":"circle","cx":50,"cy":50,"r":20,"label":"圆"},'
        '{"id":"tri","type":"polygon","points":["A","B","C"],"label":"三角形"},'
        '{"id":"ang","type":"angle","vertex":"A","from":"B","to":"C","label":"角"}],'
        '"steps":[{"title":"观察","element_ids":["tri"],"text":"引导学生看什么"}]}。'
        "坐标是 0到100 的 SVG 画布，x 向右、y 向下；必须让图形在画布内且比例合理。"
        "elements 总数（含 point、segment 等全部元素）2到14个，type 只能是 point、segment、circle、"
        "polygon、angle；引用必须存在。修复重试时也不得超过 14 个，优先删减次要元素与冗长说明，"
        "不要靠不断新增元素来补图。"
        "id 可用字母、数字、下划线、短横线或撇号（最长24字符），"
        "且所有引用必须与某个点的 id 完全一致。"
        "字数上限（按字符计）：title 不超过40字、summary 不超过160字、元素 label 不超过18字、"
        "元素 detail 不超过120字、步骤 title 不超过28字、步骤 text 不超过180字；超长会被自动截断。"
        "没有弧线工具，禁止用 segment 冒充弧线；需要正方形或矩形时必须用 polygon 的真实顶点表示，"
        "不能用一条线段配文字冒充。输出前逐个检查：每个图形都要忠于回答中的几何关系，"
        "画不准确的关系宁可只在步骤文字中说明或省略该元素，也不要画错图。"
        "用 polygon 画正方形时必须先算坐标：若边为 A(x1,y1)→B(x2,y2)，令 dx=x2-x1、dy=y2-y1，"
        "另两点可写 A'=(x1-dy,y1+dx)、B'=(x2-dy,y2+dx)，并核对四条边等长、四角为直角；"
        "若这些点超出画布或不能确定，宁可不画该正方形，只保留准确的原图并在步骤文字中解释。"
        "遇到需要拼接多个正方形或辅助线才能完成的面积证明，若无法逐个核准顶点坐标，就省略拼接图，"
        "只画能确定的基础图形；仍无法准确表达时返回 unsupported，不要编造，"
        "系统会换用概念关系图继续生成。"
        "steps 2到5步，element_ids 每次引用1到8个存在的元素（必须已定义），逐步引导学生观察或推导。"
        "步骤文字只用于解说，不要在其中把普通图形称作正方形、矩形或菱形；"
        "polygon 自身的 label/detail "
        "如果声称是正方形、矩形、长方形、菱形或直角三角形，系统会按坐标严格校验直角与边长，"
        "坐标不达标会被拒绝。"
        "数字与关系必须忠于回答，不要声称未给出的平行、垂直、相切或全等。"
    ),
}


_INTERACTIVE_RULES: Final[str] = (
    "你是 Flute 的交互课件设计师。把给定的抽象内容做成一个能动手操作的网页小模块，"
    "让学生通过拖动、滑块、按钮或逐步动画看懂它。"
    "只输出一个完整的 HTML 文档，不要解释文字。要求："
    "1. 所有 CSS 与 JavaScript 都写在这一个文件里，用原生 JS、SVG 或 canvas；"
    "不能引用任何外部脚本、样式、字体、图片或网络请求——运行环境没有网络，引用了就会空白。"
    "2. 至少一个真正影响画面的交互；画面旁实时显示关键数值或当前步骤的说明。"
    "3. 只用给定内容里的知识，计算必须正确，不编造数据。"
    "4. 宽度自适应，手机上也能用；触摸与鼠标都能操作（用 pointer 事件）；文字用简体中文；"
    "公式用普通文字或 <sup>/<sub> 写。"
    "5. 不用 alert、prompt、localStorage、表单提交和页面跳转。动画提供暂停按钮。"
    "6. 代码精简，总长不超过 350 行，务必写完整并正确闭合。<title> 写模块名称，不超过 20 字。"
)


def _interactive_messages(
    question: str, answer: str, previous_output: str | None, validation_error: str | None
) -> list[dict[str, str]]:
    user = (
        "【学生选中的内容】\n"
        + truncate_to_tokens(question.strip(), 1200)
        + "\n\n【文字解释】\n"
        + truncate_to_tokens(answer.strip(), 3000)
    )
    if previous_output or validation_error:
        # 上一版整页代码很长，不带回去：重写一份更短的比修补更可靠。
        reason = (validation_error or "输出不完整")[:200]
        user += f"\n\n【上一次的问题】{reason}。请重新输出一份更精简、完整的 HTML。"
    return [{"role": "system", "content": _INTERACTIVE_RULES}, {"role": "user", "content": user}]


def build_chart_messages(
    kind: str,
    *,
    question: str,
    answer: str,
    previous_output: str | None = None,
    validation_error: str | None = None,
) -> list[dict[str, str]]:
    """Build the two-message prompt for one chart attempt.

    Args:
        kind: chart kind.
        question: learner's original question.
        answer: the complete AI reply the chart must explain.
        previous_output: raw invalid output when asking for a correction.
        validation_error: validator's concise complaint.

    Returns:
        list[dict[str, str]]: OpenAI-compatible system and user messages.
        A repair round reuses the same prompt plus the previous output and the
        concrete validation/transport complaint.
    """
    if kind == INTERACTIVE_KIND:
        return _interactive_messages(question, answer, previous_output, validation_error)
    if kind not in CHART_KINDS:
        raise BadRequest("不支持的图解类型")
    system = _GENERAL_RULES + "\n本次类型：" + CHART_KINDS[kind] + "。\n" + _KIND_RULES[kind]
    user = (
        "【学生问题】\n"
        + truncate_to_tokens(question.strip(), 500)
        + "\n\n【需要图解的 AI 回答】\n"
        + truncate_to_tokens(answer.strip(), 3000)
    )
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    if not previous_output and not validation_error:
        return messages
    reason = (validation_error or "JSON 结构不符合要求")[:400].strip()
    repair = (
        "上一版未通过校验或生成中断："
        + reason
        + "。请逐项核对所有字数、数量上下限、引用关系与数值范围，修正后重新输出完整 JSON 对象；"
        "不要输出解释文字、不要用代码围栏、不要把 JSON 截断。若无法兼顾，先保留准确结构与关键内容，"
        "删减次要说明或元素。"
    )
    if previous_output:
        messages.append(
            {
                "role": "assistant",
                "content": truncate_to_tokens(previous_output, 1600),
            }
        )
        messages.append({"role": "user", "content": repair})
    else:
        # No assistant text to quote (e.g. an empty completion or a transport
        # error). Put the repair hint in the same user turn so providers that
        # dislike two consecutive user messages stay happy.
        messages[-1] = {"role": "user", "content": user + "\n\n【上一次生成的问题】\n" + repair}
    return messages


def messages_within_budget(messages: list[dict[str, str]], limit: int) -> bool:
    """Return whether the assembled prompt fits the configured token ceiling."""
    return sum(estimate_tokens(item.get("content", "")) for item in messages) <= limit


# ---------------------------------------------------------------------------
# Billing and persistence
# ---------------------------------------------------------------------------


async def create_chart(
    session: AsyncSession,
    *,
    user: User | None = None,
    user_id: uuid.UUID | None = None,
    kind: str,
    question: str,
    answer_markdown: str,
) -> tuple[AiChart, ChartPricing]:
    """Reserve a chart row and charge its price in the caller's transaction.

    The wallet row is locked, so concurrent clicks cannot both pass the balance
    or trial-quota check. Trial accounts get a lifetime allowance counted from
    their ``ready`` + ``generating`` rows; failed/refunded generations never
    consume it. The caller must commit before opening the SSE stream.
    """
    if user is not None and user_id is not None and user.id != user_id:
        raise BadRequest("用户信息不一致")
    target_user_id = user.id if user is not None else user_id
    if target_user_id is None:
        raise BadRequest("缺少用户信息")
    uid = target_user_id
    if kind not in CHART_KINDS and kind != INTERACTIVE_KIND:
        raise BadRequest("不支持的图解类型")
    question_clean = question.strip()
    answer_clean = answer_markdown.strip()
    if not question_clean:
        raise BadRequest("问题不能为空")
    if len(question_clean) > 2000:
        raise BadRequest("问题过长，无法生成图解")
    if len(answer_clean) < 12 or len(answer_clean) > 12000:
        raise BadRequest("这条回答内容太少，暂时无法生成图解")
    pricing = await chart_pricing(session, kind)
    if pricing.below_cost:
        raise ServiceUnavailable("AI 生图暂不可用：当前定价低于成本，请稍后再试")
    existing = int(
        await session.scalar(
            select(func.count())
            .select_from(AiChart)
            .where(
                AiChart.user_id == uid,
                AiChart.status.in_(("generating", "ready")),
                AiChart.kind != OWN_HTML_KIND,
            )
        )
        or 0
    )
    if existing >= _MAX_GENERATED_CHARTS_PER_USER:
        raise BadRequest("你的图表数量已达上限，请稍后再试")
    await credit_service.get_or_create_account(session, user_id=uid)
    await session.execute(
        select(CreditAccount)
        .where(CreditAccount.user_id == uid)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if user is None:
        user = await session.get(User, uid)
        if user is None:
            raise BadRequest("用户不存在")
    # A crashed worker can leave a "generating" row behind. Expire those first
    # so the in-flight reservation in the quota count cannot block the account
    # forever; expire_stale_charts refunds them and marks them failed.
    await expire_stale_charts(session, user_id=uid)
    quota = await chart_trial_quota(session, user)
    if quota is not None and quota.used >= quota.limit:
        if quota.limit <= 0:
            raise AiChartTrialLimit("试用期内暂不可用 AI 生图，激活账号后可继续使用")
        raise AiChartTrialLimit(
            f"试用期内 AI 生图可用 {quota.limit} 次，已全部用完。激活账号后可继续使用"
        )
    await credit_service.can_afford(session, user_id=uid, amount=pricing.price)
    chart = AiChart(
        user_id=uid,
        kind=kind,
        title=_ALL_KINDS[kind],
        question=question_clean,
        answer_markdown=answer_clean,
        spec={},
        status="generating",
        credits_cost=pricing.price,
    )
    session.add(chart)
    await session.flush()
    moved = await credit_service.spend(
        session,
        user_id=uid,
        amount=pricing.price,
        reason="ai_chart_spend",
        ref_key=f"ai_chart:{chart.id}:spend",
        detail={"chart_id": str(chart.id), "kind": kind, "credits": pricing.price},
    )
    if not moved:
        raise Conflict("刚才的请求还在处理，请再点一次")
    return chart, pricing


async def save_own_html(
    session: AsyncSession, *, user_id: uuid.UUID, title: str, html: str
) -> AiChart:
    """Store HTML the user wrote or pasted as a free module.

    Raises:
        BadRequest: not HTML, too large, or the account holds too many modules.
    """
    try:
        spec = clean_html(html, title=title)
    except ChartValidationError as exc:
        raise BadRequest(str(exc)) from None
    held = await session.scalar(
        select(func.count())
        .select_from(AiChart)
        .where(AiChart.user_id == user_id, AiChart.kind == OWN_HTML_KIND)
    )
    if int(held or 0) >= _MAX_GENERATED_CHARTS_PER_USER:
        raise BadRequest("自己写的模块数量已达上限")
    chart = AiChart(
        user_id=user_id,
        kind=OWN_HTML_KIND,
        title=spec["title"],
        question="",
        answer_markdown="",
        spec=spec,
        status="ready",
        credits_cost=0,
        completed_at=datetime.now(UTC),
    )
    session.add(chart)
    await session.flush()
    await session.refresh(chart)
    return chart


async def mark_chart_ready(
    session: AsyncSession,
    *,
    chart_id: uuid.UUID,
    spec: dict[str, Any],
    tokens_used: int,
    kind: str | None = None,
) -> AiChart | None:
    """Store the validated result if the chart is still generating."""
    chart = await session.get(AiChart, chart_id, with_for_update=True)
    if chart is None or chart.status != "generating":
        return None
    chart.spec = spec
    chart.title = str(spec["title"])[:80]
    if kind is not None and kind in CHART_KINDS:
        chart.kind = kind
    chart.status = "ready"
    chart.tokens_used = max(0, int(tokens_used))
    chart.error_text = None
    chart.completed_at = datetime.now(UTC)
    await session.flush()
    return chart


async def _refund_chart(session: AsyncSession, chart: AiChart) -> None:
    """Return the exact amount charged, once, without inflating granted_total."""
    if chart.credits_cost <= 0:
        return
    ref_key = f"ai_chart:{chart.id}:refund"
    existing = await session.scalar(
        select(CreditTransaction.id).where(
            CreditTransaction.user_id == chart.user_id,
            CreditTransaction.ref_key == ref_key,
        )
    )
    if existing is not None:
        return
    account = await credit_service.get_or_create_account(session, user_id=chart.user_id)
    account.balance += chart.credits_cost
    session.add(
        CreditTransaction(
            user_id=chart.user_id,
            delta=chart.credits_cost,
            balance_after=account.balance,
            reason="refund",
            ref_key=ref_key,
            detail={"kind": "ai_chart", "chart_id": str(chart.id), "credits": chart.credits_cost},
        )
    )
    await session.flush()


async def mark_chart_failed(
    session: AsyncSession,
    *,
    chart_id: uuid.UUID,
    error_text: str,
    tokens_used: int = 0,
) -> AiChart | None:
    """Mark a generating chart failed and refund its Credits exactly once."""
    chart = await session.get(AiChart, chart_id, with_for_update=True)
    if chart is None:
        return None
    if chart.status == "generating":
        await _refund_chart(session, chart)
        chart.status = "failed"
        chart.error_text = (error_text or "生成失败")[:200]
        chart.tokens_used = max(chart.tokens_used, int(tokens_used))
        chart.completed_at = datetime.now(UTC)
        chart.spec = {}
        await session.flush()
    return chart


async def expire_stale_charts(session: AsyncSession, *, user_id: uuid.UUID) -> int:
    """Refund generating rows left behind by a dropped connection/process.

    Normal failures refund immediately. This safety net runs before listing a
    user's charts, so a browser closed mid-generation does not lose Credits.
    """
    cutoff = datetime.now(UTC) - _STALE_AFTER
    rows = (
        (
            await session.execute(
                select(AiChart)
                .where(
                    AiChart.user_id == user_id,
                    AiChart.status == "generating",
                    AiChart.created_at < cutoff,
                )
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    for chart in rows:
        await _refund_chart(session, chart)
        chart.status = "failed"
        chart.error_text = "生成超时，Credits 已退回"
        chart.completed_at = datetime.now(UTC)
    if rows:
        await session.flush()
    return len(rows)


def chart_summary(chart: AiChart) -> dict[str, Any]:
    """Wire projection for list and SSE completion events."""
    return {
        "id": str(chart.id),
        "kind": chart.kind,
        "kind_label": _ALL_KINDS.get(chart.kind, chart.kind),
        "title": chart.title,
        "status": chart.status,
        "credits_cost": chart.credits_cost,
        "created_at": chart.created_at.isoformat() if chart.created_at else None,
        "completed_at": chart.completed_at.isoformat() if chart.completed_at else None,
    }


def chart_detail(chart: AiChart) -> dict[str, Any]:
    """Full account-owned projection, including the paired answer and thumbnail spec."""
    return {
        **chart_summary(chart),
        "question": chart.question,
        "answer_markdown": chart.answer_markdown,
        "spec": chart.spec,
    }


async def get_chart(session: AsyncSession, *, user_id: uuid.UUID, chart_id: uuid.UUID) -> AiChart:
    """Fetch one chart by owner. Other users' ids are indistinguishable from missing."""
    chart = await session.scalar(
        select(AiChart).where(AiChart.id == chart_id, AiChart.user_id == user_id)
    )
    if chart is None:
        raise NotFound("图表不存在")
    return chart


async def list_charts(
    session: AsyncSession, *, user_id: uuid.UUID, limit: int = 30
) -> list[AiChart]:
    """List this owner's ready charts, newest first after expiring stale work."""
    await expire_stale_charts(session, user_id=user_id)
    rows = (
        (
            await session.execute(
                select(AiChart)
                .where(AiChart.user_id == user_id, AiChart.status == "ready")
                .order_by(AiChart.created_at.desc())
                .limit(max(1, min(limit, 60)))
            )
        )
        .scalars()
        .all()
    )
    return list(rows)
