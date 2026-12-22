"""Reader-facing welfare campaign: read the current offer and claim it once."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CurrentUser
from app.core.deps import DbSession
from app.schemas.common import ok
from app.services import welfare_service

__all__ = ["router"]

router = APIRouter(prefix="/welfare", tags=["welfare"])


class WelfareClaimIn(BaseModel):
    """Campaign the user saw in the popup; rejects stale rounds."""

    model_config = ConfigDict(extra="forbid")

    campaign_id: str = Field(min_length=1, max_length=64)


@router.get("/current")
async def current(session: DbSession, current_user: CurrentUser) -> dict[str, Any]:
    """Return the active welfare campaign, if this account is eligible."""
    return ok(await welfare_service.status_for_user(session, current_user.user))


@router.post("/claim")
async def claim(
    payload: WelfareClaimIn, session: DbSession, current_user: CurrentUser
) -> dict[str, Any]:
    """Claim this round's Credits; repeated calls return the same grant."""
    result = await welfare_service.claim(
        session, current_user.user, campaign_id=payload.campaign_id
    )
    await session.commit()
    return ok(result)
