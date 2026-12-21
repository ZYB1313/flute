"""Account sync for personal project books (v2.5.0).

The browser and export file share one whitelisted snapshot shape. The server is
deliberately not a second project editor: it validates, stores and returns the
snapshot with an optimistic revision. A stale write never overwrites newer
cloud work; the client offers an explicit choice instead.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, Conflict
from app.models.project_workspace import ProjectWorkspace

__all__ = [
    "clean_project_snapshot",
    "get_project_workspace",
    "save_project_workspace",
]

_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")
_STATUSES = {"open", "asking", "resolved"}
_MAX_PROJECTS = 50
_MAX_BLOCKERS = 100
_MAX_LOGS = 1000
_MAX_IDEAS = 300


def _text(value: Any, name: str, limit: int, *, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise BadRequest(f"{name}格式不正确")
    result = value.strip() if required else value
    if required and not result:
        raise BadRequest(f"{name}不能为空")
    if len(result) > limit:
        raise BadRequest(f"{name}过长，最多 {limit} 个字符")
    return result


def _id(value: Any, name: str) -> str:
    result = _text(value, name, 80, required=True)
    if not _ID_RE.fullmatch(result):
        raise BadRequest(f"{name}标识不合法")
    return result


def _items(value: Any, name: str, limit: int) -> list[Any]:
    if not isinstance(value, list) or len(value) > limit:
        raise BadRequest(f"{name}必须是列表，且不超过 {limit} 项")
    return value


def _object(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise BadRequest(f"{name}格式不正确")
    return value


def _clean_idea(raw: Any) -> dict[str, Any]:
    item = _object(raw, "AI 想法卡")
    blocker_id = item.get("blockerId")
    return {
        "id": _id(item.get("id"), "想法卡"),
        "title": _text(item.get("title"), "想法卡标题", 120, required=True),
        "content": _text(item.get("content"), "想法卡内容", 8000, required=True),
        "blockerId": _id(blocker_id, "关联卡点") if blocker_id else "",
        "createdAt": _text(item.get("createdAt"), "想法卡时间", 40)
        or datetime.now(UTC).isoformat(),
    }


def _clean_blocker(raw: Any) -> dict[str, Any]:
    item = _object(raw, "卡点")
    status = item.get("status", "open")
    if status not in _STATUSES:
        raise BadRequest("卡点状态只能是 open / asking / resolved")
    refs = [
        _text(ref, "引用", 120, required=True) for ref in _items(item.get("refs", []), "引用", 30)
    ]
    return {
        "id": _id(item.get("id"), "卡点"),
        "title": _text(item.get("title"), "卡点标题", 120, required=True),
        "source": _text(item.get("source"), "卡点来源", 80),
        "status": status,
        "work": _text(item.get("work"), "演算草稿", 30000),
        "nextStep": _text(item.get("nextStep"), "下一步", 500),
        "refs": refs,
        "createdAt": _text(item.get("createdAt"), "卡点时间", 40) or datetime.now(UTC).isoformat(),
    }


def _clean_project(raw: Any) -> dict[str, Any]:
    item = _object(raw, "项目")
    return {
        "id": _id(item.get("id"), "项目"),
        "title": _text(item.get("title"), "项目标题", 120, required=True),
        "source": _text(item.get("source"), "项目来源", 120),
        "blockers": [
            _clean_blocker(blocker)
            for blocker in _items(item.get("blockers", []), "卡点", _MAX_BLOCKERS)
        ],
        "ideas": [
            _clean_idea(idea) for idea in _items(item.get("ideas", []), "AI 想法卡", _MAX_IDEAS)
        ],
        "log": [
            {
                "id": _id(_object(entry, "日志").get("id"), "日志"),
                "at": _text(_object(entry, "日志").get("at"), "日志时间", 40),
                "text": _text(_object(entry, "日志").get("text"), "日志内容", 1000, required=True),
            }
            for entry in _items(item.get("log", []), "项目日志", _MAX_LOGS)
        ],
        "createdAt": _text(item.get("createdAt"), "项目时间", 40) or datetime.now(UTC).isoformat(),
    }


def clean_project_snapshot(raw: Any) -> list[dict[str, Any]]:
    """Whitelist and validate the complete project-book snapshot.

    Args:
        raw: candidate projects list from a JSON request or export file.

    Returns:
        list[dict[str, Any]]: freshly-built objects containing known fields only.

    Raises:
        BadRequest: shape, id, enum or size rule is violated.
    """
    projects = [_clean_project(item) for item in _items(raw, "项目列表", _MAX_PROJECTS)]
    ids = [item["id"] for item in projects]
    if len(set(ids)) != len(ids):
        raise BadRequest("项目标识不能重复")
    return projects


def _view(row: ProjectWorkspace | None) -> dict[str, Any]:
    if row is None:
        return {"projects": [], "revision": 0, "updated_at": None}
    return {
        "projects": row.projects or [],
        "revision": row.revision,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def get_project_workspace(session: AsyncSession, *, user_id: uuid.UUID) -> dict[str, Any]:
    """Return the signed-in account's snapshot, or an empty revision-0 view."""
    row = await session.scalar(select(ProjectWorkspace).where(ProjectWorkspace.user_id == user_id))
    return _view(row)


async def save_project_workspace(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    projects: Any,
    expected_revision: int,
) -> dict[str, Any]:
    """Store a snapshot only if the caller based it on the current revision.

    Args:
        session: request transaction.
        user_id: snapshot owner.
        projects: candidate snapshot.
        expected_revision: revision read by the client before editing.

    Returns:
        dict[str, Any]: canonical snapshot with the new revision.

    Raises:
        Conflict: another device saved a newer revision.
    """
    clean = clean_project_snapshot(projects)
    row = (
        await session.execute(
            select(ProjectWorkspace).where(ProjectWorkspace.user_id == user_id).with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        if expected_revision != 0:
            raise Conflict("云端项目本已有更新，请先载入云端版本")
        row = ProjectWorkspace(user_id=user_id, projects=clean, revision=1)
        session.add(row)
        try:
            await session.flush()
        except IntegrityError as exc:
            await session.rollback()
            raise Conflict("云端项目本刚刚更新，请重新载入") from exc
        await session.refresh(row)
    else:
        if row.revision != expected_revision:
            raise Conflict("云端项目本已有更新，请先处理同步冲突")
        row.projects = clean
        row.revision += 1
        await session.flush()
        # updated_at uses server-side onupdate and is expired after the flush.
        await session.refresh(row)
    return _view(row)
