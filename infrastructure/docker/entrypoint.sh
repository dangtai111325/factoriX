#!/bin/bash
set -euo pipefail

# Fail closed on malformed/conflicting runtime secret inputs (*_FILE) before any side effect.
# Values are never printed or passed on a command line.
python - <<'PY'
from factorix_core.secret_files import validate_secret_inputs

validate_secret_inputs()
PY

DB_PROFILE="$(python - <<'PY'
from factorix_core.secret_files import database_host, database_target, resolve_database_url

url = resolve_database_url()
if not url:
    print("embedded")
else:
    host = database_host(url)
    if host != "127.0.0.1":
        print(f"external {database_target(url)}")
    else:
        print("embedded")
PY
)"
USE_EXTERNAL_PG=false
DB_TARGET=""
if [[ "$DB_PROFILE" == external\ * ]]; then
  USE_EXTERNAL_PG=true
  DB_TARGET="${DB_PROFILE#external }"
fi

if [ "$USE_EXTERNAL_PG" = true ]; then
  # Never print the DSN itself: it carries the database password (R1 P1-12).
  echo "Configured for external PostgreSQL: ${DB_TARGET}"
  pg_ready() {
    python - <<'PY'
import asyncio
import sys

import asyncpg

from factorix_core.secret_files import resolve_database_url

url = resolve_database_url() or ""
if url.startswith("postgresql+asyncpg://"):
    url = "postgresql://" + url[len("postgresql+asyncpg://"):]
elif url.startswith("postgres+asyncpg://"):
    url = "postgresql://" + url[len("postgres+asyncpg://"):]
if not url:
    sys.exit(1)

async def test() -> None:
    conn = await asyncpg.connect(url, timeout=3)
    await conn.close()

asyncio.run(test())
PY
  }
  until pg_ready 2>/dev/null; do
    echo "Waiting for external PostgreSQL to accept connections..."
    sleep 1
  done
  echo "External PostgreSQL is ready!"
else
  PG_BIN=/usr/lib/postgresql/17/bin
  export PGDATA=/data/pg
  mkdir -p "$PGDATA"
  chown -R postgres:postgres /data
  chmod 700 "$PGDATA"
  if [ ! -s "$PGDATA/PG_VERSION" ]; then
    su postgres -c "$PG_BIN/initdb -D $PGDATA --locale=C --encoding=UTF8 --auth-local=peer --auth-host=scram-sha-256"
    printf "\nlisten_addresses = '127.0.0.1'\n" >> "$PGDATA/postgresql.conf"
  fi
  # Durability is not negotiable for the embedded database (EDGE-025): repair a config written by
  # an older image that turned synchronous_commit off, then keep the throughput tuning only.
  sed -i -E "s/^[[:space:]]*synchronous_commit[[:space:]]*=.*/synchronous_commit = on/" "$PGDATA/postgresql.conf"
  if ! grep -q "^synchronous_commit" "$PGDATA/postgresql.conf"; then
    echo "synchronous_commit = on" >> "$PGDATA/postgresql.conf"
  fi
  if ! grep -q "^shared_buffers = 1024MB" "$PGDATA/postgresql.conf"; then
    cat <<'EOF' >> "$PGDATA/postgresql.conf"

# Performance tuning for high-throughput IIoT ingestion
shared_buffers = 1024MB
work_mem = 32MB
maintenance_work_mem = 256MB
wal_buffers = 16MB
max_wal_size = 4GB
checkpoint_completion_target = 0.9
EOF
  fi
  su postgres -c "$PG_BIN/pg_ctl -D $PGDATA -w -l $PGDATA/postgres.log start"
  python /opt/factorix/infrastructure/docker/bootstrap_db.py
fi

# Startup schema guard: managed/protected profile verifies only and never mutates DDL at runtime.
SECURITY_PROFILE="${FACTORIX_SECURITY_PROFILE:-legacy}"
SCHEMA_MODE="${FACTORIX_SCHEMA_MODE:-}"
case "$SECURITY_PROFILE" in
  legacy|managed) ;;
  *)
    echo "Unsupported FACTORIX_SECURITY_PROFILE; refusing startup." >&2
    exit 2
    ;;
esac
if [ -z "$SCHEMA_MODE" ]; then
  if [ "$SECURITY_PROFILE" = "managed" ]; then
    SCHEMA_MODE="verify"
  else
    SCHEMA_MODE="migrate"
  fi
fi
cd /opt/factorix/apps/center
case "$SCHEMA_MODE" in
  verify|verify-only|verify_only)
    python -m factorix.platform.schema_guard verify
    ;;
  migrate|upgrade)
    if [ "$SECURITY_PROFILE" = "managed" ]; then
      echo "Refusing schema-mutating migrate mode under FACTORIX_SECURITY_PROFILE=managed; use verify or a separate migrate-only job." >&2
      exit 2
    fi
    alembic upgrade head
    ;;
  migrate-only|migrate_only)
    # Authorized separate one-shot migration path: mutates schema and exits before serving.
    if [ "$SECURITY_PROFILE" = "managed" ]; then
      python -m factorix.platform.schema_guard validate-migration
    fi
    alembic upgrade head
    if [ "$USE_EXTERNAL_PG" = false ]; then
      su postgres -c "$PG_BIN/pg_ctl -D $PGDATA -m fast -w stop" || true
    fi
    exit 0
    ;;
  *)
    echo "Unsupported FACTORIX_SCHEMA_MODE; refusing startup." >&2
    exit 2
    ;;
