"""用户画线与批注（C1 / C2 / I2 / I4）。

与 ``learning_entries`` 的关键差别：本表**不是**只追加的。``status`` 会在
``active`` 与 ``mismatch`` 之间来回切换（I2 规定原文变动后标 mismatch，文档被
替换并重新解析成功后自动恢复 active），所以它是一张有更新语义的表。C1 只把
「只追加」钉在 ``learning_entries`` 上，本阶段严格遵守，不给本表加只追加约束。

C2 / H4 纪律与 ``learning_entries`` 完全相同：不进 search_vector、不进 links
图谱、不进 Redis、不进 version_service，也不写入原书正文。迁移脚本 0011 的顶部
注释写死了这四条，``tests/test_stage_p1_1_tables.py`` 逐条断言。这里只补充本表
特有的一条理由：**画线锚点绝不能进全文检索** —— 否则用户 A 的批注会出现在用户 B
的搜索结果里，而 I6 要求画线列表与导出一律带 user_id 过滤、越权 403。检索面是
全站共享的，一旦进去就无法按用户隔离，所以只能从结构上禁止。

锚点四要素为什么这样存（I2）
---------------------------
I2 规定锚点 = ``node_id`` + ``anchor_text`` + 前后各 50 字上下文 + **落库时固化的**
``chapter_path``，并且**禁止使用字符位置与 DOM 坐标**。本表的列与之一一对应：

* ``anchor_text`` —— 被划中的纯文本。F6 要求公式不得破坏锚点匹配，锚点取纯文本
  部分、LaTeX 源码归一化后参与匹配，所以这一列存的是归一化后的文本，不是渲染前
  的原始 Markdown。
* ``context_before`` / ``context_after`` —— 前后上下文。I2 的回找算法是「精确匹配
  → 用前后上下文做编辑距离消歧 → 仍无唯一命中则 mismatch」。同一句话在一章里出现
  多次是常事（尤其是公式与定理名），没有上下文就只能猜，而猜错会把批注挂到错误的
  位置上，那是比找不到更糟的结果。
* ``chapter_path`` —— **刻意冗余存一份**，不在读取时从 ``node.path`` 现算。原因
  就是「固化」二字：如果读取时现算，文档被移动或改名后用户看到的章节会变成新位置，
  而 I2 的 mismatch 判定需要拿落库当时的位置与现在比对才能得出「原文已变动」。
  现算会让这个判定永远为真或永远为假，等于取消了它。

为什么 ``highlighted_text`` 与 ``anchor_text`` 是两列
-----------------------------------------------------
看着重复，实际职责不同：``anchor_text`` 是**用于回找的归一化文本**（参与编辑距离
计算，公式已归一化、Markdown 标记已剥离），``highlighted_text`` 是**给用户看的
原文**（I4 的导出四要素之一是「语句」，必须原样呈现，不能是归一化后的形态）。
合成一列的话，要么导出给用户的是被归一化过的句子（丢格式），要么回找时拿渲染文本
去匹配纯文本正文（永远匹配不上）。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPkMixin
from app.db.types import Guid, str_enum
from app.models.enums import HighlightStatus

__all__ = ["Highlight"]

#: I2 规定锚点上下文取前后各 50 字。列宽给到 200 是留余量：
#:   * 50「字」在中英混排与 LaTeX 归一化后可能展开成更多字符（一个 ``$\frac{a}{b}$``
#:     归一化后比它渲染出的 1 个字符长得多）；
#:   * 截断上下文会让编辑距离消歧失效 —— 上下文越短，同一章内的重复句越难区分。
#: 200 字符在 UTF-8 下最多 800 字节，对 40GB 磁盘预算（J10）而言可忽略。
CONTEXT_LENGTH: int = 200


class Highlight(UUIDPkMixin, Base):
    """一条画线（可能带批注）。

    **刻意不继承 ``TimestampMixin``**：C1 只列了 ``created_at``，没有 ``updated_at``。
    本表的更新只发生在 ``status`` 一列（active ↔ mismatch），而 I2 关心的是「锚点
    还找不找得到」，不是「这行什么时候被动过」；加 ``updated_at`` 会引入一个没人
    读、却要在每次状态翻转时维护的列。若后续阶段（I 组画线功能）需要审计状态变更
    时刻，应加的是明确命名的 ``status_changed_at``，而不是语义含糊的 ``updated_at``。

    Attributes:
        id: 代理主键。UUID 而非自增，与项目一致；I1 的**乐观更新**（选中即高亮，
            后端失败再回滚）需要前端在请求返回前就持有一个稳定 id，自增主键做不到。
        user_id: 归属用户。I6 要求画线列表与导出接口一律带 user_id 过滤、越权
            403；H5 的强制测试要求「拿 userA 的 token 请求 userB 的画线返回 403」。
            ``CASCADE``：账号注销时画线与批注必须一起删除。
        space_id: 归属书籍。H1 要求只能从路由参数或服务端上下文注入，绝不允许从
            请求体由前端传入。H5 的强制测试要求「用户在 A 里画线，断言 B 的画线栏
            查不到」，双键过滤是它的实现基础。``CASCADE``：删书即删该书画线。
        node_id: 锚点所属文档。``CASCADE`` 的理由见下方 Note。
        chapter_path: 落库时固化的章节路径（I2），冗余存储，理由见模块 docstring。
        anchor_text: 归一化后的锚点纯文本（F6），用于精确匹配与编辑距离消歧。
        context_before: 锚点前最多 50 字上下文（I2）。
        context_after: 锚点后最多 50 字上下文（I2）。
        highlighted_text: 用户看到的原样文本，用于 I4 的导出与前端渲染。
        annotation: 批注正文，可空。I1 要求批注保存后高亮常驻、行首红点、悬浮预览
            全文；I5 规定触屏降级为「长按整段收藏」，此时 ``annotation`` 为空而
            ``status`` 仍为 active —— 所以「无批注」是合法状态，不是数据缺失。
        status: ``active`` 或 ``mismatch``（I2）。``mismatch`` 不是错误态而是诚实态：
            找不到唯一命中时前端标灰显示「原文已变动」并**保留数据**，不假装在原位。
        created_at: 落库时刻。I4 的导出四要素之一是「时间」，且画线栏按时间排序。

    Note:
        ``node_id`` 用 ``CASCADE`` 而非 ``SET NULL``，这是个需要说清的取舍：

        I13 要求文档删除走**软删**（``nodes.deleted_at`` 非空），软删节点仍承载画线
        锚点可回找。⚠️ 该列目前尚不存在 —— 软删是 I 组（后台与画线阶段）的工作，
        本阶段（P1-1）只建表，不改 ``nodes``。所以**在软删落地之前**，任何物理删除
        节点的路径都会触发这里的 CASCADE。

        即便如此，CASCADE 仍是当前唯一正确的选择，理由与软删无关：节点行被物理删除
        后，I2 的恢复条件（文档被替换后重新解析成功）永远无法满足，这条画线只会永久
        停在 mismatch，仍然出现在用户的画线栏（I4）里却再也点不进去。留着它是给用户
        添堵，不是保护数据。若将来需要「删文档但保留画线」的语义，正确做法是先实现
        I13 的软删，而不是把这里改成 SET NULL —— 后者需要把 ``node_id`` 改成可空，
        而 I2 的锚点定义里 ``node_id`` 是必备的第一要素，可空的 node_id 会让回找
        算法无从下手。

        对比 ``Link.dst_id`` 用 ``SET NULL``：那里的悬空边**本身就是要展示的信息**
        （坏链报告），所以必须保留。两者取舍不同，是因为悬空数据在各自场景里的
        价值不同。
    """

    __tablename__ = "highlights"
    __table_args__ = (
        # C3 双键过滤主索引，同时服务 I4 的「书 → 章节」两级分组与按时间排序。
        # 复合索引而非两个单列索引，理由与 learning_entries 同：查询永远是
        # 「某用户在某本书里」，单列索引会退化成 bitmap and，在 J7 的 150MB
        # 降级线附近，慢查询吃掉的正是那块内存。
        Index("ix_highlights_user_space_created", "user_id", "space_id", "created_at"),
        # I2 的回找查询：给定 node_id，取出该文档上这位用户的所有锚点做匹配。
        # 这是重定位（I14 的「失效相关画线锚点并触发重定位」）的热路径。
        Index("ix_highlights_node_user", "node_id", "user_id"),
        # I4 的批量勾选与「按书筛选」需要按状态过滤（mismatch 的条目在 UI 上标灰，
        # 且导出时通常要单独提示）。部分索引只覆盖 mismatch 行 —— 绝大多数画线是
        # active 且不需要被这个查询扫到，与本项目 ix_activation_codes_available
        # 的做法一致。
        Index(
            "ix_highlights_mismatch",
            "user_id",
            "space_id",
            postgresql_where=text(f"status = '{HighlightStatus.MISMATCH.value}'"),
        ),
        {"comment": "用户画线与批注；不进检索/图谱/缓存/版本链路"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: v4.7.0：删库时置空（画线保留为「未归属」），外键 SET NULL 兜底。
    space_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("spaces.id", ondelete="SET NULL"),
        nullable=True,
    )
    #: 单篇文档被物理删除仍按 I13 级联删画线；只有整库删除会先把它解绑置空。
    node_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("nodes.id", ondelete="CASCADE"),
        nullable=True,
    )
    #: v4.7.0（0059）：所在知识库被删除时，``space_id`` 置空、这里记下原库 id（无外键），
    #: 供新库匹配时认领；``space_id`` 非空时恒为 NULL。
    origin_space_id: Mapped[uuid.UUID | None] = mapped_column(Guid, nullable=True, index=True)
    #: 解绑时的原条目 id（无外键），按删库快照里的条目指纹映射到新库条目。
    origin_node_id: Mapped[uuid.UUID | None] = mapped_column(Guid, nullable=True)
    chapter_path: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    anchor_text: Mapped[str] = mapped_column(Text, nullable=False)
    context_before: Mapped[str] = mapped_column(
        String(CONTEXT_LENGTH), nullable=False, default=""
    )
    context_after: Mapped[str] = mapped_column(
        String(CONTEXT_LENGTH), nullable=False, default=""
    )
    highlighted_text: Mapped[str] = mapped_column(Text, nullable=False)
    annotation: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: v1.6 需求6：荧光笔颜色（yellow/green/blue/pink/orange/purple）。
    #: 旧行默认 yellow，与历史渲染观感一致。
    color: Mapped[str] = mapped_column(
        String(16), nullable=False, default="yellow", server_default=text("'yellow'")
    )
    status: Mapped[HighlightStatus] = mapped_column(
        str_enum(HighlightStatus, length=16),
        nullable=False,
        default=HighlightStatus.ACTIVE,
        server_default=text(f"'{HighlightStatus.ACTIVE.value}'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=False,
    )
    #: v1.9 D3：到期超 30 天未激活账号的学习数据逻辑删除标记。
    #: 非空即「已清理」，所有读者查询必须过滤；保留窗口内激活则清空恢复。
    #: 物理清理（后台开关）才真正 DELETE 这些行。
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    def __repr__(self) -> str:
        """返回紧凑表示。

        **不含 anchor_text / highlighted_text / annotation 任何正文**：I20 规定后台
        永远看不到用户的画线与批注，I19 规定审计只记操作不记内容，而 J3 会把日志
        轮转落盘 —— 正文一旦进日志就等于进了持久化存储。

        Returns:
            str: 状态、锚点长度与归属，不含正文。
        """
        return (
            f"<Highlight {self.status.value} anchor_len={len(self.anchor_text)} "
            f"user={self.user_id} node={self.node_id}>"
        )
