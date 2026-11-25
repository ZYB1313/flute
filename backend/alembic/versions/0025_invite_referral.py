"""Referral / invite columns on users (v1.5).

Revision ID: 0025_invite_referral
Revises: 0024_credits_and_shop
Create Date: 2026-11-24

Two nullable columns, so every existing account keeps working untouched:

* ``invite_code`` — the code this user shares. Unique when set; NULL until the
  user first opens the invite panel (lazy mint). PostgreSQL treats NULLs as
  distinct, so "unique + nullable" expresses exactly "filled-in codes must not
  collide, unfilled accounts are unlimited".
* ``invited_by_id`` — whose code this account registered with. SET NULL on
  inviter deletion so removing an account never cascades away the invitee.

No data backfill: existing users simply have no code / no inviter.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0025_invite_referral"
down_revision: str | None = "0024_credits_and_shop"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("invite_code", sa.String(length=16), nullable=True))
    op.add_column("users", sa.Column("invited_by_id", sa.Uuid(), nullable=True))
    op.create_index("ix_users_invite_code", "users", ["invite_code"], unique=True)
    op.create_index("ix_users_invited_by_id", "users", ["invited_by_id"], unique=False)
    op.create_foreign_key(
        "fk_users_invited_by_id_users",
        "users",
        "users",
        ["invited_by_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_users_invited_by_id_users", "users", type_="foreignkey")
    op.drop_index("ix_users_invited_by_id", table_name="users")
    op.drop_index("ix_users_invite_code", table_name="users")
    op.drop_column("users", "invited_by_id")
    op.drop_column("users", "invite_code")
