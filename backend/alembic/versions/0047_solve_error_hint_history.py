"""Add solve_error_items.hint_history for leveled correction hints (v2.0.6).

Revision ID: 0047_solve_error_hint_history
Revises: 0046_solve_verdict_skipped
Create Date: 2026-12-14 00:00:00 UTC

WHY THIS MIGRATION EXISTS
-------------------------
V2.0.6 gives the correction panel a leveled AI-hint orb (mirroring the
practice panel). Hints must be idempotent per (item, level) so a repeated
click never re-bills. ``solve_events.attempt_id`` is NOT NULL while
auto-composed error items carry ``attempt_id = NULL``, so the cache lives
on the item row itself: an append-only JSON list ``[{level, hint_md}]``.

The column is NOT NULL with server default ``'[]'`` -- existing rows are
backfilled by PostgreSQL without a table rewrite beyond the default fill,
and the student projection / export never include it (V-F3 discipline is
unchanged: hints are handed out level by level through the hint endpoint).

REVERSIBILITY
-------------
``downgrade()`` drops the column. Cached hint text is regenerable, so no
student work product is lost.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0047_solve_error_hint_history"
down_revision: str | None = "0046_solve_verdict_skipped"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the append-only hint cache column."""
    op.add_column(
        "solve_error_items",
        sa.Column(
            "hint_history",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )


def downgrade() -> None:
    """Drop the hint cache column (regenerable data only)."""
    op.drop_column("solve_error_items", "hint_history")
