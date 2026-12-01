"""Admin sponsor-lookup management endpoints (v1.9, 需求七.2).

对照表增删查、批量导入（CSV：凭据类型,凭据,激活码或留空）、发放状态一览。
凭据明文只在录入时可见（请求体），列表只展示哈希前 8 位；存储与日志均不
出现明文。全部端点 CurrentAdmin。
"""

from __future__ import annotations

import csv
import io
import uuid
from typing import Any

from fastapi import APIRouter, Query, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession, parse_uuid_param
from app.core.errors import BadRequest, ErrorCode
from app.schemas.common import ok
from app.services import sponsor_service

__all__ = ["router"]

router = APIRouter(prefix="/sponsor-lookup", tags=["admin-sponsor"])


class SponsorEntryIn(BaseModel):
    """Manual entry payload (plaintext credential visible only here).

    Attributes:
        credential_type: order_no | email.
        credential: the plaintext credential (hashed immediately).
        code: activation code plaintext, or empty for a placeholder slot.
        source_note: provenance note.
    """

    model_config = ConfigDict(extra="forbid")
    credential_type: str = Field(min_length=1, max_length=16)
    credential: str = Field(min_length=1, max_length=320)
    code: str = Field(default="", max_length=64)
    source_note: str = Field(default="", max_length=500)


@router.get("")
async def list_entries(
    session: DbSession,
    current: CurrentAdmin,
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
    status: str = Query(default=""),
) -> dict[str, Any]:
    """List mapping rows (hash prefix only, never plaintext).

    Args:
        session: request-scoped database session.
        current: authenticated admin principal.
        page: 1-based page number.
        size: rows per page.
        status: optional status filter (unused/issued/redeemed).

    Returns:
        dict[str, Any]: items + meta.
    """
    data = await sponsor_service.list_entries(session, page=page, size=size, status=status or None)
    return ok(data)


@router.post("")
async def create_entry(
    payload: SponsorEntryIn,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Enter one credential -> code mapping by hand.

    Args:
        payload: credential type, plaintext credential, optional code.
        request: the incoming request.
        session: request-scoped database session.
        current: authenticated admin principal.

    Returns:
        dict[str, Any]: the created row id and derived status.
    """
    from sqlalchemy import select

    from app.core.security import hash_activation_code
    from app.models.activation import ActivationCode

    code_id: uuid.UUID | None = None
    if payload.code.strip():
        digest = hash_activation_code(payload.code)
        code = await session.scalar(
            select(ActivationCode).where(ActivationCode.code_hash == digest)
        )
        if code is None:
            raise BadRequest("激活码不在码池中，请先在激活码批次页生成", code=ErrorCode.NOT_FOUND)
        code_id = code.id
    row = await sponsor_service.create_entry(
        session,
        credential_type=payload.credential_type.strip().lower(),
        credential=payload.credential,
        code_id=code_id,
        source_note=payload.source_note,
        actor_id=current.user.id,
    )
    return ok({"id": str(row.id), "status": row.status.value})


@router.post("/import")
async def import_csv(
    file: UploadFile,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Batch import CSV: 凭据类型,凭据,激活码或留空.

    Args:
        file: the uploaded CSV (UTF-8, header row optional).
        request: the incoming request.
        session: request-scoped database session.
        current: authenticated admin principal.

    Returns:
        dict[str, Any]: imported / skipped / errors counters.
    """
    raw = await file.read()
    if len(raw) > 2 * 1024 * 1024:
        raise BadRequest("CSV 文件过大（上限 2MB）", code=ErrorCode.PAYLOAD_TOO_LARGE)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise BadRequest("CSV 需为 UTF-8 编码", code=ErrorCode.BAD_REQUEST) from exc
    rows: list[dict[str, str]] = []
    reader = csv.reader(io.StringIO(text))
    for line_no, parts in enumerate(reader, start=1):
        if not parts or all(not p.strip() for p in parts):
            continue
        if line_no == 1 and parts[0].strip().lower() in {"credential_type", "凭据类型"}:
            continue  # header
        if len(parts) < 2:
            continue
        rows.append(
            {
                "credential_type": parts[0].strip(),
                "credential": parts[1].strip(),
                "code": parts[2].strip() if len(parts) > 2 else "",
            }
        )
    result = await sponsor_service.import_entries(session, rows=rows, actor_id=current.user.id)
    return ok(result)


@router.delete("/{entry_id}")
async def delete_entry(
    entry_id: str,
    request: Request,
    session: DbSession,
    current: CurrentAdmin,
) -> dict[str, Any]:
    """Delete one mapping row.

    Args:
        entry_id: UUID of the row.
        request: the incoming request.
        session: request-scoped database session.
        current: authenticated admin principal.

    Returns:
        dict[str, Any]: deletion confirmation.
    """
    uid = parse_uuid_param(entry_id, what="entry_id")
    await sponsor_service.delete_entry(session, entry_id=uid, actor_id=current.user.id)
    return ok({"id": entry_id, "deleted": True})
