#!/bin/bash
# Dump the FactoriX PostgreSQL database (supports both external Compose postgres container and embedded postgres).
set -euo pipefail
dest="${1:-/tmp/factorix-backup.dump}"

if [ -n "${FACTORIX_DATABASE_URL:-}" ]; then
  pg_dsn="${FACTORIX_DATABASE_URL/postgresql+asyncpg:\/\//postgresql:\/\/}"
  /usr/lib/postgresql/17/bin/pg_dump "$pg_dsn" -Fc -f "$dest"
else
  su postgres -c "/usr/lib/postgresql/17/bin/pg_dump -d factorix -Fc -f $dest"
fi

echo "$dest"
