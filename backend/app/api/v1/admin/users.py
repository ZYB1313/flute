"""Admin user management endpoints (E-admin).

Operations for managing registered readers:

* **List users** -- paginated, with license status.
* **Disable/enable a user** -- toggles ``User.status`` between ``active``
  and ``disabled``. A disabled user cannot log in.
* **Extend a license** -- pushes ``License.expire_at`` forward by N days.
* **Force logout** -- revokes all active sessions for a user.
* **Change role** -- promotes a reader to admin, or takes the role back.

All routes require ``CurrentAdmin``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import Field
from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import selectinload

from app.api.deps import CurrentAdmin
from app.api.v1.admin.reauth import ConfirmIn, confirm_operator
from app.core.deps import (
    DbSession,
    parse_enum_param,
    parse_uuid_param,
    request_ip,
)
from app.core.errors import BadRequest, NotFound
from app.core.security import hash_password, validate_password_strength
from app.models.activation import License
from app.models.enums import AuditAction, LicenseStatus, UserRole, UserStatus
from app.models.session import LoginSession
from app.models.user import User
from app.schemas.common import ok
from app.services.audit import write_audit
from app.services.totp_service import totp_status

__all__ = ["router"]

router = APIRouter(tags=["admin-users"])


def _uid(raw: str) -> uuid.UUID:
    """Parse a ``user_id`` path parameter.

    Args:
        raw: the submitted string.

    Returns:
        uuid.UUID: the parsed id.

    Raises:
        BadRequest: the string is not a UUID. This is why the wrapper exists
        rather than calling ``uuid.UUID(raw)`` at each site: a malformed id used
        to raise ValueError straight out of the handler, and the last-resort
        handler answered 500 -- so a mistyped id in a console URL registered as a
        server fault and told the operator nothing.
    """
    return parse_uuid_param(raw, what="user_id")


def _status(raw: str) -> UserStatus:
    """Parse the ``status`` query parameter.

    Args:
        raw: the submitted status string.

    Returns:
        UserStatus: the parsed member.

    Raises:
        BadRequest: the value is not a member; the message lists the valid ones.
    """
    return parse_enum_param(raw, UserStatus, what="status")


@router.get("/users")
async def list_users(
    session: DbSession,
    current: CurrentAdmin,
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
    access_state: str = Query(default="", description="按访问状态筛选：trial/expired/activated"),
    q: str = Query(default="", max_length=120, description="按邮箱片段搜索"),
) -> dict[str, Any]:
    """List registered users with their license and trial access state.

    v1.9：新增访问状态列（试用中·剩 N 天 / 已到期·数据保留至 X / 已激活）
    与状态筛选。状态由 access_service 派生，与读者侧 /me/access 同源。

    Args:
        session: request-scoped database session.
        current: authenticated admin principal.
        page: 1-based page number.
        size: rows per page.
        access_state: optional derived-state filter.
        q: optional case-insensitive fragment of the email address.

    Returns:
        dict[str, Any]: paginated user list.
    """
    from app.services.access_service import get_access

    base_where = [User.status != UserStatus.DELETED]
    now = datetime.now(UTC)
    if access_state == "trial":
        base_where.extend([User.trial_started_at.is_not(None), User.trial_end > now])
    elif access_state == "expired":
        base_where.extend([User.trial_started_at.is_not(None), User.trial_end <= now])
    elif access_state == "activated":
        base_where.append(
            User.id.in_(select(License.user_id).where(License.status == LicenseStatus.ACTIVE))
        )

    if q.strip():
        # autoescape：邮箱里的下划线很常见，不能被当成 LIKE 通配符。
        base_where.append(func.lower(User.email).contains(q.strip().lower(), autoescape=True))

    # Count total non-deleted users (with the optional state filter).
    count_stmt = select(func.count()).select_from(User).where(*base_where)
    count_result = await session.execute(count_stmt)
    total = count_result.scalar() or 0

    # Fetch page with license eagerly loaded.
    offset = (page - 1) * size
    data_stmt = (
        select(User)
        .options(selectinload(User.entitlement))
        .where(*base_where)
        .order_by(User.created_at.desc())
        .offset(offset)
        .limit(size)
    )
    result = await session.execute(data_stmt)
    users = result.scalars().all()

    items = []
    for u in users:
        lic = u.entitlement
        info = await get_access(session, u, now=now)
        items.append({
            "id": str(u.id),
            "email": u.email,
            "role": u.role.value if hasattr(u.role, "value") else str(u.role),
            "status": u.status.value if hasattr(u.status, "value") else str(u.status),
            "license_status": (
                lic.effective_status.value if lic else None
            ),
            "license_expire_at": (
                lic.expire_at.isoformat() if lic and lic.expire_at else None
            ),
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
            "login_count": u.login_count,
            "access_state": info.state,
            "trial_end": info.trial_end,
            "trial_days_left": info.days_left,
            "trial_extended_by": u.trial_extended_by,
            "data_expires_at": info.data_expires_at,
        })

    pages = max(1, -(-total // size)) if size > 0 else 1
    return ok({
        "items": items,
        "meta": {"page": page, "size": size, "total": total, "pages": pages},
        # 改角色弹窗据此决定让操作者填动态码还是登录密码，以及哪一行是自己。
        "confirm_with": "code" if totp_status(current.user).get("enabled") else "password",
        "me": str(current.user.id),
    })


class RoleChangeIn(ConfirmIn):
    """Role change request: the operator's credential plus the target role."""

    role: UserRole
    #: 提升时必填：读者用邮箱验证码登录、没有密码，而后台只认密码。
    new_password: str = Field(default="", max_length=256)


