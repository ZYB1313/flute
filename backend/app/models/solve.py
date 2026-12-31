"""V2.0.0 大题刷题与改错题表族（V-A1 / V-C1 / V-C2）。

六张表分两类，纪律不同：

* **内容态**（``solve_problems`` / ``solve_ref_steps``）：从练习页抽取的题目与
  参考步骤，归书不归人，走管理端审核（needs_review → published/rejected）。
  它们不进 search_vector / links / Redis / version_service —— 与 learning_entries
  同一纪律（C2）：练习题面含答案，绝不能出现在全站检索里。
* **用户态**（``solve_attempts`` / ``solve_steps`` / ``solve_events`` /
  ``solve_error_items``）：一律 (user_id, space_id) 双键 + ``deleted_at`` 软删，
  经 :class:`~app.services.isolation.UserScopedRepository` 读写（V-C1），
  接入试用清理/恢复、导出与一键清空。

V-C2 的落点：步骤级事件进 ``solve_events``（append-only，无 updated_at），
**不进 learning_entries**；一次完整作答只在 learning_entries 落一条
``entry_type=solve`` 汇总（C6 的 300 条预算不被步骤事件吃光）。

V-F3 的落点：``solve_error_items.first_error_idx`` 与参考错因只存服务端，
任何学生端响应都不回传（端点层负责投影，模型层把敏感列集中在这张表，
便于审计「哪些列绝不能出 DOM」）。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid, JsonDict, str_enum
from app.models.enums import (
    SolveAttemptStatus,
    SolveErrorSource,
    SolveErrorStage,
    SolveProblemStatus,
    SolveVerdict,
)

__all__ = [
    "SolveAttempt",
    "SolveErrorItem",
    "SolveEvent",
    "SolveProblem",
    "SolveRefStep",
    "SolveStep",
]


class SolveProblem(UUIDPkMixin, TimestampMixin, Base):
    """一道从练习页抽取的大题（内容态，审核后才可见）。

    Attributes:
        space_id: 归属书。删书级联删除（与 nodes 同口径）。
        node_id: 来源练习页节点（AI 生成题为 NULL）。节点软删后抽取题对学生
            隐藏（查询层过滤）。
        source: ``extract``（练习页抽取）或 ``ai``（V2.0.1 统一网关自动命制）。
        created_by: 命制者账号；AI 题严格按账号隔离，NULL（历史/已删账号）
            不向任何学生公开。抽取题为 NULL（归书不归人）。
        ordinal: 抽取题=页内题号（与 node_id 联合唯一，抽取幂等键）；
            AI 题=空间内 ai 序号（部分唯一索引兜幂等）。均 1-based。
        title: 题目标题（切题启发式产出，可空串）。
        statement_md: 题面 markdown。
        answer_md: 原始答案块 markdown（审核参考，学生端不下发全文）。
        status: 审核状态机，见 :class:`SolveProblemStatus`。
        first_error_idx: 改错题的标准首错步下标（0-based，可空=未标注）。
            **V-F3：绝不回传学生端。**
        meta: 抽取元信息（切题规则命中、置信度等），jsonb。
    """

    __tablename__ = "solve_problems"
    __table_args__ = (
        UniqueConstraint("node_id", "ordinal", name="uq_solve_problems_node_ordinal"),
        Index("ix_solve_problems_space_status", "space_id", "status"),
        # V2.0.1：AI 生成题没有来源节点（node_id 为 NULL），上面的 (node_id,ordinal)
        # 唯一键对 NULL 不生效（PG 视 NULL 互不相等）。AI 题改用「空间内 ai 序号」
        # 部分唯一索引兜住幂等，只约束 source='ai' 的行，抽取题不受影响。
        Index(
            "uq_solve_problems_ai_space_ordinal",
            "space_id",
            "ordinal",
            unique=True,
            postgresql_where=text("source = 'ai'"),
        ),
        {"comment": "V2 抽取/AI 大题（内容态，审核后可见）；不进检索/图谱/缓存/版本"},
    )

    #: v4.7.0：删书时，学生做过的题不随书删除——置空 space_id/node_id 当作题目快照，
    #: 作答与错题仍指向它；没人做过的题照旧删除。
    space_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("spaces.id", ondelete="SET NULL"), nullable=True
    )
    # V2.0.1：AI 生成题 node_id 为 NULL（不来自任何练习页）；抽取题仍非空。
    node_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("nodes.id", ondelete="CASCADE"), nullable=True
    )
    #: v4.7.0（0059）：所在知识库被删除时，``space_id`` 置空、这里记下原库 id（无外键），
    #: 供新库匹配时认领；``space_id`` 非空时恒为 NULL。
    origin_space_id: Mapped[uuid.UUID | None] = mapped_column(Guid, nullable=True, index=True)
    #: 解绑时的来源练习页 id（无外键），映射到新库条目后按题号/题面找对应题。
    origin_node_id: Mapped[uuid.UUID | None] = mapped_column(Guid, nullable=True)
    # 来源：'extract'=练习页抽取；'ai'=统一网关自动命制。普通 VARCHAR 不加 CHECK
    # （与 solve_ref_steps.kind 同一理由：取值来自服务层，集合外值只降级不炸请求）。
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="extract", server_default=text("'extract'")
    )
    # AI 题命制者（严格账号隔离）；NULL=历史无主 AI 题/抽取题，无主 AI 题不公开。
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    statement_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    answer_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[SolveProblemStatus] = mapped_column(
        str_enum(SolveProblemStatus), nullable=False, default=SolveProblemStatus.NEEDS_REVIEW
    )
    first_error_idx: Mapped[int | None] = mapped_column(Integer, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )


class SolveRefStep(UUIDPkMixin, Base):
    """一道题的一个参考步骤（内容态）。

    ``kind`` 区分 key（关键步骤，判定锚点）与 routine（常规推导），
    普通 VARCHAR 不加 CHECK：取值来自抽取启发式，集合外值只降级不炸请求
    （与 learning_entries.severity 同一理由）。
    """

    __tablename__ = "solve_ref_steps"
    __table_args__ = (
        UniqueConstraint("problem_id", "ordinal", name="uq_solve_ref_steps_problem_ordinal"),
        {"comment": "V2 参考步骤（内容态）"},
    )

    problem_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("solve_problems.id", ondelete="CASCADE"), nullable=False
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    step_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="routine")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class SolveAttempt(UUIDPkMixin, TimestampMixin, Base):
    """一次大题作答（用户态，双键+软删，V-C1）。"""

    __tablename__ = "solve_attempts"
    __table_args__ = (
        Index(
            "ix_solve_attempts_user_space_created",
            "user_id",
            "space_id",
            "created_at",
        ),
        {"comment": "V2 大题作答会话（用户态）；不进检索/图谱/缓存/版本"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    space_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("spaces.id", ondelete="SET NULL"), nullable=True
    )
    #: v4.7.0（0059）：所在知识库被删除时，``space_id`` 置空、这里记下原库 id（无外键），
    #: 供新库匹配时认领；``space_id`` 非空时恒为 NULL。
    origin_space_id: Mapped[uuid.UUID | None] = mapped_column(Guid, nullable=True, index=True)
    problem_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("solve_problems.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[SolveAttemptStatus] = mapped_column(
        str_enum(SolveAttemptStatus), nullable=False, default=SolveAttemptStatus.IN_PROGRESS
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SolveStep(UUIDPkMixin, Base):
    """作答中的一个步骤（用户态，随 attempt 级联）。

    verdict 四态见 :class:`SolveVerdict`；uncertain/skipped 不扣分（V-D2）。
    """

    __tablename__ = "solve_steps"
    __table_args__ = (
        UniqueConstraint("attempt_id", "ordinal", name="uq_solve_steps_attempt_ordinal"),
        {"comment": "V2 作答步骤（用户态）"},
    )

    attempt_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("solve_attempts.id", ondelete="CASCADE"), nullable=False
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    latex: Mapped[str] = mapped_column(Text, nullable=False, default="")
    verdict: Mapped[SolveVerdict] = mapped_column(
        str_enum(SolveVerdict), nullable=False, default=SolveVerdict.UNCERTAIN
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class SolveEvent(UUIDPkMixin, Base):
    """步骤级事件（V-C2：append-only，**不进 learning_entries**）。

    刻意不继承 TimestampMixin：没有 updated_at 就没有「改历史」的物理落点，
    与 learning_entries 的只追加纪律同构。
    """

    __tablename__ = "solve_events"
    __table_args__ = (
        Index("ix_solve_events_attempt_created", "attempt_id", "created_at"),
        {"comment": "V2 步骤事件（append-only）；不进 learning_entries"},
    )

    attempt_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("solve_attempts.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class SolveErrorItem(UUIDPkMixin, TimestampMixin, Base):
    """一道待改的错题（用户态，三台阶进度）。

    ``wrong_steps`` 是学生当时的错步快照（jsonb 列表）；``first_error_idx``
    与 ``standard_reason`` 是服务端判定依据，**V-F3：绝不回传学生端**。
    """

    __tablename__ = "solve_error_items"
    __table_args__ = (
        Index(
            "ix_solve_error_items_user_space_created",
            "user_id",
            "space_id",
            "created_at",
        ),
        Index("ix_solve_error_items_user_due", "user_id", "review_due_at"),
        {"comment": "V2 改错题（用户态）；首错下标与标准错因不出学生端"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    space_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("spaces.id", ondelete="SET NULL"), nullable=True
    )
    #: v4.7.0（0059）：所在知识库被删除时，``space_id`` 置空、这里记下原库 id（无外键），
    #: 供新库匹配时认领；``space_id`` 非空时恒为 NULL。
    origin_space_id: Mapped[uuid.UUID | None] = mapped_column(Guid, nullable=True, index=True)
    problem_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("solve_problems.id", ondelete="CASCADE"), nullable=False
    )
    attempt_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("solve_attempts.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[SolveErrorSource] = mapped_column(
        str_enum(SolveErrorSource, length=16),
        nullable=False,
        default=SolveErrorSource.ATTEMPT,
        server_default=text("'attempt'"),
    )
    wrong_steps: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    first_error_idx: Mapped[int | None] = mapped_column(Integer, nullable=True)
    standard_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    stage: Mapped[SolveErrorStage] = mapped_column(
        str_enum(SolveErrorStage), nullable=False, default=SolveErrorStage.NONE
    )
    explanation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    corrected_latex: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: V2.0.6 分级 AI 提示缓存（[{level, hint_md}]，append-only）。
    #: 同 level 幂等回放不重复付费；不进学生端投影/导出（学生经
    #: hint 端点逐级领取）。attempt_id 可空的自动项也能缓存，
    #: 故落本表而非 solve_events（其 attempt_id 非空）。
    hint_history: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    #: V2.1.1 分级错因解释历史（[{level, explanation_md}]，append-only）。
    #: 「进一步解释」按 len+1 递增（封顶 3）；投影只出层数不出历史原文。
    explain_history: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    #: v4.5.0（0058）：概念错类别（concept_perturb 规则名），对不上为 None。
    error_rule: Mapped[str | None] = mapped_column(String(40), nullable=True)
    #: v4.5.0：陪写时写错又当场改对的那一步。
    self_fixed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: v4.5.0：已按时重做的轮数；满 REVIEW_ROUNDS 轮算掌握。
    review_round: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    #: v4.5.0：下一次该重做的时间；None = 还没订正完或已掌握。
    review_due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
