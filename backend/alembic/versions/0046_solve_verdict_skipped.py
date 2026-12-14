"""Widen the solve_steps.verdict CHECK for the student-initiated skip (v2.0.5).

Revision ID: 0046_solve_verdict_skipped
Revises: 0045_channel_delete_audit
Create Date: 2026-12-14 00:00:00 UTC

WHY THIS MIGRATION EXISTS
-------------------------
The site owner asked for a "跳过本步" button under the AI-hint orb with a
second confirmation. :class:`~app.models.enums.SolveVerdict` gains ``SKIPPED``
so an explicitly skipped key step is recorded as its own verdict -- separate
from ``uncertain`` (the system could not judge) because skipping is the
student's deliberate choice, and the completion summary counts it separately.

``solve_steps.verdict`` is VARCHAR + a CHECK constraint whose literal list was
frozen by 0042_solve_core_v2 (correct/incorrect/uncertain) and never widened.
Without this migration the Python enum accepts ``skipped``, the ORM sends it,
and PostgreSQL rejects the insert with a ``ck_solve_steps_solveverdict_enum``
violation -- the skip request itself would abort.

WHY DROP + ADD
--------------
PostgreSQL CHECK constraints are immutable; drop + recreate inside the
migration transaction rewrites no data. The new list is a strict superset of
the old one, so every stored row stays legal. Literals are frozen text, never
imported from the live enum (project parity discipline).

REVERSIBILITY
-------------
``downgrade()`` restores the post-0042 list. It fails if any row already
carries ``skipped`` -- intentional: a downgrade must not silently delete
student attempt history to succeed.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0046_solve_verdict_skipped"
down_revision: str | None = "0045_channel_delete_audit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Constraint NAME COMPONENT (rendered ``ck_solve_steps_solveverdict_enum`` by
#: the project naming convention); passing the rendered name would miss DROP.
_CONSTRAINT = "solveverdict_enum"

#: Full literal list after 0042_solve_core_v2 (frozen text).
_OLD_VALUES: tuple[str, ...] = ("correct", "incorrect", "uncertain")

#: The verdict added by this migration (7 chars, inside VARCHAR(32)).
_NEW_VALUES: tuple[str, ...] = ("skipped",)


def _replace_constraint(values: tuple[str, ...]) -> None:
    """Drop and recreate the verdict CHECK with ``values`` (developer constants
    only; single quotes doubled so a literal cannot break out)."""
    quoted = ", ".join("'" + v.replace("'", "''") + "'" for v in values)
    op.drop_constraint(_CONSTRAINT, "solve_steps", type_="check")
    op.create_check_constraint(_CONSTRAINT, "solve_steps", f"verdict IN ({quoted})")


def upgrade() -> None:
    """Widen the constraint to include skipped."""
    _replace_constraint(_OLD_VALUES + _NEW_VALUES)


def downgrade() -> None:
    """Restore the post-0042 constraint; fails if skipped rows exist."""
    _replace_constraint(_OLD_VALUES)
