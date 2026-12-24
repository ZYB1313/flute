"""Self-built library: parse quota, MinerU token pool, and parse jobs (v1.3).

Three tables, three different jobs
----------------------------------
* :class:`ParseQuota` — one row per user: the **lifetime** page pool plus a
  per-month ceiling. The operator sells permanent activation codes at a fixed
  price, so a monthly-*resetting* allowance would lose money on every long-lived
  account (measured: ~0.005 CNY/page of model cost). A lifetime pool makes the
  unit economics bounded; the monthly ceiling exists only to stop one user from
  draining MinerU's shared daily priority budget.
* :class:`MinerUToken` — the operator's MinerU API tokens. They are **not** a
  monetary balance: MinerU is free while in beta, but each account has a daily
  priority-page budget and tokens **expire**. So this table tracks today's page
  count, recent failures and the expiry date — the things that actually break
  the pipeline — rather than a fake currency balance.
* :class:`ParseJob` — one uploaded PDF's whole lifecycle, including the split
  parts, so a >200-page document can be resumed and retried part by part.

Why quota counts only *successful* pages
----------------------------------------
A failed parse costs the user nothing. Charging for failures would make the
retry button (which the operator explicitly asked for) feel like a penalty, and
would make MinerU's own congestion the user's problem. Pages are committed to
the ledger only when a part finishes successfully.

Key discipline (C7)
-------------------
``token_encrypted`` is Fernet ciphertext, same mechanism as the AI channels and
payment secrets. Plaintext exists only while the operator's form is in flight;
it never reaches the frontend, the logs, or a migration seed.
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
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPkMixin
from app.db.types import Guid, JsonDict


class ParseQuota(UUIDPkMixin, TimestampMixin, Base):
    """One user's parse allowance (lifetime pool + monthly ceiling).

    Attributes:
        user_id: owner, unique — one ledger per account.
        lifetime_pages: total pages granted for the account's whole life. Seeded
            from config when the row is first created, so raising the default
            later does not silently rewrite existing users' grants.
        used_pages: pages consumed by **successful** parses, ever.
        bonus_pages: extra pages an operator granted (support recovery, promos).
            Kept separate from ``lifetime_pages`` so the original grant stays
            auditable.
        month_pages: pages consumed in ``month_key``.
        month_key: the month ``month_pages`` belongs to (first day of month).
            Rolling it over is a write, not a cron job: whichever request notices
            a stale key resets the counter, so no scheduler is needed.
    """

    __tablename__ = "parse_quotas"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_parse_quotas_user_id"),
        {"comment": "用户自建库解析额度（终身池 + 月上限）"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    lifetime_pages: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1500, server_default=text("1500")
    )
    used_pages: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    bonus_pages: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    month_pages: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    month_key: Mapped[date] = mapped_column(Date, nullable=False)


class MinerUToken(UUIDPkMixin, TimestampMixin, Base):
    """One MinerU API token, with the state that actually governs scheduling.

    Attributes:
        name: operator-facing label, unique.
        token_encrypted: Fernet ciphertext (C7). Empty means unconfigured and the
            scheduler must skip the row.
        account_group: tokens sharing an account share its daily priority budget.
            The operator confirmed all current tokens belong to ONE account, so
            the pool is 2000 pages/day, not 3 x 2000. Scheduling sums per group.
        daily_priority_pages: the account's daily high-priority page budget.
        day_pages: pages submitted today under ``day_key``.
        day_key: the day ``day_pages`` belongs to; rolled over on write.
        expires_at: token expiry. MinerU tokens expire (14-90 days by policy),
            and an expired token fails every request — so the admin page warns
            before it happens instead of letting uploads break silently.
        enabled: operator on/off switch.
        success_count: cumulative successful parts.
        fail_count: cumulative failed parts (congestion signal).
        cooldown_until: temporary avoidance after repeated failures, so one bad
            token does not keep winning the "least congested" comparison.
        last_error: last upstream error code/message, for the admin page.
        last_used_at: last time this token was picked.
    """

    __tablename__ = "mineru_tokens"
    __table_args__ = (
        UniqueConstraint("name", name="uq_mineru_tokens_name"),
        Index("ix_mineru_tokens_enabled_group", "enabled", "account_group"),
        {"comment": "MinerU 解析令牌池（含每日额度与到期）"},
    )

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    token_encrypted: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    account_group: Mapped[str] = mapped_column(
        String(60), nullable=False, default="default", server_default=text("'default'")
    )
    daily_priority_pages: Mapped[int] = mapped_column(
        Integer, nullable=False, default=2000, server_default=text("2000")
    )
    day_pages: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    day_key: Mapped[date | None] = mapped_column(Date, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    success_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    fail_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    cooldown_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ParseJob(UUIDPkMixin, TimestampMixin, Base):
    """One uploaded PDF's lifecycle, from upload to a private library.

    Stages (``stage``): ``uploaded`` → ``splitting`` → ``parsing`` → ``merging``
    → ``building`` → ``importing`` → ``done``; ``failed`` and ``cancelled`` are
    terminal. The frontend polls this row, so ``stage`` plus ``progress`` is the
    whole progress contract — no separate websocket.

    Attributes:
        user_id: owner (C3 double key with space_id once the book exists).
        space_id: the private library created for this job, once imported.
        title: user-visible book name.
        filename: original upload name, for display only (never a path).
        storage_key: where the uploaded PDF lives (``selfbuild/{user}/{job}.pdf``).
        page_count: total pages detected before splitting.
        part_count: how many MinerU parts the document was split into.
        stage: coarse pipeline stage, drives the progress bar.
        progress: 0-100, computed from finished parts and stage weights.
        status: ``pending`` / ``running`` / ``success`` / ``failed`` / ``cancelled``.
        error_code: machine-readable failure cause (see parse_errors mapping).
        error_detail: human-readable explanation shown to the user (K4).
        retry_count: how many times the user pressed retry.
        parts_json: per-part state ``[{index, pages, task_id, state, error}]`` so
            a retry re-submits only the parts that failed.
        report_json: final report — image funnel stats, machine-check findings,
            source map, excluded items. This is where 冲突① keeps the original
            skill's "show the user" gates visible.
        tokens_used: model tokens consumed, for the operator's cost view.
        charged_pages: pages actually deducted from the user's quota.
        started_at: when the worker first began running this job (v1.2.5).
        finished_at: when the job reached any terminal state (v1.2.5).
    """

    __tablename__ = "parse_jobs"
    __table_args__ = (
        Index("ix_parse_jobs_user_created", "user_id", "created_at"),
        Index("ix_parse_jobs_status_stage", "status", "stage"),
        {"comment": "用户自建库解析任务（含拆分与重试）"},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Guid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    space_id: Mapped[uuid.UUID | None] = mapped_column(
        Guid, ForeignKey("spaces.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    filename: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    page_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    part_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    stage: Mapped[str] = mapped_column(
        String(24), nullable=False, default="uploaded", server_default=text("'uploaded'")
    )
    progress: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default=text("'pending'")
    )
    error_code: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    error_detail: Mapped[str] = mapped_column(String(600), nullable=False, default="")
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    parts_json: Mapped[list] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    #: 1.2.1 任务五b：多文件有序批次 ``[{index, filename, storage_key, pages,
    #: done, charged, role}]``。空列表=旧单文件任务（读 storage_key）。顺序即
    #: 用户上传顺序，建库时按序合并成一个库。v2.1.1（契约7）：``role`` 为
    #: ``textbook``（教材/PPT）| ``bank``（习题/题库），缺省 textbook；含 bank
    #: 时练习以题库原题为主、不足才自命。
    files_json: Mapped[list] = mapped_column(
        JsonDict, nullable=False, default=list, server_default=text("'[]'")
    )
    #: v3.6.0：建库颗粒度 ``coarse`` / ``standard`` / ``fine``，由用户上传时选择；
    #: 决定每批资料的长短与拆成多少篇笔记（见 setup_service.GRANULARITY）。
    granularity: Mapped[str] = mapped_column(
        String(16), nullable=False, default="standard", server_default=text("'standard'")
    )
    report_json: Mapped[dict] = mapped_column(
        JsonDict, nullable=False, default=dict, server_default=text("'{}'")
    )
    tokens_used: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    charged_pages: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    #: v1.2.5：任务耗时可见。started_at 在 worker 开跑时写入（重试不重置），
    #: finished_at 在 success/failed/cancelled 任一终态写入；管理端据此算耗时。
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


__all__ = ["MinerUToken", "ParseJob", "ParseQuota"]
