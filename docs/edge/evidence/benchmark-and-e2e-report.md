# Phase 6 Evidence Report — Multi-Node E2E, Fault Injection & 10-Edge Benchmark

**Branch:** `edge`  
**Isolated Test Topology:** `fxedge-test` (`1` Center + `2` full Edge nodes + `8` pinned-HTTPS simulated Edge peers = `10` total Edges on Center)  
**Test Image:** `factorix:edge-test` (`Alembic 0019_replication_engine`)

## 1. Container Role & Process Isolation (`/proc/*/cmdline`)

- `fxedge-center` (`:18080` HTTP / `:18443` HTTPS):
  - `python -m uvicorn factorix.transport.app:app --host 0.0.0.0 --port 8080`
  - `python -m uvicorn factorix.transport.app:app --host 0.0.0.0 --port 8443 --ssl-certfile /data/tls/server.crt --ssl-keyfile /data/tls/server.key`
  - Zero `factorix_acquisition` or `factorix.ingestion` processes running.
- `fxedge-edge-a` (`:18081` HTTP / `:18444` HTTPS) & `fxedge-edge-b` (`:18082` HTTP / `:18445` HTTPS):
  - Both run dual `uvicorn` (`:8080` + `:8443`) alongside `python -m factorix_acquisition` and `python -m factorix.ingestion`.

## 2. Multi-Node E2E, Security & Read-Only Guards (`run_phase6_e2e_and_bench.py`)

Run completed with exit code `0` (`2026-12-01T07:46:46Z` → `2026-12-01T07:48:35Z`):

| Check | Result |
|---|---|
| Center OT mutation blocked (`POST /api/v1/connections`) | `HTTP 403 (ROLE_NOT_SUPPORTED)` |
| Cleartext HTTP replication target rejected | `HTTP 409` |
| Wrong TLS SHA-256 fingerprint rejected | `HTTP 400/502 (TLS_FINGERPRINT_MISMATCH)` on initial pair check |
| LAN pairing + TLS pinning (`Plant A Edge`, `Plant B Edge`) | `CONFIRMED`, `ONLINE` |
| Mirrored Edge resource read-only guard on Center | `HTTP 403 (MIRROR_READ_ONLY)` |
| Cross-Edge overview fleet summary (1C + 2E phase) | `total=2, online=2, offline=0, pending_inbox=0, mirrored_resources=4, mirrored_signals=4, mirrored_connections=1` |
| Cross-Edge Historian & Dashboard adapters | Dashboard `c8fc09e3-f59d-4655-8c30-1efcf4242c1f` created; `POST /api/v1/historian/query` returned `407` points (`coverage=COMPLETE`) |
| Revoked Edge credential rejection (`POST /api/v1/replication/heartbeat`) | `HTTP 401` |

## 3. Fault Injection Verification

- **WAN Disconnection (`docker network disconnect fxedge-net fxedge-edge-a`) & 50-Observation Catch-Up Parity:**
  - During WAN partition, `fxedge-edge-a` stayed `200 ready` locally and captured `50` operational temperature observations (`100.0` to `112.25` in `0.25` steps).
  - After Center heartbeat timeout (`>20s`), `/api/v1/observations/latest` on Center preserved `value=71.5` and `source_quality=GOOD` while reporting `freshness=STALE` and `reason_code=EDGE_OFFLINE`.
  - After `docker network connect`, full automatic + manual catch-up delivered `50/50` observations with exact numeric checksum parity (`expected_sum=5306.25`, `actual_sum=5306.25`, `final_latest=112.25`).
- **Center Restart Mid-Sync (`docker restart fxedge-center`):**
  - `10` new operational points captured on Edge A during restart were delivered cleanly upon recovery with `delivered_points=10` and `duplicates=0`.

## 4. 10-Edge Pinned-TLS Concurrent Simulation Benchmark

Topology: `2` full Edge containers (`Plant A Edge`, `Plant B Edge`) + `8` pinned-HTTPS simulated Edge peers (`Sim Edge 03..10`, `7` actively streaming + `1` idle/offline peer):

| Metric | Observed Value |
|---|---|
| Total registered Edges on Center | `10` |
| Total concurrent events streamed (`7 × 250`, batch size `50`) | `1750` |
| Total events materialized (`replication_inbox` state `APPLIED`) | `1750` |
| Ingest elapsed wall time | `19.884 s` |
| Sustained ingest throughput | `88.0 events/sec` |
| Pinned-HTTPS batch latency (p50 / p95) | `3813.56 ms` / `4852.27 ms` |
| Center materializer drain time | `9.538 s` |
| Duplicate batch replay status | `DUPLICATE_APPLIED` (`0` duplicate rows) |
| Epoch transition fence check (`epoch=1` event after `epoch=2`) | `1` event `FENCED` (`EPOCH_FENCED`), other Edges unaffected |

## 5. Browser Verification & Bugs Resolved During E2E

