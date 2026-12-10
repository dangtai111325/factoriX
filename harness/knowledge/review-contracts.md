# Review contracts — `docs/README.md` section ledger

**Baseline:** `5bb8200` (branch `main`), worktree `/srv/dangtai/worktrees/iiot-platform/harness-foundation`.
**Audit date:** 2026-12-10. **Scope:** `docs/README.md` only (this file is the second owned artefact).
**Method:** every section of the 4 837-line document was read; the principal contracts were then verified on **both
sides** (producer and consumer, doc statement and source) from a `git archive` snapshot of the same commit. Doc line
numbers written `L####` are the baseline (`5bb8200`) numbers, not the post-edit numbers.
**No commit, no push, no test, no container and no runtime command was executed for this audit.** Every statement
below is a static-source fact or an explicit "unverifiable".

## 1. Verdict vocabulary

| Verdict | Meaning |
|---|---|
| `current` | Deep-checked against source in this pass; no contradiction found. |
| `corrected` | A contradiction was found and fixed in place; the change is listed in §3. |
| `checked` | Read and cross-checked for structure, pins and cross-references, but not exhaustively source-verified statement by statement. |
| `historical` | ADR decision text, plan/status capture or Phần VIII appendix. Kept verbatim by the document's own convention (`L12-13`); only a dated correction note was added. |
| `unverifiable` | Depends on live production data, measured performance, a CI run or an external artefact. Listed in §5, not silently changed. |

## 2. Section ledger

### Phần I — Kiến trúc đích (`L76`)

| Section (baseline line) | Verdict | Evidence / note |
|---|---|---|
| Target State Architecture (`L81`) | `current` | Roles, lanes and stores match `docker-compose.yml`, `infrastructure/docker/entrypoint.sh`, `platform/settings.py::BrokerSettings`, `application/installation/capabilities.py`. |
| §1 Logical & Runtime Architecture mermaid (`L83-107`) | `corrected` | SPA nav label was `Factory Model` + `Safe Reset Modal`; changed to `Asset Model` … `Administration` (`apps/web/src/components/shell/Sidebar.tsx:47,71,80,92,104,115,127`). No reset modal exists in the SPA. |
| §2 Clean Separation of Concerns (`L109`) | `current` | `5 OT protocol clients` matches `apps/acquisition/src/factorix_acquisition/errors.py` `PROTOCOL_CAPABILITIES` (5 entries); TDengine `3.4.3.9` and RabbitMQ `4.4` match the compose file. |
| §3 Navigation & Safe Reset (`L118`) | `corrected` | Sidebar parent + 2 children confirmed (`Sidebar.tsx:71-76`); legacy redirect list extended with `/historian`, `/historian/designer(/:id)`, `/historian/catalog(/:id)` (`apps/web/src/App.tsx`). |

### Phần II — ADRs (`L130`) — all `historical` (decision text untouched)

