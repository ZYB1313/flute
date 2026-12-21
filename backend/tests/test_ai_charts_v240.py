"""v2.4.0 interactive diagrams: validators, price floor, billing and SSE flow."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import ai_charts as charts_api
from app.core.errors import NotFound
from app.models.credit import CreditAccount
from app.models.enums import UserRole, UserStatus
from app.models.user import User
from app.services import ai_chart_service, config_service
from app.services.ai_chart_service import (
    ChartValidationError,
    parse_chart_response,
    validate_chart_spec,
)
from app.services.ai_gateway.gateway import GatewayEvent, GatewayEventKind
from app.services.credit_service import get_or_create_account


def _concept() -> dict[str, Any]:
    return {
        "title": "导数和变化率",
        "summary": "从极限到瞬时变化率",
        "nodes": [
            {"id": "n1", "label": "函数", "detail": "描述输入与输出"},
            {"id": "n2", "label": "平均变化率", "detail": "一段区间上的商"},
            {"id": "n3", "label": "导数", "detail": "一点的瞬时变化率"},
        ],
        "edges": [
            {"from": "n1", "to": "n2", "label": "取区间"},
            {"from": "n2", "to": "n3", "label": "取极限"},
            {"from": "n3", "to": "n1", "label": "刻画"},
        ],
    }


def _flow() -> dict[str, Any]:
    return {
        "title": "求导数",
        "steps": [
            {"title": "写差商", "detail": "构造平均变化率"},
            {"title": "取极限", "detail": "让增量趋于零"},
            {"title": "读意义", "detail": "说明切线斜率", "tip": "注意定义域"},
        ],
    }


def _plot(expression: str = "a*x**2") -> dict[str, Any]:
    return {
        "title": "开口向上的抛物线",
        "expression": expression,
        "x_min": -3,
        "x_max": 3,
        "y_min": -1,
        "y_max": 10,
        "parameter": {"symbol": "a", "min": 0.5, "max": 2, "step": 0.5, "default": 1},
    }


def _geometry() -> dict[str, Any]:
    return {
        "title": "三角形的内角",
        "elements": [
            {"id": "A", "type": "point", "x": 10, "y": 80, "label": "A"},
            {"id": "B", "type": "point", "x": 80, "y": 80, "label": "B"},
            {"id": "C", "type": "point", "x": 30, "y": 20, "label": "C"},
            {"id": "tri", "type": "polygon", "points": ["A", "B", "C"], "label": "三角形"},
            {"id": "ang", "type": "angle", "vertex": "A", "from": "B", "to": "C", "label": "∠A"},
        ],
        "steps": [
            {"title": "看整体", "text": "先看三角形", "element_ids": ["tri"]},
            {"title": "看内角", "text": "关注顶点 A", "element_ids": ["ang"]},
        ],
    }


def test_all_five_validators_produce_safe_specs() -> None:
    concept = validate_chart_spec("concept_map", _concept())
    assert len(concept["nodes"]) == 3
    assert concept["edges"][0]["label"] == "取区间"

    comparison = validate_chart_spec(
        "comparison_table",
        {
            "title": "导数与平均变化率",
            "columns": ["导数", "平均变化率"],
            "rows": [
                {"label": "范围", "cells": ["一点", "一段区间"]},
                {"label": "工具", "cells": ["极限", "差商"]},
            ],
        },
    )
    assert comparison["rows"][1]["cells"] == ["极限", "差商"]
    assert validate_chart_spec("flowchart", _flow())["steps"][2]["tip"] == "注意定义域"

    plot = validate_chart_spec("function_plot", _plot())
    assert plot["formula"] == "y = a*x^2"
    assert [frame["value"] for frame in plot["frames"]] == [0.5, 1, 1.5, 2]
    assert len(plot["frames"][0]["segments"][0]) == 61
    assert plot["marks"] == []

    geometry = validate_chart_spec("geometry", _geometry())
    assert {item["type"] for item in geometry["elements"]} == {
        "point",
        "polygon",
        "angle",
    }


def test_extra_model_fields_are_dropped_and_bad_structures_rejected() -> None:
    raw = _concept()
    raw["html"] = "<script>alert(1)</script>"
    raw["nodes"][0]["onclick"] = "evil()"
    cleaned = validate_chart_spec("concept_map", raw)
    assert "html" not in cleaned
    assert "onclick" not in cleaned["nodes"][0]

    bad = _concept()
    bad["edges"] = bad["edges"][:1]
    with pytest.raises(ChartValidationError):
        validate_chart_spec("concept_map", bad)

    bad = _geometry()
    bad["steps"][0]["element_ids"] = ["missing"]
    with pytest.raises(ChartValidationError):
        validate_chart_spec("geometry", bad)


@pytest.mark.parametrize(
    "expression",
    ["__import__('os').system('echo hacked')", "(x).__class__", "open('x')", "y+1"],
)
def test_function_expression_whitelist_blocks_code(expression: str) -> None:
    with pytest.raises(ChartValidationError):
        validate_chart_spec("function_plot", _plot(expression))


def test_parse_accepts_fenced_json_and_unsupported_marker() -> None:
    text = "```json\n" + json.dumps(_flow(), ensure_ascii=False) + "\n```"
    assert parse_chart_response("flowchart", text)["title"] == "求导数"
    with pytest.raises(ai_chart_service.ChartGenerationError, match="不适合"):
        parse_chart_response("flowchart", json.dumps({"unsupported": True, "reason": "不适合"}))


def test_geometry_accepts_prime_labels_and_rejects_fake_square_or_arc() -> None:
    def shape(bottom_right: tuple[float, float]) -> dict[str, Any]:
        return {
            "title": "正方形的面积",
            "elements": [
                {"id": "A", "type": "point", "x": 10, "y": 10},
                {"id": "B", "type": "point", "x": 30, "y": 10},
                {"id": "B'", "type": "point", "x": bottom_right[0], "y": bottom_right[1]},
                {"id": "A'", "type": "point", "x": 10, "y": 30},
                {
                    "id": "sq",
                    "type": "polygon",
                    "points": ["A", "B", "B'", "A'"],
                    "label": "正方形",
                },
                {"id": "side", "type": "segment", "from": "A", "to": "B", "label": "边AB"},
            ],
            "steps": [
                {"title": "看正方形", "text": "观察四条边", "element_ids": ["sq"]},
                {"title": "看一条边", "text": "关注边AB", "element_ids": ["side"]},
            ],
        }

    valid = validate_chart_spec("geometry", shape((30, 30)))
    assert valid["elements"][2]["id"] == "B'"
    with pytest.raises(ChartValidationError, match="直角"):
        validate_chart_spec("geometry", shape((30, 20)))
    arc = _geometry()
    arc["elements"].append(
        {"id": "fake_arc", "type": "segment", "from": "A", "to": "B", "label": "弧AB"}
    )
    with pytest.raises(ChartValidationError, match="弧线"):
        validate_chart_spec("geometry", arc)


class _FakeGateway:
    def __init__(self, answers: list[str]) -> None:
        self.answers = answers
        self.calls: list[dict[str, Any]] = []

    async def stream(
        self,
        *,
        mode: Any,
        messages: list[dict[str, str]],
        request_id: str | None = None,
        max_tokens: int | None = None,
        enable_thinking: bool | None = None,
    ) -> AsyncIterator[GatewayEvent]:
        self.calls.append(
            {
                "messages": messages,
                "max_tokens": max_tokens,
                "enable_thinking": enable_thinking,
            }
        )
        answer = self.answers[len(self.calls) - 1]
        yield GatewayEvent(GatewayEventKind.DELTA, text=answer[:8])
        yield GatewayEvent(GatewayEventKind.DELTA, text=answer[8:])
        yield GatewayEvent(GatewayEventKind.USAGE, tokens=321)
        yield GatewayEvent(GatewayEventKind.DONE)


async def _frames(gen: AsyncIterator[str]) -> list[dict[str, Any]]:
    result = []
    async for frame in gen:
        result.append(json.loads(frame.removeprefix("data: ").strip()))
    return result


def _payload() -> charts_api.ChartCreateIn:
    return charts_api.ChartCreateIn(
        kind="concept_map",
        question="导数和变化率什么关系？",
        answer_markdown="函数在一段区间上的平均变化率取极限，就得到某一点的导数。导数刻画瞬时变化率。"
        * 2,
    )


def test_chart_stream_retries_invalid_output_then_saves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chart_id = uuid.uuid4()
    captured: dict[str, Any] = {}

    async def fake_ready(session: Any, *, chart_id: Any, spec: dict, tokens_used: int) -> Any:
        captured["ready"] = {"spec": spec, "tokens": tokens_used}
        return type(
            "Row",
            (),
            {
                "id": chart_id,
                "kind": "concept_map",
                "title": spec["title"],
                "status": "ready",
                "credits_cost": 50,
                "created_at": None,
                "completed_at": None,
                "question": "q",
                "answer_markdown": "a",
                "spec": spec,
            },
        )()

    class _Session:
        async def __aenter__(self) -> _Session:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def commit(self) -> None:
            return None

    monkeypatch.setattr(ai_chart_service, "mark_chart_ready", fake_ready)
    monkeypatch.setattr("app.db.session.get_session_factory", lambda: _Session)
    gateway = _FakeGateway(["not json", json.dumps(_concept(), ensure_ascii=False)])
    pricing = ai_chart_service.ChartPricing(
        price=50,
        max_input_tokens=7000,
        max_output_tokens=1600,
        attempts=2,
        target_margin=0.45,
        estimated_cost_cny=0.05,
        break_even_credits=45,
        below_cost=False,
        yuan_per_credit=0.00198,
    )

    async def run() -> list[dict[str, Any]]:
        return await _frames(
            charts_api._chart_body(
                chart_id=chart_id, payload=_payload(), gateway=gateway, pricing=pricing
            )
        )

    events = asyncio.run(run())
    assert next(item["type"] for item in events) == "status"
    assert [item["type"] for item in events][-1] == "done"
    assert "progress" in [item["type"] for item in events]
    assert len(gateway.calls) == 2
    assert gateway.calls[0]["max_tokens"] == 1600
    assert gateway.calls[0]["enable_thinking"] is False
    assert gateway.calls[1]["messages"][-2]["role"] == "assistant"
    assert captured["ready"]["tokens"] == 642
    assert captured["ready"]["spec"]["title"] == "导数和变化率"


def test_chart_stream_failure_refunds(monkeypatch: pytest.MonkeyPatch) -> None:
    chart_id = uuid.uuid4()
    failed: list[tuple[Any, str, int]] = []

    async def fake_failed(chart_id_: Any, error_text: str, tokens: int) -> None:
        failed.append((chart_id_, error_text, tokens))

    monkeypatch.setattr(charts_api, "_mark_failed", fake_failed)
    gateway = _FakeGateway(["{}", "{}"])
    pricing = ai_chart_service.ChartPricing(
        price=50,
        max_input_tokens=7000,
        max_output_tokens=1600,
        attempts=2,
        target_margin=0.45,
        estimated_cost_cny=0.05,
        break_even_credits=45,
        below_cost=False,
        yuan_per_credit=0.00198,
    )

    async def run() -> list[dict[str, Any]]:
        return await _frames(
            charts_api._chart_body(
                chart_id=chart_id, payload=_payload(), gateway=gateway, pricing=pricing
            )
        )

    events = asyncio.run(run())
    assert events[-1]["type"] == "error"
    assert events[-1]["refunded"] is True
    assert failed and failed[0][0] == chart_id
    assert failed[0][2] == 642


async def _user(session: AsyncSession, email: str) -> User:
    user = User(email=email, role=UserRole.USER, status=UserStatus.ACTIVE)
    session.add(user)
    await session.flush()
    await get_or_create_account(session, user_id=user.id)
    return user


@pytest.mark.asyncio
async def test_chart_price_floor_with_db(session: AsyncSession) -> None:
    pricing = await ai_chart_service.chart_pricing(session)
    assert pricing.price == 70
    assert pricing.below_cost is False
    await config_service.set_config(session, "ai_chart_price_credits", 1)
    assert (await ai_chart_service.chart_pricing(session)).below_cost is True
    with pytest.raises(ai_chart_service.ServiceUnavailable):
        await ai_chart_service.create_chart(
            session,
            user_id=uuid.uuid4(),
            kind="concept_map",
            question="q",
            answer_markdown="这是一段足够长但不会被接受的回答内容。" * 4,
        )


@pytest.mark.asyncio
async def test_create_fail_refunds_once_and_owner_isolation(session: AsyncSession) -> None:
    owner = await _user(session, "chart-owner@example.com")
    other = await _user(session, "chart-other@example.com")
    before = int(
        await session.scalar(select(CreditAccount.balance).where(CreditAccount.user_id == owner.id))
        or 0
    )
    chart, pricing = await ai_chart_service.create_chart(
        session,
        user_id=owner.id,
        kind="concept_map",
        question="导数是什么？",
        answer_markdown="导数描述函数在某一点的瞬时变化率，是差商的极限。" * 2,
    )
    charged = int(
        await session.scalar(select(CreditAccount.balance).where(CreditAccount.user_id == owner.id))
        or 0
    )
    assert charged == before - pricing.price
    assert chart.status == "generating"
    assert await ai_chart_service.list_charts(session, user_id=owner.id) == []

    failed = await ai_chart_service.mark_chart_failed(
        session, chart_id=chart.id, error_text="格式错误", tokens_used=123
    )
    assert failed is not None and failed.status == "failed"
    refunded = int(
        await session.scalar(select(CreditAccount.balance).where(CreditAccount.user_id == owner.id))
        or 0
    )
    assert refunded == before
    await ai_chart_service.mark_chart_failed(
        session, chart_id=chart.id, error_text="重复失败", tokens_used=999
    )
    assert (
        int(
            await session.scalar(
                select(CreditAccount.balance).where(CreditAccount.user_id == owner.id)
            )
            or 0
        )
        == before
    )
    with pytest.raises(NotFound):
        await ai_chart_service.get_chart(session, user_id=other.id, chart_id=chart.id)
    await session.rollback()


@pytest.mark.asyncio
async def test_ready_chart_is_listed_with_its_answer(session: AsyncSession) -> None:
    owner = await _user(session, "chart-ready@example.com")
    answer = "导数描述函数在某一点的瞬时变化率，是差商的极限。" * 2
    chart, _ = await ai_chart_service.create_chart(
        session, user_id=owner.id, kind="flowchart", question="怎么求导数？", answer_markdown=answer
    )
    spec = validate_chart_spec("flowchart", _flow())
    ready = await ai_chart_service.mark_chart_ready(
        session, chart_id=chart.id, spec=spec, tokens_used=200
    )
    assert ready is not None and ready.status == "ready"
    listed = await ai_chart_service.list_charts(session, user_id=owner.id)
    assert [item.id for item in listed] == [chart.id]
    assert listed[0].answer_markdown == answer
    assert listed[0].spec["steps"][0]["title"] == "写差商"
    await session.rollback()
