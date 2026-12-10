# Cleanup review — candidate register

Baseline: `5bb8200` (`harness.toml` product baseline). Method: `git ls-files` on the VPS worktree (684 tracked paths) plus read-only content pulled over SSH/scp; the app/CI/test trees were not modified, nothing was deleted, staged, committed or deployed. Statements below are limited to what was actually read; anything not read is listed as not assessed.

This file is a register of candidates, not authorization to delete. Every entry names the evidence that made it a candidate and the evidence that blocks removal.

## Verified live — looks stale but is not

| Path | Why it looks disposable | Evidence it is live |
|---|---|---|
| `apps/center/src/factorix/modules/telemetry.py` | 137-line module of re-exports, docstring says "compatibility shim" | `transport/_app_compat.py:108` imports `DashboardIn, DashboardPatch, RetentionIn` from it, and `transport/app.py:15` does `from factorix.transport._app_compat import *` |
| `apps/center/src/factorix/transport/_app_compat.py` | 608 lines of re-exports | imported by `transport/app.py:15`; also re-exports the `edge_legacy` handlers (line 303) |
| `apps/center/src/factorix/_shims.py` | patch-forwarding helper | imported by `modules/telemetry.py:128`, `modules/collect.py:6`, `modules/ingestion_worker.py:14`, `modules/telemetry_reset.py:23`, `transport/app.py:244` |
| `apps/center/src/factorix/application/history/legacy_api.py` | "legacy" in the name | re-exported by the live `modules/telemetry.py:64` shim (`history`, `aggregate`, `export_csv`, `storage_overview`) |
| `apps/center/src/factorix/adapters/legacy_pg_telemetry/{ingest,retention}.py` | "legacy" directory | required by `modules/telemetry.py:92-126`; retention routes are mounted (`transport/app.py:231`) |
| `apps/center/src/factorix/transport/http/routers/edge_legacy.py` | every handler raises 410 | deliberately retained: `tests/contracts/test_route_table.py:68-71` pins the exact `/api/v1/edge-sync` set and `tests/unit/test_removed_features.py:26-33` asserts ≥5 of those routes stay registered. Removing it fails two tests |
| `apps/center/src/factorix/transport/http/routers/storage_legacy.py`, `.../storage/designs_legacy.py` | "legacy" in the name | registered by `transport/app.py:230` and `storage/router.py:17` |
| `infrastructure/postgres/001_schema.sql` | pre-Alembic baseline SQL | `apps/center/migrations/versions/0001_initial.py:15` loads it as `SQL_PATH` |
| `apps/web/package-lock.json` | 3180 generated lines | `npm ci` in `.github/workflows/ci.yml:49` |
| `tests/load/bench_pipeline.py` | benchmark, not a test | invoked by `apps/center/tests/unit/test_pipeline_bench_smoke.py` |
| `infrastructure/docker/bootstrap_db.py` | no importer | executed by path in `infrastructure/docker/entrypoint.sh:63` |
| `apps/center/src/factorix/ingestion/__main__.py` | no importer | `-m` entrypoint started by `entrypoint.sh:140` |
| `wiki/images/*.png` (33 files) | binary assets, easy to assume orphaned | all 33 are referenced from `wiki/README.md` (33 `images/` links) |
| `apps/center/src/factorix/modules/` count | `apps/README.md` claims "31 mô-đun" | the directory holds exactly 31 modules plus `__init__.py` |

Name-based scan of all 377 tracked `.py` files found only two without an importer (`factorix/ingestion/__main__.py`, `infrastructure/docker/bootstrap_db.py`), both executed rather than imported. Caveat: the scan matched exact module names, so `from . import x` submodule imports and dynamic imports are invisible to it; the list is evidence of absence for a narrow pattern, not proof of a dead module.

## Candidates — verified, not removed

### 1. Unreachable Coming Soon entries (`apps/web/src/pages/FutureModules/ComingSoonPage.tsx`)

