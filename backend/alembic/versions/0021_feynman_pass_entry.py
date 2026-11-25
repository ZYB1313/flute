"""Widen learning_entries.entry_type CHECK for the feynman_pass member.

Revision ID: 0021_feynman_pass_entry
Revises: 0020_feynman_prompt_v1_1
Create Date: 2026-11-22

1.2 skill replacement: the new feynman skill writes the board even when every
question was answered correctly (F73 / 冲突⑤). Those "passed" concepts land as
``entry_type='feynman_pass'`` rows so the mastery aggregation can flip the
concept to 🟢 and count one correct attempt.

``learning_entries.entry_type`` is a ``str_enum`` column: VARCHAR + a CHECK whose
literal list was baked in at 0011. Without this migration the Python enum accepts
``feynman_pass``, the ORM sends it, and PostgreSQL rejects the insert inside the
caller's transaction -- aborting the whole closing request. Same failure shape
the audit-verb migrations (0004/0006/0007/0009) exist to prevent.

``severity`` needs NO migration: it is deliberately a plain VARCHAR (values come
from model output, validated in the service layer), so the new fifth severity
「讲后仍未通过」 is accepted without a schema change.

DROP + ADD: PostgreSQL has no ALTER CONSTRAINT. The new list is a strict superset,
so every stored value stays legal and no data is rewritten.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0021_feynman_pass_entry"
down_revision: str | None = "0020_feynman_prompt_v1_1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: NAME COMPONENT, not the rendered name. naming_convention renders it as
#: ``ck_learning_entries_entrytype_enum`` (see 0011).
_CONSTRAINT = "entrytype_enum"

#: Values permitted after 0011, verbatim, so downgrade restores exactly them.
_OLD_VALUES: tuple[str, ...] = (
    "weakness",
    "concept",
    "quiz",
    "feynman",
    "widget_quiz",
)

_NEW_VALUES: tuple[str, ...] = ("feynman_pass",)


def _replace_constraint(values: tuple[str, ...]) -> None:
    """Drop and recreate the entry_type CHECK with ``values``.

    Args:
        values: literals the constraint should permit. Developer-written
        constants, never user input; single quotes doubled for safety.
    """
    quoted = ", ".join("'" + v.replace("'", "''") + "'" for v in values)
    op.drop_constraint(_CONSTRAINT, "learning_entries", type_="check")
    op.create_check_constraint(
        _CONSTRAINT,
        "learning_entries",
        f"entry_type IN ({quoted})",
    )


def upgrade() -> None:
    """Widen the constraint to include feynman_pass."""
    _replace_constraint(_OLD_VALUES + _NEW_VALUES)


def downgrade() -> None:
    """Restore the post-0020 constraint.

    Fails if a row already uses feynman_pass -- intentional: learning rows are
    the user's record and a downgrade must not quietly delete them.
    """
    _replace_constraint(_OLD_VALUES)
