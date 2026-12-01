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

- **Browser UI Check (earlier Setup Wizard + Edge A/B check on `:18080`, `:18081`, `:18082`):** Completed initial role setup (`HQ Center`, `Plant A Edge`, `Plant B Edge`), verified Edge role badges (`Edge` + `Collector: online`), and created site/machine resources (`Plant B` -> `Machine CNC-01`) via UI before `browser` subagent (`Model="flash"`) hit HTTP `429 RESOURCE_EXHAUSTED` quota limits.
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
