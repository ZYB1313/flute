"""Widen the audit_logs.action CHECK constraint for the enable/revoke verbs.

Revision ID: 0009_audit_action_enable_revoke
Revises: 0008_admin_totp
Create Date: 2026-11-09 00:00:00 UTC

WHY THIS MIGRATION EXISTS
-------------------------
Two members were added to :class:`~app.models.enums.AuditAction` so that the
admin console's write operations could be audited at all:

* ``user_enable``        -- re-enabling a disabled account
* ``view_share_revoked`` -- an admin force-killing a public share link

``audit_logs.action`` is a ``str_enum`` column: VARCHAR plus a CHECK constraint
whose literal list is baked in at CREATE TABLE time and has been widened by
0004, 0006 and 0007. Without this migration the Python enum accepts both verbs,
the ORM sends them, and PostgreSQL rejects every insert with a
``ck_audit_logs_auditaction_enum`` violation. Because
:func:`app.services.audit.write_audit` runs inside the CALLER's transaction,
that rejection aborts the whole request -- so enabling a user account would fail
with a 500, and revoking a leaked share link would fail too. Both are the exact
operations an operator performs while handling an incident.

WHY NOT REUSE THE EXISTING VERBS
--------------------------------
``user_disable`` and ``view_share`` already exist and are semantically the
OPPOSITE of these two actions. Reusing them with a detail flag would make the
admin audit filter return both directions for one dropdown value, so
"who re-enabled this account" and "which share links did we kill" would each
require reading JSON detail payloads row by row. A compliance log whose verbs
mean the opposite of what they say is worse than one with a gap in it.

WHY DROP + ADD
--------------
PostgreSQL has no ``ALTER CONSTRAINT``; a CHECK is immutable. Dropping and
recreating inside one transaction (Alembic wraps the migration) rewrites no data
-- VARCHAR + CHECK stores plain text and only the validation rule changes. Every
value already stored stays legal because the new list is a strict superset.

REVERSIBILITY
-------------
``downgrade()`` restores the post-0008 list. It fails if any row already carries
one of the two new verbs -- correct behaviour, since silently deleting audit
history to make a downgrade succeed would destroy a compliance record. Delete
those rows deliberately first if you truly need to go back.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0009_audit_action_enable_revoke"
down_revision: str | None = "0008_admin_totp"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The constraint's NAME COMPONENT, not its full name. The project naming
#: convention (``ck_%(table_name)s_%(constraint_name)s``) renders it as
#: ``ck_audit_logs_auditaction_enum``; passing the rendered name here would make
#: the DROP target a constraint that does not exist.
_CONSTRAINT = "auditaction_enum"

#: Every value the constraint permitted after migration 0007. Kept verbatim so
#: ``downgrade`` restores exactly what was there before this one.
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
    "payment_order_created",
    "payment_notify_rejected",
    "payment_paid",
    "payment_cancelled",
    "code_pool_locked",
    "code_pool_released",
    "activation_brute_force_blocked",
    "admin_login_failed",
    "admin_brute_force_blocked",
    "admin_password_changed",
    "admin_totp_enabled",
    "admin_totp_disabled",
    "admin_totp_failed",
    "upload_rejected",
)

#: The two verbs added by this migration. ``view_share_revoked`` is the longest
#: at 18 characters, well inside the column's VARCHAR(40) width, which
#: ``str_enum(AuditAction, length=40)`` sets.
_NEW_VALUES: tuple[str, ...] = (
    "user_enable",
    "view_share_revoked",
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
    """Widen the constraint to include the enable and revoke verbs."""
    _replace_constraint(_OLD_VALUES + _NEW_VALUES)


def downgrade() -> None:
    """Restore the post-0008 constraint.

    Fails if a row already uses one of the two new verbs. That is intentional:
    audit rows are a compliance record, and a downgrade must not quietly delete
    them to succeed.
    """
    _replace_constraint(_OLD_VALUES)
