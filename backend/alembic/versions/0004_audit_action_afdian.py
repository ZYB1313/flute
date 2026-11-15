"""Widen the audit_logs.action CHECK constraint for the afdian audit verbs.

Revision ID: 0004_audit_action_afdian
Revises: 0003_afdian_orders
Create Date: 2026-10-06 00:00:00 UTC

WHY THIS MIGRATION IS NOT OPTIONAL
----------------------------------
``audit_logs.action`` is a ``str_enum`` column, which renders as VARCHAR plus a
CHECK constraint listing every permitted literal. Those literals are baked in at
CREATE TABLE time, so migration 0001 permanently carries the 29 values that
existed when it was written.

Four members were later added to :class:`~app.models.enums.AuditAction` for the
afdian sales channel. The Python enum accepted them, the ORM happily sent them,
and PostgreSQL rejected every one:

    new row for relation "audit_logs" violates check constraint
    "ck_audit_logs_auditaction_enum"
    DETAIL: Failing row contains (30, null, afdian_order_received, ...)

Because ``write_audit`` runs inside the caller's transaction, that rejection
aborted the whole request — the afdian order-intake flow returned 409 and issued
no codes at all. Not a partial failure: the feature was simply dead on any
database built by the migrations.

WHY THE TEST SUITE DID NOT CATCH IT
-----------------------------------
``tests/conftest.py`` builds its schema with ``Base.metadata.create_all``, which
reads the CURRENT models and therefore always emits the up-to-date constraint.
Production is built by these frozen migration scripts. The two paths disagreed,
and nothing compared them — 138 tests passed while the feature was broken.

``tests/test_migration_model_parity.py`` now closes that gap by running
``alembic upgrade head`` against a scratch database and comparing every enum
column's constraint against the model. This migration is what makes it pass.

WHY DROP + ADD RATHER THAN ALTER
--------------------------------
PostgreSQL has no ``ALTER CONSTRAINT``. A CHECK constraint is immutable, so
widening it means dropping and recreating. The window between the two statements
is inside one transaction (Alembic wraps the migration), and the column's data is
untouched — no row is rewritten, because VARCHAR + CHECK stores plain text and
only the *validation rule* changes. Every value already stored remains legal:
the new constraint is a strict superset of the old one.

REVERSIBILITY
-------------
``downgrade()`` restores the original 29-value constraint. It will fail if any
row already carries one of the four afdian verbs — correct behaviour, since
silently deleting audit history to make a downgrade succeed would destroy a
compliance record. Drop those rows deliberately first if you truly need to go
back.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004_audit_action_afdian"
down_revision: str | None = "0003_afdian_orders"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The constraint's NAME COMPONENT, not its full name.
#:
#: Alembic applies the project's naming convention
#: (``ck_%(table_name)s_%(constraint_name)s``, see ``app/db/base.py``) to BOTH
#: ``drop_constraint`` and ``create_check_constraint``. Passing the already-
#: rendered name therefore produces ``ck_audit_logs_ck_audit_logs_...`` and the
#: DROP fails with "constraint does not exist". Passing the bare component
#: renders to ``ck_audit_logs_auditaction_enum`` on both sides, which is also
#: what ``str_enum`` named it in migration 0001 — so drop and recreate line up.
_CONSTRAINT = "auditaction_enum"

#: The 29 values migration 0001 baked in. Kept verbatim so ``downgrade`` can
#: restore exactly what was there.
_OLD_VALUES: tuple[str, ...] = (
    "login",
    "login_failed",
    "logout",
    "code_sent",
    "register",
    "token_refresh",
    "session_kicked",
    "node_read",
    "node_create",
    "node_update",
    "node_delete",
    "node_publish",
    "node_rollback",
    "import_start",
    "import_done",
    "git_sync",
    "code_generate",
    "code_revoke",
    "code_extend",
    "user_disable",
    "license_extend",
    "config_update",
    "view_share",
    "share_create",
    "asset_download",
    "account_delete",
    "rate_limited",
    "devtools_alert",
    "burst_alert",
)

#: The four afdian verbs added for the sales channel.
_NEW_VALUES: tuple[str, ...] = (
    "afdian_order_received",
    "afdian_code_issued",
    "afdian_email_bound",
    "afdian_webhook_rejected",
)


def _replace_constraint(values: tuple[str, ...]) -> None:
    """Drop and recreate the action CHECK constraint with ``values``.

    Args:
        values: the literals the constraint should permit.

    The literals are interpolated rather than bound as parameters because DDL
    cannot take parameters for a CHECK expression. That is safe here: every value
    comes from a module-level constant written by a developer, never from user
    input, and each is quoted individually with single quotes doubled so a value
    containing an apostrophe could not break out of its literal.
    """
    quoted = ", ".join("'" + v.replace("'", "''") + "'" for v in values)
    op.drop_constraint(_CONSTRAINT, "audit_logs", type_="check")
    op.create_check_constraint(
        _CONSTRAINT,
        "audit_logs",
        f"action IN ({quoted})",
    )


def upgrade() -> None:
    """Widen the constraint to include the afdian audit verbs."""
    _replace_constraint(_OLD_VALUES + _NEW_VALUES)


def downgrade() -> None:
    """Restore the original 29-value constraint.

    Fails if a row already uses one of the afdian verbs. That is intentional:
    audit rows are a compliance record, and a downgrade must not quietly delete
    them to succeed.
    """
    _replace_constraint(_OLD_VALUES)
