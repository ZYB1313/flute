#!/usr/bin/env bash
# =====================================================================
# kb-site container entrypoint.
#
# Usage:
#   entrypoint.sh api       -> run uvicorn (default)
#   entrypoint.sh worker    -> run a celery worker
#   entrypoint.sh beat      -> run the celery beat scheduler
#   entrypoint.sh migrate   -> run `alembic upgrade head` then exit
#   entrypoint.sh <cmd...>  -> exec an arbitrary command
#
# The database wait loop is intentionally tolerant: alembic may not
# exist yet in early batches, in which case migration is skipped with a
# notice rather than crashing the container.
# =====================================================================
set -euo pipefail

COMMAND="${1:-api}"

log() {
    echo "[entrypoint] $*"
}

wait_for_postgres() {
    local host port tries=0 max_tries="${DB_WAIT_MAX_TRIES:-30}"

    host="${POSTGRES_HOST:-postgres}"
    port="${POSTGRES_PORT:-5432}"

    log "waiting for postgres at ${host}:${port}"
    until python - <<'PY'
import os
import socket
import sys

host = os.environ.get("POSTGRES_HOST", "postgres")
port = int(os.environ.get("POSTGRES_PORT", "5432"))
sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
sock.settimeout(2)
try:
    sock.connect((host, port))
except OSError:
    sys.exit(1)
finally:
    sock.close()
PY
    do
        tries=$((tries + 1))
        if [ "${tries}" -ge "${max_tries}" ]; then
            log "ERROR: postgres did not become reachable after ${max_tries} attempts"
            exit 1
        fi
        log "postgres not ready (attempt ${tries}/${max_tries}), retrying in 2s"
        sleep 2
    done
    log "postgres is reachable"
}

run_migrations() {
    if [ ! -f /app/alembic.ini ]; then
        log "alembic.ini not present yet -- skipping migrations"
        return 0
    fi
    log "running database migrations"
    alembic upgrade head
    log "migrations complete"
}

wait_for_postgres

case "${COMMAND}" in
    api)
        run_migrations
        log "starting uvicorn on ${BACKEND_HOST:-0.0.0.0}:${BACKEND_PORT:-8000}"
        exec uvicorn app.main:app \
            --host "${BACKEND_HOST:-0.0.0.0}" \
            --port "${BACKEND_PORT:-8000}" \
            --proxy-headers \
            --forwarded-allow-ips='*' \
            --workers "${UVICORN_WORKERS:-2}"
        ;;
    worker)
        # CELERY_EMBED_BEAT=true runs the scheduler INSIDE this worker (`-B`).
        #
        # This used to be something a compose file would try to express by passing
        # extra arguments -- `command: ["worker", "-B"]`. That silently did
        # nothing: COMMAND takes $1 only, and this branch builds its own argv, so
        # the extra elements were dropped without a word. The failure mode is the
        # worst available kind: the low-memory profile disables the separate beat
        # service on the assumption that this one carries the schedule, so tasks
        # simply stop firing -- no error, no crash, just a site that quietly never
        # runs its maintenance jobs. An environment variable is read here
        # explicitly, so the intent is either honoured or visibly absent.
        #
        # Only safe with ONE worker instance. Two embedded schedulers would fire
        # every periodic task twice, which is why the beat service remains the
        # default arrangement.
        beat_flag=()
        if [ "${CELERY_EMBED_BEAT:-false}" = "true" ]; then
            log "embedding beat in the worker (single instance only)"
            beat_flag=(--beat --schedule="${CELERY_BEAT_SCHEDULE:-/tmp/celerybeat-schedule}")
        fi

        # Recycle each child after this many tasks. Celery children are
        # long-lived, and without recycling any slow growth -- a library that
        # keeps a reference, a driver that caches per query -- accumulates for
        # the lifetime of the container. On a 2GB host, periodic recycling is the
        # difference between a worker that is stable for weeks and one that gets
        # OOM-killed on day nine. Set 0 to disable.
        recycle_flag=()
        if [ "${CELERY_MAX_TASKS_PER_CHILD:-200}" != "0" ]; then
            recycle_flag=(--max-tasks-per-child="${CELERY_MAX_TASKS_PER_CHILD:-200}")
        fi

        # v1.4: `selfbuild` is in the DEFAULT queue list so a single-worker
        # deployment still consumes it (a routed queue nobody listens on leaves
        # every upload pending forever, silently). The low-memory profile splits
        # it out into a dedicated worker by overriding CELERY_QUEUES on both
        # services -- that is what keeps a 30-minute PDF build from occupying the
        # only child process and starving login mail.
        log "starting celery worker (pool=${CELERY_POOL_TYPE:-prefork} concurrency=${CELERY_CONCURRENCY:-2} queues=${CELERY_QUEUES:-default,mail,import,index,maintenance,selfbuild} embed_beat=${CELERY_EMBED_BEAT:-false})"
        exec celery -A app.tasks.celery_app:app worker \
            --loglevel="${CELERY_LOG_LEVEL:-INFO}" \
            --pool="${CELERY_POOL_TYPE:-prefork}" \
            --concurrency="${CELERY_CONCURRENCY:-2}" \
            --queues="${CELERY_QUEUES:-default,mail,import,index,maintenance,selfbuild}" \
            "${recycle_flag[@]}" \
            "${beat_flag[@]}"
        ;;
    beat)
        log "starting celery beat"
        exec celery -A app.tasks.celery_app:app beat \
            --loglevel="${CELERY_LOG_LEVEL:-INFO}" \
            --schedule=/tmp/celerybeat-schedule
        ;;
    migrate)
        run_migrations
        ;;
    *)
        exec "$@"
        ;;
esac
