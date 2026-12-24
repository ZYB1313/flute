"""User-owned interactive AI diagrams (v2.4.0).

Creating a diagram is an AI call and therefore streams over SSE. Everything
before opening the stream (availability, trial quota, wallet lock, charge and
row creation) happens in the request transaction, so a refusal is a normal JSON
error. The generator then works in independent sessions because request-scoped
DB dependencies are already closed once a ``StreamingResponse`` starts.

The model receives the answered question and reply, never raw HTML execution
privileges. Output crosses :mod:`app.services.ai_chart_service`'s whitelist
before a ready row is stored. A failed or cancelled generation refunds the
full price; a ready chart can be reopened without another charge.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CurrentUser
from app.api.v1.ai import get_gateway
from app.core.deps import DbSession
from app.schemas.common import ok
from app.services import access_service, ai_chart_service
from app.services.ai_chart_service import (
    CHART_KINDS,
    INTERACTIVE_KIND,
    ChartGenerationError,
    ChartPricing,
    ChartUnsupportedError,
    ChartValidationError,
)
from app.services.ai_gateway.gateway import AIGateway, GatewayEventKind
from app.services.ai_gateway.routing import MODEL_DEEPSEEK_FLASH, RoutingMode

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.ai_charts")
router = APIRouter(prefix="/ai/charts", tags=["ai-charts"])
Gateway = Annotated[AIGateway, Depends(get_gateway)]

_SSE_HEADERS = {
    "X-Accel-Buffering": "no",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}

#: Model order for chart generation. The v2.5.0 real-channel probe that
#: accepted 14/15 cases ran on ``deepseek-flash``; the generic CHAT preference
#: puts the free GLM channels first. Passing this as ``preferred_models`` puts
#: the validated model first while the gateway still appends its default
#: preference as fallback (see AIGateway._rank_for).
_CHART_PREFERRED_MODELS: Final[tuple[str, ...]] = (MODEL_DEEPSEEK_FLASH,)


class ChartCreateIn(BaseModel):
    """Input needed to illustrate one existing AI reply."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal[
        "concept_map",
        "comparison_table",
        "flowchart",
        "function_plot",
        "geometry",
        "interactive_html",
    ]
    question: str = Field(min_length=1, max_length=2000)
    answer_markdown: str = Field(min_length=12, max_length=12000)


