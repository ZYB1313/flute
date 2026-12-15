"""Add solve_error_items.explain_history for leveled error explanations (v2.1.1).

Revision ID: 0048_solve_explain_tiers_v211
Revises: 0047_solve_error_hint_history
Create Date: 2026-12-15 00:00:00 UTC

WHY THIS MIGRATION EXISTS
-------------------------
V2.1.1 turns the correction panel's one-shot explanation into a leveled
"进一步解释" flow: each successful step2 stream appends one
``{level, explanation_md}`` entry so the next click deepens the explanation
(L1 direction -> L2 concept -> L3 key transformation) instead of regenerating
the same text. The history lives on the item row (auto-composed items carry
``attempt_id = NULL`` and cannot use ``solve_events``), mirroring the
``hint_history`` pattern from 0047.

The column is NOT NULL with server default ``'[]'`` -- existing rows are
backfilled by PostgreSQL. The student projection exposes only the LEVEL
COUNT (``explanation_level``), never the history payloads (V-F3 discipline
unchanged).

REVERSIBILITY
-------------
``downgrade()`` drops the column. Explanation history is regenerable, so no
student work product is lost.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0048_solve_explain_tiers_v211"
down_revision: str | None = "0047_solve_error_hint_history"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the append-only explanation history column."""
    op.add_column(
        "solve_error_items",
        sa.Column(
            "explain_history",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )


def downgrade() -> None:
    """Drop the explanation history column (regenerable data only)."""
    op.drop_column("solve_error_items", "explain_history")
