"""Model channel console (I16) and the read-only usage table.

Mutations: **add a channel, rotate its Key, enable or disable it**, and (v2.0.4,
site-owner request) **delete a channel**. Routing, degradation and quotas stay
hard-coded (A11 / A13) and are deliberately NOT editable here -- an operator
turning a knob they do not understand is how a free 1-concurrency channel ends
up receiving thirty parallel requests and melting down.

The leak gate (门禁一)
--------------------
No response from this module may contain the Key **or** ``base_url``. That is
enforced structurally rather than by remembering to omit a field: every row goes
through :func:`_channel_out`, which builds an explicit allow-list of keys. A new
column added to ``ModelChannel`` therefore cannot leak by accident -- it simply
does not appear until someone adds it here deliberately.

``base_url`` is not even present as a null field. I16's table has no address
column, and "the field exists but is empty" invites a future edit to fill it in.

Key rotation takes effect without a restart because the gateway's channel loader
holds a session FACTORY, not channel data: every admission re-reads and
re-decrypts (``ai_gateway/wiring.build_channel_loader``). Nothing is cached, so
there is nothing to invalidate.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.api.deps import CurrentAdmin
from app.core.config import get_settings
from app.core.deps import DbSession, parse_uuid_param, request_ip
from app.core.errors import BadRequest, ErrorCode, NotFound
from app.core.security import decrypt_secret, derive_fernet_key, encrypt_secret
from app.models.ai_channel import ChannelUsage, ModelChannel
from app.models.enums import AuditAction
from app.schemas.common import ok
from app.services.audit import write_audit
from app.services.channel_probe import (
    PROBE_TTL,
    probe_channel_row,
    probe_selfbuild,
    read_channel_probes,
    read_selfbuild_probes,
)

__all__ = ["router"]

router = APIRouter(prefix="/channels", tags=["admin-channels"])

#: Shown in place of the middle of a Key. Four asterisks, not the real length:
#: echoing the true length would tell an attacker how many characters to guess.
_MASK_MIDDLE = "****"


def _mask_key(plaintext: str) -> str:
    """Render a Key as ``sk-****abcd`` (I16).

    Args:
        plaintext: the decrypted Key. Empty means "not configured".

    Returns:
        str: a masked form that reveals only the prefix and last four chars.
        Returns ``""`` when no Key is set, so the UI can say "未配置" rather
        than showing a mask that implies a Key exists.
    """
    if not plaintext:
        return ""
    if len(plaintext) <= 8:
        # Too short to reveal anything: a 6-char Key would be fully disclosed
        # by "first 3 + last 4".
        return _MASK_MIDDLE
    return f"{plaintext[:3]}{_MASK_MIDDLE}{plaintext[-4:]}"


def _channel_out(channel: ModelChannel, *, key_mask: str) -> dict[str, Any]:
    """Serialise one channel through an explicit allow-list.

    Args:
        channel: the ORM row.
        key_mask: pre-computed masked Key.

    Returns:
        dict[str, Any]: the wire shape. **No base_url, no ciphertext.**
    """
    return {
        "id": str(channel.id),
        "name": channel.name,
        "provider": channel.provider,
        "model": channel.model,
        "key_mask": key_mask,
        "key_configured": bool(key_mask),
        "weight": channel.weight,
        # 免费/付费分类（站主要求）。非敏感字段，运营要在列表里核对路由按什么分配。
        "tier": channel.tier,
        "upstream_max_concurrency": channel.upstream_max_concurrency,
        "upstream_max_rpm": channel.upstream_max_rpm,
        "upstream_max_tpm": channel.upstream_max_tpm,
        "health_score": channel.health_score,
        "cooldown_until": channel.cooldown_until.isoformat() if channel.cooldown_until else None,
        "success_count": channel.success_count,
        "fail_count": channel.fail_count,
        "enabled": channel.enabled,
        # Why the balance watchdog disabled this row, if it did. The admin UI
        # shows "余额不足已自动停用" for this value, so an operator can tell a
        # machine action from their own earlier click (I16 honesty).
        "auto_disabled_reason": channel.auto_disabled_reason,
        "created_at": channel.created_at.isoformat() if channel.created_at else None,
    }


def _fernet() -> bytes:
    """Derive the Fernet key from the application secret.

    Returns:
        bytes: the key used for both encrypting and decrypting channel Keys.
    """
    return derive_fernet_key(get_settings().secret_key)


class ChannelCreateIn(BaseModel):
    """Add a channel (I16's first mutation).

    ``upstream_max_*`` are REQUIRED and have no defaults: A4 forbids leaving them
    empty or guessing a large value, because the whole bulkhead arithmetic is
    derived from them. Making the operator type the real numbers is the point.

    Attributes:
        name: display name, unique per channel row.
        provider: vendor identifier.
        model: upstream model name.
        base_url: upstream address. Accepted on INPUT only, never echoed back.
        api_key: the Key. Encrypted before it touches the database.
        upstream_max_concurrency: real upstream concurrency.
        upstream_max_rpm: real upstream requests-per-minute.
        upstream_max_tpm: real upstream tokens-per-minute.
        weight: share of the global valve.
        tier: free / paid classification, chosen at creation (站主要求).
        enabled: whether to admit traffic immediately.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    provider: str = Field(min_length=1, max_length=60)
    model: str = Field(min_length=1, max_length=120)
    base_url: str = Field(min_length=1, max_length=500)
    api_key: str = Field(min_length=1, max_length=500)
    upstream_max_concurrency: int = Field(ge=1, le=1000)
    upstream_max_rpm: int = Field(ge=1, le=100_000)
    upstream_max_tpm: int = Field(ge=1, le=100_000_000)
    weight: int = Field(default=1, ge=1, le=100)
    #: 只收 free/paid。默认 free：既有调用方不填也保持升级前行为。
    tier: Literal["free", "paid"] = "free"
    enabled: bool = True


class ChannelKeyIn(BaseModel):
    """Rotate a Key (I16's second mutation)."""

    model_config = ConfigDict(extra="forbid")

    api_key: str = Field(min_length=1, max_length=500)


class ChannelToggleIn(BaseModel):
    """Enable or disable a channel (I16's third mutation)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool


@router.get("", summary="模型通道列表（Key 掩码，无 base_url）")
async def list_channels(session: DbSession, current: CurrentAdmin) -> dict[str, Any]:
    """List every channel with a masked Key and no address.

    Args:
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``{"items": [...]}``.
    """
    rows = (
        await session.execute(select(ModelChannel).order_by(ModelChannel.created_at.asc()))
    ).scalars().all()

    key = _fernet()
    items: list[dict[str, Any]] = []
    for row in rows:
        mask = ""
        if row.key_encrypted:
            try:
                mask = _mask_key(decrypt_secret(row.key_encrypted, key))
            except Exception:
                # SECRET_KEY was rotated, or the ciphertext is corrupt. The
                # console must still render the row so the operator can re-enter
                # the Key -- raising here would make the whole page unusable and
                # leave them no way to fix it. Fernet raises InvalidToken (not a
                # ValueError subclass) so the catch has to be broad; it is
                # narrowed to this one expression, not the handler.
                mask = _MASK_MIDDLE
        items.append(_channel_out(row, key_mask=mask))
    return ok({"items": items})


@router.post("", summary="新增通道")
async def create_channel(
    body: ChannelCreateIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Add a channel; the Key is encrypted before storage.

    Args:
        body: channel definition including the real upstream limits.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: the created row, masked.
    """
    channel = ModelChannel(
        name=body.name,
        provider=body.provider,
        model=body.model,
        base_url=body.base_url,
        key_encrypted=encrypt_secret(body.api_key, _fernet()),
        upstream_max_concurrency=body.upstream_max_concurrency,
        upstream_max_rpm=body.upstream_max_rpm,
        upstream_max_tpm=body.upstream_max_tpm,
        weight=body.weight,
        tier=body.tier,
        enabled=body.enabled,
    )
    session.add(channel)
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.CHANNEL_CREATE,
        actor_user_id=current.user.id,
        target_type="model_channel",
        target_id=str(channel.id),
        ip=request_ip(request),
        # I19: record THAT it happened, never the Key or the address.
        detail={"name": body.name, "model": body.model},
    )
    payload = _channel_out(channel, key_mask=_mask_key(body.api_key))
    await session.commit()
    return ok(payload)


