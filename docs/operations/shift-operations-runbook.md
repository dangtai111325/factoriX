# FactoriX Shift Operations Runbook (Release 1.0)

## 1. Deployment & `FactoriXDeploy` Recovery

1. **Pre-deploy backup (mandatory):**
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\infrastructure\docker\backup_appliance.ps1 -BackupRoot "C:\FactoriX-Backups" -KeepCount 7
   ```
2. **Deploy via `run-appliance.ps1`:**
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\run-appliance.ps1
   ```
   - Exits non-zero immediately if `docker compose up -d --build` fails, if the running `factorix-appliance` image ID does not match the freshly built `factorix:latest`, or if `/health/ready` fails to return HTTP 200 with `{"status": "ready"}`.
   - On failure, inspect the printed tail of `docker compose logs --tail=80 factorix` and roll back to the preserved rollback tag (`docker tag <rollback-tag> factorix:latest && docker compose up -d --no-build`).
3. **Log rotation (`deploy.log`):** Rotate any external `FactoriXDeploy` log once it exceeds `20 MB` (keep last 5 archives); never store deploy logs inside the Git repository.

---

## 2. Security & Privilege Isolation Verification (`0015_explorer_ro_role` / `OP-19`)

- Verify PostgreSQL Explorer privilege isolation after every deploy:
  - `GET /api/v1/storage/pg/status` MUST return `"privilege_isolation": true`.
  - Queries targeting sensitive control-plane tables (`admin_accounts`, `sessions`, `secret_store`, `audit_events`, `alembic_version`, etc.) MUST return HTTP `403 ACCESS_DENIED`.
- Keep `.env` and `/data` NTFS ACLs restricted to Administrators and the service account (no `Users` or `Everyone` read access).
- Keep `FACTORIX_DATA_KEY` backed up offline separately from database dumps.

---

## 3. Dashboard Load & Browser Guidelines

- **Recommended live density:** `<= 12` dense 20-series Time Series charts on a single view, up to `40` widgets / `400` total bindings (`20 Time Series x 19 + 20 KPI x 1`).
- When a dashboard has **`> 20` widgets**, ECharts animations are automatically disabled (`animation: false`) to protect browser main-thread budget (`N-03` / `DSH-054`).
- Dashboard Studio edits on the 12-column Desktop grid (`lg`), preserving any existing saved `layout.md`/`layout.sm` and `hidden.md`/`hidden.sm` on legacy dashboards while View Mode adapts responsively across desktop and mobile (`390x844`).
- Units are intentionally hidden across Dashboard views and Studio controls while remaining visible in `Signals`, `Data Models`, and `Historian Explorer`.

---

## 4. Known Operational Notes & Limitations (Release 1.0)

1. **`Order progress` (`6` atomic subtables disabled — `1.2.3`):**
   - `progress_line_aa10_01..06` under `st_production_order_progress` (`24` `ATOMIC_EVENT` bindings) remain intentionally `PAUSED` until `PC03` emits completion events with a deterministic UID/sequence.
2. **Known Historical `op_float64` Gaps (Baseline Incident Archive):**
   - Two pre-existing historical data gaps on `.201` are documented and expected in long-range Historian queries:
     - `2026-11-16 15:00–24:00Z`
     - `2026-11-17 09:00–24:00Z`
3. **TDengine Retention (`KEEP 30d`):**
   - Tenant database `fx_t_<hex>` retains 30 days (`KEEP 30d`) by default (`FACTORIX_TDENGINE_DEFAULT_KEEP_DAYS=30`).
4. **Co-Tenant Containers (`reverseluca-*`):**
   - Never run `docker system prune -a` or `docker volume prune` on `.201`; remove only explicitly verified obsolete `factorix:*` image tags while preserving at least 1 rollback tag/digest.

---

## 5. `spool.sqlite` Outage Maintenance (`G-08`)

Run `VACUUM` on `/data/acquisition/spool.sqlite` **only during a scheduled maintenance window when `PENDING = 0`**:
1. Verify `PENDING = 0`:
   ```powershell
   docker exec factorix-appliance python -c "import sqlite3; c=sqlite3.connect('/data/acquisition/spool.sqlite'); print(c.execute('SELECT state, COUNT(*) FROM spool GROUP BY state').fetchall())"
   ```
2. Stop acquisition briefly (or during planned appliance maintenance window), run `VACUUM` + `PRAGMA wal_checkpoint(TRUNCATE)`, and verify `/health/ready` returns `ready` and live freshness recovers across all 5 protocols.
