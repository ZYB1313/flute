#!/usr/bin/env bash
# =====================================================================
# kb-site backup script
#
# What it does:
#   1. pg_dump the database, gzip it
#   2. tar the attachment volume (uploaded files / images)
#   3. write a manifest so a restore can pair the two
#   4. delete backups older than BACKUP_RETENTION_DAYS (default 7)
#
# Usage:
#   ./scripts/backup.sh                    # normal run
#   BACKUP_DIR=/mnt/nas ./scripts/backup.sh  # custom destination
#
# cron example (see scripts/cron.example):
#   17 3 * * * cd /opt/kb-site && ./scripts/backup.sh >> /var/log/kbsite-backup.log 2>&1
#
# Exit codes:
#   0 success | 1 missing prerequisite | 2 dump failed | 3 archive failed
#
# NOTE: this script never deletes anything outside $BACKUP_DIR, and it
# only removes files matching its own naming pattern (kbsite-db-*.sql.gz
# / kbsite-files-*.tar.gz). Your other files are untouched.
# =====================================================================

set -euo pipefail

# ---------- locate project root (script may be called from anywhere) ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# ---------- load .env if present --------------------------------------
if [ -f "${PROJECT_ROOT}/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    . "${PROJECT_ROOT}/.env"
    set +a
fi

# ---------- configuration --------------------------------------------
BACKUP_DIR="${BACKUP_DIR:-${PROJECT_ROOT}/backup}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-7}"
# J4: keep the newest 3 copies AND stay under a 5GB quota. The old policy was
# "delete anything older than N days", which bounds neither count nor bytes:
# a week of large dumps could fill the data disk, and a quiet week could leave
# zero backups. Both are failures J4 explicitly forbids.
BACKUP_KEEP="${BACKUP_KEEP:-3}"
BACKUP_QUOTA_GB="${BACKUP_QUOTA_GB:-5}"
# J7: refuse to start a new backup at or above 80% disk. Writing a multi-GB
# dump onto a nearly-full disk is how a backup policy kills the site it is
# meant to protect.
DISK_STOP_BACKUP_PCT="${DISK_STOP_BACKUP_PCT:-80}"
COMPOSE_FILE="${PROJECT_ROOT}/deploy/docker-compose.core.yml"
ENV_FILE="${PROJECT_ROOT}/.env"
PG_CONTAINER="${PG_CONTAINER:-kbsite-postgres}"
PG_USER="${POSTGRES_USER:-kbsite}"
PG_DB="${POSTGRES_DB:-kbsite}"
ATTACH_VOLUME="${ATTACH_VOLUME:-kb-site-core_attachments}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
# J4 requires a successful **pg_restore** drill. pg_restore cannot read a
# plain-SQL dump (that is psql's job), so the format must be `custom`.
# custom is also already compressed, hence no `| gzip` — double-compressing
# would waste CPU and produce a file pg_restore cannot open.
DB_OUT="${BACKUP_DIR}/kbsite-db-${STAMP}.dump"
FILES_OUT="${BACKUP_DIR}/kbsite-files-${STAMP}.tar.gz"
MANIFEST="${BACKUP_DIR}/MANIFEST.txt"

log()  { echo "[backup $(date '+%Y-%m-%d %H:%M:%S')] $*"; }
fail() { echo "[backup] ERROR: $*" >&2; exit "${2:-1}"; }

# ---------- preflight ------------------------------------------------
mkdir -p "${BACKUP_DIR}" || fail "cannot create ${BACKUP_DIR}" 1

if ! command -v docker >/dev/null 2>&1; then
    fail "docker is not installed or not on PATH" 1
fi

if ! docker ps --format '{{.Names}}' | grep -qx "${PG_CONTAINER}"; then
    fail "container '${PG_CONTAINER}' is not running. Start it with: make up" 1
fi

log "destination : ${BACKUP_DIR}"
log "retention   : newest ${BACKUP_KEEP} copies, quota ${BACKUP_QUOTA_GB}GB"
log "stamp       : ${STAMP}"

# ---------- J7 disk gate ---------------------------------------------
# Measure the filesystem that actually holds BACKUP_DIR, not "/".
USED_PCT="$(df -P "${BACKUP_DIR}" | awk 'NR==2 {gsub(/%/,"",$5); print $5}')"
if [ -n "${USED_PCT}" ] && [ "${USED_PCT}" -ge "${DISK_STOP_BACKUP_PCT}" ]; then
    # Alert, do not write. J4: "写满宁可告警也不许挤爆数据盘".
    log "ALERT disk at ${USED_PCT}% (>= ${DISK_STOP_BACKUP_PCT}%) -- backup SKIPPED"
    exit 3
fi
log "disk        : ${USED_PCT:-unknown}% used"

# ---------- 1. database dump -----------------------------------------
log "dumping postgres ${PG_DB} ..."
# --format=custom: compressed, and readable by pg_restore (J4's drill).
# No --clean/--if-exists: those are plain-SQL directives. pg_restore takes
# --clean at RESTORE time instead, which is also safer — the decision to drop
# objects belongs to whoever runs the restore, not to the backup.
if docker exec -i "${PG_CONTAINER}" \
        pg_dump \
            --username="${PG_USER}" \
            --dbname="${PG_DB}" \
            --format=custom \
            --compress=6 \
            --no-owner \
            --no-privileges \
        > "${DB_OUT}.part"; then
    mv "${DB_OUT}.part" "${DB_OUT}"
else
    rm -f "${DB_OUT}.part"
    fail "pg_dump failed -- nothing was written" 2
fi

DB_SIZE="$(du -h "${DB_OUT}" | cut -f1)"
log "database dump written : ${DB_OUT} (${DB_SIZE})"

# Sanity check: a truncated dump is worse than no dump.
# `pg_restore --list` reads the archive's table of contents without touching
# any database — it proves the file is a readable custom-format archive, which
# is exactly what the J4 restore drill will need. gzip -t cannot check this
# format (custom is not a gzip stream).
if ! docker exec -i "${PG_CONTAINER}" pg_restore --list < "${DB_OUT}" >/dev/null 2>&1; then
    fail "pg_restore --list failed on ${DB_OUT} -- archive is not restorable" 2
fi
log "archive verified readable by pg_restore"

# ---------- 2. attachment volume -------------------------------------
if docker volume inspect "${ATTACH_VOLUME}" >/dev/null 2>&1; then
    log "archiving attachment volume ${ATTACH_VOLUME} ..."
    if docker run --rm \
            -v "${ATTACH_VOLUME}:/source:ro" \
            -v "${BACKUP_DIR}:/backup" \
            alpine:3.20 \
            tar -czf "/backup/$(basename "${FILES_OUT}").part" -C /source . ; then
        mv "${FILES_OUT}.part" "${FILES_OUT}"
        FILES_SIZE="$(du -h "${FILES_OUT}" | cut -f1)"
        log "attachments written   : ${FILES_OUT} (${FILES_SIZE})"
    else
        rm -f "${FILES_OUT}.part"
        log "WARNING: attachment archive failed; the database dump is still valid"
        FILES_OUT=""
    fi
else
    log "WARNING: volume ${ATTACH_VOLUME} not found -- skipping attachments"
    FILES_OUT=""
fi

# ---------- 3. manifest ----------------------------------------------
{
    echo "stamp=${STAMP}"
    echo "db=${DB_OUT}"
    echo "db_size=${DB_SIZE}"
    echo "db_sha256=$(sha256sum "${DB_OUT}" | cut -d' ' -f1)"
    if [ -n "${FILES_OUT}" ]; then
        echo "files=${FILES_OUT}"
        echo "files_sha256=$(sha256sum "${FILES_OUT}" | cut -d' ' -f1)"
    else
        echo "files=MISSING"
    fi
    echo "pg_version=$(docker exec -i "${PG_CONTAINER}" postgres --version 2>/dev/null || echo unknown)"
    echo "retention_days=${RETENTION_DAYS}"
    echo "---"
} >> "${MANIFEST}"

log "manifest appended to ${MANIFEST}"

# ---------- 4. retention ---------------------------------------------
# Only files matching our own prefixes are considered. -mtime +N means
# "strictly older than N days".
# J4: newest BACKUP_KEEP copies AND a BACKUP_QUOTA_GB total. Delegated to the
# same Python decision function the app uses (resource_guard.plan_backup_prune)
# so the rule is unit-tested rather than re-implemented in shell. It never
# deletes the newest copy — zero backups is data loss, not a retention policy.
log "pruning to newest ${BACKUP_KEEP} copies within ${BACKUP_QUOTA_GB}GB ..."
if command -v python3 >/dev/null 2>&1; then
    python3 "${SCRIPT_DIR}/prune_backups.py" \
        --dir "${BACKUP_DIR}" \
        --keep "${BACKUP_KEEP}" \
        --quota-gb "${BACKUP_QUOTA_GB}" || log "WARNING: prune step failed"
else
    log "WARNING: python3 not found -- retention NOT enforced"
fi

# ---------- summary --------------------------------------------------
REMAINING="$(find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'kbsite-db-*.dump' | wc -l | tr -d ' ')"
log "done. ${REMAINING} database backup(s) currently retained in ${BACKUP_DIR}"
log "restore drill: ./scripts/restore_drill.sh ${DB_OUT}"
