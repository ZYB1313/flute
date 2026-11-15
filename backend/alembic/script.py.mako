<%
    # Generate the timestamp in UTC inside the template rather than relying
    # on alembic's `${create_date}`.
    #
    # `create_date` is produced from alembic.ini's `timezone` setting, but
    # that value is handed to datetime.tzinfo, which does not accept the
    # string "UTC" (it fails with "Can't locate timezone: UTC") and needs
    # either an IANA name or a tzinfo object. An IANA name in turn requires
    # a tz database, which python:3.12-slim does not ship.
    #
    # datetime.timezone.utc has no such dependency, so this works identically
    # on a Windows host (Asia/Shanghai) and in a slim Linux container (UTC).
    from datetime import datetime, timezone
    created_utc = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S %Z')
%>\
"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${created_utc}

Every migration in this project must be reversible: ``downgrade()`` restores
the previous state exactly. A migration whose ``downgrade()`` is a bare
``pass`` is treated as a defect -- rolling back is how a failed deploy is
recovered from, so an unrecoverable deploy is not an acceptable failure mode.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Autogenerate detects dialect-specific types (hence the postgresql import
# below being injected into `${imports}`) but does NOT emit an import for
# `FetchedValue`. A column declared with `server_default=FetchedValue()`
# therefore renders as a bare `FetchedValue()` and fails at run time with
# `NameError: name 'FetchedValue' is not defined`. Importing it here
# unconditionally is what makes generated migrations runnable.
from sqlalchemy.schema import FetchedValue  # noqa: F401

${imports if imports else ""}

# Alembic revision identifiers. Do not rename: alembic looks these up by name.
revision: str = ${repr(up_revision)}
down_revision: str | None = ${repr(down_revision)}
branch_labels: str | Sequence[str] | None = ${repr(branch_labels)}
depends_on: str | Sequence[str] | None = ${repr(depends_on)}


def upgrade() -> None:
    """Apply the schema change."""
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    """Revert the change applied by :func:`upgrade`.

    Must restore the exact previous state. If a migration is ever found to be
    un-revertible, that is a bug to fix here rather than a reason to leave
    ``pass`` behind.
    """
    ${downgrades if downgrades else "pass"}