@router.put("/{channel_id}/key", summary="改 Key（掩码显示，记审计）")
async def rotate_key(
    channel_id: str,
    body: ChannelKeyIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Replace a channel's Key. Takes effect on the next admission, no restart.

    Args:
        channel_id: target channel UUID.
        body: the new Key.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``{"id": ..., "key_mask": ...}`` — never the Key itself.

    Raises:
        NotFound: no such channel.
    """
    cid = parse_uuid_param(channel_id, what="channel_id")
    channel = (
        await session.execute(select(ModelChannel).where(ModelChannel.id == cid))
    ).scalar_one_or_none()
    if channel is None:
        raise NotFound("通道不存在", code=ErrorCode.NOT_FOUND)

    channel.key_encrypted = encrypt_secret(body.api_key, _fernet())
    # A rotation is usually done BECAUSE the old Key stopped working, which may
    # have left the breaker cooling down. Clearing the cooldown lets the new Key
    # be tried immediately instead of waiting out a penalty earned by the old one.
    channel.cooldown_until = None
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.CHANNEL_KEY_ROTATE,
        actor_user_id=current.user.id,
        target_type="model_channel",
        target_id=str(cid),
        ip=request_ip(request),
        detail={"name": channel.name},
    )
    await session.commit()
    return ok({"id": str(cid), "key_mask": _mask_key(body.api_key)})


@router.put("/{channel_id}/enabled", summary="启停通道")
async def toggle_channel(
    channel_id: str,
    body: ChannelToggleIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Enable or disable a channel.

    The loader only selects ``enabled`` rows, so disabling takes effect on the
    next admission and the global valve shrinks accordingly (A5).

    Args:
        channel_id: target channel UUID.
        body: the new enabled flag.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``{"id": ..., "enabled": ...}``.

    Raises:
        NotFound: no such channel.
    """
    cid = parse_uuid_param(channel_id, what="channel_id")
    channel = (
        await session.execute(select(ModelChannel).where(ModelChannel.id == cid))
    ).scalar_one_or_none()
    if channel is None:
        raise NotFound("通道不存在", code=ErrorCode.NOT_FOUND)

    channel.enabled = body.enabled
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.CHANNEL_TOGGLE,
        actor_user_id=current.user.id,
        target_type="model_channel",
        target_id=str(cid),
        ip=request_ip(request),
        detail={"name": channel.name, "enabled": body.enabled},
    )
    await session.commit()
    return ok({"id": str(cid), "enabled": body.enabled})


