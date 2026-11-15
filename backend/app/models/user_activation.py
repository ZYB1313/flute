"""兑换记录（B3），以及它与既有 ``licenses`` 的分工。

**为什么已有 ``licenses`` 还要再加一张表**
------------------------------------------
两张表描述的是不同的东西，合并会导致其中一方无法表达：

=================== ================================== ==================================
                    ``licenses``（既有，不动）           ``user_activations``（本阶段新增）
=================== ================================== ==================================
语义                用户**当前**的访问权状态             用户**每一次**兑换事件的历史账本
基数                每用户一行（``uq_licenses_user_id``） 每用户多行（一人可兑多本书、多次）
有效期              有 ``start_at`` / ``expire_at``      没有 —— 有效期属于访问权，不属于事件
按书拆分            ``space_ids`` 是一个 JSON 列表       ``space_id`` 一行一本书
防重复兑换          表达不了（一人一行，第二次兑换只能    唯一约束 ``(user_id, code_id, space_id)``
                    UPDATE 覆盖掉第一次的痕迹）           从结构上挡住
=================== ================================== ==================================

B4 的兑换流程四步恰好横跨两表：校验码 → 建或绑账号 → **写 user_activations**（记
下这次兑换）→ 授予对应 space 访问权（**写/更新 licenses**，即当前状态）。少了
``user_activations``，第三步就没有落点，而 B3 的「唯一约束防重复兑换」也就无处
安放 —— 这正是本表存在的核心理由，不是冗余设计。

⚠️ 兑换多本书时如何合并 ``licenses.space_ids``（是并集还是覆盖）属于 B4 兑换流程
的服务层职责，**不在本阶段范围**（W1：本阶段只建表）。本阶段只保证表结构能承载
两种策略，不预设任何一种。

``code_id`` 为什么 NOT NULL 且用 CASCADE
----------------------------------------
两个约束是互相逼出来的，顺序不能反：

1. 唯一约束必须用 ``NULLS NOT DISTINCT``（见 ``__table_args__`` 里的长注释），因为
   全站码的 ``space_id`` 是 NULL，普通唯一约束下 NULL 互不相等会让全站码被无限次
   兑换。
2. 一旦启用 ``NULLS NOT DISTINCT``，**任何**可空列都会参与相等判定。如果 ``code_id``
   可空并用 ``SET NULL``，那么码被删后多行会变成 ``(user, NULL, space)`` 而互相
   冲突，用户第二次兑换同一本书会莫名失败 —— 一个只在删码后才出现、且报错信息
   与真实原因（唯一约束）完全无关的 bug。
3. 所以 ``code_id`` 必须 NOT NULL。而 NOT NULL 与 ``SET NULL`` 互斥，于是 FK 动作
   只剩 CASCADE 或 RESTRICT。

选 CASCADE 而非 RESTRICT：``activation_codes`` 的码在语义上永不删除（既有模型注释
明确 ``USED`` 是终态、保留以便按码查买家），所以这条路径实际不触发；但万一将来
清理历史码，兑换记录随码消失是合理的 —— 没有码，"用这个码兑换过"这句话就不再
有意义。

对比 ``licenses.code_id`` 用 ``SET NULL``：那里的语义是**访问权**，码没了用户的
访问权还得在（否则删一个码会连带踢掉一批正在读书的用户）。两者取舍不同，是因为
"事件"与"状态"对码消失的容忍度不同。

为什么需要独立主键而不是复合主键
--------------------------------
B3 只列了四个字段，没列 ``id``。但复合主键 ``(user_id, code_id, space_id)`` 在这里
**不合法**：``space_id`` 可空（全站码），而 PostgreSQL 不允许主键列含 NULL。所以
必须有独立主键，唯一性交给显式的唯一约束保证。用 UUID（``UUIDPkMixin``）而非自增
整数：本表写入极低频（每次兑换一行），不需要整数主键的空间优势，而与项目其它表
保持一致能让 B4 的服务层少一套特例。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPkMixin
from app.db.types import Guid

__all__ = ["UserActivation"]


class UserActivation(UUIDPkMixin, Base):
    """一次兑换事件：某用户在某时刻用某个码兑换了某本书（或全站）。

    **刻意不继承 ``TimestampMixin``**：B3 点名的字段是 ``activated_at``，不是
    ``created_at``，而且兑换事件没有"更新"语义 —— 一次兑换要么发生要么没发生，
    不存在改一条兑换记录的场景（撤销兑换是 B2 的吊销 ``revoked_at``，发生在码上，
    不是发生在本表）。加 ``updated_at`` 会引入一个永远等于 ``activated_at`` 的冗余列。

    Attributes:
        id: 代理主键。存在的理由见模块 docstring（复合主键含可空列不合法）。
        user_id: 兑换人。B5 要求兑换码与账号绑定后，画线、学习记录、掌握度全部挂
            user_id，换设备登录即恢复 —— 本表是那条绑定关系的源头记录。
            ``CASCADE``：账号注销时兑换记录随之删除。
        code_id: 使用的码。NOT NULL，理由见模块 docstring。``CASCADE`` 同理。
        space_id: 兑换的是哪本书；**NULL 表示全站码**（B2 的「绑定 space_id 或
            全站」）。``CASCADE``：书被删除时，"曾兑换过这本书"这个事实失去对象。
        activated_at: 兑换时刻。数据库默认值而非应用侧生成，这样绕过 ORM 的写入
            （迁移、脚本、psql）也带上正确时间；I17 的批次列表与 B2 的限次使用
            统计都按它排序与计数。
    """

    __tablename__ = "user_activations"
    __table_args__ = (
        # B3 的「唯一约束防重复兑换」。
        #
        # ``postgresql_nulls_not_distinct=True`` 是这条约束的**全部意义所在**，不是
        # 可选优化。PostgreSQL 的默认语义是「NULL 与 NULL 不相等」，所以一个普通的
        # UNIQUE(user_id, code_id, space_id) 在全站码（space_id IS NULL）上会放行
        # 无限次插入 —— 约束看着在、实际形同虚设，而全站码恰恰是 I17 表单里最常用
        # 的选项之一。NULLS NOT DISTINCT（PostgreSQL 15+，本项目实测 16.15）把 NULL
        # 视为相等，才真正挡住重复兑换。
        #
        # tests/test_stage_p1_1_tables.py 直接插入两行 space_id=NULL 来验证这一点，
        # 而不是只读约束定义 —— 因为定义看着对而行为不对，正是这个特性的经典陷阱。
        #
        # 另一侧的边界同样被测：同一码兑换**不同**书必须放行（两行 space_id 不同），
        # 否则约束过宽，用户兑换第二本书时会莫名失败。
        UniqueConstraint(
            "user_id",
            "code_id",
            "space_id",
            name="uq_user_activations_user_code_space",
            postgresql_nulls_not_distinct=True,
        ),
        # C3 的双键过滤：「这个用户在这本书里兑换过什么」。与 learning_entries /
        # highlights 的索引策略一致，用复合索引而非两个单列索引。
        Index("ix_user_activations_user_space", "user_id", "space_id"),
        # B2 的限次使用与 I17 的批次「已用数 / 总数」：按码统计兑换次数。虽然
        # ``activation_codes.seats_used`` 也记这个数，但那是可被并发写坏的计数器，
        # 本索引让运营能随时用 ``count(*)`` 核对真实值（对账而非信任缓存）。
        Index("ix_user_activations_code", "code_id", "activated_at"),
        {"comment": "激活码兑换事件账本（每用户可多行）"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    code_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("activation_codes.id", ondelete="CASCADE"),
        nullable=False,
    )
    space_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("spaces.id", ondelete="CASCADE"),
        nullable=True,
    )
    activated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=False,
    )

    def __repr__(self) -> str:
        """返回紧凑表示。

        不含码的任何片段：B2 规定只存哈希不存明文，明文仅在管理员生成批次时一次性
        展示。``code_id`` 是内部 UUID，本身不泄露码值。

        Returns:
            str: 用户、码与书的 id，以及兑换时刻。
        """
        scope = "全站" if self.space_id is None else str(self.space_id)
        return f"<UserActivation user={self.user_id} code={self.code_id} space={scope}>"
