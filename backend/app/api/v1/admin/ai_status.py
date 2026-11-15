"""Read-only AI gateway status for the console (I16 channels, I18 monitoring, gate 1).

为什么端点自己查库，而不是问网关要通道列表
-------------------------------------
I16 的表格要显示**全部**通道，包括停用的与还没配 Key 的 —— 运营必须能看到自己刚
停用的那条，也必须能确认新加的通道到底有没有被识别，否则「启停」就成了单向门。
而网关的 loader 恰恰会**跳过** disabled 与空 Key 的行（那是路由的正确行为，见
:mod:`app.services.ai_gateway.wiring`）。两者要的不是同一份数据，所以这里直接查
``model_channels`` 全表，再向网关要运行时状态去合并。

运行时状态为什么不在数据库里
------------------------
A3 的熔断状态活在**进程内**（单 worker，见 PROJECT_OVERVIEW §2）：连续失败计数、
失败率窗口、试探名额租约都是内存态。``model_channels.health_score`` 与
``cooldown_until`` 只是**镜像**，供跨进程读取。所以「当前是否 Open、冷却还剩几秒」
只能问熔断器本人，查库会读到滞后的镜像。

反过来，``success_count`` / ``fail_count`` 是数据库列（累计值），这里就如实读列，
不去问熔断器 —— 熔断器的窗口只有 60s（A3），拿它当累计数会少算。

I16 与 C7 的冲突，以及本模块的裁决
--------------------------------
I16 把 ``base_url`` 列为展示列之一；C7 是硬约束：「API Key 加密入库、后台鉴权访问、
**前端永不出现 Key 与 base_url**」；I20 进一步说后台「永远看不到」的内容包括路由与
降级规则。三者不能同时满足。

裁决：**不返回 ``base_url``**。理由是 C7 用的是「永不」这种绝对措辞，且它属于安全
约束；I16 的列表是界面描述，属于功能清单。安全约束优先于展示需求。

Key 同理，但 I16 要求的「掩码（形如 ``sk-****abcd``）」需要明文的前后缀才能拼，而
拼掩码就得先解密 —— 为了显示而解密一次 Key，等于在后台进程里多一处明文暴露面。
本阶段改为返回 ``key_configured`` 布尔（配了没有），把掩码留给 I 组做「改 Key」
表单时一并实现（那里本来就要处理明文的一瞬）。这条已写进假设清单。

为什么塑形逻辑是纯函数
------------------
端点本体只有三行（查库 → 调函数 → 包 ``ok()``），没有逻辑可测；真正的逻辑（合并
运行时态、剔除敏感字段）全在 :func:`describe_status` 里，而它不需要数据库也不需要
HTTP，能直接测 —— 包括「整个 payload 的 JSON 里不得出现 Key 与 base_url」这种
必须对**最终输出**做的断言。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter
from sqlalchemy import select

from app.api.deps import CurrentAdmin
from app.core.deps import DbSession
from app.models.ai_channel import ModelChannel
from app.schemas.common import ok
from app.services.ai_gateway.routing import channel_is_configured

__all__ = ["describe_status", "router"]

logger = logging.getLogger("kbsite.api.admin.ai_status")

router = APIRouter(prefix="/ai", tags=["admin-ai"])


def describe_status(
    channels: list[ModelChannel],
    gateway: Any,
    *,
    global_valve: int,
    now: float,
) -> dict[str, Any]:
    """Merge channel rows with live gateway state into the shape the console renders.

    Args:
        channels: **全部**通道行（含停用与未配 Key 的），见模块 docstring。
        gateway: 网关单例，用来读熔断器、降级态与告警。
        global_valve: A5 的动态全局阀（各 enabled 通道槽位之和）。由调用方传入而
            不是在这里重算：算它需要槽位与降级态，网关已经算过一次了。
        now: 当前时刻（单调秒），用来算冷却剩余。**由调用方给定**，否则这个函数
            就没法测（冷却剩余依赖时刻，靠真实时钟只能 sleep 着赌）。

    Returns:
        dict[str, Any]: ``{degraded, alerts, global_valve, channels}``。
        ``channels`` 每项只含 I16 的展示列与运行时健康态，**绝不含** Key 与
        base_url（C7）。
    """
    rows: list[dict[str, Any]] = []
    for channel in channels:
        breaker = gateway.breaker_for(channel.id)
        if breaker is None:
            # 还没跑过任何请求的通道：显示为 Closed / 0 失败，健康分取库里的镜像值。
            # 不能显示成 Open —— 那会让运营以为刚加的通道是坏的。
            state = "closed"
            success_count = 0
            fail_count = 0
            rate_limited = 0
            health = channel.health_score
            cooldown = 0.0
        else:
            state = breaker.state.value
            # 读熔断器的**活动窗口**计数，不读 ``channel.fail_count`` 列。理由有两条：
            #
            # 1. 门禁 1 要「Key 填错后后台**实时**可见失败计数」。DB 列是累计镜像，
            #    由 Celery 每小时落库（本阶段未接），所以刚发生的失败它还没反映；
            #    熔断器窗口是每次交互即时更新的，才是「实时」。
            # 2. 目前**没有任何代码**写那两列（grep 确认过），读它只会拿到瞬态实例的
            #    None 或库里的 0，让后台永远显示「0 失败」—— 门禁 1 直接失败。
            #
            # 窗口只有 60s（A3），所以这是「最近一分钟的成败」，不是历史累计。I16
            # 关心的是「这条通道现在稳不稳」，正好是窗口语义。历史累计留给 task 7
            # 落库后再加一列展示。
            success_count = breaker.success_count
            fail_count = breaker.failure_count
            rate_limited = breaker.rate_limited_count
            health = breaker.health_score
            cooldown = breaker.cooldown_remaining(now=now)

        rows.append(
            {
                # I16 的展示列。
                "id": str(channel.id),
                "name": channel.name,
                "provider": channel.provider,
                "model": channel.model,
                "weight": channel.weight,
                "enabled": channel.enabled,
                "upstream_max_concurrency": channel.upstream_max_concurrency,
                "upstream_max_rpm": channel.upstream_max_rpm,
                "upstream_max_tpm": channel.upstream_max_tpm,
                # 成功/失败都来自熔断器窗口（实时），不是 DB 累计列 —— 理由见上面
                # 的注释块。task 7 落库接通后，可再并列展示历史累计值。
                "success_count": success_count,
                "fail_count": fail_count,
                # 运行时健康态（A3 / A8 / I16 的「冷却剩余」）。
                "state": state,
                "health_score": health,
                "cooldown_remaining_seconds": round(cooldown, 1),
                "rate_limited_count": rate_limited,
                # A8 的降档建议：只写日志是不够的（J3 的日志按天切、gzip、留 14 天，
                # 运营不会去翻），I16 必须显示「建议改成多少」运营才知道动哪个数。
                "suggested_upstream_concurrency": gateway.suggested_concurrency(channel),
                # 「这条现在能不能用」。运营改完 Key 后要能立刻确认，否则只能靠发
                # 一次真实请求去试 —— 而那正是 P1-1 交接文档警告的「空 Key 请求会把
                # 自己熔断」的路径。判定复用路由层的同一个函数，避免两处定义漂移。
                "usable": channel_is_configured(channel),
                # 只说配了没有，不给掩码：拼掩码需要明文，见模块 docstring。
                "key_configured": bool((channel.key_encrypted or "").strip()),
                # 刻意**不含** base_url 与 key_encrypted（C7）。
            }
        )

    return {
        # A12：Redis 不可用时降级接管，后台要能看见（I18 的「内存降级是否生效」同类）。
        "degraded": bool(gateway.degraded),
        # I18 的告警历史列表：时间、触发条件、当前是否恢复 —— 三列一一对应。
        "alerts": [
            {
                "reason": alert.reason,
                "raised_at": alert.raised_at,
                "recovered": alert.recovered,
            }
            for alert in gateway.alerts
        ],
        # I18 的「AI 有效并发上限当前值」。A5 说它是动态算的，所以运营必须能看到
        # 当前算出来是多少，否则「加一行通道自动放宽」无从验证。
        "global_valve": global_valve,
        "channels": rows,
    }


@router.get("/status")
async def ai_status(current: CurrentAdmin, db: DbSession) -> dict[str, Any]:
    """Read-only AI gateway status (I16 / I18).

    Args:
        current: 管理员身份。由 ``CurrentAdmin`` 与 ``AdminRoleGuardMiddleware``
            双重把关（I7/I8）：中间件按 ``/api/v1/admin/*`` 前缀强制校验 role，
            ``CurrentAdmin`` 再查一次库确认 role 没被降级。
        db: 请求作用域的会话。**这里可以用请求会话** —— 本端点是一次性查询后返回
            JSON，不是流式响应，不存在 ``admin/audit.py`` 那种「依赖已关闭而响应
            还在发」的问题。

    Returns:
        dict[str, Any]: 标准 ``ok`` 信封。
    """
    # 延迟 import：ai 模块 import 了 gateway，gateway 又 import 了 routing，
    # 在模块顶层互相 import 会形成加载期循环。
    from app.api.v1.ai import get_gateway

    gateway = get_gateway()

    # 全表，不过滤：理由见模块 docstring（I16 要显示停用与未配 Key 的通道）。
    result = await db.execute(select(ModelChannel).order_by(ModelChannel.created_at))
    rows = result.scalars().all()

    return ok(
        describe_status(
            list(rows),
            gateway,
            global_valve=await gateway.global_valve(),
            now=time.monotonic(),
        )
    )