esac

supervise_process() {
  local module_name="$1"
  set +e
  local child=0
  local backoff=1
  trap 'kill -TERM "$child" 2>/dev/null; wait "$child" 2>/dev/null; exit 0' TERM INT
  while true; do
    local started=$SECONDS
    python -m "$module_name" &
    child=$!
    wait "$child"
    local code=$?
    if [ $((SECONDS - started)) -ge 60 ]; then
      backoff=1
    fi
    echo "$module_name exited with code $code; restarting in ${backoff}s" >&2
    sleep "$backoff" &
    wait $!
    if [ "$backoff" -lt 30 ]; then
      backoff=$((backoff * 2))
    fi
  done
}

# Ensure per-installation X.509 certificate + key exist for HTTPS listener (:8443).
DATA_DIR="${FACTORIX_DATA_DIR:-/data}"
mkdir -p "$DATA_DIR" "${FACTORIX_ACQUISITION_DIR:-/data/acquisition}" "${FACTORIX_STORAGE_EXPORT_DIR:-/data/exports}"
python -m factorix.application.installation.tls_identity --data-dir "$DATA_DIR" >/dev/null

# Legacy collector_mode flag notice (P0.03); persisted installation_profile.role governs workers (P1.02).
MODE="${FACTORIX_COLLECTOR_MODE:-acquisition}"
if [ "$MODE" = "edge" ]; then
  echo "WARNING: FACTORIX_COLLECTOR_MODE=edge is deprecated and ignored; legacy factorix_edge daemon is retired." >&2
fi

read_installation_role() {
  python - <<'PY' 2>/dev/null || true
import asyncio

import asyncpg
from factorix_core.secret_files import resolve_database_url

url = resolve_database_url() or ""
if url.startswith("postgresql+asyncpg://"):
    url = "postgresql://" + url[len("postgresql+asyncpg://"):]
elif url.startswith("postgres+asyncpg://"):
    url = "postgresql://" + url[len("postgres+asyncpg://"):]
if not url:
    raise SystemExit(0)

async def main():
    conn = await asyncpg.connect(url, timeout=3)
    try:
        val = await conn.fetchval("SELECT role FROM installation_profile WHERE singleton_id = 1")
        if val:
            print(str(val).upper())
    finally:
        await conn.close()

asyncio.run(main())
PY
}

watch_role_and_supervise() {
  set +e
  local child_pids=()
  local running=1
  trap 'running=0; kill -TERM "${child_pids[@]}" 2>/dev/null || true; wait "${child_pids[@]}" 2>/dev/null || true; exit 0' TERM INT
  while [ "$running" -eq 1 ]; do
    local role
    role="$(read_installation_role)"
    if [ "$role" = "EDGE" ]; then
      if [ -z "${FACTORIX_RABBITMQ_URL:-}" ] || [ -z "${FACTORIX_TDENGINE_DSN:-}" ]; then
        echo "EDGE local acquisition requires FACTORIX_RABBITMQ_URL and FACTORIX_TDENGINE_DSN; refusing unsafe startup." >&2
        sleep 5 &
        wait $!
        continue
      fi
      echo "Installation role is EDGE; starting acquisition + ingestion workers." >&2
      supervise_process "factorix_acquisition" &
      child_pids+=($!)
      supervise_process "factorix.ingestion" &
      child_pids+=($!)
      wait "${child_pids[@]}"
      break
    elif [ "$role" = "CENTER" ]; then
      echo "Installation role is CENTER; local OT acquisition/ingestion workers stay disabled." >&2
      while [ "$running" -eq 1 ]; do
        sleep 5 &
        wait $!
      done
      break
    fi
    sleep 2 &
    wait $!
  done
}

WORKERS=()
watch_role_and_supervise &
WORKERS+=($!)

FACTORIX_RUN_BACKGROUND_WORKERS=true python -m uvicorn factorix.transport.app:app --host 0.0.0.0 --port 8080 &
APP_PID=$!

FACTORIX_RUN_BACKGROUND_WORKERS=false python -m uvicorn factorix.transport.app:app --host 0.0.0.0 --port 8443 \
  --ssl-certfile "${DATA_DIR}/tls/server.crt" \
  --ssl-keyfile "${DATA_DIR}/tls/server.key" &
HTTPS_PID=$!

stop() {
  kill "$APP_PID" "$HTTPS_PID" "${WORKERS[@]}" 2>/dev/null || true
  wait "$APP_PID" "$HTTPS_PID" "${WORKERS[@]}" 2>/dev/null || true
  if [ "$USE_EXTERNAL_PG" = false ]; then
    su postgres -c "$PG_BIN/pg_ctl -D $PGDATA -m fast -w stop" || true
  fi
}
trap stop TERM INT
wait "$APP_PID"
stop