| ADR (baseline line) | Verdict | Contradiction found → note added |
|---|---|---|
| ADR-001 RabbitMQ (`L135`) | `historical` | Correction block cited the test stack as "still pins 4.0"; CT-15 is closed (all three compose/CI files use `rabbitmq:4.4-management-alpine`). Note appended. |
| ADR-002 TDengine (`L170`) | `historical` | Same CT-15 closure for `tdengine/tsdb:3.4.3.9`. |
| ADR-003 Recording modes (`L204`) | `checked` | No contradiction found. |
| ADR-004 LiveState/freshness (`L235`) | `checked` | Thresholds and enums re-checked in `domain/signal_state.py`, `domain/health.py`. |
| ADR-005 Ordering/epoch (`L266`) | `checked` | `persist.py` order (fence → dedup → TD → recording → PG commit → ACK) unchanged. |
| ADR-006 No edge daemon (`L289`) | `historical` | Correction block said `/edge-sync/*` "is not served" and acquisition "still updates `edge_nodes`"; both false at `5bb8200` (router answers 410, table dropped by `0016`). Note appended. |
| ADR-007 Safe reset (`L329`) | `historical` | Protected scope names `historian_saved_views`, which does not exist (`saved_queries` is the table). Note added; decision text kept. |
| ADR-008 Control plane (`L354`) | `historical` | Same `historian_saved_views` correction; also records the real split `storage_dsl.py` / `storage_compiler.py`. |
| ADR-009 Physical-first UI (`L377`) | `historical` | Line counts and the 2639-line page are "at SHA `400dba1`" and labelled as such in the text; left verbatim. |
| ADR-010 Model output (`L461`) | `historical` | `storage_recording.py` and `storage_source_bindings_v2` do not exist; superseded by ADR-016 (`storage_model_recorder.py`, `storage_record_outbox`, `storage_bindings`). Note added. |
| ADR-011 Row assembly (`L535`) | `historical` | `storage_row_assembly` table and `storage_assembly.py` do not exist; policy is `storage_bindings.row_assembly_policy`. Note added. |
| ADR-012 Registry (`L613`) | `checked` | `storage_objects` / `storage_physical_registry` types match migrations `0008`/`0009`. |
| ADR-013 Operations saga (`L691`) | `checked` | Status enum checked against migration `0009` (see Phần V corrections). |
| ADR-014 Source binding (`L782`) | `checked` | `storage_bindings` columns and `row_assembly_policy` values match migration `0010`. |
| ADR-015 Clean install (`L862`) | `historical` | Context listed "Modbus TCP/RTU, OPC UA, MQTT Sparkplug B, HTTP REST"; the runtime ships `modbus_tcp`, `opcua`, `mqtt`, `http`, `websocket` only. Note added. |
| ADR-016 Model-field path (`L947`) | `current` | Module map matches `apps/center/src/factorix/modules/` (all named modules exist). |
| ADR-017 Ownership map (`L1021`) | `historical` | Four rows were stale (Legacy Edge, `connections.health*`, `commissioning_jobs`, `edge_nodes`); rows corrected in place **and** a correction note lists what changed. |
| ADR-018 Contract versioning (`L1106`) | `checked` | No contradiction found. |
| ADR-019 Dashboard Studio (`L1155`) | `historical` | "No process diagram / SVG canvas" and "stored normalized (schema v1)" described the v1 release only; v2/canvas exists. Note added; `Phần III` carries the v2 contract. |

### Phần III — Hợp đồng giữa các tiến trình (`L1250`)

| Section (baseline) | Verdict | Evidence / note |
|---|---|---|
| Inter-process contracts status (`L1255`) | `corrected` | Status line re-dated to `5bb8200` / 2026-12-10. |
| Known discrepancies `CT-01…CT-22` (`L1292`) | `corrected` | All ids preserved. CT-05 text no longer says "edge mode"; CT-13 now states the permanent 410 plus `revert-to-zero → 410 ENDPOINT_GONE` (`transport/http/routers/auth.py:114`). CT-14/CT-15/CT-19/CT-20/CT-21 rows already matched the code. |
| Single owners (`L1319`) | `checked` | `health_service.py` is the only module with `UPDATE connections … SET health` (`test_health_single_writer.py`). |
| Catalog replication & mount (`L1333`) | `checked` | `0018_replica_catalog` tables and `MIRROR_READ_ONLY` present. |
| Connection report (Q5) (`L1348`) | `corrected` | "Applied by" pointed at `domain.health.apply_connection_report`; the writer is `application/health/health_service.apply_collector_reports` called from acquisition's own `pg_control` pool (`pg_control.py:127,173-175`). Transport row corrected; edge-mode writers marked removed. |
| Configuration flow (`L1420`) | `checked` | `config_provider` listener set (`config_changed`, `epoch_changed`, `commissioning`) matches `config_provider.py:624-626`. |
| Dashboard Studio (`L1491`) | `corrected` + `current` | v1 sections verified against `application/dashboards/*` (49 widget types, limits 40/10/400/1.5 MB, Historian 20/1500/5000/366 d). New **§8 Document schema v2** documents `objects`, `layout_mode`, `CanvasSettings`, `property_bindings` (≤ 16), symbol types, template `PATCH`, `?force=true`, and the v2 limits (`registry.py:23-35`, `documents.py:192-366`, `properties.py:14`). |
| Quality / freshness / health (`L1827`) | `corrected` | `CONNECTION_OFFLINE` **is** produced (`domain/signal_state.py:136`); the "(never produced, CT-12)" claim was the CT-12 defect, now fixed. Thresholds (`12 000 ms`, `3 × heartbeat = 15 s`, `NO_DATA_MIN_S = 30`) match `domain/health.py`. |
| Installation & role capabilities (`L1943`) | `current` | `capabilities_for_role` table matches `application/installation/capabilities.py` byte for byte (8 capabilities, same EDGE/CENTER values); `role IN ('EDGE','CENTER')` confirmed; `0016` drops the five legacy tables. |
| HTTP between processes (`L1995`) | `corrected` | "three Python processes" → four in `EDGE` / two in `CENTER` (`entrypoint.sh:138,140,161,164`); "210 (method, path) pairs" → **301** (`golden/routes.txt`); legacy Edge section rewritten (410 in every mode, no edge mode). |
| Browser push `WS /stream` (`L2038`) | `checked` | Frame types read against `transport/hub.py`; no evidenced contradiction. |
| LISTEN/NOTIFY channels (`L2075`) | `corrected` | Channel registry is authoritative (`apps/center/tests/contracts/test_notify_payloads.py:34-39`): `config_changed` producers `{config_notify, storage_designs, telemetry_reset, connections}` and listeners `{config_provider, catalog, notify_bridge}`; `health_changed` producers `{health_service, notify}`. Both rows corrected; `notify_bridge` added as a listener. |
| `obs-batch` wire format (`L2152`) | `current` | Prefetch 8 replay / 32 live, `512 MiB` / `256 MiB`, `delivery_limit=5`, `freshness_window_s=12`, `publish_envelope=batch` — all in `platform/settings.py:47-55`; `_settle()` ACK/RETRY/DEAD_LETTER semantics match `platform/broker.py`. |
| Pairing/trust (`L2251`) | `checked` | `0017_fleet_trust_and_pairing` present. |
| Replication engine (`L2267`) | `current` | `replication_outbox` states and `POST /api/v1/replication/ingest/batch` exist (`golden/routes.txt`); receipt-vs-applied ACK matches `delivery.py`/`service.py`. |
| Heartbeats (`L2285`) | `corrected` | Ingestion `software_version` is `FACTORIX_INGESTION_VERSION` (default `ingestion-v1`), not the constant `s06-worker` (`application/ingestion/pg_store.py:20-22`); `config_revision = 1` stays. |

