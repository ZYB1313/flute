"""Admin activation-code operations (B2 / I17 groundwork).

Separate from :mod:`app.api.v1.admin.payments` even though codes and payments are
related, for two reasons:

* ``payments`` is the hupijiao sales channel -- its pool endpoints exist to keep a
  *sellable* stock. Codes an operator hands out directly (offline batches,
  semester batches) are not that, and mixing them puts a channel-specific batch
  prefix on codes that have no channel.
* I17 gives activation codes their own console page. One page, one route module,
  so the page's endpoints are findable.

Only revocation lives here at this stage. The batch listing and the "generate
batch" form are I17 console work; code GENERATION already exists as
``POST /admin/payments/pool/generate``, which returns the plaintexts exactly once
(B2) and stores only digests -- duplicating it here would create two generators
that can drift.

Nothing in this module ever returns a plaintext code or a ``code_hash``. The
prefix is returned because I17's list needs it to match a buyer's screenshot, and
8 characters of a 32**16 keyspace cannot be used to redeem anything.
"""

from __future__ import annotations

import logging
import uuid as _uuid
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Integer, cast, func, select

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession, parse_uuid_param, request_ip
from app.core.errors import BadRequest, ErrorCode
from app.models.activation import ActivationCode
from app.models.enums import CodeKind
from app.models.space import Space
from app.schemas.common import ok
from app.services.code_pool_service import (
    admin_bind_code,
    generate_pool,
    revoke_activation_code,
)

__all__ = ["router"]

logger = logging.getLogger("kbsite.api.admin.activation_codes")

router = APIRouter(prefix="/activation-codes", tags=["admin-activation-codes"])


