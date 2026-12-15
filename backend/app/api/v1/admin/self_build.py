"""Self-build console: MinerU tokens, job monitoring, quotas, cost (v1.3).

What the operator asked to see, and what actually exists
-------------------------------------------------------
The request was "API 余额、拥堵程度". MinerU is **free while in beta** — there is no
monetary balance to show. Inventing one would be a lie the operator plans around.
So this console shows the numbers that really govern the pipeline:

* per token: today's submitted pages against the account's daily priority budget,
  success/failure counts, cooldown, last error, and **expiry** (MinerU tokens
  expire; an expired one fails every upload, so it is warned about in advance);
* per account group: shared headroom, because tokens of one account share one
  budget (the operator confirmed all three belong to a single account);
* Qwen side: token consumption and an **estimated** cost, labelled as an estimate
  because DashScope exposes no balance query on this endpoint.

Leak discipline
---------------
Same structural rule as the channels console: every row goes through an explicit
allow-list projection, so a new column cannot leak by accident. Token plaintext
and ciphertext never appear in any response; the operator sees "已配置/未配置"
plus a masked tail, and rotates by submitting a new value.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update

from app.api.deps import CurrentAdmin
from app.core.config import get_settings
from app.core.deps import DbSession, request_ip
from app.core.errors import BadRequest, ErrorCode, NotFound
from app.core.security import derive_fernet_key, encrypt_secret
from app.models.enums import AuditAction
from app.models.self_build import MinerUToken, ParseJob, ParseQuota
from app.models.user import User
from app.schemas.common import ok
from app.services import self_build_service, signed_url_service
from app.services.audit import write_audit
from app.services.config_service import get_config
from app.services.parse_quota_service import quota_view

__all__ = ["router"]

router = APIRouter(prefix="/self-build", tags=["admin-self-build"])

#: Published DashScope pricing for qwen3.8-flash after the 2026-08-27 cut
#: (CNY per million tokens). Used only for an ESTIMATE, never for billing.
_PRICE_IN_PER_M = 0.8
_PRICE_OUT_PER_M = 2.7


def _mask(tail: str) -> str:
    """Show only that a token is configured, never its material."""
    return "已配置" if tail else "未配置"


def _duration_seconds(job: ParseJob) -> int | None:
    """Elapsed seconds for the admin job table (v1.2.5).

    Running jobs are measured against now; terminal jobs without finished_at
    (legacy rows from before timing existed) fall back to updated_at. Jobs that
    never started return None — the UI shows a dash, not a fabricated number.
    """
    if job.started_at is None:
        return None
    end = job.finished_at
    if end is None:
        end = datetime.now(UTC) if job.status == "running" else job.updated_at
    if end is None:
        return None
    return max(0, int((end - job.started_at).total_seconds()))


def _token_out(row: MinerUToken, *, plaintext_len: int) -> dict[str, Any]:
    """Explicit allow-list projection of a token row."""
    now = datetime.now(UTC)
    expires_soon = False
    expired = False
    if row.expires_at is not None:
        expired = row.expires_at <= now
        expires_soon = not expired and (row.expires_at - now).days <= 7
    total = row.success_count + row.fail_count
    return {
        "id": str(row.id),
        "name": row.name,
        "configured": _mask(row.token_encrypted),
        "account_group": row.account_group,
        "daily_priority_pages": row.daily_priority_pages,
        "day_pages": row.day_pages,
        "day_key": row.day_key.isoformat() if row.day_key else None,
        "headroom": max(0, row.daily_priority_pages - row.day_pages),
        "enabled": row.enabled,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "expired": expired,
        "expires_soon": expires_soon,
        "success_count": row.success_count,
        "fail_count": row.fail_count,
        "fail_rate": round(row.fail_count / total * 100, 1) if total else 0.0,
        "cooldown_until": row.cooldown_until.isoformat() if row.cooldown_until else None,
        "cooling": bool(row.cooldown_until and row.cooldown_until > now),
        "last_error": row.last_error,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        # Length alone would hint at the material; expose only configured/not.
        "configured_flag": plaintext_len > 0,
    }


@router.get("/tokens", summary="MinerU 令牌与拥堵")
async def list_tokens(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """List tokens plus per-account-group congestion.

    Args:
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``tokens`` and ``groups``.
    """
    rows = (
        (await session.execute(select(MinerUToken).order_by(MinerUToken.name)))
        .scalars()
        .all()
    )
    groups: dict[str, dict[str, Any]] = {}
    for row in rows:
        bucket = groups.setdefault(
            row.account_group,
            {
                "group": row.account_group,
                "budget": row.daily_priority_pages,
                "used": 0,
                "tokens": 0,
            },
        )
        bucket["budget"] = max(bucket["budget"], row.daily_priority_pages)
        bucket["used"] += row.day_pages
        bucket["tokens"] += 1
    for bucket in groups.values():
        bucket["headroom"] = max(0, bucket["budget"] - bucket["used"])
        bucket["congested"] = bucket["headroom"] <= 0
    return ok(
        {
            "tokens": [_token_out(r, plaintext_len=len(r.token_encrypted)) for r in rows],
            "groups": sorted(groups.values(), key=lambda g: g["group"]),
        }
    )


@router.post("/probe-tokens", summary="实时检测 MinerU 令牌健康")
async def probe_tokens(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Probe every enabled MinerU token live (v2.0.6 需求⑩).

    探测不创建任务、不耗配额；证明恢复健康的令牌立即解除冷却。结果只含
    固定分类文案与延迟，绝不回显令牌明文/密文。

    Args:
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``items``（token_id/name＋探测形状）。
    """
    from app.services.channel_probe import probe_mineru_tokens

    result = await probe_mineru_tokens(session)
    await session.commit()
    return ok(result)


