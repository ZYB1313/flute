"""低库存自动补货看门狗。

为什么需要这个文件
----------------
站主的诉求是「激活码少于 100 就自动补货」。这件事一旦做错，后果是**用户付了
钱却拿不到码**：管理员确认收款、`acquire_code` 发现池子空了，订单只能挂着。
所以这里要证明的不是「函数能生成码」，而是几条会在真实运营中出事的性质：

1. 库存充足时**一个码都不许多生成** —— 定时任务每 10 分钟跑一次，若判断写反
   或边界写错，一天能凭空多出上万张码，等于把付费内容白送。
2. 库存不足时补到**目标水位**，而不是补固定数量 —— 否则一次大促销把池子抽干
   后，补 20 张仍然不够，看门狗会一直补一直不够。
3. 只统计**支付池**（hupijiao 批次，历史前缀保留）里**可用**的码。站长手动为某个班级生成的
   console 批次码、以及已经绑定/吊销的码，都不该算进「还能卖多少」。
4. 补货必须**留审计**，否则站长看到库存莫名变多无从追溯。
5. 关掉开关时**什么都不做**，这是站长唯一的急停手段。

这些性质都依赖真实数据库计数，所以用 ``session`` 夹具（顺序断言，不涉及行锁）。
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.activation import ActivationCode
from app.models.enums import ActivationCodeStatus, CodeKind
from app.models.log import AuditLog
from app.services.code_pool_service import generate_pool, restock_pool_if_low

pytestmark = pytest.mark.asyncio


async def _available(session: AsyncSession) -> int:
    """支付池里当前可用的码数量。

    Args:
        session: 数据库会话。

    Returns:
        int: 可用码计数，只算支付池批次（历史前缀 hupijiao）。
    """
    return int(
        (
            await session.execute(
                select(func.count())
                .select_from(ActivationCode)
                .where(
                    ActivationCode.batch.startswith("hupijiao"),
                    ActivationCode.status == ActivationCodeStatus.AVAILABLE,
                )
            )
        ).scalar_one()
    )


async def test_does_not_generate_when_stock_is_healthy(session: AsyncSession) -> None:
    """库存高于阈值时，看门狗必须一个码都不生成。

    会因为这个改动而失败的实现：把 ``<`` 写成 ``<=`` 之外的任何反向判断，
    或者无条件补货。定时任务反复执行，这类错误会指数级放大。
    """
    await generate_pool(
        session, count=5, kind=CodeKind.FULL, expire_days=0, batch_prefix="hupijiao"
    )
    before = await _available(session)

    result = await restock_pool_if_low(session, threshold=3, target=10, enabled=True)

    assert result["generated"] == 0
    assert await _available(session) == before


async def test_restocks_up_to_target_not_a_fixed_amount(session: AsyncSession) -> None:
    """低于阈值时补到目标水位，而不是补一个固定数量。

    会因为这个改动而失败的实现：``count = target``（补满目标数量而非补差额）。
    池里已有 2 张、目标 10 张时，那样会补成 12 张。
    """
    await generate_pool(
        session, count=2, kind=CodeKind.FULL, expire_days=0, batch_prefix="hupijiao"
    )

    result = await restock_pool_if_low(session, threshold=5, target=10, enabled=True)

    assert result["generated"] == 8
    assert await _available(session) == 10


async def test_ignores_other_batches_when_counting(session: AsyncSession) -> None:
    """站长手动为班级生成的 console 批次码，不算进可售库存。

    会因为这个改动而失败的实现：统计时不加批次前缀过滤。那样站长给某个班
    发 200 张码后，支付池明明空了，看门狗却认为库存充足，买家付款拿不到码。
    """
    await generate_pool(
        session, count=20, kind=CodeKind.FULL, expire_days=0, batch_prefix="console"
    )

    result = await restock_pool_if_low(session, threshold=5, target=6, enabled=True)

    assert result["generated"] == 6
    assert await _available(session) == 6


async def test_disabled_switch_generates_nothing(session: AsyncSession) -> None:
    """开关关闭时完全不动作，这是站长的急停手段。

    会因为这个改动而失败的实现：把 enabled 判断放在生成之后，或压根不读它。
    """
    result = await restock_pool_if_low(session, threshold=100, target=200, enabled=False)

    assert result["generated"] == 0
    assert await _available(session) == 0


async def test_restock_writes_audit_trail(session: AsyncSession) -> None:
    """自动补货必须留审计，否则库存凭空变多无法追溯。

    会因为这个改动而失败的实现：生成后不调 write_audit。
    """
    await restock_pool_if_low(session, threshold=5, target=7, enabled=True)
    await session.flush()

    actions = (
        (
            await session.execute(
                select(AuditLog.action).where(AuditLog.action == "code_auto_restock")
            )
        )
        .scalars()
        .all()
    )
    assert len(actions) == 1