- **Multi-Node Browser Walkthrough (`:18080`, `:18081`, `:18082`):**
  - Initial Setup Wizard (`:18080` as `CENTER` `HQ Center`, `:18081` as `EDGE` `Plant A Edge`, `:18082` as `EDGE` `Plant B Edge`) verified via browser (`Model="flash"` before 429 quota), confirming Edge Topbar badges (`Edge` + `Collector: online`) and resource creation (`Plant B` -> `Machine CNC-01`).
  - Full Multi-Node Walkthrough (`Model="pro"`, **zero console errors and zero HTTP `>=400` API errors**):
    - Center (`http://localhost:18080`): verified Topbar `Center` badge (no Collector badge), `/overview` `Edge fleet summary`, `/edge/instances` (`Plant A Edge`, `Plant B Edge` `ONLINE`/`HEALTHY`, plus `Sim Edge 03..10`), `/factory/structure` mounted read-only `Plant A` & `Plant B` trees (`Open Origin Edge`, no Edit/Add controls), `/collector/signals` (`Edge:` origin badges & read-only Inspector), `/collector/connections` (read-only mirrored `Edge A PLC Broker`), `/dashboards` cross-Edge `Cross-Edge Spindle Comparison` preview rendering both Plant A & Plant B widgets, and `/historian/historian` loading replicated Plant A `temp` (`467` points) while honestly surfacing `LATEST` notice for Plant B `temp`.
    - Edge A (`http://localhost:18081`): verified `Edge` + `Collector: online`, `/edge/connection` (`Plant A Edge`, `HQ Center`, `Active`), `/edge/sync` (Policies, Progress `ACKED 476` / `Next Send Seq 477`, Backfill tabs), and `/edge/diagnostics` (`No synchronization or trust issues detected.`, `0` gaps, `0` quarantined).
- **Production Bugs Caught and Fixed During Multi-Node E2E:**
  1. `signal_bulk.py`: fixed `NameError` (`bump_edge_release` -> `_notify_config_changed(session, tenant_id)`).
  2. `catalog_export.py`: aligned SQL queries with real Postgres schema (`relation_types`, `resources.parent_id`, `output_groups`, `storage_objects`).
  3. `fleet/service.py`: made `send_edge_heartbeat_once` honor Center's `desired_policy_revision` & `desired_paused` heartbeat response by pulling/applying policy and posting ACK.
  4. `adapters.py`: used `as_uuid(m["origin_installation_id"])` for asyncpg UUID compatibility and added `_effective_link(row)` using `fi.last_seen_at` (`>20s` heartbeat window) so mirrored latest/catalog/fleet views stay synchronized during WAN disconnects.
  5. `delivery.py` & `health_loop.py`: eliminated a Postgres deadlock & batch bottleneck in `run_center_materializer_cycle` by acquiring advisory lock `74200403` before inbox selection, caching per-batch epoch/identity lookups, sorting peer/checkpoint updates deterministically, committing `mark_stale_edges_offline` cleanly, and parameterizing `'{"epoch_fenced":true}'` via `CAST(:evidence AS jsonb)` in `handle_epoch_transition`.

## 6. Automated Regression Suite Verification

Executed after final code edits (`Signal`, `Catalog`, `Fleet`, `Adapters`, `Delivery`, `Health Loop`):

```text
python -m pytest apps/center/tests/unit apps/center/tests/contracts apps/acquisition/tests/unit tests/safety tests/simulators -q
1431 passed, 2 warnings in 115.48s
```

## 7. Live Appliance Upgrade Verification (`http://localhost:8080`)

- **Pre-Upgrade Baseline (`factorix-appliance`):** Alembic `0015_explorer_ro_role`, `16` resources, `336` signal definitions, `9` dashboards (PostgreSQL backup saved prior to upgrade).
- **Post-Upgrade (`docker compose up -d --build factorix`):**
  - Alembic migrated cleanly to `0019_replication_engine`.
  - `installation_profile` auto-initialized without Setup Wizard disruption (`cdb27d05-9761-433d-818f-331eb4d8fb52`, `role=EDGE`, `display_name='My Workspace'`).
  - `/health/ready?verbose=1` returned HTTP `200`: `{"status":"ready","role":"EDGE","initialized":true}` with both `acquisition` (`HEALTHY`) and `ingestion` (`HEALTHY`) running, `broker_ok: true`, `dlq_depth: 0`, and `notify_bridge.connected: true`.
  - Preserved exact row counts: `16` resources, `336` signal definitions, `9` dashboards (`100%` data preservation).
  - Browser sanity check (`http://localhost:8080`, `Model="pro"`): `0` console errors, `0` uncaught page errors, and `0` HTTP `>=400` errors across `17` requests; `/login`, `/api/v1/auth/status`, and `/api/v1/installation` returned HTTP `200` (`initialized: true, setup_required: false`).
