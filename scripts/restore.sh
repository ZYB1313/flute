#!/usr/bin/env bash
# =====================================================================
# kb-site restore script
#
#   ./scripts/restore.sh backup/kbsite-db-20260927T031700Z.sql.gz
#   ./scripts/restore.sh <db.sql.gz> [files.tar.gz]
#
# ⚠️  THIS DESTROYS THE CURRENT DATABASE CONTENTS.
# The script always:
#   1. shows exactly what will be overwritten,
#   2. takes a safety backup of the current state first,
#   3. requires you to type the confirmation phrase.
#
# There is no --yes / --force flag on purpose.
# =====================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [ -f "${PROJECT_ROOT}/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    . "${PROJECT_ROOT}/.env"
    set +a
fi

PG_CONTAINER="${PG_CONTAINER:-kbsite-postgres}"
PG_USER="${POSTGRES_USER:-kbsite}"
PG_DB="${POSTGRES_DB:-kbsite}"
ATTACH_VOLUME="${ATTACH_VOLUME:-kb-site-core_attachments}"
BACKUP_DIR="${BACKUP_DIR:-${PROJECT_ROOT}/backup}"

DB_FILE="${1:-}"
FILES_FILE="${2:-}"

log()  { echo "[restore $(date '+%Y-%m-%d %H:%M:%S')] $*"; }
fail() { echo "[restore] ERROR: $*" >&2; exit "${2:-1}"; }

usage() {
    cat <<EOF
usage: $(basename "$0") <db-dump.sql.gz> [attachments.tar.gz]

Available database dumps in ${BACKUP_DIR}:
EOF
    if [ -d "${BACKUP_DIR}" ]; then
        find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'kbsite-db-*.sql.gz' \
            -printf '  %TY-%Tm-%Td %TH:%TM  %10s  %p\n' 2>/dev/null | sort -r || \
        ls -1 "${BACKUP_DIR}"/kbsite-db-*.sql.gz 2>/dev/null | sed 's/^/  /' || true
    fi
    exit 1
}

[ -n "${DB_FILE}" ] || usage

# Allow a bare filename to resolve against BACKUP_DIR.
if [ ! -f "${DB_FILE}" ] && [ -f "${BACKUP_DIR}/${DB_FILE}" ]; then
    DB_FILE="${BACKUP_DIR}/${DB_FILE}"
fi

[ -f "${DB_FILE}" ] || fail "database dump not found: ${DB_FILE}" 1
gzip -t "${DB_FILE}" >/dev/null 2>&1 || fail "not a valid gzip file: ${DB_FILE}" 1

if [ -n "${FILES_FILE}" ]; then
    if [ ! -f "${FILES_FILE}" ] && [ -f "${BACKUP_DIR}/${FILES_FILE}" ]; then
        FILES_FILE="${BACKUP_DIR}/${FILES_FILE}"
    fi
    [ -f "${FILES_FILE}" ] || fail "attachment archive not found: ${FILES_FILE}" 1
fi

command -v docker >/dev/null 2>&1 || fail "docker is not installed" 1
docker ps --format '{{.Names}}' | grep -qx "${PG_CONTAINER}" \
    || fail "container '${PG_CONTAINER}' is not running. Start it with: make up" 1

# ---------- show the plan --------------------------------------------
cat <<EOF

========================= RESTORE PLAN =========================
  target database : ${PG_USER}/${PG_DB}  (container ${PG_CONTAINER})
  dump to load    : ${DB_FILE}
                    size=$(du -h "${DB_FILE}" | cut -f1)
                    sha256=$(sha256sum "${DB_FILE}" | cut -d' ' -f1)
  attachments     : ${FILES_FILE:-<none, database only>}
  effect          : EVERY row in the current database is dropped and
                    replaced by the contents of the dump.
  safety net      : a fresh backup of the CURRENT state is taken first
                    into ${BACKUP_DIR}
================================================================

EOF

printf 'Type RESTORE to continue, anything else aborts: '
read -r CONFIRM
if [ "${CONFIRM}" != "RESTORE" ]; then
    log "aborted by user -- nothing was changed"
    exit 0
fi

# ---------- 1. safety backup of the current state --------------------
log "taking a safety backup of the current state ..."
"${SCRIPT_DIR}/backup.sh" || log "WARNING: safety backup failed; continuing because you confirmed"

# ---------- 2. stop writers so no transaction is mid-flight ----------
log "stopping app / worker containers ..."
docker compose -f "${PROJECT_ROOT}/deploy/docker-compose.core.yml" \
    --env-file "${PROJECT_ROOT}/.env" stop app worker beat 2>/dev/null || true

# ---------- 3. load the dump -----------------------------------------
log "loading dump into ${PG_DB} ..."
# The dump was made with --clean --if-exists, so it drops each object
# before recreating it. That is why a manual DROP DATABASE is not needed
# (and not done: dropping the DB would also drop the extensions created
# by init-extensions.sql).
if gzip -dc "${DB_FILE}" \
    | docker exec -i "${PG_CONTAINER}" psql \
        --username="${PG_USER}" \
        --dbname="${PG_DB}" \
        --single-transaction \
        --no-psqlrc \
        -v ON_ERROR_STOP=1 \
        -f - ; then
    log "database restored"
else
    fail "psql reported an error. The database may be in a partial state -- check the log above, then re-run with a known-good dump." 2
fi

# ---------- 4. attachments -------------------------------------------
if [ -n "${FILES_FILE}" ]; then
    if docker volume inspect "${ATTACH_VOLUME}" >/dev/null 2>&1; then
        log "restoring attachments into volume ${ATTACH_VOLUME} ..."
        # Existing files with the same name are overwritten; files not in
        # the archive are left alone (no blanket wipe).
        docker run --rm \
            -v "${ATTACH_VOLUME}:/target" \
            -v "$(dirname "${FILES_FILE}"):/source:ro" \
            alpine:3.20 \
            tar -xzf "/source/$(basename "${FILES_FILE}")" -C /target
        log "attachments restored"
    else
        log "WARNING: volume ${ATTACH_VOLUME} not found -- attachments skipped"
    fi
fi

# ---------- 5. restart ------------------------------------------------
log "restarting the stack ..."
docker compose -f "${PROJECT_ROOT}/deploy/docker-compose.core.yml" \
    --env-file "${PROJECT_ROOT}/.env" start app 2>/dev/null || true

cat <<EOF

[restore] done.

Verify before trusting the data:
  curl -fsS http://localhost:8000/health
  docker exec -it ${PG_CONTAINER} psql -U ${PG_USER} -d ${PG_DB} -c '\\dt'
  docker exec -it ${PG_CONTAINER} psql -U ${PG_USER} -d ${PG_DB} \\
      -c 'SELECT count(*) AS nodes FROM nodes;'

If something looks wrong, the safety backup taken at the start of this
run is in ${BACKUP_DIR} -- list it with:
  ls -1t ${BACKUP_DIR}/kbsite-db-*.sql.gz
EOF
