#!/bin/sh
# Runs INSIDE the postgres container. Created as a file rather than an inline
# `docker exec sh -c '...'` because nested quoting through PowerShell mangles
# the SQL literals.
set -e

ARCHIVE="${1:-/backup/kbsite-db-drill.dump}"
DRILL="kbsite_drill_$(date -u +%Y%m%d%H%M%S)"

# Alpine's date has no %N (nanoseconds), so it printed a literal "N" and the
# arithmetic collapsed to 0. Use whole seconds and report ms from that; a
# sub-second drill legitimately rounds to 0, but at least it is not a lie
# caused by an unsupported format specifier.
START=$(date +%s)
psql -U kbsite -d postgres -c "CREATE DATABASE $DRILL;" >/dev/null

# Extensions the schema depends on must exist before replay.
#
# The archive contains CREATE EXTENSION statements, but replaying them can
# fail (permissions, or the extension already present in template1). When that
# happens pg_restore skips the entry and everything after it in the same
# dependency chain fails too — which is how a missing `unaccent` turned into
# "function kb_is_cjk does not exist" three steps later. Pre-creating them
# removes that whole class of cascade.
for ext in pg_trgm unaccent btree_gin; do
    psql -U kbsite -d "$DRILL" -c "CREATE EXTENSION IF NOT EXISTS $ext;" >/dev/null 2>&1 || true
done

# Reorder the restore list so dependencies come first.
#
# The defect this works around: node_contents.search_vector is a STORED
# generated column calling kb_bigram_tokenize, which calls kb_is_cjk.
# PostgreSQL inlines that expression during CREATE TABLE, so BOTH functions
# must already exist at that point. pg_dump emits functions in name order and
# "kb_bigram_tokenize" sorts BEFORE "kb_is_cjk" — a naive restore therefore
# dies with "function kb_is_cjk does not exist".
#
# Fix: pg_restore -L takes an editable table of contents. Move the kb_is_cjk
# line above kb_bigram_tokenize and replay in that order. This keeps the
# archive untouched and needs no pre-seeding (pre-seeding fails: --clean would
# drop the seeded function again, and without --clean replay hits "already
# exists").
pg_restore --list "$ARCHIVE" > /tmp/drill.toc
# Two passes: pull the kb_is_cjk line out, then re-insert it immediately before
# kb_bigram_tokenize. A single-pass awk with a hold variable silently dropped
# the line when the trigger did not match, which is worse than not reordering.
grep 'FUNCTION public kb_is_cjk' /tmp/drill.toc > /tmp/drill.dep || true
grep -v 'FUNCTION public kb_is_cjk' /tmp/drill.toc > /tmp/drill.rest
if [ -s /tmp/drill.dep ]; then
    awk -v dep="$(cat /tmp/drill.dep)" '
      /FUNCTION public kb_bigram_tokenize/ && !done { print dep; done = 1 }
      { print }
    ' /tmp/drill.rest > /tmp/drill.ordered.toc
else
    cp /tmp/drill.rest /tmp/drill.ordered.toc
fi

set +e
# -L: replay in the dependency-correct order computed above.
#
# No --exit-on-error: the pre-created extensions make CREATE EXTENSION emit
# "already exists", which is harmless but would abort the whole replay. Success
# is judged by ROW COUNTS below, which is the stronger check anyway — a restore
# that exits 0 into an empty database is not a pass.
pg_restore -U kbsite -d "$DRILL" --no-owner --no-privileges \
    -L /tmp/drill.ordered.toc "$ARCHIVE" 2>/tmp/drill.err
RC=$?
set -e

END=$(date +%s)
MS=$(( (END - START) * 1000 ))

# grep -c prints 0 AND exits 1 when there is no match; `|| echo 0` then appended
# a second line, producing "0\n0" and a shell arithmetic error. Take the first
# line only.
ERRS=$(grep -c 'error:' /tmp/drill.err 2>/dev/null | head -1)
ERRS=${ERRS:-0}
echo "restore_rc=$RC errors=$ERRS"
if [ "$ERRS" -gt 0 ]; then
    grep 'error:' /tmp/drill.err | head -5
fi

TABLES=$(psql -U kbsite -d "$DRILL" -tAc "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';")
USERS=$(psql -U kbsite -d "$DRILL" -tAc "SELECT count(*) FROM users;" 2>/dev/null || echo 0)
NODES=$(psql -U kbsite -d "$DRILL" -tAc "SELECT count(*) FROM nodes;" 2>/dev/null || echo 0)
VER=$(psql -U kbsite -d "$DRILL" -tAc "SELECT version_num FROM alembic_version;" 2>/dev/null || echo unknown)
SIZE=$(du -m "$ARCHIVE" | cut -f1)

echo "DRILL_RESULT rc=$RC archive_mb=$SIZE elapsed_ms=$MS tables=$TABLES users=$USERS nodes=$NODES alembic=$VER"

psql -U kbsite -d postgres -c "DROP DATABASE $DRILL WITH (FORCE);" >/dev/null
echo "drill db dropped"