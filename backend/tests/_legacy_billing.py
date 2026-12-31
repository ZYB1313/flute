"""v4.6.0 起计费默认是「按 30% 利润率自动定价 + 每天 2 道免费」.

v3.x 的计费用例钉的是旧的扣费路径（手动价 170 / 130、手写 45、没有每日免费）。
这些路径在「手动定价」模式下原样保留，所以旧用例在每条用例开始前切回手动定价、关掉每日免费；
新默认由 ``test_solve_v460.py`` 覆盖。
"""

from __future__ import annotations

from typing import Any

from app.services.config_service import set_config


async def use_legacy_billing(factory: Any) -> None:
    """把当前测试库切回 v3.x 计费：手动定价、没有每日免费."""
    async with factory() as session:
        await set_config(session, "solve_pricing_mode", "manual")
        await set_config(session, "solve_daily_free", 0)
        await session.commit()