@router.get("/token-probes", summary="MinerU 令牌健康缓存")
async def token_probes(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Cached MinerU token probe results (no upstream calls).

    Args:
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with ``items``；未检测过的令牌缺席。
    """
    from app.services.channel_probe import read_mineru_token_probes

    return ok({"items": await read_mineru_token_probes(session)})


class TokenIn(BaseModel):
    """Create or update a MinerU token."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    token: str = Field(default="", max_length=400)
    account_group: str = Field(default="default", max_length=60)
    daily_priority_pages: int = Field(default=2000, ge=1, le=100000)
    expires_at: str | None = None
    enabled: bool = True


@router.post("/tokens", summary="新增 MinerU 令牌")
async def create_token(
    body: TokenIn, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Add a token. The plaintext is encrypted immediately and never stored raw.

    Args:
        body: the token definition.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with the created row.

    Raises:
        BadRequest: duplicate name, or no token material supplied.
    """
    if not body.token.strip():
        raise BadRequest("请填写令牌内容", code=ErrorCode.BAD_REQUEST)
    clash = await session.scalar(select(MinerUToken.id).where(MinerUToken.name == body.name))
    if clash is not None:
        raise BadRequest("已存在同名令牌", code=ErrorCode.BAD_REQUEST)
    settings = get_settings()
    row = MinerUToken(
        name=body.name.strip(),
        token_encrypted=encrypt_secret(
            body.token.strip(), derive_fernet_key(settings.secret_key)
        ),
        account_group=body.account_group.strip() or "default",
        daily_priority_pages=body.daily_priority_pages,
        expires_at=_parse_dt(body.expires_at),
        enabled=body.enabled,
        last_error="",
    )
    session.add(row)
    await session.flush()
    await write_audit(
        session,
        action=AuditAction.CHANNEL_CREATE,
        actor_user_id=current.user_id,
        target_type="mineru_token",
        target_id=row.name,
        ip=request_ip(request),
    )
    await session.commit()
    return ok(_token_out(row, plaintext_len=len(row.token_encrypted)))


class TokenPatch(BaseModel):
    """Rotate a token's material or change its scheduling parameters."""

    model_config = ConfigDict(extra="forbid")

    token: str | None = Field(default=None, max_length=400)
    account_group: str | None = Field(default=None, max_length=60)
    daily_priority_pages: int | None = Field(default=None, ge=1, le=100000)
    expires_at: str | None = None
    enabled: bool | None = None


@router.patch("/tokens/{token_id}", summary="修改令牌")
async def update_token(
    token_id: uuid.UUID,
    body: TokenPatch,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Rotate the key, move the account group, or toggle the token.

    Args:
        token_id: the row to change.
        body: fields to update; omitted fields stay as they are.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with the updated row.
    """
    row = await session.get(MinerUToken, token_id)
    if row is None:
        raise NotFound("令牌不存在", code=ErrorCode.NOT_FOUND)
    rotated = False
    if body.token is not None and body.token.strip():
        settings = get_settings()
        row.token_encrypted = encrypt_secret(
            body.token.strip(), derive_fernet_key(settings.secret_key)
        )
        # A fresh key clears the old failure history: the previous failures
        # belonged to the old credential, not this one.
        row.fail_count = 0
        row.cooldown_until = None
        row.last_error = ""
        rotated = True
    if body.account_group is not None:
        row.account_group = body.account_group.strip() or "default"
    if body.daily_priority_pages is not None:
        row.daily_priority_pages = body.daily_priority_pages
    if body.expires_at is not None:
        row.expires_at = _parse_dt(body.expires_at)
    if body.enabled is not None:
        row.enabled = body.enabled
    await write_audit(
        session,
        action=AuditAction.CHANNEL_KEY_ROTATE if rotated else AuditAction.CHANNEL_TOGGLE,
        actor_user_id=current.user_id,
        target_type="mineru_token",
        target_id=row.name,
        ip=request_ip(request),
    )
    await session.commit()
    return ok(_token_out(row, plaintext_len=len(row.token_encrypted)))


@router.delete("/tokens/{token_id}", summary="删除令牌")
async def delete_token(
    token_id: uuid.UUID, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Remove a token row.

    Args:
        token_id: the row to delete.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with the removed id.
    """
    row = await session.get(MinerUToken, token_id)
    if row is None:
        raise NotFound("令牌不存在", code=ErrorCode.NOT_FOUND)
    name = row.name
    await session.delete(row)
    await write_audit(
        session,
        action=AuditAction.CHANNEL_TOGGLE,
        actor_user_id=current.user_id,
        target_type="mineru_token",
        target_id=name,
        ip=request_ip(request),
        detail={"deleted": True},
    )
    await session.commit()
    return ok({"id": str(token_id)})


@router.get("/jobs", summary="解析任务监控")
async def list_jobs(
    session: DbSession,
    current: CurrentAdmin,
    status: Literal["all", "pending", "running", "success", "failed", "cancelled"] = "all",
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """List parse jobs across all users, newest first.

    Args:
        session: request-scoped database session.
        current: authenticated admin.
        status: filter by status.
        limit: page size.

    Returns:
        dict[str, Any]: ``ok`` envelope with jobs and aggregate counters.
    """
    stmt = select(ParseJob).order_by(ParseJob.created_at.desc()).limit(limit)
    if status != "all":
        stmt = stmt.where(ParseJob.status == status)
    rows = (await session.execute(stmt)).scalars().all()
    emails = await _emails(session, [j.user_id for j in rows])
    counters = dict(
        (
            await session.execute(
                select(ParseJob.status, func.count()).group_by(ParseJob.status)
            )
        ).all()
    )
    totals = (
        await session.execute(
            select(
                func.coalesce(func.sum(ParseJob.charged_pages), 0),
                func.coalesce(func.sum(ParseJob.tokens_used), 0),
            )
        )
    ).one()
    pages, tokens = int(totals[0]), int(totals[1])
    return ok(
        {
            "jobs": [
                {
                    "id": str(j.id),
                    "user_email": emails.get(j.user_id, ""),
                    "title": j.title,
                    "filename": j.filename,
                    # 1.2.1 任务A：管理员可见上传文件清单（名称/页数/序号），
                    # 下载走独立签名端点，storage_key 不出现在列表里。
                    "files": [
                        {
                            "index": fe.get("index"),
                            "filename": fe.get("filename"),
                            "pages": fe.get("pages"),
                            "done": bool(fe.get("done")),
                        }
                        for fe in (j.files_json or [])
                    ],
                    "page_count": j.page_count,
                    "part_count": j.part_count,
                    "stage": j.stage,
                    "progress": j.progress,
                    # v2.0.1: fine-grained progress for the operator console —
                    # stage label, page/batch counts, current batch, retries,
                    # last error, model and the last-progress heartbeat.
                    "progress_detail": (j.report_json or {}).get("progress_detail") or {},
                    "status": j.status,
                    "error_code": j.error_code,
                    "error_detail": j.error_detail,
                    "retry_count": j.retry_count,
                    "charged_pages": j.charged_pages,
                    "tokens_used": j.tokens_used,
                    "created_at": j.created_at.isoformat() if j.created_at else None,
                    "started_at": j.started_at.isoformat() if j.started_at else None,
                    "finished_at": j.finished_at.isoformat() if j.finished_at else None,
                    "duration_seconds": _duration_seconds(j),
                }
                for j in rows
            ],
            "counters": counters,
            "total_pages": pages,
            "total_tokens": tokens,
            # Labelled an estimate: DashScope exposes no balance query here, and
            # the input/output split is not stored per job.
            "estimated_cost_cny": round(tokens / 1_000_000 * _PRICE_OUT_PER_M, 2),
            "cost_is_estimate": True,
            "price_note": (
                f"按 qwen3.8-flash 公开单价估算（输入 {_PRICE_IN_PER_M} 元/百万 tokens、"
                f"输出 {_PRICE_OUT_PER_M} 元/百万 tokens）；实际账单以阿里云控制台为准。"
            ),
        }
    )


@router.post("/jobs/{job_id}/cancel", summary="取消解析任务")
async def cancel_job(
    job_id: uuid.UUID, request: Request, session: DbSession, current: CurrentAdmin
) -> dict[str, Any]:
    """Cancel a pending/running job on the operator's behalf (v1.2.5).

    Mirrors the reader-side cancel semantics: terminal jobs are returned
    unchanged (idempotent), pages already parsed are not refunded, and the
    worker observes the status at its next checkpoint (part/chunk boundary).
    Audited like other operator interventions.

    Args:
        job_id: the job to cancel.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with the job id and status.
    """
    job = await session.get(ParseJob, job_id)
    if job is None:
        raise NotFound("任务不存在", code=ErrorCode.NOT_FOUND)
    if job.status in ("success", "cancelled"):
        return ok({"id": str(job.id), "status": job.status})
    # v2.0.2：与读者侧同口径——取消按已消耗 token 折算扣 Credits（毛利 40~50%）。
    preview = await self_build_service.cancel_preview(session, job)
    job.status = "cancelled"
    job.error_code = "cancelled"
    settled = await self_build_service.settle_cancel_tokens(session, job)
    state = "任务正常进行中" if preview["was_running"] else "任务已停滞"
    job.error_detail = (
        f"管理员已取消该任务。{state}，已消耗 {preview['consumed_pages']} 页；"
        f"按已消耗 token 折算扣除 {settled['charged']} Credits，已完成部分不退回。"
    )
    job.finished_at = datetime.now(UTC)
    await write_audit(
        session,
        action=AuditAction.CHANNEL_TOGGLE,
        actor_user_id=current.user_id,
        target_type="parse_job",
        target_id=str(job.id),
        ip=request_ip(request),
        detail={
            "cancelled": True,
            "charged_credits": settled["charged"],
            "consumed_pages": preview["consumed_pages"],
            "was_running": preview["was_running"],
        },
    )
    await session.commit()
    # v2.0.0：与读者侧取消同口径——清模型池冷却、闸门计数与 MinerU 令牌
    # 冷却，让被取消任务占用的通道立刻恢复可用。
    try:
        self_build_service.reset_pool_state()
        await self_build_service.reset_slot_gate()
        await session.execute(update(MinerUToken).values(cooldown_until=None))
        await session.commit()
    except Exception:
        await session.rollback()
    return ok(
        {
            "id": str(job.id),
            "status": job.status,
            "cancel_info": {**preview, "charged_credits": settled["charged"]},
        }
    )


@router.get("/quotas", summary="用户额度一览")
async def list_quotas(
    session: DbSession, current: CurrentAdmin, limit: int = Query(default=50, ge=1, le=200)
) -> dict[str, Any]:
    """List per-user allowances.

    Args:
        session: request-scoped database session.
        current: authenticated admin.
        limit: page size.

    Returns:
        dict[str, Any]: ``ok`` envelope with the allowance rows.
    """
    rows = (
        (
            await session.execute(
                select(ParseQuota).order_by(ParseQuota.used_pages.desc()).limit(limit)
            )
        )
        .scalars()
        .all()
    )
    emails = await _emails(session, [r.user_id for r in rows])
    return ok(
        [
            {
                "user_id": str(r.user_id),
                "user_email": emails.get(r.user_id, ""),
                "lifetime_pages": r.lifetime_pages,
                "bonus_pages": r.bonus_pages,
                "used_pages": r.used_pages,
                "remaining_pages": max(0, r.lifetime_pages + r.bonus_pages - r.used_pages),
                "month_pages": r.month_pages,
                "month_key": r.month_key.isoformat(),
            }
            for r in rows
        ]
    )


class QuotaPatch(BaseModel):
    """Grant extra pages to one user (support recovery, promotions)."""

    model_config = ConfigDict(extra="forbid")

    bonus_pages: int = Field(ge=0, le=100000)


@router.patch("/quotas/{user_id}", summary="调整用户赠额")
async def patch_quota(
    user_id: uuid.UUID,
    body: QuotaPatch,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Set a user's bonus pages.

    ``lifetime_pages`` is deliberately not editable: it records what the user was
    promised at signup. Extra allowance goes to ``bonus_pages`` so the original
    grant stays auditable.

    Args:
        user_id: the account to adjust.
        body: the new bonus amount.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``ok`` envelope with the refreshed allowance.
    """
    user = await session.get(User, user_id)
    if user is None:
        raise NotFound("用户不存在", code=ErrorCode.NOT_FOUND)
    from app.services.parse_quota_service import get_or_create_quota

    row = await get_or_create_quota(session, user_id=user_id)
    row.bonus_pages = body.bonus_pages
    await write_audit(
        session,
        action=AuditAction.CONFIG_UPDATE,
        actor_user_id=current.user_id,
        target_type="parse_quota",
        target_id=str(user_id),
        ip=request_ip(request),
        detail={"bonus_pages": body.bonus_pages},
    )
    await session.commit()
    view = await quota_view(session, user_id=user_id)
    return ok({"user_id": str(user_id), **view.as_dict()})


def _parse_dt(value: str | None) -> datetime | None:
    """Parse an ISO timestamp from the console, tolerating an empty string."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise BadRequest("时间格式无效", code=ErrorCode.BAD_REQUEST) from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


async def _emails(session: DbSession, ids: list[Any]) -> dict[Any, str]:
    """Resolve user emails in one query for the console tables."""
    unique = [i for i in set(ids) if i]
    if not unique:
        return {}
    rows = (
        await session.execute(select(User.id, User.email).where(User.id.in_(unique)))
    ).all()
    return dict(rows)

# ---------------------------------------------------------------------------
# Credits administration and the cost guardrail (v1.4)
# ---------------------------------------------------------------------------


@router.get("/credits", summary="用户 Credits 一览")
async def list_credits(
    session: DbSession, current: CurrentAdmin, limit: int = Query(default=50, ge=1, le=200)
) -> dict[str, Any]:
    """List wallets, richest usage first.

    Args:
        session: request-scoped database session.
        current: authenticated admin.
        limit: page size.

    Returns:
        dict[str, Any]: wallet rows plus the published exchange rate.
    """
    from app.models.credit import CreditAccount
    from app.services.credit_service import credits_per_page

    rows = (
        (
            await session.execute(
                select(CreditAccount)
                .order_by(CreditAccount.spent_total.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    emails = await _emails(session, [r.user_id for r in rows])
    rate = await credits_per_page(session)
    return ok(
        {
            "credits_per_page": rate,
            "accounts": [
                {
                    "user_id": str(r.user_id),
                    "user_email": emails.get(r.user_id, ""),
                    "balance": r.balance,
                    "granted_total": r.granted_total,
                    "spent_total": r.spent_total,
                    "month_spent": r.month_spent,
                    "pages_remaining": r.balance // rate,
                }
                for r in rows
            ],
        }
    )


class CreditGrantIn(BaseModel):
    """Grant Credits to one user (support recovery, promotions)."""

    model_config = ConfigDict(extra="forbid")

    credits: int = Field(ge=1, le=1_000_000)
    note: str = Field(default="", max_length=200)


@router.post("/credits/{user_id}/grant", summary="赠送 Credits")
async def grant_credits(
    user_id: uuid.UUID,
    body: CreditGrantIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Add Credits to a user, recorded as an auditable ledger row.

    Each grant needs a fresh idempotency key, so pressing the button twice grants
    twice *deliberately* — unlike a payment callback, an operator action is not
    a retry of the same event. The audit log records who granted what.

    Args:
        user_id: the account to credit.
        body: amount and an optional note.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: the refreshed wallet view.
    """
    from app.services.credit_service import credit_view, grant

    user = await session.get(User, user_id)
    if user is None:
        raise NotFound("用户不存在", code=ErrorCode.NOT_FOUND)
    await grant(
        session,
        user_id=user_id,
        amount=body.credits,
        reason="admin_grant",
        ref_key=f"admin:{uuid.uuid4()}",
        detail={"credits": body.credits, "note": body.note, "by": str(current.user_id)},
    )
    await write_audit(
        session,
        action=AuditAction.CONFIG_UPDATE,
        actor_user_id=current.user_id,
        target_type="credit_account",
        target_id=str(user_id),
        ip=request_ip(request),
        detail={"granted": body.credits, "note": body.note},
    )
    await session.commit()
    view = await credit_view(session, user_id=user_id)
    return ok({"user_id": str(user_id), **view.as_dict()})


class CreditAdjustIn(BaseModel):
    """Set a user's balance to any value (v1.6 需求11)."""

    model_config = ConfigDict(extra="forbid")

    balance: int = Field(ge=0, le=100_000_000)
    note: str = Field(default="", max_length=200)


@router.post("/credits/{user_id}/adjust", summary="自定义用户 Credits（v1.6 需求11）")
async def adjust_credits(
    user_id: uuid.UUID,
    body: CreditAdjustIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Adjust a wallet to an arbitrary balance, up or down, with audit.

    与赠送端点的区别：赠送只加、调整可加可减；两者都写审计，但调整走
    ``credit_adjust`` 动词，人工改余额能单独过滤。

    Args:
        user_id: the account to adjust.
        body: target balance and an optional note.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: the refreshed wallet view.
    """
    from app.services.credit_service import adjust, credit_view, get_or_create_account

    user = await session.get(User, user_id)
    if user is None:
        raise NotFound("用户不存在", code=ErrorCode.NOT_FOUND)
    account = await get_or_create_account(session, user_id=user_id)
    delta = body.balance - account.balance
    await adjust(
        session,
        user_id=user_id,
        delta=delta,
        reason="admin_adjust",
        ref_key=f"admin-adjust:{uuid.uuid4()}",
        detail={"delta": delta, "target": body.balance, "note": body.note,
                "by": str(current.user_id)},
    )
    await write_audit(
        session,
        action=AuditAction.CREDIT_ADJUST,
        actor_user_id=current.user_id,
        target_type="credit_account",
        target_id=str(user_id),
        ip=request_ip(request),
        detail={"delta": delta, "target": body.balance, "note": body.note},
    )
    await session.commit()
    view = await credit_view(session, user_id=user_id)
    return ok({"user_id": str(user_id), **view.as_dict()})


@router.get("/economics", summary="成本与毛利护栏")
async def economics(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """Live per-page cost and the margin of every configured package.

    Why this exists: MinerU is free today but may charge later, and model prices
    move. A fixed price plus an unknown cost is how a fixed-price licence becomes
    a loss. The operator sets the real unit costs here; this endpoint then shows
    the margin per package and flags anything below the floor.

    Returns:
        dict[str, Any]: unit costs, per-page cost, per-package margins, and
        whether the guardrail would pause new purchases.
    """
    from app.services.credit_service import credits_per_page
    from app.services.shop_service import catalogue as _products

    model_price = float(
        await get_config(session, "selfbuild_cost_per_1k_tokens", default=0.00145) or 0.00145
    )
    mineru_price = float(
        await get_config(session, "mineru_cost_per_page", default=0.0) or 0.0
    )
    budget = int(
        await get_config(session, "selfbuild_token_budget_per_page", default=6000) or 6000
    )
    pause = bool(
        await get_config(session, "selfbuild_pause_on_negative_margin", default=False)
    )
    rate = await credits_per_page(session)

    # Worst case uses the per-page token BUDGET, not the observed average: the
    # guarantee has to hold for the most expensive book, not the typical one.
    model_cost_per_page = budget / 1000.0 * model_price
    cost_per_page = model_cost_per_page + mineru_price

    packages = []
    worst_margin = 100.0
    for product in await _products(session):
        pages = max(1, product["credits"] // rate)
        try:
            price = float(product["price"])
        except (TypeError, ValueError):
            price = 0.0
        cost = pages * cost_per_page
        margin = round((price - cost) / price * 100, 1) if price else 0.0
        worst_margin = min(worst_margin, margin)
        packages.append(
            {
                "id": product["id"],
                "label": product["label"],
                "pages": pages,
                "price": price,
                "cost": round(cost, 2),
                "margin_pct": margin,
                "loss_making": margin < 0,
                "below_floor": margin < 40.0,
            }
        )
    return ok(
        {
            "model_price_per_1k_tokens": model_price,
            "mineru_cost_per_page": mineru_price,
            "token_budget_per_page": budget,
            "cost_per_page": round(cost_per_page, 5),
            "packages": packages,
            "worst_margin_pct": worst_margin,
            "pause_on_negative_margin": pause,
            "would_pause_new_sales": pause and worst_margin < 0,
            "note": (
                "按每页 token 预算上限计算最坏成本，而非平均值；"
                "MinerU 转付费后请把实际每页成本填入 mineru_cost_per_page。"
            ),
        }
    )


# ---------------------------------------------------------------------------
# 1.2.1 任务A：管理员查看/下载用户自建库上传的原始文件
# ---------------------------------------------------------------------------

#: 下载签名绑定的资源 key 前缀（与导出签名同机制，单次 nonce）。
_FILE_DOWNLOAD_ROUTE = "/admin/self-build/jobs/{job_id}/files/{file_index}/download"


@router.post("/jobs/{job_id}/files/{file_index}/sign", summary="签发原始文件下载 URL")
async def sign_file_download(
    job_id: uuid.UUID,
    file_index: int,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Issue a single-use signed URL for one uploaded source file.

    <a download> 带不了 Bearer 头，沿用 v1.8 签名 URL 模式。签名绑定到
    具体 job+文件序号，换文件即失效。

    Args:
        job_id: the parse job.
        file_index: 0-based index into files_json (0 for legacy single-file jobs).
        session: request-scoped session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``{url, expires_at, filename}``.
    """
    job = await session.get(ParseJob, job_id)
    if job is None:
        raise NotFound("任务不存在", code=ErrorCode.NOT_FOUND)
    entries = list(job.files_json or [])
    if not entries:
        entries = [{"index": 0, "filename": job.filename, "storage_key": job.storage_key}]
    if file_index < 0 or file_index >= len(entries):
        raise NotFound("文件不存在", code=ErrorCode.NOT_FOUND)
    entry = entries[file_index]
    route = _FILE_DOWNLOAD_ROUTE.format(job_id=job_id, file_index=file_index)
    url = await signed_url_service.issue_export_url(route, "", user_id=str(current.user_id))
    from urllib.parse import parse_qs, urlsplit

    expires = int(parse_qs(urlsplit(url).query)["e"][0])
    return ok(
        {
            "url": url,
            "expires_at": expires,
            "filename": entry.get("filename") or f"file{file_index}",
        }
    )


@router.get("/jobs/{job_id}/files/{file_index}/download", summary="下载原始上传文件")
async def download_file(
    job_id: uuid.UUID,
    file_index: str,
    request: Request,
    session: DbSession,
    authorization: Annotated[str | None, Header()] = None,
    e: int | None = Query(default=None),
    u: str | None = Query(default=None, max_length=64),
    n: str | None = Query(default=None, max_length=64),
    s: str | None = Query(default=None, max_length=128),
) -> Any:
    """Stream one uploaded source file back to the admin.

    鉴权双通道（手动）：Bearer 走 get_admin_context，或单次签名 URL（校验
    签发者仍是活跃管理员）。下载写审计。优先 storage.local_path + FileResponse
    流式（防 2GB 主机内存尖峰），回退 storage.get。

    Args:
        job_id: the parse job.
        file_index: 0-based file index.
        request: incoming request.
        session: request-scoped session.
        authorization: optional Bearer header.
        e: signature expiry.
        u: issuing admin id.
        n: single-use nonce.
        s: HMAC signature.

    Returns:
        FileResponse or Response: the file bytes as an attachment.
    """
    from fastapi.responses import FileResponse, Response

    from app.api.deps import get_admin_context
    from app.core.errors import Unauthorized
    from app.services.storage import get_storage

    route = _FILE_DOWNLOAD_ROUTE.format(job_id=job_id, file_index=file_index)
    via_signature = e is not None and u is not None and n is not None and s is not None
    if authorization:
        ctx = await get_admin_context(session, authorization)
        actor_id = ctx.user_id
    elif via_signature:
        await signed_url_service.verify_export_url(
            route, "", expires=int(e), user_id=str(u), nonce=str(n), signature=str(s)
        )
        signer = await session.get(User, uuid.UUID(str(u)))
        if signer is None or signer.role.value != "admin" or signer.status.value != "active":
            raise Unauthorized("下载链接无效", code=ErrorCode.UNAUTHENTICATED)
        actor_id = signer.id
    else:
        raise Unauthorized("请先登录", code=ErrorCode.UNAUTHENTICATED)

    # 鉴权通过后才解析文件序号（匿名请求先拿 401，不因路径参数格式拿 400）。
    try:
        idx = int(file_index)
    except ValueError:
        raise NotFound("文件不存在", code=ErrorCode.NOT_FOUND) from None
    job = await session.get(ParseJob, job_id)
    if job is None:
        raise NotFound("任务不存在", code=ErrorCode.NOT_FOUND)
    entries = list(job.files_json or [])
    if not entries:
        entries = [{"index": 0, "filename": job.filename, "storage_key": job.storage_key}]
    if idx < 0 or idx >= len(entries):
        raise NotFound("文件不存在", code=ErrorCode.NOT_FOUND)
    entry = entries[idx]
    key = str(entry.get("storage_key") or "")
    filename = str(entry.get("filename") or f"file{idx}")

    await write_audit(
        session,
        action=AuditAction.SELF_BUILD_FILE_DOWNLOAD,
        actor_user_id=actor_id,
        target_type="parse_job",
        target_id=str(job_id),
        ip=request.client.host if request.client else None,
        detail={"file_index": idx, "filename": filename},
    )
    await session.commit()

    storage = get_storage()
    # ASCII filename for Content-Disposition safety; the real name is in the audit.
    safe_name = f"selfbuild_{job_id.hex[:8]}_f{idx}"
    ext = key.rsplit(".", 1)[-1] if "." in key else "bin"
    local = await storage.local_path(key)
    if local:
        return FileResponse(
            local,
            media_type="application/octet-stream",
            filename=f"{safe_name}.{ext}",
        )
    try:
        data = await storage.get(key)
    except FileNotFoundError:
        raise NotFound("文件已不存在", code=ErrorCode.NOT_FOUND) from None
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.{ext}"'},
    )