### Phần IV — Vận hành (`L2372`)

| Section (baseline) | Verdict | Evidence / note |
|---|---|---|
| Shift operations runbook (`L2377`) | `checked` | No evidenced contradiction; live-appliance statements in §7.4 are `unverifiable` (§5). |
| Backup / restore runbook (`L2441`) | `checked` | `infrastructure/docker/backup_appliance.ps1` has the 5 stages, `KeepCount=7`, SQLite online backup, `/data/tls`, SHA256 manifest. The `taosdump` rehearsal was explicitly not run (doc says so). |
| CPU profiling runbook (`L2548`) | `corrected` | Target 2 described `prefetch_count=128`; annotated that CT-21 changed it to 8/32 (`platform/settings.py:51-52`). |
| Safe reset runbook (`L2643`) | `corrected` | `CLEARED_PG_TABLES` also contains `storage_field_state` and `storage_record_outbox` (`application/reset/constants.py:20-32`); added. The FSM diagram uses conceptual phase names — the real stage ids (`R0_PREFLIGHT…R5_RESUME_AND_AUDIT`) are now listed. §5 UI steps were labelled historical: no `RevertToZeroModal.tsx` exists in `apps/web/src` and no browser code calls `/api/v1/admin/telemetry-reset/*`. |

### Phần V — Storage (`L2749`)

