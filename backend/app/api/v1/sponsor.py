"""Public sponsor credential lookup endpoint (v1.9, D6 / 需求五).

「已赞助，查询激活码」浮窗的后端。公开端点（到期账号必须能走到），
安全靠：凭据哈希精确匹配 + 同 IP 每日 5 次限流 + 统一未命中文案。
凭据类型由后台配置决定（order_no | email），前端只出一个输入框。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.deps import DbSession, request_ip
from app.core.errors import TooManyRequests
from app.core.ratelimit import check_rate
from app.schemas.common import ok
from app.services.access_service import trial_config
from app.services.sponsor_service import query_sponsor_code

__all__ = ["router"]

router = APIRouter(prefix="/sponsor", tags=["sponsor"])


class SponsorLookupIn(BaseModel):
    """Self-service query payload.

    Attributes:
        credential: the order number or email used at sponsorship time.
    """

    model_config = ConfigDict(extra="forbid")
    credential: str = Field(min_length=1, max_length=320)


async def _rate_sponsor_lookup(request: Request) -> None:
    """Per-IP daily cap (5/day) so the endpoint cannot be walked.

    Args:
        request: the incoming request.
    """
    await check_rate("sponsor_lookup", request, "rate_limit_sponsor_lookup")


@router.get("/config", summary="赞助查询凭据类型")
async def sponsor_config(session: DbSession) -> dict[str, Any]:
    """Return the configured credential type for the query form.

    Args:
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``credential_type``.
    """
    cfg = await trial_config(session)
    return ok({"credential_type": cfg.credential_type})


@router.post(
    "/lookup",
    summary="凭据查询激活码",
    dependencies=[Depends(_rate_sponsor_lookup)],
)
async def sponsor_lookup(
    payload: SponsorLookupIn, request: Request, session: DbSession
) -> dict[str, Any]:
    """Exact-match self-service lookup (需求五).

    命中且未兑换 → 返回激活码；已兑换 → 提示已使用；未命中 → 统一文案，
    不返回任何「存在但不匹配」的暗示。限流超限由 check_rate 抛 429。

    Args:
        payload: the credential.
        request: the incoming request.
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with found / status / code / message.

    Raises:
        TooManyRequests: per-IP daily cap reached.
    """
    cfg = await trial_config(session)
    try:
        result = await query_sponsor_code(
            session,
            credential_type=cfg.credential_type,
            credential=payload.credential,
            request_ip=request_ip(request),
        )
    except TooManyRequests:
        raise
    return ok(
        {
            "found": result.found,
            "status": result.status,
            "code": result.code,
            "message": result.message,
        }
    )
