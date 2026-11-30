# Backup, Verification, Restore & Migration Rollback Runbook

> Every schema migration, cutover rehearsal, live metadata remediation, or production `CLEAR_TELEMETRY_ONLY` reset is blocked unless a verified 4-component backup AND a demonstrated restore into an isolated ephemeral stack (with real `PC03` blocked) exist first.

---

## 1. Protected Backup Directory Layout (Outside Git & Containers)

Use [`infrastructure/docker/backup_appliance.ps1`](../../infrastructure/docker/backup_appliance.ps1) (scheduled daily via Task Scheduler, keeping at least 7 backups with `SHA256SUMS.txt`):
- `postgres-factorix.dump` — `pg_dump -Fc` full database backup from `factorix-postgres` (or `infrastructure/docker/backup.sh` inside the appliance container, which honors external `$FACTORIX_DATABASE_URL`).
- `tdengine/<db>/` — `taosdump` logical dump of every tenant and user-created TDengine database (`fx_t_*` and any additional user databases).
- `acquisition/lkg_config.json` & `acquisition/spool_status.json` — Acquisition LKG snapshot and spool row counts.
- `SHA256SUMS.txt` — SHA256 digest of every artifact in the backup folder.
- **`FACTORIX_DATA_KEY` (stored separately):** Keep `FACTORIX_DATA_KEY` in a separate offline secrets vault; never rotate it casually without re-encrypting `secret_store`, or older backups cannot decrypt OT connection secrets.

---

## 2. Full 4-Component Host Backup (Read-Only on Running Appliance)

```powershell
powershell -ExecutionPolicy Bypass -File .\infrastructure\docker\backup_appliance.ps1 `
  -BackupRoot "C:\FactoriX-Backups" -KeepCount 7
```

Container-side PostgreSQL dump (`infrastructure/docker/backup.sh` detects external `$FACTORIX_DATABASE_URL` automatically):
```bash
docker exec factorix-appliance /opt/factorix/infrastructure/docker/backup.sh /tmp/factorix-backup.dump
```

---

## 3. Isolated Restore Verification (With Real `PC03` Blocked)

> **CRITICAL:** Before starting `factorix-test-appliance` against a restored production copy, block/null-route or disable `PC03` (`192.168.2.108`) connections on the isolated QA restore copy so QA Acquisition never polls the real factory OT host.

```powershell
# 1. Start isolated QA DB + TDengine + RabbitMQ (never touch live :5432 / :6041 / :8080)
docker compose -p factorix-qa -f docker-compose.test.yml up -d postgres-test rabbitmq-test tdengine-test

# 2. Restore PostgreSQL dump into factorix_test
docker cp "C:\FactoriX-Backups\factorix-<ts>\postgres-factorix.dump" factorix-qa-postgres-test-1:/tmp/restore.dump
docker exec factorix-qa-postgres-test-1 pg_restore -U factorix_test -d factorix_test --clean --if-exists --no-owner /tmp/restore.dump

# 3. Disable/redirect live PC03 connections on the restored QA DB before starting acquisition
docker exec factorix-qa-postgres-test-1 psql -U factorix_test -d factorix_test -c "UPDATE connections SET status = 'PAUSED' WHERE status = 'ACTIVE';"

# 4. Restore TDengine taosdump into isolated tdengine-test
docker cp "C:\FactoriX-Backups\factorix-<ts>\tdengine\." factorix-qa-tdengine-test-1:/tmp/td_restore
docker exec factorix-qa-tdengine-test-1 sh -c 'for d in /tmp/td_restore/*; do [ -d "$d" ] && taosdump -i "$d"; done'

# 5. Verify row counts, immutable UUIDs (16 resources, 5 connections, 336 signals, 36 models, 7 STables, 324 subtables, 4 dashboards), and revisions
```

---

## 4. Migration `0013` Rollback Rehearsal (On Isolated Restored Copy with Live Data)

Alembic's `migrations/env.py` reads `FACTORIX_DATABASE_URL` directly and `alembic.ini` uses relative `script_location = migrations`. Always run from `apps/center` with `FACTORIX_DATABASE_URL` explicitly locked to the isolated QA PostgreSQL (`127.0.0.1:15432/factorix_test`):

```powershell
Push-Location apps/center
$env:FACTORIX_ENVIRONMENT = "test"
$env:FACTORIX_DATABASE_URL = "postgresql+asyncpg://factorix_test:factorix-test-ephemeral-pw@127.0.0.1:15432/factorix_test"
$env:FACTORIX_DATA_KEY = "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="
python -c "import os; print('TARGET_DB=', os.environ['FACTORIX_DATABASE_URL'])"

# Verify single head & current revision
python -m alembic heads
python -m alembic current

# 1. Rehearse downgrade across 0015 -> 0014 -> 0013 -> 0012_outbox_confirmed_index
python -m alembic downgrade 0012_outbox_confirmed_index

# 2. Verify control-plane tables remain intact and re-upgrade to head
python -m alembic upgrade head

# 3. Restore pre-downgrade backup to recover dashboard drafts, dashboard_templates, and document_json revisions lost during 0013 downgrade:
#    Re-run pg_restore from Section 3 and verify exact counts of dashboards, dashboard_revisions, dashboard_templates, and TDengine telemetry rows.
Pop-Location
```

> **Data Safety Note:** Downgrading past `0013_dashboard_studio` drops `dashboard_templates` and Studio columns (`draft_json`, `document_json`, etc.). In a real incident rollback, always restore the pre-upgrade PostgreSQL dump (`pg_restore`) + TDengine dump taken immediately before deployment to recover full dashboard draft/revision/template state and telemetry history.
