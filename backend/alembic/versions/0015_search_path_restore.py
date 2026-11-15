"""Pin search_path on the search functions so backups are restorable (J4).

Revision ID: 0015_search_path_restore
Revises: 0014_admin_console_i7_i19
Create Date: 2026-11-15

The defect this fixes
---------------------
The J4 restore drill failed with::

    ERROR: function kb_is_cjk(text) does not exist
    CONTEXT: SQL function "kb_bigram_tokenize" during inlining
    Command was: CREATE TABLE public.node_contents (... search_vector ...)

even though ``kb_is_cjk`` had demonstrably been created moments earlier (the
drill verified it was present in ``pg_proc``). Reordering the restore list did
not help, because ordering was never the problem.

The real cause: ``kb_bigram_tokenize`` is a LANGUAGE sql function whose body
references ``kb_is_cjk`` **unqualified**. PostgreSQL validates SQL function
bodies at CREATE time, resolving names against the current ``search_path``.
``pg_restore`` deliberately runs with an empty search path (so that a dump
cannot hijack objects via a malicious schema), which means the unqualified
reference cannot resolve — regardless of creation order.

The fix is the one PostgreSQL's own documentation recommends for exactly this
situation: attach ``SET search_path = public, pg_temp`` to the function. The
body then resolves against a known path no matter what the restoring session
uses. ``pg_temp`` is listed last so a temporary object cannot shadow a real one.

Why a new migration instead of editing 0002
-------------------------------------------
0002 has already run on every existing database. Editing it would change what
that revision means for anyone who already applied it, and their functions
would keep the broken definition. A forward migration repairs old and new
databases alike.

Only the search_path option changes. The function bodies are copied verbatim
from 0002 — this migration must not alter tokenisation behaviour, because
``node_contents.search_vector`` is a STORED generated column and any change in
output would silently invalidate every existing index entry.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0015_search_path_restore"
down_revision: str | None = "0014_admin_console_i7_i19"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


#: The functions that participate in the generated search_vector expression.
#: kb_is_cjk is included for symmetry: it is leaf-level today, but pinning it
#: costs nothing and protects against a future body that references something.
_TARGETS = (
    "kb_is_cjk(text)",
    "kb_bigram_tokenize(text)",
    "kb_search_vector(text)",
    "kb_search_vector(text, text)",
)


#: J5: high-churn tables get fillfactor=80 so HOT updates can reuse the page
#: instead of writing a new tuple elsewhere. 0010/0011 already set this on
#: channel_usage / learning_entries / highlights; these are the remaining ones
#: that are UPDATEd on a hot path.
#:
#: login_sessions.last_used_at is written on every token refresh, users on every
#: TOTP use, and the three payment-side tables on every state transition. Without
#: headroom each update relocates the tuple and bloats both table and indexes.
_HOT_TABLES = (
    "login_sessions",
    "users",
    "payment_orders",
    "activation_codes",
    "licenses",
)


def upgrade() -> None:
    """Pin search_path on each search function, and set fillfactor."""
    for signature in _TARGETS:
        # ALTER FUNCTION ... SET is metadata-only: it does not rewrite the body
        # and does not touch the generated column, so no reindex is needed.
        op.execute(
            f"ALTER FUNCTION public.{signature} SET search_path = public, pg_temp"
        )

    for table in _HOT_TABLES:
        # SET (fillfactor) only affects FUTURE page writes; it does not rewrite
        # existing pages, so this is instant and needs no VACUUM FULL.
        op.execute(f"ALTER TABLE {table} SET (fillfactor = 80)")


def downgrade() -> None:
    """Restore the session-default search_path behaviour and fillfactor."""
    for table in _HOT_TABLES:
        op.execute(f"ALTER TABLE {table} RESET (fillfactor)")
    for signature in _TARGETS:
        op.execute(f"ALTER FUNCTION public.{signature} RESET search_path")
