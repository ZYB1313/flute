"""Add TOTP two-step verification columns to users.

Revision ID: 0008_admin_totp
Revises: 0007_audit_action_admin_ops
Create Date: 2026-11-02 00:00:00 UTC

WHAT THIS ADDS
--------------
Five columns on ``users``, all of them nullable or server-defaulted, so this is a
purely additive migration: no existing row is rewritten and no row can fail to
satisfy a new constraint.

* ``totp_secret_enc``  -- the admin's TOTP secret, encrypted.
* ``totp_enabled``     -- enrolment complete, second step enforced.
* ``totp_recovery_hashes`` -- digests of unused one-shot recovery codes.
* ``totp_last_used_at``    -- replay guard within the 30-second code window.
* ``totp_enabled_at``      -- when enrolment completed.

WHY THE SECRET IS ENCRYPTED INSTEAD OF HASHED
---------------------------------------------
Most credential columns in this schema store a digest (``password_hash``,
``code_hash``, ``refresh_token_hash``), because those values are only ever
compared. A TOTP secret is different: the server must recover the ORIGINAL to
compute the expected code for the current time step. A digest would make that
impossible, so the column holds ciphertext -- Fernet, under a key derived from
``SECRET_KEY`` with its own HKDF info string so it does not share key material
with the afdian activation-code key.

The consequence is worth stating plainly: this column is only as safe as
``SECRET_KEY``. That is still a meaningful improvement over plaintext, because a
database-only leak (a stolen dump, a read replica, a backup that escaped) no
longer yields working second factors. It does NOT protect against an attacker who
holds both the database and ``SECRET_KEY`` -- nothing stored server-side would.

WHY RECOVERY CODES ARE HASHED
-----------------------------
Recovery codes are compared, never recomputed, so they get the stronger treatment:
SHA-256 digests, matching how ``password_hash`` and ``refresh_token_hash`` are
stored. A database leak therefore does not hand over usable backup codes.

WHY NO INDEX
------------
None of these columns is ever a query predicate. The login path looks the user up
by email (already indexed) and then reads these fields off the row it has. An
index here would cost write throughput and storage for nothing.

REVERSIBILITY
-------------
``downgrade()`` drops the five columns. That destroys every admin's enrolled
second factor, which is exactly what a rollback of this feature means -- but it is
irreversible for those secrets, so re-enrolling is required afterwards. Do not
downgrade casually.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0008_admin_totp"
down_revision: str | None = "0007_audit_action_admin_ops"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the TOTP columns.

    ``totp_enabled`` carries a server default so the NOT NULL column can be added
    to a populated table without a rewrite and without leaving existing admins in
    an undefined state -- every account starts not-enrolled, which is the safe
    reading.
    """
    op.add_column(
        "users",
        sa.Column("totp_secret_enc", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column(
            "totp_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "users",
        # jsonb on PostgreSQL, json elsewhere -- same variant the models use, so
        # the schema matches what ``str_enum``/``JsonDict`` declare and the
        # migration-parity test stays green.
        sa.Column(
            "totp_recovery_hashes",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=True,
        ),
    )
    op.add_column(
        "users",
        sa.Column("totp_last_used_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("totp_enabled_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """Drop the TOTP columns.

    Destroys every enrolled second factor. That is the intended meaning of rolling
    this feature back, but it cannot be undone -- admins must re-enrol afterwards.
    """
    op.drop_column("users", "totp_enabled_at")
    op.drop_column("users", "totp_last_used_at")
    op.drop_column("users", "totp_recovery_hashes")
    op.drop_column("users", "totp_enabled")
    op.drop_column("users", "totp_secret_enc")