| Section (baseline) | Verdict | Evidence / note |
|---|---|---|
| Data dictionary (`L2754`) | `corrected` | Header pinned TDengine `3.3.6.13`; the shipped image is `tdengine/tsdb:3.4.3.9`. Column limits (`op_string NCHAR(4096)`, `op_json VARCHAR(32768)`, `body_text VARCHAR(48000)`, `errors_json VARCHAR(8192)`) match `platform/tdengine.py`. |
| Version & licence matrix (`L2801`) | `corrected` | RabbitMQ row `4.0-management-alpine (4.0.9, Erlang 27.3.4.19)` → `rabbitmq:4.4-management-alpine`; TDengine row `tdengine/tdengine:3.3.6.13` → `tdengine/tsdb:3.4.3.9`; licensing paragraph updated. §2 POC findings are now explicitly scoped as measured on 3.3.6.13 / 4.0.9 (historical evidence, not current pins). |
| Storage DSL & SchemaCompiler (`L2859`) | `corrected` | Row-width guard is `ROW_WIDTH_EXCEEDED` at 64 500 B in `modules/storage_dsl.py` field validation (max row 65 531 B); `modules/storage_objects.py` separately warns above 65 535 B. There is no `SchemaCompiler` class — DDL is `modules/storage_compiler.py`. Both statements corrected. Limits `MAX_DSL_BYTES=512 KiB`, `MAX_DEPTH=24`, string/enum 15 000, json 60 000 confirmed. |
| Physical object operations (`L2952`) | `corrected` | Object hierarchy wrote `fx_t_<tenant>_<name>`; tenant DBs are `fx_t_` + the tenant UUID's 32 hex chars (`apps/shared/src/factorix_core/tdengine/naming.py:18-20`), user DBs keep their own name. State list, `If-Match`, 403/409 codes verified (`routers/storage/td_objects.py`). |
| Reconciliation (`L3095`) | `corrected` | `storage_operations.status` list corrected to the migration `0009` CHECK; `FAILED_FENCED` belongs to `telemetry_generations.lifecycle_state` (`0008:60`). |
| PostgreSQL explorer (`L3162`) | `corrected` | `SENSITIVE_TABLES` is `{alembic_version, admin_accounts, secret_store, sessions, password_reset_codes, login_throttle, audit_events, peer_trust, pairing_sessions}` (`platform/pg_explorer_role.py`). `edge_enrollment_tokens` was dropped by `0016` and is not in the set; `peer_trust` / `pairing_sessions` were missing from the doc. |

### Phần VI — Kiểm thử (`L3271`)

| Section (baseline) | Verdict | Evidence / note |
|---|---|---|
| Isolated test & QA env (`L3276`) | `current` | `docker-compose.test.yml` and `.github/workflows/ci.yml` use the production images (`postgres:17-alpine`, `rabbitmq:4.4-management-alpine`, `tdengine/tsdb:3.4.3.9`), as CT-15 requires. |
| Golden API contracts (`L3379`) | `corrected` | The capture is from baseline `1cd21f38` (2026-11-10) and lists a 5-item nav including "Coming Soon"; a dated note now says the route snapshot is authoritative and the sidebar has 10/11 items. Endpoint rows are historical capture. |
| Storage & Historian test matrix (`L3430`) | `unverifiable` | "264 scenarios" comes from `reports/test-results.json`; no test was run in this audit. |
| E2E browser walkthrough (`L3512`) | `checked` | Not executed; UI routes referenced exist except the reset modal (see Phần IV). |

### Phần VII / VIII

| Section (baseline) | Verdict | Evidence / note |
|---|---|---|
| Nghiệm thu 31 findings (`L3629`) | `checked` | Plan/status capture; the S17 row ("remove `apps/edge` / `/edge-sync/*`") is already done in code, the row is a plan record and was left verbatim. |
| Phụ lục lịch sử (`L3680`+) | `historical` | Verbatim history by the document's own rule (`L3680` header). Not edited. The benchmark report already carries a RETRACTED banner (`L3861`) with the correct current versions, protocols and delivery limit. |

## 3. Corrections applied to `docs/README.md` (baseline line → change)

