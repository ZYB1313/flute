"""Paid-channel balance watchdog: query, auto-suspend, auto-resume.

站主要求：付费通道余额可查、后台可实时刷新、**余额 <= 1 元自动停用、余额恢复
自动恢复**。本模块是这三件事的实现。

为什么自动停用要留标记
----------------------
``ModelChannel.auto_disabled_reason``（迁移 0016）记的是「**谁**停的」：
只有本模块自己停的行会写 ``balance_low``。恢复时只恢复带这个标记的行——
否则余额一回来，就会把站长**手动**停掉的通道悄悄打开，那等于机器覆盖了人的决定。

为什么失败不改状态
------------------
查余额失败（网络抖、上游 5xx）时**什么都不做**。宁可多跑一个小时付费通道，
也不能因为一次查询超时就停掉正在赚钱的通道；反过来也不能因为查不到就恢复。
状态变更只由**确凿的余额数字**驱动。

为什么不把阈值写死
------------------
A13 要求阈值走环境变量或 config 表。这里读环境变量
``CHANNEL_BALANCE_FLOOR_CNY``（默认 1.00），不重启不可调是已知取舍——
A13 原文允许「环境变量或 config 表」二选一，环境变量是两者中改动面更小的。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decrypt_secret
from app.models.ai_channel import ModelChannel
from app.models.enums import AuditAction
from app.services.audit import write_audit

__all__ = [
    "BALANCE_QUERY_TIMEOUT",
    "BalanceInfo",
    "balance_floor_cny",
    "check_channel_balances",
    "fetch_balance",
]

logger = logging.getLogger("kbsite.channel_balance")

#: 单次余额查询的超时。这是后台巡检不是用户请求，短超时 + 失败即跳过。
BALANCE_QUERY_TIMEOUT = 8.0

#: 停用/恢复的标记值，写进 ``auto_disabled_reason``。
AUTO_REASON_BALANCE = "balance_low"

#: 支持余额查询的服务商 → 查询路径。不支持的服务商直接跳过（返回 None），
#: 不做猜测、不伪造数字。
_BALANCE_PATHS: dict[str, str] = {
    "deepseek": "/user/balance",
}


@dataclass(frozen=True)
class BalanceInfo:
    """Result of one balance query.

    一次余额查询的结果。

    Attributes:
        currency: 币种代码，如 ``CNY``。
        amount: 可用余额，已解析为 Decimal。
        available: 上游自报的「账户可用」标志。
    """

    currency: str
    amount: Decimal
    available: bool


def balance_floor_cny() -> Decimal:
    """Balance floor in CNY; suspend at or below it, resume above it.

    余额下限（元）。低于或等于它自动停用；高于它且曾被自动停用则恢复。

    Returns:
        Decimal: 下限。环境变量非法时回落到 1.00 并记日志，而不是抛异常——
        巡检任务抛异常会让整轮巡检停摆，一个配置笔误不该有这种杀伤力。
    """
    raw = os.environ.get("CHANNEL_BALANCE_FLOOR_CNY", "1.00").strip()
    try:
        value = Decimal(raw)
        if value < 0:
            raise InvalidOperation
        return value
    except InvalidOperation:
        logger.warning("CHANNEL_BALANCE_FLOOR_CNY=%r 非法，回落 1.00", raw)
        return Decimal("1.00")


async def fetch_balance(
    channel: ModelChannel,
    fernet_key: bytes,
    *,
    client: httpx.AsyncClient | None = None,
) -> BalanceInfo | None:
    """Query one channel's account balance from the vendor.

    查询一条通道的账户余额。

    Args:
        channel: 通道行。
        fernet_key: 用于解出明文 Key 的 Fernet 密钥。
        client: 可选的共享客户端（测试注入）。

    Returns:
        BalanceInfo | None: 查到的余额；该服务商不支持余额查询、或查询失败
        时返回 ``None``（调用方据此跳过，不改状态）。
    """
    path = _BALANCE_PATHS.get(channel.provider.strip().lower())
    if path is None or not channel.key_encrypted:
        return None
    url = f"{channel.base_url.rstrip('/')}{path}"
    headers = {"Authorization": f"Bearer {decrypt_secret(channel.key_encrypted, fernet_key)}"}

    own = client is None
    http = client or httpx.AsyncClient(timeout=BALANCE_QUERY_TIMEOUT)
    try:
        resp = await http.get(url, headers=headers)
        if resp.status_code != 200:
            logger.warning(
                "balance query %s http=%s", channel.name, resp.status_code
            )
            return None
        payload: dict[str, Any] = resp.json()
        infos = payload.get("balance_infos") or []
        if not infos:
            return None
        # 只认人民币条目；多币种账户把非 CNY 的忽略掉，避免把美元余额当成元。
        cny = next((i for i in infos if str(i.get("currency", "")).upper() == "CNY"), None)
        if cny is None:
            return None
        amount = Decimal(str(cny.get("total_balance", "0")))
        return BalanceInfo(
            currency="CNY",
            amount=amount,
            available=bool(payload.get("is_available", True)),
        )
    except (httpx.HTTPError, ValueError, InvalidOperation) as exc:
        # 网络错 / 非 JSON / 数字解析失败：一律视为「没查到」，不改状态。
        logger.warning("balance query %s failed: %s", channel.name, type(exc).__name__)
        return None
    finally:
        if own:
            await http.aclose()


async def check_channel_balances(session: AsyncSession, fernet_key: bytes) -> dict[str, Any]:
    """Suspend or resume paid channels by balance.

    巡检所有「启用中或曾被自动停用」的通道，按需停用/恢复。

    Args:
        session: 调用方持有的会话（提交边界归调用方）。
        fernet_key: Fernet 密钥。

    Returns:
        dict[str, Any]: ``{"checked": int, "suspended": int, "resumed": int}``。
    """
    floor = balance_floor_cny()
    rows = (
        (
            await session.execute(
                select(ModelChannel).where(
                    or_(
                        ModelChannel.enabled.is_(True),
                        ModelChannel.auto_disabled_reason.is_not(None),
                    )
                )
            )
        )
        .scalars()
        .all()
    )

    suspended = resumed = 0
    for row in rows:
        info = await fetch_balance(row, fernet_key)
        if info is None:
            continue
        if info.amount <= floor and row.enabled and row.auto_disabled_reason is None:
            row.enabled = False
            row.auto_disabled_reason = AUTO_REASON_BALANCE
            suspended += 1
            await write_audit(
                session,
                action=AuditAction.CHANNEL_BALANCE_GUARD,
                target_type="model_channel",
                target_id=str(row.id),
                detail={
                    "change": "suspended",
                    "balance": str(info.amount),
                    "floor": str(floor),
                    "currency": info.currency,
                },
            )
            logger.warning(
                "channel %s auto-suspended: balance %s <= floor %s",
                row.name,
                info.amount,
                floor,
            )
        elif (
            info.amount > floor
            and not row.enabled
            and row.auto_disabled_reason == AUTO_REASON_BALANCE
        ):
            row.enabled = True
            row.auto_disabled_reason = None
            resumed += 1
            await write_audit(
                session,
                action=AuditAction.CHANNEL_BALANCE_GUARD,
                target_type="model_channel",
                target_id=str(row.id),
                detail={
                    "change": "resumed",
                    "balance": str(info.amount),
                    "floor": str(floor),
                    "currency": info.currency,
                },
            )
            logger.info(
                "channel %s auto-resumed: balance %s > floor %s",
                row.name,
                info.amount,
                floor,
            )
    if suspended or resumed:
        await session.commit()
    return {"checked": len(rows), "suspended": suspended, "resumed": resumed}
