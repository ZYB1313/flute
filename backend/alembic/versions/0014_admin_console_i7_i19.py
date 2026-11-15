"""Admin console I7-I19: soft delete, task states, archive idempotency.

Revision ID: 0014_admin_console_i7_i19
Revises: 0013_prompt_templates
Create Date: 2026-11-14

Four changes, each tied to a clause that cannot be implemented without it.

1. ``nodes.deleted_at`` (I13)
   The file tree must show soft-deleted documents greyed out and still
   displayed, because they keep carrying highlight anchors that can be
   resolved. A physical delete cannot express that: the row is gone, the
   anchors CASCADE away with it, and "restore" has nothing to restore.
   NULL means live, which is the only truthful value for every existing row.

   The partial index covers ``deleted_at IS NULL`` only. Every reader-side
   query (search, graph, tag counts, AI retrieval) filters on that predicate,
   and the overwhelming majority of rows are live -- indexing the deleted
   minority would cost writes without helping a single hot query.

2. ``upload_batches.status`` gains ``queued`` and ``partial_success`` (I12)
   I12 nails the state set to queued/running/success/partial_success/failed.
   The pre-existing enum used ``pending`` and ``partial``. Both spellings are
   kept rather than renamed: rows already on disk carry the old values, and a
   rename would either fail the CHECK or silently rewrite history. The API
   layer maps the legacy pair onto the I12 names on the way out, so the wire
   contract is exactly what I12 asks for while old rows stay readable.

   ``str_enum`` renders as VARCHAR + CHECK with the literals baked in at
   CREATE TABLE time, so the constraint MUST be dropped and recreated here.
   ``tests/test_migration_model_parity.py`` exists precisely because a prior
   batch added enum members without this step and shipped a broken audit
   write while the whole suite stayed green.

3. ``upload_batches.archive_sha256`` (I11)
   I11 requires that re-uploading the SAME archive answers "already imported,
   no changes" without re-running the pipeline. The existing idempotency is
   per-FILE (``nodes.sha256``), which still walks every entry, re-parses and
   re-indexes -- seconds of work for a book that has not changed. A digest of
   the archive itself lets the endpoint answer before any extraction happens.

   Indexed because the lookup is "has this exact archive been imported into
   this space before", i.e. a two-column equality probe on the hot upload path.

4. New ``audit_logs.action`` members (I19)
   I19 audits who uploaded / deleted / changed a Key, and nothing else. The
   console needs verbs for soft delete, restore, single-file replace, channel
   create / key rotation / enable-disable, and temp-dir cleanup. Reusing
   NODE_DELETE for both soft and hard deletion would make "what did the
   operator actually do" unanswerable from the log.

``downgrade`` reverses all four. The enum narrowing deletes nothing: it only
refuses future writes of the new values, and the CHECK is recreated with the
old literal list after any rows carrying new values are folded back onto their
legacy equivalents.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0014_admin_console_i7_i19"
down_revision: str | None = "0013_prompt_templates"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


#: Upload states AFTER this revision. Order matches ``UploadStatus``.
_UPLOAD_STATES = (
    "pending",
    "queued",
    "running",
    "success",
    "partial",
    "partial_success",
    "failed",
    "cancelled",
)

#: Upload states BEFORE this revision.
_UPLOAD_STATES_OLD = ("pending", "running", "success", "partial", "failed", "cancelled")

#: Audit verbs added by this revision.
_NEW_AUDIT_ACTIONS = (
    "node_soft_delete",
    "node_restore",
    "node_replace",
    "channel_create",
    "channel_key_rotate",
    "channel_toggle",
    "tag_create",
    "tag_update",
    "tag_delete",
    "temp_cleanup",
    "import_retry",
)

#: Every audit verb allowed BEFORE this revision, copied from 0009 (the last
#: migration that widened the constraint) plus the ones added since. Kept as an
#: explicit tuple rather than read from the model: the migration must be frozen
#: text, otherwise a future model edit would silently rewrite what this
#: migration means.
_OLD_AUDIT_ACTIONS = (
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
    "user_enable",
    "license_extend",
    "config_update",
    "view_share",
    "view_share_revoked",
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


def _check_sql(column: str, values: Sequence[str]) -> str:
    """Render a CHECK constraint body for a VARCHAR enum column.

    Args:
        column: column name.
        values: allowed literals.

    Returns:
        str: the constraint expression, matching what ``str_enum`` emits.
    """
    literals = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({literals})"


def _swap_check(table: str, column: str, name: str, values: Sequence[str]) -> None:
    """Drop and recreate one enum CHECK constraint.

    ``name`` is the **unrendered** constraint name (``uploadstatus_enum``), not
    the ``ck_<table>_<name>`` form PostgreSQL stores. ``op.create_check_constraint``
    applies the naming convention itself; passing the rendered name would make
    it prefix a second time and the next migration could no longer find it.
    This matches what 0009 does for ``auditaction_enum``.

    Args:
        table: table name.
        column: column name.
        name: unrendered constraint name.
        values: the new allowed literals.
    """
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, _check_sql(column, values))


def upgrade() -> None:
    """Apply the four changes."""
    # 1. Soft delete (I13).
    op.add_column(
        "nodes",
        sa.Column(
            "deleted_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="I13 soft delete; NULL means live. Keeps highlight anchors resolvable.",
        ),
    )
    op.create_index(
        "ix_nodes_live",
        "nodes",
        ["space_id"],
        unique=False,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    # 2. Task states (I12).
    _swap_check("upload_batches", "status", "uploadstatus_enum", _UPLOAD_STATES)

    # 3. Whole-archive idempotency (I11).
    op.add_column(
        "upload_batches",
        sa.Column(
            "archive_sha256",
            sa.String(length=64),
            nullable=True,
            comment="I11 digest of the uploaded archive; same digest = no re-run.",
        ),
    )
    op.create_index(
        "ix_upload_batches_space_archive",
        "upload_batches",
        ["space_id", "archive_sha256"],
        unique=False,
    )

    # 4. Audit verbs (I19).
    _swap_check(
        "audit_logs",
        "action",
        "auditaction_enum",
        (*_OLD_AUDIT_ACTIONS, *_NEW_AUDIT_ACTIONS),
    )


def downgrade() -> None:
    """Reverse the four changes."""
    _swap_check("audit_logs", "action", "auditaction_enum", _OLD_AUDIT_ACTIONS)

    op.drop_index("ix_upload_batches_space_archive", table_name="upload_batches")
    op.drop_column("upload_batches", "archive_sha256")

    # Fold the new spellings back onto their legacy equivalents BEFORE narrowing
    # the constraint, otherwise the CHECK would reject the rows still on disk.
    op.execute(
        "UPDATE upload_batches SET status = 'pending' WHERE status = 'queued'"
    )
    op.execute(
        "UPDATE upload_batches SET status = 'partial' WHERE status = 'partial_success'"
    )
    _swap_check("upload_batches", "status", "uploadstatus_enum", _UPLOAD_STATES_OLD)

    op.drop_index("ix_nodes_live", table_name="nodes")
    op.drop_column("nodes", "deleted_at")
