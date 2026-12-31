"""用户学习记录（C1 / C2 / C6）。

**这是一张只追加（append-only）表**，而且「只追加」不是注释里的一句愿望，是被表
结构强制的：本表**没有** ``updated_at``，也没有 ``deleted_at``。

为什么结构上就无法修改，比靠服务层自律更可靠
-------------------------------------------
学习记录是「用户当时答错了什么」的历史证据。D7 的费曼收尾清单、E4 的命题作答
结果一旦落库就代表既成事实。如果这张表能被 UPDATE，那么：

* C8 的掌握度色块就失去可复现性 —— 同一个用户、同一批数据，两次算出不同结果，
  而没人能说清是哪次改的；
* 「今日待复习 N 条」会在用户不知情的情况下变动；
* 更要紧的是，一次误操作（比如某处 bulk update 写错了 where）会**静默**篡改历史，
  而 append-only 表上同样的误操作会因为「没有可写的列」而直接报错。

没有 ``updated_at`` 列，就没有「这条被改过」的物理位置；没有 ``deleted_at``，
就没有「这条被撤回了」的物理位置。C6 的超限处理是「归档老条目」而不是改或删，
与此一致。

C2 纪律：本表不进 search_vector、不进 links 图谱、不进 Redis、不进 version_service
------------------------------------------------------------------
这四条是**纪律而非漏做**（I20 用了同样的措辞），迁移脚本 0011 的顶部注释把它
写死了一遍，``tests/test_stage_p1_1_tables.py`` 逐条断言：

* 不进 search_vector：本表没有 tsvector 列，``node_contents.search_vector`` 的
  生成表达式与所有 ``kb_*`` 检索函数都不引用本表。否则用户的错题会出现在全站
  搜索结果里 —— 而 I20 规定后台永远看不到用户学习记录，普通用户更不该搜到别人的。
* 不进 links 图谱：没有任何外键指向本表，所以 ``links`` 无法把错题当成图谱节点。
* 不进 Redis：H4 明令 ``learning_entries`` 与 ``highlights`` 不进缓存。缓存键若
  不含 user_id 就会串号（H4 的前半句），而这两张表恰恰全是用户态数据。C8 要求
  「我的学习」页由查询实时聚合渲染 —— 在 2GB 内存、单 worker 的机器上，实时聚合
  一个有 (user_id, space_id) 复合索引的表是廉价的，缓存反而带来串号风险与内存占用。
* 不进 version_service：J5 规定「两张用户态表永不进版本表」。错题被存成 3 个历史
  版本毫无意义，只会白占 40GB 磁盘预算里 PG 那 3GB 的份额（J10）。
* 绝不写入原书正文（C2）：本表与 ``nodes`` / ``node_contents`` 之间没有任何写路径。

为什么 payload 是 jsonb 而不是 text
-----------------------------------
五种 entry_type 的载荷形状各不相同：D7 的费曼薄弱点带 evidence / suggestion，
E4 的命题作答带每题对错与 correct_index，F5 的 widget_quiz 带组件 id。用 jsonb
才能直接用 SQL 聚合（C8 的掌握度、正确率、薄弱概念清单都要聚合）。存成 text 就
只能把整表捞进内存再解析 —— C6 说单用户单书上限 300 条，全站按 PROJECT_OVERVIEW
§7 的 200 人算就是 6 万行，在 2GB 内存的机器上那是事故，不是优化。

为什么不加 (user_id, space_id) 的行数上限约束
---------------------------------------------
C6 的 300 条上限是**服务层的归档策略**，不是数据库约束。原因：数据库无法表达
「超过 300 条就把最老的归档走」这种带副作用的规则，硬做成 CHECK 约束的话，第 301
条插入会直接失败 —— 用户答对一道题却收到报错，这违反 K4「错误提示人话化」的
精神，也把归档责任推给了最不该承担它的一方。归档属于后续阶段的服务层职责。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPkMixin
from app.db.types import Guid, JsonDict, str_enum
from app.models.enums import EntryType

__all__ = ["LearningEntry"]


class LearningEntry(UUIDPkMixin, Base):
    """一条学习记录（一次答错、一个薄弱概念、一轮费曼结论）。

    **刻意不继承 ``TimestampMixin``**：那个 Mixin 会带来 ``updated_at``，而本表是
    只追加的，有了 ``updated_at`` 就等于给了「修改」一个物理落点。这里只声明
    ``created_at``。这不是遗漏，是设计 —— 见模块 docstring。

    Attributes:
        id: 代理主键。用 UUID 而非自增整数，与项目其它表一致（``UUIDPkMixin``），
            好处是 id 在 INSERT 前就已知，服务层可以先构造关系再落库，不必等一次
            往返；也让 E4 的「前端提交作答结果」能用客户端生成的 id 做幂等键。
        user_id: 归属用户。C3 要求所有用户态读写一律 (user_id, space_id) 双键过滤。
            ``CASCADE``：B5 说学习记录全部挂 user_id，账号删除（I 组的注销账号
            流程）时这些数据必须一起消失，不能留下孤儿错题。
        space_id: 归属书籍。H1 要求 space_id 只能从路由参数或服务端上下文注入，
            绝不允许从请求体由前端传入 —— 这是防串味的关键，因为跨书污染一旦发生，
            用户在 A 书看到的掌握度会混进 B 书的错题。``CASCADE``：删书即删该书
            的学习记录，否则 H5 的隔离测试「删除 A 书一个文档，断言 B 书不变」
            会因为孤儿数据而变得难以推理。
        chapter: 章节路径，如 ``数学/微积分/极限``。C8 的掌握度色块按章节分组展示，
            这一列就是分组的键。可空：费曼收尾清单（D7）未必能定位到具体章节。
        entry_type: 产生来源，见 :class:`~app.models.enums.EntryType`。**F5 要求
            ``widget_quiz`` 不并入 AI 命题模式的掌握度主计算**，区分依据就是这个
            枚举值，而不是 payload 里的某个标记位 —— 标记位可以被漏写，枚举不能。
        concept_name: 概念名。D7 的必填字段之一，E4 每题也带 concept_name。
            C8 的「薄弱概念清单」直接按它聚合。
        severity: 严重程度，取值由 D7 钉死为 {错误, 未作答, 含糊, 部分正确}。

            **刻意用普通 VARCHAR 而不是 ``str_enum``（即不加数据库 CHECK 约束）**，
            取值集合的校验放在服务层（D7 的 JSON schema 解析）。理由是这个项目
            已经吃过一次同类亏：``audit_logs.action`` 是 VARCHAR + CHECK，往
            ``AuditAction`` 加成员而忘了配迁移时，Python 侧接受新值、数据库侧拒绝，
            而写入发生在调用方事务内 —— 一次拒绝连带回滚整个请求。

            本列的数据来自**模型输出**，比审计动词更容易出现集合外的值：模型某次
            把「含糊」写成「表述含糊」，如果数据库有 CHECK，后果不是这条记录分类
            失败，而是整个请求 500，且用户看到的是 K4 明令禁止的那种非人话错误。
            服务层校验则可以按 D7 的要求「记日志并重试一次格式纠正」，重试失败也
            只是这一条降级，不会炸掉请求。

            所以约束放在能优雅处理违规的那一层，而不是放在只会硬失败的那一层。
            长度 24 足够容纳四个中文取值（每个 3 字以内，UTF-8 下 VARCHAR 按字符
            计而非字节计）。
        payload: 结构化载荷（jsonb）。形状随 entry_type 变化，见模块 docstring。
        tokens_used: 本条记录消耗的 token 数。C7 要求一律取响应体 ``usage``，
            **禁止自估** —— 自估的数字无法与实际账单对账，也就无法发现 A8 说的
            「通道能力与官方公布值不符」这类问题。可空：widget_quiz（F5）是前端
            本地判分，零 token。
        created_at: 落库时刻。数据库默认值而非应用侧生成，这样绕过 ORM 的写入
            （迁移、脚本、psql 手工插入）也带上正确时间。C6 的「归档老条目」和
            C8 的「最近几条错因」都按它排序。
    """

    __tablename__ = "learning_entries"
    __table_args__ = (
        # C3 的双键过滤主索引。必须是 (user_id, space_id) 打头的**复合**索引而不是
        # 两个单列索引：查询永远是「某用户在某本书里」，两个单列索引会让 PG 做
        # bitmap and，在 6 万行的表上比一次复合索引扫描慢得多，而 J7 规定可用内存
        # 低于 150MB 就要降级 —— 慢查询吃掉的正是这块内存。
        #
        # 注意这与「不进 GIN 链路」（C2）不矛盾：GIN 是全文检索与图谱的索引类型，
        # 这里是普通 B-tree，只服务于双键等值过滤，不参与任何检索面。
        Index("ix_learning_entries_user_space_created", "user_id", "space_id", "created_at"),
        # C8 的薄弱概念清单：按 user + space + concept 聚合，且只关心 weakness 类。
        # 用部分索引（partial index）把范围限定在 entry_type='weakness'，因为错题
        # 记录会持续增长而薄弱概念查询只看这一类 —— 这与本项目
        # ix_activation_codes_available 的做法一致：只索引真正要查的那部分行，
        # 索引体积不随全表增长。
        Index(
            "ix_learning_entries_weak_concept",
            "user_id",
            "concept_name",
            postgresql_where=text(f"entry_type = '{EntryType.WEAKNESS.value}'"),
        ),
        {"comment": "用户学习记录（只追加）；不进检索/图谱/缓存/版本链路"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: v4.7.0：删书不再连带删除学习记录——置空并记 ``origin_space_id``，挂回新库后恢复。
    space_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid,
        ForeignKey("spaces.id", ondelete="SET NULL"),
        nullable=True,
    )
    #: v4.7.0（0059）：所在知识库被删除时，``space_id`` 置空、这里记下原库 id（无外键），
    #: 供新库匹配时认领；``space_id`` 非空时恒为 NULL。
    origin_space_id: Mapped[uuid.UUID | None] = mapped_column(Guid, nullable=True, index=True)
    chapter: Mapped[str | None] = mapped_column(String(500), nullable=True)
    entry_type: Mapped[EntryType] = mapped_column(
        str_enum(EntryType, length=16),
        nullable=False,
    )
    concept_name: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    severity: Mapped[str | None] = mapped_column(String(24), nullable=True)
    # `'{}'` 而不是 `'{}'::jsonb`：后者是 PostgreSQL 专有语法，SQLite 会以
    # `unrecognized token: ":"` 拒绝，进而让整个测试套件的 create_all 失败。
    # 不加 cast 时 PostgreSQL 会从列类型推断出 jsonb（既有 Frontmatter.data 已
    # 实测确认 pg_typeof 返回 jsonb），SQLite 则当普通字符串默认值接受。
    payload: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    tokens_used: Mapped[int | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("now()"),
        nullable=False,
    )
    #: v1.9 D3：到期超 30 天未激活账号的学习数据逻辑删除标记（同 highlights）。
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    def __repr__(self) -> str:
        """返回紧凑表示。

        **不含 payload 内容**：I20 规定后台永远看不到用户的学习记录内容，日志同理
        —— J3 会把日志轮转落盘，审计（I19）也只记操作不记内容。

        Returns:
            str: 类型、概念名与归属，不含正文。
        """
        return (
            f"<LearningEntry {self.entry_type.value} concept={self.concept_name!r} "
            f"user={self.user_id}>"
        )
