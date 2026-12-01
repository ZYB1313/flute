"""Current-account access state endpoint (v1.9).

``GET /api/v1/me/access`` 是前端一切试用/到期 UI 的唯一数据源：状态、
到期时刻、剩余天数、当日 AI 额度、数据保留截止与价值回顾统计全部由
后端派生（access_service.get_access），禁止前端自行推算到期。

本端点用 ``CurrentAccount``（只鉴权、不受到期锁）——到期账号必须能
读到自己的状态，否则弹窗无从触发。它同时在 deps 的白名单里，双保险。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.api.deps import CurrentAccount
from app.core.deps import DbSession
from app.schemas.common import ok
from app.services.access_service import get_access

__all__ = ["router"]

router = APIRouter(prefix="/me", tags=["me"])


@router.get("/access", summary="当前账号访问状态")
async def my_access(current: CurrentAccount, session: DbSession) -> dict[str, Any]:
    """Return the derived access state for the signed-in account.

    Args:
        current: the authenticated principal (expiry gate bypassed).
        session: request-scoped database session.

    Returns:
        dict[str, Any]: ``ok`` envelope with state / trial_end / days_left /
        ai_used_today / ai_limit / data_expires_at / stats.
    """
    info = await get_access(session, current.user, with_stats=True)
    return ok(info.to_payload())
