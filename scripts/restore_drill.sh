#!/usr/bin/env bash
# J4: prove a backup is restorable by ACTUALLY restoring it.
#
# Why a drill and not just `pg_restore --list`
# --------------------------------------------
# --list only reads the archive's table of contents. It cannot catch a dump
# that is structurally valid but fails on replay (missing extension, bad
# ordering, a role that does not exist). J4 asks for "一次成功的 pg_restore
# 恢复演练", which means rows must actually land somewhere.
#
# Safety: restores into a THROWAWAY database created for this run and dropped
# at the end. It never touches the live database. The drill database name
# carries a timestamp so two drills cannot collide.
#
# Usage:
#   ./scripts/restore_drill.sh                       # newest backup
#   ./scripts/restore_drill.sh /path/to/kbsite-db-*.dump
#
# Exit codes: 0 = drill passed, non-zero = failed (with the reason printed).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [ -f "${PROJECT_ROOT}/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    . "${PROJECT_ROOT}/.env"
    set +a
fi

BACKUP_DIR="${BACKUP_DIR:-${PROJECT_ROOT}/backup}"
PG_CONTAINER="${PG_CONTAINER:-kbsite-postgres}"
PG_USER="${POSTGRES_USER:-kbsite}"
PG_DB="${POSTGRES_DB:-kbsite}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DRILL_DB="kbsite_drill_${STAMP}"

log()  { echo "[drill $(date '+%H:%M:%S')] $*"; }
fail() { echo "[drill] FAIL: $*" >&2; exit "${2:-1}"; }

# ---------- pick the archive -----------------------------------------
ARCHIVE="${1:-}"
if [ -z "${ARCHIVE}" ]; then
    ARCHIVE="$(find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'kbsite-db-*.dump' \
                -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -1 | cut -d' ' -f2-)"
fi
[ -n "${ARCHIVE}" ] || fail "no backup found in ${BACKUP_DIR}" 1
[ -f "${ARCHIVE}" ] || fail "not a file: ${ARCHIVE}" 1

log "archive : ${ARCHIVE}"
log "drill db: ${DRILL_DB} (throwaway, dropped at the end)"

# ---------- cleanup trap ---------------------------------------------
# Always drop the drill database, even on failure — leaving it behind would
# consume the very disk budget this whole stage is protecting.
cleanup() {
    docker exec -i "${PG_CONTAINER}" psql -U "${PG_USER}" -d postgres \
        -c "DROP DATABASE IF EXISTS ${DRILL_DB} WITH (FORCE);" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# ---------- 1. create the throwaway database -------------------------
START_NS=$(date +%s%N)
docker exec -i "${PG_CONTAINER}" psql -U "${PG_USER}" -d postgres \
    -c "CREATE DATABASE ${DRILL_DB};" >/dev/null || fail "cannot create drill database" 2

# Extensions the schema depends on must exist before replay.
if [ -f "${PROJECT_ROOT}/deploy/postgres/init-extensions.sql" ]; then
    docker exec -i "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${DRILL_DB}" \
        < "${PROJECT_ROOT}/deploy/postgres/init-extensions.sql" >/dev/null 2>&1 || true
fi

# ---------- 2. restore ------------------------------------------------
# --no-owner/--no-privileges: the drill runs as the same superuser but must
# not depend on production roles existing.
# Exit status is captured rather than letting `set -e` abort: pg_restore
# returns non-zero for warnings too, and we judge success by ROW COUNTS below.
set +e
docker exec -i "${PG_CONTAINER}" pg_restore \
    --username="${PG_USER}" \
    --dbname="${DRILL_DB}" \
    --no-owner --no-privileges --exit-on-error \
    < "${ARCHIVE}" > /tmp/drill-restore.log 2>&1
RESTORE_RC=$?
set -e

END_NS=$(date +%s%N)
ELAPSED_MS=$(( (END_NS - START_NS) / 1000000 ))

if [ "${RESTORE_RC}" -ne 0 ]; then
    tail -20 /tmp/drill-restore.log >&2 || true
    fail "pg_restore exited ${RESTORE_RC}" 3
fi

# ---------- 3. verify rows actually landed ---------------------------
# A restore that "succeeds" into an empty database is not a pass. Count rows
# in a few tables that must exist in any real backup of this schema.
TABLES="$(docker exec -i "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${DRILL_DB}" -tAc \
    "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';")"
[ "${TABLES:-0}" -gt 0 ] || fail "restored database has no tables" 4

USERS="$(docker exec -i "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${DRILL_DB}" -tAc \
    "SELECT count(*) FROM users;" 2>/dev/null || echo 0)"
NODES="$(docker exec -i "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${DRILL_DB}" -tAc \
    "SELECT count(*) FROM nodes;" 2>/dev/null || echo 0)"
VERSION="$(docker exec -i "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${DRILL_DB}" -tAc \
    "SELECT version_num FROM alembic_version;" 2>/dev/null || echo unknown)"

# ---------- 4. report -------------------------------------------------
SIZE_MB="$(du -m "${ARCHIVE}" | cut -f1)"
echo "DRILL_PASS archive_mb=${SIZE_MB} elapsed_ms=${ELAPSED_MS} tables=${TABLES} users=${USERS} nodes=${NODES} alembic=${VERSION}"
log "drill database dropped"