# Edge Architecture Review Remediation Report (`review_edge.md`)

**Branch:** `edge`

**Scope under review:** **23 findings** (`EDGE-001` through `EDGE-023`), UI/UX enhancements (**Sections 6.2–6.4**), benchmark (**Section 7**), and **26 regression scenarios** from `review_edge.md`. The [acceptance traceability matrix](acceptance-traceability.md) separately lists the 269 plan cases and 30 Computer Use workflows; listing a case does not mark it passed.

> [!IMPORTANT]
> Verification is incomplete. The matrix below tracks implementation areas; a code change or related unit test is not proof that the original end-to-end scenario passed.

---

## 1. Verification Summary

| Suite / Check | Scope | Result |
|---|---|---|
| Unit & Contract Tests | `python -m pytest apps/center/tests/unit apps/center/tests/contracts -q` | Superseded by the full local Python lane below |
| Edge Review Unit Regressions | `apps/center/tests/unit/replication/test_edge_review_regressions.py` (`R01`–`R26`) | **28 passed** (task 7290); not 26 end-to-end scenarios |
| Real DB Integration Tests (PG 17 + TDengine `3.4.3.9` + RabbitMQ 4.4) | Full Edge Review file against the isolated stack (`factorix-edge-ci-verify`, PG `15432` / TD `16041` / AMQP `15673` / mgmt `15674`) | **27 passed, 0 failed, 0 skipped** on the final code (2026-12-03, 570.64 s) — includes the Historian recorded-page fix of §5.5. An earlier run in the same session reported `25 passed, 2 failed`: both failures were `test_real_subprocess_abrupt_exit_recovery_r01` reporting "Worker exited before becoming ready" because the shell had no `PYTHONPATH`, so the child process could not `import factorix`; the same two tests passed unchanged (`2 passed in 63.50s`) once `PYTHONPATH` was exported. No test was modified to obtain the pass. |
| Alembic Schema Migration | Head `0022_epoch_applied_coverage` | Single head. Isolated primary test DB passed downgrade to `0012_outbox_confirmed_index` → upgrade to 0022; migration/Explorer unit checks **10 passed** (8252). Real R25 tests also migrated the secondary database to 0022 (8222). PostgreSQL retained the explorer role due to dependencies and revoked its grants in the downgraded test DB. Live appliance was not upgraded. |
| Local Python regressions | The exact command the CI `python-unit` job runs: `pytest apps/center/tests/unit apps/center/tests/contracts apps/acquisition/tests/unit tests/safety tests/simulators -q` | **1,607 passed, 0 failed, 0 skipped**, 2 warnings (2026-12-03, 77.06 s, final code, `PYTHONPATH` cleared). This is a local run; the same command runs in the `python-unit` CI job. |
| Appliance | Live PostgreSQL and leader checks after rebuild | **Migration `0022_epoch_applied_coverage (head)`**, 16 resources, 336 signals, 37 output groups, 9 dashboards, `/health` and `/ready` both `200`. `POST /api/v1/sync/backfill/preview` changed from HTTP 500 to 200. Recorded-mode reads for a Data Model field now return stored rows (see §5). |
| Frontend Build | `npm.cmd run check` and `npm.cmd run build` in `apps/web` | Both exit 0 after workspace restart (8081); existing mixed-import and large-chunk warnings. |
| Browser UI re-verification on the rebuilt appliance (2026-12-03) | Three authenticated, read-only passes over Historian, Signals, Overview and Connections | **Historian `Records (buckets)`: "1–50 of 564" → "51–100 of 564", still "51–100 of 564" after 7 s** (pagination holds). **Historian `Recorded`, 24 h, `ambient_temp`:** "1.500 rows", first row `2026-12-03 11:54:30.539 / 30,044 / Good` vs page "Updated 11:55:11" → **~41 s lag, not ~23 h**, and the note *"Showing the most recent 1,500 stored rows of this window; narrow the range to read older rows."* is printed under the table (also still in `Trend`). Signals: 6/6 `ambient` rows draw a sparkline and numeric values. Overview: 16 resources, "336 of 336 good", "5 online", 36 models, "Collecting normally", "19296 values/min", "All active connections are delivering data." Connections: 5 rows, `Connected 5`, `Needs attention 0`, no error banner. Screenshots under `browser_evidence/0acb1b55-…/screenshots/`. |
| Widget and symbol regression | `test_dashboard_product_catalog.py` and neighboring dashboard unit tests | 49 distinct widget cases, 61 distinct SVG symbol cases and one inventory guard: **111 passed**; **342 dashboard unit tests passed** in the wider run. Tests exercise document round trips and validation, not the full renderer/replica/browser acceptance in plan §38.1. |
| GitHub Actions (remote CI) | `.github/workflows/ci.yml` on branch `edge` | **Run [47042274310](https://github.com/dangtai111325/factoriX/actions/runs/47042274310) on `d4de80b` — success**, all three jobs: `python-unit` 05:23:54Z→05:24:49Z, `web-build` 05:23:53Z→05:25:01Z, `storage-integration` 05:24:51Z→05:30:08Z. Latest: [47046475940](https://github.com/dangtai111325/factoriX/actions/runs/47046475940) on `b5c1fcc` — `python-unit` 05:58:16Z→05:59:13Z, `web-build` 05:58:16Z→05:59:21Z, `storage-integration` 05:59:16Z→06:04:36Z. The run on `c352bd3f` (47038968161) failed only `storage-integration`, on the two subprocess tests — see §5.6. |
| Browser and wiki | Earlier authenticated, read-only unpaired Edge; pre-final isolated Center and two Edge containers | Add Data previously reached Review and Canvas displayed trend/KPI; no save or pairing was exercised. Static validation found **50 valid relative links, 33 PNG references and no orphan or duplicate images** (8195); visual/caption audit remains open. Three isolated app containers started (8227), but fresh Setup Wizard GUI execution was **BLOCKED** before launch by browser quota (`RESOURCE_EXHAUSTED`, HTTP 429). No paired browser pass claimed. |

---

## 2. Finding-by-Finding Implementation Matrix (`EDGE-001` – `EDGE-023`)

| ID | Summary | Root Cause Addressed | Modified Files | Related evidence; see scenario limits below |
|---|---|---|---|---|
| **EDGE-001** | Capture telemetry chưa thực sự durable | Latest metadata and outbox share one synchronous PostgreSQL commit. Migration 0021 stages intents before raw, calculated and managed signal writes; reconciliation recovers verified historical rows or records explicit gaps. | capture.py, latest_state.py, persist.py | OPEN: exact history recovered after abrupt subprocess exit (8011) and worker restart with broker exhaustion (7577). Concurrent connection loss, same-UID writers and broader crash-window and representation coverage remain open. |
| **EDGE-002** | Có nguy cơ gửi lên Center dữ liệu chưa lưu thành công tại Edge | Raw and calculated records use successful TDengine IDs. Managed writes use target-specific item IDs. | persist.py, formulas.py | Real worker persisted only the successful raw signal to TDengine, latest and outbox in a mixed success/permanent-rejection batch (7572, 8011). Does not cover every calculated or managed crash condition. |
| **EDGE-003** | Center ACK thành công dù TDengine ghi thất bại | `run_center_materializer_cycle` writes replica history to Central TDengine first; ACK (`APPLIED`) only issued after TDengine write succeeds; TDengine failure preserves `RECEIVED` | `delivery.py`, `tdengine.py` | `test_real_pg_tdengine_strict_ack_and_hash_rejection_r03` (simulated write failure, real storage recovery) |
| **EDGE-004** | Central Historian thực tế đang query PostgreSQL, không phải Central TDengine | `TDengineHistoryRepository.query_replica_history` + `adapters.query_replica_history` query Central TDengine first; `storage_model_recorder.py` captures `model_recorded` on `CONFIRMED` rows | `history_repository.py`, `adapters.py`, `storage_model_recorder.py`, `capture.py` | `test_real_tdengine_composite_key_and_fidelity_r04_r05`, `test_r10_model_recorded_representation_is_forwarded_to_capture (adapter only)` |
| **EDGE-005** | TDengine replica schema không bảo toàn đầy đủ dữ liệu | `REPLICA_STABLES` (`rep_float64`, `rep_int64`, `rep_bool`, `rep_string`, `rep_json`) with `(ts TIMESTAMP, event_key VARCHAR(128) COMPOSITE KEY)` and isolated `replica_subtable_name(stream_kind, value_type, mapped_id)` | `tdengine.py`, `history_repository.py` | `test_r05_r04_...`, `test_real_tdengine_composite_key_and_fidelity_r04_r05` (verified on TDengine `3.4.3.9`) |
| **EDGE-006** | Backfill không đọc dữ liệu từ local TDengine | `run_backfill_job_on_edge` pages TDengine (`output_groups`, `storage_bindings`); Center dispatches via `/api/v1/replication/backfill/pending` & `/progress` | `delivery.py`, `routers/replication.py`, `routers/sync.py` | `test_backfill_idempotent_creation_and_deterministic_paging`, `test_route_table_snapshot` |
| **EDGE-007** | Chưa đồng bộ đầy đủ các loại dữ liệu hiện có | Model snapshots and recorded fields use separate streams; managed signal capture normalizes target-specific IDs. | capture.py, models_engine.py, storage_model_recorder.py | Mixed managed crash recovery is not yet verified end to end. |
| **EDGE-008** | Data Model epoch đang bị hard-code | Model capture uses the active epoch; reset enqueues durable transitions and fences older rows. | capture.py, telemetry_reset.py, delivery.py | Focused unit tests R11/R12; offline multi-node reset not yet verified. |
| **EDGE-009** | Chính sách chia sẻ dữ liệu chưa được enforce đầy đủ | `load_resource_ancestors`, `filter_model_body`, and send-time `is_record_authorized` revalidation enforce `LOCAL_ONLY` & field exclusions across hierarchy ancestors | `policy.py`, `capture.py`, `delivery.py` | `test_r13_filter_model_body_strips_denied_nested_fields`, `test_r14_policy_authorization_respects_ancestors_and_updates` |
| **EDGE-010** | Center có thể báo historical coverage COMPLETE không chính xác | `query_replica_history` compares requested `[start_dt, end_dt)` against `replica_source_capabilities` (`replicated_from`, `replicated_to`) and returns `UNAVAILABLE` / `PARTIAL` / `COMPLETE` | `adapters.py` | `test_r15_partial_coverage_when_window_exceeds_replicated_range` |
| **EDGE-011** | Metadata chưa có cơ chế tự đồng bộ hoàn chỉnh sau pairing | Catalog changes are emitted and a background sender pushes deltas. | catalog_export.py, catalog_import.py | Post-pairing create and offline rename or move not yet verified on real peers. |
| **EDGE-012** | Catalog snapshot chưa được chia chunk đúng nghĩa | `build_catalog_snapshot` splits large catalogs strictly within `chunk_size` and 512 KiB; `emit_catalog_change_safely` & `run_edge_catalog_sync_cycle` emit live deltas | `catalog_export.py`, `catalog_import.py`, `sites_resources.py`, `signals.py`, `dashboards/service.py` | `test_r18_catalog_snapshot_bounded_chunks (1,250 signals)` |
| **EDGE-013** | Center Data Model chưa thực sự trở thành Enterprise Data Model | Model engine and Data Model status handle list-shaped replica rows keyed by signal ID, with effective quality and origin labels. | models_engine.py, data_models.py | Two synthetic Edge origins verified against real Center storage and model readers (7911, 8011); deployed peers and UI remain unverified. |
| **EDGE-014** | Storage Management tại Center chưa đáp ứng đầy đủ yêu cầu | Storage objects, schema and binding counts populate inventory. | catalog_export.py, catalog_import.py, storage_bindings.py | `test_catalog_snapshot_includes_storage_inventory` asserts real `schema`, `retention_days` and `recorded_sources_count` (and that `size_bytes` is an explicit null, not a fabricated number); browser pass over Storage Management on the appliance (Databases 1, Supertables 13, Subtables 697, search `ambient` → 12, alias + physical database in `Location`); the Center-side seven-tab UI was not exercised. See §6. |
| **EDGE-015** | Hai Uvicorn process có thể làm Data Model Engine chạy hai lần | `BackgroundLeaderLock` (PG advisory lock `74200901`), `settings.run_background_workers`, `:8080` (`true`) vs `:8443` (`false`) in `entrypoint.sh` | `leader.py`, `settings.py`, `app.py`, `entrypoint.sh` | `test_r21_single_leader_lock_and_entrypoint_config` |
| **EDGE-016** | Pause Synchronization tại Edge có thể bị Center tự động ghi đè | Split `sync_paused` into `local_paused`, `center_paused`, `security_suspended` with server-computed `effective_paused` | `0020_edge_review_hardening.py`, `fleet/service.py` | `test_r22_edge_local_pause_survives_center_heartbeat` (unit) and `test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23` (Center handler) |
| **EDGE-017** | Receiver chưa validate đầy đủ replication envelope | Receiver verifies wire metadata and recalculates canonical content hash. | delivery.py | Envelope rejection regressions; complete contract review pending. |
| **EDGE-018** | Latest Lane chưa thực sự ưu tiên giá trị mới nhất | Sender prioritizes newest ready values and coalesces updates for one source. | delivery.py | Long-outage backlog workload not yet verified. |
| **EDGE-019** | Thuật toán checkpoint ngày càng chậm khi dữ liệu tăng | Sparse intervals replace rescanning inbox history. | delivery.py | Unit evidence only; cost varies with interval count. |
| **EDGE-020** | Synchronization quota có khả năng trở thành bottleneck của ingestion | Pending byte counter and quota gap records avoid summing the entire outbox on normal capture. | capture.py, delivery.py | Quota regression passed; sustained-load cost not yet verified. |
| **EDGE-021** | Materializer có nguy cơ bị một nhóm WAITING\_METADATA chặn toàn bộ | `ROW_NUMBER() OVER (PARTITION BY origin_installation_id ...)` fairness + exponential `retry_after` backoff on `WAITING_METADATA` | `delivery.py`, `0020_edge_review_hardening.py` | `test_real_pg_fair_inbox_selection_no_starvation_r24` (500 waiting, 5 applied) |
| **EDGE-022** | Fleet health chưa phản ánh đầy đủ sức khỏe hệ thống | Heartbeat sends independent pause causes and probes actual TDengine reachability. The Center overview renders seven axes. | fleet/service.py, EdgeDetailPage.tsx, SynchronizationPage.tsx | `test_r22_heartbeat_reports_real_ot_connection_health` (100 connections, 90 PLCs down → `healthy_connections` 10, `runtime_health` DEGRADED, seven axes) and `test_r22_heartbeat_zeroes_connection_health_when_acquisition_down`; `test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23` persists the axes. The Center fleet page itself is not reachable from this Edge-only appliance; see §6. |
| **EDGE-023** | Credential rotation chưa có lifecycle hoàn chỉnh | `PENDING_DELIVERY` -> `DELIVERED` -> `POST /api/v1/replication/credential/confirm` -> `CONFIRMED` | `fleet/service.py`, `routers/replication.py` | `test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23` (Center state transitions; not offline transport) |

---

## 3. UI/UX Remediation (`6.2` – `6.4`)

- **6.2 Edge Probe & Auto TLS Discovery (`AddEdgeDialog.tsx`, `fleet/service.py`):** Probing an Edge host on HTTP `:8080` automatically discovers the HTTPS `:8443` `advertised_endpoint` and extracts its SHA-256 TLS fingerprint (`test_ui_6_2_probe_edge_discovers_tls_from_8080`).
- **6.3 Synchronization and backfill (`SynchronizationPage.tsx`, `POST /api/v1/sync/backfill/preview`):** Four representations and explicit source scope. The picker uses the origin catalog and accepts direct resource signals, signal IDs, snapshot model IDs, or exact recorded `(model_id, field_path)` pairs. The server scopes available replicated coverage and uses unknown where retention or counts are not provable. Focused selector/backfill tests **12 passed** and the final TypeScript check passed in the [selector implementation session](conversation://75c9c2f5-b391-4dc2-8d0c-2afd625995bb). Mixed versions require upgrading source Edges before creating filtered jobs and finishing or canceling in-flight recorded jobs before upgrading. Real paired browser acceptance is still open.
- **6.4 Edge Detail (`EdgeDetailPage.tsx`):** Overview reads seven health axes and separates local pause, Center pause and security suspension. The deployed five-tab walkthrough still needs to confirm resource revisions and mounts; signal and model-field latest/quality; published dashboard mirrors and duplication/remapping; and Storage schema, retention and bindings.


## 4. Regression traceability (source review §10)

The schema-only check was renamed `test_real_pg_migration_0020_schema_columns`. Three separate service-level cases exercise R03, R22/R23 and R24 on real PostgreSQL, with real TDengine for successful history writes. They do not exercise two deployed nodes, actual transport outages, or HTTP credential authentication. Browser write acceptance and remote CI are not complete.

| ID | Required scenario | Evidence and remaining gap |
|---|---|---|
| R01 | Local write succeeds; replication capture fails | Real worker stop/restart with injected PG failure exhausted RabbitMQ delivery and recovered exact history (7577). Separately, the subprocess exited via `os._exit(137)` after TD write and before PG commit. After the matching RabbitMQ delivery was isolated in the DLQ, reconciliation recovered exact UID, value `17.25` and sequence 1; no latest row was synthesized and rerun was a no-op (8011). This test rejects a returned delivery explicitly when needed; it is neither Unix `SIGKILL` nor proof of automatic broker exhaustion after abrupt exit. Concurrent owner-lock loss and other crash windows remain open. |
| R02 | Mixed local successes and failures | Real worker and PostgreSQL/TDengine with one injected permanent row rejection: successful row alone entered latest and both intended outbox streams; rejected row was dead-lettered, with no outbox sequence or pending intent (7572). |
| R03 | Center TDengine unavailable | Real PostgreSQL: invalid checksum rejected, valid event received; simulated writer failure leaves history unapplied and checkpoint unchanged; real TDengine recovery and query return the expected point. No transport outage exercised. |
| R04 | Same-timestamp isolation | Real TDengine test verifies distinct keys survive. |
| R05 | Typed value fidelity | Real TDengine test verifies large integers, Unicode and long JSON. |
| R06 | Thirty days of history before pairing | Real TDengine was seeded with history beginning 30 days before the request, using 45-day retention. The real Edge backfill read the requested window into PostgreSQL outbox (7596). Pre-pairing lifecycle and Center delivery were not exercised. |
| R07 | Backfill 10,000 records | Real Edge backfill finished `COMPLETE` after ten 1,000-row pages; verified all 10,000 exact event keys, values and sequences in order, with no duplicates (7596; 169.13 s for the whole selected test). |
| R08 | Create backfill offline, then reconnect | Real PostgreSQL databases separated by node and real Edge TDengine: simulated HTTP 503 left the Center job QUEUED and no Edge job; reconnect via in-memory request routing executed the job, persisted COMPLETE/5 on both nodes and produced five exact ordered outbox records (7793). Deployed-node TLS/HTTP and Center storage delivery were not exercised. |
| R09 | Historical calculated output | Captured two calculated-output fixtures as operational records and checked exact timestamp and values in Central TDengine after final ACK (7832). Does not execute the formula engine in this test. |
| R10 | Model snapshots and recorded fields | Real Edge/Center PostgreSQL and Central TDengine preserved distinct model_snapshot and model_recorded streams, including Unicode and exact values, under explicit model policy (7832); transport was in-memory. |
| R11 | Reset while offline | A staged epoch transition remained PENDING during simulated outage, was delivered to the Center handler on reconnect, and fenced the old inbox row (7832). Full deployed reset lifecycle not exercised. |
| R12 | Correct model epoch after reset | The epoch-2 model row reached APPLIED with td_applied=true and was queried exactly from Central TDengine (7832); transport was in-memory. |
| R13 | Denied nested field | Real Edge PostgreSQL outbox preserves allowed temp and sibling fields while omitting secret.pin from the model body (7845). |
| R14 | Policy change with a backlog | After FULL_HISTORY-to-LOCAL_ONLY change, real sender transmitted no outbound request and all three queued history rows became FENCED/POLICY_EXCLUDED (7845). |
| R15 | 24-hour query with 5 hours replicated | Real Center ingest, materializer and Central TDengine returned exact three points in a five-hour replicated span and PARTIAL for the 24-hour query (7845). |
| R16 | Add resource after pairing | After snapshot activation, a new resource delta reached the Center projection with the expected mapped parent in two real PostgreSQL databases (7863). Transport routed to real handlers in memory. |
| R17 | Rename and move resource offline | Rename and move were queued while offline; reconnect kept the exact Center ID and changed the name and mapped parent (7863). Not browser or paired network evidence. |
| R18 | 100,000 signals with bounded catalog | Real PostgreSQL on each side: 100,000 distinct signals exported and staged/activated across 401 serialized chunks, maximum request body **70,502 bytes** for this fixture. Final projection matched every origin ID, mapped parent and identity row. Export **10.04 s**, stager/activation **240.41 s** (8288). Center now reads chunk metadata until completion and bulk-writes signal mappings/projections. Transport called the real handler in-process, not over HTTPS. Activation still loads the full snapshot, and RSS, last-request deadline, concurrent load and deployed HTTPS remain open. |
| R19 | Enterprise Model reads multiple Edges | Real Center PG/TD fixture materialized live samples from two synthetic origins. Model body was exactly `{"edge_0": 12.5, "edge_1": 25.0}`; PG and live-provider paths both returned `GOOD`, and status preserved both origin labels (7911, 8011). Not paired network or browser evidence. |
| R20 | Central ON_CHANGE excludes historical replay | Two live updates created exactly two `ON_CHANGE` storage-outbox rows. A historical sample of `99.0` was applied without changing those rows (7911, 8011). This verifies the materializer and recording-outbox boundary, not recording across deployed peers. |
| R21 | HTTP/HTTPS scheduler ownership | Entrypoint configuration, prior live leader lock, and two real PostgreSQL connections contending and handing off the lock (7300); actual two-listener scheduler failover still unverified. |
| R22 | Edge pause survives heartbeat | Sender unit checks local pause survives heartbeat; real PostgreSQL receiver persists local pause and all seven axes and preserves existing pause flags. No paired-node heartbeat acceptance. |
| R23 | Offline credential rotation | Real PostgreSQL verifies pending, heartbeat delivery, confirmation and old credential revocation. Offline Edge persistence and authenticated recovery over TLS unverified. |
| R24 | 500 metadata-blocked rows cannot starve another Edge | Real PostgreSQL and TDengine: 500 rows waiting on metadata with future retry remain pending while 5 mapped rows from a separate synthetic origin become APPLIED. Two deployed peers were not used. |
| R25 | Restore a stale Center backup | Real PostgreSQL/TDengine: after simulated rewind to sequence 2, retained sequences 3–5 were requeued and recovered exactly; pruning them produced one gap. Migration 0022 additionally preserved sparse current-epoch ACKs 3/5/6, reported exact gaps for a pruned prefix and for all ACKed rows pruned, replayed only retained current-epoch rows and did not report never-ACKed sequence 4. All 3 R25 cases passed (8222). This simulates a rewind, not a deployed backup restore. Post-reset rows pruned before upgrading to 0022 lack epoch-qualified ACK evidence. |
| R26 | Long WAN outage with live-first catchup | Real PostgreSQL and Central TDengine with in-memory transport: 10 newest live values transmitted first, 40 older live rows superseded, 200 history rows delivered in sequence and all applied in TDengine (7872). Long-duration WAN/load acceptance remains open. |

---

## 5. Historian recorded-mode repair and lab network incident (2026-12-03)

### 5.1 `mode=recorded` returned 0 rows for Data Model field recordings

- **Symptom:** `GET /api/v1/observations/history?...&mode=recorded` answered `200` with `items: []`
  and the note *"Signal has no active or paused Managed dataset binding"*, while TDengine held
  98,463 rows for `condition_aa10_01_ambient_temp` (from `2026-11-18` to the current minute).
- **Root cause 1:** `_managed_binding` only resolves *dataset-tier* recordings
  (`storage_physical_registry` + `storage_datasets` + `storage_designs`). A recording created from a
  Data Model field is stored in `storage_bindings` with `source_kind = 'model_field'` and carries its
  own `physical_db` / `physical_subtable` / `target_column`; it has no registry or dataset row, so the
  recorded lane could never select it.
- **Root cause 2 (first attempted fix):** joining `output_groups` on `g.resource_id = s.resource_id`
  never matched, because `output_groups.resource_id` is **NULL** for model-field output groups, and
  `output_group_members` has no rows for these signals.
- **Fix:** resolve the binding through the storage object that owns the subtable —
  `storage_bindings.subtable_id → storage_objects`, requiring
  `tags_json->>'machine_ref' = signal_definitions.resource_id::text` **and**
  `tags_json->>'field_key' = signal_definitions.key`. This is required because one physical subtable
  exists per (machine, field): six AA10 machines each own a `condition_*_ambient_temp` table, and
  `model_field_path` alone matches all six.
- **Files:** `apps/center/src/factorix/modules/history_repository.py`
  (`_model_field_binding`, `_query_model_field_rows`, recorded-lane fallback in `query_raw`).
- **Live verification (rebuilt image, migration 0022):**

  ```
  rows: 5
  notes: ['Recorded from the Data Model field `ambient_temp` into
           `fx_t_9ed2d4e81f0c46f9a9e0d25a18492265.condition_aa10_01_ambient_temp`.']
    2026-12-02T04:03:56Z  30.395  GOOD  MANAGED_RECORDED   <- oldest rows of the 24 h window
    2026-12-02T04:04:00Z  30.378  GOOD  MANAGED_RECORDED
    2026-12-02T04:04:01Z  30.381  GOOD  MANAGED_RECORDED
  ```

  The default page is ascending, so those are the oldest rows of the requested window, not "now".
  The lane is nonetheless live: with `order=newest` and `now = 2026-12-03T04:20:39Z`, the newest
  rows are `04:19:55Z 30.258 GOOD`, `04:20:02Z 30.324`, `04:20:09Z 30.448` — a 13.6 s lag behind the
  server clock.
- **`order=newest` was silently ignored on this lane** (it always issued `ORDER BY ts ASC`, so a
  caller asking for recent rows got the oldest ones). `_query_model_field_rows` now reads descending
  when asked for the newest page and still returns the rows ascending, and the recorded branch
  reports "Showing the most recent N rows of the window." instead of a forward cursor.
- **Regression tests:** `apps/center/tests/unit/history/test_history_repository.py`
  - `test_history_repository_recorded_reads_model_field_physical_table` asserts the query targets
    `condition_aa10_01_ambient_temp`, selects `value_f64 AS val`, drops `is_null` transitions, and
    returns `record_kind = MANAGED_RECORDED`.
  - `test_history_repository_recorded_newest_reads_from_window_end` asserts `ORDER BY ts DESC`,
    the newest rows returned ascending, and no forward cursor.

### 5.2 Historian "Records (buckets)" pagination was inert

`RecordsTable` reset its page index through an effect keyed on the `series` array, which the parent
re-creates on every periodic refresh; each refresh therefore pushed the reader back to page 1, so
"Next" appeared to do nothing. The effect now keys on the series tokens (`series.map(s => s.token)`),
and the rendered page is clamped with `Math.min(page, pages - 1)` so a shrinking result set cannot
leave the table on a non-existent page. File: `apps/web/src/pages/historian/HistorianPanels.tsx`.

Verified in the browser on the rebuilt appliance: the label went "1–50 of 564" → "51–100 of 564" and
was still "51–100 of 564" seven seconds later, with `First`/`Previous` enabled.

### 5.3 Storage "Location" showed only the database alias

The tenant database is browsed under the display alias `factorix_telemetry_main` while DDL and
Historian tokens use the physical `fx_t_<tenant>`. The objects table now prints the physical name
under the alias in the `Location` cell whenever they differ — the same treatment the Databases tab
already used — so the two names no longer look like different databases. File:
`apps/web/src/pages/storage-management/StorageObjectsTable.tsx`.

### 5.4 Lab network incident — a Docker subnet covered the plant LAN

All five `PC03` connections flipped to `DEGRADED`/`NETWORK` within the same minute, while the Windows
host itself still reached `192.168.2.108` on `443/1883/502/4840`. Diagnosis from inside the Docker VM:

```
docker run --rm --network host <image> cat /proc/net/route
br-162975695b9b  0000A8C0  00F0FFFF   ->  192.168.0.0/20
```

A hand-created compose network `factorix-edge-acceptance_peer` (`192.168.0.0/20`, created
`01:42:22Z`) covered the plant subnet `192.168.2.0/24`, so every container packet to PC03 was routed
into that empty bridge instead of the default gateway. The network had no compose definition in the
repository and zero containers attached.

- **Remediation:** `docker network rm factorix-edge-acceptance_peer`; no route for `192.168.x`
  remains in the VM.
- **Result:** container probes to `192.168.2.108:443/1883/502/4840/80` all succeed, and
  `connections.health` returned to `HEALTHY` for all five connections with `last_success_at` seconds
  before the check.
- **Prevention recorded in** `docs/testing/test-environment.md` (never create a Docker network on
  `192.168.0.0/16` while testing against a real plant; keep test networks in `172.17.0.0/16`–
  `172.31.0.0/16`) and in `wiki/README.md` §8 troubleshooting table.

This incident was environment, not product: the appliance never lost data, the collector simply had
no route to the source.

### 5.5 Recorded history stopped at the oldest page of the window

The `Recorded` tab showed rows ending ~23 hours before "now" on a 24-hour range, which read as a
stalled recording. It was a paging bug in the signal lane, not missing data:

- **Probe** (`mode=recorded, resolution=auto, max_points=1500`, 24 h window, source token `sig:<uuid>`)
  returned `points=1500, total=1500, truncated=false, next_cursor=<ts>`, first row
  `2026-12-02T04:36:31.734Z`, last row `2026-12-02T05:21:58.718Z` — only the first ~45 minutes of the
  window, and `total` falsely equalled the page size.
- **Root cause:** `_legacy_mode_points` (`apps/center/src/factorix/modules/historian_service.py`) paged
  **ascending from the window start** with `while len(pts) < max_points`, and reported
  `total = len(pts)`. Any window holding more than 1,500 stored rows was silently cut at its oldest
  end.
- **Fix:** for `mode == "recorded"` the lane makes one `provider.query_raw(..., order="newest")` call,
  returns those newest rows in ascending order, sets `total = len(pts)` and no forward cursor, and —
  when the page is filled — appends the note *"Showing the most recent N stored rows of this window;
  narrow the range to read older rows."* `reconstructed` keeps the chronological walk it needs to build
  a step-hold timeline from the window start; the docstring records why the two modes differ.
- **UI:** coverage notes were only rendered in the `Trend` tab and the point-inspector drawer, so the
  `Records` table — the view that shows the capped page — displayed "1.500 rows" with no hint. The
  notes are now printed under the table too (`apps/web/src/pages/historian/HistorianExplorerPage.tsx`).
- **Regression tests:** `apps/center/tests/unit/history/test_historian_legacy_modes.py`
  (`recorded` reads `order="newest"` with no cursor and emits the truncation note; an uncapped page
  has no note; `reconstructed` still walks forward with a cursor).
- **Related fix in the same lane:** `_query_managed_rows` and `_query_model_field_rows` now honour
  `order="newest"` (they previously always issued `ORDER BY ts ASC`), covered by
  `test_history_repository_recorded_newest_reads_from_window_end`.

### 5.6 CI `storage-integration` failed only on the subprocess recovery test

The first CI run on the remediation commit (`47038968161`, `c352bd3f`) failed the
`storage-integration` job in `Run integration tests` while `python-unit` and `web-build` passed:

```
FAILED test_edge_review_integration.py::test_real_subprocess_abrupt_exit_recovery_r01[post-td-pre-pg]
FAILED test_edge_review_integration.py::test_real_subprocess_abrupt_exit_recovery_r01[post-pg-pre-ack]
Failed: Worker exited before becoming ready
```

Both are the child-process tests: they start a second interpreter that must `import factorix`. The
workflow exports `PYTHONPATH: "$GITHUB_WORKSPACE:$GITHUB_WORKSPACE/apps/center/src:…"`, and GitHub
does not shell-expand `$VAR` inside an `env:` value, so the child received a literal
`$GITHUB_WORKSPACE` path and died on import. The pytest process itself was unaffected because the
integration `conftest.py` inserts the source roots into `sys.path`.

- **Fix in the test:** `_child_python_env()` derives the source roots from the test file's own
  location and passes them to the child, so the test no longer depends on an ambient `PYTHONPATH`.
- **Fix in the workflow:** the three `PYTHONPATH` values now use `${{ github.workspace }}`.
- **Evidence:** with `PYTHONPATH` emptied (the CI condition), `pytest ...::test_real_subprocess_abrupt_exit_recovery_r01 -q` → **2 passed in 27.67 s**; the full local scope
  (`apps/center/tests/integration apps/acquisition/tests/integration`) → **62 passed** twice: 562.98 s with the repo `PYTHONPATH`, and 586.11 s with `PYTHONPATH` cleared.
- **Result:** CI run [47042274310](https://github.com/dangtai111325/factoriX/actions/runs/47042274310) on `d4de80b` is **green on all three jobs** (`storage-integration` 05:24:51Z→05:30:08Z).

---

## 6. Per-finding verification (`EDGE-001` – `EDGE-023`)

Each row names the test that exercises the finding's own failure mode. "Unit" tests live in
`apps/center/tests/unit/replication/test_edge_review_regressions.py`; "Int" tests in
`apps/center/tests/integration/test_edge_review_integration.py`. The whole of both files was run on the
final code with `PYTHONPATH` empty (the CI condition): **46 unit + 27 integration = 73 passed, 0 failed,
0 skipped in 338.30 s**. The two `EDGE-022` rows and the `EDGE-014` assertions were added in this pass.
Where §2's "Related evidence" column still reads as a gap, this table and its test ids are the
authoritative, executed state.

| ID | Failure mode exercised | Test | Verdict |
|---|---|---|---|
| EDGE-001 | Outbox/latest state after a crash before ack; recovery of verified history | Unit `test_r01_failed_outbox_capture_records_explicit_gap`, `test_capture_does_not_claim_gap_was_committed_on_failure`; Int `test_real_pg_ingestion_outbox_rollback_and_dedup_r01`, `test_real_rabbitmq_unacked_channel_close_redelivers_r01`, `test_real_pg_td_capture_intent_reconciliation_components_r01`, `test_real_worker_restart_and_broker_exhaustion_r01`, `test_real_subprocess_abrupt_exit_recovery_r01[post-td-pre-pg]`, `[post-pg-pre-ack]` | PASS |
| EDGE-002 | Only successfully stored rows are forwarded (mixed success/permanent failure) | Unit `test_formula_latest_uses_older_success_when_newest_td_write_fails`; Int `test_real_worker_mixed_td_success_and_perm_failure_r02` | PASS |
| EDGE-003 | ACK withheld when Central TDengine write fails; bad hash rejected | Unit `test_r03_tdengine_outage_does_not_apply_history_or_advance_checkpoint`; Int `test_real_pg_tdengine_strict_ack_and_hash_rejection_r03` | PASS |
| EDGE-004 | Central Historian reads TDengine replica history, not PostgreSQL | Int `test_real_tdengine_composite_key_and_fidelity_r04_r05`, `test_real_pg_td_calculated_and_model_streams_r09_r10`; Unit `test_r10_model_recorded_representation_is_forwarded_to_capture` | PASS |
| EDGE-005 | Replica schema keeps `(ts, event_key)` composite key and per-stream subtables | Unit `test_r05_r04_replica_tdengine_schema_has_composite_key_and_isolated_subtable`; Int `test_real_tdengine_composite_key_and_fidelity_r04_r05` | PASS |
| EDGE-006 | Backfill pages local TDengine, retries a failed page, survives offline → reconnect | Unit `test_backfill_history_pages_retry_without_advancing`, `test_backfill_preview_on_edge_and_center`; Int `test_real_pg_td_backfill_30d_and_10k_cursor_r06_r07`, `test_real_pg_td_backfill_offline_to_reconnect_r08` | PASS |
| EDGE-007 | Calculated, model and managed records travel on their own streams with stable identity | Unit `test_r09_calculated_outputs_enter_operational_history_capture`, `test_managed_redelivery_uses_schema_specific_identity`, `test_r20_historical_replay_does_not_trigger_central_managed_recording`; Int `test_real_pg_td_calculated_and_model_streams_r09_r10` | PASS |
| EDGE-008 | Capture uses the active epoch; a pending reset retries and fences older rows | Unit `test_r11_pending_epoch_transition_retries_after_reconnect`, `test_r12_model_capture_after_reset_uses_active_epoch`; Int `test_real_pg_td_offline_epoch_transition_and_post_reset_model_r11_r12` | PASS |
| EDGE-009 | Denied nested fields stripped; policy change re-checked at send time | Unit `test_r13_filter_model_body_strips_denied_nested_fields`, `test_r14_policy_authorization_respects_ancestors_and_updates`, `test_r14_queued_backlog_excluded_at_send_time_after_policy_change`; Int `test_real_pg_nested_model_deny_and_policy_change_backlog_r13_r14` | PASS |
| EDGE-010 | Coverage reported PARTIAL when the window exceeds the replicated range | Unit `test_r15_partial_coverage_when_window_exceeds_replicated_range`; Int `test_real_pg_td_partial_coverage_r15` | PASS |
| EDGE-011 | Catalog delta emitted after pairing for create, rename and move | Int `test_real_pg_catalog_delta_create_rename_move_r16_r17` | PASS |
| EDGE-012 | Snapshot chunks bounded by both row count and 512 KiB | Unit `test_r18_catalog_snapshot_bounded_chunks`; Int `test_real_pg_catalog_100k_chunk_sizes_r18` | PASS |
| EDGE-013 | Center Data Model merges two Edge origins with effective quality/origin | Int `test_real_pg_enterprise_model_multi_edge_and_on_change_r19_r20` | PASS |
| EDGE-014 | Storage inventory exports the real schema, retention and recording counts | Unit `test_catalog_snapshot_includes_storage_inventory` (asserts `schema`, `retention_days=30`, `recorded_sources_count=2`, and that `size_bytes` is an explicit `None` rather than a fabricated number); browser: Storage Management shows `Databases 1`, `Supertables 13`, `Subtables 697`, search `ambient` → `12 objects match`, object `condition_aa10_01_ambient_temp` with alias **and** physical database, drawer agrees | PASS (UI: Edge role) |
| EDGE-015 | Only one background leader holds the advisory lock | Unit `test_r21_single_leader_lock_and_entrypoint_config`; Int `test_real_pg_background_leader_handoff_r21` | PASS |
| EDGE-016 | Edge-local pause survives a Center heartbeat | Unit `test_r22_edge_local_pause_survives_center_heartbeat`; Int `test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23` | PASS |
| EDGE-017 | Receiver rejects a malformed envelope / wrong content hash | Unit `test_replication_rejects_invalid_envelope`; Int `test_real_pg_tdengine_strict_ack_and_hash_rejection_r03` | PASS |
| EDGE-018 | Latest lane sends the newest value first and keeps history ordered | Int `test_real_pg_wan_backlog_latest_first_history_ordered_r26` | PASS |
| EDGE-019 | Checkpoint advances by sparse intervals, not a full rescan | Unit `test_checkpoint_advances_contiguous_ranges`, `test_r25_sparse_checkpoint_difference`, `test_r25_checkpoint_reconciliation`, `test_r25_checkpoint_response_preserves_catalog_and_scopes_telemetry`; Int `test_real_pg_td_stale_center_backup_checkpoint_repair_r25`, `test_real_pg_r25_repair_tracks_pruned_sparse_current_epoch` | PASS |
| EDGE-020 | Capture records a quota gap instead of summing the whole outbox | Unit `test_outbox_capacity_records_a_gap_without_enqueueing` | PASS |
| EDGE-021 | Fair inbox selection: one `WAITING_METADATA` group cannot starve the rest | Int `test_real_pg_fair_inbox_selection_no_starvation_r24` (500 waiting, 5 applied) | PASS |
| EDGE-022 | Heartbeat reports per-connection OT health, not "all healthy because the runtime is up" | Unit `test_r22_heartbeat_reports_real_ot_connection_health` (100 connections, 90 down → `healthy_connections=10`, `runtime_health=DEGRADED`, seven axes present), `test_r22_heartbeat_zeroes_connection_health_when_acquisition_down`, `test_r22_edge_local_pause_survives_center_heartbeat`; Int `test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23` (axes persisted) | PASS (data); the seven-axis **Center** overview page cannot be exercised on this Edge-only appliance — recorded as a scope limit, not a defect |
| EDGE-023 | Rotation lifecycle `PENDING_DELIVERY → DELIVERED → CONFIRMED` | Unit `test_center_pause_remains_effective_and_rotation_confirmation_returns_status`; Int `test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23` | PASS |

Reproduce:

```powershell
$env:PYTHONPATH=""   # CI condition
python -m pytest apps/center/tests/unit/replication/test_edge_review_regressions.py `
                 apps/center/tests/integration/test_edge_review_integration.py -q
```

---

## 7. Second remediation pass: `EDGE-024` – `EDGE-031`

The review in `C:\Users\Ave-T14-001\Downloads\review-edge.md` (sections 4–5) raised eight findings on
top of the 23 already closed above. All eight were reproduced against the code and fixed on `edge`;
the live appliance was rebuilt and migrated afterwards.

### 7.1 What changed

| ID | Fix |
|---|---|
| EDGE-024 | Recorded backfill replays the stored contract: physical `event_key` (no `rec:` hash), `data_epoch`, `quality`/`quality_reason`, `is_null`, `source_timestamp`/`publish_timestamp`. Every scanned row is emitted (no NULL filter) and pagination uses the composite cursor `(ts, event_key)` with `ts > last OR (ts = last AND event_key > last_ek)`. `replica_history_records` and the `rep_*` stables gained `quality_reason` and `is_null` (migration `0023`). |
| EDGE-025 | The embedded-PostgreSQL tuner no longer writes `synchronous_commit = off`; it rewrites any existing line to `on` and appends it when absent. Derived-state transactions keep their own `SET LOCAL` scope. |
| EDGE-026 | `StorageRevisionService.resolve_bindings` resolves a signal in `signal_definitions` first, then in `replica_signals` (tenant-scoped) and refuses an archived/inaccessible replica with `REPLICA_SIGNAL_UNAVAILABLE`; the binding records `source_origin = REPLICA` and keeps the mapped Center id. `load_models` unions `replica_models.fields_json` (no fabricated spec). A replicated model snapshot is recorded through `storage_model_recorder` only while the Edge link is `ONLINE`. |
| EDGE-027 | `replica_latest` updates compare the full `(epoch, event_time, sequence)` tuple parsed from the stored `ordering_key`, so a later sequence wins when timestamps tie. |
| EDGE-028 | `query_replica_history(..., mode=...)` filters recorded vs live streams; every point carries `stream_kind` and `record_kind` (`REPLICATED_RECORDED` / `REPLICATED_OPERATIONAL`), plus `quality_reason`/`is_null`. Historian passes the selected mode and the UI labels both replica kinds. |
| EDGE-029 | Connection create/pause/resume/update/archive, Data Model create/patch/state/archive, signal bulk create/properties/action (including tombstones) and dashboard archive/unarchive/permanent delete now emit a catalog delta in the mutation transaction. |
| EDGE-030 | Migration `0024` adds `replica_catalog_revision` (per-tenant counter), renumbers the journal contiguously and enforces `UNIQUE (tenant_id, revision)`. `record_catalog_change` allocates via `INSERT … ON CONFLICT DO UPDATE … RETURNING`; the snapshot reports `catalog_revision = 0` for an empty journal; the sender pushes only the contiguous prefix and advances `last_pushed_catalog_rev` only after a successful send; `emit_catalog_change_safely` logs the swallowed exception instead of hiding it. |
| EDGE-031 | `backup_appliance.ps1` dumps PostgreSQL in both deployment modes (external container, or embedded via `su postgres` + `/usr/lib/postgresql/17/bin/pg_dump`), copies a transaction-consistent `spool.sqlite` (SQLite online backup), copies `/data/tls` (or `MISSING.txt`), and keeps the SHA-256 manifest and retention. The restore runbook covers TLS fingerprint pinning and spool backlog checks. |

### 7.2 Per-finding verification

| ID | Failure mode exercised | Test | Verdict |
|---|---|---|---|
| EDGE-024 | Backfill preserves identity/quality/NULL/epoch and pages tied timestamps | Unit `test_recorded_backfill_keeps_identity_quality_and_pages_tied_timestamps`; Int `test_real_pg_td_recorded_metadata_and_stream_kind_r24_r28` | PASS |
| EDGE-025 | Entrypoint never disables durability | Unit `test_r21_single_leader_lock_and_entrypoint_config` (asserts `synchronous_commit = on`, no `= off`) | PASS |
| EDGE-026 | Replica signal/model binding resolves without fake ids; archived replica refused | Int `test_real_pg_replica_signal_and_model_binding_resolver_r26` | PASS |
| EDGE-027 | Same epoch/timestamp resolves by sequence | Int `test_real_pg_replica_latest_uses_sequence_tie_breaker_r27` | PASS |
| EDGE-028 | Recorded vs live stream labelling end to end | Int `test_real_pg_td_recorded_metadata_and_stream_kind_r24_r28` | PASS |
| EDGE-029 | Catalog deltas for connection, signal bulk, model, dashboard | Int `test_real_pg_connection_create_pause_archive_catalog_emitters_r29`, `test_real_pg_signal_bulk_and_model_catalog_emitters_r29`; Unit `test_publish_archive_delete_emit_catalog_changes` | PASS |
| EDGE-030 | Concurrent revisions are unique/contiguous; empty journal is revision 0; holes hold the prefix | Int `test_real_pg_catalog_revision_allocator_serialises_writers_r30`, `test_real_pg_catalog_revision_zero_and_contiguous_prefix_r30` | PASS |
| EDGE-031 | Backup contains the spool payload and the TLS identity, and dumps PostgreSQL in both modes | Script reviewed; read-only probes on the live appliance (see §7.4) | PASS (script); a full backup+restore rehearsal remains a separate operational exercise |

### 7.3 Suites run on the final code

| Scope | Command | Result |
|---|---|---|
| Center unit + contracts, acquisition unit, safety, simulators | `pytest apps/center/tests/unit apps/center/tests/contracts apps/acquisition/tests/unit tests/safety tests/simulators -q` | **1609 passed in 100.75 s** |
| Edge review integration (real PostgreSQL 17 + TDengine 3.4 + RabbitMQ) | `pytest apps/center/tests/integration/test_edge_review_integration.py -q` | **34 passed in 629.78 s** |
| Web type check | `npm run check` in `apps/web` | `tsc --noEmit`, exit 0 |

New tests added in this pass:

- `apps/center/tests/unit/replication/test_backfill_recorded_fidelity.py::test_recorded_backfill_keeps_identity_quality_and_pages_tied_timestamps`
- `apps/center/tests/unit/test_dashboard_service.py::test_publish_archive_delete_emit_catalog_changes`
- `apps/center/tests/integration/test_edge_review_integration.py::test_real_pg_replica_latest_uses_sequence_tie_breaker_r27`
- `...::test_real_pg_td_recorded_metadata_and_stream_kind_r24_r28`
- `...::test_real_pg_catalog_revision_allocator_serialises_writers_r30`
- `...::test_real_pg_catalog_revision_zero_and_contiguous_prefix_r30`
- `...::test_real_pg_signal_bulk_and_model_catalog_emitters_r29`
- `...::test_real_pg_connection_create_pause_archive_catalog_emitters_r29`
- `...::test_real_pg_replica_signal_and_model_binding_resolver_r26`

`apps/center/tests/unit/test_pg_explorer_role.py::test_migration_0015_is_the_single_head_with_short_revision_ids`
now expects the single head `0024_catalog_revision_allocator`.

### 7.4 Live appliance deployment

- `docker compose build factorix` and `docker compose up -d --no-deps factorix` only; the PostgreSQL, RabbitMQ and TDengine containers and their volumes were not touched.
- Alembic moves from `0022_epoch_applied_coverage (head)` to `0024_catalog_revision_allocator (head)`; health/readiness and the PC03 connection/signal counts are re-checked afterwards.
- Replica stables gain `quality_reason` and `is_null` through the idempotent `ALTER STABLE … ADD COLUMN` that runs when a write reports a missing column (the failed batch is retried); reads fall back to the old column set until then.
- Backup targets were exercised read-only on the live appliance: the SQLite online backup of `/data/acquisition/spool.sqlite` returned `PRAGMA integrity_check = ok` with the `spool` table present, and `/data/tls` copied out with `fingerprint.sha256`, `server.crt`, `server.key`.

Outcome of the live run (2026-12-03 09:06Z):

| Check | Result |
|---|---|
| `docker compose up -d --no-deps factorix` | only the appliance container was recreated; PostgreSQL, RabbitMQ and TDengine kept `RestartCount = 0` |
| Alembic | `0022_epoch_applied_coverage (head)` -> `0024_catalog_revision_allocator (head)` |
| `GET /health/live`, `GET /health/ready?verbose=1` | `{"status":"live"}`; `{"status":"ready","role":"EDGE","initialized":true}` with ingestion and acquisition `HEALTHY`, `broker_ok = true`, `notify_bridge.connected = true` |
| Connections / signals | 5 `ACTIVE` connections, 336 signal definitions |
| `SHOW synchronous_commit` | `on` |
| Live data continuity | `st_machine_condition_value` holds 13,259,200 rows (2026-11-18 -> 2026-12-03 09:09:23Z) and `st_machine_state_change` wrote at 09:09:40Z, seconds after the restart |
| Replica stables | this appliance is an Edge with `replica_signals = 0`, so no `rep_*` stable exists here; the added-column path is covered by `test_real_pg_td_recorded_metadata_and_stream_kind_r24_r28` against a real TDengine instead of a live `ALTER` |
| Logs | no `Traceback`, `ERROR` or `CRITICAL` line since the restart |
| Browser smoke test (read-only) | Overview reads `Signals · 336 of 336 good`, `Connections · 5 online`, `Data collection: Collecting normally`, and shows no warning banner; Historian `AA10-01 · ambient_temp` returns 1,774 readings with inspector fields `Quality`, `Bucket`, `Record`, `Series`; Storage Management reads `Databases 1`, `Supertables 13`, `Subtables 697`, search `ambient` → `12 objects match`, drawer `Bindings 1`; `/models` reads `36 models · 36 running`. No console error and no failed `/api` request. |
| Replica stream labels | not observable on this appliance because it is an Edge with `replica_signals = 0`; the API contract is covered by `test_real_pg_td_recorded_metadata_and_stream_kind_r24_r28`. |
| Backup stages (live, read-only) | `docker exec factorix-postgres pg_dump -U factorix -d factorix -Fc` produced a 7.4 MB archive whose `pg_restore -l` lists 657 TOC entries and 96 `TABLE DATA` sections, including `alembic_version`, `connections` and `signal_definitions`; the SQLite online backup of `/data/acquisition/spool.sqlite` returned `integrity: ok` with the `spool` table; `docker cp ...:/data/tls/.` returned `fingerprint.sha256`, `server.crt` and `server.key`. The `taosdump` stage was **not** rehearsed on the live appliance: it would dump 5.5 GB, so that stage is covered by review of the script only. |
| CI on `fec9237` | run [47073687673](https://github.com/dangtai111325/factoriX/actions/runs/47073687673) completed with `python-unit` success, `web-build` success, `storage-integration` success |
