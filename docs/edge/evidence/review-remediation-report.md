# Edge Architecture Review Remediation Report (`review_edge.md`)

**Branch:** `edge`

**Scope under review:** **23 findings** (`EDGE-001` through `EDGE-023`), UI/UX enhancements (**Sections 6.2–6.4**), and **26 regression scenarios** (selected checks, not all 26 scenarios) from `review_edge.md`.

> [!IMPORTANT]
> Verification is incomplete. The matrix below tracks implementation areas; a code change or related unit test is not proof that the original end-to-end scenario passed.

---

## 1. Verification Summary

| Suite / Check | Scope | Result |
|---|---|---|
| Unit & Contract Tests | `python -m pytest apps/center/tests/unit apps/center/tests/contracts -q` | Superseded by the full local Python lane below |
| Edge Review Unit Regressions | `apps/center/tests/unit/replication/test_edge_review_regressions.py` (`R01`–`R26`) | **25 passed** (task 6723); not 26 end-to-end scenarios |
| Real DB Integration Tests (PG 17 + TDengine `3.4.3.9` + RabbitMQ 4.4) | `apps/center/tests/integration` (`test_edge_review_integration.py`, `test_recording_policy_e2e.py`, full suite) | Initial Center run: **29 passed, 2 failed**. Fixed-target rerun: **3 passed**. Later combined Center/Acquisition run: **22 passed, 15 failed**. Fresh smoke run: both Edge checks passed; RabbitMQ test blocked by host proxy HTTP 400. No clean combined result. Separate focused run: **5 passed, 0 skipped**, one unregistered marker warning (6940). |
| Alembic Schema Migration | `alembic upgrade head` -> `0020_edge_review_hardening` | **Single head and upgrade → downgrade to `0012_outbox_confirmed_index` → upgrade passed** on isolated PostgreSQL (6919); `current` reported migration `0020_edge_review_hardening` |
| Local CI Python lane | Center, Acquisition, contracts, safety, simulators | Latest quiet rerun: **1,459 passed**, 2 warnings (6946), after removal of the isolated test stack. Prior concurrent run: **1,458 passed, 1 failed** (6858, scheduler ordering test); earlier run: **1,459 passed** (6727). Live appliance containers remained running. |
| Appliance | Live PostgreSQL and leader checks after rebuild | **Migration 0020**, one granted advisory lock for the background leader, 16 resources, 336 signals, 37 output groups, 9 dashboards. `POST /api/v1/sync/backfill/preview` changed from HTTP 500 to 200. |
| Frontend Build | `npm.cmd run check` and `npm.cmd run build` in `apps/web` | **Both exit 0** (6736); two Vite warnings |
| Browser and wiki | Read-only, authenticated, unpaired Edge. 33 images/captions audited; no orphan images. | Add Data checks reached Review, no save/start/publish/backfill executed. Canvas capture showed rendered trend/KPI. `react-draggable` CSP style warning was observed in a browser session. No Center Fleet acceptance. |

---

## 2. Finding-by-Finding Implementation Matrix (`EDGE-001` – `EDGE-023`)

