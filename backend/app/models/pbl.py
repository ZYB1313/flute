"""V2.3.0 Micro PBL 表族：内容态 + 用户态.

为什么自成表族，而不复用 ``learning_entries`` / ``tags`` / 特殊 space
----------------------------------------------------------------
* ``learning_entries`` 与 ``solve_*`` 的 ``space_id`` 非空——它们描述「在某本书里
  学了什么」。微项目不属于任何一本书；为它造一本假书，会让书架、图谱、检索、
  授权白名单全部多出一个需要到处特判的条目。
* ``tags`` 的主外键指向 ``nodes``。微项目不是文档节点。
* 因此微项目的标签、知识点是自己的列；与书的联系只有一处：
  ``pbl_micro_knowledge.name`` 在学生**有权看见**的书里按标题反查，查到了就给出
  链接并写进那本书的复习队列（见 ``services/pbl/links.py``）。

两类数据，两套纪律：

* **内容态**（``content_sources`` / ``pbl_micros`` / ``pbl_micro_knowledge`` /
  ``pbl_paths``）：归平台，人工审核后学生才可见；答案、判据、提示全文只存服务端，
  学生端投影逐字段白名单输出。
* **用户态**（``pbl_sessions`` / ``pbl_events`` / ``pbl_mastery`` /
  ``pbl_l4_unlocks`` / ``pbl_path_reviews``）：一律带 ``user_id``；会话与掌握度有
  ``deleted_at`` 软删，随试用清理/恢复走；``pbl_events`` 与 ``pbl_l4_unlocks``
  只追加——后者是计费依据，清空学习数据也不能把免费次数刷回来。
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
    PblMicroStatus,
    PblSessionStatus,
    PblSourceStatus,
    PblTakedownStatus,
)

__all__ = [
    "ContentSource",
    "PblEvent",
    "PblL4Unlock",
    "PblMastery",
    "PblMicro",
    "PblMicroKnowledge",
    "PblPath",
    "PblPathReview",
    "PblSession",
    "PblTakedown",
]


class ContentSource(UUIDPkMixin, TimestampMixin, Base):
    """一个外部素材来源（内容态，审核后才可被微项目引用）.

    Attributes:
        code: 稳定业务键（导入 JSON 用它引用来源），如 ``cumcm``。
        kind: 来源类别。普通 VARCHAR：取值由服务层校验，将来加类别不必迁移。
        title: 展示名。
        url: 官方链接（页脚出处）。
        license_spdx: 许可标识；无 SPDX 的写自由文本（如 ``FACTS-ONLY``）。
        license_tier: 内容分级 T1 原创 / T2 公开许可 / T3 用户自有。
        attribution: 页脚署名句。
        notes: 审核备注（后台可见）。
        fetch_spec: 预留的抓取参数。当前只登记不抓取。
    """

    __tablename__ = "content_sources"
    __table_args__ = (
        UniqueConstraint("code", name="uq_content_sources_code"),
        {"comment": "V2.3 内容源注册表；approved 才可被已发布微项目引用"},
    )

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    license_spdx: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    license_tier: Mapped[str] = mapped_column(String(8), nullable=False, default="T2")
    attribution: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    fetch_spec: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    review_status: Mapped[PblSourceStatus] = mapped_column(
        str_enum(PblSourceStatus), nullable=False, default=PblSourceStatus.PENDING
    )
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PblMicro(UUIDPkMixin, TimestampMixin, Base):
    """一个 20~30 分钟可完成的微项目（内容态）.

    ``content`` 存三幕的完整定义（``thread`` / ``steps`` / ``delivery``），**含答案与
    判据**，形状由 ``services/pbl/schema.py`` 校验。任何学生端响应都必须经过
    ``services/pbl/projection.py``，不得直接序列化本列。
    """

    __tablename__ = "pbl_micros"
    __table_args__ = (
        UniqueConstraint("code", name="uq_pbl_micros_code"),
        Index("ix_pbl_micros_status_subject", "status", "subject"),
        {"comment": "V2.3 微项目（内容态，published 才对学生可见）；content 含答案"},
    )

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    hook: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    subject: Mapped[str] = mapped_column(String(32), nullable=False)
    dimension: Mapped[str] = mapped_column(String(32), nullable=False)
    difficulty: Mapped[str] = mapped_column(String(16), nullable=False)
    lang: Mapped[str] = mapped_column(String(16), nullable=False, default="zh")
    minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=25)
    tags: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("content_sources.id", ondelete="RESTRICT"), nullable=True
    )
    source_ref: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    scenario_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    question: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    content: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    demo_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[PblMicroStatus] = mapped_column(
        str_enum(PblMicroStatus), nullable=False, default=PblMicroStatus.DRAFT
    )
    review_note: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    origin: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PblMicroKnowledge(UUIDPkMixin, Base):
    """微项目挂的 1~2 个知识点，连同复习时用的一问一答."""

    __tablename__ = "pbl_micro_knowledge"
    __table_args__ = (
        UniqueConstraint("micro_id", "name", name="uq_pbl_micro_knowledge_micro_name"),
        Index("ix_pbl_micro_knowledge_name", "name"),
        {"comment": "V2.3 微项目 x 知识点"},
    )

    micro_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("pbl_micros.id", ondelete="CASCADE"), nullable=False
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    brief: Mapped[str] = mapped_column(Text, nullable=False, default="")
    recall_q: Mapped[str] = mapped_column(Text, nullable=False, default="")
    recall_a: Mapped[str] = mapped_column(Text, nullable=False, default="")


class PblPath(UUIDPkMixin, TimestampMixin, Base):
    """同一知识点族若干微项目的聚合视图（``items`` 是微项目 code 的有序列表）."""

    __tablename__ = "pbl_paths"
    __table_args__ = (
        UniqueConstraint("code", name="uq_pbl_paths_code"),
        {"comment": "V2.3 路径（聚合视图，微项目各自独立可完成）"},
    )

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    intro: Mapped[str] = mapped_column(Text, nullable=False, default="")
    items: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    published: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )


class PblSession(UUIDPkMixin, TimestampMixin, Base):
    """一次微项目学习（用户态）。暂停不删档；重做会新开一行并把旧行归档.

    Attributes:
        act: 当前所在幕，1 入戏 / 2 理思路 / 3 落子 / 4 已交付。
        self_ratings: 开始前对知识点的自评（掌握度增量的基线）。
        thread_state: ``{placed, excluded, checks, pinned, passed}``。
        steps_state: ``{step_id: {status, attempts, hint, answer, verdict}}``。
        help_count: 全程求助次数；示范解锁的服务端判据。
    """

    __tablename__ = "pbl_sessions"
    __table_args__ = (
        Index("ix_pbl_sessions_user_updated", "user_id", "updated_at"),
        Index("ix_pbl_sessions_micro_status", "micro_id", "status"),
        # 一人一微同时只有一个进行中的会话：并发双击「开始」在数据库层收敛。
        Index(
            "uq_pbl_sessions_active",
            "user_id",
            "micro_id",
            unique=True,
            postgresql_where=text("status = 'active' AND deleted_at IS NULL"),
        ),
        {"comment": "V2.3 微项目学习会话（用户态）"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    micro_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("pbl_micros.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[PblSessionStatus] = mapped_column(
        str_enum(PblSessionStatus), nullable=False, default=PblSessionStatus.ACTIVE
    )
    act: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    content_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    prediction: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    self_ratings: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    thread_state: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    steps_state: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    delivery: Mapped[str] = mapped_column(Text, nullable=False, default="")
    delivery_tier: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    help_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    coach_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    judge_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    coach_log: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PblEvent(UUIDPkMixin, Base):
    """只追加的学习事件，试点看板的唯一数据来源（不新增埋点体系）."""

    __tablename__ = "pbl_events"
    __table_args__ = (
        Index("ix_pbl_events_kind_created", "kind", "created_at"),
        Index("ix_pbl_events_session", "session_id"),
        {"comment": "V2.3 微项目事件（append-only）"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("pbl_sessions.id", ondelete="CASCADE"), nullable=True
    )
    micro_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("pbl_micros.id", ondelete="CASCADE"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class PblMastery(UUIDPkMixin, TimestampMixin, Base):
    """用户 x 知识点的三态掌握度 + 间隔复习排期.

    ``baseline`` 是第一次接触时的自评/首态，只写一次，看板用它算「转绿」比例。
    """

    __tablename__ = "pbl_mastery"
    __table_args__ = (
        UniqueConstraint("user_id", "knowledge", name="uq_pbl_mastery_user_knowledge"),
        Index("ix_pbl_mastery_user_due", "user_id", "due_at"),
        {"comment": "V2.3 知识点掌握度与间隔复习"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    knowledge: Mapped[str] = mapped_column(String(80), nullable=False)
    micro_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("pbl_micros.id", ondelete="SET NULL"), nullable=True
    )
    baseline: Mapped[str] = mapped_column(String(8), nullable=False, default="red")
    state: Mapped[str] = mapped_column(String(8), nullable=False, default="red")
    stage: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PblL4Unlock(UUIDPkMixin, Base):
    """相似题示范的解锁记录（计费依据，永不随学习数据清空）."""

    __tablename__ = "pbl_l4_unlocks"
    __table_args__ = (
        UniqueConstraint("user_id", "micro_id", name="uq_pbl_l4_unlocks_user_micro"),
        {"comment": "V2.3 示范解锁；一人一微只付一次"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    micro_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("pbl_micros.id", ondelete="CASCADE"), nullable=False
    )
    free: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    credits: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class PblPathReview(UUIDPkMixin, TimestampMixin, Base):
    """路径结项评审（付费长文）。``status``：pending / done / failed."""

    __tablename__ = "pbl_path_reviews"
    __table_args__ = (
        UniqueConstraint("user_id", "path_id", "seq", name="uq_pbl_path_reviews_user_path_seq"),
        {"comment": "V2.3 路径结项评审"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    path_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("pbl_paths.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    credits: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_md: Mapped[str] = mapped_column(Text, nullable=False, default="")


class PblTakedown(UUIDPkMixin, TimestampMixin, Base):
    """版权投诉单：收到 → 下架 → 复核 → 恢复 / 删除，每一步写审计与 ``history``."""

    __tablename__ = "pbl_takedowns"
    __table_args__ = (
        Index("ix_pbl_takedowns_status", "status", "created_at"),
        {"comment": "V2.3 版权投诉处理"},
    )

    micro_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("pbl_micros.id", ondelete="SET NULL"), nullable=True
    )
    micro_title: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    reporter_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    contact: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[PblTakedownStatus] = mapped_column(
        str_enum(PblTakedownStatus), nullable=False, default=PblTakedownStatus.RECEIVED
    )
    history: Mapped[list[Any]] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )


# ---------------------------------------------------------------------------
# v4.0.0 AI 课程工作室（迁移 0057）
# ---------------------------------------------------------------------------


class PblAuthoringSession(UUIDPkMixin, TimestampMixin, Base):
    """一次 AI 课程工作室的创作：从一句需求到一节能保存进审核队列的微项目.

    Attributes:
        status: ``outline`` 大纲待确认 / ``drafting`` 生成中 / ``ready`` 可编辑 / ``saved`` 已存为微项目。
        outline: AI 给出的大纲（目标、误区、三级步骤规划），运营可改后确认。
        current_revision: 当前修订号（``pbl_authoring_revisions.n``）。
        progress: 后台任务的进度事件（浏览器每 2 秒轮询）。
    """

    __tablename__ = "pbl_authoring_sessions"
    __table_args__ = (
        Index("ix_pbl_authoring_sessions_owner", "created_by", "updated_at"),
        {"comment": "V4.0 AI 课程工作室：创作会话"},
    )

    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    brief: Mapped[str] = mapped_column(Text, nullable=False, default="")
    domain: Mapped[str] = mapped_column(String(16), nullable=False, default="engineering")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="outline")
    outline: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    current_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    busy: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    progress: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    saved_micro_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("pbl_micros.id", ondelete="SET NULL"), nullable=True
    )


class PblAuthoringRevision(UUIDPkMixin, Base):
    """工作室里内容包的一个版本：每次 AI 改动、自动修复、人工改动、导入都是一条."""

    __tablename__ = "pbl_authoring_revisions"
    __table_args__ = (
        UniqueConstraint("session_id", "n", name="uq_pbl_authoring_revisions_session_n"),
        {"comment": "V4.0 AI 课程工作室：内容包修订"},
    )

    session_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("pbl_authoring_sessions.id", ondelete="CASCADE"), nullable=False
    )
    n: Mapped[int] = mapped_column(Integer, nullable=False)
    pack: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    patch: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="ai")
    note: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    report: Mapped[dict[str, Any]] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class PblAuthoringMessage(UUIDPkMixin, Base):
    """工作室对话记录（中文）：运营说的话、AI 的说明、系统进度."""

    __tablename__ = "pbl_authoring_messages"
    __table_args__ = (
        Index("ix_pbl_authoring_messages_session", "session_id", "created_at"),
        {"comment": "V4.0 AI 课程工作室：对话"},
    )

    session_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("pbl_authoring_sessions.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    revision_n: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
