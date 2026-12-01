"""Sponsor credential -> activation code lookup table (v1.9, decision D6).

「已赞助，查询激活码」的通用对照表。设计要点：

* 凭据只存 SHA-256 哈希，不存明文（与激活码 code_hash 同一原语），
  查询时同样哈希后精确匹配——绝不模糊匹配，也不返回任何「存在但不匹配」
  的暗示，防止被拿来枚举。
* 表结构不绑定任何平台字段：订单号/邮箱只是两种可配置的自证凭据，
  虎皮椒回调失败但已付款的码、爱发电人工发放的码，都由管理员录入这里
  供用户自查自救。
* ``code_id`` 可空 = 「待发放」空槽，后台补录后状态自动派生为 issued；
  码被兑换后派生为 redeemed。状态列是派生快照，真实判据永远是码本身。
* 查询留痕（IP + 时间 + 命中与否）走审计日志，不落本表，避免把用户
  输入痕迹和发码数据混在一起。
"""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid, str_enum
from app.models.enums import SponsorCredentialType, SponsorLookupStatus

__all__ = ["SponsorLookup"]


class SponsorLookup(UUIDPkMixin, TimestampMixin, Base):
    """One credential -> code mapping row.

    Attributes:
        credential_type: order_no or email (configurable per query form).
        credential_hash: SHA-256 of the normalized credential. Never plaintext.
        code_id: the mapped activation code; NULL means "待发放" placeholder.
        status: derived snapshot (unused/issued/redeemed), synced from the code.
        source_note: operator-facing provenance note (channel, batch, remark).
        created_by: admin who entered the row.
    """

    __tablename__ = "sponsor_lookup"
    __table_args__ = (
        UniqueConstraint(
            "credential_type",
            "credential_hash",
            name="uq_sponsor_lookup_credential",
        ),
        Index("ix_sponsor_lookup_status", "status"),
        {"comment": "Sponsor credential to activation code lookup (D6)"},
    )

    credential_type: Mapped[SponsorCredentialType] = mapped_column(
        str_enum(SponsorCredentialType, length=16), nullable=False
    )
    #: 归一化凭据的 SHA-256。邮箱先 strip+lower；订单号 strip。
    credential_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    code_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("activation_codes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[SponsorLookupStatus] = mapped_column(
        str_enum(SponsorLookupStatus, length=16),
        default=SponsorLookupStatus.UNUSED,
        server_default=text("'unused'"),
        nullable=False,
    )
    source_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    def __repr__(self) -> str:
        """Return a log-safe representation (hash prefix only, never plaintext).

        Returns:
            str: type and hash prefix.
        """
        return f"<SponsorLookup {self.credential_type.value} {self.credential_hash[:8]}>"


#: 数据保留窗口（D3）：到期未激活账号的学习数据保留天数。做成模块常量
#: 而非配置键，是因为需求把它定为固定口径；后台物理清理开关另行配置。
DATA_RETENTION_DAYS = 30

#: 到期提醒邮件的去重标记键前缀（Redis 键，语义常量供任务与测试共用）。
TRIAL_MAIL_PREFIX = "trialmail"
