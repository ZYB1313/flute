"""Rename a library (v4.7.0).

谁能改：
* 作者：自己建的私有库（``owner_id`` 是本人、``visibility=private``），走读者端
  ``PATCH /spaces/{id}``；别人的库、站长的书一律按「不存在」回 404，不泄露存在性。
* 管理员：任何书，走 ``PATCH /admin/spaces/{id}``。
* 「我的笔记」谁都不能改名，也不能把别的库改成这个名字——笔记库靠固定名字展示。

名称规则：去掉首尾空白、内部连续空白收成一个空格；不能为空；最多
:data:`MAX_NAME_CHARS` 字（与 ``spaces.name`` 列宽一致）；不能含换行和控制字符。

唯一性：站长的书在站长的书里唯一（与新建书的重名拒绝同口径，但不拿读者的私有库
去挡站长——那会泄露别人的私有书名）；自建库只在同一作者的库里唯一。

只改 ``spaces.name``：``slug`` 不变，书签、画线分组、链接都不受影响。书名在各处都是
读取时现查的（没有缓存、不进全文检索），所以没有别的地方要刷新；自建库对应的解析
任务标题一并改掉，免得「我的自建」列表还显示旧名。
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Final

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequest, ErrorCode
from app.models.enums import AuditAction, SpaceVisibility
from app.models.self_build import ParseJob
from app.models.space import Space
from app.services.audit import write_audit

__all__ = ["MAX_NAME_CHARS", "rename_space", "validate_space_name"]

MAX_NAME_CHARS: Final[int] = 200
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]")
_SPACES: Final = re.compile(r"[ \t\u00a0\u3000]+")


def validate_space_name(raw: str | None) -> str:
    """Normalise and check a library name.

    Args:
        raw: what the user typed.

    Returns:
        str: the cleaned name.

    Raises:
        BadRequest: empty, too long, control characters, or the reserved
            notes-library name.
    """
    from app.services.notes_service import NOTES_SPACE_NAME

    text = raw or ""
    if _CONTROL.search(text.strip()):
        raise BadRequest("名称不能包含换行或控制字符", code=ErrorCode.BAD_REQUEST)
    name = _SPACES.sub(" ", text).strip()
    if not name:
        raise BadRequest("名称不能为空", code=ErrorCode.BAD_REQUEST)
    if len(name) > MAX_NAME_CHARS:
        raise BadRequest(f"名称最多 {MAX_NAME_CHARS} 个字", code=ErrorCode.BAD_REQUEST)
    if name == NOTES_SPACE_NAME:
        raise BadRequest(f"「{NOTES_SPACE_NAME}」是笔记库专用的名称", code=ErrorCode.BAD_REQUEST)
    return name


async def rename_space(
    session: AsyncSession,
    space: Space,
    raw_name: str,
    *,
    actor_user_id: uuid.UUID,
    ip: str | None,
    via: str,
) -> dict[str, Any]:
    """Validate and apply a new name; the caller has checked permission and commits.

    Args:
        session: database session.
        space: the library.
        raw_name: requested name.
        actor_user_id: who renames (audit).
        ip: client address (audit).
        via: ``owner`` or ``admin`` (audit).

    Returns:
        dict[str, Any]: ``{"id", "slug", "name", "changed"}``.

    Raises:
        BadRequest: invalid name, notes library, or a clash.
    """
    from app.services.notes_service import NOTES_SPACE_NAME, is_notes_space

    if is_notes_space(space):
        raise BadRequest(f"「{NOTES_SPACE_NAME}」不能改名", code=ErrorCode.BAD_REQUEST)
    name = validate_space_name(raw_name)
    old = space.name
    if name == old:
        return {"id": str(space.id), "slug": space.slug, "name": name, "changed": False}

    clash_stmt = select(func.count()).select_from(Space).where(Space.id != space.id)
    clash_stmt = clash_stmt.where(func.lower(Space.name) == name.lower())
    if space.visibility is SpaceVisibility.PRIVATE:
        clash_stmt = clash_stmt.where(Space.owner_id == space.owner_id).where(
            Space.visibility == SpaceVisibility.PRIVATE
        )
    else:
        clash_stmt = clash_stmt.where(Space.visibility != SpaceVisibility.PRIVATE)
    if int(await session.scalar(clash_stmt) or 0):
        raise BadRequest(f"已经有叫「{name}」的知识库了，换个名字吧", code=ErrorCode.BAD_REQUEST)

    space.name = name
    if space.visibility is SpaceVisibility.PRIVATE:
        await session.execute(
            update(ParseJob)
            .where(ParseJob.space_id == space.id)
            .values(title=name)
            .execution_options(synchronize_session=False)
        )
    await session.flush()
    await write_audit(
        session,
        action=AuditAction.NODE_UPDATE,
        actor_user_id=actor_user_id,
        target_type="space",
        target_id=str(space.id),
        ip=ip,
        detail={"rename": True, "from": old, "to": name, "via": via},
    )
    return {"id": str(space.id), "slug": space.slug, "name": name, "changed": True}
