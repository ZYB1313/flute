"""Guard cross-space wikilinks (H3).

Revision ID: 0012_cross_space_link_guard
Revises: 0011_user_learning_tables
Create Date: 2026-11-10

H3 requires that a wikilink pointing into ANOTHER space is refused at parse
time rather than recorded as a link. Before this revision
``parse_pipeline._replace_links`` resolved the target only within the source
node's own space, so a cross-space title fell through to the dangling branch and
produced a ``links`` row with ``dst_id = NULL``.

That row is not harmless. ``health_service.get_broken_links`` reports every
dangling edge, so the console would tell the operator "``动量`` is missing, go
create it" -- when ``动量`` already exists, in another book. Acting on the
report creates a duplicate document in the wrong library, which is precisely the
cross-book contamination H3 exists to prevent.

Refusing the edge alone is not enough either, because the renderer then cannot
tell two different situations apart:

* a title matching nothing anywhere -> a genuinely missing document, worth the
  struck-through dead-link styling;
* a title matching a document in ANOTHER book -> must be shown as plain text,
  since there is nothing for the reader to create and nothing they may open.

Both look identical once the ``links`` row is gone. ``cross_space_links`` records
the second case: the titles this node linked to that were refused because they
belong to another space.

Why JSONB and why on ``node_contents``
--------------------------------------
The list is a property of the parsed body, so it lives beside the body it was
derived from and is rebuilt by the same idempotent parse -- a re-import that
removes the cross-space link also clears the entry, with no separate
invalidation path to forget. It is NOT added to ``nodes``: that table is the
narrow one the file tree scans, and a body-derived list would widen every tree
query for no benefit (see the ``node_contents`` docstring in ``app/models``).

The column is NOT NULL with a ``'[]'`` server default, which is what makes it
safe to add to a table that already holds rows: every existing document lands on
an empty list, meaning "no refused links", the only truthful value for a body
parsed before this guard existed. The default is written as ``'[]'`` rather than
``'[]'::jsonb`` because the latter is PostgreSQL-only syntax and would break the
SQLite ``create_all`` path the test suite uses for non-migration assertions.

``downgrade`` drops the column outright. There is no data to preserve: the
titles are derived from the body, so a re-parse recreates them.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012_cross_space_link_guard"
down_revision: str | None = "0011_user_learning_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add ``node_contents.cross_space_links``."""
    op.add_column(
        "node_contents",
        sa.Column(
            "cross_space_links",
            # with_variant is required, not decorative: a bare ``sa.JSON()``
            # lands as ``json`` rather than ``jsonb``, which drifts from the
            # model's ``JsonDict`` and cannot be queried with the containment
            # operators the renderer's title lookup will eventually use.
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
            server_default=sa.text("'[]'"),
            comment="Titles refused by H3 because they belong to another space",
        ),
    )


def downgrade() -> None:
    """Remove ``node_contents.cross_space_links``."""
    op.drop_column("node_contents", "cross_space_links")