@router.patch("/users/{user_id}/role")
async def update_user_role(
    user_id: str,
    body: RoleChangeIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Promote a reader to admin, or take the role back.

    Args:
        user_id: UUID of the user.
        body: target role, the operator's own credential, and (on promotion)
            the initial console password.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin principal.

    Returns:
        dict[str, Any]: the user id and its new role.

    Raises:
        BadRequest: wrong confirmation, weak password, disabled account, no-op
            change, or an operator trying to demote themselves.
        NotFound: when the user does not exist.
    """
    uid = _uid(user_id)
    promoting = body.role == UserRole.ADMIN
    # 不能取消自己：这也保证了系统里始终至少有一个管理员。
    if uid == current.user.id:
        raise BadRequest("不能修改自己的管理员身份，请让另一位管理员操作")

    op = "promote_admin" if promoting else "demote_admin"
    await confirm_operator(
        session, request, current, body, op=op, target_type="user_role", target_id=str(uid)
    )

    # 行锁：两个管理员同时互相取消时，后一个必须看到前一个的结果。
    rows = (
        await session.execute(
            select(User)
            .where(User.id.in_([uid, current.user.id]))
            .order_by(User.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalars().all()
    by_id = {row.id: row for row in rows}
    actor, user = by_id.get(current.user.id), by_id.get(uid)
    if actor is None or actor.role != UserRole.ADMIN:
        raise BadRequest("你的管理员身份已被取消，无法继续操作")
    if user is None or user.status == UserStatus.DELETED:
        raise NotFound("用户不存在")
    if user.role == body.role:
        raise BadRequest("该账号已经是管理员" if promoting else "该账号不是管理员")

    if promoting:
        if user.status != UserStatus.ACTIVE:
            raise BadRequest("该账号已被禁用，请先启用再提升为管理员")
        weakness = validate_password_strength(body.new_password)
        if weakness is not None:
            raise BadRequest(f"初始密码不符合要求：{weakness}")
        user.password_hash = hash_password(body.new_password)
    else:
        # 清掉后台密码并让所有会话失效，取消立即生效。
        user.password_hash = None
        await session.execute(
            update(LoginSession)
            .where(LoginSession.user_id == uid, LoginSession.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
        )
    user.role = body.role
    await session.flush()

    # 复用 config_update 审计动作（新增动作需要改数据库约束），用 detail.op 区分。
    await write_audit(
        session,
        action=AuditAction.CONFIG_UPDATE,
        actor_user_id=current.user.id,
        target_type="user_role",
        target_id=str(uid),
        ip=request_ip(request),
        detail={"op": op, "new_role": body.role.value},
    )
    return ok({"id": user_id, "role": body.role.value})


@router.patch("/users/{user_id}/status")
async def update_user_status(
    user_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
    status: str = Query(...),
) -> dict[str, Any]:
    """Enable or disable a user account.

    Args:
        user_id: UUID of the user.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin principal.
        status: ``active``, ``disabled`` or ``deleted``.

    Returns:
        dict[str, Any]: updated user summary.

    Raises:
        BadRequest: the status is not a valid member.
        NotFound: when the user does not exist.
    """
    uid = _uid(user_id)
    new_status = _status(status)

    stmt = select(User).where(User.id == uid)
    result = await session.execute(stmt)
    user = result.scalar_one_or_none()
    if user is None:
        raise NotFound("用户不存在")

    old_status = user.status
    upd = update(User).where(User.id == uid).values(status=new_status)
    await session.execute(upd)
    await session.flush()

    # The verb depends on the DIRECTION of the change, and picking the wrong one
    # is worse than picking none: an operator filtering for "who re-enabled this
    # account" must not also get every disable. Both verbs exist in the enum for
    # exactly this reason (see migration 0009).
    if new_status == UserStatus.DISABLED:
        action = AuditAction.USER_DISABLE
    elif new_status == UserStatus.ACTIVE:
        action = AuditAction.USER_ENABLE
    else:
        # DELETED, which is distinct from disabling because this endpoint cannot
        # undo it.
        action = AuditAction.ACCOUNT_DELETE

    await write_audit(
        session,
        action=action,
        actor_user_id=current.user.id,
        target_type="user",
        target_id=str(uid),
        ip=request_ip(request),
        # The transition, not just the new value: "who turned this account back
        # on, and was it previously disabled or never active" is what an incident
        # review asks. No email here -- the target id joins to the users table,
        # and keeping identifiers out of the audit payload is the convention the
        # auth-side audits follow.
        detail={
            "old_status": old_status.value if hasattr(old_status, "value") else str(old_status),
            "new_status": new_status.value,
        },
    )

    return ok({"id": user_id, "status": new_status.value})


@router.post("/users/{user_id}/extend-license")
async def extend_license(
    user_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
    days: int = Query(default=30, ge=1, le=3650),
) -> dict[str, Any]:
    """Extend a user's license validity by N days.

    If the license has already expired, the extension starts from now
    rather than from the old expiry date, so the user gets a full N days
    of access regardless.

    Args:
        user_id: UUID of the user.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin principal.
        days: number of days to extend.

    Returns:
        dict[str, Any]: updated license info.

    Raises:
        BadRequest: the id is not a UUID.
        NotFound: when the user or their license does not exist.
    """
    uid = _uid(user_id)
    stmt = (
        select(License)
        .where(License.user_id == uid)
    )
    result = await session.execute(stmt)
    lic = result.scalar_one_or_none()
    if lic is None:
        raise NotFound("该用户没有许可证")

    now = datetime.now(UTC)
    old_expire = lic.expire_at
    base = old_expire if old_expire and old_expire > now else now
    new_expire = base + timedelta(days=days)

    upd = (
        update(License)
        .where(License.user_id == uid)
        .values(
            expire_at=new_expire,
            status=LicenseStatus.ACTIVE,
            extended_by=current.user.id,
        )
    )
    await session.execute(upd)
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.LICENSE_EXTEND,
        actor_user_id=current.user.id,
        target_type="license",
        target_id=str(uid),
        ip=request_ip(request),
        # This endpoint grants paid-content access for free, so the audit row is
        # the only thing distinguishing a legitimate support action from an
        # operator handing out access. BOTH dates are recorded: the pair makes
        # "restarted from now because it had lapsed" distinguishable from "added
        # on top of a live licence" without reconstructing the timeline later.
        detail={
            "days": days,
            "old_expire_at": old_expire.isoformat() if old_expire else None,
            "new_expire_at": new_expire.isoformat(),
        },
    )

    return ok({
        "user_id": user_id,
        "new_expire_at": new_expire.isoformat(),
        "extended_days": days,
    })


@router.post("/users/{user_id}/force-logout")
async def force_logout(
    user_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Revoke all active sessions for a user.

    Sets ``revoked_at`` on every non-revoked session, forcing the user to
    re-authenticate on their next request.

    Args:
        user_id: UUID of the user.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin principal.

    Returns:
        dict[str, Any]: number of sessions revoked.

    Raises:
        BadRequest: the id is not a UUID.
        NotFound: when the user does not exist.
    """
    uid = _uid(user_id)
    # Verify user exists.
    user_stmt = select(User).where(User.id == uid)
    user_result = await session.execute(user_stmt)
    user = user_result.scalar_one_or_none()
    if user is None:
        raise NotFound("用户不存在")

    now = datetime.now(UTC)
    upd = (
        update(LoginSession)
        .where(
            LoginSession.user_id == uid,
            LoginSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    result = await session.execute(upd)
    # `execute()` is typed against the `Result` base, which has no `rowcount`;
    # an UPDATE returns a `CursorResult`, which does. The isinstance narrows to
    # the type that actually carries the count instead of silencing the checker
    # over a union the runtime never produces here.
    revoked = result.rowcount if isinstance(result, CursorResult) else 0
    await session.flush()

    # SESSION_KICKED rather than LOGOUT, deliberately: LOGOUT means the account
    # holder ended their own session, and conflating the two would make it
    # impossible to answer "did this operator force anyone out" from the audit
    # trail. This endpoint is also the one an operator reaches for when a session
    # is suspected stolen, so the row doubles as the record of that decision.
    await write_audit(
        session,
        action=AuditAction.SESSION_KICKED,
        actor_user_id=current.user.id,
        target_type="user",
        target_id=str(uid),
        ip=request_ip(request),
        # How many sessions died. Zero is worth recording too: it means an
        # operator acted on a suspicion that turned out to have nothing behind
        # it, which is information, not noise.
        detail={"sessions_revoked": revoked, "reason": "admin_force_logout"},
    )

    return ok({"user_id": user_id, "sessions_revoked": revoked})


@router.post("/users/{user_id}/extend-trial")
async def extend_trial(
    user_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
    days: int = Query(default=7, ge=1, le=365),
) -> dict[str, Any]:
    """Extend one user's trial by N days (v1.9 D5, 送博主/内测).

    只顺延 trial_end 并累计 trial_extended_by；**绝不改写 trial_started_at**
    （试用起点一经写入任何路径不得改写）。到期账号延长后重新进入试用态，
    倒计时药丸与 /me/access 即时反映新到期时间（边界6）。

    Args:
        user_id: UUID of the user.
        request: the incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin principal.
        days: extension days (1..365).

    Returns:
        dict[str, Any]: new trial_end and cumulative extension.

    Raises:
        NotFound: user missing or never had a trial.
    """
    uid = _uid(user_id)
    user = await session.get(User, uid)
    if user is None:
        raise NotFound("用户不存在")
    if user.trial_started_at is None or user.trial_end is None:
        raise NotFound("该账号没有试用记录，无法延长")

    now = datetime.now(UTC)
    # 已到期从当前时刻起算顺延，未到期在原终点上叠加（与 extend-license 同口径）。
    base = user.trial_end if user.trial_end > now else now
    new_end = base + timedelta(days=days)
    old_end = user.trial_end
    user.trial_end = new_end
    user.trial_extended_by = (user.trial_extended_by or 0) + days
    # 延长后数据保留窗口重新打开：清理标记复位（若尚未物理清理）。
    user.trial_data_purged_at = None
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.TRIAL_EXTEND,
        actor_user_id=current.user.id,
        target_type="user",
        target_id=str(uid),
        ip=request_ip(request),
        detail={
            "days": days,
            "old_trial_end": old_end.isoformat(),
            "new_trial_end": new_end.isoformat(),
            "cumulative_extended_by": user.trial_extended_by,
        },
    )
    return ok({
        "user_id": user_id,
        "new_trial_end": new_end.isoformat(),
        "extended_days": days,
        "trial_extended_by": user.trial_extended_by,
    })


@router.get("/trial/funnel")
async def trial_funnel(
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Conversion funnel card (v1.9 需求七.4).

    总注册 / 试用中 / 已到期未激活 / 已激活 / 近 7 与 30 天试用→激活转化率。
    转化口径：窗口内开始试用且当前已激活的账号数 / 窗口内开始试用的账号数。

    Args:
        session: request-scoped database session.
        current: authenticated admin principal.

    Returns:
        dict[str, Any]: funnel counters and conversion rates.
    """
    from app.models.user_activation import UserActivation

    now = datetime.now(UTC)
    non_deleted = User.status != UserStatus.DELETED
    total = int(
        await session.scalar(select(func.count()).select_from(User).where(non_deleted)) or 0
    )
    trial_started = User.trial_started_at.is_not(None)
    in_trial = int(
        await session.scalar(
            select(func.count())
            .select_from(User)
            .where(non_deleted, trial_started, User.trial_end > now)
        )
        or 0
    )
    expired_unactivated = int(
        await session.scalar(
            select(func.count())
            .select_from(User)
            .where(
                non_deleted,
                trial_started,
                User.trial_end <= now,
                User.id.not_in(select(License.user_id)),
            )
        )
        or 0
    )
    activated = int(
        await session.scalar(
            select(func.count()).select_from(License).where(License.status == LicenseStatus.ACTIVE)
        )
        or 0
    )

    async def _window(days: int) -> dict[str, Any]:
        since = now - timedelta(days=days)
        started = int(
            await session.scalar(
                select(func.count())
                .select_from(User)
                .where(non_deleted, trial_started, User.trial_started_at >= since)
            )
            or 0
        )
        converted = int(
            await session.scalar(
                select(func.count())
                .select_from(User)
                .where(
                    non_deleted,
                    trial_started,
                    User.trial_started_at >= since,
                    User.id.in_(select(UserActivation.user_id)),
                )
            )
            or 0
        )
        rate = round(converted / started, 4) if started else 0.0
        return {"started": started, "converted": converted, "rate": rate}

    return ok({
        "total_registered": total,
        "in_trial": in_trial,
        "expired_unactivated": expired_unactivated,
        "activated": activated,
        "last_7_days": await _window(7),
        "last_30_days": await _window(30),
    })


@router.get("/users/activity")
async def users_activity(
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """用户活度统计（V2.2.0 需求⑫）——按真实学习行为计，不按登录计.

    口径（全部为滚动时间窗，UTC）：

    * **行为事件** = 三张只追加台账的并集：``solve_events``（大题陪写的
      提交/跳过/提示/揭晓/思路/开始/完成，经 attempt 归属到用户）、
      ``learning_entries``（答错/薄弱概念/费曼结论等学习记录）、
      ``ai_user_messages``（问答/费曼/命题的用户输入）。登录、浏览不计。
    * **DAU / WAU / MAU** = 近 1 / 7 / 30 天内至少产生 1 条行为事件的
      去重用户数（仅计未删除账号；已软删的学习记录不计）。
    * **粘性** = DAU / MAU（MAU 为 0 时记 0，不除零）。
    * **近 7 天人均行为** = 近 7 天行为事件总数 / WAU（WAU 为 0 时记 0）。

    与「试用转化漏斗」的区别：漏斗量的是**权限状态**（注册→试用→激活），
    一个激活后从不学习的账号在漏斗里是「成功」，在活度里是零——本端点
    补的就是这个盲区。

    Args:
        session: request-scoped database session.
        current: authenticated admin principal.

    Returns:
        dict[str, Any]: activity counters, stickiness and per-capita actions.
    """
    from sqlalchemy import union_all

    from app.models.ai_message import AiUserMessage
    from app.models.learning import LearningEntry
    from app.models.solve import SolveAttempt, SolveEvent

    now = datetime.now(UTC)
    non_deleted = User.status != UserStatus.DELETED

    # 三路行为事件归一成 (user_id, created_at)；solve_events 经 attempt 挂用户。
    streams = [
        select(SolveAttempt.user_id.label("user_id"), SolveEvent.created_at.label("at")).join(
            SolveAttempt, SolveEvent.attempt_id == SolveAttempt.id
        ),
        select(LearningEntry.user_id.label("user_id"), LearningEntry.created_at.label("at")).where(
            LearningEntry.deleted_at.is_(None)
        ),
        select(
            AiUserMessage.user_id.label("user_id"), AiUserMessage.created_at.label("at")
        ),
    ]
    events = union_all(*streams).subquery()

    async def _active_users(days: int) -> int:
        since = now - timedelta(days=days)
        stmt = (
            select(func.count(func.distinct(events.c.user_id)))
            .select_from(events.join(User, User.id == events.c.user_id))
            .where(non_deleted, events.c.at >= since)
        )
        return int(await session.scalar(stmt) or 0)

    dau = await _active_users(1)
    wau = await _active_users(7)
    mau = await _active_users(30)

    since_7 = now - timedelta(days=7)
    actions_7d = int(
        await session.scalar(
            select(func.count())
            .select_from(events.join(User, User.id == events.c.user_id))
            .where(non_deleted, events.c.at >= since_7)
        )
        or 0
    )
    stickiness = round(dau / mau, 4) if mau else 0.0
    actions_per_wau = round(actions_7d / wau, 2) if wau else 0.0

    return ok({
        "dau": dau,
        "wau": wau,
        "mau": mau,
        "stickiness": stickiness,
        "actions_7d": actions_7d,
        "actions_per_active_user_7d": actions_per_wau,
        "basis": "solve_events + learning_entries + ai_user_messages（学习行为，不含登录/浏览）",
    })
