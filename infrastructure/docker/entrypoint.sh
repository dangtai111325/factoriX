#!/bin/bash
set -euo pipefail

# Fail closed on malformed/conflicting runtime secret inputs (*_FILE) before any side effect.
# Values are never printed or passed on a command line.
python - <<'PY'
from factorix_core.secret_files import validate_secret_inputs

validate_secret_inputs()
PY

# Validate security profile + startup schema mode BEFORE any PostgreSQL side effect.
SECURITY_PROFILE="${FACTORIX_SECURITY_PROFILE:-legacy}"
SCHEMA_MODE="${FACTORIX_SCHEMA_MODE:-}"
case "$SECURITY_PROFILE" in
  legacy|managed) ;;
  *)
    echo "Unsupported FACTORIX_SECURITY_PROFILE; refusing startup." >&2
    exit 2
    ;;
esac
case "$SCHEMA_MODE" in
  ""|verify|verify-only|verify_only|migrate|upgrade|migrate-only|migrate_only) ;;
  *)
    echo "Unsupported FACTORIX_SCHEMA_MODE; refusing startup." >&2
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
case "$SCHEMA_MODE" in
  verify|verify-only|verify_only) SCHEMA_ACTION="verify" ;;
  migrate|upgrade) SCHEMA_ACTION="migrate" ;;
  migrate-only|migrate_only) SCHEMA_ACTION="migrate-only" ;;
esac
if [ "$SECURITY_PROFILE" = "managed" ] && [ "$SCHEMA_ACTION" = "migrate" ]; then
  echo "Refusing schema-mutating migrate mode under FACTORIX_SECURITY_PROFILE=managed; use verify or a separate migrate-only job." >&2
  exit 2
fi

# Ops-only explicit legacy compatibility (never permitted under managed and never on mutating modes).
LEGACY_SCHEMA_HEAD="${FACTORIX_LEGACY_SCHEMA_HEAD:-}"
if [ -n "$LEGACY_SCHEMA_HEAD" ]; then
  if [ "$SECURITY_PROFILE" != "legacy" ] || [ "$SCHEMA_ACTION" != "verify" ]; then
    echo "FACTORIX_LEGACY_SCHEMA_HEAD is allowed only with FACTORIX_SECURITY_PROFILE=legacy and FACTORIX_SCHEMA_MODE=verify; refusing startup." >&2
    exit 2
  fi
  case "$LEGACY_SCHEMA_HEAD" in
    0026_archive_retention) ;;
    *)
      echo "Unsupported FACTORIX_LEGACY_SCHEMA_HEAD; refusing startup." >&2
      exit 2
      ;;
  esac
fi

if [ "$SECURITY_PROFILE" = "managed" ]; then
  if ! python - <<'PY'
import sys

from factorix_core.secret_files import database_host, resolve_database_url

url = resolve_database_url()
host = database_host(url or "")
if not url or host in {"", "127.0.0.1", "localhost", "::1"}:
    print("Managed security profile requires an external PostgreSQL URL (missing or loopback host); refusing startup.", file=sys.stderr)
    sys.exit(1)
PY
  then
    exit 2
  fi
fi

DB_PROFILE="$(python - <<'PY'
from factorix_core.secret_files import database_host, database_target, resolve_database_url

url = resolve_database_url()
if not url:
    print("none")
else:
    host = database_host(url)
    if host == "127.0.0.1":
        print(f"loopback {database_target(url)}")
    else:
        print(f"external {database_target(url)}")
PY
)"
USE_EXTERNAL_PG=false
DB_TARGET=""
case "$DB_PROFILE" in
  external\ *)
    USE_EXTERNAL_PG=true
    DB_TARGET="${DB_PROFILE#external }"
    ;;
  loopback\ *)
    DB_TARGET="${DB_PROFILE#loopback }"
    ;;
esac

if [ "$SECURITY_PROFILE" = "managed" ]; then
  case "$DB_PROFILE" in
    external\ *) ;;
    *)
      echo "Managed security profile requires an external PostgreSQL URL (missing or loopback host); refusing startup." >&2
      exit 2
      ;;
  esac
fi
if [ "$SCHEMA_ACTION" = "verify" ] && [ "$DB_PROFILE" = "none" ]; then
  echo "Schema verify mode requires a reachable PostgreSQL database; refusing to initialize embedded PostgreSQL." >&2
  exit 2
fi
if [ "$SECURITY_PROFILE" = "managed" ] && [ "$SCHEMA_ACTION" = "migrate-only" ]; then
  python -m factorix.platform.schema_guard validate-migration