def _code_out(row: ActivationCode) -> dict[str, Any]:
    """Project a code row for the console, omitting every secret.

    Args:
        row: the activation code.

    Returns:
        dict[str, Any]: the fields I17's batch list needs -- identity, batch,
        scope, seat usage and revocation state. Never the plaintext (unrecoverable
        by design) and never the digest (a leak would let an attacker confirm a
        guess offline).
    """
    return {
        "id": str(row.id),
        "code_prefix": row.code_prefix,
        "batch": row.batch,
        "kind": row.kind.value,
        "status": row.status.value,
        "space_id": str(row.space_id) if row.space_id is not None else None,
        "seats": row.seats,
        "seats_used": row.seats_used,
        "valid_from": row.valid_from.isoformat() if row.valid_from else None,
        "expire_at": row.expire_at.isoformat() if row.expire_at else None,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


class BatchCreateIn(BaseModel):
    """Generate a batch of codes (I17).

    Every B2 knob is exposed: how many, bound to one book or the whole site,
    validity window and per-code redemption count.

    Attributes:
        count: how many codes.
        label: operator's batch name; becomes the batch key.
        kind: entitlement tier.
        seats: distinct accounts allowed per code (B2 限次).
        space_id: one book, or None for whole-site.
        expire_days: redemption window in days; 0 = never expires.
        valid_from_days: days until the codes become redeemable.
    """

    model_config = ConfigDict(extra="forbid")

    count: int = Field(ge=1, le=1000)
    label: str = Field(min_length=1, max_length=120)
    kind: CodeKind = CodeKind.FULL
    seats: int = Field(default=1, ge=1, le=1000)
    space_id: _uuid.UUID | None = None
    expire_days: int = Field(default=365, ge=0, le=3650)
    valid_from_days: int = Field(default=0, ge=0, le=3650)


@router.post("/batches", summary="生成批次（明文只返回这一次）")
async def create_batch(
    body: BatchCreateIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Mint a batch and return the plaintexts EXACTLY ONCE (B2 / I17).

    The response is the only place these codes will ever appear: the database
    stores digests only, so there is no "show me that batch again" endpoint and
    no way to add one later. The console must therefore offer copy-all and
    download-txt on this very response.

    Args:
        body: batch definition.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``{"batch", "count", "codes": [...]}`` — plaintexts, once.

    Raises:
        BadRequest: an unknown space_id, or an out-of-range parameter.
    """
    if body.space_id is not None:
        if await session.scalar(select(Space.id).where(Space.id == body.space_id)) is None:
            raise BadRequest("指定的书籍不存在", code=ErrorCode.BAD_REQUEST)

    codes = await generate_pool(
        session,
        count=body.count,
        kind=body.kind,
        expire_days=body.expire_days,
        label=body.label,
        created_by=current.user.id,
        seats=body.seats,
        space_id=body.space_id,
        valid_from_days=body.valid_from_days,
        batch_prefix="console",
    )
    await session.commit()
    logger.info(
        "admin=%s generated batch label=%s count=%s seats=%s",
        current.user.email,
        body.label,
        len(codes),
        body.seats,
    )
    return ok({"batch": f"console:{body.label}", "count": len(codes), "codes": codes})


@router.get("/batches", summary="批次列表（已用数/总数/状态）")
async def list_batches(
    session: DbSession,
    current: CurrentAdmin,
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    """Aggregate codes by batch for I17's list.

    Grouped in SQL rather than by walking rows in Python: a semester batch can
    hold a thousand codes, and the console only needs one line per batch.

    ``used`` counts codes with at least one redemption, not seats consumed --
    the column header is "已用数/总数" meaning how many codes are spent, and a
    3-seat code redeemed once is still in circulation.

    Args:
        session: request-scoped database session.
        current: authenticated admin.
        limit: maximum number of batches.

    Returns:
        dict[str, Any]: ``{"items": [{batch, total, used, revoked, ...}]}``.
    """
    rows = (
        await session.execute(
            select(
                ActivationCode.batch,
                func.count().label("total"),
                func.sum(cast(ActivationCode.seats_used > 0, Integer)).label("used"),
                func.sum(cast(ActivationCode.revoked_at.is_not(None), Integer)).label("revoked"),
                func.min(ActivationCode.created_at).label("created_at"),
                func.max(ActivationCode.expire_at).label("expire_at"),
                func.max(ActivationCode.seats).label("seats"),
            )
            .group_by(ActivationCode.batch)
            .order_by(func.min(ActivationCode.created_at).desc())
            .limit(limit)
        )
    ).all()

    return ok(
        {
            "items": [
                {
                    "batch": batch,
                    "total": int(total),
                    "used": int(used or 0),
                    "revoked": int(revoked or 0),
                    "seats": int(seats or 1),
                    "created_at": created.isoformat() if created else None,
                    "expire_at": expire.isoformat() if expire else None,
                }
                for batch, total, used, revoked, created, expire, seats in rows
            ]
        }
    )


@router.get("", summary="激活码明细（不含明文与哈希）")
async def list_codes(
    session: DbSession,
    current: CurrentAdmin,
    batch: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    """List individual codes, optionally within one batch.

    Args:
        session: request-scoped database session.
        current: authenticated admin.
        batch: optional batch filter.
        limit: row cap.

    Returns:
        dict[str, Any]: ``{"items": [...]}`` with prefixes only.
    """
    stmt = select(ActivationCode).order_by(ActivationCode.created_at.desc()).limit(limit)
    if batch:
        stmt = stmt.where(ActivationCode.batch == batch)
    rows = (await session.execute(stmt)).scalars().all()
    return ok({"items": [_code_out(row) for row in rows]})


@router.post("/{code_id}/revoke", summary="吊销激活码")
async def revoke_code(
    code_id: str, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Withdraw a code so it can no longer be redeemed or sold (B2).

    Idempotent: revoking an already-revoked code answers 200 with the original
    ``revoked_at``, because an operator double-clicking the button is not an error
    and must not look like one.

    Deliberately does not revoke licences already granted. B2's revocation is
    about the instrument; removing a reader's access is a separate deliberate act
    on the account. See :func:`app.services.code_pool_service.revoke_activation_code`.

    Args:
        code_id: the code to revoke.
        request: the incoming request, used only for the audit IP.
        session: request-scoped database session.
        current: the admin principal, recorded as the actor.

    Returns:
        dict[str, Any]: ``ok`` envelope with the revoked code's projection.

    Raises:
        BadRequest: ``code_id`` is not a UUID. Parsed explicitly rather than left
            to the path converter so a malformed id is a 400 with a readable
            message, not a 500 (K4).
        NotFound: no such code exists.
    """
    parsed = parse_uuid_param(code_id, what="激活码 id")
    row = await revoke_activation_code(
        session,
        code_id=parsed,
        admin_id=current.user.id,
        request_ip=request_ip(request),
    )
    logger.info("admin=%s revoked activation code %s", current.user.email, row.code_prefix)
    return ok(_code_out(row))


class AdminBindIn(BaseModel):
    """Input for an operator binding a code to an account.

    Attributes:
        email: 接收权限的邮箱。账号不存在时自动创建（无密码，走验证码登录）。
    """

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)


@router.post("/{code_id}/bind", summary="手动绑定激活码到账号")
async def bind_code_to_account(
    code_id: str,
    payload: AdminBindIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Grant one code to a named email by operator action.

    这是**人为发放付费权限**，所以三道闸在服务层：已吊销的码拒绝、已绑给
    别人的码拒绝改绑、操作写审计记操作者。对同一邮箱重复提交是幂等的。

    Args:
        code_id: 要发放的码。
        payload: 接收方邮箱。
        request: 用于审计 IP。
        session: 请求级数据库会话。
        current: 操作管理员，写入审计。

    Returns:
        dict[str, Any]: ``ok`` 信封，含该码的最新投影（不含明文与摘要）。

    Raises:
        BadRequest: id 不是 UUID、邮箱格式不对、码已吊销或已绑给他人。
        NotFound: 没有这张码。
    """
    parsed = parse_uuid_param(code_id, what="激活码 id")
    addr = payload.email.strip().lower()
    if "@" not in addr or addr.startswith("@") or addr.endswith("@"):
        raise BadRequest("邮箱格式不正确", code=ErrorCode.BAD_REQUEST)

    await admin_bind_code(
        session,
        code_id=parsed,
        email=addr,
        admin_id=current.user.id,
        request_ip=request_ip(request),
    )
    row = (
        await session.execute(select(ActivationCode).where(ActivationCode.id == parsed))
    ).scalar_one()
    logger.info("admin=%s manually bound code %s", current.user.email, row.code_prefix)
    return ok(_code_out(row))


class RestockConfigIn(BaseModel):
    """Auto-restock switch and water levels.

    Attributes:
        enabled: 是否允许看门狗自动补货。站长的急停开关。
        threshold: 可用库存低于此值触发补货。
        target: 补货后的目标可用数量。
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    threshold: int = Field(default=100, ge=1, le=100000)
    target: int = Field(default=200, ge=1, le=100000)


@router.get("/restock-config", summary="查看自动补货设置")
async def get_restock_config(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Read the auto-restock settings for the console form.

    Args:
        session: 请求级数据库会话。
        current: 操作管理员。

    Returns:
        dict[str, Any]: ``ok`` 信封，含 enabled / threshold / target。
    """
    from app.services.config_service import get_config

    return ok(
        {
            "enabled": await get_config(session, "code_auto_restock_enabled", default=True),
            "threshold": await get_config(session, "code_restock_threshold", default=100),
            "target": await get_config(session, "code_restock_target", default=200),
        }
    )


@router.put("/restock-config", summary="修改自动补货设置")
async def put_restock_config(
    payload: RestockConfigIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Update the auto-restock switch and water levels.

    target 必须 >= threshold，否则补完仍低于阈值，看门狗每轮都会再补一点，
    变成持续抖动。这里直接拒绝而不是悄悄修正 —— 站长需要知道自己填错了。

    Args:
        payload: 新的开关与水位。
        request: 用于审计 IP。
        session: 请求级数据库会话。
        current: 操作管理员。

    Returns:
        dict[str, Any]: ``ok`` 信封，回显生效后的设置。

    Raises:
        BadRequest: target 小于 threshold。
    """
    from app.services.config_service import set_config

    if payload.target < payload.threshold:
        raise BadRequest(
            "补货目标不能低于触发阈值",
            code=ErrorCode.BAD_REQUEST,
            detail={"threshold": payload.threshold, "target": payload.target},
        )

    await set_config(
        session,
        "code_auto_restock_enabled",
        payload.enabled,
        actor_id=current.user.id,
    )
    await set_config(session, "code_restock_threshold", payload.threshold, actor_id=current.user.id)
    await set_config(session, "code_restock_target", payload.target, actor_id=current.user.id)
    return ok(payload.model_dump())
