"""Widen the audit_logs.action CHECK constraint for the payment audit verbs.

Revision ID: 0006_audit_action_payment
Revises: 0005_payment_and_code_pool
Create Date: 2026-10-13 00:00:00 UTC

WHY THIS MIGRATION EXISTS
-------------------------
Seven members were added to :class:`~app.models.enums.AuditAction` for the
payment flow (order created, notification rejected, paid, cancelled, code locked,
code released, brute-force blocked). ``audit_logs.action`` is a ``str_enum``
column rendered as VARCHAR + a CHECK constraint whose literals were frozen by
migration 0001 and widened once by 0004.

Without this migration the Python enum accepts the new verbs, the ORM sends them,
and PostgreSQL rejects every one with a ``ck_audit_logs_auditaction_enum``
violation. Because :func:`app.services.audit.write_audit` runs inside the caller's
transaction, that rejection aborts the whole request -- a payment callback would
fail to record its audit row and, worse, the code-binding that shares its
transaction would roll back. This is precisely the defect 0004 documents, so the
same fix applies: drop and recreate the constraint as a strict superset.

WHY DROP + ADD
--------------
PostgreSQL has no ``ALTER CONSTRAINT``; a CHECK is immutable. Dropping and
recreating inside one transaction (Alembic wraps the migration) rewrites no data
-- VARCHAR + CHECK stores plain text and only the validation rule changes. Every
value already stored stays legal because the new list contains all of the old.

REVERSIBILITY
-------------
``downgrade()`` restores the pre-payment list. It fails if any row already carries
one of the seven payment verbs -- correct behaviour, since silently deleting audit
history to make a downgrade succeed would destroy a compliance record. Delete those
rows deliberately first if you truly need to go back.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0006_audit_action_payment"
down_revision: str | None = "0005_payment_and_code_pool"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The constraint's NAME COMPONENT, not its full name. See migration 0004 for why
#: passing an already-rendered name here breaks the DROP.
_CONSTRAINT = "auditaction_enum"

#: Every value the constraint permitted after migration 0004 -- the original 29
#: plus the four afdian verbs. Kept verbatim so ``downgrade`` restores exactly
#: what was there before this migration.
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
    "afdian_order_received",
    "afdian_code_issued",
    "afdian_email_bound",
    "afdian_webhook_rejected",
)

#: The seven payment verbs added by this batch.
_NEW_VALUES: tuple[str, ...] = (
    "payment_order_created",
    "payment_notify_rejected",
    "payment_paid",
    "payment_cancelled",
    "code_pool_locked",
    "code_pool_released",
    "activation_brute_force_blocked",
)


def _replace_constraint(values: tuple[str, ...]) -> None:
    """Drop and recreate the action CHECK constraint with ``values``.

    Args:
        values: the literals the constraint should permit.

    The literals are interpolated rather than bound because DDL cannot take
    parameters for a CHECK expression. That is safe here: every value comes from
    a module-level constant written by a developer, never from user input, and
    each is quoted with single quotes doubled so a value containing an apostrophe
    could not break out of its literal.
    """
    quoted = ", ".join("'" + v.replace("'", "''") + "'" for v in values)
    op.drop_constraint(_CONSTRAINT, "audit_logs", type_="check")
    op.create_check_constraint(
        _CONSTRAINT,
        "audit_logs",
        f"action IN ({quoted})",
    )


def upgrade() -> None:
    """Widen the constraint to include the payment audit verbs."""
    _replace_constraint(_OLD_VALUES + _NEW_VALUES)


def downgrade() -> None:
    """Restore the pre-payment constraint.

    Fails if a row already uses one of the payment verbs. That is intentional:
    audit rows are a compliance record, and a downgrade must not quietly delete
    them to succeed.
    """
    _replace_constraint(_OLD_VALUES)