def _frame(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _mark_failed(chart_id: uuid.UUID, error_text: str, tokens: int) -> None:
    """Refund in a fresh session so a dropped request cannot keep the charge."""
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        await ai_chart_service.mark_chart_failed(
            session, chart_id=chart_id, error_text=error_text, tokens_used=tokens
        )
        await session.commit()


async def _chart_body(
    *,
    chart_id: uuid.UUID,
    payload: ChartCreateIn,
    gateway: AIGateway,
    pricing: ChartPricing,
) -> AsyncIterator[str]:
    """Run at most the priced number of structured attempts and save one result."""
    from app.db.session import get_session_factory

    factory = get_session_factory()
    total_tokens = 0
    active_kind = payload.kind
    used_fallback = False
    previous_output = ""
    last_validation_error = ""
    finished = False
    safe_error = "这次没有生成成功，Credits 已退回，请再试一次"
    yield _frame(
        {
            "type": "status",
            "chart_id": str(chart_id),
            "status": "generating",
            "price": pricing.price,
            "kind": payload.kind,
        }
    )
    try:
        for attempt in range(pricing.attempts):
            messages = ai_chart_service.build_chart_messages(
                active_kind,
                question=payload.question,
                answer=payload.answer_markdown,
                previous_output=previous_output or None,
                validation_error=last_validation_error or None,
            )
            if (
                previous_output
                and not ai_chart_service.messages_within_budget(
                    messages, pricing.max_input_tokens
                )
            ):
                # The quoted previous output only helps the repair. Drop it
                # before failing a request whose first attempt fit the budget.
                messages = ai_chart_service.build_chart_messages(
                    active_kind,
                    question=payload.question,
                    answer=payload.answer_markdown,
                    previous_output=None,
                    validation_error=last_validation_error or None,
                )
            if not ai_chart_service.messages_within_budget(messages, pricing.max_input_tokens):
                raise ChartGenerationError("这条回答过长，无法在图解输入上限内完成")
            text_parts: list[str] = []
            transport_error = ""
            async for event in gateway.stream(
                # 整页代码要写一分多钟，借用费曼的长超时；用哪个模型由 preferred_models 定。
                mode=RoutingMode.FEYNMAN
                if payload.kind == INTERACTIVE_KIND
                else RoutingMode.CHAT,
                messages=messages,
                request_id=f"{chart_id.hex}-{attempt + 1}",
                max_tokens=pricing.max_output_tokens,
                enable_thinking=False,
                preferred_models=_CHART_PREFERRED_MODELS,
            ):
                if event.kind is GatewayEventKind.DELTA:
                    text_parts.append(event.text)
                elif event.kind is GatewayEventKind.QUEUED:
                    yield _frame({"type": "queued", "position": event.position})
                elif event.kind is GatewayEventKind.USAGE:
                    total_tokens += max(0, int(event.tokens))
                elif event.kind is GatewayEventKind.ERROR:
                    transport_error = event.text or "AI 服务暂时不可用，请稍后再试"
                    break
            previous_output = "".join(text_parts)
            if transport_error:
                last_validation_error = (
                    f"上一次模型调用中断（{transport_error}），输出可能不完整，请重新完整输出"
                )
                logger.warning(
                    "ai chart transport error chart=%s attempt=%s reason=%s",
                    chart_id,
                    attempt + 1,
                    transport_error,
                )
                if attempt + 1 < pricing.attempts:
                    yield _frame(
                        {
                            "type": "progress",
                            "text": "AI 暂时繁忙，正在重新生成图解…",
                        }
                    )
                    continue
                raise ChartGenerationError("AI 暂时繁忙，未生成图解，Credits 已退回")
            try:
                spec = ai_chart_service.parse_chart_response(active_kind, previous_output)
            except ChartUnsupportedError as exc:
                logger.info(
                    "ai chart unsupported chart=%s kind=%s attempt=%s reason=%s",
                    chart_id,
                    active_kind,
                    attempt + 1,
                    exc,
                )
                if attempt + 1 >= pricing.attempts:
                    raise ChartGenerationError(
                        "这次未能生成图解，Credits 已退回，请再试一次"
                    ) from exc
                fallback_kind = ai_chart_service.fallback_chart_kind(active_kind)
                if not used_fallback and fallback_kind != active_kind:
                    # Do not stop at the model's cautious refusal: switch to a
                    # more permissive diagram kind within the same priced budget.
                    active_kind = fallback_kind
                    used_fallback = True
                    previous_output = ""
                    last_validation_error = ""
                    yield _frame(
                        {
                            "type": "progress",
                            "text": "正在换用更通用的图解形式重新整理…",
                        }
                    )
                else:
                    previous_output = ""
                    last_validation_error = (
                        "上一版返回了 unsupported，但这段回答可以整理成学习图解。"
                        "请直接按当前类型输出完整 JSON 对象，不要再返回 unsupported。"
                    )
                    yield _frame(
                        {"type": "progress", "text": "正在换一种方式整理图解…"}
                    )
                continue
            except ChartValidationError as exc:
                last_validation_error = str(exc)
                logger.info(
                    "ai chart validation failed chart=%s attempt=%s reason=%s",
                    chart_id,
                    attempt + 1,
                    last_validation_error,
                )
                if attempt + 1 < pricing.attempts:
                    fallback_kind = ai_chart_service.fallback_chart_kind(active_kind)
                    if (
                        not used_fallback
                        and active_kind != INTERACTIVE_KIND
                        and active_kind != "concept_map"
                        and fallback_kind != active_kind
                    ):
                        # A stricter diagram type failed its quality gate. Use
                        # the remaining attempt on the general concept map,
                        # which can still teach the same answer accurately.
                        active_kind = fallback_kind
                        used_fallback = True
                        previous_output = ""
                        last_validation_error = ""
                        yield _frame(
                            {
                                "type": "progress",
                                "text": "正在换用概念关系图重新整理…",
                            }
                        )
                        continue
                    yield _frame(
                        {
                            "type": "progress",
                            "text": "正在整理图解结构…",
                        }
                    )
                    continue
                raise ChartGenerationError(
                    "这次没有通过结构整理，Credits 已退回，请再试一次"
                ) from exc
            async with factory() as session:
                ready_kwargs: dict[str, Any] = {}
                if active_kind != payload.kind:
                    ready_kwargs["kind"] = active_kind
                saved = await ai_chart_service.mark_chart_ready(
                    session,
                    chart_id=chart_id,
                    spec=spec,
                    tokens_used=total_tokens,
                    **ready_kwargs,
                )
                await session.commit()
            if saved is None:
                finished = True
                return
            finished = True
            yield _frame({"type": "done", "chart": ai_chart_service.chart_detail(saved)})
            return
        raise ChartGenerationError(safe_error)
    except ChartUnsupportedError as exc:
        # Unsupported replies are a deliberate refusal, not a transport failure.
        logger.info("ai chart refused chart=%s reason=%s", chart_id, exc)
        raw_message = str(exc)
        await _mark_failed(chart_id, raw_message, total_tokens)
        yield _frame(
            {
                "type": "error",
                "text": "这次未能生成图解，Credits 已退回，请再试一次",
                "refunded": True,
            }
        )
    except ChartGenerationError as exc:
        raw_message = str(exc)
        if "Credits 已退回" in raw_message:
            safe_error = raw_message[:120]
        elif "过长" in raw_message:
            safe_error = "这条回答过长，无法生成图解，Credits 已退回"
        elif "AI" in raw_message and "失败" in raw_message:
            safe_error = "AI 暂时繁忙，未生成图解，Credits 已退回"
        await _mark_failed(chart_id, raw_message, total_tokens)
        logger.warning("ai chart failed chart=%s reason=%s", chart_id, raw_message)
        yield _frame({"type": "error", "text": safe_error, "refunded": True})
    except asyncio.CancelledError:
        # A closed tab aborts the stream. Shield the refund from the cancellation
        # already in flight, then re-raise so Starlette can finish cleanup.
        try:
            await asyncio.shield(_mark_failed(chart_id, "连接断开，生成已取消", total_tokens))
        except Exception:  # pragma: no cover - best-effort on a dying connection
            logger.exception("ai chart cancellation refund failed chart=%s", chart_id)
        raise
    except Exception:
        logger.exception("ai chart unexpected failure chart=%s", chart_id)
        try:
            await _mark_failed(chart_id, "生成失败", total_tokens)
        except Exception:  # pragma: no cover - never leak an infra error to SSE
            logger.exception("ai chart failure refund failed chart=%s", chart_id)
        yield _frame({"type": "error", "text": safe_error, "refunded": True})
    finally:
        # The normal disconnect path reaches this only when no terminal event
        # was produced (e.g. the socket died after the upstream already ended).
        if not finished:
            try:
                await asyncio.shield(_mark_failed(chart_id, "连接断开，生成已取消", total_tokens))
            except Exception:
                logger.debug("ai chart final refund no-op chart=%s", chart_id, exc_info=True)


@router.get("/meta", summary="AI 图解可用类型与价格")
async def chart_meta(session: DbSession, current: CurrentUser) -> dict[str, Any]:
    """Current account can see the same price, quota and kinds the charge path uses."""
    pricing = await ai_chart_service.chart_pricing(session)
    trial = await ai_chart_service.chart_trial_quota(session, current.user)
    interactive = await ai_chart_service.chart_pricing(session, INTERACTIVE_KIND)
    return ok(
        {
            "enabled": not pricing.below_cost,
            "price": pricing.price,
            "kinds": [{"value": key, "label": label} for key, label in CHART_KINDS.items()],
            "trial": trial.as_dict() if trial is not None else None,
            "interactive": {
                "enabled": not interactive.below_cost,
                "price": interactive.price,
            },
        }
    )


@router.get("", summary="我的 AI 图表")
async def my_charts(session: DbSession, current: CurrentUser, limit: int = 30) -> dict[str, Any]:
    """Only the signed-in account's ready charts, with paired answers and specs."""
    rows = await ai_chart_service.list_charts(session, user_id=current.user_id, limit=limit)
    await session.commit()
    return ok([ai_chart_service.chart_detail(row) for row in rows])


#: 互动模块的沙箱外壳。页面本身不含任何内容，由父页面用 postMessage 送入 HTML；
#: 安全性来自响应头：sandbox 且不给 allow-same-origin，脚本读不到登录态与父页面；
#: default-src 'none' 禁掉一切网络请求，页面里就算写了外链也发不出去。
_FRAME_CSP = (
    "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:; "
    "form-action 'none'; base-uri 'none'; frame-ancestors 'self'"
)
_FRAME_HTML = """<!doctype html><meta charset="utf-8"><script>
addEventListener("message", function (e) {
  if (e.source !== parent || !e.data || typeof e.data.fluteHtml !== "string") return;
  document.open(); document.write(e.data.fluteHtml); document.close();
});
parent.postMessage({ fluteModule: "ready" }, "*");
</script>"""


@router.get("/frame", summary="互动模块沙箱外壳")
async def module_frame() -> HTMLResponse:
    """Serve the empty sandbox shell. Public: it carries no user data."""
    return HTMLResponse(
        _FRAME_HTML,
        headers={"Content-Security-Policy": _FRAME_CSP, "Cache-Control": "public, max-age=3600"},
    )


class OwnHtmlIn(BaseModel):
    """A module the user wrote or pasted."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="", max_length=80)
    html: str = Field(min_length=1, max_length=ai_chart_service.MAX_HTML_BYTES)


@router.post("/own-html", summary="保存自己写的 HTML 模块")
async def create_own_html(
    payload: OwnHtmlIn, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Store pasted HTML; free, and only ever shown to its owner inside the sandbox."""
    row = await ai_chart_service.save_own_html(
        session, user_id=current.user_id, title=payload.title, html=payload.html
    )
    await session.commit()
    return ok(ai_chart_service.chart_detail(row))


@router.get("/{chart_id}", summary="查看我的 AI 图表")
async def chart_detail(
    chart_id: uuid.UUID, session: DbSession, current: CurrentUser
) -> dict[str, Any]:
    """Owner-scoped detail; another account's id is reported as missing."""
    row = await ai_chart_service.get_chart(session, user_id=current.user_id, chart_id=chart_id)
    return ok(ai_chart_service.chart_detail(row))


@router.post("", summary="根据 AI 回答生成交互图解")
async def create_chart(
    payload: ChartCreateIn,
    session: DbSession,
    current: CurrentUser,
    gateway: Gateway,
) -> StreamingResponse:
    """Charge once in the request transaction, then stream a validated chart."""
    pricing = await ai_chart_service.chart_pricing(session, payload.kind)
    if pricing.below_cost:
        from app.core.errors import ServiceUnavailable

        raise ServiceUnavailable("AI 生图暂不可用：当前定价低于成本，请稍后再试")
    await gateway.ensure_available(
        RoutingMode.CHAT, preferred_models=_CHART_PREFERRED_MODELS
    )
    chart, pricing = await ai_chart_service.create_chart(
        session,
        user=current.user,
        kind=payload.kind,
        question=payload.question,
        answer_markdown=payload.answer_markdown,
    )
    # This may raise 429 for trial accounts; the dependency rolls back the
    # uncommitted row and its Credit spend as one unit.
    await access_service.bump_ai_usage(session, current.user)
    await session.commit()
    return StreamingResponse(
        _chart_body(chart_id=chart.id, payload=payload, gateway=gateway, pricing=pricing),
        media_type="text/event-stream; charset=utf-8",
        headers=_SSE_HEADERS,
    )