`COMING_SOON_MODULES` still contains `/dashboards` (line 28) and `/historian` (line 44), and `SUBFEATURE_INFO` contains `/dashboards/library|builder|widgets` and `/historian/explorer|policies|retention` (lines 127-132). None can render: `App.tsx:138-140` mounts the real dashboard pages, `App.tsx:148-153` mounts the real storage/historian pages, and every other `/historian/*` path either redirects (`App.tsx:164-172`) or falls through to `NotFoundPage` (`App.tsx:203`). So ~2 module blocks and 6 subfeature labels are dead copy in a file that is still needed for alarms/analytics/reports/administration.

Action: trim the unreachable keys only. Do not delete the file.

### 2. Unused exported function `apply_edge_reports` (`apps/center/src/factorix/application/health/health_service.py:317`)

Exported at line 53 but called nowhere in the tracked tree; the only callers of the health evidence API are `apply_collector_reports` (from `factorix_acquisition/pg_control.py:174`), `note_samples_pg` (from `application/ingestion/latest_state.py:268`) and `note_samples` (from `adapters/legacy_pg_telemetry/ingest.py:616`). Its docstring points at `factorix.modules.edge_sync`, a module that does not exist (`modules/` has 31 modules, no `edge_sync.py`).

Action: retire with the same change that fixes discrepancy D6; today it is dead code inside a live module, and removal needs a `__all__` edit in the file that owns the single-writer invariant.

### 3. Parity tool kept alive by one test (`apps/center/src/factorix/application/ingestion/parity.py`)

Its own docstring calls it an "archival candidate". Verified consumers: `modules/ingestion_worker.py:150` exposes `compare_pg_vs_tdengine_observations` and `tests/integration/ingestion/test_ingestion_e2e.py:404` calls it. It is the only code that compares PostgreSQL `observations` with TDengine operational history.

Action: keep while the ingestion e2e parity assertion exists; delete only together with that assertion.

### 4. Historical documentation block (`docs/README.md` Part VIII, from line 3680)

"Phụ lục lịch sử (nguyên văn)" holds the baseline manifest, pre-TDengine architecture, the Edge legacy retirement inventory and phase evidence — roughly the last quarter of a 4837-line file. It is labelled historical, yet it sits in the same document that engineers are told is the current contract (`apps/README.md:36`), and it still describes the retired `factorix_edge` daemon (lines 3793-3813, 4007-4034).

Action: docs owner only. Add a "historical, not current behaviour" banner at the start of Part VIII; do not delete the anchors (they are linked from the ADR history and from harness notes).

### 5. Unrun web test (`apps/web/tests/dashboardExtra.test.ts`)

The only frontend test file (206 lines, `node:test`, covering transforms, document upgrade, property bindings and time sync). `apps/web/package.json` declares only `dev`, `build`, `check`, `preview`; `.github/workflows/ci.yml:46-51` runs `npm ci`, `npm run check`, `npm run build`.

Action: keep the file — it is real coverage. The gap is in CI wiring, not in the file (see discrepancies D7).

### 6. Least-covered mounted surface: legacy PostgreSQL retention

`transport/http/routers/retention.py` is registered (`app.py:231`) over `adapters/legacy_pg_telemetry/retention.py`, which writes the Edge-era `observations` table family. No test references either file. It is reachable, therefore not dead, but it is the weakest-covered mounted API surface found.

Action: product decision (retire the routes or add coverage); no code change from this review.

## Not assessed

- Anything requiring runtime observation: whether the legacy routes are hit in production, real queue depths, live TDengine/PG versions. This review used tracked files only.
- `.env*`, `Dockerfile`, `.github/`, `.gitignore`, `.gitattributes`, `.dockerignore`: read for context (ports, images, CI steps) but not audited for staleness; they carry no secrets in the tracked copies.
- `apps/web/src/**` beyond entry points, routing and the dashboard/edge/historian/storage page inventories: no per-component dead-code audit was performed, and a name scan for two candidate components (`WidgetDialogs`, `PopupTrendDialog`) showed both are imported by `DashboardStudioPage.tsx` and `DashboardViewPage.tsx`.