| ID | Summary | Root Cause Addressed | Modified Files | Related evidence; see scenario limits below |
|---|---|---|---|---|
| **EDGE-001** | Edge outbox capture safety & non-blocking ingestion | Bounded O(1) `pending_outbox_bytes` quota check; per-source `replication_gap_ranges` (`SYNC_CAPACITY_EXCEEDED`) instead of blocking local ingestion; explicit `CAPTURE_FAILED` gap recording on failure | `capture.py`, `persist.py`, `0020_edge_review_hardening.py` | `test_outbox_capacity_records_a_gap_without_enqueueing` |
| **EDGE-002** | Ingestion TDengine + PG durability alignment | Filtered `committed_td_records` to `succeeded_uids`, forwarded `calc_records` & `committed_managed_writes` (`w.event_uid`), retried PG capture via `_retry_pg_op` | `persist.py` | `test_recording_policy_e2e.py` (real PG + RMQ + TDengine) |
| **EDGE-003** | Central TDengine replica write & dual-ACK durability | `run_center_materializer_cycle` writes replica history to Central TDengine first; ACK (`APPLIED`) only issued after TDengine write succeeds; TDengine failure preserves `RECEIVED` | `delivery.py`, `tdengine.py` | `test_real_pg_tdengine_strict_ack_and_hash_rejection_r03` (simulated write failure, real storage recovery) |
| **EDGE-004** | Historian replica query & model recorded stream | `TDengineHistoryRepository.query_replica_history` + `adapters.query_replica_history` query Central TDengine first; `storage_model_recorder.py` captures `model_recorded` on `CONFIRMED` rows | `history_repository.py`, `adapters.py`, `storage_model_recorder.py`, `capture.py` | `test_real_tdengine_composite_key_and_fidelity_r04_r05`, `test_r10_model_recorded_representation_is_forwarded_to_capture (adapter only)` |
| **EDGE-005** | TDengine 3.4.3.9 composite key & stream-kind isolation | `REPLICA_STABLES` (`rep_float64`, `rep_int64`, `rep_bool`, `rep_string`, `rep_json`) with `(ts TIMESTAMP, event_key VARCHAR(128) COMPOSITE KEY)` and isolated `replica_subtable_name(stream_kind, value_type, mapped_id)` | `tdengine.py`, `history_repository.py` | `test_r05_r04_...`, `test_real_tdengine_composite_key_and_fidelity_r04_r05` (verified on TDengine `3.4.3.9`) |
| **EDGE-006** | Cursor-paged TDengine backfill + Center->Edge dispatch | `run_backfill_job_on_edge` pages TDengine (`output_groups`, `storage_bindings`); Center dispatches via `/api/v1/replication/backfill/pending` & `/progress` | `delivery.py`, `routers/replication.py`, `routers/sync.py` | `test_backfill_idempotent_creation_and_deterministic_paging`, `test_route_table_snapshot` |
| **EDGE-007** | Model snapshot & latest replication with real epoch | `capture_model_samples_safely` reads `output_groups` (`resource_id`, `version`) and `_active_epoch_for`; `hasattr(session, "execute")` guard keeps isolated engine mocks safe | `capture.py`, `models_engine.py` | `test_dm2_engine.py`, `test_r10_model_recorded_representation_is_forwarded_to_capture (adapter only)` |
| **EDGE-008** | Explicit capture failure visibility (no silent drop) | `capture_records` writes explicit `CAPTURE_FAILED` gap range in isolated session on unexpected error | `capture.py` | `test_r01_failed_outbox_capture_records_explicit_gap (simulated outbox failure)` |
| **EDGE-009** | Field-level policy stripping & ancestor-chain evaluation | `load_resource_ancestors`, `filter_model_body`, and send-time `is_record_authorized` revalidation enforce `LOCAL_ONLY` & field exclusions across hierarchy ancestors | `policy.py`, `capture.py`, `delivery.py` | `test_r13_filter_model_body_strips_denied_nested_fields`, `test_r14_policy_authorization_respects_ancestors_and_updates` |
| **EDGE-010** | Accurate Historian coverage (`PARTIAL` vs `COMPLETE`) | `query_replica_history` compares requested `[start_dt, end_dt)` against `replica_source_capabilities` (`replicated_from`, `replicated_to`) and returns `UNAVAILABLE` / `PARTIAL` / `COMPLETE` | `adapters.py` | `test_r15_partial_coverage_when_window_exceeds_replicated_range` |
| **EDGE-011** | Storage inventory export (`storage_objects` + `storage_bindings`) | Replaced stale table references with `storage_objects` and `storage_bindings` (`replica_storage_inventory` `bindings_json`) | `0020_edge_review_hardening.py`, `catalog_export.py`, `catalog_import.py` | `test_catalog_snapshot_includes_storage_inventory` |
| **EDGE-012** | Bounded catalog snapshot chunking & delta sync | `build_catalog_snapshot` splits large catalogs strictly within `chunk_size` and 512 KiB; `emit_catalog_change_safely` & `run_edge_catalog_sync_cycle` emit live deltas | `catalog_export.py`, `catalog_import.py`, `sites_resources.py`, `signals.py`, `dashboards/service.py` | `test_r18_catalog_snapshot_bounded_chunks (1,250 signals)` |
| **EDGE-013** | Enterprise Data Models across replicated Edge signals | `models_engine.py` and `data_models.py` merge `replica_resources`, `replica_signals`, and `replica_latest` | `models_engine.py`, `data_models.py` | Local model engine coverage only; multi-Edge parity pending (R19) |
| **EDGE-014** | Central Managed Recording on live Edge telemetry | `storage_bindings._get_hierarchy_view` merges Edge replica nodes; `run_center_materializer_cycle` evaluates Central Managed Recording only on `fresh_live_events` | `storage_bindings.py`, `delivery.py` | `test_r20_historical_replay_does_not_trigger_central_managed_recording` (unit) |
| **EDGE-015** | Single-leader background workers across multi-port appliance | `BackgroundLeaderLock` (PG advisory lock `74200901`), `settings.run_background_workers`, `:8080` (`true`) vs `:8443` (`false`) in `entrypoint.sh` | `leader.py`, `settings.py`, `app.py`, `entrypoint.sh` | `test_r21_single_leader_lock_and_entrypoint_config` |
| **EDGE-016** | 3-state pause semantics (`local`, `center`, `security`) | Split `sync_paused` into `local_paused`, `center_paused`, `security_suspended` with server-computed `effective_paused` | `0020_edge_review_hardening.py`, `fleet/service.py` | `test_r22_edge_local_pause_survives_center_heartbeat` (unit) and `test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23` (Center handler) |
| **EDGE-017** | Latest-lane coalescing before Edge transmission | `run_edge_sender_cycle` coalesces `latest_signal` / `latest_model` to newest `seq` per `(stream_kind, source_id)` | `delivery.py` | `test_dual_ack_...` |
| **EDGE-018** | Strict envelope + server-side `canonical_hash` verification | `ingest_replication_batch` validates `protocol_version == 1` and recomputes `canonical_hash(payload)`, returning `REJECTED` on mismatch | `delivery.py` | `test_replication_rejects_invalid_envelope` and `test_real_pg_tdengine_strict_ack_and_hash_rejection_r03` |
| **EDGE-019** | O(1) incremental contiguous range watermarks | `advance_contiguous_ranges` tracks `[start, end]` intervals incrementally without scanning inbox history | `delivery.py` | `test_checkpoint_advances_contiguous_ranges` |
| **EDGE-020** | Durable epoch transitions & telemetry reset fencing | `telemetry_reset.py` writes `PENDING` row to `replication_epoch_transitions` and fences old outbox rows; `flush_pending_epoch_transitions` delivers & confirms | `telemetry_reset.py`, `delivery.py`, `0020_edge_review_hardening.py` | `test_r11_pending_epoch_transition_retries_after_reconnect`, `test_r12_model_capture_after_reset_uses_active_epoch` (unit) |
| **EDGE-021** | Fair per-Edge inbox selection & `WAITING_METADATA` backoff | `ROW_NUMBER() OVER (PARTITION BY origin_installation_id ...)` fairness + exponential `retry_after` backoff on `WAITING_METADATA` | `delivery.py`, `0020_edge_review_hardening.py` | `test_real_pg_fair_inbox_selection_no_starvation_r24` (500 waiting, 5 applied) |
| **EDGE-022** | 7-axis health diagnostics (`health_summary_json.axes`) | `send_edge_heartbeat_once` and `handle_heartbeat` compute and persist structured 7-axis health diagnostics | `fleet/service.py`, `0020_edge_review_hardening.py` | `test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23` (seven axes persist from a synthetic heartbeat; actual probes not verified) |
| **EDGE-023** | Stateful credential rotation confirmation | `PENDING_DELIVERY` -> `DELIVERED` -> `POST /api/v1/replication/credential/confirm` -> `CONFIRMED` | `fleet/service.py`, `routers/replication.py` | `test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23` (Center state transitions; not offline transport) |