fi

if [ "$USE_EXTERNAL_PG" = true ] || [ "$SCHEMA_ACTION" = "verify" ]; then
  # Never print the DSN itself: it carries the database password (R1 P1-12).
  if [ "$USE_EXTERNAL_PG" = true ]; then
    echo "Configured for external PostgreSQL: ${DB_TARGET}"
  else
    echo "Verifying existing PostgreSQL endpoint: ${DB_TARGET}"
  fi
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
  wait_attempts=0
  until pg_ready 2>/dev/null; do
    wait_attempts=$((wait_attempts + 1))
    if [ "$SCHEMA_ACTION" = "verify" ] && [ "$wait_attempts" -ge "${FACTORIX_VERIFY_DB_WAIT_ATTEMPTS:-30}" ]; then
      echo "External PostgreSQL is not reachable; schema verify refused." >&2
      exit 1
    fi
    echo "Waiting for external PostgreSQL to accept connections..."
    sleep 1
  done
  echo "External PostgreSQL is ready!"
else
  if [ "$SCHEMA_ACTION" = "verify" ] || [ "$SECURITY_PROFILE" = "managed" ]; then
    echo "Refusing embedded PostgreSQL startup for this profile/mode." >&2
    exit 2
  fi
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

# Execute the validated schema action. Managed verify/verify-only never mutates DDL;
# migrate-only is the authorized one-shot migration path and exits before serving.
cd /opt/factorix/apps/center
case "$SCHEMA_ACTION" in
  verify)
    python -m factorix.platform.schema_guard verify
    ;;
  migrate)
    alembic upgrade head
    ;;
  migrate-only)
    alembic upgrade head
    if [ "$SECURITY_PROFILE" = "managed" ]; then
      python /opt/factorix/infrastructure/docker/provision_managed_db.py apply-grants
    fi
    if [ "$USE_EXTERNAL_PG" = false ]; then
      su postgres -c "$PG_BIN/pg_ctl -D $PGDATA -m fast -w stop" || true
    fi
    exit 0
    ;;
esac

# Before any application, acquisition or ingestion process can write, wait for
# the host Agent's durable commit decision. Schema verification has already run.
if [ -n "${FACTORIX_UPDATE_INSTANCE_ID:-}" ]; then
  python -m factorix.platform.update_gate &
  gate_pid=$!
  stop_gate() {
    kill -TERM "$gate_pid" 2>/dev/null || true
    wait "$gate_pid" || true
    exit 0
  }
  trap stop_gate TERM INT
  wait "$gate_pid"
  trap - TERM INT
fi

terminate_and_wait() {
  local first_rc=0
  local rc=0
  local pid=""
  for pid in "$@"; do
    [ -n "$pid" ] || continue
    kill -TERM "$pid" 2>/dev/null || true
  done
  for pid in "$@"; do
    [ -n "$pid" ] || continue
    rc=0
    wait "$pid" 2>/dev/null || rc=$?
    if [ "$rc" -ne 0 ] && [ "$first_rc" -eq 0 ]; then
      first_rc="$rc"
    fi
  done
  return "$first_rc"
}

