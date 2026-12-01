"""Sponsor credential -> activation code lookup service (v1.9, D6).

「已赞助，查询激活码」的后端实现。安全口径：

* 凭据归一化后取 SHA-256（与激活码同一原语 ``hash_activation_code``），
  存储与日志均不出现明文；查询同样哈希后**精确匹配**。
* 未命中统一只回「未查询到记录…」，不返回任何「存在但不匹配」的暗示，
  防止被拿来枚举。命中但已兑换 → 明确提示已使用。
* 状态是码真实状态的派生快照：``unused``（待发放空槽）/ ``issued`` /
  ``redeemed``。兑换发生时由 redeem 路径同步（sync_lookup_status_for_code）。
* 查询留痕（IP + 时间 + 命中与否 + 哈希前 8 位）走审计日志。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import BadRequest, Conflict, ErrorCode, NotFound
from app.core.security import decrypt_secret, derive_fernet_key, hash_activation_code
from app.models.activation import ActivationCode
from app.models.enums import (
    ActivationCodeStatus,
    AuditAction,
    SponsorCredentialType,
    SponsorLookupStatus,
)
from app.models.sponsor_lookup import SponsorLookup
from app.services.audit import write_audit

__all__ = [
    "SponsorQueryResult",
    "create_entry",
    "delete_entry",
    "hash_credential",
    "import_entries",
    "list_entries",
    "query_sponsor_code",
    "sync_lookup_status_for_code",
]

#: 未命中时的统一文案（需求五：不得暗示「存在但不匹配」）。
NOT_FOUND_MSG = (
    "未查询到记录，请核对填写信息与赞助时一致；如确认无误请联系客服 flute1266@qq.com"
)
REDEEMED_MSG = "该凭据对应的激活码已使用，如有疑问联系 flute1266@qq.com"
PENDING_MSG = "该凭据对应的激活码尚未发放，请联系客服 flute1266@qq.com 补发"


def normalize_credential(credential_type: str, raw: str) -> str:
    """Normalize a credential before hashing.

    Args:
        credential_type: ``order_no`` or ``email``.
        raw: the user-supplied credential.

    Returns:
        str: trimmed (and lowercased for email) credential.
    """
    value = (raw or "").strip()
    if credential_type == SponsorCredentialType.EMAIL.value:
        return value.lower()
    return value


def hash_credential(credential_type: str, raw: str) -> str:
    """Hash a normalized credential (SHA-256, same primitive as codes).

    Args:
        credential_type: ``order_no`` or ``email``.
        raw: the user-supplied credential.

    Returns:
        str: 64-char hex digest. Never store or log the plaintext.
    """
    return hash_activation_code(normalize_credential(credential_type, raw))


def _fernet_key() -> bytes:
    """Derive the code-display Fernet key (same domain as code pool).

    Returns:
        bytes: urlsafe base64 key.
    """
    return derive_fernet_key(get_settings().secret_key)


def _derive_status(code: ActivationCode | None) -> SponsorLookupStatus:
    """Derive the lookup row status from the real code state.

    Args:
        code: the mapped activation code, or None for a placeholder.

    Returns:
        SponsorLookupStatus: unused / issued / redeemed.
    """
    if code is None:
        return SponsorLookupStatus.UNUSED
    if code.status == ActivationCodeStatus.USED or code.seats_left <= 0:
        return SponsorLookupStatus.REDEEMED
    return SponsorLookupStatus.ISSUED


async def sync_lookup_status_for_code(session: AsyncSession, code_id: uuid.UUID) -> None:
    """Sync every lookup row mapped to a code after its state changed.

    Args:
        session: database session (caller's transaction).
        code_id: the activation code that was redeemed/revoked/etc.
    """
    rows = (
        await session.execute(select(SponsorLookup).where(SponsorLookup.code_id == code_id))
    ).scalars().all()
    if not rows:
        return
    code = await session.get(ActivationCode, code_id)
    status = _derive_status(code)
    for row in rows:
        row.status = status
    await session.flush()


@dataclass(frozen=True)
class SponsorQueryResult:
    """Outcome of a self-service credential query.

    Attributes:
        found: whether a row matched the exact credential hash.
        status: unused / issued / redeemed (when found).
        code: plaintext activation code (issued only, decrypted for display).
        message: user-facing message for non-issued outcomes.
    """

    found: bool
    status: str | None
    code: str | None
    message: str | None


async def query_sponsor_code(
    session: AsyncSession,
    *,
    credential_type: str,
    credential: str,
    request_ip: str | None,
) -> SponsorQueryResult:
    """Exact-match self-service query (需求五).

    Args:
        session: database session.
        credential_type: configured credential kind (order_no | email).
        credential: the user-supplied credential (never logged in plaintext).
        request_ip: client address for the audit trail.

    Returns:
        SponsorQueryResult: found + status + code (issued only) + message.
    """
    digest = hash_credential(credential_type, credential)
    row = await session.scalar(
        select(SponsorLookup).where(
            SponsorLookup.credential_type == credential_type,
            SponsorLookup.credential_hash == digest,
        )
    )
    hit = row is not None
    # 留痕：只记类型 + 哈希前 8 位 + IP + 命中与否，绝不记明文。
    await write_audit(
        session,
        action=AuditAction.SPONSOR_LOOKUP,
        target_type="sponsor_lookup",
        target_id=digest[:8],
        ip=request_ip,
        detail={"credential_type": credential_type, "hit": hit},
    )
    if row is None:
        return SponsorQueryResult(found=False, status=None, code=None, message=NOT_FOUND_MSG)

    code: ActivationCode | None = None
    if row.code_id is not None:
        code = await session.get(ActivationCode, row.code_id)
    status = _derive_status(code)
    if row.status != status:
        row.status = status
        await session.flush()

    if status == SponsorLookupStatus.REDEEMED:
        return SponsorQueryResult(
            found=True, status=status.value, code=None, message=REDEEMED_MSG
        )
    if status == SponsorLookupStatus.UNUSED or code is None:
        return SponsorQueryResult(
            found=True, status=status.value, code=None, message=PENDING_MSG
        )
    if code.is_revoked or code.is_expired or code.is_locked:
        # 码不可兑换（吊销/过期/被在途订单锁定）：统一按待发放口径引导客服，
        # 不暴露具体原因，避免成为探测码状态的旁路。
        return SponsorQueryResult(
            found=True, status=status.value, code=None, message=PENDING_MSG
        )
    plaintext: str | None = None
    if code.code_encrypted:
        try:
            plaintext = decrypt_secret(code.code_encrypted, _fernet_key())
        except Exception:
            plaintext = None
    if plaintext is None:
        return SponsorQueryResult(
            found=True, status=status.value, code=None, message=PENDING_MSG
        )
    return SponsorQueryResult(found=True, status=status.value, code=plaintext, message=None)


async def create_entry(
    session: AsyncSession,
    *,
    credential_type: str,
    credential: str,
    code_id: uuid.UUID | None,
    source_note: str,
    actor_id: uuid.UUID | None,
) -> SponsorLookup:
    """Enter one credential -> code mapping (admin, 需求七.2).

    Args:
        session: database session.
        credential_type: order_no | email.
        credential: plaintext credential (hashed immediately, never stored).
        code_id: mapped activation code, or None for a placeholder slot.
        source_note: provenance note.
        actor_id: admin entering the row.

    Returns:
        SponsorLookup: the created row.

    Raises:
        BadRequest: unknown credential type or empty credential.
        Conflict: the credential is already mapped.
        NotFound: code_id given but no such code.
    """
    if credential_type not in {t.value for t in SponsorCredentialType}:
        raise BadRequest("凭据类型不合法", code=ErrorCode.BAD_REQUEST)
    normalized = normalize_credential(credential_type, credential)
    if not normalized:
        raise BadRequest("凭据不能为空", code=ErrorCode.BAD_REQUEST)
    digest = hash_credential(credential_type, credential)
    existing = await session.scalar(
        select(SponsorLookup).where(
            SponsorLookup.credential_type == credential_type,
            SponsorLookup.credential_hash == digest,
        )
    )
    if existing is not None:
        raise Conflict("该凭据已录入对照表", code=ErrorCode.CONFLICT)
    code: ActivationCode | None = None
    if code_id is not None:
        code = await session.get(ActivationCode, code_id)
        if code is None:
            raise NotFound("激活码不存在", code=ErrorCode.NOT_FOUND)
    row = SponsorLookup(
        credential_type=SponsorCredentialType(credential_type),
        credential_hash=digest,
        code_id=code_id,
        status=_derive_status(code),
        source_note=source_note[:500] or None,
        created_by=actor_id,
    )
    session.add(row)
    await session.flush()
    await write_audit(
        session,
        action=AuditAction.SPONSOR_IMPORT,
        actor_user_id=actor_id,
        target_type="sponsor_lookup",
        target_id=str(row.id),
        detail={
            "credential_type": credential_type,
            "hash_prefix": digest[:8],
            "has_code": code_id is not None,
        },
    )
    return row


async def import_entries(
    session: AsyncSession,
    *,
    rows: list[dict[str, str]],
    actor_id: uuid.UUID | None,
) -> dict[str, Any]:
    """Batch import CSV rows: 凭据类型,凭据,激活码或留空 (需求七.2).

    激活码列按明文码查哈希匹配既有码池行；查不到则该行报错跳过（不铸新码，
    发码权在码池管理）。重复凭据跳过并计数。

    Args:
        session: database session.
        rows: parsed CSV rows with keys credential_type / credential / code.
        actor_id: admin performing the import.

    Returns:
        dict[str, Any]: imported / skipped / errors counters + error details.
    """
    imported = 0
    skipped = 0
    errors: list[str] = []
    for index, item in enumerate(rows, start=1):
        ctype = (item.get("credential_type") or "").strip().lower()
        credential = item.get("credential") or ""
        raw_code = (item.get("code") or "").strip()
        try:
            code_id: uuid.UUID | None = None
            if raw_code:
                digest = hash_activation_code(raw_code)
                code = await session.scalar(
                    select(ActivationCode).where(ActivationCode.code_hash == digest)
                )
                if code is None:
                    errors.append(f"第{index}行：激活码不在码池中")
                    continue
                code_id = code.id
            await create_entry(
                session,
                credential_type=ctype,
                credential=credential,
                code_id=code_id,
                source_note="CSV 批量导入",
                actor_id=actor_id,
            )
            imported += 1
        except Conflict:
            skipped += 1
        except (BadRequest, NotFound) as exc:
            errors.append(f"第{index}行：{exc.msg}")
    return {"imported": imported, "skipped": skipped, "errors": errors}


async def list_entries(
    session: AsyncSession,
    *,
    page: int = 1,
    size: int = 20,
    status: str | None = None,
) -> dict[str, Any]:
    """Admin list: hash prefix only, never plaintext (需求七.2).

    Args:
        session: database session.
        page: 1-based page number.
        size: page size.
        status: optional status filter.

    Returns:
        dict[str, Any]: items + meta pagination.
    """
    from sqlalchemy import func

    where = []
    if status:
        where.append(SponsorLookup.status == status)
    total = int(
        await session.scalar(select(func.count()).select_from(SponsorLookup).where(*where)) or 0
    )
    rows = (
        await session.execute(
            select(SponsorLookup)
            .where(*where)
            .order_by(SponsorLookup.created_at.desc())
            .offset((page - 1) * size)
            .limit(size)
        )
    ).scalars().all()
    items = []
    for row in rows:
        code_prefix = None
        if row.code_id is not None:
            code = await session.get(ActivationCode, row.code_id)
            code_prefix = code.code_prefix if code is not None else None
        items.append(
            {
                "id": str(row.id),
                "credential_type": row.credential_type.value,
                "credential_hash_prefix": row.credential_hash[:8],
                "code_id": str(row.code_id) if row.code_id else None,
                "code_prefix": code_prefix,
                "status": row.status.value,
                "source_note": row.source_note,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
        )
    pages = max(1, -(-total // size))
    return {"items": items, "meta": {"page": page, "size": size, "total": total, "pages": pages}}


async def delete_entry(
    session: AsyncSession, *, entry_id: uuid.UUID, actor_id: uuid.UUID | None
) -> None:
    """Delete one mapping row (admin).

    Args:
        session: database session.
        entry_id: the row to delete.
        actor_id: admin performing the deletion.

    Raises:
        NotFound: no such row.
    """
    row = await session.get(SponsorLookup, entry_id)
    if row is None:
        raise NotFound("对照记录不存在", code=ErrorCode.NOT_FOUND)
    digest_prefix = row.credential_hash[:8]
    await session.delete(row)
    await session.flush()
    await write_audit(
        session,
        action=AuditAction.SPONSOR_DELETE,
        actor_user_id=actor_id,
        target_type="sponsor_lookup",
        target_id=str(entry_id),
        detail={"hash_prefix": digest_prefix},
    )


def _utcnow() -> datetime:
    """Current UTC instant (kept for symmetry with other services).

    Returns:
        datetime: timezone-aware UTC now.
    """
    return datetime.now(UTC)
