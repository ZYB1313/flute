"""User accounts and per-user tree stars."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid, JsonDict, str_enum
from app.models.enums import UserRole, UserStatus

if TYPE_CHECKING:
    from app.models.activation import License
    from app.models.node import Node

__all__ = ["User", "UserStar"]


class User(UUIDPkMixin, TimestampMixin, Base):
    """A registered reader or an administrator.

    Ordinary users authenticate with email + verification code only and
    never have a password; administrators authenticate with a password and
    are issued a separate JWT audience, so the two session kinds cannot be
    substituted for one another (A4 / E1).

    Attributes:
        email: unique, stored lower-cased. The canonical identity.
        username: optional display name (B1). Unique when set; NULL for every
            account created by the existing email + verification-code flow.
        password_hash: bcrypt hash, populated for admins only.
        role: ``user`` or ``admin``.
        status: lifecycle state; ``disabled`` and ``deleted`` block login.
        last_login_ip: IP of the most recent successful login (E10).
        last_login_at: timestamp of the most recent successful login.
        login_count: total successful logins, used by the dashboard.
        totp_secret_enc: the admin's TOTP secret, ENCRYPTED. Null for readers,
            who have no password and therefore no second factor to protect.
        totp_enabled: enrolment is complete and the second step is enforced for
            this account.
        totp_recovery_hashes: digests of unused one-shot recovery codes.
        totp_last_used_at: when a code was last accepted, for replay protection.
        totp_enabled_at: when enrolment completed.
        entitlement: the user's licence row (at most one, A2).
    """

    __tablename__ = "users"
    __table_args__ = (
        Index("ix_users_role_status", "role", "status"),
        {"comment": "Registered readers and administrators"},
    )

    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    #: B1 要求的展示名。**可空且唯一**，这两个选择都是为了不破坏既有功能：
    #:
    #: * 可空 —— ``email`` 才是本项目的身份主键（既有注册流程是邮箱 + 验证码，
    #:   见模块 docstring）。若把 ``username`` 设成 NOT NULL，所有既有账号与所有
    #:   走邮箱注册的新账号都无法插入，等于直接废掉现有注册链路。
    #: * 唯一 —— PostgreSQL 默认把 NULL 视为互不相等，所以「唯一且可空」正好表达
    #:   「填了就不得撞名，没填的人随便多少个」。这是想要的语义，不需要
    #:   NULLS NOT DISTINCT（那个特性是给 ``user_activations`` 防重复兑换用的，
    #:   那里恰恰需要 NULL 相等）。
    #:
    #: 本阶段只建列，不改注册与登录流程（W1：不提前做后续阶段的事）。B4 的兑换
    #: 流程要不要用它建号、I 组后台要不要展示它，都留给对应阶段决定。
    username: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(100), nullable=True)
    role: Mapped[UserRole] = mapped_column(
        str_enum(UserRole, length=16),
        default=UserRole.USER,
        nullable=False,
        index=True,
    )
    status: Mapped[UserStatus] = mapped_column(
        str_enum(UserStatus, length=16),
        default=UserStatus.ACTIVE,
        nullable=False,
        index=True,
    )
    last_login_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    login_count: Mapped[int] = mapped_column(default=0, nullable=False, server_default=text("0"))

    # ---------------- referral / invite (v1.5) ----------------
    #: The code THIS user shares to invite others. Lazily minted on first read of
    #: the invite panel; unique when set, NULL for accounts that never opened it.
    invite_code: Mapped[str | None] = mapped_column(
        String(16), unique=True, nullable=True, index=True
    )
    #: Whose invite_code this account registered with (optional at signup).
    #: SET NULL on inviter deletion so removing an account never cascades away
    #: the invitee's own record.
    invited_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # ---------------- two-step verification (TOTP, RFC 6238) ----------------
    # ENCRYPTED, never plaintext. That is the entire point of the control: if the
    # secret sat in a readable column, anyone holding a database dump -- exactly
    # the scenario TOTP exists to survive -- could mint valid codes and the second
    # factor would be worth nothing. Encrypted under a Fernet key derived from
    # SECRET_KEY with its OWN domain-separation context, so it does not share key
    # material with the afdian activation-code key.
    totp_secret_enc: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: True only after the admin has verified a real code, i.e. enrolment is
    #: complete. A half-finished enrolment (secret generated, never confirmed)
    #: leaves this false, so the account is not treated as protected.
    totp_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    #: One-shot recovery codes stored as SHA-256 digests. Hashed rather than
    #: encrypted because they are verified by comparison and never need to be
    #: recovered -- a digest means a database leak does not hand over working
    #: backup codes. Consumed on use, so the list shrinks.
    totp_recovery_hashes: Mapped[list[Any] | None] = mapped_column(JsonDict, nullable=True)
    #: Guards against replaying one code twice inside its 30-second window.
    totp_last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # ---------------- free trial (v1.9) ----------------
    #: 试用起点：注册成功（或存量迁移补发）时一次性写入，之后任何业务路径
    #: 不得改写——「重复登录重置试用」正是要防住的滥用。管理员延长试用只
    #: 顺延 trial_end，绝不回头动这个字段。
    trial_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: 试用到期时刻（UTC 存储）。口径：注册日 + TRIAL_DAYS - 1 天的北京时间
    #: 次日 00:00:00，即第 TRIAL_DAYS 个自然日 23:59:59（Asia/Shanghai）到期。
    trial_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: 管理员累计手动延长的天数（送博主/内测），可空；审计详情另存明细。
    trial_extended_by: Mapped[int | None] = mapped_column(nullable=True)
    #: D3 数据保留：到期后学习数据保留 30 天，超期由定时任务逻辑删除
    #: （highlights.deleted_at / learning_entries.deleted_at），激活即恢复。
    #: 本字段记录清理已执行，防止重复扫描；物理清理另走后台开关。
    trial_data_purged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Named `entitlement`, not `license`: `license` shadows a Python
    # builtin, and ruff A003 is right to complain about that on a class.
    #
    # `foreign_keys` is required, not optional: `licenses` holds TWO
    # references to `users` (`user_id` and `extended_by`), so SQLAlchemy
    # cannot infer which one this relationship follows and raises
    # AmbiguousForeignKeysError at mapper configuration. Both sides of the
    # pair must declare it. The string form is used because License is only
    # imported under TYPE_CHECKING.
    entitlement: Mapped[License | None] = relationship(
        "License",
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
        lazy="selectin",
        foreign_keys="[License.user_id]",
    )
    stars: Mapped[list[UserStar]] = relationship(
        "UserStar",
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @property
    def is_admin(self) -> bool:
        """Whether this account may reach the admin backend.

        Returns:
            bool: True for administrators.
        """
        return self.role == UserRole.ADMIN

    @property
    def is_active(self) -> bool:
        """Whether the account may log in at all.

        Returns:
            bool: False for disabled or deleted accounts.
        """
        return self.status == UserStatus.ACTIVE

    def __repr__(self) -> str:
        """Return a log-safe representation.

        Returns:
            str: role and email, never the password hash.
        """
        return f"<User {self.email} role={self.role.value}>"


class UserStar(Base):
    """A user's star/pin on a tree node (B1).

    Deliberately separate from ``Node``: starring is per-viewer state.
    Storing it on the node row would make one user's pin visible to
    everyone and turn every toggle into a write conflict on shared data.

    Attributes:
        user_id: owner of the star (composite PK).
        node_id: starred node (composite PK).
        created_at: when the star was added, used to order the pinned list.
    """

    __tablename__ = "user_stars"
    __table_args__ = (
        Index("ix_user_stars_user_created", "user_id", "created_at"),
        {"comment": "Per-user pinned documents in the file tree"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    node_id: Mapped[uuid.UUID] = mapped_column(
        Guid,
        ForeignKey("nodes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    user: Mapped[User] = relationship("User", back_populates="stars")
    node: Mapped[Node] = relationship("Node", lazy="joined")

    def __repr__(self) -> str:
        """Return a compact representation.

        Returns:
            str: user and node ids.
        """
        return f"<UserStar user={self.user_id} node={self.node_id}>"