---

## 3. UI/UX Remediation (`6.2` – `6.4`)

- **6.2 Edge Probe & Auto TLS Discovery (`AddEdgeDialog.tsx`, `fleet/service.py`):** Probing an Edge host on HTTP `:8080` automatically discovers the HTTPS `:8443` `advertised_endpoint` and extracts its SHA-256 TLS fingerprint (`test_ui_6_2_probe_edge_discovers_tls_from_8080`).
- **6.3 Pause State Clarity & 7-Axis Health (`EdgeDetailPage.tsx`, `SynchronizationPage.tsx`):** Edge synchronization UI shows effective/local/Center pause; security suspension is a separate backend cause. The Center heartbeat handler persists seven axes in `health_summary_json.axes`; this does not establish that all axes or distinct suspension causes are rendered in Center Fleet.
- **6.4 Backfill Coverage Preview (`SynchronizationPage.tsx`, `POST /api/v1/sync/backfill/preview`):** Preview shows retained/replicated bounds, policy exclusions and estimated missing counts before creating a job. Unknown estimates are null in the API and shown as a dash in UI. Backfill page reads preserve cursor/count on read failure and retry without enqueueing partial pages.


## 4. Regression traceability (source review §10)

The schema-only check was renamed `test_real_pg_migration_0020_schema_columns`. Three separate service-level cases exercise R03, R22/R23 and R24 on real PostgreSQL, with real TDengine for successful history writes. They do not exercise two deployed nodes, actual transport outages, or HTTP credential authentication. Browser write acceptance and remote CI are not complete.