supervise_process() {
  local module_name="$1"
  set +e
  local child=""
  local child_started=0
  local last_child_rc=0
  local backoff=1
  local sleep_pid=""
  trap 'trap "" TERM INT; if [ -n "${child:-}" ]; then kill -TERM "$child" 2>/dev/null || true; wait "$child" 2>/dev/null; exit $?; fi; if [ -n "${sleep_pid:-}" ]; then terminate_and_wait "$sleep_pid" >/dev/null 2>&1 || true; sleep_pid=""; fi; if [ "$child_started" -eq 0 ]; then exit 0; fi; if [ "$last_child_rc" -ne 0 ]; then exit "$last_child_rc"; fi; exit 1' TERM INT
  while true; do
    local started=$SECONDS
    python -m "$module_name" &
    child=$!
    child_started=1
    local code=0
    wait "$child" || code=$?
    child=""
    last_child_rc="$code"
    if [ $((SECONDS - started)) -ge 60 ]; then
      backoff=1
    fi
    echo "$module_name exited with code $code; restarting in ${backoff}s" >&2
    sleep "$backoff" &
    sleep_pid=$!
    wait "$sleep_pid" || true
    sleep_pid=""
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
  local sleep_pid=""
  trap 'running=0; trap "" TERM INT; if [ "${#child_pids[@]}" -gt 0 ]; then terminate_and_wait "${child_pids[@]}"; exit $?; fi; if [ -n "${sleep_pid:-}" ]; then terminate_and_wait "$sleep_pid" >/dev/null 2>&1 || true; sleep_pid=""; fi; exit 0' TERM INT
  while [ "$running" -eq 1 ]; do
    local role
    role="$(read_installation_role)"
    if [ "$role" = "EDGE" ]; then
      if ! python - <<'PY'
import sys

from factorix_core.secret_files import SecretError, resolve_secret

try:
    for name in ("FACTORIX_RABBITMQ_URL", "FACTORIX_TDENGINE_DSN"):
        if not resolve_secret(name):
            sys.exit(1)
except SecretError:
    sys.exit(1)
PY
      then
        echo "EDGE local acquisition requires RabbitMQ URL and TDengine DSN (direct or _FILE); refusing unsafe startup." >&2
        sleep 5 &
        sleep_pid=$!
        wait "$sleep_pid"
        sleep_pid=""
        if [ "$running" -eq 0 ]; then
          exit 0
        fi
        continue
      fi
      echo "Installation role is EDGE; starting acquisition + ingestion workers." >&2
      supervise_process "factorix_acquisition" &
      child_pids+=($!)
      supervise_process "factorix.ingestion" &
      child_pids+=($!)
      wait "${child_pids[@]}"
      local workers_rc=$?
      child_pids=()
      exit "$workers_rc"
    elif [ "$role" = "CENTER" ]; then
      echo "Installation role is CENTER; local OT acquisition/ingestion workers stay disabled." >&2
      while [ "$running" -eq 1 ]; do
        sleep 5 &
        sleep_pid=$!
        wait "$sleep_pid"
        sleep_pid=""
      done
      exit 0
    fi
    sleep 2 &
    sleep_pid=$!
    wait "$sleep_pid"
    sleep_pid=""
  done
  exit 0
}

WORKERS=()
watch_role_and_supervise &
WORKERS+=($!)

# Both listeners use one private, container-local probe snapshot. Nothing persists to /data.
FACTORIX_PROBE_DIR=$(mktemp -d /dev/shm/factorix-probes.XXXXXXXX 2>/dev/null || mktemp -d)
export FACTORIX_PROBE_DIR
FACTORIX_RUN_BACKGROUND_WORKERS=true python /opt/factorix/infrastructure/docker/serve.py --port 8080 &
APP_PID=$!

FACTORIX_RUN_BACKGROUND_WORKERS=false python /opt/factorix/infrastructure/docker/serve.py --port 8443 \
  --ssl-certfile "${DATA_DIR}/tls/server.crt" \
  --ssl-keyfile "${DATA_DIR}/tls/server.key" &
HTTPS_PID=$!

STOPPED=0
stop() {
  trap '' TERM INT
  if [ "$STOPPED" -eq 1 ]; then
    return 0
  fi
  STOPPED=1
  local rc=0
  local child_rc=0
  if [ "$#" -gt 0 ]; then
    terminate_and_wait "$@" || rc=$?
  fi
  rm -f -- "$FACTORIX_PROBE_DIR/broker.json" "$FACTORIX_PROBE_DIR/broker.tmp" || true
  rmdir -- "$FACTORIX_PROBE_DIR" 2>/dev/null || true
  if [ "$USE_EXTERNAL_PG" = false ]; then
    su postgres -c "$PG_BIN/pg_ctl -D $PGDATA -m fast -w stop" || {
      child_rc=$?
      if [ "$rc" -eq 0 ]; then
        rc="$child_rc"
      fi
    }
  fi
  return "$rc"
}
on_signal() {
  local rc=0
  stop "$APP_PID" "$HTTPS_PID" "${WORKERS[@]}" || rc=$?
  exit "$rc"
}
trap on_signal TERM INT
app_rc=0
# Neither API listener can leave its sibling serving a half-working appliance.
exited_pid=""
wait -n -p exited_pid "$APP_PID" "$HTTPS_PID" || app_rc=$?
trap '' TERM INT
other_pid=$HTTPS_PID
listener=HTTP
if [ "${exited_pid:-}" = "$HTTPS_PID" ]; then
  listener=HTTPS
  other_pid=$APP_PID
fi
echo "$listener listener exited unexpectedly (rc=$app_rc). Stopping remaining processes." >&2
cleanup_rc=0
stop "$other_pid" "${WORKERS[@]}" || cleanup_rc=$?
if [ "$app_rc" -ne 0 ]; then
  exit "$app_rc"
fi
if [ "$cleanup_rc" -ne 0 ]; then
  exit "$cleanup_rc"
fi
exit 1