@router.delete("/{channel_id}", summary="删除通道（硬删，记审计）")
async def delete_channel(
    channel_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Hard-delete a channel (v2.0.4, site-owner request).

    Takes effect on the next admission: the gateway loader re-reads ``enabled``
    rows per call, so a deleted row simply stops being a candidate -- no restart
    and no cache to invalidate. In-flight requests already admitted against the
    row finish normally; the delete does not abort them.

    ``ChannelUsage`` rows cascade at the database level (FK ON DELETE CASCADE):
    the per-day usage history of a deleted channel goes with it. The audit row
    keeps ``name``/``model`` so "who deleted which channel" stays answerable
    even after the usage evidence is gone.

    Args:
        channel_id: target channel UUID.
        request: incoming request, for the audit IP.
        session: request-scoped database session.
        current: authenticated admin.

    Returns:
        dict[str, Any]: ``{"id": ..., "deleted": true}``.

    Raises:
        NotFound: no such channel.
    """
    cid = parse_uuid_param(channel_id, what="channel_id")
    channel = (
        await session.execute(select(ModelChannel).where(ModelChannel.id == cid))
    ).scalar_one_or_none()
    if channel is None:
        raise NotFound("通道不存在", code=ErrorCode.NOT_FOUND)

    name, model = channel.name, channel.model
    await session.delete(channel)
    await session.flush()

    await write_audit(
        session,
        action=AuditAction.CHANNEL_DELETE,
        actor_user_id=current.user.id,
        target_type="model_channel",
        target_id=str(cid),
        ip=request_ip(request),
        # I19 discipline: record THAT it happened, never the Key or the address.
        detail={"name": name, "model": model},
    )
    await session.commit()
    return ok({"id": str(cid), "deleted": True})


@router.get("/usage", summary="按天只读用量表")
async def usage_table(
    session: DbSession,
    current: CurrentAdmin,
    day: str | None = Query(default=None, description="YYYY-MM-DD，留空取全部"),
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    """Read-only per-day usage, newest first (I16).

    No mutation endpoint exists for this table: it is written by the hourly
    Celery flush from gateway counters, and an editable usage table would let
    an operator rewrite the evidence the alerts are based on.

    Args:
        session: request-scoped database session.
        current: authenticated admin.
        day: optional date filter.
        limit: row cap.

    Returns:
        dict[str, Any]: ``{"items": [...]}``.

    Raises:
        BadRequest: ``day`` is not a valid date.
    """
    stmt = select(ChannelUsage).order_by(ChannelUsage.date.desc()).limit(limit)
    if day:
        try:
            parsed = date.fromisoformat(day)
        except ValueError:
            raise BadRequest("日期格式应为 YYYY-MM-DD", code=ErrorCode.BAD_REQUEST) from None
        stmt = stmt.where(ChannelUsage.date == parsed)

    rows = (await session.execute(stmt)).scalars().all()
    return ok(
        {
            "items": [
                {
                    "date": row.date.isoformat() if row.date else None,
                    "channel_id": str(row.channel_id) if row.channel_id else None,
                    "model": row.model,
                    "requests_ok": row.requests_ok,
                    "requests_429": row.requests_429,
                    "requests_fail": row.requests_fail,
                    "requests_queued": row.requests_queued,
                    "tokens_in": row.tokens_in,
                    "tokens_out": row.tokens_out,
                    "p95_first_token_ms": row.p95_first_token_ms,
                    "avg_latency_ms": row.avg_latency_ms,
                }
                for row in rows
            ]
        }
    )


@router.get("/{channel_id}/balance")
async def get_channel_balance(
    channel_id: str,
    _admin: CurrentAdmin,
    session: DbSession,
) -> dict[str, Any]:
    """Live balance for one paid channel (I16 实时刷新按钮调它).

    Args:
        channel_id: the channel row.
        _admin: admin-only, like every other endpoint in this router.
        session: request session.

    Returns:
        dict: ``{"supported": bool, "currency": str|None, "balance": str|None,
        "floor_cny": str, "auto_disabled_reason": str|None}``. ``supported`` is
        false for providers with no balance API -- the UI then says "该服务商不
        提供余额查询" instead of showing a fake zero.

    The plaintext Key is decrypted here only to sign the upstream request and
    is never echoed, per C7.
    """
    from app.services.channel_balance import balance_floor_cny, fetch_balance

    row = (
        await session.execute(
            select(ModelChannel).where(ModelChannel.id == parse_uuid_param(channel_id))
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFound("通道不存在", code=ErrorCode.NOT_FOUND)

    info = await fetch_balance(row, _fernet())
    return ok(
        {
            "supported": info is not None or row.provider.strip().lower() in {"deepseek"},
            "currency": info.currency if info else None,
            "balance": str(info.amount) if info else None,
            # The floor is echoed so the UI can show the exact rule in force
            # ("低于 1.00 元自动停用") instead of hardcoding it in the frontend.
            "floor_cny": str(balance_floor_cny()),
            "auto_disabled_reason": row.auto_disabled_reason,
            "enabled": row.enabled,
        }
    )


@router.get("/balances", summary="所有通道余额（实时刷新用）")
async def list_channel_balances(
    _admin: CurrentAdmin,
    session: DbSession,
) -> dict[str, Any]:
    """Balances for every paid channel in one call (the refresh button).

    Returns:
        dict: ``{"items": [...], "floor_cny": str}``; each item mirrors the
        single-channel shape plus ``channel_id`` and ``name``. Channels whose
        provider has no balance API come back with ``balance: null``.
    """
    from app.services.channel_balance import balance_floor_cny, fetch_balance

    rows = (await session.execute(select(ModelChannel).order_by(ModelChannel.name))).scalars().all()
    items = []
    for row in rows:
        info = await fetch_balance(row, _fernet())
        items.append(
            {
                "channel_id": str(row.id),
                "name": row.name,
                "provider": row.provider,
                "enabled": row.enabled,
                "auto_disabled_reason": row.auto_disabled_reason,
                "currency": info.currency if info else None,
                "balance": str(info.amount) if info else None,
            }
        )
    return ok({"items": items, "floor_cny": str(balance_floor_cny())})


# ---------------------------------------------------------------------------
# v2.0.5 连通性检测：网站自动巡检（beat）＋后台手动按钮。
# 泄漏门禁同样适用：探测结果只回状态/延迟/固定文案，绝不回 base_url/Key/上游原文。
#
# 路由顺序：/selfbuild/probe(s) 必须先于 /{channel_id}/probe 注册——FastAPI 按
# 注册序匹配，否则 "selfbuild" 会被当成 channel_id 解析 UUID 而 400。
# ---------------------------------------------------------------------------


@router.post("/selfbuild/probe", summary="手动检测自建库主通道与模型池")
async def probe_selfbuild_pool(
    _admin: CurrentAdmin,
    session: DbSession,
) -> dict[str, Any]:
    """Probe the self-build main channel and every pool entry, live.

    This is the pool that actually hangs builds — it does NOT live in
    ``model_channels``, so the channel probes below cannot see it. Results
    are cached per target for the list view.

    Returns:
        dict[str, Any]: ``{"items": [...]}`` with target/model/label plus the
        fixed probe shape. No base_url or Key in any item.
    """
    return ok(await probe_selfbuild(session))


@router.get("/selfbuild/probes", summary="自建库通道最近一次连通性结果（读缓存）")
async def list_selfbuild_probes(
    _admin: CurrentAdmin,
    session: DbSession,
) -> dict[str, Any]:
    """Cached self-build probe verdicts (no upstream calls).

    Returns:
        dict[str, Any]: ``{"items": [...]}`` in main-then-pool order; targets
        never probed are absent.
    """
    return ok({"items": await read_selfbuild_probes(session)})


@router.post("/{channel_id}/probe", summary="手动检测单通道连通性")
async def probe_channel(
    channel_id: str,
    _admin: CurrentAdmin,
    session: DbSession,
) -> dict[str, Any]:
    """Probe one channel live with a minimal non-streaming request.

    The result is cached (same key the automatic sweep writes) so the list
    view shows the fresh verdict without a second upstream call. Disabled
    channels CAN be probed — an operator debugging a disabled row needs the
    answer most. No mutation: probing never enables/disables or scores.

    Args:
        channel_id: target channel UUID.
        _admin: admin-only.
        session: request session.

    Returns:
        dict[str, Any]: ``{id, ok, reachable, latency_ms, error_kind, message,
        checked_at, status}``.

    Raises:
        NotFound: no such channel.
    """
    from app.core.cache import Cache, get_cache

    cid = parse_uuid_param(channel_id, what="channel_id")
    row = (
        await session.execute(select(ModelChannel).where(ModelChannel.id == cid))
    ).scalar_one_or_none()
    if row is None:
        raise NotFound("通道不存在", code=ErrorCode.NOT_FOUND)

    result = await probe_channel_row(row, _fernet())
    await get_cache().set_json(Cache.key("channel_probe", str(cid)), result, PROBE_TTL)
    return ok({"id": str(cid), **result})


@router.get("/probes", summary="全部通道最近一次连通性结果（读缓存）")
async def list_channel_probes(
    _admin: CurrentAdmin,
    session: DbSession,
) -> dict[str, Any]:
    """Cached probe verdicts for the channel list (no upstream calls).

    Written by the 5-minute automatic sweep and by manual probes. Channels
    never probed are absent — the UI renders 「未检测」 for them.

    Returns:
        dict[str, Any]: ``{"items": [...]}``, each item ``channel_id`` plus the
        fixed probe shape.
    """
    return ok({"items": await read_channel_probes(session)})