1. `L8-10` — status paragraph re-dated to `5bb8200` / 2026-12-10 and points at this ledger.
2. `L95` — mermaid SPA label: `Factory Model` → `Asset Model`; `Safe Reset Modal` → the current nav tail.
3. `L124` — legacy URL list completed (`/historian`, designer, catalog).
4. `L154-157` (ADR-001) — dated note: CT-15 closed, test stack = production images.
5. `L189-192` (ADR-002) — same note for `tdengine/tsdb:3.4.3.9`.
6. ADR-006 correction (`L313-316`) — new dated note: `/edge-sync/*` answers 410 in every mode; `edge` is ignored; `edge_nodes` no longer written.
7. `L346` (ADR-007) — dated note: `historian_saved_views` → `saved_queries`; `revert-to-zero` is 410.
8. `L368` (ADR-008) — dated note: same table correction; `storage_dsl.py` + `storage_compiler.py` instead of one `SchemaCompiler`.
9. `L521-523` (ADR-010) — dated note: `storage_recording.py` / `storage_source_bindings_v2` do not exist (ADR-016 path).
10. `L597-598` (ADR-011) — dated note: `storage_row_assembly` / `storage_assembly.py` do not exist.
11. `L875` (ADR-015) — protocol list corrected to the five shipped connectors; note added.
12. `L1061` (ADR-017) — Legacy Edge row: no writer, five tables dropped by `0016`, 410 in every mode.
13. `L1068` — `connections.health*` row: single writer `health_service.py`.
14. `L1071` — `commissioning_jobs` writers: `edge_sync` removed.
15. `L1073` — `edge_nodes` row: table dropped.
16. `L1094` — ADR-017 dated correction listing the four row changes.
17. `L1206,1227` (ADR-019) — dated note: schema v2 + canvas exist; v1 statements scoped to the v1 release; template `PATCH`; `?force=true`.
18. `L1265` — "three Python processes" → four (`EDGE`) / two (`CENTER`).
19. `L1300` (CT-05) — health events described by producer, not "edge mode".
20. `L1308` (CT-13) — permanent 410 + `revert-to-zero` 410.
21. `L1353-1354` (Q5 contract) — applied-by and transport corrected to `apply_collector_reports` on acquisition's pool.
22. `L1388-1391` — edge-mode writers marked removed; single `HealthService` writer.
23. `L1491-1822` — new §8 "Document schema v2" (current contract for canvas/objects/property bindings/symbols/templates/v2 limits).
24. `L1842` — `CONNECTION_OFFLINE` is produced (CT-12 fixed).
25. `L1999` — "three processes" → the FactoriX processes.
26. `L2017-2022` — Legacy Edge API: permanently retired, 410 in every mode, no `edge` mode, route table retained only until the router is deleted.
27. `L2024-2027` — collector-mode defaults: `entrypoint.sh`, `Settings.collector_mode`, Dockerfile and compose all default to `acquisition`; `edge` only warns (CT-14 closed).
28. `L2031` — route snapshot: **301** method+path lines at `5bb8200`.
29. `L2088` — `config_changed` producer `application/collector/config_notify.py`; `notify_bridge` added as listener.
30. `L2091` — `health_changed` producers: `health_service` + ingestion `notify`; acquisition removed.
31. `L2301` — ingestion `software_version = FACTORIX_INGESTION_VERSION` (CT-19 fixed).
32. `L2611` — prefetch finding annotated with the CT-21 fix (8/32).
33. `L2687` — cleared tables add `storage_field_state`, `storage_record_outbox`.
34. `L2710` — FSM stage ids (`R0_PREFLIGHT…R5_RESUME_AND_AUDIT`) stated next to the conceptual diagram.
35. `L2719` — reset UI section marked historical (no modal/API client in the SPA).
36. `L2757` — data-dictionary engine `3.4.3.9`.
37. `L2814` — RabbitMQ row `rabbitmq:4.4-management-alpine`.
38. `L2815` — TDengine row `tdengine/tsdb:3.4.3.9`.
39. `L2821` — POC findings explicitly scoped to 3.3.6.13 / 4.0.9 as historical evidence.
40. `L2835` — row-width guard located in `storage_dsl` (and the 65 535 B object-layer warning).
41. `L2853` — licence paragraph image name.
42. `L2943` — `json` type row: guard wording.
43. `L2968` — tenant database naming `fx_t_<32 hex>`.
44. `L3110` — `storage_operations` status enum (migration `0009`); `FAILED_FENCED` reattributed.
45. `L3189-3192` — explorer denylist = `SENSITIVE_TABLES`.
46. `L3381` — golden-capture note: 5-item nav is a 2026-11-10 snapshot, not the current sidebar.

## 4. Deliberately not changed

* **ADR decision text** — kept verbatim; every change is a dated `Correction (2026-12-10, doc audit)` note, per `L12-13`.
* **Phần VIII** — verbatim history by its own header (`L3680`). The retracted benchmark report already carries its RETRACTED banner and the correct versions.
* **`CT-nn` / `EDGE-nnn` / `Rnn` ids** — none renamed or deleted. `CT` references went 61 → 63 (two deliberate cross-references added: CT-15 in the POC-scope note, CT-21 in the CPU runbook).
* **Heading anchors** — `##` count 9 → 9, `###` 58 → 58 (the table of contents anchors are unchanged). Only `####` (219 → 226) and `#####` (74 → 75) grew, from the new correction notes and §8.
* **Historical product counts** (336 signals, 36 models, 5 connections, 7 stables, 324 subtables) — an appliance fact, not a code fact (§5).
* **`plan`/status tables in Phần VII** — plan records; only the live-appliance claims are flagged as unverifiable.

