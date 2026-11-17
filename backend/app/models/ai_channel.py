"""AI 上游通道注册表与用量聚合表（C1 / A4 / A5 / A6）。

两张表分工明确：

* ``ModelChannel`` 是**能力与状态的登记处** —— 每个上游 Key 一行，记录上游真实
  能力（A4）、我们自设的额度、以及熔断器（A3）需要的健康分与冷却时刻。
* ``ChannelUsage`` 是**按天聚合的只读账本** —— 天 × 通道 × model 一行，由 Celery
  每小时落库（C1），供 I16 的用量表与 J9 的告警读取。

为什么能力字段与自设额度字段要分成两组
--------------------------------------
C1 同时列了 ``qps_limit / rpm_limit / tpm_limit`` 和 ``upstream_max_concurrency /
upstream_max_rpm / upstream_max_tpm``，看着重复，实际是两件事：

* ``upstream_max_*`` 是**上游的真实能力**（A4 称之为「上游真实能力字段」）。它是
  客观事实，来自官方文档或控制台实测，A6 的三维滑动窗口预判就是拿它做比较基准。
* ``*_limit`` 是**我们自己愿意用到的额度**，可以低于上游能力（例如给某条通道限
  流以免吃满免费额度）。允许为空，空即「直接用 ``upstream_max_*`` 扣掉 A6 要求
  的 20% 余量」。

分成两组的好处是：改自设额度不会污染「上游到底能给多少」这个事实记录，A8 的自动
降档也只需要改 ``upstream_max_*`` 而不会与运营手工设的额度打架。

为什么同一 model 允许多行
------------------------
A13 要求通道表按多通道多 Key 设计，C1 明说「同一 model 允许多行（多 Key 轮询）」。
所以 ``model`` 上**没有**唯一约束，唯一的是 ``name``（运营在 I16 的表里靠它认行）。
注意免费模型的并发是按账号（实名主体）算的，不是按 Key 算的 —— 同一账号建 10 个
Key 不会涨并发（PROJECT_OVERVIEW §6）。所以多行的意义是「多个账号」或「付费+免费
混用」，而不是「同账号多 Key 提并发」。这一点在网关阶段做路由时必须记住。

密钥纪律（C7）
--------------
``key_encrypted`` 存的是 Fernet 密文，用 :func:`app.core.security.encrypt_secret`
配合 :func:`app.core.security.derive_fernet_key` 生成，与既有 afdian / TOTP 密钥
同一套机制。明文 Key 只在 I16「改 Key」表单提交的一瞬间存在，永不落库、永不进
前端、永不进迁移脚本 —— 所以下面 A4 的种子数据里 ``key_encrypted`` 是空串，由
运营在后台填入。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import BigIntPk, Guid

__all__ = ["ChannelUsage", "ModelChannel"]

# A4 的初始两行数据**不在这里定义**，只写在迁移脚本 0010 里。
#
# 这不是偷懒，而是「迁移是冻结文本」原则的直接后果：迁移一旦执行过，它描述的
# 就是历史事实，之后改代码不得改变已执行的迁移行为。如果种子数据放这里被迁移
# import，那么有人把本文件里的 30 改成 300，一个已经上线的库在下次 upgrade 时
# 会读到不同的值（而 down/up 循环会产生与首次部署不一致的 schema）—— 这种漂移
# 只在「重建库」时暴露，正是最难查的一类。
#
# 单一事实来源是迁移脚本本身；tests/test_stage_p1_1_tables.py 直接断言迁移产物
# 里的数值为 1 与 30，所以写错会立刻被测出来。


class ModelChannel(UUIDPkMixin, TimestampMixin, Base):
    """一条上游模型通道（一个 Key 一行）。

    Attributes:
        name: 运营在 I16 表里认行用的名字，唯一。
        provider: 供应商标识，如 ``zhipu``。多供应商时用于分组展示。
        model: 上游 API 的模型标识，如 ``glm-4.7-flash``。**不唯一** —— A13 与
            C1 都要求同一 model 可以有多行（多 Key / 多账号轮询）。A11 的路由
            策略就是按这个值匹配「费曼与命题优先谁、普通问答优先谁」。
        base_url: 上游 API 根地址。C7 要求前端永不出现 base_url，所以它只存在于
            后端与本表；I16 的表单里也不回显完整值。
        key_encrypted: Fernet 密文形式的 API Key（C7）。空串表示尚未配置 —— 网关
            选通道时必须跳过 ``key_encrypted`` 为空的行，否则会拿空 Key 去请求并
            把失败记进熔断率。
        qps_limit: 我们自设的每秒请求上限。``None`` 表示不自设，直接用
            ``upstream_max_concurrency`` 扣 A6 的 20% 余量。
        rpm_limit: 我们自设的每分钟请求上限，语义同上。
        tpm_limit: 我们自设的每分钟 token 上限，语义同上。
        upstream_max_concurrency: **上游真实并发能力**（A4）。A5 的每通道并发槽
            = ``min(upstream_max_concurrency × 0.8, 按 weight 分配的额度)``，取整
            且下限 1；A6 对 1 并发的通道，「在途数 >= 1」即为拒绝条件 —— 第 2 个
            请求根本不发给上游，从根源消灭 429。
        upstream_max_rpm: 上游真实的每分钟请求上限（A4 / A6 第二维）。
        upstream_max_tpm: 上游真实的每分钟 token 上限（A4 / A6 第三维）。
        weight: 多通道分配额度时的权重（A5）。同 model 多行时决定各自分到多少。
        enabled: 启停开关，I16 三个可操作项之一。**A5 的全局阀 = 所有 enabled
            通道槽位之和**，所以关掉一行会自动收紧全局阀、加一行自动放宽。
        health_score: 熔断器的健康分（A3），0-100。
        cooldown_until: 熔断 Open 状态的冷却截止时刻（A3）。``None`` 表示未熔断。
            Half-Open 只放 1 个试探请求，冷却按指数退避加倍并加随机 jitter。
        success_count: 累计成功次数，用于 I16 展示与失败率计算。
        fail_count: 累计失败次数。A7 要求本地预判拦下的记为 queued，**不计入这里**，
            否则自己的限流会触发自己的熔断。
        usage: 该通道的按天用量行。
    """

    __tablename__ = "model_channels"
    __table_args__ = (
        UniqueConstraint("name", name="uq_model_channels_name"),
        # A11 的路由查询：按 model 找 enabled 通道，再按 weight 与 health_score
        # 排序挑一条。这是网关每次请求都要走的热路径，必须有索引，否则每次提问
        # 都全表扫描（表虽小，但每请求一次、单 worker、2GB 内存的机器上不划算）。
        Index("ix_model_channels_model_enabled", "model", "enabled"),
        {"comment": "上游 AI 模型通道注册表（每 Key 一行）"},
    )

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    provider: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    base_url: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    key_encrypted: Mapped[str] = mapped_column(String(1000), nullable=False, default="")

    qps_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rpm_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tpm_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # A4 的三个上游真实能力字段。nullable=False 是有意的：A4 明令「禁止留空或猜
    # 大值」，可空就等于允许留空，那 A5 的 min() 与 A6 的三维预判都会拿到 None 而
    # 静默退化成「不限制」—— 那正是 429 的来源。缺数据时应该在迁移里报错，而不是
    # 让网关裸奔。
    upstream_max_concurrency: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    upstream_max_rpm: Mapped[int] = mapped_column(
        Integer, nullable=False, default=60, server_default=text("60")
    )
    upstream_max_tpm: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100000, server_default=text("100000")
    )

    weight: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    #: 免费 / 付费分类（站主要求：接入 API 时分免费模型/付费模型）。
    #:
    #: 普通字符串而非枚举：``provider`` 同款做法，取值合法性在 API 层用
    #: ``Literal["free", "paid"]`` 把关，避免枚举 CHECK 与迁移一致性门禁的纠缠。
    #: 路由按它分配：免费有空位走免费；免费全满载、付费有空位时付费提前。
    #: 既有行升级后由 server_default 落 'free'，行为与升级前完全一致。
    tier: Mapped[str] = mapped_column(
        String(8), nullable=False, default="free", server_default=text("'free'")
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    #: Why the balance watchdog disabled this row (``balance_low``), or NULL.
    #:
    #: Without this marker the guard cannot distinguish "I stopped this because
    #: the prepaid balance ran out" from "an operator stopped it on purpose",
    #: and resuming on balance recovery would silently undo a human decision.
    #: An operator disabling a channel clears nothing here; the guard only ever
    #: resumes rows whose marker it set itself.
    auto_disabled_reason: Mapped[str | None] = mapped_column(
        String(60), nullable=True
    )
    health_score: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default=text("100")
    )
    cooldown_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    success_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    fail_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )

    usage: Mapped[list[ChannelUsage]] = relationship(
        "ChannelUsage",
        back_populates="channel",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    def __repr__(self) -> str:
        """返回日志安全的表示。

        Returns:
            str: 名称、model 与上游并发。**绝不含 Key 与 base_url**（C7 要求
            前端永不出现，日志同理 —— 日志会被 J3 轮转落盘并可能被导出）。
        """
        return (
            f"<ModelChannel {self.name} model={self.model} "
            f"upstream_conc={self.upstream_max_concurrency} enabled={self.enabled}>"
        )


class ChannelUsage(Base):
    """按天 × 通道 × model 的用量聚合（C1）。

    由 Celery 每小时落库（C1），所以是 **upsert** 语义：同一天同一通道同一 model
    只有一行，每次把增量累加进去。这正是唯一约束 ``(date, channel_id, model)``
    存在的原因 —— 没有它，任务重跑一次（I12 的断点续跑语义允许重跑）就会插入
    重复行，I16 的用量表数字翻倍，J9 的「429 率 > 10%」告警基于错数据触发。

    ``requests_queued`` 必须独立成列（C1 加粗强调）：A7 规定本地预判拦下的记为
    queued，**不计入失败率、不触发熔断**。如果排队数与失败数混在一列，自己的限流
    就会污染自己的熔断率，网关会在流量高峰把自己关掉。这个区分必须在表结构层面
    就无法混淆，而不能靠服务层记得别加错列。

    Attributes:
        id: 自增主键。用 BIGSERIAL 而非 UUID：本表是高写入的纯聚合账本，从不被
            前端按 id 寻址，整数主键更省索引空间（40GB 磁盘、J10 的预算）。
        date: 聚合所属的自然日。
        channel_id: 通道。``CASCADE`` 删除 —— 通道行被删时它的用量已无归属，
            且 I16 不提供删除通道的操作，所以这条路径实际不会触发。
        model: 冗余存一份 model 名。通道改名或换 Key 后，历史用量仍要能按 model
            聚合（I16 的用量表是按天展示成功/429/失败/queued/tokens/首字 P95）。
        requests_ok: 成功请求数。
        requests_429: 上游返回 429 的次数。J9 的告警算的就是它与总请求数的比值。
        requests_fail: 其它失败次数（5xx / 超时 / 连接失败，A9 的可重试错误）。
        requests_queued: 被本地预判拦下进队列的次数（A7）。**不计入失败率**。
        tokens_in: 输入 token 数。C7 要求一律取响应体 ``usage``，禁止自估。
        tokens_out: 输出 token 数，同上。
        p95_first_token_ms: 首字节耗时 P95（A2 的首字超时是 6s，I18 要展示这个数）。
        avg_latency_ms: 平均总耗时。
        created_at: 本行首次插入时刻。
        updated_at: 本行最近一次被 Celery 累加的时刻，用于排查「统计任务是否在跑」。
    """

    __tablename__ = "channel_usage"
    __table_args__ = (
        # 幂等 upsert 的依据。三列全在里面，缺一不可：少了 model 就无法区分同一
        # 通道跑过的不同模型，少了 date 就会把不同天的量累到一行。
        UniqueConstraint("date", "channel_id", "model", name="uq_channel_usage_date_channel_model"),
        # I16 的用量表按日期筛选、按天倒序展示。
        Index("ix_channel_usage_date", "date"),
        Index("ix_channel_usage_channel_date", "channel_id", "date"),
        {"comment": "AI 通道按天用量聚合（Celery 每小时落库）"},
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True, autoincrement=True)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    channel_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("model_channels.id", ondelete="CASCADE"),
        nullable=False,
    )
    model: Mapped[str] = mapped_column(String(120), nullable=False, default="")

    requests_ok: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    requests_429: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    requests_fail: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    requests_queued: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    tokens_in: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    tokens_out: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    p95_first_token_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    avg_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )

    channel: Mapped[ModelChannel] = relationship("ModelChannel", back_populates="usage")

    def __repr__(self) -> str:
        """返回紧凑表示。

        Returns:
            str: 日期、通道与成功/429/queued 三个关键计数。
        """
        return (
            f"<ChannelUsage {self.date} ch={self.channel_id} ok={self.requests_ok} "
            f"429={self.requests_429} queued={self.requests_queued}>"
        )
