"""Operator-configurable PBL routing, pricing and trial access.

The content workbench already owns content safety. This module is the single
source for the commercial controls layered on top: which channel carries PBL
model calls, how many Credits each action costs, and what a trial account may
do. Defaults preserve the pre-existing experience (free learning loop, two
free similar-problem demos, no trial feature caps).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import PblTrialLimit
from app.models.pbl import PblEvent
from app.models.user import User
from app.services.access_service import get_access
from app.services.config_service import get_config

__all__ = [
    "DEFAULT_ACCESS_RULES",
    "FEATURE_CATALOG",
    "FEATURE_EVENTS",
    "access_rules",
    "ai_channel_id",
    "ensure_feature_access",
    "ensure_module_access",
    "trial_enabled",
]


@dataclass(frozen=True, slots=True)
class FeatureSpec:
    """One configurable PBL action."""

    key: str
    label: str
    event_kinds: tuple[str, ...]
    trial_allowed: bool = True
    trial_limit: int = -1
    student_facing: bool = True


FEATURE_CATALOG: Final[tuple[FeatureSpec, ...]] = (
    FeatureSpec("start", "开始 / 重做微项目", ("start", "redo")),
    FeatureSpec("predict", "提交预判", ("predict",)),
    FeatureSpec("thread_check", "检查思路", ("thread_check",)),
    FeatureSpec("hint", "查看提示", ("help",)),
    FeatureSpec("step_check", "检查步骤", ("step_check",)),
    FeatureSpec("step_answer", "查看步骤答案", ("step_answer_viewed",)),
    FeatureSpec("delivery", "提交交付", ("deliver",)),
    FeatureSpec("coach", "问教练", ("coach",)),
    FeatureSpec("retry", "错步回练", ("retry",)),
    FeatureSpec("l4_demo", "相似题示范", ("demo",)),
    FeatureSpec("path_review", "路径结项评审", ("path_review",)),
    FeatureSpec("card_draft", "后台 AI 拆解草稿", (), student_facing=False),
)

FEATURE_EVENTS: Final[dict[str, tuple[str, ...]]] = {
    spec.key: spec.event_kinds for spec in FEATURE_CATALOG
}
FEATURE_LABELS: Final[dict[str, str]] = {spec.key: spec.label for spec in FEATURE_CATALOG}
DEFAULT_ACCESS_RULES: Final[dict[str, dict[str, Any]]] = {
    spec.key: {"trial_allowed": spec.trial_allowed, "trial_limit": spec.trial_limit}
    for spec in FEATURE_CATALOG
    if spec.student_facing
}


def _bounded_limit(value: Any, fallback: int) -> int:
    if value is None or value == "":
        return fallback
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    if number < 0:
        return -1
    return min(number, 100_000)


def _as_bool(value: Any, fallback: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return fallback


async def ai_channel_id(session: AsyncSession) -> str | None:
    """Configured PBL channel id, or None to keep the default routing."""
    raw = await get_config(session, "pbl_ai_channel_id", default="")
    value = raw.strip() if isinstance(raw, str) else ""
    return value or None


async def trial_enabled(session: AsyncSession) -> bool:
    """Whether trial accounts may enter the PBL module at all."""
    raw = await get_config(session, "pbl_trial_enabled", default=True)
    return _as_bool(raw, True)


async def access_rules(session: AsyncSession) -> dict[str, dict[str, Any]]:
    """Effective per-feature trial rules, merging stored overrides onto defaults."""
    raw = await get_config(session, "pbl_access_rules", default=None)
    stored = raw if isinstance(raw, dict) else {}
    out: dict[str, dict[str, Any]] = {}
    for spec in FEATURE_CATALOG:
        if not spec.student_facing:
            continue
        default = DEFAULT_ACCESS_RULES[spec.key]
        override = stored.get(spec.key)
        override = override if isinstance(override, dict) else {}
        allowed_raw = override.get("trial_allowed", default["trial_allowed"])
        allowed = _as_bool(allowed_raw, bool(default["trial_allowed"]))
        out[spec.key] = {
            "trial_allowed": allowed,
            "trial_limit": _bounded_limit(override.get("trial_limit"), int(default["trial_limit"])),
        }
    return out


async def ensure_module_access(session: AsyncSession, user: User) -> None:
    """Block trial accounts when the operator disabled trial PBL access."""
    if not await trial_enabled(session):
        info = await get_access(session, user)
        if info.state == "trial":
            raise PblTrialLimit("PBL 项目为激活账号专属功能，试用期内暂不可用。激活后即可继续。")


def _trial_started_at(user: User) -> datetime | None:
    return getattr(user, "trial_started_at", None)


async def ensure_feature_access(session: AsyncSession, user: User, feature: str) -> None:
    """Enforce the per-feature trial allow switch and lifetime usage cap."""
    await ensure_module_access(session, user)
    if feature not in FEATURE_EVENTS or not FEATURE_EVENTS[feature]:
        return
    info = await get_access(session, user)
    if info.state != "trial":
        return
    rules = await access_rules(session)
    rule = rules.get(feature, DEFAULT_ACCESS_RULES.get(feature, {}))
    label = FEATURE_LABELS.get(feature, feature)
    if not rule.get("trial_allowed", True):
        raise PblTrialLimit(f"「{label}」在试用期内暂不可用，激活账号后即可使用。")
    limit = int(rule.get("trial_limit", -1))
    if limit < 0:
        return
    kinds = FEATURE_EVENTS[feature]
    stmt = (
        select(func.count())
        .select_from(PblEvent)
        .where(PblEvent.user_id == user.id, PblEvent.kind.in_(kinds))
    )
    started = _trial_started_at(user)
    if started is not None:
        stmt = stmt.where(PblEvent.created_at >= started)
    used = int(await session.scalar(stmt) or 0)
    if used >= limit:
        if limit == 0:
            raise PblTrialLimit(f"「{label}」在试用期内不可用，激活账号后即可使用。")
        raise PblTrialLimit(
            f"试用期内「{label}」可用 {limit} 次，当前已用完。"
            "激活账号后可继续不限次使用。"
        )