| ID | Required scenario | Evidence and remaining gap |
|---|---|---|
| R01 | Local write succeeds; replication capture fails | Unit injects outbox failure and asserts rollback plus durable gap write parameters; no crash/restart proof. |
| R02 | Mixed successes and failures | Missing mixed batch assertion at the ingestion-to-replication boundary. |
| R03 | Center TDengine unavailable | Real PostgreSQL: invalid checksum rejected, valid event received; simulated writer failure leaves history unapplied and checkpoint unchanged; real TDengine recovery and query return the expected point. No transport outage exercised. |
| R04 | Same-timestamp isolation | Real TDengine test verifies distinct keys survive. |
| R05 | Typed value fidelity | Real TDengine test verifies large integers, Unicode and long JSON. |
| R06 | Thirty days of history before pairing | Exact window through the TDengine backfill path not exercised. |
| R07 | Backfill 10,000 records | Existing paging fixture is not a real 10,000-record TDengine run. |
| R08 | Create backfill offline, then reconnect | Dispatch exists; offline-to-reconnect acceptance not verified. |
| R09 | Historical calculated output | Unit covers forwarding calculated records as operational history, not end-to-end full-history delivery. |
| R10 | Model snapshots and recorded fields | Unit checks forwarding representations; no complete two-node model replay. |
| R11 | Reset while offline | Unit exercises retry of a pending transition; persistence through process restart and reset lifecycle not established. |
| R12 | Correct model epoch after reset | Unit checks epoch lookup and propagation; no full reset-to-Center acceptance run. |
| R13 | Denied nested field | Unit checks nested field removal; not an end-to-end export capture. |
| R14 | Policy change with a backlog | Focused unit fixture verifies an already queued item is excluded by the later sender cycle; paired transport not exercised. |
| R15 | 24-hour query with 5 hours replicated | Adapter unit returns `PARTIAL`. |
| R16 | Add resource after pairing | Missing two-node delta workflow. |
| R17 | Rename and move resource offline | Missing stable-ID and updated hierarchy verification on reconnect. |
| R18 | 100,000 signals with bounded catalog | Current checked fixture uses 1,250 signals; 100,000 and resource consumption not verified. |
| R19 | Enterprise Model reads multiple Edges | Same installation model tests are not evidence of multi-Edge body/quality parity. |
| R20 | Central ON_CHANGE excludes historical replay | Focused unit fixture verifies historical replay does not trigger central managed recording; production-style recording and replay across deployed nodes not exercised. |
| R21 | HTTP/HTTPS scheduler ownership | Entrypoint settings unit + one live PostgreSQL leader lock after restart; failover wasn't exercised. |
| R22 | Edge pause survives heartbeat | Sender unit checks local pause survives heartbeat; real PostgreSQL receiver persists local pause and all seven axes and preserves existing pause flags. No paired-node heartbeat acceptance. |
| R23 | Offline credential rotation | Real PostgreSQL verifies pending, heartbeat delivery, confirmation and old credential revocation. Offline Edge persistence and authenticated recovery over TLS unverified. |
| R24 | 500 metadata-blocked rows cannot starve another Edge | Real PostgreSQL and TDengine: 500 rows waiting on metadata with future retry remain pending while 5 mapped rows from a separate synthetic origin become APPLIED. Two deployed peers were not used. |
| R25 | Center restore from stale backup | Missing restore, coverage detection and repair verification. |
| R26 | Long WAN outage with live-first catchup | Existing ACK tests are not a long outage/backlog run. |
