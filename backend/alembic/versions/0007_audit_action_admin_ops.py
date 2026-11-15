"""Widen the audit_logs.action CHECK constraint for the admin-security verbs.

Revision ID: 0007_audit_action_admin_ops
Revises: 0006_audit_action_payment
Create Date: 2026-10-13 00:00:00 UTC

WHY THIS MIGRATION EXISTS
-------------------------
Seven members were added to :class:`~app.models.enums.AuditAction` for the admin
console hardening: three login/password verbs, three two-step-verification verbs,
and one upload-rejection verb. ``audit_logs.action`` is a ``str_enum`` column --
VARCHAR plus a CHECK constraint -- whose literal list was frozen by 0001 and
widened by 0004 and 0006.

Without this migration the Python enum accepts the new verbs, the ORM sends them,
and PostgreSQL rejects every one with a ``ck_audit_logs_auditaction_enum``
violation. Because :func:`app.services.audit.write_audit` runs inside the
caller's transaction, that rejection aborts the whole request. On the admin login
path that would be actively harmful rather than merely noisy: a blocked
brute-force attempt would fail to record its audit row, so the operator would
never see the attack.

WHY DROP + ADD
--------------
PostgreSQL has no ``ALTER CONSTRAINT``; a CHECK is immutable. Dropping and
recreating inside one transaction (Alembic wraps the migration) rewrites no data
-- VARCHAR + CHECK stores plain text and only the validation rule changes. Every
value already stored stays legal because the new list is a strict superset.

WHY THE TOTP AND UPLOAD VERBS ARE HERE TOO
--------------------------------------------
Two-step verification and upload hardening land in later phases of the same
hardening effort. Including their verbs now means the constraint is widened once
instead of three times. ``audit_logs`` is a compliance table that grows without
bound, and each rebuild scans it to re-validate every existing row -- doing that
three times over three deploys is three times the window where a long-running
write blocks on the DDL lock.

REVERSIBILITY
-------------
``downgrade()`` restores the post-payment list. It fails if any row already
carries one of the seven admin verbs -- correct behaviour, since silently
deleting audit history to make a downgrade succeed would destroy a compliance
record. Delete those rows deliberately first if you truly need to go back.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0007_audit_action_admin_ops"
down_revision: str | None = "0006_audit_action_payment"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The constraint's NAME COMPONENT, not its full name. The project naming
#: convention (``ck_%(table_name)s_%(constraint_name)s``) renders it as
#: ``ck_audit_logs_auditaction_enum``; passing the rendered name here would make
#: the DROP target a constraint that does not exist.
_CONSTRAINT = "auditaction_enum"

#: Every value the constraint permitted after migration 0006 -- the original 29,
#: the four afdian verbs, and the seven payment verbs. Kept verbatim so
#: ``downgrade`` restores exactly what was there before this migration.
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
)

#: The seven admin-security verbs added by this batch. Each is well under the
#: column's VARCHAR(40) width, which ``str_enum(AuditAction, length=40)`` sets.
_NEW_VALUES: tuple[str, ...] = (
    "admin_login_failed",
    "admin_brute_force_blocked",
    "admin_password_changed",
    "admin_totp_enabled",
    "admin_totp_disabled",
    "admin_totp_failed",
    "upload_rejected",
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
    """Widen the constraint to include the admin-security audit verbs."""
    _replace_constraint(_OLD_VALUES + _NEW_VALUES)


def downgrade() -> None:
    """Restore the post-payment constraint.

    Fails if a row already uses one of the admin verbs. That is intentional:
    audit rows are a compliance record, and a downgrade must not quietly delete
    them to succeed.
    """
    _replace_constraint(_OLD_VALUES)
