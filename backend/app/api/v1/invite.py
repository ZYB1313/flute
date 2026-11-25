"""Reader-facing referral panel (v1.5).

One endpoint: ``GET /invite/overview`` returns the caller's share code, invite
counts and earned Credits. The code is minted lazily here, so accounts that never
open the panel carry no code and no row churn.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.api.deps import CurrentUser
from app.core.deps import DbSession
from app.core.errors import NotFound
from app.models.user import User
from app.schemas.common import ok
from app.services import invite_service

router = APIRouter(prefix="/invite", tags=["invite"])

__all__ = ["router"]


@router.get("/overview", response_model=None, summary="我的邀请")
async def overview(current: CurrentUser, session: DbSession) -> dict[str, Any]:
    """Return the caller's invite code, link counts and earned Credits."""
    user = await session.get(User, current.user_id)
    if user is None:
        raise NotFound("用户不存在")
    data = await invite_service.invite_overview(session, user=user)
    return ok(data)