## 5. Remaining unverifiable claims

| Claim (baseline line) | Why unverifiable here |
|---|---|
| 5 connections / 336 signals / 36 data models (`L113, L125, L229, L2672-2676, L2725, L2739-2741`) and 7 stables / 324 subtables / 4 dashboards (`L2499`) | Row counts of a specific appliance database. No database was queried (no runtime access by instruction). |
| CPU/RAM baselines and the FX-S07/S08/S09 impact estimates (`L2556-2570, L2603-2625`) | Measured on another host; the optimisation targets were not re-profiled. |
| POC timings `0.334 s / 899 obs/s`, `4 969 obs/s`, `taosdump` restore `1/1` (`L2837-2838`) | Benchmarks on Docker Desktop hardware; not re-run. Kept as historical evidence. |
| "264 scenarios" test matrix (`L3430`) and `reports/test-results.json` | Test artefact of a previous session; no test was executed. |
| 50 / 219 / 30 acceptance-case tables and the "299 unverified" count (`L4145, L4200, L4424`) | Appendix traceability tables; source is a prior review exercise, not code. |
| Live-appliance section §7.4 (`L4826-4836`): 657 TOC entries, 7.4 MB dump, `integrity_check = ok`, "no Traceback since restart", `taosdump` **not** rehearsed | Requires the live appliance; explicitly read-only observations of an earlier session. |
| GitHub Actions run URLs / "CI green" statements | External CI history; no run inspected. |
| Exact patch versions `postgres 17.11`, RabbitMQ `4.4.x` Erlang, `python 3.14` host venv, `node v24.16.0`, `React 18.3.1`, `Vite 5.4.11`, `TS 5.6.3`, `@xyflow/react 12.12.1`, `Playwright 1.65.0` (`L2813-2817`) | The compose files pin `postgres:17-alpine` / `rabbitmq:4.4-management-alpine` without digests; host tool versions are environment facts. `package.json` was not audited in this pass. |
| "2 425 `/api/v1/…` requests in 6 h, 0 to `/edge-sync/*`" (`L2012`) | A dated observation of the live appliance access log. |
| TLS identity details (`L1989`: ECDSA P-256, `{data_dir}/tls/server.crt`) | Not re-inspected in this pass (provisioning code not read end-to-end). |

### 5.1 Version claims that are now stated as tags, not patch numbers

The matrix previously asserted `4.0.9` / Erlang `27.3.4.19` and `3.3.6.13`. The shipped tags are
`rabbitmq:4.4-management-alpine` and `tdengine/tsdb:3.4.3.9` (`docker-compose.yml`, `docker-compose.test.yml`,
`.github/workflows/ci.yml`). Those tags are **not digest-pinned**, so an exact patch level cannot be asserted from
the repository; the doc now states the tag only.

## 6. Current vs reported/historical test results

* **Nothing was executed for this audit** — no `pytest`, no compose, no CI, no container, no database query.
* Every test count in the document (264 scenarios, 732 passed, 109 passed, "all cells pass", `test_*` names in the
  CT table) is **as reported by earlier sessions**; it is reproduced, not re-verified.
* What *is* machine-checkable and was checked is static: the route snapshot `golden/routes.txt` (301 method+path
  lines), the channel registry in `test_notify_payloads.py`, `SENSITIVE_TABLES`, the capability matrix, migration
  `0009`/`0010` CHECK constraints, the broker settings dataclass, and the dashboard registry constants.
* The document's own distinction is preserved: claims phrased as "verified/measured" stay tied to their original
  date or appliance; claims phrased as current are the ones corrected above.

## 7. Out-of-scope findings for the owner (not edited)

| File | Issue |
|---|---|
| `apps/README.md:4` | Claims the entrypoint starts roles `EDGE`, `CENTER`, **`STANDALONE`**. No `STANDALONE` role exists: `application/installation/capabilities.py` has `ROLES = {"EDGE", "CENTER"}` and rejects anything else with `422 INVALID_ROLE`. |
| `README.md` (root) and `wiki/README.md` | Not owned by this task; not audited. Version or role claims there may carry the same drift. |
| `docs/README.md` Phần VII S17 row (`L3854`) | Still reads as pending ("Remove `apps/edge` / `/api/v1/edge-sync/*`"), although the package and module are gone and the router only answers 410. Left verbatim as a plan record; worth a status flip in a follow-up. |
