# FactoriX — Tài liệu kỹ thuật

Bản phát hành nằm ở [trang tải bộ cài](../README.md#tải-bộ-cài--demo-preview). Luôn đối chiếu phiên bản, commit và schema trước khi dùng tài liệu của nhánh phát triển. Xem [cách đo dung lượng và thời điểm](../harness/knowledge/domains/health-overview.md#storage-measurements).

Để kiểm tra hành vi của nhánh hiện tại, đọc [vận hành nền tảng công nghiệp](industrial-runtime.md) cùng các hợp đồng dưới đây.
Tệp này tập hợp kiến trúc đích, các quyết định kiến trúc (ADR), hợp đồng, quy trình vận hành, mô hình lưu trữ và các báo cáo kiểm thử theo từng mốc.
Xem [hướng dẫn từng màn hình](../wiki/README.md), [cách đọc biểu đồ](dashboard-chart-reference.md) và [tổng quan sản phẩm](../README.md).

**Phạm vi cập nhật ngày 28-12-2026.** Các mục thu thập, OPC UA, tổng hợp nhiều Edge, Dashboard, Historian và phục hồi ghi nhận thay đổi sau `aee8481`. Số đo trong báo cáo cũ chỉ áp dụng cho bản dựng và bộ dữ liệu được nêu tại đó. Sự hiện diện của mã nguồn, trình mô phỏng hoặc một bài kiểm thử thành công chưa xác nhận bản cài cụ thể đang chạy mã này.

**Mốc rà soát tổng thể lịch sử:** `5bb8200` (2026-12-10), không phải xác nhận toàn bộ `main` hiện tại. Các phần bổ sung sau, như bộ cài và protocol drivers, có phạm vi và bằng chứng riêng. Lần rà soát ngày 2026-12-10
đã kiểm tra lại từng mục với mã nguồn và sửa tại chỗ các tuyên bố sai đã có bằng chứng; sổ đối chiếu theo mục
(nguồn + số dòng, kèm danh sách tuyên bố chưa kiểm chứng được) ở
[`harness/knowledge/review-contracts.md`](../harness/knowledge/review-contracts.md). Bản trước mô tả `main` tại
2026-12-03 sau khi hợp nhất nhánh `edge` và ghi rằng mã thực thi không đổi so với `9aaadd2`. Khi mã và tài liệu
lệch nhau, mã là nguồn sự thật và tài liệu này phải được sửa trong cùng thay đổi.

Các ADR và báo cáo nghiệm thu được giữ theo thời điểm ghi nhận. Khi vận hành, đối chiếu mục cập nhật cùng cấu hình, schema và phiên bản đã cài.

## Mục lục

- [Phần I — Kiến trúc đích](#phần-i--kiến-trúc-đích)
  - [Target State Architecture — Acquisition + RabbitMQ + TDengine + Historian & Storage](#target-state-architecture--acquisition--rabbitmq--tdengine--historian--storage)
- [Phần II — Architecture Decision Records](#phần-ii--architecture-decision-records)
  - [ADR-001: RabbitMQ 4.4 Quorum Queues as Durable Telemetry Transport](#adr-001-rabbitmq-44-quorum-queues-as-durable-telemetry-transport)
  - [ADR-002: TDengine 3.4 Data Plane, Per-Tenant DBs & Registry Ownership](#adr-002-tdengine-34-data-plane-per-tenant-dbs--registry-ownership)
  - [ADR-003: Recording Modes & Full-Fidelity Operational History Tier](#adr-003-recording-modes--full-fidelity-operational-history-tier)
  - [ADR-004: Truthful LiveStateProvider & Freshness Semantics](#adr-004-truthful-livestateprovider--freshness-semantics)
  - [ADR-005: Canonical Observation Ordering, Epoch Fencing & Idempotency](#adr-005-canonical-observation-ordering-epoch-fencing--idempotency)
  - [ADR-006: Self-Contained Local Acquisition (`apps/acquisition`) Without Edge Daemon](#adr-006-self-contained-local-acquisition-appsacquisition-without-edge-daemon)
  - [ADR-007: Safe Selective Telemetry Reset (`CLEAR_TELEMETRY_ONLY`) & Epoch Fencing](#adr-007-safe-selective-telemetry-reset-clear_telemetry_only--epoch-fencing)
  - [ADR-008: PostgreSQL Control Plane Ownership & Declarative Storage AST](#adr-008-postgresql-control-plane-ownership--declarative-storage-ast)
  - [ADR-009: Physical-First TDengine UI](#adr-009-physical-first-tdengine-ui)
  - [ADR-010: Model Output Materialization to TDengine](#adr-010-model-output-materialization-to-tdengine)
  - [ADR-011: Row Assembly and Epoch Idempotency](#adr-011-row-assembly-and-epoch-idempotency)
  - [ADR-012: Physical Storage Object Registry and Dual Representation](#adr-012-physical-storage-object-registry-and-dual-representation)
  - [ADR-013: Storage Operations Saga, Transaction Lifecycle, and Reconciliation](#adr-013-storage-operations-saga-transaction-lifecycle-and-reconciliation)
  - [ADR-014: Canonical Source Binding and Multi-Source Row Assembly](#adr-014-canonical-source-binding-and-multi-source-row-assembly)
  - [ADR-015: Clean Install, Baseline Preservation, and Selective Telemetry Reset](#adr-015-clean-install-baseline-preservation-and-selective-telemetry-reset)
  - [ADR-016: Model-field recording path and the Historian & Storage backend modules](#adr-016-model-field-recording-path-and-the-historian--storage-backend-modules)
  - [ADR-017: Bounded contexts and ownership map](#adr-017-bounded-contexts-and-ownership-map)
  - [ADR-018: Contract versioning for everything that crosses a process boundary](#adr-018-contract-versioning-for-everything-that-crosses-a-process-boundary)
  - [ADR-019: Dashboard Studio — a read-side context that stores metadata only](#adr-019-dashboard-studio--a-read-side-context-that-stores-metadata-only)
- [Phần III — Hợp đồng giữa các tiến trình](#phần-iii--hợp-đồng-giữa-các-tiến-trình)
  - [FactoriX inter-process contracts](#factorix-inter-process-contracts)
  - [Catalog Replication & Factory Mount Contract (Phase 3)](#catalog-replication--factory-mount-contract-phase-3)
  - [Contract: acquisition → Center connection report (Q5)](#contract-acquisition--center-connection-report-q5)
  - [Contract: configuration flow PostgreSQL → acquisition / ingestion](#contract-configuration-flow-postgresql--acquisition--ingestion)
  - [Contract: Dashboard Studio (`/api/v1/dashboards/*`, document schema v1)](#contract-dashboard-studio-apiv1dashboards-document-schema-v1)
  - [Contract: quality, freshness, effective status and health](#contract-quality-freshness-effective-status-and-health)
  - [Installation & Role Capabilities Contract (Phase 1)](#installation--role-capabilities-contract-phase-1)
  - [Contract: HTTP used between processes](#contract-http-used-between-processes)
  - [Contract: browser push (`WS /stream`)](#contract-browser-push-ws-stream)
  - [Contract: PostgreSQL LISTEN/NOTIFY channels](#contract-postgresql-listennotify-channels)
  - [Contract: telemetry wire format on RabbitMQ (`obs-batch`)](#contract-telemetry-wire-format-on-rabbitmq-obs-batch)
  - [Pairing, Trust & Fleet Contract (Phase 2)](#pairing-trust--fleet-contract-phase-2)
  - [Durable Replication Engine Contract (Phase 4)](#durable-replication-engine-contract-phase-4)
  - [Contract: process heartbeats (`collector_runtime_status`, `queues_json`)](#contract-process-heartbeats-collector_runtime_status-queues_json)
- [Phần IV — Vận hành](#phần-iv--vận-hành)
  - [FactoriX Shift Operations Runbook (Release 1.0)](#factorix-shift-operations-runbook-release-10)
  - [Backup, Verification, Restore & Migration Rollback Runbook](#backup-verification-restore--migration-rollback-runbook)
  - [CPU Profiling and Optimization Runbook](#cpu-profiling-and-optimization-runbook)
  - [Safe Telemetry Reset & Preservation Runbook](#safe-telemetry-reset--preservation-runbook)
- [Phần V — Storage](#phần-v--storage)
  - [FactoriX Data Dictionary — PostgreSQL Control Plane (`0008`) & TDengine Data Plane](#factorix-data-dictionary--postgresql-control-plane-0008--tdengine-data-plane)
  - [FactoriX Storage & Historian — Verified Version & License Matrix](#factorix-storage--historian--verified-version--license-matrix)
  - [FactoriX Storage DSL (`factorix.io/storage/v1`) & SchemaCompiler](#factorix-storage-dsl-factorixiostoragev1--schemacompiler)
  - [Physical Object Operations](#physical-object-operations)
  - [TDengine Actual vs Desired Topology Reconciliation](#tdengine-actual-vs-desired-topology-reconciliation)
  - [PostgreSQL Read-Only Explorer](#postgresql-read-only-explorer)
- [Phần VI — Kiểm thử](#phần-vi--kiểm-thử)
  - [Isolated Test & QA Environment Specification](#isolated-test--qa-environment-specification)
  - [Golden API & Behavior Contracts (5 Core Navigations)](#golden-api--behavior-contracts-5-core-navigations)
  - [Storage & Historian Test Matrix (264 Scenarios)](#storage--historian-test-matrix-264-scenarios)
  - [End-to-End Browser Walkthrough Guide (Computer Use & Automation)](#end-to-end-browser-walkthrough-guide-computer-use--automation)
- [Phần VII — Nghiệm thu: 31 phát hiện review](#phần-vii--nghiệm-thu-31-phát-hiện-review)
- [Phần VIII — Phụ lục lịch sử (nguyên văn)](#phần-viii--phụ-lục-lịch-sử-nguyên-văn)
- [Phần IX — Phân phối, cài đặt và phát hành](#phần-ix--phân-phối-cài-đặt-và-phát-hành)
  - [Contract: gói phân phối và compose template](#contract-gói-phân-phối-và-compose-template)
  - [Contract: release manifest và danh tính image](#contract-release-manifest-và-danh-tính-image)
  - [Contract: registry, journal và vòng đời cài đặt](#contract-registry-journal-và-vòng-đời-cài-đặt)
  - [Contract: setup handoff và preflight](#contract-setup-handoff-và-preflight)
  - [Contract: clean-state allowlist](#contract-clean-state-allowlist)
  - [Developer Runbook — build, verify, list, cleanup](#developer-runbook--build-verify-list-cleanup)
  - [Trạng thái và phần chưa kiểm](#trạng-thái-và-phần-chưa-kiểm)

---

## Phần I — Kiến trúc đích


---

### Target State Architecture — Acquisition + RabbitMQ + TDengine + Historian & Storage

#### 1. Logical & Runtime Architecture

```mermaid
flowchart TD
  OT["External / OT Sources<br/>Modbus TCP · OPC UA · MQTT · HTTP · WebSocket"]
  ACQ["FactoriX Acquisition Runtime (apps/acquisition)<br/>Protocol adapters · Decoders · Commissioning · SSRF guards<br/>Local versioned ConfigProvider + LKG snapshot"]
  RQ["RabbitMQ 4.4 Quorum Queues<br/>Topic exchange: factorix.telemetry.ingress<br/>Lanes: telemetry.live.q + telemetry.ingest.q (reject-publish, at-least-once DLX/DLQ)"]
  ING["Center Ingestion Worker<br/>Validate · Epoch Fence · UID Dedup · Recording Policy Engine"]
  TDE["TDengine 3.4.3.9 Data Plane (Port 6041 WS)<br/>Operational History Tier (full-fidelity 15m/value_at/exact avg)<br/>Managed Storage Datasets (ON_CHANGE / EVERY_ACQUISITION / INTERVAL)"]
  PG["PostgreSQL 17.11 Control Plane<br/>Identity · Factory Model · Connections · Signals · Data Models<br/>Storage Designs / Versions / PhysicalRegistry · telemetry_generations"]
  LIVE["LiveStateProvider + HistoryRepository + TelemetryResetService"]
  API["FastAPI REST + WebSocket /stream"]
  UI["React SPA: Overview · Asset Model · Data Collector · Data Models<br/>Historian & Storage (Storage Management · Historian) · Dashboard<br/>Alarms & Events · Analytics · Reports · Administration"]

  OT -->|"Read-only OT"| ACQ
  PG -->|"Config snapshot + LISTEN/NOTIFY + LKG cache"| ACQ
  ACQ -->|"Persistent publish + confirm"| RQ
  RQ -->|"At-least-once delivery + Manual ACK AFTER durable TDengine commit"| ING
  PG -->|"Bindings, active_epoch, recording policies"| ING
  ING -->|"Subtable writes (tenant/series isolated)"| TDE
  ING -->|"Committed live/quality updates"| LIVE
  TDE -->|"Historical queries / ASOF / last_row"| LIVE
  PG -->|"Metadata & policies"| LIVE
  LIVE --> API --> UI
```

#### 2. Clean Separation of Concerns

| Plane | Responsibility | Store / Broker |
|---|---|---|
| **Control Plane** | Auth/RBAC, Factory hierarchy, Connections (`secret_store` encrypted), 336+ Signals, 36+ Data Models (`spec_json`), Storage DSL ASTs/versions/registry, `telemetry_generations` epochs, operation/reset audit | **PostgreSQL 17.11** |
| **Acquisition Plane** | Local site worker owning 5 OT protocol clients/timers, block reading, commissioning probes, SSRF/DNS validation; zero Edge enrollment or loopback HTTP outbox | **Site Process (`factorix-acquisition`)** |
| **Reliable Transport** | Decoupled ingress buffering, durable publish confirms, bounded quorum queues (`reject-publish`), retry delivery limit -> DLQ quarantine | **RabbitMQ 4.4 Management Alpine** |
| **Time-Series Data Plane** | Canonical high-compression TSDB holding both automatic **Operational History** (guaranteeing 15m sparklines, sample-weighted aggregates, and `value_at` parity) and published user **Storage Designs** | **TDengine 3.4.3.9 (`taos-ws-py`)** |

#### 3. Navigation & Safe Reset Contract

- **Sidebar `Historian & Storage` (Main Nav, right after `Data Models`):** 2 child items, per ADR-009 (deliberate
  deviation from plan §2, which lists Designer / Catalog / Historian; see ADR-009 "Deviation from plan §2"):
  1. `Storage Management` (`/historian/storage`, wizards under `/historian/storage/*`)
  2. `Historian` (`/historian/historian`)
- **Legacy URL Compatibility:** `/historian`, `/historian/explorer`, `/historian/policies`, `/historian/retention`, `/historian/designer(/:id)`, `/historian/catalog(/:id)` and `/storage` redirect into the new workspace while preserving query params (`apps/web/src/App.tsx`).
- **Safe `Revert To Zero` (`CLEAR_TELEMETRY_ONLY`):** Orchestrated multi-stage saga (`R0`–`R5` in `TelemetryResetService`) that fences writes via `telemetry_generations.active_epoch += 1`, purges tenant-scoped TDengine data, RabbitMQ old-epoch backlog, exports, and PG runtime state while keeping **100% of configuration entities, accounts, Factory Model, 5 Connections, 336 Signals, and 36 Data Models intact**, keeping the admin logged in without ever routing to `/register`.


---

## Phần II — Architecture Decision Records

### Quy tắc vòng đời quyết định và baseline (ADR Lifecycle)

| Trạng thái | Ý nghĩa |
|---|---|
| `PROPOSED` | Đề xuất chưa ràng buộc |
| `APPROVED` | Hướng đã được người có thẩm quyền duyệt |
| `IMPLEMENTED` | Candidate có thật, chưa mặc nhiên đạt |
| `ACCEPTED` | Đạt tiêu chí kỹ thuật hoặc thiết kế trong phạm vi ghi nhận |
| `ACTIVE` | Được áp dụng cho baseline và môi trường được nêu rõ |
| `DEFERRED` | Hoãn, chưa được thực hiện trong phạm vi hiện tại |
| `HOLD` | Tạm giữ, không tiếp tục cho đến khi có quyết định |
| `SUPERSEDED` | Được thay bằng quyết định khác |
| `REJECTED` | Không được chấp nhận |

Chỉ dùng ADR cho quyết định có ảnh hưởng đáng kể đến kiến trúc, dữ liệu, bảo mật, runtime hoặc hợp đồng. Không gán lại trạng thái hàng loạt cho ADR lịch sử. Code tồn tại không chứng minh được phê duyệt; đạt kỹ thuật không đồng nghĩa Owner đã nghiệm thu nghiệp vụ.

ADR mới ghi `id`, `status`, `owner`, `authority_ref`, `decided_at`, `problem`, `options`, `decision`, `rationale`, `scope`, `constraints`, `contracts`, `supersedes`, `effective_baseline`, `verification`. Ghi chưa biết khi chưa có bằng chứng; `ACTIVE` phải có phạm vi và baseline cụ thể.

| Chiều baseline | Bằng chứng |
|---|---|
| Kiến trúc/hợp đồng | ADR và contract đang áp dụng |
| Thiết kế | Tham chiếu thiết kế đã duyệt hoặc chưa xác định |
| Source | Full SHA, nhánh, worktree và diff |
| Build | Image ID/digest hoặc checksum gói, nhãn revision |
| Deploy | Đích, service, image và revision thực tế đang phục vụ |
| Dữ liệu/cấu hình | Migration head và cấu hình được phép quan sát; không đọc secret để điền |



---

### ADR-001: RabbitMQ 4.4 Quorum Queues as Durable Telemetry Transport

- **Status:** Accepted
- **Date:** 2026-11-10 (corrected 2026-11-18, see "Correction")
- **Decision Drivers:** Elimination of loopback HTTP polling delays, durable buffering across TDengine restarts/spikes, strict zero silent `drop-head`, clear separation of transport vs storage.

#### Context

Previously, Edge wrote batches into a local `outbox.sqlite` file and forwarded them over loopback HTTP (`POST /api/v1/edge-sync/observations`) to Center, which synchronously inserted into PostgreSQL `observations`. Under multi-protocol load (~300+ obs/s) and DB bloat (24+ GB PG), synchronous request timeouts caused retries, queue buildup in SQLite, and intermittent stale/bad UI flaps.

#### Decision

Adopt **RabbitMQ Quorum Queues** (`factorix.telemetry.ingress` **topic** exchange -> two quorum lanes: `factorix.telemetry.live.q` bound `telemetry.live.v1.*` and `factorix.telemetry.ingest.q` bound `telemetry.v1.*`) with:
1. **Publisher Confirms (`mandatory=True`)** from `factorix-acquisition` (`aio-pika`).
2. **Manual ACK strictly AFTER durable TDengine commit** in `IngestionWorker`.
3. **At-least-once Dead Lettering** (`x-dead-letter-strategy: at-least-once`, `x-overflow: reject-publish`) routing poison/repeatedly failing events to `factorix.telemetry.dlq` after bounded retries (`x-delivery-limit`).
4. **No `drop-head`:** Overflow raises backpressure to Acquisition (`DeliveryError`), never silently dropping historical events at the tail/head.
5. **Transport only:** RabbitMQ NEVER appears in the UI as a Storage Destination.

#### Correction (2026-11-18, ADR-017/ADR-018 review)

- Production runs **`rabbitmq:4.4-management-alpine`** (`docker-compose.yml`); the original text said 4.0. The test stack
  (`docker-compose.test.yml`) still pins 4.0 - tracked as CT-15 in Phần III.
- *(2026-12-10, doc audit)* CT-15 is closed: `docker-compose.test.yml` and `.github/workflows/ci.yml` now run
  `rabbitmq:4.4-management-alpine` and `tdengine/tsdb:3.4.3.9`, i.e. the production images
  (`test_safety_guards.py::test_test_stack_uses_production_images`).
- The ingress exchange is a **topic** exchange with two lanes (live = at most 12 s old at publish time, replay/"legacy"
  otherwise); the DLX is a direct exchange. Messages are v2 batch envelopes (`obs-batch` (Phần III)).
- Queue names and queue arguments are frozen runtime resources (ADR-018).

#### Consequences

- **Positive:** Decouples OT acquisition latency from TDengine storage commit latency; survives TDengine restarts cleanly without halting polling; exposes real queue depth/oldest-age health.
- **Negative / Mitigation:** Quorum Queues keep Raft logs in memory/disk and are unsuitable for unbounded multi-million message backlogs (>5M msgs). Bounded `x-max-length` + emergency local spool + explicit health alerting mitigate runaway growth; RabbitMQ Streams remain a documented future upgrade path only if `x100`+ workloads prove necessary.


---

### ADR-002: TDengine 3.4 Data Plane, Per-Tenant DBs & Registry Ownership

- **Status:** Accepted
- **Date:** 2026-11-10 (corrected 2026-11-18, see "Correction")
- **Decision Drivers:** High-compression TSDB storage replacing 24 GB PG `observations` bloat, strict multi-tenant isolation, safe `CLEAR_TELEMETRY_ONLY` resets, AGPL-3.0 compliance.

#### Context

Storing all telemetry in monthly PostgreSQL `observations` partitions grew PostgreSQL to `24.13 GB` (`~32M` rows) in short order, slowing vacuuming, queries, and backups. Meanwhile, TDengine restricts `DELETE` queries to timestamp predicates (`ts <= ...`) on tables/subtables.

#### Decision

1. **Physical Tenant Isolation:** Each FactoriX tenant owns an isolated TDengine database named deterministically `fx_t_<tenant_hex>` (Precision `'us'`, `CACHEMODEL 'last_row'`, `CACHESIZE 16`). Cross-tenant data NEVER shares a TDengine database or supertable.
2. **Typed Operational + User-Managed Supertables:**
   - System Operational History STables (`op_float64`, `op_int64`, `op_bool`, `op_string`, `op_json`) auto-populated for live sparklines and model lookbacks.
   - User-managed Storage Design STables/subtables compiled from `factorix.io/storage/v1` AST.
3. **PG `storage_physical_registry` Ownership:** Every TDengine database/STable/subtable created by FactoriX is registered in PostgreSQL (`tenant_id`, `design_version_id`, `dataset_id`, `signal_id`, `td_database`, `td_stable`, `td_subtable`, `status`). Telemetry resets enumerate exact registered subtables rather than wildcards.
4. **Network Service Boundary:** Interact exclusively via `taos-ws-py` WebSocket (`:6041`) to a standalone TDengine Community container (production image `tdengine/tsdb:3.4.3.9`).

#### Correction (2026-11-18)

- Production runs **`tdengine/tsdb:3.4.3.9`**; the original text said 3.3.6.13 (it was still pinned by `docker-compose.test.yml`
  at the time of this note, CT-15).
- *(2026-12-10, doc audit)* CT-15 is closed: the test stack and CI now run `tdengine/tsdb:3.4.3.9` and
  `rabbitmq:4.4-management-alpine`, the production images.
- Physical objects are registered in `storage_objects` (ADR-012); the logical `storage_physical_registry` of point 3
  is still written by the design publish path. Unifying the two registries is Phase C5 (ADR-017).

#### Consequences

- **Positive:** 100% deterministic tenant isolation; per-subtable `DELETE WHERE ts <= ...` or scoped epoch purge cannot leak across tenants; clean separation from PostgreSQL control plane.
- **Negative / Mitigation:** No native cross-store distributed SQL transactions between PG and TDengine. Solved via PostgreSQL `storage_operations` saga journal + immutable design versions + `active_epoch` fencing.


---

### ADR-003: Recording Modes & Full-Fidelity Operational History Tier

- **Status:** Accepted
- **Date:** 2026-11-10
- **Decision Drivers:** Zero loss of 15-minute Signal sparklines and Data Model `value_at()`/`ts()` accuracy when user Storage Designs select `ON_CHANGE`.

#### Context

In baseline production (`36` running Data Models, `408` `model_refs`, `336` active Signals), `6` models use `value_at(sigA, ts(sigB))` and the Signals screen renders 15-minute sparklines. If an unchanging analog or boolean signal were stored *only* via `ON_CHANGE` in a single table, a 15-minute unchanged signal would have zero intermediate points for exact `count/avg` or sparkline fidelity, and resetting/pausing a user Storage Design could break Data Collector diagnostics.

#### Decision

Separate storage concerns into **two explicit tiers in TDengine**:
1. **Operational History Tier (Built-in, bounded retention e.g. 7–30 days configurable):** Automatically records acquired observations per bound signal at full configured acquisition fidelity (including quality transitions & activity evidence), powering:
   - Signal `15m` sparklines (`/api/v1/observations/history`)
   - Data Model `ts()`, `value_at()`, and `/api/v1/observations/aggregate` exact `count/avg/min/max`
   - Historian `Full-fidelity observations` mode when within operational retention
   Pausing or archiving a user Storage Design NEVER breaks Operational History.
2. **User-Managed Storage Datasets (Storage Designer -> Catalog -> Historian):** Follow explicit immutable published **Recording Policies**:
   - `ON_CHANGE` *(Default)*: records when typed value changes (exceeding optional numeric deadband), when quality changes, or when `maxCheckpointInterval` (heartbeat keepalive) elapses.
   - `EVERY_ACQUISITION`: records every valid acquisition cycle.
   - `INTERVAL`: fixed interval / window sampling with explicit downsampling labeling.

#### Consequences

- **Positive:** Achieves dramatic long-term compression via `ON_CHANGE` in long-retention datasets while preserving 100% backward parity for `15m` sparklines, `count/avg`, and all `36` baseline Data Models.
- **Negative / Mitigation:** Both tiers are cleanly metered separately (`ops_writes` vs `managed_change_writes`) so operators are never misled by fake compression ratios, and both tiers live within per-tenant `fx_t_<hex>` TDengine DB so `CLEAR_TELEMETRY_ONLY` clears both cleanly.


---

### ADR-004: Truthful LiveStateProvider & Freshness Semantics

- **Status:** Accepted
- **Date:** 2026-11-10 (point 4 superseded 2026-11-18)
- **Decision Drivers:** Eliminate stale/bad ghosting during `ON_CHANGE` recording, reconnects, and service restarts without false `GOOD` badges.

#### Context

In distributed IIoT systems, storing only value changes creates a classic hazard: a sensor holding constant `25.0 °C` for 2 hours must still show `GOOD` if Acquisition polled it 1s ago, whereas a disconnected sensor holding cached `25.0 °C` must transition to `STALE` after `max(2 * interval_ms, 12000ms)` and automatically recover to `GOOD` upon the first fresh good acquisition — even if the numeric value is still `25.0`.

#### Decision

1. **Dual Timestamps in `LiveStateProvider`:** Track `last_acquired_at` (latest authentic protocol read/keepalive timestamp) independently from `last_value_changed_at` and `last_good_at`.
2. **Backend-Derived `LiveStateProvider`:** Backed by bounded in-memory index + PG `latest_signal_state` snapshot / TDengine `LAST_ROW` hydration on cold start. Updates `last_acquired_at` on EVERY authentic active-epoch acquisition (including `ON_CHANGE` unchanged skips), so unchanged healthy sources NEVER fall `STALE`.
3. **Cold-Start / Broker-Only Guard:** Service boot or open RabbitMQ socket NEVER marks a signal `GOOD`; signals remain `UNKNOWN` / `NO_DATA` or re-evaluated from `last_acquired_at` against current UTC clock (`STALE` if older than threshold) until a fresh active-epoch acquisition arrives.
4. ~~**Shared Freshness Rule:** Frontend `AppContext.tsx` evaluates client freshness strictly using the same server-synced rule~~ -
   **superseded (2026-11-18, v6_contracts Q2):** the **server is the single evaluator**. The API re-evaluates freshness at
   dispatch and every 5 s (`live_state.refresh_live_message`) with pipeline evidence and sends `freshness`,
   `stale_after_ms`, `delivery_lag_ms`, `evaluated_at`; the browser renders them and keeps only a safety net (a verdict
   older than `stale_after_ms` while push is not live). Threshold: `max(2 x interval, 12 s)` with interval = signal
   `expected_interval_ms`, else job `interval_ms`. A fifth state **DELAYED** (value current at the source, late in the
   pipeline; effective status GOOD) separates transit delay from a silent source. The browser still clears its live
   cache on the `telemetry_reset` frame. Definitions: `freshness` (Phần III).

#### Consequences

- **Positive:** Fixes `STALE` false positives on steady sources AND eliminates ghost `GOOD` states after outages or resets.


---

### ADR-005: Canonical Observation Ordering, Epoch Fencing & Idempotency

- **Status:** Accepted
- **Date:** 2026-11-10
- **Decision Drivers:** Deterministic replay safety across RabbitMQ redeliveries, out-of-order OT clocks, and multi-worker ingestion.

#### Context

OT devices can have skewed or backward clocks (PLC battery loss, daylight saving, retained MQTT messages), and RabbitMQ quorum delivery is at-least-once (messages can redeliver after worker crashes before ACK).

#### Decision

1. **Canonical Observation v1 Schema (`factorix.domain.canonical`):** Every event carries `schema_version=1`, `data_epoch`, `config_revision`, `event_uid` (UUIDv7/deterministic ID per acquisition sample), `tenant_id`, `site_id`, `connection_id`, `acquisition_job_id`, `source_field_id`, `signal_id`, `resource_id`, `source_time`, `acquired_at`, `ingested_at`, `value_type`, `value`, `quality`, `quality_reason`, `origin`, and redacted `provenance` (never containing secrets).
2. **Authoritative Time Ordering:** Live state & historical event ordering uses `(acquired_at, event_uid)` monotonically per signal (`resolve_times` clamps implausible future acquisition skew >5 min with `UNCERTAIN`/`EDGE_CLOCK_FUTURE` while retaining raw `source_time` as queryable metadata). Out-of-order historical inserts are stored at their valid timestamp without rewinding live state to an older sample.
3. **Epoch Fencing + Bounded Idempotency:** Every worker checks `message.data_epoch == current tenant active_epoch` before TDengine/Live persistence. Messages from older epochs are quarantined/discarded cleanly without entering TDengine. Within active epoch, bounded UID deduplication + TDengine timestamp semantics prevent duplicate history rows on redelivery.

#### Consequences

- **Positive:** Eliminates race conditions where an old unACKed message or retained MQTT packet resurrects erased telemetry after a reset or reconnect (`F-19`, `F-20`, `F-29`).


---

### ADR-006: Self-Contained Local Acquisition (`apps/acquisition`) Without Edge Daemon

- **Status:** Accepted
- **Date:** 2026-11-10 (corrected 2026-11-18, see "Correction")
- **Decision Drivers:** Eliminate brittle Edge enrollment/credential/outbox/HTTP-loopback bottlenecks while preserving all 5 OT protocol connectors and UI Connection semantics.

#### Context

FactoriX is deployed as a single site-level Docker Compose/appliance installation. Previously, `apps/edge` ran inside the same container as Center but pretended to be a remote agent: requiring `edge_nodes` enrollment tokens, local credential files, active-config polling over HTTP loopback, SQLite outbox batching, and `POST /api/v1/edge-sync/observations` back into FastAPI. That added serialization overhead, enrollment fragility, and HTTP bottlenecking across 5 protocols.

#### Decision

Replace `apps/edge` with **`apps/acquisition/` (`factorix-acquisition`)**:
1. **Preserve Proven OT Logic:** Reuse/adapt all 5 connectors (`modbus_tcp`, `opcua`, `mqtt`, `http`, `websocket`), `jobs.py`, `mapping.py`, `commissioning.py`, and `timeutil.py`.
2. **Direct PostgreSQL `ConfigProvider`:** Reads active `connections`, `acquisition_jobs`, `source_fields`, `signal_definitions`, `signal_bindings`, `secret_store` (decrypted in-process using `FACTORIX_DATA_KEY` from env), and `telemetry_generations.active_epoch`, listening to PG `LISTEN/NOTIFY` (`factorix_config_changed`, `factorix_epoch_changed`, `factorix_commissioning`) plus periodic fallback poll and read-only LKG cache.
3. **Acquisition leadership (`F-26`).** Acquisition uses a PostgreSQL session advisory lock per installation. A second worker waits while the database recognizes the first session. The device can still receive overlapping polls during a partition. See the failover limits below.
4. **Direct RabbitMQ Publisher:** Publishes canonical batch/events directly to RabbitMQ `factorix.telemetry.ingress` with publisher confirms; writes live connection health/commissioning statuses back to PG `collector_runtime_status` / `connections` + `/stream` notification.

#### Correction (2026-11-18)

- There is **no** `factorix_reset_fence` channel: the reset saga fences through `telemetry_generations.active_epoch` and
  NOTIFY `factorix_epoch_changed` (+ `factorix_config_changed`). Channel list: `notify` (Phần III) (CT-17).
- Acquisition uses **one** session advisory lock per installation (`FACTORIX_ACQUISITION_LOCK_KEY`, default
  `DEFAULT_LOCK_KEY`), not one per tenant.
- `apps/edge` **was retired** in commit `241892e` (S17): the package, its 12 test modules,
  `modules/edge_sync.py` and `appliance_enroll.py` are gone, and `pytest.ini` no longer references it. There is no
  `FACTORIX_COLLECTOR_MODE=edge` selector any more: the image runs one role-aware runtime, `/api/v1/edge-sync/*` is not
  served, and acquisition still updates `edge_nodes` so `/api/v1/edges` and `/overview` keep working.
- Health and commissioning are written straight to PostgreSQL (`collector_runtime_status`, `connections`,
  `commissioning_jobs`) and announced with `factorix_health_changed`; there is no HTTP between the processes
  (`internal-http` (Phần III)).

#### Consequences

- **Positive:** Removes enrollment failures, SQLite loopback queue stalls, and Center HTTP ingest bottleneck; sub-second hot config reload on connection edit/pause/resume.
- **Acquisition takeover.** The Acquisition process now defaults to `always`. On every new PostgreSQL advisory lock grant, including a clean start or reconnect, it waits 5 s and verifies ownership of the exact lock on the same session before polling or commissioning. A lost session requires a new grant and a full wait. Routine checks on a verified session add no delay. Account for the startup delay and possible sampling gap in your readiness budget.
- **Operator setting.** Set `FACTORIX_ACQUISITION_TAKEOVER_DELAY_S` in whole seconds from 1 to 60. Invalid values warn and fall back to 5 s. Apply the policy on every participating Acquisition process. It has no effect on Center. Measure the probe interval, SQL timeout (2 s), scheduling and in-flight equipment reads before changing it. See [session checks](../apps/acquisition/src/factorix_acquisition/config_provider.py) and [process settings](../apps/acquisition/src/factorix_acquisition/__main__.py).
- **Compatibility.** Explicit `FACTORIX_ACQUISITION_TAKEOVER_POLICY=contended` delays only after observing a busy lock. A single-poller installation with an explicit zero delay and no policy keeps its existing opt-out. Unknown policies and explicit `always` with zero delay prevent startup. In a partition these opt-outs can allow overlapping reads when a fresh process sees a free lock before the old one detects loss.
- **Failover limits.** Delaying takeover cannot fence a physical device. For exclusive equipment access use a gateway that enforces increasing fencing tokens on every request or isolate the previous worker before allowing another one to poll. A last-known-good configuration covers read failures only after leadership is acquired.
- **Migration Safety:** Transitional compatibility keeps `/api/v1/connections` and `/overview` response fields intact; the legacy `/api/v1/edge-sync/*` routes and the `apps/edge` package were retired in commit `241892e` after full E2E validation.


---

### ADR-007: Safe Selective Telemetry Reset (`CLEAR_TELEMETRY_ONLY`) & Epoch Fencing

- **Status:** Accepted
- **Date:** 2026-11-10
- **Decision Drivers:** Resolve P0 safety hazard where `Revert To Zero` previously executed `TRUNCATE ... CASCADE` over every public table, destroying user accounts, 5 Connections, 336 Signals, and 36 Models.

#### Context

Previously `identity.revert_to_zero()` truncated every table in `public`, wiped local files, deleted admins, and redirected the frontend to `/register`. Under the new Storage & Historian architecture, operators use `Revert To Zero` to wipe accumulated telemetry & archive data for a clean run without losing hours of Factory Model, Connection, Signal, Model, or Storage Design configuration.

#### Decision

Replace full-wipe truncation unconditionally with **`TelemetryResetService`** (`R0`–`R5` durable saga tracked in `storage_operations` and gated by `telemetry_generations.active_epoch`):
- **Pre-Execution Guard:** Admin password re-auth + CSRF + exact typed confirmation `CLEAR TELEMETRY` + signed preview manifest hash + recent backup/restore confirmation + legal hold check. Legacy `{confirm: "REVERT"}` is explicitly rejected (`422` / `400`).
- **Protected Immutable Config Scope:** Never touches `tenants`, `sites`, `admin_accounts`, `sessions`, `resources`/`resource_relations`, `connections`, `secret_store`, `acquisition_jobs`, `source_fields`, `signal_definitions`, `signal_bindings`, `output_groups`, `model_refs`, `storage_designs`/`versions`/`datasets`/`policies`, `historian_saved_views`, `alembic_version`, or external offline backups.
- **Scoped Data Purge:** Increments `active_epoch` first, pauses Acquisition scope, drains/fences RabbitMQ & emergency spools, clears registered TDengine subtables in `fx_t_<tenant_hex>`, deletes only PG telemetry runtime tables (`latest_signal_state`, `observations`, `ingest_dedup`, `observation_quarantine`, `model_state`, `model_snapshots`), clears export artifacts/caches, verifies preflight vs postflight UUID+SHA256 checksums, and resumes Acquisition if previously active.
- **UI State:** Operator stays logged in (`No Data` / `UNKNOWN` initially); fresh acquisitions auto-populate seconds after resume.

#### Correction (2026-12-10, doc audit)

- The protected scope above names `historian_saved_views`; **no such table exists**. The historian saved-view table is
  `saved_queries` (created in `0001_initial`, extended by `0008_storage_and_historian`) and it is in
  `PROTECTED_CONTROL_PLANE_TABLES` (`application/reset/constants.py`). The rest of the list matches the code at `5bb8200`.
- The legacy full wipe this ADR replaces (`POST /api/v1/admin/revert-to-zero`) now answers `410 ENDPOINT_GONE`
  (`transport/http/routers/auth.py`), so no un-scoped truncate path remains wired.

#### Consequences

- **Positive:** Mathematically prevents configuration loss or post-reset old-epoch data resurrection; idempotently resumable across crash at any stage `R0`–`R5` (`RESET-01..17`).


---

### ADR-008: PostgreSQL Control Plane Ownership & Declarative Storage AST

- **Status:** Accepted
- **Date:** 2026-11-10
- **Decision Drivers:** Single source of truth for Visual Designer and Code DSL, safe schema compilation, zero arbitrary DDL execution from browser.

#### Context

Supporting both a drag-and-drop Visual Storage Designer and a YAML/JSON Code editor requires zero divergence between visual diagrams and declarative text, while protecting TDengine from arbitrary SQL injection or unreviewed destructive DDL.

#### Decision

1. **PostgreSQL 17 Owns All Metadata & ASTs:** Control-plane tables (`storage_designs`, `storage_design_versions`, `storage_datasets`, `storage_field_bindings`, `storage_recording_policies`, `storage_physical_registry`, `storage_dependencies`, `storage_operations`, `storage_exports`, `telemetry_generations`, `historian_saved_views`, `collector_runtime_status`) live in PostgreSQL via forward-only Alembic migrations (`0008_storage_and_historian`).
2. **One Canonical AST (`factorix.io/storage/v1`):** Both Visual and Code modes edit/validate the exact same deterministic AST model. Layout positions (`ui_meta`) never force physical TDengine schema version bumps.
3. **Declarative Compilation Only:** The `SchemaCompiler` resolves `$type[name].signal` references into immutable UUIDs at Validate/Publish and emits deterministic read-only TDengine DDL (`CREATE DATABASE`, `CREATE STABLE`, `CREATE TABLE`) verified against actual TDengine state. Raw SQL/Python execution in DSL or Query inputs is strictly forbidden.

#### Correction (2026-12-10, doc audit)

- `historian_saved_views` in point 1 is `saved_queries` (see the ADR-007 correction); no `historian_saved_views` table
  exists at `5bb8200`.
- Point 2 still holds, but the two compiler entry points are `modules/storage_dsl.py` (AST + field validation, including
  `ROW_WIDTH_EXCEEDED`) and `modules/storage_compiler.py` (DDL). There is no single `SchemaCompiler` class.

#### Consequences

- **Positive:** 100% lossless round-trip between Visual and Code; optimistic concurrency (`409` on stale `version`); zero reliance on TDengine to infer application ownership.


---

### ADR-009: Physical-First TDengine UI

**Status:** Accepted  
**Date:** 2026-11-12  
**Branch:** TDengine-RabbitMQ-Stoorage-Historian  
**Source baseline:** 400dba192eb13be30806dbacb1568ffff23ae26b

---

#### Context

The existing Storage Designer (`StorageDesignerPage.tsx`, 2639 lines) exposes a Dataset abstraction that internally compiles to TDengine objects. Users working with an IIoT platform expect direct control over TDengine physical objects: Database → Supertable → Subtable. The Dataset UI creates a disconnect between what the engineer intends and what gets created.

Key findings from source review at SHA `400dba1`:
- `StorageDesignerPage.tsx:302` sets `step=2` by default, bypassing A1 basics
- `StorageCatalogDetailPage.tsx:383–445` builds a fallback `CompiledDatasetPlan` from client-side heuristics, inventing physical names and hash values
- `apps/web/src/components/shell/Sidebar.tsx:71–79` had 3 navigation children (Designer / Catalog / Historian).
  Note (2026-11-18 correction): plan.md §2 *requires* those 3 children; the earlier wording "instead of the
  required 2" misquoted the plan. The 2-child layout below is a deliberate deviation, see "Deviation from plan §2".
- Backend `storage_dsl.py` (1620 lines) uses `DatasetAst` which does not map 1:1 to physical TDengine objects

#### Decision

Replace the Dataset-centric UX with a **Physical-First UI** where users directly design:
1. **TDengine Database** (3-step wizard A1–A3)
2. **Supertable** (6-step wizard B1–B6)
3. **Subtable** (5-step wizard C1–C5)

The sidebar will have exactly **two children** under `Historian & Storage`:
- `Storage Management` → `/historian/storage`
- `Historian` → `/historian/historian`

Legacy routes (`/historian/designer`, `/historian/catalog`) redirect with query preservation.

#### Consequences

**Positive:**
- Engineers with TDengine background work with familiar concepts
- UI reflects actual physical state from `INFORMATION_SCHEMA` / `SHOW` queries
- No fabricated fallback topology—`OUT_OF_SYNC` shown when actual metadata unavailable
- Wizard per step enforces correct progression: schema before binding, binding before recording

**Negative / Mitigations:**
- Existing `StorageDesignerPage.tsx` and `StorageCatalogPage.tsx` must be replaced, not extended — mitigated by keeping legacy routes as redirects
- `storage_dsl.py` DatasetAst reader kept as compatibility layer; physical AST v2 added alongside
- Migration from `storage_designs`/`storage_datasets` to the physical object registry (implemented as `storage_objects`, `storage_object_drafts`, `storage_bindings` in migration `0009_storage_drafts_lifecycle`) must be additive (no DROP of old tables until migration parity verified)

#### Implementation Notes

- Backend: add `storage_objects.py`, `storage_topology.py`, `storage_revisions.py` modules; keep `storage_designs.py` as legacy adapter
- Frontend: new `StorageManagementPage.tsx` replaces overview; wizards as route-based steps
- TDengine metadata read from actual engine via `INFORMATION_SCHEMA`; never inferred client-side
- Physical topology API: `GET /api/v1/storage/td/topology` returns `actual_state`, `desired_state`, `drift_type`, `last_verified_at`
- Operation saga: `DRAFT → PLANNED → APPLYING → VERIFYING → APPLIED/FAILED/OUT_OF_SYNC`; `publish_state=APPLIED` only after DDL verification

#### Deviation from plan §2 (recorded 2026-11-18, v6 WS-H)

plan.md §2 specifies three children under *Historian & Storage*: `Designer`, `Catalog`, `Historian`.
This product keeps **two** children, by decision of this ADR:

| plan §2 child | Where it lives now |
|---|---|
| Designer (`/historian/designer`) | Storage Management → New ▸ Database / Supertable / Subtable wizards, and New ▸ *Subtables from Data Models* (bulk). Each wizard's Review step shows the DDL produced by the backend compiler (`POST /api/v1/storage/td/plan`). |
| Catalog (`/historian/catalog`) | Storage Management → Objects table / Topology, object detail page (`/historian/storage/object/:id`) with bindings, recording state and lifecycle (pause / resume / retire / delete). |
| Historian (`/historian/historian`) | unchanged. |

Why: the owner's target workflow (tdengine_guide.md: 1 DB, 7 supertables, 324 subtables bound to Data Model
fields) is a physical Database → Supertable → Subtable workflow; a separate logical Designer adds a second
vocabulary without adding capability. Nothing was removed: `/historian/designer`, `/historian/designer/:id`,
`/historian/catalog`, `/historian/catalog/:id`, `/historian/explorer`, `/historian/policies`,
`/historian/retention` redirect (query preserved) to the corresponding page, and the logical
`/api/v1/storage/designs/*` API remains available (it can be surfaced as a tab of Storage Management if the
owner wants the logical layer back). This is a contract deviation of plan §2, not a silent change.

#### References

- plan.md §3, §4, §4A, §5, §7
- ADR-002: TDengine Physical Schema and Isolation
- ADR-005: Canonical Ordering and Idempotency
- Findings: FX-S01, FX-S02, FX-S03 (plan.md §1.2)


---

### ADR-010: Model Output Materialization to TDengine

**Status:** Accepted — partly superseded by ADR-016 (2026-11-18): Data Model fields recorded into user
subtables go through a PostgreSQL transactional outbox, not a RabbitMQ envelope.  
**Date:** 2026-11-12  
**Branch:** TDengine-RabbitMQ-Stoorage-Historian  
**Source baseline:** 400dba192eb13be30806dbacb1568ffff23ae26b

---

#### Context

Data Models in FactoriX compute rule-derived fields from raw signal data. Currently these outputs exist as `model_state`/`model_snapshots` in PostgreSQL and periodic snapshots via `models_engine.py`. When a user wants to store derived field values in TDengine alongside raw telemetry, there is no stable event envelope carrying model outputs through RabbitMQ to the ingestion worker.

Findings from source review:
- `models_engine.py:798–991`: periodic scheduler + background catalog poll every 15s + preview POST per sampleMs
- `ingestion_worker.py:~1920–2220`: formula expressions parsed per trigger/dependency in hot loop — `parse_expression` + `bind` called repeatedly for the same `(formula_id, revision)` pair
- No `ModelFieldUpdate` canonical event type found in RabbitMQ schema; model outputs reach TDengine only as a side-effect of ingestion worker formula evaluation

#### Decision

Define a canonical **`ModelFieldUpdate` event envelope** published to RabbitMQ after model output has been committed and verified as durable:

```json
{
  "event_type": "model_field_update",
  "tenant_id": "<uuid>",
  "model_id": "<uuid>",
  "model_revision": "<int>",
  "field_path": "state",
  "resource_id": "<uuid>",
  "value": "<typed>",
  "value_type": "DOUBLE|VARCHAR|BOOL|...",
  "quality": "GOOD|BAD|UNCERTAIN",
  "acquired_at": "<ISO8601>",
  "source_time": "<ISO8601>",
  "produced_at": "<ISO8601>",
  "event_uid": "<uuid>",
  "data_epoch": "<int>"
}
```

The recording router (`storage_recording.py`) maps `ModelFieldUpdate` events to target TDengine subtable columns via `storage_source_bindings_v2` where `source_kind = 'model_field'`.

#### Consequences

**Positive:**
- Model-derived fields can be stored in the same TDengine subtable as raw signal values without code duplication
- Event UID enables idempotent replay — retries do not produce duplicate rows
- Model revision tracked per binding — schema incompatibilities discovered at binding time, not at write time
- Decouples model evaluation cadence from raw acquisition cadence

**Negative / Mitigations:**
- Must NOT create a feedback loop: `ModelFieldUpdate` must not trigger re-ingestion into acquisition path — enforced via source kind filter in ingestion worker
- Formula caching by `(formula_id, revision)` required to avoid repeated `parse_expression` calls — reduces CPU (finding FX-S08)
- Double-write protection: idempotency key = `(tenant_id, model_id, model_revision, field_path, resource_id, data_epoch, source_time_ms)` checked in dedup store before TDengine write

#### Implementation Notes

- Add `ModelFieldUpdateAdapter` in `models_engine.py` that publishes after verified model snapshot
- Ingestion worker: filter `event_type == 'model_field_update'` and route to `storage_recording.py`
- Compile formula expressions once per `(formula_id, revision)`, cache with LRU
- Recording router reads `source_kind = 'model_field'` bindings from `storage_source_bindings_v2`
- Row assembly policy governs how model fields (5s cadence) are combined with raw fields (1s cadence): see ADR-011

#### Correction (2026-12-10, doc audit)

- `storage_recording.py` and `storage_source_bindings_v2` **do not exist**. Model-field capture is
  `modules/storage_model_recorder.py` writing `storage_record_outbox`, and bindings live in `storage_bindings`
  (migration `0010`); the RabbitMQ `ModelFieldUpdate` envelope described above was superseded by ADR-016.

#### References

- plan.md §6.3, §7.5
- ADR-011: Row Assembly and Epoch Idempotency
- Findings: FX-S08, FX-S09, FX-S11 (plan.md §1.2)


---

### ADR-011: Row Assembly and Epoch Idempotency

**Status:** Accepted  
**Date:** 2026-11-12  
**Branch:** TDengine-RabbitMQ-Stoorage-Historian  
**Source baseline:** 400dba192eb13be30806dbacb1568ffff23ae26b

---

#### Context

A TDengine subtable may bind columns from multiple sources with different update cadences:
- Raw signal (Modbus TCP): updates every 1 second
- Data Model derived field: updates every 5 seconds
- Another signal (OPC UA event): updates on-change only

The timestamp primary key in TDengine is unique per subtable row. Placing values from these mismatched cadences into one wide row requires an explicit **Row Assembly Policy** to prevent silent data fabrication (inventing a simultaneous timestamp that did not exist in reality).

Additionally, after a telemetry reset (`Revert To Zero`), new samples must not be confused with pre-reset samples. The epoch mechanism fences data planes cleanly.

#### Decision

##### Row Assembly Policies (user-selectable at Subtable Step C4 / Supertable Step B5)

| Mode | Behavior | Use when |
|------|----------|----------|
| `INDEPENDENT_EVENTS` | Write one row per source event; unrelated columns are NULL with explicit `NOT_SAMPLED` semantics | Sources are truly asynchronous; no synthetic simultaneity needed |
| `LATEST_AS_OF_TRIGGER` | Trigger source fires; carry-forward latest known value of other columns if `age ≤ max_age_ms`; label as `carried_forward` | Sources update at known different rates; model field lags raw by ≤ 6s |
| `TIME_BUCKET` | Aggregate all sources into fixed-width window (1s/5s/1m); emit one row per bucket with explicit aggregation function per column | Sensor fusion with explicit windowing semantics |
| `EXACT_TIMESTAMP` | Write row only when all bound columns have matching timestamps (within precision tolerance); reject/quarantine otherwise | Synchronized multi-channel acquisition where simultaneity is guaranteed |

##### Epoch Idempotency Contract

Every ingested observation carries `data_epoch` matching the system's current epoch counter. The epoch is incremented atomically during `Revert To Zero` before any telemetry deletion. The ingestion worker:
1. Rejects observations with `data_epoch < current_epoch` (old epoch fenced)
2. Rejects observations with `data_epoch > current_epoch + 1` (future epoch guard)
3. Dedup store key includes `(tenant_id, source_id, event_uid, data_epoch)` — no cross-epoch dedup collision

After reset, old RabbitMQ messages/spool items with stale epoch are drained and rejected (not silently discarded without audit).

##### Idempotency Key for TDengine Writes

```
idempotency_key = SHA256(tenant_id + subtable_name + timestamp_ms + data_epoch + source_event_uid)
```

Stored in `storage_row_assembly.checkpoint_period` table for bounded window. Partial TDengine write success (cross-vgroup) is detected via read-back and per-item retry with same idempotency key.

#### Consequences

**Positive:**
- No synthetic timestamps invented to match mismatched sources
- Reset is safe: old epoch cannot contaminate new TDengine rows
- Partial TDengine INSERT failures (vnode rejection) are handled per-item without duplicate rows

**Negative / Mitigations:**
- `INDEPENDENT_EVENTS` produces sparse wide rows — query must handle NULL semantics; Historian reconstructs step-hold curves correctly by ignoring NULL columns
- `LATEST_AS_OF_TRIGGER` requires bounded carry-forward buffer in ingestion worker memory — bounded by `max_age_ms` and GC policy
- Dedup store grows with throughput — TTL cleanup based on `data_epoch` and watermark; not unbounded

#### Implementation Notes

- `storage_row_assembly` PostgreSQL table stores policy per subtable revision
- `storage_assembly.py` module owns carry-forward buffer state; stateful per (tenant, subtable)
- TDengine INSERT retry: detect `TS_DATA_ALREADY_INSERTED` for idempotent replays; treat as success when payload matches expected schema hash
- Epoch fence: `telemetry_generations.data_epoch` incremented in PostgreSQL before `Clearing` phase of reset FSM
- `ingestion_worker.py` dedup LRU keyed by `(event_uid, data_epoch)` — not just `event_uid` to prevent cross-epoch collision

#### Correction (2026-12-10, doc audit)

- `storage_row_assembly` (table) and `storage_assembly.py` (module) **do not exist**. The row-assembly policy is the
  `storage_bindings.row_assembly_policy` column (`INDEPENDENT_EVENTS`, `LATEST_AS_OF_TRIGGER`, `TIME_BUCKET`,
  `EXACT_TIMESTAMP`, `ATOMIC_EVENT` — migration `0010`). Signal carry-forward lives in the ingestion recording path
  (`modules/recording_policy.py`); model-field last-value state is `storage_field_state` (ADR-016).

#### References

- plan.md §2.4, §7.5 items 10–11, §13A
- ADR-007: Telemetry Reset Epoch Fencing
- ADR-010: Model Output Materialization
- Findings: FX-S04, FX-S05 (plan.md §1.2)


---

### ADR-012: Physical Storage Object Registry and Dual Representation

**Status:** Accepted  
**Date:** 2026-11-13  
**Branch:** TDengine-RabbitMQ-Stoorage-Historian  
**Source baseline:** ed2970c72c4773ff8108e4f8dffc7dc0afa881e0  

---

#### Context

In earlier iterations of FactoriX, storage modeling relied on an abstract "Dataset" layer that hid the underlying physical primitives of TDengine (Databases, Supertables, Subtables). This created impedance mismatches:
- Users could not directly control TDengine-specific properties (vgroups, precision, buffer, duration, keep retention).
- Supertable tags (fixed metadata per device/subtable) were conflated with dynamic timestamped metric columns.
- State in PostgreSQL metadata frequently drifted from the real schemas present in the TDengine cluster, causing silent query failures or invalid DDL execution.

FactoriX requires a physical-first architecture where the UI, API, and storage engine operate on explicit TDengine objects while PostgreSQL maintains an authoritative registry and control plane.

#### Decision

##### 1. Dual Representation Architecture

We adopt a strict dual representation pattern:
- **TDengine (Authoritative Physical Plane):** TDengine is the single source of truth for physical time-series storage, table structures, column definitions, tags, and data retention policies.
- **PostgreSQL (Control Plane Registry):** PostgreSQL tables (`storage_physical_registry`, `storage_revisions`, `storage_operations`) store operational metadata, semantic descriptions, business tags, lineage links to factory hierarchy and data models, and audit records.

##### 2. Canonical Object Identifiers

Every physical storage object has a globally unique, deterministic canonical ID:

| Level | Object Type | Canonical ID Syntax | Example |
|---|---|---|---|
| 1 | Database | `db:<database_name>` | `db:fx_t_default` |
| 2 | Supertable | `stable:<database_name>.<stable_name>` | `stable:fx_t_default.st_cnc_telemetry` |
| 3 | Subtable | `subtable:<database_name>.<subtable_name>` | `subtable:fx_t_default.sub_cnc_01` |

These canonical IDs are used consistently across REST APIs, WebSocket events, frontend route parameters, and topology graph nodes.

##### 3. Physical Metadata Truth & Schema Synchronization

The application never invents synthetic physical objects or relies on unverified in-memory state:
- When querying object details, the backend queries TDengine `information_schema` (`ins_tables`, `ins_tags`, `ins_columns`) or executes `DESCRIBE / SHOW CREATE TABLE`.
- The PostgreSQL registry mirrors physical schema hashes (`schema_hash = SHA256(canonical_ddl)`).
- Schema drift detection runs during startup, background reconciliation, and before any mutation:
  - `IN_SYNC`: Metadata matches physical TDengine schema hash.
  - `DRIFT_DETECTED`: Physical schema modified outside FactoriX control plane.
  - `ORPHANED_PHYSICAL`: Physical table exists in TDengine without PostgreSQL registry record.
  - `MISSING_PHYSICAL`: Registered in PostgreSQL but missing in TDengine cluster.

##### 4. Direct Wizard-Driven Physical Object Lifecycle

Creation and configuration wizards in the UI map 1:1 to physical TDengine DDL:
- **Database Wizard:** Engine configuration, precision (`ms`/`us`), buffer memory, keep retention days, vgroups allocation.
- **Supertable Wizard:** Timestamp column specification, typed metric columns (`DOUBLE`, `BIGINT`, `BINARY`, etc.), and immutable tag schema.
- **Subtable Wizard:** Target supertable selection, tag value assignment, and source binding with explicit row assembly policies.

#### Consequences

**Positive:**
- Eliminates the confusing "Dataset" layer and restores complete visibility into TDengine physical storage.
- Prevents split-brain state through rigorous drift detection and hash verification.
- Enables granular performance tuning (vgroups, buffer, duration) directly per tenant and workload.
- Frontend topology graph renders true physical containment (`Database CONTAINS Supertable`, `Supertable CONTAINS Subtable`).

**Negative / Mitigations:**
- Dual representation requires reconciliation logic when network partitions occur during DDL execution.
- Addressed in ADR-013 via durable multi-phase operation sagas and idempotent reconciliation workers.

#### References

- review.md §1.3, §1.4, §4 (FX-P0-02), §5 (FX-P0-03/04), §13 (FX-P1-01/02)
- ADR-002: TDengine Physical Schema and Isolation
- ADR-009: Physical TDengine-First UI
- ADR-013: Storage Operations Saga and Reconciliation


---

### ADR-013: Storage Operations Saga, Transaction Lifecycle, and Reconciliation

**Status:** Accepted  
**Date:** 2026-11-13  
**Branch:** TDengine-RabbitMQ-Stoorage-Historian  
**Source baseline:** ed2970c72c4773ff8108e4f8dffc7dc0afa881e0  

---

#### Context

Physical DDL operations in TDengine (creating databases, declaring supertables, instantiating subtables, and altering columns/tags) are asynchronous cluster operations. Unlike relational systems with distributed 2PC transactions, TDengine operations cannot participate in an atomic PostgreSQL transaction.

Earlier implementations suffered from severe operational defects:
- Operations were marked `APPLIED` immediately after issuing an HTTP/REST request to TDengine before physical execution completed, resulting in race conditions where subsequent writes failed.
- In-flight drafts were maintained in transient server memory or uncommitted request states, causing lost work on container restart.
- Absence of optimistic concurrency led to silent overwrites when multiple operators configured storage concurrently.
- No automated reconciliation mechanism existed to clean up orphaned partial state after network or service failures.

#### Decision

##### 1. Multi-Phase Operation Saga State Machine

All storage mutations (Create, Alter, Pause, Resume, Retire, Purge) must execute through a durable multi-phase saga:

```
[ DRAFT ] 
    │
    ▼
[ VALIDATING ] ── (syntax / catalog validation fails) ──► [ REJECTED ]
    │
    ▼
[ APPLYING ]   ── (DDL transport failure)              ──► [ FAILED / RETRYING ]
    │
    ▼
[ VERIFYING ]  ── (read-back mismatch or timeout)       ──► [ TIMED_OUT / COMPENSATING ]
    │
    ▼
[ APPLIED ] (Strict invariant: physical read-back confirmed)
```

**Non-Negotiable Rule:** The system NEVER reports `status = APPLIED` or `HTTP 200 OK` (with applied status) until a physical read-back probe (`DESCRIBE <table>` or querying `information_schema.ins_tables`) confirms the target schema exists in TDengine with matching hash.

##### 2. Optimistic Concurrency and Revision Tracking

- Every physical object in `storage_physical_registry` and every draft in `storage_drafts` holds a strictly monotonic `revision_id` (integer) and `revision_sha` (SHA-256).
- Mutating endpoints (`PUT /api/v1/storage/td/objects/{id}`, `PATCH`, `POST .../publish`) mandate an `expected_version` payload parameter or an HTTP `If-Match: "<revision_id>"` header.
- If `expected_version != current_revision_id`, the API immediately rejects the request with HTTP 409 `VERSION_CONFLICT`, returning the conflicting version and user diff.

##### 3. Idempotent Operation Journal

- Every operation is registered in PostgreSQL `storage_operations` before DDL dispatch:
  - `op_id` (UUIDv7, time-ordered)
  - `tenant_id`
  - `target_object_id` (`db:*`, `stable:*`, `subtable:*`)
  - `operation_type` (`CREATE`, `ALTER`, `PAUSE`, `RESUME`, `RETIRE`, `PURGE`)
  - `ddl_statements` (JSON array of executed SQL)
  - `status` (`DRAFT`, `VALIDATING`, `APPLYING`, `VERIFYING`, `APPLIED`, `FAILED`, `ROLLED_BACK`)
  - `error_code`, `error_details`, `retry_count`, `created_at`, `updated_at`
- If a client retries with the same `op_id` or client idempotency key, the server returns the existing operation status without re-executing DDL.

##### 4. Background Reconciliation & Recovery

A background reconciliation worker runs periodically (every 10 seconds):
- Scans `storage_operations` where `status IN ('APPLYING', 'VERIFYING')` with `updated_at < NOW() - INTERVAL '30 seconds'`.
- Issues physical verification probes to TDengine.
- If physical object matches requested specification, transitions operation to `APPLIED`.
- If physical object is absent or corrupted after retry limit, transitions operation to `FAILED` and emits audit events.
- Safely cleans up dangling transient tables created during aborted operations.

#### Consequences

**Positive:**
- Eliminates phantom `APPLIED` states; operators and automated pipelines receive truth-aligned operation status.
- Prevents concurrent overwrite hazards in multi-user industrial environments.
- Provides complete historical auditability of every DDL statement executed against the cluster.
- Self-healing capabilities through background reconciliation.

**Negative / Mitigations:**
- Asynchronous operation requires UI polling or WebSocket subscription to track operation completion.
- Mitigated by returning structured `operation_id` with `GET /api/v1/storage/td/operations/{op_id}` and WebSocket notifications.

#### References

- review.md §5 (FX-P0-03/04), §6 (FX-P0-05), §13 (FX-P1-01/02), §25 (Test cases TD-011..TD-040)
- ADR-005: Canonical Ordering and Idempotency
- ADR-012: Physical Storage Object Registry


---

### ADR-014: Canonical Source Binding and Multi-Source Row Assembly

**Status:** Accepted  
**Date:** 2026-11-13  
**Branch:** TDengine-RabbitMQ-Stoorage-Historian  
**Source baseline:** ed2970c72c4773ff8108e4f8dffc7dc0afa881e0  

---

#### Context

Industrial time-series subtable schemas in TDengine frequently combine columns sourced from disparate sources:
1. **High-frequency raw sensor signals** (e.g. spindle RPM via Modbus TCP at 100ms or 1s intervals).
2. **Derived analytical model metrics** (e.g. running OEE, thermal drift calculations at 5s or 1m intervals).
3. **Asynchronous event-triggered signals** (e.g. part count pulse or alarm transition on-change).

Because TDengine uses a strict timestamp as the primary key per subtable, combining these disparate streams into a single row structure risks data fabrication if simultaneous timestamps are artificially invented, or silent data loss if non-matching samples are discarded.

Furthermore, users configure source bindings from different domain contexts (by physical asset hierarchy, by field connection, or by analytical data model). The system must provide a unified source binding model that resolves to unambiguous physical sources.

#### Decision

##### 1. Three-Perspective Unified Source Binding

The source configuration interface provides three perspectives that map to identical canonical source descriptors:
- **Hierarchy Perspective:** `Plant / Area / Line / WorkCell / Asset / Signal`
- **Collector Perspective:** `Connection / Protocol Driver / Channel / Point`
- **Data Models Perspective:** `Model Class / Instance / Output Metric`

All three perspectives resolve to a deterministic canonical identifier:
- Raw telemetry: `sig:<connection_slug>:<device_id>:<tag_name>`
- Calculated metric: `model:<model_id>:<instance_id>:<field_name>`

##### 2. Server-Side Validation Contract

When validating a subtable design or executing an operation, the backend strictly verifies:
- Every referenced source ID exists and is actively licensed/configured.
- Source data type is coercible to the target TDengine column type (e.g., `FLOAT/DOUBLE`, `INT/BIGINT`, `BOOL`, `BINARY/NCHAR`). Incompatible bindings fail with HTTP 422 `TYPE_MISMATCH`.
- No two columns in the same subtable bind to the exact same canonical source unless distinct transformation or aggregation rules are applied.
- Supertable tag values are immutable per subtable and resolved at creation time.

##### 3. Multi-Source Row Assembly Policies

Each subtable declares an explicit `RowAssemblyPolicy` governing how multi-rate sources populate TDengine rows:

| Policy | Behavior | Constraints & Quality Flags |
|---|---|---|
| `INDEPENDENT_EVENTS` | Arriving source event writes a row immediately at its actual timestamp. Non-firing columns are populated as `NULL`. | Quality indicator marks unset columns as `NOT_SAMPLED`. Zero interpolation error. |
| `LATEST_AS_OF_TRIGGER` | A designated master trigger source triggers row generation. Secondary columns carry forward their latest observed value if `age <= max_age_ms`. | Secondary values carry `CARRIED_FORWARD` quality annotation. If expired, written as `NULL` with `STALE` quality. |
| `TIME_BUCKET` | Fixed time window (e.g. 1s, 5s, 1m). Samples within window are aggregated (last, mean, min, max) into a single row placed at bucket boundary. | Bucket boundary timestamp with explicit window metadata. |
| `EXACT_TIMESTAMP` | Row written only when all bound sources deliver observations with matching timestamps within a tolerance window `delta_ms`. | Incomplete tuples are quarantined in a bounded reorder buffer; discarded if timeout expires. |

##### 4. Change-Only and Heartbeat Recording Policies

To optimize storage without sacrificing fidelity:
- Subtables or individual columns may configure `ChangeOnlyRecordingPolicy` with deadband thresholds (`absolute_epsilon`, `relative_percent`).
- Heartbeat interval ensures a point is recorded at least once every `max_interval_seconds` regardless of change.
- Ingestion worker evaluates recording policies in-stream before dispatching SQL batch inserts to TDengine.

#### Consequences

**Positive:**
- Completely prevents synthetic timestamp fabrication (FX-P0-01, FX-P0-06).
- Supports seamless coexistence of raw field signals and complex data model calculations in the same historian subtable.
- Explicit quality indicators (`GOOD`, `CARRIED_FORWARD`, `STALE`, `NOT_SAMPLED`) enable accurate reconstruction in the Historian timeline without misleading line charts.

**Negative / Mitigations:**
- `INDEPENDENT_EVENTS` increases subtable row count and produces sparse rows.
- TDengine column-oriented storage and compression algorithms handle sparse NULLs efficiently; Historian queries apply forward-fill (`FILL(PREV)`) only when requested by the user.

#### References

- review.md §7 (FX-P0-06/07), §8 (Row assembly), §14 (FX-P1-05/06), §26 (Test cases SRC-001..SRC-032)
- ADR-010: Model Output Materialization
- ADR-011: Row Assembly and Epoch Idempotency
- ADR-012: Physical Storage Object Registry


---

### ADR-015: Clean Install, Baseline Preservation, and Selective Telemetry Reset

**Status:** Accepted  
**Date:** 2026-11-13  
**Branch:** TDengine-RabbitMQ-Stoorage-Historian  
**Source baseline:** ed2970c72c4773ff8108e4f8dffc7dc0afa881e0  

---

#### Context

Industrial edge deployments of FactoriX represent substantial plant engineering investments:
- Configured plant hierarchies (Enterprises, Sites, Areas, Lines, WorkCells, Machines).
- Verified protocol driver connections (Modbus TCP, OPC UA, MQTT, HTTP, WebSocket).
- Commissioned signal point lists and calibration formulas.
- Data models, calculation expressions, user accounts, and security access controls.

A critical defect identified in legacy versions (FX-P0-10/11) was that telemetry clearing mechanisms (`Revert To Zero`) contained destructive paths that executed blanket `TRUNCATE` operations on PostgreSQL tables, destroying configuration alongside time-series telemetry. Furthermore, automated test harnesses and docker-compose files risked data destruction on persistent customer volumes during updates.

A strict boundary must be enforced between the persistent Control Plane and the transient Telemetry Plane, accompanied by a verified, non-destructive selective reset finite state machine.

#### Decision

##### 1. Architectural Plane Separation & Volume Isolation

FactoriX strictly decouples the persistent Control Plane from the Telemetry Data Plane:

| Domain Plane | Storage Engine | Contents | Preservation Rule |
|---|---|---|---|
| **Control Plane** | PostgreSQL 17 | Users, tenants, hierarchies, connections, signals, models, storage object registry, audit logs | **PERMANENTLY PRESERVED.** Never truncated, dropped, or reset during telemetry clearing. |
| **Telemetry Plane** | TDengine 3.4.3.9 | Time-series observations, subtable data points, historical aggregations | **SELECTIVELY CLEARED.** Eligible for purge during telemetry reset without altering table schemas. |
| **Buffer Plane** | RabbitMQ 4.4 Quorum Queues | In-flight messages, spool disk files | **DRAINED.** Flushed or purged during reset; connection topology preserved. |
| **Cache Plane** | Memory / State Cache | Live signal values, freshness timestamps | **CLEARED.** Reset to unobserved state upon epoch advance. |

##### 2. Selective Telemetry Reset Finite State Machine (Stages R0–R5)

To reset operational telemetry without touching customer configurations, the system executes an automated, audited 6-stage finite state machine:

- **Stage R0 (Authentication & Epoch Fence):**
  - Requires explicit administrative role and confirmation token.
  - Atomically increments `data_epoch` counter in `telemetry_generations`.
  - Ingestion workers instantly fence and drop any incoming packets carrying `epoch < current_epoch`.
- **Stage R1 (Broker In-Flight Drain):**
  - RabbitMQ queues are drained of pending messages carrying obsolete epoch identifiers.
  - Spool files on disk created during outages are wiped or archived with reset marker.
- **Stage R2 (Ingestion Worker Quiescence):**
  - Ingestion workers flush pending in-memory batch buffers and enter quiet phase.
- **Stage R3 (TDengine Telemetry Purge):**
  - DDL schemas (Databases, Supertables, Subtables) are **strictly preserved**.
  - Historical data rows are purged via table truncation or partition dropping; table definitions and tags remain intact.
- **Stage R4 (Live State Cache Reset):**
  - `latest_signal_state` table in PostgreSQL is reset or cleared; signal definitions in `signals` table remain 100% untouched.
- **Stage R5 (Resume & Audit Verification):**
  - Ingestion resumes under the incremented epoch.
  - Cryptographic verification report is generated and logged in `audit_events` with before/after row counts, schema parity hashes, and epoch metadata.

##### 3. Destruction Guards in CI, Test, and Packaging

- All automated test runners, CI scripts, and verification suites must run against ephemeral, uniquely namespaced Docker containers (`factorix-ci-<runid>`) with disposable volumes.
- Any command containing `TRUNCATE`, `DROP DATABASE`, or `docker volume rm` on non-test environments is blocked by strict environment variable checks (`FACTORIX_ENV=test` and `ALLOW_DESTRUCTIVE_RESET=true`).
- Release packages and Git branches are subject to clean-room audits (removing mock datasets, dead legacy files, and obsolete PASS claims).

#### Consequences

**Positive:**
- Complete safety for plant configuration assets during maintenance, testing, and telemetry purges.
- Eliminates configuration wiping accidents (resolves FX-P0-10, FX-P0-11).
- Epoch fencing prevents race conditions and out-of-order stale data resurrection after reset.
- Verifiable audit trail provides compliance evidence for regulated manufacturing environments.

**Negative / Mitigations:**
- Multi-stage reset takes longer than an uncoordinated drop (typically 2–5 seconds).
- Acceptable given the absolute priority of configuration preservation in mission-critical manufacturing.

#### References

- review.md §0.1, §10 (FX-P0-10/11), §19, §20, §29 (Test cases RST-001..RST-028)
- ADR-007: Telemetry Reset Epoch Fencing
- ADR-008: PostgreSQL Control Plane and Ownership
- ADR-011: Row Assembly and Epoch Idempotency
- ADR-012: Physical Storage Object Registry

#### Correction (2026-12-10, doc audit)

- At the 2026-12-10 audit the supported set was Modbus TCP, OPC UA, MQTT, HTTP and WebSocket. That audit did not establish Modbus RTU or Sparkplug B support.
- The current [protocol catalog](../apps/shared/src/factorix_core/protocol_catalog.py) has twelve entries, including S7 Classic and EtherNet/IP Explicit. See [read-only protocol drivers](#read-only-protocol-drivers-and-named-jobs) for the supported profiles.


---

### ADR-016: Model-field recording path and the Historian & Storage backend modules

**Status:** Accepted (v6, 2026-11-18) — supersedes the RabbitMQ `ModelFieldUpdate` envelope of ADR-010 for
Data Model fields recorded into user subtables.

#### Context

tdengine_guide.md needs Data Model **fields** written into user-created TDengine subtables with ON_CHANGE
and ON_NEW_EVENT semantics (guide C1/C4/D3), durably and idempotently. The model engine already runs in the
Center process and commits `model_state` in PostgreSQL every sample; there was no path from a model field to a
user subtable (review P0-2, gate G-05).

#### Decision

Record model fields through a **PostgreSQL transactional outbox**, not through RabbitMQ:

```
ModelEngine.process ── one PG transaction ──────────────────────────────┐
  model_state upsert                                                     │
  storage_model_recorder.capture_model_results                           │
    load ACTIVE model_field bindings (cache 10 s)                        │
    compare with storage_field_state (durable last value/quality/null)   │
    on change -> storage_record_outbox row + storage_field_state update  │
commit ◄─────────────────────────────────────────────────────────────────┘
RecordingDispatcher (background, started in app lifespan)
  1. claim: due PENDING rows (FOR UPDATE SKIP LOCKED) get a 60 s lease (next_attempt_at), COMMIT
  2. epoch fence -> INSERT INTO db.sub (existing columns only) — no PostgreSQL transaction open (WS-P P6)
  3. short transaction: CONFIRMED after TDengine accepted; retry with backoff; FAILED (visible) after budget /
     non-retryable error. A crash between 2 and 3 replays the batch after the lease (idempotent upsert).
  prune: CONFIRMED rows older than the keep window, batches of 5000 on the partial index of migration 0012
```

Why: the change decision and its durable record commit atomically with the model state (no lost or invented
change on crash); the outbox is replayable; `(ts, event_key)` is deterministic (epoch(6 hex) + seq(10 hex) + `sha256(tenant|binding|epoch|seq)`[:16]; ordered so rows sharing a `ts` keep write order, R2-20)
so a replay is an upsert on the TDengine composite key; no new broker topology, no ordering problem between
model state and the change stream. Signal-bound subtables stay on the ingestion path (WS-P), using the same
schema-aware row builder (`recording_policy.ManagedSubtableWrite`).

Limits (stated in the UI and the fix log): the source is the sampled model body, so several changes between two
samples collapse into one, and two completion events between two samples cannot be told apart (guide D4/G-07).

#### Module map (backend, `apps/center/src/factorix`)

| Module | Responsibility | Depends on |
|---|---|---|
| `modules/storage_objects.py` | Pure: object specs, validation rules, DDL generation, system-object rules | — |
| `modules/storage_revisions.py` | Drafts, plan (exact DDL), binding resolution, create saga (validate → DDL → read-back → registry, compensation), additive ALTER | storage_objects, storage_bindings, TDengine client |
| `modules/storage_bindings.py` | Source discovery views; model field leaves; body field extraction; model → machine resolution; type compatibility | domain.body |
| `modules/storage_model_recorder.py` | Model-field change detection (pure `plan_records`), capture (outbox), dispatcher (writer), writer health | storage_bindings |
| `modules/recording_policy.py` | Signal-bound recording policy evaluation (ingestion side) | — |
| `modules/storage_topology.py` | Read models of the physical TDengine catalog (databases, stables, subtables, tags, topology, summary) | TDengine client |
| `modules/historian_sources.py` | Pure-ish: series tokens, TDengine series reader (count / raw / INTERVAL buckets), gap stats, offsets | storage_bindings |
| `modules/historian_service.py` | Historian query (multi-series, downsampling, compare), events, exports | historian_sources, historian_views |
| `modules/historian_views.py` | Saved views (visibility, optimistic concurrency) | historian_sources |
| `modules/historian_catalog.py` | Picker read model grouped by machine | storage_bindings |
| `modules/telemetry_reset.py` | Revert To Zero saga (rows only; schema/registry kept) | TDengine client |
| `modules/postgres_explorer.py` | Read-only PG explorer | — |
| `transport/storage_api.py` | HTTP routes only: auth/tenant checks, error mapping; no business rules beyond request shaping | modules above |

Rules kept across modules: identifiers are validated before reaching SQL; every tenant-facing database name is
checked against the tenant (canonical `fx_t_<hex>` or registered); storage errors are `StorageObjectError` with a
code and HTTP status (mapped once in `transport/app.py`); nothing is swallowed — background failures are counted
and exposed by `GET /api/v1/storage/recording/status`.

#### Consequences

* Migration `0010_storage_model_recording` adds `storage_field_state`, `storage_record_outbox`,
  `storage_objects.recording_json`, `storage_operations.object_key`, `ATOMIC_EVENT` row assembly.
* Pausing a subtable (`storage_objects.status = PAUSED`) stops capture at the next binding reload (≤ 10 s).
* Revert To Zero clears `storage_field_state` and `storage_record_outbox` together with the TDengine rows.


---

### ADR-017: Bounded contexts and ownership map

- **Status:** Accepted (v6, 2026-11-18) — map of record for Phase B/C of R2-E. Describes ownership **as it is**
  (writers verified by grep of `INSERT|UPDATE|DELETE` and `pg_notify`) and the single owner each concept moves to.
- **Numbering note:** R2-E called this "ADR-016"; ADR-016 was taken the same day by WS-H (model-field recording), so
  ownership is ADR-017 and contract versioning is ADR-018.
- **Related:** ADR-008 (PG control plane), ADR-016 (model-field recording), ADR-018 (contract versioning),
  Phần III (discrepancy ids `CT-nn`).

#### Context

Center and Acquisition talk through shared PostgreSQL tables, free-form NOTIFY payloads and an unversioned
heartbeat blob; several concepts have many writers (six writers of `connections.health`, six "active epoch"
readers, two recording engines, two storage registries, two binding tables read by one ingestion catalog). Refactors
in Phase B/C need one agreed owner per concept, otherwise every move re-opens the same debate.

#### Decision

1. Every table, queue, NOTIFY channel and in-memory state below has exactly **one owning context**. Other contexts
   read it, or change it **only through the owner's interface** (function / service / contract), never by their own SQL.
2. Until Phase C lands, the "current extra writers" column is tolerated but frozen: no new writer may be added.
3. Runtime resource names (tables, columns, queues, exchanges, channels) do not change when ownership moves (ADR-018).

##### Contexts

| Context | Process | Owns | Public interface (today → target) |
|---|---|---|---|
| Identity | API | `tenants, sites, admin_accounts, sessions, password_reset_codes, login_throttle` | `modules/identity.py`, dependency `admin()` |
| Factory Model | API | `resource_types, resources, relation_types, resource_relations, type_adjacency, hierarchy_*` | `modules/resources.py` |
| Collector Config | API | `connections` (configuration columns), `acquisition_jobs, source_fields, signal_definitions, signal_bindings, mapping_definitions, formula_*, secret_store` | `modules/collect.py` → `CollectorConfigService`; read contract `config-revision` (Phần III) |
| Acquisition | acquisition | SQLite spool, LKG snapshot file, `JobHealth`, leader advisory lock | emits `obs-batch.v2`, connection report, heartbeat, commissioning results |
| Telemetry Pipeline (Ingestion) | ingestion | `latest_signal_state`, `observation_quarantine`, TDengine `op_*`, dedup LRU, signal recording state | consumes `obs-batch` v1/v2, emits NOTIFY `factorix_stream_events` |
| Health | API (evaluator) + acquisition (evidence) | `connections.health / last_error / last_success_at`, `collector_runtime_status` | `domain/health.py` → `HealthService` (Phase C2) |
| Live State | API | API live cache, `PipelineEvidence`, `Hub` | `TDengineLiveStateProvider`, `refresh_live_message`, WS `/stream` → `FreshnessService` (Phase C1) |
| History | API (read only) | — (reads TDengine op / managed / snapshots) | `history_repository`, `historian_service` → `HistoryQueryService` (Phase C3) |
| Storage | API | `storage_objects, storage_object_drafts, storage_bindings, storage_operations`; logical `storage_designs*` | `storage_revisions` saga, `storage_bindings`, `storage_topology` |
| Recording | ingestion (signal), API model worker (model field) | signal policy state (RAM), `storage_field_state`, `storage_record_outbox` | `recording_policy`, `storage_model_recorder` (ADR-016) → shared pure `decide()` (Phase C4) |
| Data Models | API | `output_groups*, model_templates, model_refs, model_state, model_snapshots` | `data_models`, `models_engine` |
| Dashboards (read side, ADR-019) | API | `dashboards, dashboard_revisions, dashboard_templates` | `application/dashboards/service.py`, `/api/v1/dashboards/*` (reads signals, models, resources, storage bindings; writes nothing else) |
| Telemetry Lifecycle (Reset) | API | `telemetry_generations` | `telemetry_reset` saga; other stores purged through ports (Phase C10) |
| Legacy Edge (retired, P0.03) | — (no writer) | — (`edge_nodes`, `edge_enrollment_tokens`, `configuration_drafts`, `configuration_releases`, `deployment_events` were dropped by `0016_installation_profile`) | `/api/v1/edge-sync/*` answers `410 EDGE_SYNC_DISABLED` in every mode; `/api/v1/edges` is the current collector-status API |

##### Ownership map of shared resources

| Resource | Owner | Current extra writers (frozen, to be routed through the owner) |
|---|---|---|
| `connections` config columns | Collector Config | `transport/app.py` (`POST /api/v1/jobs` touches `acquisition_jobs`) |
| `connections.health*` | Health | — (single writer since R2-E C2: `application/health/health_service.py`; acquisition `pg_control.flush_connection_reports` → `apply_collector_reports`, Center sweep `sweep_no_data`, operator `set_operator_state`; `test_health_single_writer.py`) |
| `collector_runtime_status` | Health (one row per process; each role writes only its own row) | — |
| `latest_signal_state` | Ingestion | `telemetry` (edge path), `telemetry_reset` (purge) |
| `commissioning_jobs` | Collector Config (commissioning) | acquisition (claim/finish), `app.py` reaper, `telemetry_reset` |
| `audit_events` | `modules/common.audit` | ingestion, acquisition, `app.py` (own INSERTs with the same columns) |
| `edge_nodes` (dropped) | — | table removed by `0016_installation_profile`; only `telemetry_reset` looks at it (`to_regclass` guard), nothing reads or writes rows |
| `storage_objects`, `storage_bindings` | Storage | `transport/storage_api.py` (direct SQL) |
| `storage_operations` | Storage (operations log) | `storage_designs`, `storage_revisions`, `telemetry_migrator`, `telemetry_reset`, `storage_api` |
| `storage_physical_registry` | Storage (to be merged into `storage_objects`, Phase C5) | `storage_compiler`, `storage_designs`, `storage_revisions` |
| `model_state`, `model_snapshots` | Data Models | `telemetry_reset` |
| `storage_field_state`, `storage_record_outbox` | Recording (model field) | `telemetry_reset` |
| `telemetry_generations` | Reset | — (6 readers: to be one `epoch_repo`) |
| RabbitMQ exchange / queues / DLQ | Telemetry Pipeline (provisioning) | acquisition publisher also declares the topology (CT-08) |
| NOTIFY channels | the producer listed in `notify` (Phần III) | — |
| TDengine `fx_t_<tenant>` DB, `op_*` STABLEs | Ingestion (writes) / Storage (DDL) | Reset (`DELETE FROM` every STABLE) |
| User STABLEs / subtables | Storage (DDL) | rows: Ingestion (signal bindings), Recording dispatcher (model fields) |

##### Concept owners (single source of truth)

| Concept | Owner | Everybody else |
|---|---|---|
| Freshness / effective status | `domain/signal_state.py` rule, evaluated in the API with evidence | call the API evaluator; never re-implement thresholds (CT-10) |
| Quality vocabulary | `domain/signal_state.SourceQuality/Freshness/EffectiveStatus/ReasonCode` | `domain/quality.Freshness` and `freshness_status` are archival (CT-11) |
| Connection health transitions | `domain/health.apply_connection_report` + sweep predicates | no other module computes health |
| Telemetry wire format | `domain/canonical.py` | publisher/consumer import it; no second encoder of the item format |
| Config revision | acquisition `config_provider` today → PG sequence (Phase C) | readers never derive their own |
| Heartbeat schema | each role for its own row | readers parse through one function (Phase C/D4) |

#### Correction (2026-12-10, doc audit)

- Rows corrected in place in the map above: **Legacy Edge** (no writer; its five tables were dropped by
  `0016_installation_profile`), **`connections.health*`** (one writer, `application/health/health_service.py`),
  **`commissioning_jobs`** (`edge_sync` removed) and **`edge_nodes`** (dropped).
- `apps/edge` and `modules/edge_sync.py` are gone; the `/api/v1/edge-sync/*` router survives only to answer 410.
  `configuration_drafts`, `configuration_releases` and `deployment_events` no longer exist.

#### Consequences

- Phase B moves code without changing these owners; Phase C removes the "extra writers" column row by row, each with a
  test that greps for the forbidden SQL (e.g. `UPDATE connections SET health` only in the Health module).
- A change that adds a writer to a resource owned by another context needs an ADR amendment.
- The characterization tests under `apps/center/tests/contracts/` are the safety net for every move.


---

### ADR-018: Contract versioning for everything that crosses a process boundary

- **Status:** Accepted (v6, 2026-11-18). (R2-E called this "ADR-017"; see the numbering note in ADR-017.)
- **Scope:** AMQP telemetry messages, PostgreSQL NOTIFY payloads, heartbeat rows (`queues_json`), the connection report,
  the acquisition config snapshot, WebSocket `/stream` frames, REST responses used by the web client.
- **Related:** Phần III (what each contract is today), ADR-017 (who owns it), ADR-005 / ADR-011 (idempotency).

#### Context

Acquisition, ingestion and the API are separate processes that are restarted independently, and two of the
contracts outlive a process: RabbitMQ queues and the acquisition SQLite spool can hold messages written by the
previous build for hours. Today only the telemetry wire format is versioned (`schema_version=1`,
`envelope_version=2`); NOTIFY payloads are distinguished by sniffing a substring, and `queues_json` has no version.

#### Decision

1. **Version markers.** Every cross-process payload carries an explicit version:
   - AMQP observation: `schema_version` (today 1); AMQP envelope: `envelope_version` + header `x-envelope` (today `obs-batch.v2`).
   - NOTIFY: `"v": N` and `"kind"` in every new payload. Existing v1 payloads without `v` are "version 1" by definition.
   - Heartbeat: `queues_json.schema_version` when the first breaking change is made (absent = 1).
   - Config snapshot: `schema_version` string (today `fx.acquisition.config.v1`).
   - WebSocket frames: `type`; REST: the URL prefix `/api/v1`.
2. **What needs a new version.** Adding an optional key never does. Removing a key, renaming it, changing its type,
   unit or meaning, or making an optional key mandatory does.
3. **N / N-1 rule.** A consumer must accept version N and N-1 for at least one release before a producer emits N
   by default. The producer switch is an environment kill switch so a rollback needs no rebuild
   (precedents: `FACTORIX_PUBLISH_ENVELOPE=single|batch`, `FACTORIX_NOTIFY_FORMAT=v1|v2`).
4. **Durable backlog.** For AMQP the N-1 window is "until the queues and every spool are drained of N-1", not one
   release; the consumer keeps decoding v1 single messages until then.
5. **Frozen runtime resources.** Queue, exchange, binding, channel, table and column names, and quorum-queue
   arguments are never changed in place (a changed argument fails every declare with `PRECONDITION_FAILED`). A change
   means a new resource plus a migration step, documented in its own ADR.
6. **Readers are tolerant.** Unknown keys and unknown `kind` / `type` values are ignored; malformed payloads are
   dropped with a log line, never crash a listener.
7. **Characterization first.** Each contract has golden or shape tests under `apps/center/tests/contracts/`. A change
   to a golden file or a route snapshot must be deliberate (see each test's docstring) and is reviewed as a contract
   change. Known gaps are `xfail(strict=True)` with a `CT-nn` reason; fixing the gap flips the test and forces the
   doc update in the same change.

#### Consequences

- `FACTORIX_NOTIFY_FORMAT=v2` can become the default only after CT-03 is fixed (the API live cache must be refreshed
  on the v2 path) and the bridge parses by `v`/`kind` instead of a substring (CT-04).
- The first change of a `queues_json` key that any reader uses must introduce `schema_version`.
- A future `CanonicalObservation` v2 needs ingestion support for v1 **and** v2 deployed before any acquisition emits v2.


---

### ADR-019: Dashboard Studio — a read-side context that stores metadata only

- **Status:** Accepted (v6, 2026-11-25).
- **Scope:** Center API `application/dashboards/`, routes `/api/v1/dashboards/*`, tables `dashboards`,
  `dashboard_revisions`, `dashboard_templates` (migration `0013_dashboard_studio`), the web Studio/runtime.
- **Related:** `dashboard` (Phần III) (the API and document schema v1), ADR-017 (ownership), ADR-018 (contract
  versioning), ADR-016 (model-field recording), ADR-004 (live state and freshness).

#### Context

Users need to compose their own monitoring screens: many dashboards, free layout, many widget types, themes,
templates, versions. The platform already owns every piece of data such a screen can show — Data Collector
signals (live state + operational history in TDengine) and Data Model fields (live bodies + recordings or
recent snapshots) — and already has one read path for each: the `/stream` WebSocket for live values and the
Historian (`historian_service.query_historian`, `POST /api/v1/historian/query`) for history, with its limits
(20 series, 5000 points, 366 days), fidelity and coverage notes.

The pre-Studio implementation was a single module with a free-form `{"widgets": [...]}` draft, a fixed type
list, signal-only bindings checked one SQL query per binding, and no revision content beyond the widget list.

#### Decision

1. **Read-side bounded context.** Dashboards are read-only views. The context owns `dashboards`,
   `dashboard_revisions` and `dashboard_templates` and nothing else; it reads signals, models, resources and
   storage bindings through queries of their tables (read-only) and the existing read models
   (`historian_catalog.sources_by_machine`, `storage_bindings` helpers). It never writes to another context's
   tables, never adds a consumer, queue, recorder or TDengine object, and has no command or write path to devices.
2. **Sources are only signals and model fields.** A binding source is `signal` (id), `model_field` (model id +
   exact leaf path) or `signal_key` (the ACTIVE signal with exactly that key on the resource selected by a
   dashboard variable). There is no URL, SQL, table, TDengine or script source kind, and no way to add one
   through the document (unknown keys and kinds are rejected).
3. **Metadata + resolution, no query facade.** The backend stores and validates documents and resolves source
   references to the server-issued Historian tokens (`POST /resolve`, batched, ≤ 400 refs, exact, tenant-scoped).
   The browser then calls the Historian and subscribes to `/stream` itself. A dashboard query facade was
   rejected: it would duplicate the Historian's planning, limits and fidelity rules (a second history API that
   drifts), add a hop and a second place to secure, and buy nothing — the Historian already takes tokens,
   enforces the caps and reports fidelity, and the live stream already fans out per signal/model.
4. **Capabilities are computed by the backend** from the same switches the Historian uses (history provider
   configured, `pg_fallback_enabled()`, managed recordings, ACTIVE model-field storage bindings) and returned
   with every source (`latest`, `live`, `historical`, `history_modes`, `fidelity`, `notes`). The browser never
   guesses whether history exists.
5. **Registry-driven validation.** `registry.py` declares every widget type (sizes, binding counts, roles,
   accepted value kinds, history need) and every option (type, default, range, choices, length, nullability,
   visibility). The API validates options with it — unknown keys rejected, missing keys filled from defaults —
   and the Studio renders its inspector from `GET /widget-types`, so the two cannot drift. A unit test parses
   the widget table of the contract and compares it with the registry.
6. **Two validation levels.** Structural validation (shape, bounds, ids, layout, limits, option specs) guards
   every write: a draft with structural errors is rejected (422 `VALIDATION`). Publish additionally requires
   completeness (minimum bindings, required roles, link targets) and that every binding resolves and *fits*
   its widget (value kind, history availability, recorded mode) — 422 `PUBLISH_BLOCKED`. Drafts may be
   incomplete; published revisions may not.
7. **Versioning.** The draft is stored normalized (schema v1). Every mutation is optimistic on `version`
   (checked, then a `WHERE version = :expected` UPDATE). Publish appends an immutable revision with the full
   document (`document_json`) and still writes `breakpoints_json` / `widget_configs_json` for older readers;
   restore copies a revision into the draft; nothing ever updates or deletes a revision. Create, update,
   publish, restore, archive/unarchive, permanent delete (archived dashboards only), duplicate, import and template changes are audited.
8. **Forward-only, data-safe migration.** `0013_dashboard_studio` only adds nullable/defaulted columns and a new
   table. Legacy drafts are upgraded on read (deterministically, so widget ids are stable); revisions without
   `document_json` are rebuilt from `widget_configs_json` on read.
9. **Templates use data roles.** Built-in templates (machine overview, process trends, line status board,
   energy monitoring) contain no identifiers, keys or customer data; the user maps every role to a source when
   creating a dashboard. Nothing is matched by name. Tenant templates are saved from a dashboard (each distinct
   source becomes a role).

##### Deliberate simplifications versus the product plan

- **Transformations** are limited to the binding display transform (`scale`, `offset`), the reductions of
  `value_mode` (min/max/avg/sum/count/first/delta over bounded Historian points), value/range mappings and
  thresholds. No expression language, joins or user formulas (Data Models are the place for derived values).
- **Variables** are resource selectors only, used by `signal_key` bindings. Model fields have no shared key
  across machines (each machine has its own model), so a variable cannot re-target a model field; such
  dashboards bind fields explicitly or use one dashboard per model.
- **No process diagram / SVG canvas, no custom JavaScript, no iframe** in this release. Images are embedded
  raster data URLs (no SVG, no remote URL); Markdown links are restricted to http(s) and internal paths.
- **Themes** are three presets plus a few per-dashboard token overrides (accent, canvas, surface, text, radius,
  gap, font scale); there is no theme table and no arbitrary CSS.
- **No widget templates and no dashboard folders**; the 40-widget cap and the Historian caps are unchanged.

##### Correction (2026-12-10, doc audit): document schema v2 and the canvas

- The decision above is the v1 contract. The code now accepts **`schema_version` 1 and 2**
  (`application/dashboards/registry.py::SUPPORTED_SCHEMA_VERSIONS`). v2 adds a top-level `objects` array, a
  `settings.layout_mode: "grid" | "canvas"` plus `settings.canvas`, up to `MAX_CANVAS_OBJECTS = 200` canvas objects, a
  `MAX_V2_DOCUMENT_BYTES = 2_000_000` document limit, and per-widget / per-object `property_bindings`
  (`application/dashboards/documents.py`, `properties.py`). The built-in symbol library is served by
  `GET /api/v1/dashboards/symbol-types` (`application/dashboards/symbols.py`).
- "No process diagram / SVG canvas" and "the draft is stored normalized (schema v1)" therefore describe the v1 release
  only; `Phần III` (Contract: Dashboard Studio) carries the current contract, including the v2 subsection.
- The v2 canvas now also carries **16 bbox connection anchors** (`bbox_00`…`bbox_15`) drawn in edit mode, a
  dashboard-scoped **`custom_symbols`** PNG library (24 × ≤512 px, SVG rasterized client-side), up to **3 inline
  readouts** per symbol (`display_binding_ids`, explicit `[]` means none) and the **`live_data`** click action. An older
  strict backend cannot read a document that uses these fields; no simple single-runtime rollback once such a document
  exists.
- Tenant templates can be fetched/renamed/re-categorised/refreshed with `GET` / `PATCH
  /dashboards/templates/{id}`, and `DELETE /dashboards/{id}?force=true` deletes a dashboard in any state (without
  `force` the archive-first rule and `409 NOT_ARCHIVED` still apply).

#### Consequences

- The Dashboard context depends on the Historian and live-stream contracts but does not extend them; a change
  of Historian tokens or limits is a contract change for dashboards too (`limits` are served from the
  Historian constants).
- Adding a widget type or option is a registry change plus a contract-table row; the registry test fails if
  the two disagree. Removing or retyping an option is a breaking change of document schema v1 (ADR-018):
  it needs `schema_version` 2 and an upgrade step like `upgrade_document()`.
- Publishing can be blocked by changes elsewhere (a signal archived, a model field removed); that is intended:
  `validate` shows exactly which binding broke, and published revisions keep rendering with per-binding
  errors in the runtime rather than silently showing other data.
- Ownership map (ADR-017): context *Dashboards*, process API, owns `dashboards, dashboard_revisions,
  dashboard_templates`; public interface `application/dashboards/service.py` and `/api/v1/dashboards/*`.


---

## Phần III — Hợp đồng giữa các tiến trình


---

### FactoriX inter-process contracts

Status: **descriptive (as-is; re-verified against `5bb8200` on 2026-12-10, first verified after the `edge` merge on 2026-12-03)**; owners updated by
ARCH-C and Release 1.0 hardening: see "Single owners" below.
These documents describe what the code does today, not what it should do. Where the code disagrees with
an earlier agreement (`v6_contracts.md` Q1–Q7, H1–H7, P1–P4) or with an ADR, the gap is listed under
"Known discrepancies" with an id `CT-nn`. Characterization tests reference the same ids in their
`xfail` reasons, so fixing a discrepancy flips a strict `xfail` and forces the fixer to update both the
test and the doc in the same change.

Process topology (one appliance container: four Python processes in `EDGE` — two uvicorn listeners + `factorix_acquisition` + `factorix.ingestion` — and two in `CENTER`):

```
acquisition  ──AMQP obs-batch v2──►  RabbitMQ  ──►  ingestion  ──PG tx: latest_signal_state + NOTIFY──►  API (uvicorn)
     │  ▲                                                │                                                  │
     │  └── PG snapshot + NOTIFY wake-ups ◄── API writes config (connections/jobs/fields/bindings) ◄────────┘
     └──► PG: connections.health*, collector_runtime_status, commissioning_jobs, audit_events, edge_nodes (compat)
```

There is **no HTTP between the three processes** in acquisition mode (see `internal-http` (Phần III)). Every
cross-process interaction goes through RabbitMQ or PostgreSQL (tables + LISTEN/NOTIFY).

| Contract | Document | Producer → consumer | Version marker | Characterization tests |
|---|---|---|---|---|
| Telemetry wire format | **obs-batch.md** | acquisition → ingestion | `schema_version=1` per observation, `envelope_version=2` per message | `apps/center/tests/contracts/test_obs_batch_golden.py` |
| PG NOTIFY channels | **notify.md** | API / ingestion / acquisition / reset ↔ all | none on v1 payloads; `"v":2` on `latest_ids` | `test_notify_payloads.py` |
| Heartbeat / `queues_json` | **runtime-status.md** | acquisition, ingestion → API | none (free JSON) | `test_runtime_status_contract.py` |
| Connection report | **collector-report.md** | acquisition → PG `connections` | none | `test_runtime_status_contract.py` |
| Config snapshot / revision | **config-revision.md** | API (PG) → acquisition, ingestion | `schema_version="fx.acquisition.config.v1"` | `test_runtime_status_contract.py::test_config_revision_*` |
| Internal HTTP | **internal-http.md** | none between FactoriX processes in acquisition mode; edge daemon → API (edge mode only) | URL path `/api/v1` | `test_route_table.py`, `apps/center/tests/unit/test_safety_guards.py` |
| Freshness / health / quality | **freshness.md** | domain rules → every surface | none | `test_freshness_matrix.py` |
| Browser push `/stream` | **live-stream.md** | API → browser | frame `type` | `test_response_shapes.py` |
| Dashboard Studio REST + document | **dashboard.md** | API ↔ browser | document `schema_version=1`, URL `/api/v1` | `apps/center/tests/unit/test_dashboard_*.py`, `test_route_table.py` |

Versioning rules for all of the above: **ADR-018**.
Who owns which table/queue/channel: **ADR-017**.

#### Known discrepancies (index)

| Id | Contract | Summary | Owner | Test |
|---|---|---|---|---|
| CT-01 | REST | **Fixed (WS-H round 3):** the logical designs journal moved to `GET /api/v1/storage/designs/operations`; `GET /api/v1/storage/operations` is only the physical `{items,total,page,page_size}` list | WS-H | `test_route_table.py::test_no_duplicate_method_path`, `test_response_shapes.py::test_storage_operations_list_matches_the_physical_ui` (pass) |
| CT-02 | NOTIFY v1 → live cache | **Fixed (ARCH-C, C6):** a v1 event without `quality` is seeded `UNCERTAIN`, never GOOD, and never recorded as last good | ARCH-C | `test_notify_payloads.py::test_seed_live_cache_missing_quality_is_not_good` (pass) |
| CT-03 | NOTIFY v2 | **Fixed (ARCH-C, C6):** the `latest_ids` path seeds the API live cache from the rows it reads (`notify_bridge._seed_live_cache_from_rows`); v2 is now the **default** (`FACTORIX_NOTIFY_FORMAT=v1` = kill switch) | ARCH-C | `test_v2_latest_ids_seeds_live_cache`, `test_v2_bridge_feeds_every_v1_consumer`, `test_v2_is_the_default_notify_format` (pass) |
| CT-04 | NOTIFY v2 | **Fixed (ARCH-C, C6):** payloads are decoded by `v`/`kind` with `factorix_core.contracts.notify.parse_stream_events`; no substring sniffing | ARCH-C | `test_v2_payload_is_routed_by_the_bridge_and_not_by_the_v1_parser` (pass) |
| CT-05 | NOTIFY health | **Fixed (ARCH-C):** health events are emitted on `factorix_health_changed` only (`application/health/health_service.py`; `application/ingestion/notify.py` keeps the channel constant) | ARCH-C | documented |
| CT-06 | NOTIFY epoch | **Fixed (ARCH-C):** ingestion fences its live provider at the payload's `active_epoch` (`new_epoch` read too); `cached + 1` only when the payload has none | ARCH-C | `test_ingestion_accepts_every_config_and_epoch_payload` (pass) |
| CT-07 | Config revision | **Fixed (ARCH-C):** the first load after an acquisition restart continues from the LKG revision + structure hash and never goes below the revision of the last acquisition heartbeat (`revision_floor`); `POST /api/v1/jobs` bumps `acquisition_jobs.config_revision`. A PG sequence `config_revision_seq` stays a Phase-D option | ARCH-C | `test_config_revision_monotonic_across_restart`, `test_post_jobs_bumps_the_job_config_revision` (pass) |
| CT-08 | AMQP topology | **Fixed (ARCH-C, C9):** one owner — the ingestion consumer declares the topology; acquisition builds `BrokerConfig.from_settings(BrokerSettings(), declare_topology=False)` (same `FACTORIX_RABBITMQ_*` names/defaults) and only checks the ingress exchange passively | ARCH-C | `test_acquisition_and_ingestion_declare_identical_queue_arguments`, `test_passive_publisher_never_declares_queues` (pass) |
| CT-09 | Settings | **Fixed (ARCH-C, C9 & Release 1.0 C-05):** all broker & publisher settings (`FACTORIX_RABBITMQ_*`, `FACTORIX_PUBLISH_*`) are declared in `BrokerSettings` (inherited by `Settings`); `broker.py` has zero direct `os.environ` reads | ARCH-C | `test_broker_settings_are_declared`, `test_broker_unit.py` (pass) |
| CT-10 | Freshness | **Fixed (ARCH-C, C1):** every evaluator goes through `application.live.freshness_service.FreshnessService` (job-interval fallback, API pipeline evidence, DELAYED); the browser uses the server `stale_after_ms` | ARCH-C | `test_freshness_matrix.py` (all cells pass, `KNOWN_MISMATCHES` empty) |
| CT-11 | Freshness | **Fixed (ARCH-C, C1):** one `Freshness` enum and one quality enum (`domain.quality`; `signal_state.SourceQuality is Quality`); `quality.freshness_status` is a wrapper of the canonical rule | ARCH-C | `test_one_freshness_and_one_quality_enum` (pass) |
| CT-12 | Freshness | **Fixed (ARCH-C, C1):** a STALE value of a connection whose health is DEGRADED/OFFLINE has `reason_code=CONNECTION_OFFLINE` (status stays STALE; data that arrives is never degraded) | ARCH-C | `test_stale_value_of_a_degraded_connection_is_connection_offline` (pass) |
| CT-13 | HTTP | `/api/v1/edge-sync/*` (incl. `GET /edge-sync/secrets/{id}` which returns a decrypted secret) was mounted in acquisition mode | **fixed in A4(b), then retired (P0.03)**: every route answers `410 EDGE_SYNC_DISABLED` in every mode (`transport/http/routers/edge_legacy.py`); `modules/edge_sync.py` is gone; `/api/v1/admin/revert-to-zero` is `410 ENDPOINT_GONE` | `test_safety_guards.py` |
| CT-14 | Runtime mode | image default `FACTORIX_COLLECTOR_MODE=edge` | **fixed**: Dockerfile (A4(a)), `infrastructure/docker/entrypoint.sh` (`MODE=${FACTORIX_COLLECTOR_MODE:-acquisition}`) and `Settings.collector_mode = "acquisition"` (B-10); `FACTORIX_COLLECTOR_MODE=edge` stays an explicit override | `test_safety_guards.py` (`test_image_and_compose_default_to_acquisition_mode`, `test_entrypoint_and_settings_default_to_acquisition_mode`) |
| CT-15 | Test stack | `docker-compose.test.yml` ran `rabbitmq:4.0` and `tdengine/tdengine:3.3.6.13`; production runs `rabbitmq:4.4` and `tdengine/tsdb:3.4.3.9` | **fixed** (B-10 & Release 1.0): both `docker-compose.test.yml` and `.github/workflows/ci.yml` (`storage-integration`) use the production images (`postgres:17-alpine`, `rabbitmq:4.4-management-alpine`, `tdengine/tsdb:3.4.3.9`) | `test_safety_guards.py::test_test_stack_uses_production_images` |
| CT-16 | Settings | personal mailbox as SMTP default | **fixed in A5** (`settings.py`) | — |
| CT-17 | NOTIFY / ADR | ADR-006 lists a `factorix_reset_fence` channel that no code emits or listens to | **fixed in A3** (ADR-006) | `test_notify_payloads.py::test_channel_registry_matches_code` |
| CT-18 | `queues_json` | acquisition put MQTT per-connection counters under connection-UUID keys at the top level, next to `publisher` / `runtime`; no `schema_version` | **fixed** (B-11): both roles write `schema_version: 1`; acquisition writes the counters under `connectors{}`; `factorix_core.contracts.runtime_status.connector_counters()` reads v1 and the unversioned shape (ADR-018) | `test_runtime_status_contract.py` |
| CT-19 | `queues_json` | **Partly fixed (ARCH-C):** ingestion heartbeat reports `software_version` (`FACTORIX_INGESTION_VERSION`, default `ingestion-v1`); `config_revision=1` stays (ingestion has no revision of its own — readers must not use it) | ARCH-C | documented |
| CT-20 | HTTP | `platform/broker.py::probe_broker_health` (RabbitMQ management HTTP probe, DLQ depth) had no caller; `/health/ready` and the UI never saw queue depth / DLQ count (plan §4.1(8)) | **fixed** (B-11): the API health loop probes every 30 s (`application/health/broker_depth.py`, own task, 12 s bound); `/health/ready?verbose=1` (also in the 503 body) and `/api/v1/edges` items carry `broker{live_q_depth, ingest_q_depth, dlq_depth, oldest_age_s, …}` (additive; the plain `/health/ready` answer is unchanged) | `test_broker_depth.py`, `test_response_shapes.py` |
| CT-21 | AMQP consumer | Replay pacing was blind to Center backlog: the acquisition replay controller reads queue depth with AMQP passive declares, which count only **ready** messages, while Center prefetched 128 replay / 256 live envelopes per consumer (unacked, invisible). After a restart replay ran at its 2000 obs/s ceiling for ~10 min and live freshness fell to 5–17 s (2026-11-25). | **fixed**: default prefetch 8 (replay lane) / 32 (live lane) (`platform/broker.py`, `platform/settings.py`, `.env.example`), so Center backlog stays ready and `ReplayLimits.legacy_queue_max` / `live_queue_max` throttle replay | `test_two_lane_broker_config_and_routing_keys` |
| CT-22 | REST text | **Fixed (ARCH-C):** commissioning reaper messages say "collector" (also `web/src/lib/commissioning.ts` user texts) | ARCH-C | documented |

#### Single owners (R2-E Phase C, ARCH-C)

| Concept | Owner (one place) | Everyone else |
|---|---|---|
| Freshness / effective status / stale threshold | `application/live/freshness_service.py::FreshnessService` (+ `PipelineEvidence`) over the rule in `domain/signal_state.py` | REST latest, push dispatch + sweep, Data Models, models engine (cache + PG fallback), Historian catalog / latest / gap & quality segments, ingestion payload, `/api/v1/signals` `stale_after_ms` call it; the browser renders the server verdict (`lib/format.ts::serverStaleAfterMs`, `displayFreshness`) |
| Quality / freshness vocabulary | `domain/quality.py` (`Quality`, `Freshness`) | `signal_state.SourceQuality` / `Freshness` are the same objects |
| `connections.health / last_error / last_success_at` | `application/health/health_service.py` | acquisition report, Edge report, sample evidence, Center sweep, pause/resume/archive submit evidence (`test_health_single_writer.py`) |
| History reads | `application/history/query_service.py::HistoryQueryService` | `/observations/history` (+ `order=newest`), `/observations/aggregate`, CSV export, models `value_at`; Historian and storage totals ask it whether the PG `observations` fallback (`FACTORIX_PG_TELEMETRY_FALLBACK`, unset = Edge mode only) may be read |
| NOTIFY channels + payloads | `apps/shared/src/factorix_core/contracts/notify.py` (`Channel`, `ConfigChanged`, `EpochChanged`, `HealthChanged`, `StreamEventsV1`, `LatestIdsV2`, `parse_*`) | bridge and ingestion decode with it; literals that remain must be registry values (`test_every_channel_literal_is_in_the_registry`) |
| RabbitMQ topology | ingestion consumer (`declare_telemetry_topology`) | acquisition publisher passive (`BrokerConfig.declare_topology=False`); settings in `platform/settings.py::BrokerSettings` |


---

### Catalog Replication & Factory Mount Contract (Phase 3)

#### Schema (`0018_replica_catalog`)
- `replica_identity_map`: immutable mapping `(tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id) -> center_id`. Survives renames, moves, detach/re-attach, and re-pairing.
- `replica_catalog_staging` & `replica_catalog_state`: bounded chunk staging with SHA-256 verification and atomic single-transaction activation (`SET LOCAL synchronous_commit = on`).
- Normalized read-only projection tables: `replica_types`, `replica_resources`, `replica_relations`, `replica_connections`, `replica_signals`, `replica_models`, `replica_dashboards`, `replica_storage_inventory`.

#### Privacy & Allowlists
- Export (`catalog_export.py`) selects explicit safe columns only — zero `config_json` secrets, `secret_ref`s, private model constants, or unpublished dashboard drafts.
- Edge `export_scope_json` (`denied_resource_ids`, `denied_signal_ids`, `denied_field_paths`, or `SELECTED` mode) is enforced **before** network serialization; cross-scope relations are omitted with a count rather than leaked.
- All Center mutations targeting a mapped mirrored UUID (`patch/archive/restore/move/relation`) fail closed with `403 MIRROR_READ_ONLY`.


---

### Contract: acquisition → Center connection report (Q5)

| | |
|---|---|
| Producer | acquisition `AcquisitionRuntime.connection_report(reset=True)` every heartbeat (5 s), leader only |
| Applied by | acquisition `PgControlPlane.flush_connection_reports` → `factorix.application.health.health_service.apply_collector_reports` (single writer, R2-E C2) → `UPDATE connections SET health,last_error,last_success_at` (+ audit + `factorix_health_changed`) |
| Transport | in-process call on the acquisition's own asyncpg pool (acquisition imports Center's `application/health/health_service`, which applies the `domain/health` rules); there is no typed wire object |
| Tests | `apps/center/tests/contracts/test_runtime_status_contract.py` (`test_acquisition_report_states_*`, `test_report_state_to_connection_health`) |

#### 1. Report (per connection id)

```
{state, last_ok_at, last_error_code, last_error, read_ms, samples, window_s,
 reads_ok, reads_failed, jobs_total, jobs_failing, failing_since?}
```

* `state ∈ {UP, DOWN, AUTH_FAILED, RATE_LIMITED, SILENT, IDLE}` — the worst job verdict of the connection
  (severity AUTH_FAILED > DOWN > SILENT > RATE_LIMITED > UP). `IDLE` = acquisition runs no job for it.
* Hysteresis is applied in acquisition (DOWN only after no successful read for `max(3 × interval, 10 s)`
  and ≥ 2 consecutive failures). `window_s` = that evidence window.
* `last_ok_at` = newest successful read (or newest MQTT message) — ISO-8601 UTC.
* With several jobs, `last_error` becomes `"<n> of <m> jobs failing: …"`.

#### 2. Mapping to `connections` (`apply_connection_report`)

| state | `health` | `last_error` |
|---|---|---|
| UP | HEALTHY | cleared |
| RATE_LIMITED | HEALTHY | rate-limit text (warning) |
| DOWN / AUTH_FAILED | DEGRADED | real error text (`"<code>: <text>"`) |
| DOWN / SILENT **with `last_ok_at` inside `window_s`** | HEALTHY | error kept as a warning |
| SILENT | DEGRADED | "Connected, but the source sends no data." (or the reported text) |
| IDLE | UNKNOWN (effective health becomes IDLE) | cleared |

Invariants: only `ACTIVE` connections change; `last_success_at` only moves forward and never into the
future; a connection marked DEGRADED by the Center "no samples" sweep is not cleared by a mere `UP` unless
`last_success_at` advanced; the call returns no update when nothing changes (no NOTIFY noise).

#### 3. Other writers of `connections.health` (for the ownership map, ADR-017)

Center sweep `health_service.sweep_no_data` (DEGRADED "No samples received for N s." for bound connections
acquisition runs nothing for, predicate re-checked in the UPDATE); `health_service.set_operator_state` (pause /
resume / archive). The former edge-mode writers (`edge_sync.py`, `telemetry._mark_connections_live`, ingestion edge
recovery) were removed with `apps/edge` (P0.03). Target reached: one `HealthService` writer (Phase C2).

**Since R2-E C2 (ARCH-C):** `application/health/health_service.py` is the only module with an
`UPDATE connections … SET health|last_error|last_success_at` (`test_health_single_writer.py`). Evidence entry
points: `apply_collector_reports` (acquisition `pg_control`, asyncpg, same lock/order/audit/NOTIFY as before),
`apply_edge_reports` (`edge_sync`), `note_samples_pg` (ingestion edge mode), `note_samples` (legacy PG ingest),
`sweep_no_data` (Center sweep, same atomic `last_success_at < cutoff` predicate), `set_operator_state`
(pause → PAUSED, resume → UNKNOWN + error cleared, archive → UNKNOWN; the collector updates only status/version),
`activate_edge_drafts`. The windowed rules stay in `domain/health.py`; the health payload is
`health_service.health_payload` for every producer.

#### 4. Commissioning (same channel family)

The API enqueues `commissioning_jobs` as `PENDING`, notifies acquisition and returns the poll URL, `deadline_at` and `timeout_seconds`. The deadline starts at enqueue, covering the wait for a worker, setup, work and the result write. The budget is 30 seconds for ordinary tests. Capture uses `max(30, min(60, requested_seconds) + 20)` seconds.

Acquisition claims unexpired jobs with row locking and `SKIP LOCKED`. A late completion cannot overwrite a terminal verdict. The collector also bounds individual operations, so an error can arrive before the job deadline. At expiry the API reaper reports `EDGE_NOT_STARTED` for a job still pending and `TIMEOUT` for one already running. Legacy rows without a deadline fall back to `started_at + 30 seconds`. See [enqueue](../apps/center/src/factorix/application/collector/commissioning.py), [claim and completion](../apps/acquisition/src/factorix_acquisition/pg_control.py) and [expiry](../apps/center/src/factorix/transport/background/health_loop.py).

**P6 (ARCH-C): missing evidence is not negative evidence.** `health_service.collector_report_state` /
`ReportContinuity`: when the acquisition heartbeat is stale, the acquisition is standby, its
`queues_json.runtime.last_report_at` is older than 20 s (report write failing, e.g. VM freeze) or Center did
not observe for more than 15 s, the Center sweep writes nothing (connections keep their last verdict) and the
no-data window restarts from the moment the evidence is current again. `/api/v1/edges` exposes `report_state`
(`REPORTING | REPORT_LATE | NOT_REPORTING`); REPORT_LATE is shown as "Collector not reporting".


---

### Contract: configuration flow PostgreSQL → acquisition / ingestion

| | |
|---|---|
| Writer | API only (`collect`, `resources`, `data_models`, `storage_*`, `transport/app.py`) |
| Wake-up | NOTIFY `factorix_config_changed` / `factorix_epoch_changed` / `factorix_commissioning` (`notify` (Phần III)) — payload is a hint only |
| Readers | acquisition `config_provider.load_pg_snapshot` (+ LKG file); ingestion `PgIngestionStore.load_tenant_catalog` |
| Version | snapshot `schema_version = "fx.acquisition.config.v1"`; `revision` is **derived**, not stored |
| Tests | `apps/center/tests/contracts/test_runtime_status_contract.py::test_config_revision_*` |

#### Read-only protocol drivers and named Jobs

`apps/shared/src/factorix_core/protocol_catalog.py` owns protocol keys, defaults, transport and capabilities. `GET /api/v1/connector-types` supplies the UI; the Acquisition registry dispatches `ProtocolDriver` implementations. Siemens S7 Classic, Mitsubishi MC/SLMP 3E/4E over TCP or unicast UDP, EtherNet/IP Explicit (Logix or Generic CIP), Omron FINS/TCP or unicast FINS/UDP, TwinCAT ADS/AMS, BACnet/IP IPv4 unicast and SQL Snapshot add no write operation. Modbus TCP, OPC UA, MQTT, HTTP and WebSocket remain available. Check the security and delivery profiles below when upgrading existing jobs.

- **Connections → Jobs → Fields.** A Job owns name, mode, interval, timeout, enabled state and source settings. The API selects or updates a Job by exact id and `version`; a structured Connection edit invalidates Job `config_revision` without silently changing sibling Job settings. Bulk Field creation names `acquisition_job_id` explicitly. Identical Connection configurations can share a driver session; observations, confirms, spool/replay and epoch fencing retain their existing contracts.
- **Commissioning.** Browse and SQL Query Preview are capped, redacted jobs run by Acquisition. The wizard uses structured addresses and Quick-Parse, not ad hoc wire commands. The new protocols require an operator allowlist match before dial, including explicit UDP for BACnet; drivers dial approved address results. No saved draft grants outbound access. BACnet does not discover by broadcast, and CIP does not use implicit I/O.
- **Shared sessions.** For EtherNet/IP and BACnet/IP, `TIMEOUT` with “Timed out waiting for the shared … connection” means the caller never acquired the lock or sent a request. The active owner keeps its session. Check concurrent schedules and job timeouts first. A timeout during I/O can require the owning job to close the transport and reconnect.
- **HTTP reads.** Test GET requests directly. For a configured read-only POST path require explicit operator confirmation tied to the current connection version. The API rejects a missing or stale approval. Review every path with the endpoint owner before authorizing a test. A read-only description cannot establish the behavior of a remote server.
- **Wire profiles.** MC supports Binary and ASCII with configured 3E/4E framing (4E validates the reply serial). Device addressing uses QnA-compatible codes, including on iQ-R targets configured to accept that format; extended iQ-R codes and Mitsubishi 1E/A-series are not implemented. FINS/UDP has no TCP node negotiation; it can derive node numbers from IPv4 or accept site-configured node IDs, and validates the response SID. Both UDP modes require `udp://host:port` and send only to the approved unicast peer. Generic CIP uses only Explicit `Get_Attribute_Single`, with Class/Instance/Attribute and bounded typed offsets; Browse enumerates common Identity attributes, not all device objects. Logix symbolic reads remain a separate profile. PCCC (SLC/PLC-5) and Implicit I/O remain unsupported.
- **SQL Snapshot.** PostgreSQL, MySQL/MariaDB and SQL Server use bound named values, SELECT AST validation, bounded time/rows and verified TLS by default. A query returns zero observations for zero rows or maps one row by exact column aliases; multiple rows are `SQL_MULTIPLE_ROWS`. Use a SELECT-only account: PostgreSQL and MySQL/MariaDB use read-only transactions; SQL Server uses read-only intent and rollback, not a database-enforced read-only transaction. SQL and MQTT commissioning and runtime can resolve `ca_secret_ref` as a tenant-scoped UUID for a PEM CA bundle in the secret store. Free-form aliases are unsupported. Check the configured trust roots and hostname before enabling collection. Use DNS SANs for SQL Server TLS; pytds does not validate IP SANs.
- **OPC UA application trust.** The protected profile is `SignAndEncrypt` with `Basic256Sha256` and an anonymous **user**. Client and server applications use distinct, directly trusted, self-signed DER certificates with RSA 2048–4096 and SHA-256. The client supplies its matching unencrypted PKCS#8 DER key. Check the endpoint host against the server SAN, the application URIs, validity and key usages. The console displays both selected SHA-256 fingerprints before Save. Verify them independently and register the client certificate on the server. The secret envelope stays separate from configuration, which records the fingerprints and earliest expiry. Probe and runtime both enforce the selected identity. Successful upload alone does not establish a session. **Save & test persists the selection before connecting.** A changed host requires a new bundle. A protected connection cannot be downgraded to `None`. A separate isolated test connection using `None` requires explicit consent. See [validation](../apps/shared/src/factorix_core/opcua_profile.py), [session handling](../apps/acquisition/src/factorix_acquisition/connectors/opcua.py) and [rotation and diagnostics](../wiki/opc-ua.md).
- **MQTT event jobs.** The worker path for explicitly configured `ALL_EVENTS` requires a persistent session, stable client ID and QoS 1. The event destinations for one packet are committed together to SQLite before PUBACK. A rejected write delays the acknowledgement. A [bounded receipt](#mqtt-structured-event-receipts) can suppress exact retries of explicitly identified CloudEvents after a restart. Other source redeliveries can produce duplicates. A QoS 0 packet, a lost broker session or a finite retention limit can create gaps. Sampled latest-value jobs can coalesce updates. See [receive path](../apps/acquisition/src/factorix_acquisition/connectors/mqtt.py) and [publisher](../apps/acquisition/src/factorix_acquisition/publisher.py).
- **Migration and dependency notes.** Alembic `0025_protocol_driver_framework` adds Job settings through an idempotent upgrade; downgrade refuses new-protocol rows. See [third-party notices](../infrastructure/distribution/templates/THIRD-PARTY-NOTICES.txt) for the pinned `python-snap7`, `bacpypes3`, `asyncmy`, `python-tds`, `pyOpenSSL` and `sqlglot`. These connectors were exercised with simulators and the four SQL server containers, not certified on PLC or BMS hardware. See [operator workflow](../wiki/README.md#3-kết-nối-và-tín-hiệu) for address examples.

##### MQTT structured event receipts

Use a stable producer namespace and assign a fresh ID to **each** measurement even when the reading repeats. Keep the same ID, topic and serialized bytes for retries. An `ALL_EVENTS` field with JSONPath `$.data.reading` can consume the following QoS 1 packet.

```json
{"specversion":"1.0","source":"urn:plant:meter","type":"sensor.reading","id":"meter-42","data":{"reading":5},"fxdedupe":true}
```

* MQTT 5 requires PUBLISH Content Type `application/cloudevents+json` (optional UTF-8 charset). MQTT 3.1.1 has no Content Type, so this implementation requires the explicit extension `"fxdedupe":true` on that protocol. Restrict topic publication to trusted producers. The source string alone provides no authentication. See the [CloudEvents MQTT binding](https://github.com/cloudevents/spec/blob/v1.0.2/cloudevents/bindings/mqtt-protocol-binding.md) and [source and ID contract](https://github.com/cloudevents/spec/blob/v1.0.2/cloudevents/spec.md).
* The profile accepts one structured UTF-8 JSON object up to 256 KiB, version `1.0`, a scheme-prefixed source (up to 1,024 characters), non-empty string ID and type (each up to 256 characters), and `data`. It excludes duplicate JSON names, non-JSON constants and `data_base64`. Ordinary JSON, binary-mode messages and unsupported profiles retain existing admission and mapping behavior without these receipts. Even a DUP flag with the same MQTT packet ID cannot establish a successful previous write. See [MQTT 3.1.1 §3.3.1.1](https://docs.oasis-open.org/mqtt/mqtt/v3.1.1/os/mqtt-v3.1.1-os.html) and [MQTT 5 §4.3.2](https://docs.oasis-open.org/mqtt/mqtt/v5.0/os/mqtt-v5.0-os.html).
* The receipt hashes the concrete topic and exact body (including source and ID) with the tenant, epoch, connection, job, field, signal and configuration revision. A second ID with the same reading remains a distinct event. A reused ID with changed bytes, even whitespace, is also admitted to avoid losing a possible measurement. A byte-identical second measurement with a reused ID violates the producer contract and is indistinguishable from a retry. Changes to routing or revision can admit the event again.
* [SQLite admission](../apps/acquisition/src/factorix_acquisition/spool.py) commits new rows and receipts together before PUBACK. Only pending or acknowledged matches qualify, including a marker kept after acknowledged rows are pruned. A full queue can acknowledge an entirely recognized retry. If any new destination cannot fit, the transaction rolls back and that packet remains unacknowledged.
* Each spool retains up to 65,536 destination receipts, further limited to one per 4,096 configured budget bytes (minimum one) when the byte budget is active. A receipt is eligible for less than 24 hours from admission. Old entries can remain on disk until eviction. At 100 identified destinations per second even the maximum count covers only about 11 minutes. Lost or separate spools, expired or evicted receipts, and a backwards clock can allow duplicates. Older releases still read pending observations and can prune acknowledged rows. Leave the auxiliary table and trigger in place on downgrade. The old receiver does not write receipts for new packets. This gives bounded local replay protection, with no end-to-end exactly-once guarantee.

#### 1. Acquisition snapshot

`load_pg_snapshot(conn, prev_revision, prev_digest)` runs one `REPEATABLE READ READ ONLY` transaction:

| Section | Source (filter) |
|---|---|
| `connections` | `connections` (status ≠ ARCHIVED) ⋈ `secret_store` (`secret_hash` = sha256 of ciphertext; sensitive config keys stripped) |
| `jobs` | `acquisition_jobs` of those connections |
| `source_fields` | `source_fields` of those jobs (ordered by job, ordinal) |
| `signal_bindings` | enabled, `valid_to IS NULL`, signal ACTIVE, connection not archived (+ signal key/resource/data_type/unit) |
| `formulas` | `formula_definitions` PUBLISHED of ACTIVE signals |
| `tenant_epochs` | `telemetry_generations.active_epoch` (default 1) |

Then `structure_sha256 = sha256(connections, jobs, source_fields, signal_bindings, formulas, tenant_epochs)`,
`checksum_sha256` over the whole snapshot without `issued_at`, and:

```
max_entity_rev = max(MAX(configuration_releases.revision), connections.version, jobs.config_revision, bindings.revision)
revision = prev_revision                  if digest unchanged
         = prev_revision + 1              if digest changed but no entity counter went above prev_revision
         = max(1, max_entity_rev)         otherwise (also on every cold start: prev_revision = 0)
```

`ConfigProvider.fetch_if_changed` saves every changed snapshot to the LKG file
(`FACTORIX_LKG_CONFIG_PATH`, secrets stripped) and the runtime applies it (`mark_applied`). The applied
`revision` is stamped on every observation (`config_revision`, `provenance.config_revision`) and on the
acquisition heartbeat row.

Re-read triggers: NOTIFY wake-up (< 100 ms), a 10 s poll (`config_s`), and every LISTEN reconnect. A cold start without PostgreSQL waits for the database and the acquisition leadership lock. A leader can use a last-known-good snapshot when the configuration read fails. A cached file does not confer leadership. See [acquisition startup](../apps/acquisition/src/factorix_acquisition/__main__.py) and [runtime](../apps/acquisition/src/factorix_acquisition/runtime.py).

#### 2. Ingestion catalog

Per tenant, cached: full reload when older than 30 s or invalidated by NOTIFY; epoch re-read every 2 s; a
catalog miss forces a refresh at most every 2 s. Reads signal definitions, bindings, formulas, both storage
binding tables (`storage_bindings` physical — `source_kind='signal'` — and the logical design bindings),
recording policies and the active epoch.

#### 3. Rules

* The API is the only writer of configuration tables; acquisition and ingestion never write them
  (acquisition writes only health/heartbeat/commissioning/audit/`edge_nodes`, see ADR-017).
* NOTIFY payloads are hints: a reader must re-read PostgreSQL and must not trust payload contents for
  configuration (acquisition ignores them entirely).
* Every configuration transaction must either bump an entity counter it changes or rely on the digest;
  the revision a collector reports must never go down (target: a PG sequence `config_revision_seq`, Phase C).

#### Known discrepancies

* **CT-07** — `revision` is process-local. After an acquisition restart (`prev_revision = 0`) it is recomputed
  as `max_entity_rev`, which is lower than the revision reached through `+1` digest bumps before the restart:
  observations and the heartbeat then report a **smaller** `config_revision` for the same configuration.
  Mutations that change no entity counter (e.g. `POST /api/v1/jobs` updates `mode`/`interval_ms` without
  `config_revision`; source field / formula edits) are only visible through the digest.
  **Fixed (ARCH-C):** `ConfigProvider` starts from the LKG revision + structure hash after a restart and
  `load_pg_snapshot(revision_floor=…)` never returns less than the revision of the last acquisition heartbeat;
  `POST /api/v1/jobs` bumps `acquisition_jobs.config_revision`.


---

### Reviewing earlier fallback decisions in Source Inspector

For a locally evaluated model field, open **Calculation** and expand **Previous calculations**.
Inspector checks the five immediately preceding receipts for supported coalesce decisions.
A confirmed zero and a fallback are independent facts. A zero marker requires GOOD output quality.
Check each input's age and status at that evaluation. Display names come from the current catalog.

Only verified entries with current read access, matching model revision, signal identity, unit,
revision and epochs appear. A mirrored input without a known sample epoch, an older receipt
without evidence or a calculation outside the metadata budget can leave a gap. No gap is filled
from current samples. The private receipt extension is limited to 2 KiB of serialized JSON per
model evaluation across all fields. It contains no input values and uses existing receipt retention.
It does not alter the model body, snapshots, output messages or the public history response.

### Center Data Models with a strict multi-Edge summary

A regular model can use a single signal. The optional `strict.mode = multi_edge_summary` profile accepts **2–16 distinct confirmed Edge origins**. Each entry in the existing `strict.factories` array binds a unique output prefix, an installation UUID and two different mirrored Center signal UUIDs. Each signal may appear only once. The prefix `total` is reserved. The profile requires the exact production-rate, power and specific-energy units. The operator must verify dimensional consistency. A changed label does not convert the measurements.

The runner evaluates every second using Edge acquisition time, including when values do not change. Each input must be authorized, active, finite, GOOD, in the required unit and at most 5 seconds old. A future timestamp or a spread above 2 seconds also invalidates the aggregate. Check `status` and `reason` along with `coverage`. Even complete coverage can have excessive time skew. A missing pair makes the totals and ratio null. A nonpositive sum of rates leaves valid totals available but makes `specific_energy_rate` null. The ratio uses the sum of powers divided by the sum of production rates.

The editor bounds mirror reads to three concurrent requests and applies a 15-second timeout per catalog request. The profile retains the previous two-source wire format. Upgrade the editor, API and runner together before adding more than two origins. A reader that understands only two may ignore the strict profile and evaluate the ordinary body. Restore a compatible configuration and verify its consumers before rollback. See [spec validation](../apps/center/src/factorix/domain/body.py), [numeric checks](../apps/center/src/factorix/domain/strict_model.py), [runner](../apps/center/src/factorix/modules/models_engine.py) and [operator guide](../wiki/data-models.md).

---

### Contract: Dashboard Studio (`/api/v1/dashboards/*`, document schema v1)

| | |
|---|---|
| Owner | `application/dashboards/` (Center API) — read-side context, see ADR-019 |
| Consumers | web `features/dashboard/*`, `pages/15_Dashboards/*` |
| Auth | session cookie, `Depends(admin)` like every other navigation; tenant always from the principal |
| Tests | `apps/center/tests/unit/test_dashboard_*.py`, `apps/center/tests/contracts/golden/routes.txt` |

Dashboards are **read-only views** over data FactoriX already owns: Data Collector **signals** and Data
Model **fields**. A dashboard never connects to an external URL/database, never runs SQL or scripts,
never writes to a device and never adds a pipeline: live values come from the existing live stream
(`/stream`), history from the existing Historian (`POST /api/v1/historian/query`). The Dashboard
backend stores metadata (PostgreSQL) and resolves/validates source references.

#### 1. Document schema v1 (`dashboards.draft_json`, `dashboard_revisions.document_json`)

All keys are snake_case. Unknown keys are rejected (422). Strings are bounded.

```jsonc
{
  "schema_version": 1,
  "settings": {
    "theme": {
      "preset": "factorix_light",          // factorix_light | control_room_dark | industrial_neutral
      "accent": null,                      // "#RRGGBB" | null  (override of the preset token)
      "canvas": null, "surface": null, "text": null,
      "radius": 12,                        // 0..24 px
      "gap": 12,                           // 4..32 px (grid margin)
      "font_scale": 1.0                    // 0.8..1.4
    },
    "time_range": { "kind": "relative", "last": "1h" },
    //            | { "kind": "absolute", "start": "2026-11-25T00:00:00Z", "end": "2026-11-25T08:00:00Z" }
    //  last ∈ 5m 15m 30m 1h 3h 6h 12h 24h 2d 7d 30d
    "refresh": "live",                     // live | 10s | 30s | 1m | 5m | off  (history re-query cadence)
    "row_height": 40                       // 24..96 px
  },
  "variables": [
    { "id": "machine", "label": "Machine", "type": "resource",
      "resource_type": "machine",          // resource type key filter | null = any resource
      "default": "<resource uuid>" }      // | null
  ],
  "widgets": [ /* ≤ 40, see §2 */ ]
}
```

A legacy draft (`{"widgets":[...]}` written before v1, no `schema_version`) is upgraded on read by
`documents.upgrade_document()` (deterministic, so widget ids are stable across reads); widgets and their
bindings are kept, unknown legacy widget types become `text` quoting their legacy configuration, a legacy
widget with more sources than its v1 type accepts becomes a `latest_table`. The notes are returned in
`upgrade_notes` (detail) / as `LEGACY_UPGRADED` warnings (validate). Variables: at most 10 per document.

#### 2. Widget

```jsonc
{
  "id": "w_3f9a1c",                        // ^[a-z0-9_]{3,40}$, unique in the document
  "type": "kpi",                           // registry key (§4)
  "version": 1,
  "title": "Spindle speed",                // ≤ 120
  "layout": {
    "lg": { "x": 0, "y": 0, "w": 3, "h": 3 },   // 12 columns, required
    "md": { "x": 0, "y": 0, "w": 3, "h": 3 },   // 6 columns, optional (null = derived from lg)
    "sm": { "x": 0, "y": 0, "w": 1, "h": 3 }    // 1 column, optional (null = stacked in lg order)
  },
  "hidden": { "lg": false, "md": false, "sm": false },
  "time": { "mode": "dashboard" },         // | { "mode": "custom", "range": <time_range> }
  "bindings": [ /* §3, count bounded by the registry */ ],
  "options": { /* only keys declared by the registry for this type (§4) */ }
}
```

Layout rules: integers, `x ≥ 0`, `0 ≤ y ≤ 2000`, `w ≥ min(min_w, columns)` (so every widget fits the
1-column `sm` grid), `h ≥ min_h`, `x + w ≤ columns`, `h ≤ 40`. `hidden`, `time`, `title`, `version` (= 1),
`bindings` and `options` may be omitted (defaults); the stored draft is always the normalized document.

#### 3. Binding (source reference)

```jsonc
{
  "id": "b_1",                             // unique inside the widget
  "role": "value",                         // only for widgets that declare roles (§4); else omitted
  "source": { "kind": "signal", "signal_id": "<uuid>" },
  //      | { "kind": "model_field", "model_id": "<uuid>", "field_path": "spindle/speed" }
  //      | { "kind": "signal_key", "variable": "machine", "key": "speed_1" }
  //        (the ACTIVE signal with that key on the resource selected in the variable;
  //         resolution is exact on (resource_id, key) — never by display name)
  "label": null,                           // ≤ 120, null = source label
  "color": null,                           // "#RRGGBB" | null = theme palette by position
  "unit": null,                            // ≤ 24, display override
  "scale": 1, "offset": 0                  // numeric display transform v' = v × scale + offset
}
```

Only these three kinds exist. There is no URL, SQL, table or script kind. Inside a saved *template*
the source is `{ "kind": "role", "role": "<role id>" }` until the template is instantiated; a draft may
keep such a placeholder (an unmapped required template role): it never resolves (`UNBOUND`) and blocks
publishing.

`field_path` is the Data Model leaf path exactly as listed by `GET /sources` (`field_path`): segments
separated by `/` (JSON-pointer escaping: `~1` = `/`, `~0` = `~`), a leading `/` is ignored; containers
(objects/arrays) are not bindable. Binding ids match `^[A-Za-z0-9_-]{1,40}$`, variable and role ids
`^[a-z][a-z0-9_]{0,39}$`. `scale`/`offset` are finite numbers.

For a `model_field`, `point_id` and `field_id` are optional as a pair. Older documents can resolve by model and path. Publication [pins the active field identity](../apps/center/src/factorix/application/dashboards/field_identity.py) where available. A renamed field can resolve to the current path through that identity. A replacement at the old path cannot satisfy a stale pin. A `SOURCE_IDENTITY_CHANGED` result requires selecting and checking the current source before publication.

#### 4. Widget registry (`GET /api/v1/dashboards/widget-types`)

The backend registry (`application/dashboards/registry.py`) is the single source of truth: the API
validates `options` with it and the Studio renders the inspector from it. Each entry:

```jsonc
{ "type": "kpi", "version": 1, "label": "Value", "category": "value", "description": "…",
  "icon": "gauge",                          // lucide icon name
  "default_size": {"w": 3, "h": 3}, "min_size": {"w": 2, "h": 2},
  "data": { "min_bindings": 1, "max_bindings": 1,
            "value_kinds": ["number"],      // accepted kinds: number | boolean | string | any (any = everything);
                                            // the first entry is the preferred kind for the source picker
            "history": "optional",          // none | optional | required
            "roles": null },                // or [{"id":"actual","label":"Actual","required":true,"max":1}, …]
  "options": [ /* OptionSpec */ ] }
```

`OptionSpec` = `{ key, label, group, type, default, nullable, min?, max?, choices?, max_length?, help?, show_if? }`
with `group ∈ general | data | display | thresholds | style` and
`type ∈ boolean | integer | number | string | text | color | enum | enum_list | thresholds | mappings | ranges | string_list | number_list | columns | regions | image | dashboard_ref | page_ref | resource_ref | variable_ref`.
`show_if` = `{ "key": "<other option>", "in": [values] }` (inspector visibility only; validation still
applies to every key).

Composite option values:

* `thresholds`: ≤ 10 × `{ "value": number, "color": "#RRGGBB", "label": string ≤ 40 }` — a value ≥
  `value` takes that color (highest matching threshold wins); below every threshold → base color.
  Two thresholds may not have the same `value`; `label` defaults to `""`.
* `mappings`: ≤ 30 × `{ "kind": "value", "value": string ≤ 80, "label": string ≤ 40, "color": "#RRGGBB" }`
  or `{ "kind": "range", "from": number|null, "to": number|null, "label", "color" }` (from ≤ v < to).
  Value matching compares the string form (`true`/`false` for booleans). `label` defaults to `""`, `color`
  may be `null` (= keep the widget color); for a range `from < to` when both are set.
* `image`: `data:image/(png|jpeg|webp|gif);base64,…` ≤ 400 000 chars (no SVG, no remote URL); the base64
  must decode and the bytes must match the declared format.
* `text` (`content`): Markdown link targets must be `http(s)://…`, an internal path `/…` or `#…`.
* `dashboard_ref` / `resource_ref`: a UUID (checked to exist in the tenant at validate/publish);
  `variable_ref`: the id of a variable of the same document.
* `page_ref`: one of `overview, factory_structure, factory_graph, connections, signals, models, storage, historian`.

**Common options (every type):** `show_title` (boolean, true, general), `description` (string ≤ 300,
general), `background` (enum inherit|transparent|custom, style), `background_color` (color, style,
show_if background=custom), `accent_color` (color|null, style), `border` (boolean, true, style),
`padding` (enum compact|normal|roomy = normal, style), `title_align` (enum left|center = left, style).

**Common data-widget options** (every type with `max_bindings > 0`): `decimals` (integer 0..8 or
null = auto, display), `show_quality` (boolean, true, display).

| type | category | bindings / roles | history | type-specific options (key = default) |
|---|---|---|---|---|
| `alarm_summary` | status | 0 | none | `title_align`=left (left center, common) |
| `kpi` | value | 1, number/any | optional | `value_mode`=latest (latest min max avg sum count delta first) · `prefix`="" · `suffix`="" · `show_unit`=true · `compact`=false · `sparkline`=false · `color_mode`=value (value background none) · `font_size`=lg (sm md lg xl) · `icon`=none (none activity gauge thermometer zap droplet fan cpu factory building layers box globe flame sun shield truck) · `null_text`="—" · `thresholds`=[] |
| `gauge` | value | 1, number | none | `variant`=radial (radial semicircle horizontal vertical) · `min`=0 · `max`=100 · `target`=null · `show_value`=true · `show_ticks`=true · `thresholds`=[] |
| `progress` | value | roles actual (req) + target (opt), number | none | `target_value`=100 (used without a target binding) · `min`=0 · `direction`=horizontal (horizontal vertical) · `show_percent`=true · `show_values`=true · `thresholds`=[] (on percent) |
| `status` | status | 1, any | none | `variant`=pill (led pill tile text) · `mappings`=[] · `show_raw`=false · `show_time`=true · `unknown_label`="Unknown" · `unknown_color`="#94A3B8" · `blink`=off (off slow) |
| `timeseries` | trend | 1..20, number | required | `variant`=line (line area step bar) · `smooth`=false · `show_points`=false · `stack`=false · `legend`=bottom (top bottom right hidden) · `legend_values`=none (none last minmaxavg) · `y_min`=null · `y_max`=null · `split_axes_by_unit`=true · `thresholds`=[] · `live_append`=true · `history_mode`=operational (operational recorded) · `resolution`=auto (auto raw) · `max_points`=1500 (100..5000) · `quality_marks`=true · `zoom`=true · `pane_mode`=combined (combined by_unit by_series) · `line_width`=2 (1..5) · `area_opacity`=0.2 (0..1) · `envelope`=off (off bucket_minmax) · `compare_range`=none (none previous_equal) · `playback`=false · `playback_speed`=1x · `cursor_group`="" |
| `state_timeline` | trend | 1..10, any | required | `mappings`=[] · `show_values`=true · `history_mode`=operational · `max_points`=1500 |
| `bar` | compare | 1..20, number | optional | `value_mode`=latest · `orientation`=vertical (vertical horizontal) · `group_mode`=single (single grouped stacked) · `sort`=none (none asc desc) · `show_labels`=true · `y_min`=null · `y_max`=null · `thresholds`=[] |
| `pie` | compare | 1..12, number | optional | `value_mode`=latest · `doughnut`=true · `inner_radius`=55 (0..90) · `label`=percent (percent value name none) · `legend`=right (right bottom hidden) · `show_total`=true |
| `histogram` | distribution | 1, number | required | `bin_count`=0 (0 = auto, 0..100) · `show_mean`=true · `show_median`=false · `history_mode`=operational · `max_points`=1500 |
| `scatter` | distribution | roles x (req) + y (req), number | required | `variant`=scatter (scatter line line_points trajectory) · `order`=time (time x_ascending) · `connect_gaps`=false · `x_scale`=linear (linear log) · `y_scale`=linear (linear log) · `show_direction`=false · `pair_tolerance_ms`=1000 (0..600000) · `point_size`=6 (2..20) · `x_min` `x_max` `y_min` `y_max`=null · `history_mode`=operational · `max_points`=1500 |
| `latest_table` | table | 1..50, any | none | `show_edge_health`=false · `show_resource`=true · `show_unit`=true · `show_quality`=true (common) · `show_freshness`=true · `show_time`=true · `sort`=none (none label value) · `density`=normal (compact normal) · `thresholds`=[] · `mappings`=[] |
| `history_table` | table | 1..10, any | required | `page_size`=25 (10..200) · `order`=newest (newest oldest) · `history_mode`=operational · `max_points`=1500 |
| `equipment` | industrial | roles status (opt) + value ×0..6, any | none | `resource_source`=fixed (fixed variable) · `resource_id`=null (resource_ref) · `variable`=null (variable_ref) · `mappings`=[] · `show_time`=true · `layout`=standard (compact standard) · `link_dashboard_id`=null (dashboard_ref) |
| `text` | content | 0 | none | `content`="" (text ≤ 10000, Markdown subset: headings, bold, italic, lists, `code`, links to http(s) or internal paths) · `font_size`=md (sm md lg xl) · `align`=left (left center right) · `text_color`=null |
| `image` | content | 0 | none | `image_data`=null (image) · `fit`=contain (contain cover fill) · `alt`="" |
| `divider` | content | 0 | none | `label`="" · `orientation`=horizontal (horizontal vertical) · `thickness`=1 (1..8) · `line_style`=solid (solid dashed) · `color`=null |
| `link` | content | 0 | none | `target_type`=dashboard (dashboard page) · `dashboard_id`=null (dashboard_ref) · `page`=overview (page_ref) · `label`="Open" · `carry_variables`=true · `style`=button (button card text) |
| `asset_comparison` | table | 1..20, any | optional | `columns`=[] · `row_label`=name (name path) · `value_mode`=latest (latest min max avg sum count delta first) · `sort_dir`=desc (asc desc) · `page_size`=25 (10..100) · `conditional_style`=cell (cell row column) · `show_totals`=false · `show_unit`=false · `history_mode`=operational (operational recorded) |
| `summary_table` | table | 1..20, number/any | required | `metrics`=["last","min","max","avg"] · `orientation`=source_rows (source_rows metric_rows) · `show_units`=false · `show_coverage`=true · `page_size`=25 (10..100) · `highlight`=none (none row_minmax thresholds) · `thresholds`=[] · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `sparkline_matrix` | trend | 1..20, number | required | `sparkline_height`=36 (24..100) · `columns`=["latest","trend"] · `scale_mode`=independent (independent shared_by_unit fixed) · `fixed_min`=null · `fixed_max`=null · `trend_style`=line (line area step) · `show_points`=false · `page_size`=20 (5..50) · `show_gap`=true · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `bullet` | value | roles actual (req) + target (opt), number | none | `orientation`=horizontal (horizontal vertical) · `min`=0 · `max`=100 · `target_value`=null · `ranges`=[] · `show_target`=true · `show_range_labels`=true · `show_axis`=true · `clamp_visual`=true · `actual_color`=null |
| `range_indicator` | value | roles value (req) + low (opt) + high (opt) + target (opt), number | none | `range_source`=constant (constant bindings) · `low`=0 · `high`=100 · `target`=null · `axis_min`=null · `axis_max`=null · `variant`=band (band centered_marker compact) · `show_deviation`=absolute (none absolute percent) · `thresholds`=[] |
| `value_grid` | value | 1..50, any | optional | `layout`=auto (auto rows columns grid) · `columns`=3 (1..8) · `variant`=plain (plain digital compact) · `show_labels`=true · `show_units`=false · `value_mode`=latest (latest min max avg sum count delta first) · `zero_pad`=0 (0..12) · `mappings`=[] · `thresholds`=[] · `history_mode`=operational (operational recorded) |
| `status_history` | trend | 1..20, any | required | `representation`=bucket (bucket observed) · `bucket_ms`=60000 (1000..86400000) · `bucket_policy`=last (last first dominant) · `mappings`=[] · `show_labels`=false · `row_height`=24 (16..64) · `cell_gap`=1 (0..4) · `missing_color`=null · `sort`=source_order (source_order label) · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `heatmap_matrix` | compare | 1..20, number | required | `x_dimension`=time (time category) · `bucket_ms`=60000 (1000..86400000) · `aggregation`=avg (avg min max sum count last) · `color_scale`=sequential (sequential diverging discrete) · `palette`=theme (theme viridis blue_red) · `color_min`=null · `color_max`=null · `center`=null · `show_values`=false · `missing_style`=hatch (hatch blank neutral) · `normalize`=none (none row_zscore row_minmax) · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `pareto` | compare | 1..50, number | optional | `value_mode`=latest (latest count sum avg) · `reference_percent`=80 (0..100) · `max_categories`=15 (2..50) · `others`=group (group show_omitted) · `show_cumulative`=true · `show_labels`=true · `show_percent`=true · `history_mode`=operational (operational recorded) |
| `dashboard_list` | content | 0 | none | `search`="" · `show_archived`=false · `show_status`=true · `max_items`=25 (1..100) · `carry_variables`=true · `open_mode`=current (current new_tab) |
| `collection` | industrial | 0..100, any | optional | `template_id`="" · `context_kind`=resource (resource model) · `layout`=grid (wrap grid list) · `columns`=3 (1..8) · `min_item_width`=220 (120..800) · `gap`=12 (0..32) · `page_size`=12 (1..30) · `show_context_name`=true · `empty_policy`=show (show hide) · `value_mode`=latest (latest min max avg sum count delta first) |
| `pivot_table` | table | 1..50, any | optional | `reducer`=avg (count sum min max avg first last) · `bucket`=hour (none hour day week month) · `empty_cell`=blank (blank zero) · `show_row_totals`=true · `show_column_totals`=true · `max_categories`=20 (2..50) · `sort`=label_asc (label_asc label_desc value_asc value_desc) · `cell_style`=plain (plain heat threshold) · `thresholds`=[] · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `heatmap_distribution` | distribution | 1, number | required | `time_bucket_ms`=60000 (1000..86400000) · `bin_mode`=count (count width explicit_edges) · `bin_count`=20 (2..100) · `bin_width`=null · `bin_edges`=[] · `normalization`=count (count column_fraction density) · `color_scale`=linear (linear log) · `show_legend`=true · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `calendar_heatmap` | distribution | 1, number | required | `grain`=day (day hour) · `week_start`=monday (monday sunday) · `aggregation`=avg (avg min max sum count last) · `layout`=weeks (weeks months) · `palette`=sequential (sequential diverging) · `color_min`=null · `color_max`=null · `show_months`=true · `show_weekdays`=true · `range_days`=90 (1..366) · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `boxplot` | distribution | 1..20, number | required | `group_by`=source (source time_bucket) · `whisker`=tukey (tukey minmax percentile) · `whisker_factor`=1.5 · `show_outliers`=true · `show_mean`=false · `orientation`=vertical (vertical horizontal) · `min_samples`=4 (1..100) · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `waterfall` | compare | 1..20, number | optional | `start`=0 · `order`=configured (configured value_desc) · `show_total`=true · `positive_color`=null · `negative_color`=null · `subtotal_color`=null · `show_connectors`=true · `show_labels`=true · `value_mode`=latest (latest min max avg sum count delta first) · `history_mode`=operational (operational recorded) |
| `ohlc` | distribution | 1, number | required | `bucket_ms`=60000 (1000..86400000) · `body_style`=candle (candle ohlc_bar) · `up_color`=null · `down_color`=null · `show_wicks`=true · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `radar` | compare | 3..20, number | optional | `normalization`=range (range none) · `shape`=polygon (polygon circle) · `fill_opacity`=0.15 · `show_points`=true · `show_axis_labels`=true · `value_mode`=latest (latest min max avg sum count delta first) · `history_mode`=operational (operational recorded) |
| `parallel` | compare | 3..12, number | required | `line_opacity`=0.35 · `brush`=true · `normalize`=per_axis (per_axis raw) · `max_rows`=500 (10..1000) · `pair_tolerance_ms`=1000 (0..600000) · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `treemap` | compare | 1..50, number | optional | `layout`=treemap (treemap sunburst) · `weight_mode`=latest (latest sum avg count) · `levels`=3 (1..6) · `sort`=desc (asc desc configured) · `show_labels`=true · `show_breadcrumb`=true · `zero_policy`=hide (hide list) · `history_mode`=operational (operational recorded) |
| `node_graph` | industrial | 0..50, any | none | `layout`=layered (layered force manual) · `node_label`=both (name value both) · `show_arrows`=true · `color_mode`=mapping (mapping group thresholds) · `zoom`=true · `thresholds`=[] · `mappings`=[] |
| `spatial_heatmap` | industrial | 1..50, number | none | `coordinate_mode`=normalized (normalized pixels) · `render_mode`=points (points cells) · `point_size`=14 (2..40) · `color_scale`=sequential (sequential diverging) · `color_min`=null · `color_max`=null · `show_labels`=true · `interpolation`=none (none idw) |
| `event_log` | table | 1..20, any | required | `page_size`=25 (10..200) · `order`=newest (newest oldest) · `mappings`=[] · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `sankey` | compare | 2..50, number | optional | `node_label`=both (name total both) · `weight_mode`=latest (latest sum avg) · `orientation`=horizontal (horizontal vertical) · `node_width`=16 (8..40) · `node_gap`=12 (4..40) · `edge_opacity`=0.45 · `show_balance`=true · `history_mode`=operational (operational recorded) |
| `wind_rose` | distribution | roles angle (req) + magnitude (req), number | required | `angle_unit`=degree (degree radian) · `angle_origin`=north (north east) · `angle_direction`=clockwise (clockwise counterclockwise) · `sectors`=16 (4..36) · `magnitude_edges`=[] · `normalization`=count (count percent) · `pair_tolerance_ms`=1000 (0..600000) · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `geomap` | industrial | 1..50, any | none | `base_map`=offline (offline blank) · `marker_style`=dot (dot cluster) · `marker_size`=12 (4..40) · `color_by`=threshold (threshold mapping group) · `show_labels`=false · `fit_bounds`=true · `thresholds`=[] · `mappings`=[] |
| `gantt` | trend | 1..20, any | required | `group_by`=source (source category) · `show_duration`=true · `mappings`=[] · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `deviation_chart` | trend | roles actual (req) + reference (opt), number | required | `mode`=absolute (absolute percent ratio) · `reference_value`=0 · `pair_tolerance_ms`=1000 (0..600000) · `y_min`=null · `y_max`=null · `show_raw`=true · `thresholds`=[] · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `operating_envelope` | distribution | roles x (req) + y (req), number | required | `region_kind`=rectangle (rectangle polygon) · `regions`=[] · `boundary_policy`=inclusive (inclusive exclusive) · `show_points`=true · `show_trajectory`=false · `x_scale`=linear (linear log) · `y_scale`=linear (linear log) · `pair_tolerance_ms`=1000 (0..600000) · `reference_opacity`=0.15 · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `spc` | distribution | 1, number, Individuals / MR only | required | `chart_type`=individuals_mr (individuals_mr xbar_r xbar_s p np c u) · `limit_mode`=supplied (supplied baseline_compute) · `subgroup_size`=5 (2..25) · `center_line`=null · `ucl`=null · `lcl`=null · `usl`=null · `lsl`=null · `show_mr`=true · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `frequency_spectrum` | distribution | 1..4, number in schema, one waveform for rendering | required | `input_kind`=spectrum (spectrum waveform) · `view`=spectrum (spectrum spectrogram) · `frequency_unit`=hz (hz khz) · `window`=hann (hann rectangular) · `fft_size`=1024 (128..16384) · `sample_rate_hz`=null · `frequency_min`=0 · `frequency_max`=null · `axis_scale`=linear (linear log) · `show_peaks`=true · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |
| `capability_distribution` | distribution | 1, number | required | `show_histogram`=true · `lsl`=null · `usl`=null · `sigma_kind`=within (within overall) · `show_indices`=false · `min_samples`=30 (2..1000) · `bin_count`=20 (2..100) · `show_assumptions`=true · `history_mode`=operational (operational recorded) · `max_points`=1500 (100..5000) |

The options above describe the [document registry](../apps/center/src/factorix/application/dashboards/registry.py). The [renderer](../apps/web/src/features/dashboard/widgets/ex/R3SpecializedWidgets.tsx) and [sample checks](../apps/web/src/features/dashboard/widgets/transforms.ts) impose additional conditions. A saved option can produce a diagnostic instead of a chart.

* **SPC** renders `individuals_mr` only. Other chart types remain recognizable in saved documents. They do not produce subgroup or attribute charts. Use one numeric series with at least five consecutive GOOD samples from a complete raw response. Duplicate timestamps and spacing above 1.5 times the median interval invalidate the series. In `supplied` mode provide UCL or LCL. Direct crossings can use one-sided limits. Zone rules require a center and symmetric limits. `baseline_compute` estimates limits from the displayed range, so changing the range changes the estimate. Specification limits do not replace control limits.
* **Frequency spectrum** renders one numeric time series with `input_kind=waveform` and `view=spectrum`. The registry default `input_kind=spectrum` expects frequency bins that Historian does not supply. Multiple bindings, precomputed spectra and spectrograms produce diagnostics. Use a power of two for the configured FFT size (128–16,384). The widget selects the most recent power-of-two window that fits, down to 16 samples. The 5,000-point dashboard limit normally bounds the actual transform to 4,096 points. Check the reported N and sample rate.
* The FFT estimates the sampling interval on that same window and checks individual gaps, accumulated drift, quality and any supplied rate. It rejects irregular input instead of bridging gaps. It removes the mean, applies the selected window and labels the bins at intervals of Fs/N. At 50 Hz with 128 samples the bin spacing is 0.390625 Hz. Frequency bounds and sample rate are in Hz. The display can convert Hz to kHz. The log option controls amplitude in dB relative to one input unit, with a floor of −120 dB. DC is excluded. The Nyquist bin is included when it falls within the selected bounds.
* For both widgets, a bucketed, truncated or still-paginated response cannot establish the required raw sequence. Shorten the range or increase the point limit. See [chart selection and examples](dashboard-chart-reference.md).

With `show_edge_health` enabled, Latest values groups the bound mirror signals by their current Edge installation ID.
Each row shows link status and the number of GOOD and FRESH readings among all visible signals from that installation.
The oldest timestamp measures reading age across those signals. It includes time at the source and in transit.
Missing timestamps are counted separately. The widget reads the current catalog, so an inaccessible binding cannot
supply a cached origin. Numeric readings include their unit when `show_unit` is enabled.

Sizes (lg grid units, row height 40 px): alarm_summary 3×3 (min 2×2) · kpi 3×3 (min 2×2) · gauge 3×4 (2×3) · progress 3×2 (2×2) ·
status 3×2 (2×2) · timeseries 6×6 (3×4) · state_timeline 6×4 (3×3) · bar 4×5 (3×3) · pie 4×5 (3×4) ·
histogram 4×5 (3×3) · scatter 4×5 (3×4) · latest_table 4×6 (3×3) · history_table 6×6 (3×4) ·
equipment 3×4 (2×3) · text 4×2 (1×1) · image 3×3 (1×1) · divider 12×1 (1×1) · link 2×1 (1×1) ·
asset_comparison 12×6 (4×4) · summary_table 8×6 (4×4) · sparkline_matrix 6×6 (4×3) · bullet 4×2 (2×2) ·
range_indicator 4×2 (2×2) · value_grid 6×4 (3×2) · status_history 6×4 (3×3) · heatmap_matrix 6×5 (4×3) ·
pareto 6×5 (3×3) · dashboard_list 4×5 (2×2) · collection 12×6 (4×3) · pivot_table 6×5 (4×3) ·
heatmap_distribution 6×5 (4×3) · calendar_heatmap 6×4 (4×3) · boxplot 6×5 (3×3) · waterfall 6×5 (3×3) ·
ohlc 6×5 (4×3) · radar 5×5 (3×3) · parallel 6×5 (4×3) · treemap 6×5 (3×3) · node_graph 6×6 (4×4) ·
spatial_heatmap 6×5 (4×3) · event_log 6×5 (3×3) · sankey 6×5 (4×3) · wind_rose 5×5 (3×3) ·
geomap 6×5 (4×3) · gantt 8×5 (4×3) · deviation_chart 6×5 (3×3) · operating_envelope 6×5 (3×3) ·
spc 8×5 (4×4) · frequency_spectrum 6×5 (4×3) · capability_distribution 6×5 (4×3).

Historical value modes and sparklines query the widget time range. A live Latest value can differ from both the last plotted mean and the last eligible historical sample.

For numeric buckets the plotted value is the mean. Local and replica history return `count`, `min`, `max`, `first`, `last`, `first_ts` and `last_ts` for the contributing samples. The bucket timestamp is a display position. Use the endpoint times for the first and last measurements. The numeric table aggregation excludes nulls and, where the query uses a quality column, selects GOOD and UNCERTAIN. The original raw series and raw CSV still retain BAD and null readings.

Historian returns `stats.endpoint_policy` for First and Last. For a numeric table with quality, `numeric_contributors` uses the first and last non-null GOOD or UNCERTAIN sample in the selected page, including zero. For a numeric table without a quality column, `non_null` accepts every non-null value. An explicit quality filter uses `selected_rows` on the filtered raw page, so operators can inspect the final BAD reading. Other sources without numeric buckets keep the selected rows. The sample times and qualities are returned in `first_ts`, `last_ts`, `first_quality` and `last_quality`. Missing endpoints or unavailable quality stay null. Raw count, mean, extrema and quality segments keep their original populations. Follow all cursors before inferring the last sample in a long range.

Dashboard numeric reductions sum each bucket mean times its count and divide the total by the combined count for the average. They take extrema from the bucket envelopes. First and Last use the endpoint metadata. Delta is Last minus First. In the Sparkline Matrix, Last in range, its timestamp and Last sample quality belong to one historical sample. If an older response omits its timestamp or quality, the matrix leaves that information unavailable. Live quality and bucket start times cannot fill those gaps. A missing endpoint stays unknown, even if the plotted mean is present. For example, samples of 10 and 90 in one bucket produce a plotted mean of 50, a Last value of 90 and a Delta of 80. Re-query for an exact subrange when zooming inside a bucket. Statistics computed from an existing bucket still include all its contributing samples. See [Historian series](../apps/center/src/factorix/modules/historian_service.py) and [dashboard reductions](../apps/web/src/features/dashboard/format.ts).

The registry returns `limits` for 40 widgets, 200 canvas objects, 20 series per Historian query, 1,500 default and 5,000 maximum points, a 366-day window, 400 resolve refs per call, 400 bindings per document and 10 variables. Schema v1 has a 1.5 MB document limit (1,500,000 bytes). Schema v2 allows 2,000,000 bytes.

#### 5. Endpoints

All under `/api/v1/dashboards`, JSON, errors `{error:{code,message,details?}}` as elsewhere (issues are in
`error.details.issues`). Request bodies reject unknown keys (FastAPI 422 `detail`), so a `tenant_id` in a body
is never accepted. Every mutation takes the `version` the client read; a mismatch is 409
`RESOURCE_VERSION_CONFLICT` (`error.current_version`) and nothing changes. A mutation of an archived
dashboard (other than unarchive and permanent delete) is 409 `ARCHIVED`.

| Method · path | Body / query | Result |
|---|---|---|
| `GET /` | `?include_archived=false&q=` | `{items:[{id,name,description,status,draft_revision,published_revision,published_at,has_unpublished_changes,widget_count,theme_preset,version,created_at,updated_at,archived_at}]}` · `status ∈ DRAFT PUBLISHED` (archived = `archived_at ≠ null`) · `has_unpublished_changes` = never published, or draft ≠ published document |
| `POST /` | `{name, description?, template_id?, role_map?, source_dashboard_id?, site_id?}` | 201 detail + `warnings:[issue]`. `template_id` (built-in id or tenant template UUID) instantiates a template (`role_map: {role_id: source}`; unmapped optional roles drop their binding and a data widget left without bindings is removed; unmapped required roles stay as `role` placeholders and are reported as `UNBOUND`); `source_dashboard_id` copies that draft. Unknown role / invalid mapped source → 422 `VALIDATION`; `template_id` + `source_dashboard_id` together → 422 |
| `GET /{id}` | | detail `{id,name,description,status,version,draft_revision,published_revision,published_at,archived_at,has_unpublished_changes,site_id,created_at,updated_at,document,upgrade_notes:[string]}` (`document` = the normalized draft) |
| `PATCH /{id}` | `{version, name?, description?, document?}` | detail; 409 `RESOURCE_VERSION_CONFLICT`; 422 `VALIDATION` `details.issues[]` (structural errors only: a draft may be incomplete) |
| `POST /{id}/validate` | `{document?}` (default: stored draft) | `{ok, issues:[issue]}` — structural + completeness + every binding resolves (variables at their defaults) and fits the widget; `ok` = no `error` issue |
| `POST /{id}/publish` | `{version, note? ≤ 500}` | detail; 422 `PUBLISH_BLOCKED` with `details.issues` when `ok=false` (an empty dashboard is `EMPTY_DASHBOARD`) |
| `GET /{id}/published` | | `{id,name,description,revision,published_at,archived_at,document}`; 404 `NOT_PUBLISHED` |
| `GET /{id}/revisions` | | `{items:[{revision,published_at,published_by,published_by_name,note,widget_count}]}` newest first |
| `GET /{id}/revisions/{revision}` | | `{revision,published_at,published_by,published_by_name,note,document}`; 404 `REVISION_NOT_FOUND` |
| `POST /{id}/restore` | `{revision, version}` | detail — the revision's document becomes the draft (draft_revision + 1); revisions are immutable, newer ones are kept |
| `POST /{id}/duplicate` | `{name}` | 201 detail (draft copy, unpublished) |
| `POST /{id}/archive` · `POST /{id}/unarchive` | `{version}` | detail; 409 `ARCHIVED` / `NOT_ARCHIVED` when already in that state |
| `DELETE /{id}` | | 204 — permanent delete of an **archived** dashboard together with all its revisions (one transaction; audit `DASHBOARD_DELETE` with name/revision count). 409 `NOT_ARCHIVED` for an active dashboard (archive first); 404 `NOT_FOUND` (other tenant / unknown). No `version`: the archived state is re-checked under a row lock, so a concurrent unarchive wins. Link widgets of other dashboards that targeted it are then reported by validate as `LINK_TARGET_NOT_FOUND` |
| `GET /{id}/export` | | `{format:"factorix.dashboard",format_version:1,exported_at,name,description,document}` (the draft) |
| `POST /import` | `{name?, payload}` (`payload` = an export) | 201 detail + `warnings:[issue]` (bindings that do not resolve in this tenant stay, are reported, and block publish); 422 `IMPORT_FORMAT` (format/version), 422 `VALIDATION` (structural) |
| `GET /widget-types` | | `{schema_version:1, widget_types:[…], limits:{…}, enums:{relative_ranges,refresh,theme_presets,pages,value_kinds,option_groups,option_types}}` |
| `GET /themes` | | `{items:[{id,label,description,tokens}]}` · tokens `canvas, surface, surface_alt, text, text_muted, border, accent, good, warning, bad, stale, palette[8], chart_grid, chart_axis, radius, gap, font_scale, dark`; `accent` (= `palette[0]`) is the default data fill (bars, gauges, progress, series 1) and is never a status color; `good`/`warning`/`bad`/`stale` are reserved for status |
| `GET /templates` | | `{items:[{id,label,description,category,builtin,roles:[{id,label,value_kinds,required,description}],widget_count,variables,created_at}]}` (built-ins first; built-in ids are stable keys such as `machine_overview`, tenant ids are UUIDs) |
| `POST /templates` | `{dashboard_id, name, description?, category? = "custom"}` | 201 template item (every distinct source of the draft becomes a required role; variable defaults are cleared) |
| `DELETE /templates/{id}` | | 204; 409 `TEMPLATE_BUILTIN`; 404 `TEMPLATE_NOT_FOUND` |
| `GET /sources` | `?q=` | see below |
| `POST /resolve` | `{variables:{id: resource_id or null}, sources:[source]}` (≤ 400, else 422 `LIMIT`) | `{items:[result]}` in request order, see below |

`issue` = `{severity: "error"|"warning", code, message, widget_id?, binding_id?, path?}`.

**`GET /sources`** — the Historian picker read model restricted to `signal` + `model_field`:

```jsonc
{ "items": [ {                                       // one group per resource that owns data
    "resource": {"id","name","code","type_key"}, "path": ["Site","Line"], "ancestors": [{…}],
    "signals": [ { "kind": "signal", "token": "<uuid>", "key", "label", "value_type", "unit", "quality",
                   "freshness", "last_value", "last_at",
                   "source": {"kind": "signal", "signal_id": "<uuid>"}, "value_kind", "capabilities" } ],
    "models": [ { "model_id", "name", "state", "freshness",
                  "fields": [ { "kind": "model_field", "token": "mod:<uuid>:<path>", "key", "field_path", "label",
                                "value_type", "is_timestamp", "freshness", "model_state", "quality", "last_value",
                                "has_last_value", "last_at", "recorded_in",
                                "source": {"kind": "model_field", "model_id", "field_path"}, "model_id",
                                "value_kind", "capabilities" } ] } ] } ],
  "total_groups", "total_series", "observed_at",
  "resources": [ {"id","name","code","type_key","parent_id","path"} ] }   // every non-archived resource (variable pickers)
```

**`POST /resolve`** result: `{source, ok: true, token, kind: "signal"|"model_field", label, resource:
{id,name,code,type_key,parent_id,path}|null, value_type, value_kind, unit, capabilities}` plus `signal_id`,
`key` (signals, also for `signal_key`) or `model_id`, `field_path` (normalized), `is_timestamp` (model
fields); or `{source, ok: false, error: {code, message}}`. `source` echoes the request item. `variables`
must list every document variable (`null` = no resource selected). Matching is exact and tenant-scoped:
signal by id, model by id + exact leaf path, `signal_key` by the ACTIVE signal with exactly that key on the
selected resource. Duplicate references are resolved once.

`value_kind` ∈ `number | boolean | string | json | unknown` (signal `int64/float64` → number, `bool` →
boolean, `string/enum` → string, `json` → json; model `float/int` → number, `bool` → boolean,
`string/timestamp` → string, `json` → json, `auto` → the kind of the signal it maps, else unknown). A widget
accepting `any` takes every kind; otherwise an `unknown` kind is a warning and another kind an error.

`token` is the Historian series token (`<signal uuid>` or `mod:<model uuid>:<field path>`), used as-is
in `POST /api/v1/historian/query`; for signals it is also the live-stream `signal_id`.

Resolve error codes: `NOT_FOUND`, `ARCHIVED`, `FIELD_NOT_FOUND`, `VARIABLE_UNSET`, `VARIABLE_UNKNOWN`,
`KEY_NOT_ON_RESOURCE`, `INVALID_REF` (malformed or unsupported kind), `UNBOUND` (template role placeholder).

Publish additionally reports (all `error` unless noted): `EMPTY_DASHBOARD`, `TOO_FEW_BINDINGS`,
`ROLE_MISSING`, `UNBOUND`, `VALUE_KIND_MISMATCH`, `VALUE_KIND_UNKNOWN` (warning), `HISTORY_UNAVAILABLE`
(the widget needs history: `history: required`, `value_mode ≠ latest`, `sparkline`), `HISTORY_LIMITED`
(warning: model snapshots / PostgreSQL fallback), `HISTORY_MODE_UNAVAILABLE` (`history_mode=recorded` on a
source without a recording), `VARIABLE_UNSET` (warning: a `signal_key` whose variable has no default is
resolved at view time), `VARIABLE_DEFAULT_NOT_FOUND`, `VARIABLE_TYPE_MISMATCH`, `RESOURCE_NOT_FOUND`,
`LINK_TARGET_MISSING`, `LINK_TARGET_NOT_FOUND`, `OPTION_MISSING`, `ARCHIVED` (warning) and the resolve codes.

#### 6. Source capabilities (computed by the backend, never guessed by the browser)

An example for a local signal with operational history and no managed recording follows.

```json
{
  "latest": true,
  "live": true,
  "historical": true,
  "history_modes": ["operational"],
  "fidelity": "operational_full",
  "notes": []
}
```

| Source shown in the Dashboard picker | Advertised capability and limits |
| --- | --- |
| Local signal | With a configured history provider, `operational_full` and operational history. An ACTIVE or PAUSED managed recording adds `recorded`. When only PostgreSQL fallback is enabled, `postgres_fallback` supports operational history. Without either reader the source advertises `unavailable` for history. |
| Local model field with active managed binding | With history configured, `managed_recorded` lists both operational and recorded modes. Rows follow the recording policy, so an on-change series can omit unchanged observations. |
| Local model field without that binding | With both history and snapshot providers configured, `model_snapshots` offers recent operational samples. Historian reads at most 500 recent records for the active epoch, then filters by time and field. The runner schedules pruning after 120 samples per model with a target of 100 remaining. The query limit does not guarantee retention. A grouped lookup matches field outcomes to the tenant, model, schema revision, epoch, timestamp and exact body digest. Unmatched values remain unverified and cannot supply a GOOD aggregate. A field error remains bad. Without the required providers, history is unavailable. |
| Mirrored signal or field | Capabilities follow the effective replication policy and link state. The replica helper advertises operational history for `FULL_HISTORY`, latest only for `LATEST` and no latest value for `LOCAL_ONLY`. Live visibility requires an online link. Use the returned provenance, modes and notes. |

A capability describes a configured path. Check the query result for actual availability, coverage, quality, pagination and recording mode. In particular, a request for recorded or reconstructed history of an unrecorded local model field cannot substitute recent snapshots. See [source resolution](../apps/center/src/factorix/application/dashboards/sources.py), [replica capabilities](../apps/center/src/factorix/application/replication/adapters.py) and [model snapshot pruning](../apps/center/src/factorix/modules/models_engine.py).

#### 7. Runtime data flow (browser)

1. `POST /resolve` once for every binding of the document (re-run when a variable changes).
2. Latest: signal tokens → `subscribeSignals` (shared socket; the server sends the snapshot on
   subscribe); model fields → `GET /api/v1/data-models/{id}/latest` then `subscribeModels`. Freshness and
   quality are the server's verdict (`freshness`, `effective_status`, `quality`); missing quality is
   shown as unknown, never as GOOD.
3. History: bindings that need history are grouped by (time window, mode, resolution, max_points) and
   sent as `POST /api/v1/historian/query` with ≤ 20 tokens per request; identical requests are shared;
   obsolete requests are aborted; re-query cadence = `settings.refresh` (≥ 10 s). With `live_append`, live
   frames newer than the last point are appended (deduped by timestamp, cleared on `data_epoch` change
   or `telemetry_reset`), never joined across a gap.
4. Display transforms (`scale`, `offset`) and reductions run client-side on bounded data. A negative scale exchanges the roles of minimum and maximum. The same transform applies to bucket endpoints and plotted means.


#### 8. Document schema v2 (current; schema v1 stays readable)

`schema_version: 2` is accepted, validated and stored as-is; v1 documents keep working (a v1 draft is not rewritten).
Relative to §1-§7 above, v2 adds:

* a top-level `objects` array (canvas) of `CanvasObject`: `id`, `kind ∈ widget|symbol|shape|connector|group|label|image`,
  `geometry` (`x`, `y`, `w`, `h`, `rotation`, `z_index`), `locked`, `hidden`, `parent_id`, `symbol_ref`, `shape_kind`,
  `widget_id`, `text`, `style`, `bindings`, `property_bindings`, connector `from` / `to` / `route` / `points`,
  `action` (`kind ∈ none|inspect|trend|dashboard|page|live_data`, `dashboard_id`, `page`, `carry_variables`), the
  optional `custom_symbol_id` (only `kind: "image"`, must resolve in the same document and may not be combined with
  `style.image_data`), `display_binding_ids` (only `kind: "symbol"`, or `kind: "image"` with `custom_symbol_id`), and
  connector `anchor_geometry: "rotated"|null` — `application/dashboards/documents.py::CanvasObject`.
* a top-level `custom_symbols` list (v2, ≤ 24 definitions): `id` (`cs_…`), `name` (1-120 chars), `width`/`height`
  (1-512, must equal the PNG IHDR) and `image_data` (PNG data URL, ≤ 400 000 chars). SVG is never stored: the Studio
  validates a static SVG subset and rasterizes it to a transparent PNG in the browser before it reaches the API.
  Definitions are dashboard-scoped and instances reference them by id (the PNG is not copied per instance).
  `registry.check_png_image` also runs on the PNG signature and IHDR chunk.
* connector anchors created by the Studio use the reserved v2 port namespace `bbox_00`…`bbox_15` (16 points: the four
  corners plus the quarter, middle and three-quarter points of each side, clockwise from the top-left; index 0 is the
  top-left corner, 4 the top-right, 8 the bottom-right, 12 the bottom-left, 15 the upper point of the left edge). Bbox endpoints always resolve against the
  rotated box, may not target the same object, a connector, a widget proxy or a group, and a dangling bbox target keeps
  the `DANGLING_CONNECTOR` draft warning and blocks publish through completeness. Native symbol ports and saved
  `points` keep their previous geometry; a connector saved before this feature has no `anchor_geometry` and resolves
  native ports unrotated.
* `display_binding_ids` is presence-sensitive: **absent** means a legacy symbol keeps its single default readout,
  an **explicit `[]`** means no inline readout, and 1-3 unique ids of that object's own bindings select those readouts
  in order. The list survives save, publish, export/import, duplicate and template role remapping (only each binding
  `source` is remapped, binding ids do not change). Readouts and the `live_data` dialog show the latest subscribed value
  per source, not a replay of history; the same `useCanvasObjectData` path feeds dynamic properties.
* `live_data` is accepted only on `kind: "symbol"` and on `kind: "image"` with `custom_symbol_id`; the presence of
  `display_binding_ids` on any other kind is an error even when the list is empty.
* `settings.layout_mode: "grid" | "canvas"` (default `grid`) and `settings.canvas`: `width`, `height` (320-8192),
  `scale_mode ∈ fit|actual|fill`, `background`, `grid_size` (4-100), `snap` (`documents.py::SettingsV2`, `CanvasSettings`).
* per-widget and per-object `property_bindings` (≤ 16 per element): one target property plus a normal source, validated
  by `application/dashboards/properties.py`.
* the built-in symbol library used by `kind: "symbol"` objects: `GET /api/v1/dashboards/symbol-types` →
  `{schema_version:1, categories:[{id,label}], symbol_types:[…]}` (`application/dashboards/symbols.py`).
* template maintenance: `GET /dashboards/templates/{id}` and `PATCH /dashboards/templates/{id}` (`name?`,
  `description?`, `category?`, `dashboard_id?` — a `dashboard_id` refreshes the stored snapshot), plus
  `DELETE /dashboards/{id}?force=true` (delete in any state; without `force` the archive-first rule still applies).
* limits served with the registry (`registry.py`): `supported_schema_versions: [1, 2]`, `max_widgets=40`,
  `max_variables=10`, `max_bindings_per_document=400` (≤ 20 per canvas object), `max_canvas_objects=200`,
  `max_document_bytes=1_500_000` (v1) and `max_v2_document_bytes=2_000_000` (v2), `max_custom_symbols=24`,
  `max_custom_symbol_px=512`.

Unknown keys are still rejected, and the two validation levels are unchanged (structural on write, completeness +
resolution on publish). Documents written with the new v2 fields may be rejected by an older strict backend at
write/validation time, so a partial rollback of only one runtime after such a document exists is not supported; keep a
runtime that understands the new schema or restore the pre-feature revision through the supported path.

---

### Contract: quality, freshness, effective status and health

| | |
|---|---|
| Rule owner | `factorix/domain/signal_state.py` (`evaluate_signal_state`, `classify_freshness`, `canonical_stale_after_ms`) and `factorix/domain/health.py` |
| Single evaluator | the API process (v6_contracts Q2). Ingestion's commit-time status and the browser's fallback are not authoritative |
| Tests | `apps/center/tests/contracts/test_freshness_matrix.py` (one record through every evaluator), `apps/center/tests/unit/test_signal_state.py`, `test_live_freshness.py`, `test_connection_health_windowed.py` |

#### 1. Vocabulary

| Concept | Values | Where it comes from |
|---|---|---|
| **Source quality** (`quality` on the wire, `raw_quality` in the API) | `GOOD`, `UNCERTAIN`, `BAD` (+ `STALE` exists in `domain.quality.Quality` for the wire enum, never produced by acquisition) | the protocol read / decoder in acquisition |
| **Freshness** (`signal_state.Freshness`) | `FRESH`, `DELAYED`, `STALE`, `UNKNOWN`, `NO_DATA` | time since `last_acquired_at` + pipeline evidence |
| **Effective status** (`EffectiveStatus`) | `GOOD`, `UNCERTAIN`, `BAD`, `STALE`, `NO_DATA`, `DISABLED`, `PAUSED` | combination below; what the UI badges show |
| **Reason code** (`ReasonCode`) | `OK`, `DISABLED`, `NO_OBSERVATIONS`, `RAW_SOURCE_BAD`, `RAW_SOURCE_UNCERTAIN`, `NO_FRESH_ACQUISITION`, `UNVERIFIED_AFTER_RESTART`, `CONNECTION_OFFLINE` (produced when the connection is DEGRADED/OFFLINE, CT-12), `CONNECTION_PAUSED`, `NULL_VALUE`, `FIELD_MISSING`, `SOURCE_CLOCK_SKEW`, `DELIVERY_DELAYED`, `DELIVERY_STALLED` | |

`domain/quality.py` also defines a second `Freshness` (`FRESH/STALE/UNKNOWN`) and `freshness_status()`; both
have no caller and are **not** the rule (CT-11).

#### 2. Threshold

```
stale_after_ms = max(2 × interval_ms, 12 000)
interval_ms    = signal_definitions.expected_interval_ms  →  else acquisition_jobs.interval_ms (Q2)  →  else 1000
```

`canonical_stale_after_ms(None)` uses 1000 ms, so every evaluator that is not given the job interval
computes 12 s for a slow poll (CT-10).

#### 3. Freshness verdict (`classify_freshness`)

Inputs: `last_acquired_at` (newest acquisition time Center holds for the signal), `source_ok_at`
(`connections.last_success_at`, written by acquisition), `source_reported_at` (acquisition heartbeat time),
`delivered_at` (newest acquisition time Center received for the same connection).

1. `age = now - last_acquired_at`; `age ≤ stale_after` → **FRESH**.
2. Newer data of the same connection was delivered (`delivered_at - last_acquired_at > stale_after`) → **STALE** (`NO_FRESH_ACQUISITION`: this signal's source is silent).
3. No source evidence, evidence older than `stale_after + 15 s`, or acquisition itself has no successful read within `stale_after` → **STALE**.
4. `age > max(10 × stale_after, 300 s)` → **STALE** (`DELIVERY_STALLED`).
5. Otherwise → **DELAYED** (`DELIVERY_DELAYED`, `delivery_lag_ms = age`): the value is current at the source and in transit.

#### 4. Effective status (`evaluate_signal_state`, first match wins)

| # | Condition | effective_status | freshness | reason |
|---|---|---|---|---|
| 1 | binding disabled or resource archived | DISABLED | UNKNOWN | DISABLED |
| 1b | connection paused | PAUSED (last value kept) | UNKNOWN | CONNECTION_PAUSED |
| 2 | no observation | NO_DATA | NO_DATA | NO_OBSERVATIONS |
| 3 | value null, quality GOOD, field not nullable | BAD | age verdict | NULL_VALUE |
| 3b | source BAD | BAD | age verdict | raw reason or RAW_SOURCE_BAD |
| 4 | source UNCERTAIN | UNCERTAIN | age verdict | raw reason or RAW_SOURCE_UNCERTAIN |
| 5 | verdict STALE | STALE | STALE | verdict reason |
| 5b | restored from a checkpoint, not yet verified in this session | UNCERTAIN | UNKNOWN | UNVERIFIED_AFTER_RESTART |
| 5c | verdict DELAYED | **GOOD** | DELAYED | DELIVERY_DELAYED |
| 6 | otherwise | GOOD | FRESH | raw reason or OK |

A STALE / PAUSED / DELAYED signal keeps its last value (Q3, H1); only BAD / NO_DATA / DISABLED render "—".

#### 5. Who evaluates (today)

| Surface | Evaluator | Evidence | Interval fallback | Matrix row |
|---|---|---|---|---|
| REST latest / Data Models / models engine (provider path) | `TDengineLiveStateProvider.evaluate_signal` | `PipelineEvidence` | signal → job | `live_provider` ✔ |
| Push dispatch + 5 s hub sweep | `live_state.refresh_live_message` | `PipelineEvidence` | job (mapping) → payload | `push_refresh` ✔ |
| Ingestion NOTIFY v1 payload | `telemetry.latest_stream_payload` | none | signal → 1000 | `ingestion_commit` ✘ (re-evaluated at dispatch, so the browser is right; the PG/NOTIFY value is not) |
| Models engine PG fallback, `data_models.signal_states` without provider, `telemetry.latest_states` without provider | `evaluate_signal_state` | none | signal → 1000 | `models_engine_pg_fallback` ✘ |
| Historian source catalog badge | `historian_catalog._freshness` (WS-H) | none, no DELAYED | signal → 1000 | `historian_catalog` ✘ |
| Historian quality segments | `historian_service` gap threshold `canonical_stale_after_ms(1000)` (12 s constant) | none | constant | not in matrix (WS-H) |
| Browser safety net | `apps/web/src/lib/format.ts::serverStaleAfterMs` (used by `store/AppContext.tsx` and `pages/08_SignalsCatalog/SignalInspector.tsx`): the server's `stale_after_ms`, else the server minimum `SERVER_MIN_STALE_AFTER_MS = 12000`; the browser never derives it from the interval | — | 1000 | not in matrix (TS) |

✘ = disagrees with the reference for at least one scenario (`xfail(strict)` cells, CT-10). Target: one
`FreshnessService.evaluate(record, evidence, now)` for every surface (Phase C1).

##### 5b. Since R2-E C1 (ARCH-C): one evaluator

`application/live/freshness_service.py::FreshnessService` is the only caller of `evaluate_signal_state` /
`classify_freshness` for live surfaces. It resolves the interval (signal `expected_interval_ms` → acquisition
job `interval_ms` → API mapping → 1000 ms only when nothing is known), passes the API `PipelineEvidence`
(source_ok / reported / delivered) and the connection health (CT-12 `CONNECTION_OFFLINE`).

| Surface | Call | Matrix row |
|---|---|---|
| REST latest (cache) / Data Models / models engine (cache) | `TDengineLiveStateProvider.evaluate_signal(..., connection_id, job_interval_ms)` → `FreshnessService.evaluate` | `live_provider` ✔ |
| REST latest without cache, Data Models PG fallback | `FreshnessService.evaluate` / `evaluate_latest_row` (SQL adds `connection_id`, `job_interval_ms`) | `latest_row_pg_fallback` ✔ |
| Models engine PG fallback | `models_engine.sample_from_latest(row, freshness=...)` | `models_engine_pg_fallback` ✔ |
| Push dispatch + 5 s sweep | `Hub.refresher = FreshnessService(evidence).refresh_message` | `push_refresh` ✔ |
| Ingestion v1 payload | `latest_stream_payload(..., job_interval_ms)` (no evidence in that process: provisional, re-evaluated at dispatch) | `ingestion_commit` ✔ (as delivered) + `test_ingestion_raw_payload_agrees_without_evidence` |
| Historian catalog badge | `historian_catalog._freshness` → `FreshnessService.classify` (`NO_DATA/FRESH/DELAYED/STALE`) | `historian_catalog` ✔ |
| Historian quality segments / gap threshold | `FreshnessService.stale_after_ms(signal, expected)` (job interval via the evidence mapping) | — |
| Historian latest (`/historian/latest`) | additive `effective_status`, `freshness`, `stale_after_ms` | — |
| Signals list | additive `stale_after_ms` per signal (job-interval fallback) | — |
| Collector status `/api/v1/edges` | `FreshnessService.delayed_connections()`: a delivery stall → `effective_health=DEGRADED`, diagnostic "Data delayed N s …", `delayed_connections` (R2-02) | `test_collector_status_degrades_during_a_delivery_stall` |
| Browser | renders the server verdict; `serverStaleAfterMs()` (no interval math); `displayFreshness()` shows an expired FRESH verdict as DELAYED until the next server verdict; Overview "Data delayed", "N delayed" in signal summaries; counts wait for the first latest read (R2-18) | TS |


#### 6. Health definitions

* **Process liveness**: heartbeat age ≤ 15 s (`heartbeat_fresh`) — see `runtime-status` (Phần III).
* **Collector status** (`/api/v1/edges`, acquisition mode): `OFFLINE` (stale heartbeat) | `DEGRADED` (the row
  says DEGRADED) | `ONLINE`; `delivery_lag_ms` = worst connection lag from `PipelineEvidence`.
* **Connection health** (stored): `HEALTHY | DEGRADED | UNKNOWN` (+ status `PAUSED`/`ARCHIVED`); transitions
  in `collector-report` (Phần III). **Effective connection health** (`effective_connection_health`): `ARCHIVED`,
  `PAUSED`, `IDLE` (no active bindings — never DEGRADED), `UNKNOWN` (collector not online or no evidence),
  else the stored value.
* **"No data" rule** (Center sweep): bound connection, collector online, no job running for it, no
  `last_success_at` advance for `max(3 × interval, 30 s)` → DEGRADED "No samples received for N s."
* **Overview pills**: `collector_status` (NONE / ONLINE / DEGRADED / NOT_ENROLLED / OFFLINE) and
  `data_collection_status` (NOT_CONFIGURED / PAUSED / IDLE / DEGRADED / PENDING / HEALTHY) in `domain/health.py`.
* **Health dimensions on a latest row** (`compute_health_dimensions`): `source_health`, `connection_health`,
  `broker_health`, `storage_health` — broker from `collector_runtime_status.broker_ok`, storage from the
  ingestion row's `queues_json.tdengine_ok`.


---

### Installation & Role Capabilities Contract (Phase 1)

#### Singleton Profile (`installation_profile`)

PostgreSQL stores exactly one row (`singleton_id = 1 CHECK (singleton_id = 1)`):
- `installation_id UUID NOT NULL UNIQUE`: permanent node UUID distinct from `tenant_id`.
- `role TEXT NOT NULL CHECK (role IN ('EDGE', 'CENTER'))`: immutable after setup.
- `display_name TEXT NOT NULL`: trimmed, 1–100 printable characters, no control chars.
- `timezone TEXT NOT NULL DEFAULT 'UTC'`: validated IANA `ZoneInfo` identifier.
- `advertised_endpoint TEXT NULL`: optional `https://host[:port][/path]` URL without credentials, query, or fragment.
- `tls_fingerprint TEXT NULL`: lowercase hex SHA-256 of `{data_dir}/tls/server.crt`.
- `version INTEGER NOT NULL DEFAULT 1`: optimistic lock counter for `PATCH /api/v1/installation/settings`.

Migration `0016_installation_profile` automatically backfills upgraded initialized nodes (`EXISTS (SELECT 1 FROM admin_accounts WHERE disabled_at IS NULL)`) as `EDGE` once and drops retired legacy tables (`edge_enrollment_tokens`, `deployment_events`, `configuration_releases`, `configuration_drafts`, `edge_nodes`). Fresh empty databases remain uninitialized (`setup_required = true`).

#### Role Capabilities (`capabilities_for_role(role)`)

| Capability | EDGE | CENTER |
|---|---|---|
| `can_collect_ot` | `true` | `false` |
| `can_manage_local_resources` | `true` | `false` |
| `can_pair_as_edge` | `true` | `false` |
| `can_manage_fleet` | `false` | `true` |
| `can_manage_enterprise_resources` | `false` | `true` |
| `can_execute_owned_models` | `true` | `true` |
| `can_manage_local_storage` | `true` | `true` |
| `can_view_mirrors` | `false` | `true` |

Denied routes fail closed with HTTP `403` and `error.code = "ROLE_NOT_SUPPORTED"` and emit a secret-free `CAPABILITY_DENIED` audit event.

#### HTTP Endpoints

- `GET /api/v1/installation`
  - Unauthenticated: `{ "initialized": boolean, "setup_required": boolean }`
  - Authenticated (`fx_session` cookie): `{ "initialized": true, "setup_required": false, "installation_id", "role", "display_name", "timezone", "advertised_endpoint", "tls_fingerprint", "schema_version", "version", "initialized_at", "updated_at", "capabilities": {...} }`
- `POST /api/v1/installation/setup` (`201`, gated by `X-Bootstrap-Token` when configured)
  - Body: `{ "role", "display_name", "timezone", "advertised_endpoint?", "idempotency_key?", "admin": { "login", "email", "password", "full_name", "locale" } }`
  - Atomically runs under `pg_advisory_xact_lock` + `SET LOCAL synchronous_commit = on`: bootstraps admin + inserts singleton profile + ensures `{data_dir}/tls/server.{crt,key}`.
  - Retrying with the exact same `idempotency_key` and content hash returns the existing profile (`201` idempotent). Conflicting re-setup returns `409 ALREADY_INITIALIZED`.
- `PATCH /api/v1/installation/settings` (authenticated admin + CSRF)
  - Body (`extra="forbid"`, `role` & `installation_id` rejected with `422`): `{ "expected_version", "display_name?", "timezone?", "advertised_endpoint?" }`
  - Stale `expected_version` returns `409 VERSION_CONFLICT`.

#### Listeners & Role-Aware Supervision

- Local UI stays reachable on HTTP `:8080`.
- Per-installation ECDSA P-256 self-signed certificate is provisioned under `{data_dir}/tls/` (`server.crt`, `server.key`, `fingerprint.sha256`) and served over HTTPS `:8443` for LAN pairing and replication.
- `infrastructure/docker/entrypoint.sh` starts `factorix_acquisition` and `factorix.ingestion` **only** after `installation_profile.role = 'EDGE'` is persisted. `CENTER` keeps local OT workers disabled, and `/health/ready` checks local OT worker heartbeats only in `EDGE` mode.


---

### Contract: HTTP used between processes

| | |
|---|---|
| Summary | In acquisition mode (the appliance default) the FactoriX processes **do not call each other over HTTP**. |
| Tests | `apps/center/tests/contracts/test_route_table.py` (route snapshot `golden/routes.txt`), `apps/center/tests/unit/test_safety_guards.py` |

#### 1. Inventory (verified by grep of `apps/*/src` and the live appliance access log, 2026-11-18)

| Caller | Callee | Endpoint | Mode | Purpose |
|---|---|---|---|---|
| API health loop, every 30 s (`application/health/broker_depth.py` → `platform/broker.py::probe_broker_health`, B-11) | RabbitMQ management (`FACTORIX_RABBITMQ_MGMT_URL`, compose default `http://factorix-rabbitmq:15672`) | `GET /api/queues/{vhost}/{queue}` for ingest, live and DLQ queues (after AMQP passive declares); basic auth from the AMQP URL; 3 s timeout per call, 12 s per probe | acquisition | read-only queue depth / unacked / DLQ / oldest age for `/health/ready?verbose=1` and `/api/v1/edges` (`broker`). Queue depth for the acquisition replay pump still comes from AMQP passive declares (`RabbitMQPublisher.queue_depths`) |
| API, ingestion | TDengine taosAdapter (`FACTORIX_TDENGINE_DSN`, `ws://…:6041`) | WebSocket SQL (`taos-ws-py`) | acquisition | telemetry write/read (not HTTP REST) |
| `run-appliance.ps1` / operators / load balancers | API | `GET /health/live` → `{"status":"live"}`; `GET /health/ready` → `{"status":"ready"}` or 503 `ACQUISITION_DOWN` / `INGESTION_DOWN` (acquisition mode) / `EDGE_DOWN` (edge mode); `?verbose=1` adds `processes[]`, `broker` and `notify_bridge` (also inside the 503 error body) | both | liveness / readiness |
| ~~`factorix_edge` daemon (`apps/edge`)~~ | — | **Removed** in `241892e` together with `/api/v1/edge-sync/*`: one role-aware runtime runs acquisition locally, no HTTP between processes | — | retired |
| acquisition HTTP connector | external OT sources | per connection | acquisition | data acquisition (not internal) |

The live appliance (acquisition mode) logged 2 425 `/api/v1/…` requests in the 6 h before
this check and **0** requests to `/api/v1/edge-sync/*`.

#### 2. Legacy Edge API in acquisition mode (A4(b))

Since P0.03 the legacy Edge API is **permanently retired**: every `/api/v1/edge-sync/*` route answers **410 Gone**
with `{"error":{"code":"EDGE_SYNC_DISABLED",…}}` in **every** mode, before any database session is opened and
before body validation (`transport/http/routers/edge_legacy.py::_legacy_edge_sync_enabled`). There is no `edge` mode to
fall back to: `apps/edge` and `modules/edge_sync.py` are gone and `FACTORIX_COLLECTOR_MODE=edge` only logs a
deprecation warning (`infrastructure/docker/entrypoint.sh`). Reason: `GET /edge-sync/secrets/{id}` returned a
**decrypted** connection secret to any valid Edge bearer token. The route table keeps these paths only until the
router itself is deleted; `POST /api/v1/admin/revert-to-zero` answers `410 ENDPOINT_GONE` for the same reason.

`FACTORIX_COLLECTOR_MODE` defaults to `acquisition` in the image (`Dockerfile`, A4(a)), in `docker-compose.yml`
(`${FACTORIX_COLLECTOR_MODE:-acquisition}`), in `infrastructure/docker/entrypoint.sh`
(`MODE="${FACTORIX_COLLECTOR_MODE:-acquisition}"`) and in `Settings.collector_mode = "acquisition"`
(`platform/settings.py`). `FACTORIX_COLLECTOR_MODE=edge` is still accepted but only logs a deprecation warning and
enables nothing (CT-14).

#### 3. Browser-facing REST

Not an inter-process contract, but locked by the route snapshot: **301** (method, path) pairs in `apps/center/tests/contracts/golden/routes.txt` at `5bb8200`.
Error body for every `AppError`: `{"error":{"code","message","field_errors","correlation_id","retryable"}}`.
Known shape defect: CT-01 (`GET /api/v1/storage/operations` registered twice).


---

### Contract: browser push (`WS /stream`)

| | |
|---|---|
| Producer | API process: `transport/hub.py::Hub` fed by the NOTIFY bridge and by in-process after-commit events (`modules/common.queue_stream_event`) |
| Consumer | web `lib/liveStream.ts`, `store/AppContext.tsx` |
| Auth | session cookie; same-origin check (`hub.origin_allowed`) |
| Tests | `apps/center/tests/contracts/test_response_shapes.py`, `apps/center/tests/unit/test_live_freshness.py` |

#### Client → server

`{"op":"subscribe","signal_ids":[…≤5000],"mode":"add"?}` · `{"op":"subscribe_models","group_ids":[…≤500]}` ·
`{"op":"subscribe_health"}` · `{"op":"ping"}`.

#### Server → client frames (`type`)

| type | Shape | Notes |
|---|---|---|
| `latest` | `type, signal_id, value, quality, effective_status, reason_code, received_time, source_time` + optional `evaluated_at, stale_after_ms, freshness, delivery_lag_ms, connection_id, data_epoch, last_acquired_at, last_value_changed_at, source_health, connection_health, broker_health, storage_health` (`transport/ws/stream.py::_latest_message`) | re-evaluated at dispatch and on the 5 s sweep (`refresh_live_message` adds `age_ms`); only transitions are pushed by the sweep |
| `batch` | `{"type":"batch","messages":[…]}` | several pending frames flushed together |
| `health` | `{type:"health",entity:"connection",id,health,effective_health,last_error,last_success_at}` | coalesced per (entity, id) |
| `heartbeat` | `{type:"heartbeat",seq,server_time,pipeline?:{connection_id:{source_ok_at,delivered_at,delivery_lag_ms}}}` every 5 s | client treats > 15 s without any frame as "push not live" and polls REST |
| `resync` | `{type:"resync",reason}` | after the NOTIFY bridge reconnects: refetch |
| `model_body`, `model_event` | payload of the Data Model engine, routed by `group_id` | `model_body` coalesced per group |
| `telemetry_reset` | sent by the reset saga | client clears its live cache |
| `subscribed`, `subscribed_models`, `subscribed_health`, `pong`, `error` | control replies (`subscribed` carries `count, rejected, heartbeat_s`) | |

Coalescing (`hub.coalesce_key`): newest `latest` per signal, newest `model_body` per group, newest `health`
per entity, one `heartbeat`; `model_event` is never coalesced; when a socket buffer exceeds 5000 pending
frames the oldest is dropped (counted).

Rules: new fields are additive; the browser must ignore unknown `type`s and keys; `freshness` is
authoritative when present (`freshness` (Phần III)).


---

### Contract: PostgreSQL LISTEN/NOTIFY channels

| | |
|---|---|
| Transport | `SELECT pg_notify(channel, payload)` inside the producing transaction (delivered on COMMIT only); payload JSON text < 8000 bytes (PostgreSQL limit) |
| Delivery | at-most-once, no replay. Every listener therefore also **polls** (acquisition config every 10 s, ingestion catalog every 30 s / epoch every 2 s, API live state from PG) and wakes all loops on (re)connect; the API bridge sends a `resync` frame to every browser after a reconnect |
| Tests | `apps/center/tests/contracts/test_notify_payloads.py` (`test_channel_registry_matches_code` scans the source for producers/listeners) |

There are exactly **five** channels. (ADR-006 used to list `factorix_reset_fence`; no code emits or
listens to it — CT-17, ADR corrected.)

| Channel | Producers (module) | Listeners | Payload | Listener semantics |
|---|---|---|---|---|
| `factorix_config_changed` | `application/collector/config_notify.py::notify_config_changed` (collector connections / signals / formulas); `storage_designs` (×4); storage object pause / resume / retire (`transport/http/routers/storage/td_objects.py::_lifecycle`, H7); `application/reset/telemetry_reset.py` (R1, R5); `transport/http/routers/connections.py` `POST /api/v1/jobs` (×2) | acquisition `PgNotifyListener` (wake-up only, payload ignored); ingestion `_on_pg_notify`; API `notify_bridge` (pushes `catalog_changed` to the browser) | `{"tenant_id": "<uuid>"}`; storage designs add `kind, design_id, version`; reset sends the epoch payload below | acquisition: re-read the whole snapshot (`config-revision` (Phần III)); ingestion: invalidate that tenant's catalog (payload without a valid `tenant_id` → invalidate all tenants) |
| `factorix_epoch_changed` | `telemetry_reset` (R1 `RESETTING`, R5 `ACTIVE`) | acquisition (wake-up epoch + config loops); ingestion (invalidate catalog + recording state + dedup LRU of the tenant); API bridge (fence the live cache) | `{"tenant_id","previous_epoch","active_epoch","new_epoch","lifecycle_state","operation_id","kind"}` — `active_epoch == new_epoch` (two names, both kept for compatibility) | API reads `active_epoch` (falls back to `new_epoch`). Ingestion ignores the number and fences its own live provider at `cached_epoch + 1` (CT-06); its catalog reload (≤ 2 s) restores the real epoch |
| `factorix_stream_events` | ingestion `commit_batch_metadata` | API `_pg_notify_bridge_loop` | **v1** (default): `{"events":[event,…]}`; **v2** (`FACTORIX_NOTIFY_FORMAT=v2`): `{"v":2,"kind":"latest_ids",…}` | see §1 / §2 |
| `factorix_health_changed` | `application/health/health_service.py` (only when `health` or `last_error` changed; the acquisition report and the Center sweep both go through it); ingestion `application/ingestion/notify.py` (connection recovered) | API bridge | `{"tenant_id","event":{type:"health",entity:"connection",id,health,effective_health,last_error,last_success_at}}` | parsed to `{kind:"health",tenant_id,payload:event}`; `last_success_at` also feeds `PipelineEvidence.note_source` |
| `factorix_commissioning` | `collect` (capture request, commission/test request) | acquisition (wake the commands loop, payload ignored; it claims `PENDING` rows with `FOR NO KEY UPDATE SKIP LOCKED`) | `{"job_id","connection_id"}` | — |

#### 1. `factorix_stream_events` v1 (kill switch `FACTORIX_NOTIFY_FORMAT=v1` since ARCH-C)

```
{"events":[{"kind":"latest","tenant_id","signal_id","resource_id","value_type","unit","event_uid",
            "source_sequence","config_revision","origin",
            "payload":{"type":"latest","signal_id","value","quality","effective_status","reason_code",
                       "received_time","source_time","evaluated_at","stale_after_ms","data_epoch",
                       "last_acquired_at","last_value_changed_at"}}, …]}
```

* Packed by `application/ingestion/notify.py::_emit_chunked_notify`: ≤ 64 events and ≤ 7800 bytes per NOTIFY, order kept.
  An event whose encoding alone exceeds 7900 bytes is sent without `payload.value` (the value stays
  readable through REST).
* Only signals whose `latest_signal_state` row actually advanced in the committed transaction are sent.
* `payload.effective_status` is computed at commit time **without** pipeline evidence and is not trusted for
  freshness: the API re-evaluates at dispatch (`live_state.refresh_live_message`, see `freshness` (Phần III)).
* Consumer: `hub.parse_pg_notify_events` keeps items that have `kind` and `tenant_id`; the bridge seeds the
  API live cache from `latest` items (`_seed_live_cache`, CT-02), notes health evidence and dispatches.

#### 2. `factorix_stream_events` v2 (`latest_ids`)

```
{"v":2,"kind":"latest_ids","tenant_id":"<uuid>","max_acquired_at":"<iso ms>","connection_ids":[≤32],"signal_ids":[…]}
```

* Built by `application/ingestion/notify.py::_latest_ids_payloads`, each payload < 7800 bytes (~190 ids), as many NOTIFYs
  as needed; `connection_ids` is capped at 32 per payload; `max_acquired_at` / `connection_ids` are optional.
* Center Live apply and history materialization add the optional boolean `replica: true` for mapped IDs.
  These notifications use the same v2 channel and chunk budget. Coalescing separates tenants and replica
  reads. The bridge checks current mirror grants via `load_replica_latest_states` before delivery and
  never re-exports a mirror. Absent or false selects the existing general reader. Older readers ignore
  the extra property. The marker conveys no authorization.
* The bridge recognises v2 by its `v`/`kind` markers (`factorix_core.contracts.notify.parse_stream_events`,
  CT-04 fixed), notes delivery evidence for the listed connections, coalesces bursts by tenant and reader and reads the
  rows itself (general reader `telemetry.latest_states`, 200 ids per query), **seeds the API live cache from those rows**
  (CT-03 fixed) and dispatches. **v2 is the default since ARCH-C** (bench 336 × 30: 11 NOTIFYs / 72 KB instead
  of 178 / 1.26 MB).
* A v2 payload is never mistaken for v1 (`parse_pg_notify_events` returns `[]` for it).

#### 3. Rules

* Channel names are frozen (they are runtime resources, like queue names).
* Every new payload carries `"v": N` and `"kind"`; listeners must ignore unknown kinds and unknown keys,
  and must survive malformed JSON (all current listeners do).
* A payload must be built with `json.dumps`, never by string formatting (`app.py` `POST /api/v1/jobs` still
  uses an f-string; harmless for a UUID, but it is the pattern to remove in Phase C6).

#### Known discrepancies

CT-02, CT-03, CT-04, CT-05 (ingestion edge mode emits each health event on two channels; the bridge
listens to both, so the browser may receive it twice), CT-06, CT-17 — see README.

#### Typed contract (R2-E C6, ARCH-C)

`apps/shared/src/factorix_core/contracts/notify.py`: `Channel` (the five channel names), `ConfigChanged`,
`EpochChanged` (reads `active_epoch` or `new_epoch`), `CommissioningRequested`, `HealthChanged`, `StreamEventsV1`,
`LatestIdsV2` (`to_payloads()` = the exact bytes ingestion sent before), `parse_*`. Unversioned payloads are v1;
unknown versions/kinds are ignored. CT-05 fixed: ingestion health events go on `factorix_health_changed` only.
CT-06 fixed: ingestion fences at the payload epoch.


---

### Contract: telemetry wire format on RabbitMQ (`obs-batch`)

| | |
|---|---|
| Producer | acquisition `ObservationPublisher` → `platform/broker.py::RabbitMQPublisher` (also the SQLite spool replay) |
| Consumer | ingestion `application/ingestion/worker.py::IngestionWorker` (two lanes) |
| Code | `domain/canonical.py` (`CanonicalObservation`, `encode_observation_batch`, `decode_observation_batch`), `platform/broker.py` (`build_envelopes`, `_batch_envelope`, `_single_envelope`, `declare_telemetry_topology`) |
| Versions | observation `schema_version = 1` (`CANONICAL_SCHEMA_VERSION`); envelope `envelope_version = 2` (`OBS_BATCH_ENVELOPE_VERSION`) |
| Tests | `apps/center/tests/contracts/test_obs_batch_golden.py` (golden bytes in `apps/center/tests/contracts/golden/`) |

#### 1. Topology (declared by **both** publisher and consumer, same function)

| Object | Name (default) | Type / arguments |
|---|---|---|
| ingress exchange | `factorix.telemetry.ingress` | **topic**, durable |
| live queue | `factorix.telemetry.live.q` (unless `FACTORIX_RABBITMQ_LIVE_QUEUE` is set: derived from the ingest queue name, `*.ingest.q*` → `*.live.q*`, so every topology has its own live queue) | quorum; bound `telemetry.live.v1.*`; `x-overflow=reject-publish`, `x-max-length-bytes=256 MiB`, `x-delivery-limit=5`, DLX at-least-once |
| replay ("legacy") queue | `factorix.telemetry.ingest.q` | quorum; bound `telemetry.v1.*`; same arguments with `x-max-length-bytes=512 MiB` |
| DLX / DLQ | `factorix.telemetry.dlx` (direct) → `factorix.telemetry.dlq` | quorum, routing key `dlq`, `reject-publish`, 256 MiB |

Changing any queue argument of an existing queue makes the declare fail with `PRECONDITION_FAILED`: queue
arguments are **frozen** (ADR-018). See CT-08: acquisition builds its `BrokerConfig` from its own env
subset (`FACTORIX_RABBITMQ_{URL,MGMT_URL,EXCHANGE,QUEUE,DLX,DLQ,CONFIRM_TIMEOUT_S,PUBLISHER_MAX_INFLIGHT}`), so
`FACTORIX_RABBITMQ_MAX_LENGTH_BYTES` / `..._DELIVERY_LIMIT` set for the API/ingestion `Settings` are not
seen by acquisition, which declares the same queues with the dataclass defaults.

**Since R2-E C9 (ARCH-C), one owner:** the ingestion consumer declares the topology. Acquisition builds
`BrokerConfig.from_settings(BrokerSettings(), declare_topology=False)` — the same `FACTORIX_RABBITMQ_*` section
(`platform/settings.py::BrokerSettings`, inherited by `Settings`, CT-09) — and its publisher only runs a
**passive** declare of the ingress exchange (`broker.passive_ingress_exchange`). Until ingestion has declared
the topology the publisher can report "RabbitMQ topology is not provisioned yet". Check the spool and rejection counters before assuming all samples survived.

**Flow control on the current acquisition path.** The [publisher](../apps/acquisition/src/factorix_acquisition/publisher.py) admits a batch under one deadline (`FACTORIX_PUBLISH_ADMISSION_WAIT_S`, default 2 seconds). In-flight observations retain their RAM slots until the attempt settles. If capacity never returns, the unaccepted suffix increments `gap_rejected`. The queue limit bounds the observation count, not total process memory. A process crash can lose unconfirmed observations still held only in RAM.

* A live queue rejection restores the unconfirmed observations to RAM and paces retries with a delay from 50 ms to 2 seconds. A replay rejection pauses its own lane and schedules a one-row probe. Recovery can proceed even when no new sample arrives. See [replay control](../apps/acquisition/src/factorix_acquisition/replay.py).
* A broker outage can send observations to the bounded [SQLite spool](../apps/acquisition/src/factorix_acquisition/spool.py). Pending rows can expire under the configured age policy. A full spool rejects a spill and preserves pending rows. Consumer pressure by itself does not mark the pending replay rows DEAD.
* During shutdown, the publisher stops admission and shares the broker-send budget across retries and waits. Persisting remaining rows and closing resources can take longer than that budget. Confirmations can be lost after the broker accepted a message. Deduplicate replay by event identity and verify any rejected or expired rows separately.

#### 2. Routing (lane decision at publish time)

`age = now - acquired_at`; `0 <= age <= 12 s` (`BrokerConfig.freshness_window_s`, publisher
`DEFAULT_FRESHNESS_WINDOW_S`) → routing key `telemetry.live.v1.<tenant hex>` (live lane), otherwise
`telemetry.v1.<tenant hex>` (replay lane, called `legacy` in code and metrics). Ingestion derives the lane
from the queue it consumed (or, for the single-consumer path, from the routing-key prefix).

#### 3. Message framing

##### v2 batch envelope (default, `FACTORIX_PUBLISH_ENVELOPE=batch`)

* `content_type = application/vnd.factorix.obs-batch+json`, persistent, `mandatory=True`, publisher confirms.
* `message_id = fxb-<32 hex>` (= `batch_id`).
* headers: `x-envelope: obs-batch.v2`, `x-tenant-id`, `x-data-epoch` (epoch of the first item), `x-observation-count`.
* body (compact JSON, UTF-8, key order fixed — the first 30 bytes are `{"schema":"factorix.obs-batch"`, which
  ingestion uses to recognise a header-less envelope re-published from the DLQ):

```json
{"schema":"factorix.obs-batch","envelope_version":2,"batch_id":"fxb-…","tenant_id":"<uuid>",
 "created_at":"<ISO-8601 UTC, Z>","count":N,"observations":[<v1 observation, compact>, …]}
```

* One envelope = one tenant × one lane, ≤ `FACTORIX_PUBLISH_BATCH_MAX_OBS` (500) items and
  ≤ `FACTORIX_PUBLISH_BATCH_MAX_BYTES` (192 KiB). The consumer accepts ≤ 5000 items and ≤ 4 MiB
  (`MAX_BATCH_ITEMS`, `MAX_BATCH_MESSAGE_BYTES`); bigger → quarantine + DEAD_LETTER.
* Shell validation only (`decode_observation_batch`): wrong `schema` / empty list / `count` mismatch →
  `INVALID_BATCH`; `envelope_version != 2` → `UNSUPPORTED_ENVELOPE_VERSION`. Items are validated one by one;
  a bad item is quarantined and never poisons its neighbours.
* Both encoders (`encode_observation_batch` and the publisher's pre-encoded splice) produce the same item
  encoding (`to_compact_dict`: null members and `keepalive=false` omitted). `created_at` formatting differs
  slightly (`_fmt_utc_us` vs `isoformat()`); consumers must parse it as ISO-8601, not compare strings.

##### v1 single observation (kill switch `FACTORIX_PUBLISH_ENVELOPE=single`, spool backlog)

* `content_type = application/json`, `message_id = event_uid`, body = `CanonicalObservation.to_json_bytes()`
  (all members, nulls included).
* headers: `x-schema-version`, `x-data-epoch`, `x-config-revision`, `x-tenant-id`, `x-signal-id`, `x-value-type`,
  `x-source-sequence` (when present). Ingestion limit 256 KiB per v1 message.

#### 4. Observation (schema_version 1)

Keys, in wire order: `schema_version, data_epoch, config_revision, event_uid, tenant_id, site_id,
connection_id, acquisition_job_id, source_field_id, signal_id, resource_id, source_time, acquired_at,
ingested_at, value_type, value, unit, quality, quality_reason, origin, provenance, correlation_id,
source_sequence, keepalive`.

* `event_uid = "fx-<epoch>-" + sha256("1|epoch|tenant|connection|source_field|signal|acquired_us|seq")[:32]`
  (`derive_event_uid`) — the idempotency key end to end. For the [MQTT receipt profile](#mqtt-structured-event-receipts),
  the final UID input uses `ce:<event digest hex>:<config revision>:<seq>` to distinguish events across sequence resets.
  The wire field `source_sequence` stays numeric.
* `value_type ∈ {bool,int64,float64,string,enum,json}`; `quality ∈ {GOOD,UNCERTAIN,BAD,STALE}`;
  `origin ∈ {LIVE,REPLAYED,MANUAL,TEST,DERIVED,CALCULATED}`; times are UTC ISO-8601 with microseconds and `Z`.
* `provenance` is credential-free (URL user-info and secret-looking keys redacted at construction).
* `data_epoch >= 1`, `config_revision >= 1`. Items of an older epoch are fenced (dropped) by ingestion.

#### 5. Compatibility rule in force

The consumer accepts N (v2 envelope) and N-1 (v1 single); the publisher can be switched back to v1 by env.
Anything that changes the meaning of a v1 observation key needs `schema_version = 2` and a release in which
ingestion accepts both (ADR-018).

#### Known discrepancies

CT-08 (queue arguments from two config sources), CT-09 (`from_settings` reads undeclared settings — the env
vars `FACTORIX_RABBITMQ_LIVE_QUEUE`, `..._BINDING_PATTERN`, `..._LIVE_BINDING_PATTERN`,
`..._LIVE_MAX_LENGTH_BYTES`, `..._FRESHNESS_WINDOW_S` are silently ignored), CT-15 (test stack versions).


---

### Pairing, Trust & Fleet Contract (Phase 2)

#### Reading an Edge card on Center

**Last seen** is the heartbeat. **Latest visible sample** describes live signal freshness.
**Last sync** can include catalog work. **Last history write** is the Center apply timestamp
assigned to the latest confirmed replicated history batch for this Edge, in the profile time zone.
Backfill counts even when the samples are old. A write says nothing about completeness,
the age of the newest observation or the current availability of the time-series database.

The list and detail GET routes under `/api/v1/fleet/edges` return `last_history_applied_at`
as an ISO timestamp or null. Center stores one private receipt reference per Edge with the
existing materializer transaction. It verifies the retained APPLIED receipt, TDengine acknowledgement,
journal row, mapping, source epoch, stream generation and current read scope. A model field
recording requires access to that field. A checkpoint alone cannot establish a write.
**Not confirmed** includes upgrades awaiting a fresh batch, ambiguous generations,
missing evidence and lost read access. The card never falls back to an earlier accessible
sample when the latest batch's evidence is unavailable. Revoked peers show no write time.

#### Tables (`0017_fleet_trust_and_pairing`)
- `fleet_installations`: unique `(tenant_id, origin_installation_id)`; distinct `id` vs `origin_installation_id`; tracks `enrollment_state`, `link_status`, `runtime_health`, `sync_state`, `desired_paused`, `desired_policy_revision`, `applied_policy_revision`, `last_seen_at`, `last_successful_sync_at`.
- `peer_trust`: sensitive table (blocked from `factorix_explorer_ro`); stores SHA-256 `token_hash` on Center (`CENTER_TO_EDGE`) and Fernet-encrypted `encrypted_token` on Edge (`EDGE_TO_CENTER`), enforcing at most one active `EDGE_TO_CENTER` binding via partial unique index.
- `pairing_sessions`: sensitive table; stores only `hash_token(pairing_code)`, 10-min TTL, max 5 failed attempts (`429 PAIRING_LOCKED`), atomic reservation before network calls.
- `edge_mounts`: one active mount per paired Edge under a Center-owned parent (`UNBOUND | ACTIVE | SCOPE_CONFLICT | DETACHED`).

#### Security & Handshake
- Endpoint validator enforces strict `host[:port]` and `https://` parsing, blocks link-local/metadata/multicast/unspecified/loopback (unless `FACTORIX_ALLOW_LOOPBACK_PEERS=1`), honors `FACTORIX_MANAGEMENT_NETWORKS`, pins resolved IP, disables redirects, bounds timeouts, and verifies the peer X.509 SHA-256 certificate fingerprint BEFORE sending pairing codes or Bearer tokens (`TLS_FINGERPRINT_MISMATCH`).
- Human routes (`GET/POST/PATCH /api/v1/fleet/*`, `/api/v1/sync/*`) require admin cookie + CSRF and role capabilities (`can_manage_fleet` / `can_pair_as_edge`).
- Machine routes (`/api/v1/replication/*`) require TLS (`:8443`) and scoped `Authorization: Bearer <token>` on `peer_trust`; cookies are never accepted.


---

### Durable Replication Engine Contract (Phase 4)

#### Schema (`0019_replication_engine`)
- `sync_policies` & `sync_policy_status`: desired vs applied policy revision tracking (`LOCAL_ONLY`, `LATEST`, `FULL_HISTORY`), deterministic precedence (`local_deny > field > signal/model > closest resource ancestor > matching Edge rule > Edge default`).
- `replication_outbox`: distinct `PREPARED` -> `READY` -> `IN_FLIGHT` -> `RECEIPTED` -> `ACKED` (or `REPAIR`/`GAP`/`QUARANTINED`/`FENCED`). Sequence allocated monotonically via `replication_checkpoints.next_send_seq` under `SET LOCAL synchronous_commit = on`.
- `replication_inbox`: durable Center receiver queue enforcing semantic identity `(tenant_id, origin_installation_id, stream_kind, event_key)` and rejecting hash mismatches with `IDENTITY_CONFLICT`.
- `replica_latest`, `replica_history_records`, `replica_source_capabilities`: monotonic latest state (compare epoch, event time and sequence for tied timestamps), durable replica historical store + optional `fx_rep_{tenant}` TDengine writes, and per-source coverage capabilities.
- `replication_backfill_jobs` & `replication_gap_ranges`: idempotent keyset-paged backfill (`(event_time, event_uid)`) and capacity/epoch gap ledgers.

#### Guarantees
- **No WAN awaits inside ingestion/model capture:** `persist.py` & `models_engine.py` append locally inside the PG boundary; `run_edge_sender_cycle` sends bounded `<=500` record / `<=1 MiB` batches with pre-committed leases.
- **Receipt vs Applied ACK:** `POST /api/v1/replication/ingest/batch` marks `RECEIPTED` only; `ACKED` occurs only after Center materializer marks `APPLIED`.
- **Fair Scheduling:** Sender reserves dedicated slices for both live (`latest_*`) and historical (`*_operational`, `*_recorded`, `*_snapshot`) streams so continuous live traffic never starves backfill.
- **Epoch Isolation:** Edge reset transitions advance `replica_origin_epochs` only for that `(origin_installation_id, origin_tenant_id)` and never affect other Edge installations.


---

### Contract: process heartbeats (`collector_runtime_status`, `queues_json`)

| | |
|---|---|
| Table | `collector_runtime_status` (PK `instance_id`), one row per process instance, upserted every 5 s |
| Producers | acquisition `PgControlPlane.record_heartbeat` (role `acquisition`, leader only); ingestion `PgIngestionStore.write_heartbeat` (role `ingestion`) |
| Readers | API: health sweep (`transport/background/health_loop.py::_evaluate_connections` via `_acquisition_runtime_info`), `/health/ready`, `/api/v1/edges` (acquisition mode), `/api/v1/overview`, `live_state.extract_runtime_health`, `collect.list_connections` (rates), `telemetry.storage_overview` / ingestion health |
| Version | `schema_version: 1` (both roles, B-11); rows written before carry no version (= 0). Readers must tolerate missing keys and a JSON string instead of an object; `factorix_core.contracts.runtime_status` parses both shapes |
| Tests | `apps/center/tests/contracts/test_runtime_status_contract.py` |

#### 1. Row columns

| Column | acquisition | ingestion |
|---|---|---|
| `role` | `acquisition` | `ingestion` |
| `health` | `HEALTHY` \| `DEGRADED` (DEGRADED when config invalid, activation error, storage/gap error, broker not OK, or a configured job not running) | `HEALTHY` when TDengine answers its probe, else `DEGRADED` |
| `software_version` | `FACTORIX_ACQUISITION_VERSION` (default `acq-v1`) | `FACTORIX_INGESTION_VERSION` (default `ingestion-v1`; CT-19 fixed) |
| `config_revision` | snapshot revision in force (`config-revision` (Phần III)) | constant `1` (CT-19) |
| `spool_pending` / `fast_buffered` | SQLite spool PENDING rows / waiting RAM queue length (in-flight reservations separate) | `0` |
| `broker_ok` | publisher connected and confirming | both consumers have an open channel |
| `diagnostic` | first of: activation error, publisher storage/gap error, "RabbitMQ broker unavailable.", "N of M acquisition jobs are not running." (≤ 500 chars) | last worker error |
| `last_heartbeat` | write time (UTC) | write time (UTC) |

**Liveness rule (one for every surface):** `domain.health.heartbeat_fresh` — a heartbeat older than
`EDGE_OFFLINE_AFTER_S = 15 s` means the process is offline (`/edges` → `OFFLINE`, `/health/ready` → 503
`ACQUISITION_DOWN` / `INGESTION_DOWN`, sweep skipped).

The acquisition also still updates every non-revoked `edge_nodes` row (compatibility until plan S17;
`health` = `DEGRADED` or `CONFIG_VALIDATED`, `active_revision` follows `desired_revision` when config is in sync).

#### 2. `queues_json` — acquisition

```
{ "schema_version": 1,
  "connectors": {"<mqtt connection uuid>": {"pending","dropped","connects","disconnects","session_present"}},  # one per MQTT connector
  "publisher": publish_metrics(),
  "runtime":   {"started_at","leader_since","jobs_expected","jobs_running","connections_running":[uuid…],"last_report_at"} }
```

Before v1 (unversioned rows) the MQTT counters were top-level keys named by the connection UUID (CT-18);
`connector_counters()` reads both.

* `publisher` keys (owned by WS-P, additive): `published_fast, ram_reserved, published_replay, spilled, overflow_dropped,
  spool_expired, spool_full, spool_occupied_bytes, publish_failed, publish_failed_by_lane, last_publish_failure,
  ingest_backpressure, live_backpressure, broker_slow, slow_events, replay{…,background}, backpressure_events, admission_waits,
  admission_wait_s, gap_rejected, gap_rejected_by_protocol, replay_max_obs_s, fast_head_age_s,
  emitted_by_protocol, stage_calls, stage_seconds`, plus `envelopes_published, envelope_observations` when the
  broker exposes them. `fast_buffered + ram_reserved` describes waiting and reserved observation slots. Neither value counts bytes. Check `gap_rejected`, `spool_full`, `spool_expired` and the diagnostic alongside the backlog.
* MQTT connector counters include `coalesced`, `durable_rows`, `deduplicated_rows`, `durable_pending`, `redeliveries`, `durable_rows_with_dup_flag`, `event_errors` and `unprotected`. Treat them as connector-local observations. `redeliveries` counts packets with MQTT DUP set, even if storage fails. `durable_rows_with_dup_flag` counts successfully stored rows from such packets within `durable_rows`. One packet can feed multiple jobs. `deduplicated_rows` counts destinations skipped on identified deliveries. Job arrival counters can include retries. Outside the [receipt window and profile](#mqtt-structured-event-receipts), a restart after commit and before PUBACK can produce another row.
* `runtime` is read by the Center health sweep: connections listed in `connections_running` are judged only by
  acquisition's own windowed evidence; `leader_since` / `started_at` reset the "no data" reference time.
* Readers of unversioned rows must skip top-level keys that are UUIDs (MQTT counters, CT-18 — fixed in v1).

#### 3. `queues_json` — ingestion

```
{ "schema_version": 1, "tenant_rates": {tenant: obs/min}, "conn_rates": {connection: obs/min},
  "acked_total","dlq_total","retried_total","epoch_fenced_dropped","tdengine_writes",
  "managed_writes","managed_checkpoints","managed_gap_markers","managed_write_errors","managed_skips_by_reason",
  "tdengine_ok": bool, "envelopes_received",
  "lanes": {"live"|"legacy": {"pending_items","waiting_messages","batches","items","busy","stalled_batch_age_s"}},
  "pg_ingested_at": bool,
  …latency SLIs from LatencyHistogram.snapshot() (merged at top level) }
```

Readers: `collect.list_connections` (`conn_rates`, rows of the last 45 s), `telemetry.storage_overview`
(`tenant_rates`), `live_state.extract_runtime_health` (`tdengine_ok`).

#### 4. Rules

* Keys are additive only. Renaming or changing the meaning of a key that a reader uses needs a
  `schema_version` key in `queues_json` and a reader that accepts both shapes for one release (ADR-018).
* Done in v1 (B-11): `schema_version`, MQTT counters under `"connectors"`, shared parser
  `factorix_core.contracts.runtime_status` (`parse_queues`, `queues_schema_version`, `connector_counters`).
  Still open (Phase D4): one typed `RuntimeStatus` model for all five readers.

#### 5. Broker depth (CT-20)

With `FACTORIX_PROBE_DIR` configured, API listeners share a timestamped snapshot. [The broker health reader](../apps/center/src/factorix/application/health/broker_depth.py) distinguishes ready messages from unacknowledged messages and accounts for a shared physical queue only once. A failed refresh can leave a previous observation with `refresh_failed`. Queue totals are unknown for failed, unhealthy, missing or over-60-second-old evidence. Treat missing counters as unknown. Zero requires a measurement.

The API process probes RabbitMQ read-only every 30 s from its health loop (`application/health/broker_depth.py`
→ `platform.broker.probe_broker_health`: passive declares + management HTTP GETs, 12 s bound, own task) and
keeps the last answer. Shape (`null` = not measured): `{schema_version, broker_ok, live_q_depth, ingest_q_depth,
live_q_unacked, ingest_q_unacked, dlq_depth, oldest_age_s, checked_at, error, warnings, age_s}`.
Exposed (additive) by `GET /health/ready?verbose=1` (`processes[]` + `broker` + `notify_bridge`, also inside the 503 error body)
and by every `GET /api/v1/edges` item in acquisition mode (`broker`).


---

## Phần IV — Vận hành


---

### FactoriX Shift Operations Runbook (Release 1.0)

#### 1. Deployment & `FactoriXDeploy` Recovery

This Release 1.0 procedure records a historical deployment path. For a current managed installation, follow the [application update contract](../harness/runbooks/ota-release.md) and verify the target, revision and schema. The PowerShell export below covers individual components. See the [backup and restore runbook](#backup-verification-restore--migration-rollback-runbook) before relying on it.

1. **Pre-deploy component backup in the original procedure**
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

#### 2. Security & Privilege Isolation Verification (`0015_explorer_ro_role` / `OP-19`)

- Verify PostgreSQL Explorer privilege isolation after every deploy:
  - `GET /api/v1/storage/pg/status` MUST return `"privilege_isolation": true`.
  - Queries targeting sensitive control-plane tables (`admin_accounts`, `sessions`, `secret_store`, `audit_events`, `alembic_version`, etc.) MUST return HTTP `403 ACCESS_DENIED`.
- Keep `.env` and `/data` NTFS ACLs restricted to Administrators and the service account (no `Users` or `Everyone` read access).
- Keep `FACTORIX_DATA_KEY` backed up offline separately from database dumps.

---

#### 3. Dashboard Load & Browser Guidelines

- **Recommended live density:** `<= 12` dense 20-series Time Series charts on a single view, up to `40` widgets / `400` total bindings (`20 Time Series x 19 + 20 KPI x 1`).
- When a dashboard has **`> 20` widgets**, ECharts animations are automatically disabled (`animation: false`) to protect browser main-thread budget (`N-03` / `DSH-054`).
- Dashboard Studio edits on the 12-column Desktop grid (`lg`), preserving any existing saved `layout.md`/`layout.sm` and `hidden.md`/`hidden.sm` on legacy dashboards while View Mode adapts responsively across desktop and mobile (`390x844`).
- Units are intentionally hidden across Dashboard views and Studio controls while remaining visible in `Signals`, `Data Models`, and `Historian Explorer`.

---

#### 4. Known Operational Notes & Limitations (Release 1.0)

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

#### 5. `spool.sqlite` Outage Maintenance (`G-08`)

Run `VACUUM` on `/data/acquisition/spool.sqlite` **only during a scheduled maintenance window when `PENDING = 0`**:
1. Verify `PENDING = 0`:
   ```powershell
   docker exec factorix-appliance python -c "import sqlite3; c=sqlite3.connect('/data/acquisition/spool.sqlite'); print(c.execute('SELECT state, COUNT(*) FROM spool GROUP BY state').fetchall())"
   ```
2. Stop acquisition briefly (or during planned appliance maintenance window), run `VACUUM` + `PRAGMA wal_checkpoint(TRUNCATE)`, and verify `/health/ready` returns `ready`. Check for fresh readings on the active protocols for this installation. A zero PENDING count does not establish whether RAM or broker queues are empty.


---

### Backup, Verification, Restore & Migration Rollback Runbook

Identify the source installation, release, schema revision, storage locations and required secrets before planning recovery. Separate a **component backup** from a **coordinated recovery point**. The PowerShell script takes snapshots at different times. Its completion marker alone cannot establish a safe cutover, a reversible migration or an acceptable recovery point for a destructive reset. Verify restoration and data reconciliation in an isolated environment before relying on a point for those operations.

#### 1. Protected component backup

Use [backup_appliance.ps1](../infrastructure/docker/backup_appliance.ps1) with a private encrypted directory outside Git and outside all source volumes. Keep the separate data key in an offline vault under the installation's access policy. The export can include the TLS private key. The script does not encrypt the directory, schedule itself or verify that the separate key can decrypt a restored secret.

```powershell
.\infrastructure\docker\backup_appliance.ps1 -BackupRoot "C:\FactoriX-Backups" -KeepCount 7
```

The example assumes the default Compose container names and database. Supply `-AppContainer`, `-TdContainer`, `-PgContainer`, `-PgUser` and `-PgDb` for the actual installation. The app and database containers must be running and share the same Compose project label. Set `-PgContainer ''` for embedded PostgreSQL. A missing default `factorix-postgres` name also selects embedded mode. An unavailable existing container, a missing custom name or a project mismatch fails the run. Confirm the source database explicitly when the default name could be ambiguous.

| Export | What is checked and what to verify separately |
| --- | --- |
| `postgres-<PgDb>.dump` | PostgreSQL custom format. In embedded mode the script invokes PostgreSQL 17 tools as the postgres OS user, choosing `POSTGRES_DB` if set. The filename still uses `PgDb`. The script lists the archive with `pg_restore --list` and checks the copied bytes. Confirm the actual database in the marker and rehearse the restore. |
| `tdengine/<directory>/` | The script runs `taosdump`, requires at least one returned directory, a nonempty `db.sql` and a `backup_complete.flag` in each. Compare the returned database set, schemas, coverage and counts against an independent source inventory. The presence of a completion file cannot prove every expected database was included. |
| `acquisition/spool_status.json` and optional `acquisition/spool.sqlite` | A present spool is copied through SQLite online backup, checked with `PRAGMA integrity_check` and counted by state on the snapshot. A missing spool is reported explicitly. Check whether that absence is expected for the source. No snapshot of queued RAM is taken. |
| Optional acquisition configuration | The first available `lkg-config.json` or `lkg_config.json` under the acquisition directory is copied with its original filename. The marker records the selection or absence. |
| `tls/` | A present TLS directory must supply `server.crt`, `server.key` and `fingerprint.sha256`. An absent directory produces `MISSING.txt`. Verify the stored fingerprint against the installation and its peers before enabling remote links. |

The companion [backup.sh](../infrastructure/docker/backup.sh) is a PostgreSQL dump helper. It does not cover TDengine, the broker, acquisition or TLS.

#### 2. Verification, publication and retention

The script serializes runs in the same backup root. It checks native command exits, writes to `.partial-<id>`, verifies copied files where the source hash is available and builds `SHA256SUMS.txt` over the staged payload. It writes `COMPLETE.json` with the installation identifier, directory, manifest digest, database directories, configuration, spool and TLS indicators, and `coordinated_restore: false`. The final directory is published by rename. An unpublished partial directory can remain after a failure. Keep it private and exclude it from restore selection.

Before restoring, verify the marker, its directory and installation, the manifest digest and every payload hash. Compare the inventory with the source. A digest kept beside the data provides a corruption check. Keep independent evidence under separate access control if you need to establish authenticity.

Rotation runs after publication. `KeepCount` defaults to seven and must be positive. The newest export is retained. Older candidates must match the generated name, installation, directory and manifest digest. A `KEEP` marker excludes a directory from rotation. Partial, unrelated and unrecognized directories can accumulate. Monitor free space and review retention warnings separately.

#### 3. Isolated recovery and reconciliation

Use a clean target with separate storage, identity controls and a matching software and database version. Block access to live OT equipment, production peers, brokers and integration destinations before bringing up a restored process. Keep acquisition, ingestion, schedulers, replication and external outputs stopped until the restore plan authorizes each one. A paused connection row alone cannot isolate the environment.

1. Establish a common cutoff for all writers and producers. Account for RAM, pending broker messages, unacknowledged deliveries, spool rows, durable inbox/outbox state and in-flight operations. If the evidence cannot establish a common point, treat the export as partial.
2. Verify archives and target identity before writing. Restore into new isolated stores and check PostgreSQL schema, role grants, immutable IDs, tenant boundaries, revisions and alarm state. Compare TDengine schemas, timestamps, quality and event inventories with the source. Derive expected counts from this installation.
3. Check SQLite integrity, pending rows and their tenant epochs before replay. Reconcile overlapping broker and spool events by identity and content. A lost confirmation can duplicate a delivery. Verify the data key and TLS identity without printing private material. If trust material is missing or differs, resolve trust explicitly before reconnecting.
4. Reconcile output receipts with the destination owner. Keep ambiguous in-flight deliveries for review and suppress already confirmed sends. Never send test recovery data to production. Record the restored cutoff, gaps, duplicates, elapsed time and remaining manual decisions.

**Scope of the coordinated drill.** [The coordinator](../tools/recovery/coordination.py) checks a common maintenance lease and stable acknowledgements from acquisition, ingestion, scheduler, replication and output around the capture of `postgres`, `tdengine`, `rmq`, `spool` and `config_identity`. The caller must actually stop admission and establish quiescence. A lease cannot stop an independent producer.

[The isolated test](../tests/recovery/test_coordinated_drill.py) exercises two encrypted cold recovery points, restoring the newer and then the older into clean targets. It uses PostgreSQL, TDengine, RabbitMQ, SQLite and synthetic configuration, writer, alarm and delivery fixtures. It checks event inventories, overlap, alarm state and uncertain sends. The broker component remains staged and the manifest is intentionally **partial**. Complete-archive verification must reject it. This test does not qualify full appliance recovery, automation of real writer shutdown, exactly-once external delivery or any production RPO/RTO. The component export and the drill archive have different formats.

#### 4. Historical rollback rehearsal for migration `0013`

The earlier rehearsal crossed `0013_dashboard_studio` down to `0012_outbox_confirmed_index`. That downgrade removes Studio columns and templates. Reapplying schema changes cannot recover deleted drafts, revisions and templates. Restore and verify the compatible pre-change data on a clean isolated target. Do not apply this old downgrade sequence to a newer head. Review every intervening migration and its compatibility checks before planning rollback.

---

### CPU Profiling and Optimization Runbook

**Branch:** TDengine-RabbitMQ-Stoorage-Historian  
**Source baseline:** 400dba192eb13be30806dbacb1568ffff23ae26b  
**Last updated:** 2026-11-12

---

#### 1. Executive Summary & Observed Baselines

During baseline capture on the active Docker appliance stack (`docker stats --no-stream`), the following steady-state resource consumption was recorded across the 4 primary containers:

| Container Name | CPU % | Memory Usage / Limit | Active PIDs | Primary Workload |
|---|---|---|---|---|
| `factorix-appliance` | **390.83%** | 418.5 MiB / 7.75 GiB | 41 | Python FastAPI, Ingestion Worker, Model Engine, Acquisition Runtime |
| `factorix-rabbitmq` | **190.05%** | 385.1 MiB / 7.75 GiB | 71 | RabbitMQ 4.4 Quorum Queues, Erlang Beam VM |
| `factorix-postgres` | **53.46%** | 166.6 MiB / 7.75 GiB | 24 | PostgreSQL 17 Control Plane, latest_signal_state, NOTIFY |
| `factorix-tdengine` | **43.76%** | 760.7 MiB / 7.75 GiB | 227 | TDengine 3.4.3.9 TSDB, Vnode threads, WAL sync |

The data confirms that `factorix-appliance` and `factorix-rabbitmq` are the primary CPU consumers in steady state. This runbook details how to isolate hotspots, profile processes, apply verified optimizations, and compare before/after measurements without breaking data integrity or golden contracts.

---

#### 2. Profiling Methodology

##### 2.1 Container-Level Continuous Monitoring
To capture steady-state utilization during test runs:
```powershell
# Measure continuous CPU stats into a log
docker stats --format "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.NetIO}}\t{{.BlockIO}}\t{{.PIDs}}"
```

##### 2.2 Process-Level Breakdown Inside `factorix-appliance`
Inside the appliance container, multiple Python workloads run concurrently:
```bash
docker exec -it factorix-appliance ps aux --sort=-%cpu
```
Typical processes:
1. `python -m factorix.ingestion`: RabbitMQ consumer, policy routing, TDengine batch assembly
2. `python -m factorix_acquisition`: Protocol pollers, local SQLite spool, publisher
3. `uvicorn factorix.transport.app:app`: FastAPI web and REST API server; the Data Model engine (`factorix.modules.models_engine`) runs inside this process

(Processes started by `infrastructure/docker/entrypoint.sh` in the default `acquisition` mode.)

##### 2.3 Python Hotspot Profiling (cProfile / Py-Spy)
To record a 30-second flamegraph of the ingestion worker without stopping the container:
```bash
# Using py-spy (installed in container or via host)
py-spy record -o /tmp/ingestion_flamegraph.svg --pid <INGESTION_PID> --duration 30 --rate 100
```

---

#### 3. High-Priority Optimization Targets (From Code Audit)

##### Target 1: Formula Expression Compilation Caching (FX-S08)
- **File:** `apps/center/src/factorix/modules/ingestion_worker.py:~2235–2425`
- **Issue:** `parse_expression` and AST `bind` are called on every event in the trigger loop for active model formulas.
- **Optimization:** Introduce an LRU cache keyed by `(formula_id, formula_revision)`. Compile AST once, evaluate against observation context in memory.
- **Expected Impact:** 15–25% reduction in appliance Python CPU.

##### Target 2: RabbitMQ Prefetch & Ingestion Concurrency Tuning (FX-S07)
- **File:** `settings.py:43,53`, `apps/center/src/factorix/ingestion/__main__.py`
- **Issue:** `ingestion_consumer_concurrency=128` with RabbitMQ `prefetch_count=128` (CT-21 has since been fixed: `rabbitmq_prefetch=8` replay / `rabbitmq_live_prefetch=32` live in `platform/settings.py`) creates excessive thread context switching and lock contention against TDengine executor pool (`workers=4`).
- **Optimization:** Align consumer prefetch to batch size (e.g., prefetch=32, concurrency=16–32). Match TDengine thread pool.
- **Expected Impact:** 30–40% reduction in `factorix-rabbitmq` Erlang scheduler CPU and appliance context switching.

##### Target 3: PostgreSQL `latest_signal_state` Write Coalescing (FX-S09)
- **File:** `apps/center/src/factorix/modules/ingestion_worker.py:634–868`
- **Issue:** Every observation batch performs synchronous PostgreSQL `UPDATE` / `INSERT` on `latest_signal_state` and triggers `PG NOTIFY`.
- **Optimization:** Coalesce latest state updates in a 100ms in-memory buffer before flushing to PostgreSQL, or use batched `ON CONFLICT DO UPDATE`.
- **Expected Impact:** Reduces `factorix-postgres` CPU by 20–30% and lowers write amplification.

##### Target 4: TDengine SQL Batch String Construction (FX-S10)
- **File:** `apps/center/src/factorix/platform/tdengine.py:503–635`
- **Issue:** Multi-row SQL strings are constructed via repeated string concatenations in Python loops, with expensive per-item error fallbacks.
- **Optimization:** Pre-format column templates and use optimized list joins. Differentiate syntax errors from network/timeout errors before invoking fallback.

##### Target 5: Frontend Polling and Sparkline Concurrency (FX-S12, FX-S13)
- **Files:** `AppContext.tsx:43–50`, `SignalSparkline.tsx:1–73`
- **Issue:** Multiple mounted sparklines each fire independent `GET /history` queries, and metadata polls every 10–30s regardless of tab visibility.
- **Optimization:** Page visibility API gates polling (`document.visibilityState === 'visible'`). Viewport virtualization ensures only visible sparklines fetch history.

---

#### 4. Verification and Safety Rules

1. **No Silent Data Loss:** Optimization must never drop RabbitMQ messages or bypass consumer ACK before durable write.
2. **Regression Parity:** All 5 existing navigations (Overview, Factory Model, Data Collector, Data Models, Coming Soon) must pass contract tests after each optimization.
3. **Operational History Invariant:** Never reduce CPU by disabling operational history or dropping `ON_CHANGE` fidelity unless explicitly commanded.
4. **Before/After Metrics:** Every optimization must be committed independently with documented before/after CPU, memory, and p99 latency recorded in the handover report of that change (evidence is kept outside the repository, see mục *Nghiệm thu & phát hành* của `README.md` gốc).


---

### Safe Telemetry Reset & Preservation Runbook

**Branch:** TDengine-RabbitMQ-Stoorage-Historian  
**Source baseline:** 400dba192eb13be30806dbacb1568ffff23ae26b  
**Last updated:** 2026-11-12

---

#### 1. Core Principle: Telemetry-Only Reset vs Storage Purge

In FactoriX, there is a fundamental distinction between two operations that must never be conflated:

| Operation | Purpose | Scope | Action on Configuration |
|---|---|---|---|
| **Revert To Zero (`CLEAR TELEMETRY`)** | Clear runtime time-series telemetry so sources can restart cleanly from empty history. | Telemetry rows, latest values, epoch fencing, export jobs | **100% PRESERVED**: Accounts, factory model, connections, signals, models, and TDengine schemas remain intact. |
| **Purge Storage Object** | Permanently drop a specific physical TDengine database, supertable, or subtable. | Target storage object and child subtables | Destructive schema DDL (`DROP STABLE` / `DROP TABLE`). Requires separate approval and impact review. |

---

#### 2. Preservation Manifest (What Must NOT Be Deleted)

During `Revert To Zero`, the following entities are strictly protected and verified before and after execution:

1. **User Accounts & Authentication Sessions:**
   - `admin_accounts` (incl. password hashes) and `sessions`.
   - User is never logged out or redirected to `/register`.
2. **Factory Model & Hierarchy:**
   - Enterprise, Site, Area, Line, Machine/Asset nodes and graph relations.
3. **Data Collector Configurations:**
   - All configured connections, their credentials and acquisition jobs, across the protocols in use.
4. **Signal Catalog:**
   - Signal definitions, their UUIDs, source field mappings, data types and engineering units. Compare with the pre-reset inventory.
5. **Data Models:**
   - Data Model definitions, AST formula expressions, body definitions and published revisions.
6. **Physical Storage Schema Registry:**
   - TDengine Database, Supertable, and Subtable definitions.
   - Protected tables include `storage_designs`, `storage_design_versions`, `storage_datasets`, `storage_field_bindings`, `storage_recording_policies`, `storage_physical_registry`, `storage_dependencies` (full list: `PROTECTED_CONTROL_PLANE_TABLES` in `apps/center/src/factorix/application/reset/constants.py`).
   - Physical table schemas in TDengine (empty tables ready to receive new rows).

---

#### 3. What IS Cleared During Reset

1. **TDengine Time-Series Rows:** All rows across subtables within the active tenant/site scope.
2. **PostgreSQL runtime tables:** the tenant's rows in `latest_signal_state` are deleted (signals then show `NO_DATA` until new data arrives), together with `observations`, `ingest_dedup`, `observation_quarantine`, `model_snapshots`, `model_state`, `commissioning_jobs`, `export_jobs`, `storage_field_state`, `storage_record_outbox` (`CLEARED_PG_TABLES` in `application/reset/constants.py`).
3. **Model Snapshots & Transient History:** Model evaluation snapshots derived from old telemetry.
4. **RabbitMQ In-Flight Backlog:** Queued messages tagged with the old epoch are rejected/drained.
5. **Acquisition Local Spool:** SQLite spool records tagged with the old epoch are cleared.
6. **Historian Export Artifacts:** Temporary CSV/JSON files generated from previous epoch telemetry.

---

#### 4. Reset FSM (State Machine) & Epoch Fencing

To ensure that reset survives container crashes and cannot resurrect old data, execution follows a 6-phase state machine:

```mermaid
stateDiagram-v2
    [*] --> PREFLIGHT: Request preview
    PREFLIGHT --> BACKED_UP: Hash manifest generated
    BACKED_UP --> PAUSING: User confirms "CLEAR TELEMETRY" + Password
    PAUSING --> FENCED: Epoch incremented (data_epoch = N + 1)
    FENCED --> CLEARING: Telemetry deleted in TDengine & caches
    CLEARING --> VERIFYING: Assert protected UUIDs & zero telemetry
    VERIFYING --> RESUMING: Reconnect pollers & consumers with new epoch
    RESUMING --> COMPLETE: UI refreshed in place
    VERIFYING --> NEEDS_RECOVERY: Drift or lingering old rows detected
```

The diagram uses conceptual phase names. The stage ids in code are `R0_PREFLIGHT`, `R1_QUIESCING`, `R2_PURGE_BROKER`,
`R3_CLEAR_TDENGINE`, `R4_CLEAR_PG_RUNTIME_CACHES`, `R5_RESUME_AND_AUDIT` (`application/reset/constants.py`).

##### 4.1 Epoch Fencing Guarantee
- When the reset starts, PostgreSQL updates `telemetry_generations.active_epoch = active_epoch + 1`.
- Any delayed message arriving from RabbitMQ or SQLite spool with `data_epoch <= old_epoch` is dropped immediately by the ingestion worker.
- Fresh observations arrive with `data_epoch = new_epoch` and begin recording cleanly.

---

#### 5. UI Modal Verification Steps (`RevertToZeroModal.tsx`)

**Baseline note (2026-12-10):** at `5bb8200` the SPA contains no `RevertToZeroModal.tsx` and no browser code calls
`/api/v1/admin/telemetry-reset/*` (grep of `apps/web/src`): the API is the only client surface. The steps below are
kept as the historical UI verification script; the endpoints they name still exist in `golden/routes.txt`.

1. User navigates to Settings / Admin → `Clear Telemetry & Operational History`.
2. Modal loads dynamic preview from `GET /api/v1/admin/telemetry-reset/preview`.
3. Side-by-side comparison is displayed:
   - **Will Be Cleared:** Telemetry points count, export jobs, cached states.
   - **Strictly Preserved:** 5 Connections, 336 Signals, 36 Data Models, Storage Schemas, Active Admin Session.
4. Two-factor confirmation required:
   - Exact typed phrase: `CLEAR TELEMETRY`
   - Current Admin password
5. Submit calls `POST /api/v1/admin/telemetry-reset/execute`.
6. Success response updates `active_epoch`, closes modal, and refreshes UI data without logout.

---

#### 6. Verification Checklist for QA

| Check | Verification Command / Query | Pass Condition |
|---|---|---|
| User Session Intact | Browser reload after reset | User remains authenticated at `/` or current page. |
| Connections Preserved | `SELECT count(*) FROM connections;` | Exactly matches baseline count (5). |
| Signals Preserved | `SELECT count(*) FROM signal_definitions;` | Exactly matches baseline count (336). |
| Models Preserved | `SELECT count(*) FROM output_groups WHERE status = 'ACTIVE';` | Exactly matches baseline count (36). |
| Schemas Preserved | TDengine `SHOW STABLES;` | Supertables still exist and have identical schema. |
| Rows Cleared | TDengine `SELECT count(*) FROM <subtable>;` | 0 rows in all subtables immediately after reset. |
| Fresh Data Resumes | Watch Signals Catalog for 10 seconds | Values transition from `UNKNOWN` to fresh `GOOD` values under new epoch. |


---

## Phần V — Storage


---

### FactoriX Data Dictionary — PostgreSQL Control Plane (`0008`) & TDengine Data Plane

This section identifies objects introduced at migration `0008_storage_and_historian` (after `0007_data_model_v2`). It is a historical schema inventory with current TDengine notes below. Determine the actual Alembic head and physical schema on the target installation.

**TSDB Engine:** TDengine `3.4.3.9` Community Edition (`PRECISION 'us'`)

---

#### 1. PostgreSQL Control Plane Tables (`public` schema)

| Table | Purpose | Key Columns & Constraints | Preserved on Telemetry Reset? |
|---|---|---|---|
| `collector_runtime_status` | Local `factorix_acquisition` process status, backlog, RabbitMQ readiness | `instance_id` PK, `role`, `health`, `software_version`, `config_revision`, `spool_pending`, `fast_buffered`, `broker_ok`, `queues_json`, `diagnostic`, `last_heartbeat`, `updated_at` | Config metadata preserved; runtime counters update cleanly |
| `telemetry_generations` | Per-tenant monotonic epoch & reset lifecycle fence (`ADR-007`) | `tenant_id` PK FK(`tenants`), `active_epoch` (`>= 1`), `lifecycle_state` (`ACTIVE`, `RESETTING`, `FAILED_FENCED`), `updated_at`, `updated_by`, `reset_operation_id` | Preserved and incremented atomically (`active_epoch += 1`) |
| `storage_designs` | Mutable user Storage Design definitions & draft AST | `id` PK, `tenant_id`, `name` (tenant active unique), `scope_json`, `draft_ast_json`, `draft_ui_meta_json`, `draft_revision`, `status`, `current_version`, `published_version_id`, `owner_id`, `last_validation_json`, `archived_at` | **YES — 100% Preserved** |
| `storage_design_versions` | Immutable published AST snapshots, hashes & compiled TDengine DDL plans | `id` PK, `design_id` FK, `version`, `ast_json`, `ast_hash`, `semantic_hash`, `ui_meta_json`, `compiler_version`, `ddl_plan_json`, `plan_hash`, `publish_state`, `effective_from_epoch`, `applied_at` | **YES — 100% Preserved** |
| `storage_datasets` | Logical time-series datasets belonging to a Storage Design | `id` PK, `design_id` FK, `dataset_key`, `resource_scope_json`, `semantics` (`state_series`, `event_stream`, `structured_record`), `source_kind`, `time_axis`, `tags_json`, `status`, `current_schema_version` | **YES — 100% Preserved** |
| `storage_field_bindings` | Field mappings inside each dataset bound to stable Signal/Model IDs | `id` PK, `dataset_id` FK, `field_key`, `value_type`, `max_length`, `source_kind`, `signal_id`, `model_id`, `model_field_path`, `resource_id`, `source_ref`, `source_revision`, `transform_json`, `nullable`, `required`, `unit` | **YES — 100% Preserved** |
| `storage_recording_policies` | Per-dataset recording strategy, deadband, keepalive & retention metadata | `id` PK, `dataset_id` UNIQUE FK, `mode` (`ON_CHANGE`, `EVERY_ACQUISITION`, `INTERVAL`), `policy_json`, `retention_json`, `version`, `enabled`, `legal_hold` | **YES — 100% Preserved** |
| `storage_physical_registry` | Explicit PG ownership map of every TDengine database, supertable & subtable | `id` PK, `tenant_id`, `tier` (`OPERATIONAL`, `MANAGED`, `MODEL_SNAPSHOT`), `design_id`, `design_version_id`, `dataset_id`, `signal_id`, `series_key`, `value_type`, `td_database`, `td_stable`, `td_subtable`, `physical_schema_hash`, `generation`, `status` | **YES (Schema Ownership Preserved; only row data cleared on reset)** |
| `storage_dependencies` | Impact graph tracking refs across designs, signals, models, views | `id` PK, `tenant_id`, `owner_type`, `owner_id`, `target_type`, `target_id`, `target_subpath`, `kind` | **YES — 100% Preserved** |
| `storage_operations` | Durable saga journal for Publish, Retention Purge, Telemetry Reset & PG Migration | `id` PK, `tenant_id`, `operation_type`, `target_type`, `target_id`, `actor_id`, `idempotency_key`, `status`, `step_state_json`, `error_code`, `trace_id` | Security/reset audit preserved |
| `saved_queries` *(extended)* | Historian Saved Views & Queries | Original columns + `owner_id`, `description`, `query_spec_json`, `chart_options_json`, `is_default`, `version`, `created_at`, `updated_at` | **YES — 100% Preserved** |
| `export_jobs` *(extended)* | Historian & Storage export status and bounded artifacts | Original columns + `format`, `output_ref`, `file_name`, `byte_size`, `expires_at`, `started_at`, `completed_at`, `error_code`, `error_message`, `data_epoch` | Export files/telemetry results cleared on reset |
| `latest_signal_state` *(extended)* | Fast latest state cache / UI hydration | Original columns + `last_acquired_at`, `last_value_changed_at`, `data_epoch`, `source_sequence`, `reason_code`, `event_uid` | **Cleared** (`NO_DATA` / `UNKNOWN` after reset) |
| `connections.edge_id` | Made nullable (`DROP NOT NULL`) | Local FactoriX Acquisition does not require an enrolled Edge node | **Connections 100% Preserved** |

---

#### 2. TDengine Data Plane Physical Layout

The [TDengine adapter](../apps/center/src/factorix/platform/tdengine.py) derives a database name from the configured prefix and tenant UUID. The default name is `fx_t_<tenant_uuid_hex>`. Creation requests microsecond precision and `CACHEMODEL 'last_row'`. Cache size, retention and virtual groups depend on configuration. A create-if-absent statement does not reconfigure an existing database.

- **Operational history on the normal application path**
  - `op_float64` (`val DOUBLE`), `op_int64` (`val BIGINT`), `op_bool` (`val BOOL`), `op_string` (`val NCHAR(4096)`), `op_json` (`val VARCHAR(32768)`)
  - Columns: `(ts TIMESTAMP, val <TYPE>, acquired_at TIMESTAMP, source_time TIMESTAMP, raw_quality NCHAR(16), reason_code NCHAR(64), origin NCHAR(16), unit NCHAR(32), event_uid NCHAR(64), config_rev BIGINT, data_epoch BIGINT, source_seq BIGINT, record_kind NCHAR(24))`
  - Tags: `(signal_id NCHAR(36), resource_id NCHAR(36), connection_id NCHAR(36))`
  - Subtable Name: `op_<type>_<signal_uuid_hex>`
  - The default operational subtable still uses a single timestamp key. Distinct observations at the same timestamp can collide. The [offline operational-history pilot](../apps/center/src/factorix/platform/operational_v2.py) tests `op2_*` with a second key encoding epoch and UID. It is scoped to an offline copy with writers stopped and does not switch live installations. The replica `rep_*` layout uses its own `(ts, event_key)` contract.
- **Model snapshots**
  - The physical `model_snapshots` schema is `(ts TIMESTAMP, body_text VARCHAR(48000), errors_json VARCHAR(8192), error_count INT, data_epoch BIGINT) TAGS (group_id NCHAR(36))`. Child tables use `ms_<group_uuid_hex>`.
  - The [runtime writer](../apps/center/src/factorix/modules/history_repository.py) uses smaller UTF-8 budgets. A valid JSON object of at most 47,000 bytes keeps its original body text. For an invalid or oversized body the TDengine snapshot contains `{}` and a diagnostic, `SNAPSHOT_BODY_INVALID` or `SNAPSHOT_BODY_TOO_LARGE`, with a positive error count. The reader also replaces a malformed legacy body with an empty object and a diagnostic. Neither operation changes the current model state or live body.
  - Runtime diagnostics have a 7,800-byte budget. Excess entries are removed whole and marked `TRUNCATED`. Check `error_count` as well as the stored list. A field missing from a snapshot cannot provide a historical value. A snapshot with no field error does not prove GOOD input quality.
  - The [PostgreSQL snapshot migrator](../apps/center/src/factorix/modules/telemetry_migrator.py) requires lossless writes. If it cannot preserve the body or its diagnostics, it stops before writing the affected snapshot batch. The checkpoint becomes `PAUSED_RETRYABLE` without advancing past the failing batch. Check the two body codes above, `SNAPSHOT_ERRORS_INVALID` and `SNAPSHOT_ERRORS_TOO_LARGE`. Preserve the original data and resolve the cause before resuming.
- **User-Managed Dataset STables:**
  - `ds_<design_hex8>_<dataset_key>_v<ver>` compiled cleanly from `SchemaCompiler` with validated fields, mandatory metadata columns (`ts`, `acquired_at`, `source_time`, `raw_quality`, `reason_code`, `event_uid`, `data_epoch`, `record_kind`), and up to `16` metadata tags.
  - Subtable Name: `md_<dataset_hex8>_<uuid5_hex16>` (mapped explicitly in PG `storage_physical_registry`).


---

### FactoriX Storage & Historian — Verified Version & License Matrix

**Branch:** `TDengine-RabbitMQ-Stoorage-Historian`  
**Verified Date (UTC):** `2026-11-10`  
**POC Runner Evidence:** Empirical runs against `factorix-storage-e2e` (`docker-compose.test.yml`)

---

#### 1. Container & Engine Matrix (Pinned Versions)

| Layer | Component | Exact Version / Tag | Protocol / Interface | License | Operational Notes |
|---|---|---|---|---|---|
| Control Plane DB | PostgreSQL | `postgres:17-alpine` / `postgresql-17` (`17.11`) | TCP `5432` (`asyncpg 0.32.0`) | PostgreSQL License (Permissive) | Stores auth, Factory Model, Connections/Secrets, Signals, Data Models, Storage Designs, Physical Registry, Epochs, Audit. |
| Transport Broker | RabbitMQ | `rabbitmq:4.4-management-alpine` (Erlang 27) | AMQP 0-9-1 (`aio-pika 10.2.3`) + Mgmt HTTP `:15672` | MPL-2.0 | Quorum queues (`x-queue-type: quorum`), durable publisher confirms, manual ACK, `at-least-once` DLX, `reject-publish` overflow. |
| Time-Series Historian | TDengine | `tdengine/tsdb:3.4.3.9` (Community Edition) | WebSocket `taosws` `:6041` (`taos-ws-py 0.7.1`) | Server: AGPL-3.0 (standalone container boundary); Python client: MIT/Apache | Deployed as an isolated separate container accessed exclusively over network protocol (WebSocket). Enterprise-only features are NOT required or invoked. |
| Backend Runtime | Python | `python:3.12-slim-bookworm` (container) / `3.14` (host venv) | FastAPI `0.162.0`, Uvicorn `0.54.0` | PSF | Uses pre-built `taos-ws-py==0.7.1` & `aio-pika==10.2.3` binary wheels (no Rust toolchain needed in runtime image). |
| Frontend Runtime | Node.js / React | `node:22-bookworm-slim` (`v24.16.0` host), React `18.3.1`, Vite `5.4.11`, TS `5.6.3`, `@xyflow/react` `12.12.1` | REST `/api/v1/*` + WebSocket `/stream` | MIT | E2E verification via Chromium Playwright (`1.65.0`). |

---

#### 2. Empirical POC Findings (TDengine 3.3.6.13 & RabbitMQ 4.0.9)

**Scope of the evidence below:** these measurements were taken on TDengine `3.3.6.13` and RabbitMQ `4.0.9` POC
containers. They are kept as historical evidence; the shipped stack is `tdengine/tsdb:3.4.3.9` +
`rabbitmq:4.4-management-alpine` (see §1, and CT-15 in Phần III).

All items below were empirically executed and observed against the live isolated containers before schema/worker coding:

1. **RabbitMQ Quorum Queue + `at-least-once` DLX + `reject-publish` (`aio-pika 10.2.3`)**:
   - Quorum queue declares cleanly with `"x-queue-type": "quorum"`, `"x-dead-letter-strategy": "at-least-once"`, `"x-overflow": "reject-publish"`, `"x-delivery-limit": N`.
   - Poison messages rejected via `nack(requeue=True)` exceeding `x-delivery-limit` route reliably into the durable Quorum DLQ without message loss.
   - Exceeding `x-max-length` with `"x-overflow": "reject-publish"` raises `aiormq.exceptions.DeliveryError: Message delivery failed: Basic.Nack(...)` to publisher confirms, enabling explicit acquisition backpressure instead of silent `drop-head` loss.
2. **TDengine `3.3.6.13` Community Edition + `taos-ws-py 0.7.1`**:
   - `CREATE DATABASE ... PRECISION 'us' KEEP 30d` and `ALTER DATABASE ... CACHEMODEL 'last_row' CACHESIZE 16` succeed on Community `3.3.6.13`; `LAST_ROW(ts, ...)` returns exact latest values.
   - Typed round-trip (`DOUBLE`, signed 64-bit integer `2**63 - 1`, `-0.0`, `BOOL`, Unicode `NCHAR` including Vietnamese diacritics, `NULL`) succeeds with exact fidelity.
   - **SQL String Escaping Critical Finding:** Unescaped `\uXXXX` or backslashes inside SQL single quotes are interpreted by the TDengine SQL lexer (`"°C"` -> JSON `\u00b0C` failed exact comparison until escaping `\` -> `\\` and `'` -> `\'`, OR binding via `stmt2_statement`). Production writes will escape backslashes + quotes consistently and validate JSON serialization before persisting.
   - **Non-finite floats (`NaN`, `Infinity`)**: TDengine rejects `'NaN'`, `NaN`, `Infinity` with `QueryError [0x0216]`. Canonical ingestion normalizes/rejects non-finite floats before persistence (`BAD` / `NON_FINITE_VALUE` or quarantine).
   - **Cross-tenant Deletion Defense-in-Depth:** Although `DELETE FROM <stable> WHERE tag = ...` is supported in 3.3.6.13, `DELETE FROM` cannot be trusted alone across shared super tables during tenant-scoped resets. FactoriX mandates **per-tenant TDengine databases** (`fx_t_<tenant_hex>`) AND explicit subtable enumeration via PostgreSQL `storage_physical_registry` (`DELETE FROM <db>.<subtable> WHERE ts <= ...`).
   - **Row-Width Hard Limit (`65,531` bytes, `[0x263E]`):** TDengine `3.3.6.13` counts `NCHAR(n)` as `4*n` bytes and `VARCHAR(n)` as `n` bytes toward a strict `65,531`-byte maximum row width. `model_snapshots` is sized cleanly at `body_text VARCHAR(48000)` + `errors_json VARCHAR(8192)`, and the storage DSL field validation rejects a table whose declared row exceeds `64,500` bytes (`ROW_WIDTH_EXCEEDED`, `string/enum <= 15000`, `json <= 60000` — `modules/storage_dsl.py`); the object layer additionally warns above `65,535` bytes (`modules/storage_objects.py`, `ROW_WIDTH_WARNING`).
   - **Non-Breaking vs Breaking Schema Evolution:** Non-breaking Managed dataset versions reuse the existing supertable (`ALTER STABLE ... ADD COLUMN ...` executed before new subtables), while breaking updates allocate `_v<version>` supertables + version-salted subtable names (`v{epoch}:...`) so historical data remains queryable during cutover.
   - **Batched Write POC (`test_tdengine_x1_and_x10_batched_benchmark`):** `x1` (`300` rows across `300` cold auto-created subtables): `0.334s` (`899 obs/s`) standalone / `1.245s` (`241 obs/s`) during full container regression; `x10` (`3,000` rows across `300` subtables): `0.604s` (`4,969 obs/s`) standalone / `2.931s` (`1,024 obs/s`) during full container regression over host WebSocket to Docker Desktop.
   - **Backup / Restore POC (`taosdump 3.3.6.13`):** Requires destination directory pre-created (`mkdir -p`); `taosdump -D <db> -o <dir>` and `taosdump -i <dir>` exit `0` and restore Avro tag metadata + table schemas + typed rows identically (`1/1` verified).

---

#### 3. Pinned Python Dependencies Added Over Baseline

- `aio-pika==10.2.3` (`aiormq==7.2.5`, `pamqp==5.0.0`)
- `taos-ws-py==0.7.1`
- `PyYAML==6.0.3` (safe YAML loader `yaml.safe_load` / dumper for FactoriX Storage DSL)
- Existing pinned dependencies in `infrastructure/docker/requirements.txt` remain locked (`fastapi==0.162.0`, `sqlalchemy==2.1.6`, `alembic==1.20.1`, `asyncpg==0.32.0`, `pymodbus==3.16.1`, `asyncua==2.1.0`, `paho-mqtt==2.1.0`, `websockets==15.0.1` -> upgradeable to `16.1.1` only if verified in container).

---

#### 4. Licensing & Compliance Summary

- **AGPL-3.0 Separation:** TDengine Community Server (`tdengine/tsdb:3.4.3.9`) runs unmodified in its own container/process communicating strictly over WebSocket (`:6041`) with `taos-ws-py`. FactoriX Center/Acquisition Python services do not embed or link `libtaos` server internals. Operators opting for commercial SLA or enterprise features may swap `FACTORIX_TDENGINE_DSN` to an externally licensed TDengine Enterprise/TSDB instance without code changes; no Enterprise-only SQL extensions are depended upon in `v1`.
- **PostgreSQL / RabbitMQ:** Both ship under permissive/weak-copyleft licenses (`PostgreSQL License` / `MPL-2.0`).


---

### FactoriX Storage DSL (`factorix.io/storage/v1`) & SchemaCompiler

**Module:** `apps/center/src/factorix/modules/storage_dsl.py`  
**Control-Plane Compiler:** `apps/center/src/factorix/modules/storage_compiler.py`  
**Compiler Version:** `1.0.0`

---

#### 1. Design Principles

1. **One Canonical AST:** Both the Visual Storage Designer (`@xyflow/react`) and YAML/JSON Code Editor mutate, validate, and serialize the exact same immutable AST (`StorageDesignAst`).
2. **Lossless Round-Trip:** `parse_storage_dsl(serialize_storage_dsl(ast)) == ast` holds for both YAML and JSON representations.
3. **Layout vs Schema Separation (`uiMeta`):** Visual coordinates (`uiMeta`) live inside the document for UX fidelity, while `semantic_hash()` intentionally excludes `uiMeta` so dragging nodes never triggers physical schema churn.
4. **Purely Declarative & Non-Executable:** Parsed strictly via `yaml.safe_load` / `json.loads` with size (`<= 512 KB`), depth (`<= 24`), and expression complexity budgets. Rejects Python constructors (`!!python`), dunder attributes, comprehensions, SQL DDL/DML (`DROP TABLE`, `DELETE FROM`), and arbitrary code execution.
5. **Transport Is Never Storage:** `spec.destination.engine` only permits `'tdengine'`. RabbitMQ / AMQP brokers are explicitly rejected as historical storage destinations.
6. **Stable Identity Resolution:** Symbolic source references (`$machine[...].signal`, `$model[...].field`) resolve against tenant catalog snapshots (`StorageCatalogSnapshot`) to immutable UUIDs (`signal_id`, `model_id`, `resource_id`, `model_field_path`), preventing silent corruption on resource or signal renames.

---

#### 2. Canonical Document Structure

```yaml
apiVersion: factorix.io/storage/v1
kind: StorageDesign
metadata:
  name: Line 1 Process History
  description: Optional operator description
spec:
  scope:
    mode: subtree # all_sites | site | subtree | resources
    resource: $machine[RESOURCE_KEY]
  destination:
    engine: tdengine # strictly tdengine
    dbStrategy: tenant_isolated
  datasets:
    - key: process_values
      displayName: Process Values
      semantics: state_series # state_series | event_stream | structured_record
      sourceKind: signals     # signals | model_fields | mixed
      timeAxis: acquired_at   # acquired_at | source_time
      tags:
        - key: plant
          value: Assembly
      fields:
        - key: field_a
          from: $machine[RESOURCE_KEY].signal_key
          type: float64       # bool | int64 | float64 | string | enum | json | timestamp
          unit: "°C"
          transform: clamp(value * 1.0, -50, 500) # safe scalar math AST only
      recording:
        mode: ON_CHANGE       # ON_CHANGE | EVERY_ACQUISITION | INTERVAL
        qualityTransitions: true # Mandatory: disabling rejected cleanly
        deadband:             # Optional, valid ONLY when numeric fields exist
          kind: absolute      # absolute | percent
          value: 0.25
        maxCheckpointInterval: 60s
        lateTolerance: 5m
        missingPolicy: GAP_MARKER # GAP_MARKER | NULL | HOLD_LAST_WITH_QUALITY
      retention:
        days: 90              # 1 .. 3650
        legalHold: false
```

---

#### 3. Recording Modes & Semantic Guarantees

| Mode | Stored Rows | Quality Transitions | Typical Use | Exact `avg`/`count` Behavior |
|---|---|---|---|---|
| `ON_CHANGE` *(Default)* | Baseline + value changes (outside optional deadband) + quality transitions + periodic keepalive checkpoints | Mandatory | Steady/slow signals (`pressure`, `setpoints`, discrete `state`) | Sample-weighted exactness uses Operational History tier within retention window; long-range queries label `managed_recorded` / `reconstructed`. |
| `EVERY_ACQUISITION` | Every distinct verified acquisition (`event_uid` deduped on broker retry) | Mandatory | Event streams, alarms, forensic cycles, high-rate exact analytics | Native full-fidelity samples. |
| `INTERVAL` | Fixed wall-clock UTC boundary snapshot (`>= 100ms`, `<= 24h`) | Mandatory | Synchronized downsampled trending / reports | Emits explicit gap markers on missing windows — never fabricates `0` or fake `GOOD`. |

---

#### 4. TDengine Type Mapping & Compiler Rules

| Logical DSL Type | TDengine Column Type | Notes / Constraints |
|---|---|---|
| `bool` | `BOOL` | Strict boolean literal; never coerced from arbitrary text without explicit transform. |
| `int64` | `BIGINT` | Signed 64-bit integer `[-(2^63), 2^63 - 1]`. |
| `float64` | `DOUBLE` | Finite IEEE-754 double (`NaN` / `±Infinity` rejected before write; `-0.0` preserved). |
| `timestamp` | `TIMESTAMP` | UTC microsecond precision (`PRECISION 'us'`). |
| `string` / `enum` | `NCHAR(n)` | Default `n = 1024`, max `15000` Unicode characters. |
| `json` | `VARCHAR(n)` | Default `n = 16384`, max `60000` bytes; escaped cleanly against SQL `\uXXXX` / `{}` quirks, with a row-width guard in the DSL field validation (`<= 64,500` B against the TDengine `65,531` B max row limit). |

##### Breaking vs Non-Breaking Schema Evolution
- **Non-breaking:** Layout `uiMeta` updates, new datasets, new fields (`ALTER STABLE ... ADD COLUMN`), retention extension, recording mode or deadband adjustments.
- **Breaking:** Removing datasets/fields, changing a field's physical TDengine type (`DOUBLE -> NCHAR`), mutating `semantics` (`state_series <-> event_stream`), or reducing `retention.days` below current retention. Breaking changes are highlighted cleanly in Physical Preview & Review before Publish.


---

### Physical Object Operations

**Branch:** TDengine-RabbitMQ-Stoorage-Historian  
**Source baseline:** 400dba192eb13be30806dbacb1568ffff23ae26b  
**Last updated:** 2026-11-12

---

#### Overview

This document describes the lifecycle and operations for physical TDengine storage objects in FactoriX: **Database**, **Supertable (STable)**, and **Subtable**. All operations are managed through the Storage Management UI (`/historian/storage`) and backend APIs. No physical DDL is executed until a user explicitly publishes a validated operation plan.

#### Object Hierarchy

```
TDengine Instance
└── Database (tenant DB: `fx_t_<32 hex of the tenant uuid>`; user-created DBs keep their own name — `fx_t_` is reserved)
    └── Supertable (STable) — defines columns + tags template
        └── Subtable — USING STable TAGS(...) — holds time-series rows
```

#### Operation States

All mutating operations follow this state machine:

```
DRAFT → VALIDATING → PLANNED → APPLYING → VERIFYING → APPLIED
                                        ↘ FAILED / OUT_OF_SYNC / NEEDS_RECONCILIATION
```

| State | Meaning |
|-------|---------|
| `DRAFT` | User is editing fields in wizard; no backend mutation |
| `VALIDATING` | Server-side schema/security/version validation |
| `PLANNED` | DDL plan generated and stored; no TDengine changes yet |
| `APPLYING` | DDL executing against TDengine |
| `VERIFYING` | Read-back from `INFORMATION_SCHEMA` / `SHOW` to confirm DDL succeeded |
| `APPLIED` | Registry updated; bindings activated; writer notified |
| `FAILED` | DDL rejected; operation journal has error details; retry safe |
| `OUT_OF_SYNC` | Physical state differs from desired; reconcile required |
| `NEEDS_RECONCILIATION` | Partial apply detected; manual or automatic reconcile needed |

**Rule:** `publish_state = APPLIED` is **never** set before TDengine read-back confirms the DDL outcome.

#### Database Operations

##### Create Database (Wizard A1–A3)

**A1 — Basics:** Name (ASCII, tenant-prefixed, unique), Description, Owner/Scope.  
**A2 — Storage Settings:** Precision (`ms`/`us`/`ns`), Retention (KEEP), VGroups (advanced), Cache/Buffer settings. Only values supported by pinned image `tdengine/tsdb:3.4.3.9`.  
**A3 — Review & Create:** Read-only DDL preview → `Create Database` → operation journal entry → TDengine execute → read-back verify → `APPLIED`.

**Idempotency:** Create uses an idempotency key; double-clicking results in one operation.

**API:** `POST /api/v1/storage/td/objects/drafts` → `POST .../publish`

##### Edit Database

Only non-structural properties editable in-place (description, some retention values). Immutable properties (precision, name) require creating a new database with migration plan.

##### Delete Database

Requires: all STables retired/purged, no active bindings, backup verified, typed confirmation, `PURGE_STORAGE` permission.  
DDL: `DROP DATABASE <name>` — only after approval and writer quiesce.

---

#### Supertable Operations

##### Create Supertable (Wizard B1–B6)

**B1:** Select existing Database, STable name, write semantics.  
**B2:** Column editor — `ts TIMESTAMP` pre-filled (immutable); add value columns with TDengine types.  
**B3:** Tag editor — static subtable identity fields; not per-sample values.  
**B4:** Source Mapping — three-perspective picker (Hierarchy / Collector / Models); bindings stored in `storage_bindings`.  
**B5:** Recording Policy — `ON_CHANGE`, `EVERY_ACQUISITION`, `INTERVAL`; row assembly for mixed-cadence sources.  
**B6:** Review & Publish — DDL preview, impact, quota, `Validate & Dry-run` → `Publish` → saga.

**DDL generated:** `CREATE STABLE <db>.<name> (ts TIMESTAMP, ...) TAGS (...)`

##### Edit Supertable

Additive changes (new column/tag): draft diff → impact preview for all subtables → publish.  
Breaking changes (type change, column drop): blocked in-place; requires new STable version + migration plan.

##### Delete Supertable

Blocked if any subtables exist. All subtables must be `RETIRED` or `PURGED` first. Impact manifest shows affected bindings, Historian views, and exports.

---

#### Subtable Operations

##### Create Subtable (Wizard C1–C5)

**C1:** Select Database + STable; name unique; optionally batch-create from hierarchy resources.  
**C2:** Set tag values (typed, static, from resource hierarchy or manual).  
**C3:** Bind source fields to inherited value columns via three-perspective picker.  
**C4:** Row assembly policy, recording mode, preview with real or labeled synthetic samples.  
**C5:** Review DDL (`CREATE TABLE ... USING ... TAGS(...)`), validate, create, optionally start recording.

##### Edit Subtable

Tag values: `ALTER TABLE <name> SET TAG <tag>=<value>` — impact preview, audit.  
Bindings: revision update with `effective_at` / `valid_until`; old rows kept.  
Inherited columns: cannot be edited on subtable; requires STable edit.

##### Pause / Resume Recording

`POST /api/v1/storage/td/objects/{id}/pause` — stops recording (status `PAUSED`); physical schema and existing data are kept.  
`POST /api/v1/storage/td/objects/{id}/resume` — starts / resumes recording (status `ACTIVE`).

##### Archive / Retire

`POST /api/v1/storage/td/objects/{id}/retire` (status `RETIRED`) — stops recording; locks new writes; retains historical data and DDL under retention/legal-hold policy.

##### Purge

`DELETE /api/v1/storage/td/objects/{id}?confirm_name=<exact object name>` — permanent DROP of a user-created object; without the exact typed name it answers 400 `CONFIRMATION_REQUIRED`; system objects are refused (403); a supertable that still has subtables not `PURGED`/`RETIRED` answers 409 `DEPENDENCY_EXISTS` unless `force=true`. There is no separate purge-preview endpoint (`apps/center/src/factorix/transport/http/routers/storage/td_objects.py`).  
DDL: `DROP TABLE <name>` — after all guards pass.

**Warning:** Purge of a Subtable with an active writer will quiesce the writer first. If the writer is restarted without the subtable, it will NOT auto-recreate the table.

---

#### Security and Authorization

Every storage route requires a signed-in administrator session (`admin_dep`); there are no finer-grained storage permissions in the code.

All mutations: tenant check and audit actor/timestamp; metadata edits (`PATCH /api/v1/storage/td/objects/{id}`) take the revision in the `If-Match` header.

---

#### Identifier Safety

- Database/STable/Subtable names validated against TDengine identifier rules (ASCII, length ≤ 64 chars)
- Server-side `quote_ident` after strict allowlist; no raw SQL interpolation from user input
- Reserved system prefixes (`_factorix_`, `information_schema`) rejected
- Cross-tenant resource references rejected at binding validation


---

### TDengine Actual vs Desired Topology Reconciliation

> **Status:** Authoritative for Release 1.0 (`main` after the `edge` merge, schema migrations `0009`–`0024`). Replaces obsolete drafts that referenced non-existent `storage_object_specs`, `storage_object_revisions`, or `storage_topology_snapshots` tables.

---

#### 1. Authoritative Control-Plane Tables (PostgreSQL)

Physical storage metadata and recording configuration live in the following PostgreSQL tables (`apps/center/migrations/versions/0009_storage_drafts_lifecycle.py` & `0010_storage_model_recording.py`):

| Table | Role |
|---|---|
| `storage_objects` | Managed catalog of TDengine objects (`object_type`: `database`, `stable`, `subtable`), storing `physical_db`, `physical_name`, `parent_id`, `parent_name`, `display_name`, `description`, `status` (`ACTIVE \| PAUSED \| RETIRED \| PURGED \| ERROR`), `schema_json`, `tags_json`, `recording_json`, `binding_revision`, and optimistic-locking `revision`. |
| `storage_object_drafts` | Uncommitted wizard drafts for creating/editing databases, supertables, and subtables before execution. |
| `storage_bindings` | Links canonical sources (`source_kind`: `signal \| model_field`) to target subtable columns with `row_assembly_policy` (`INDEPENDENT_EVENTS`, `LATEST_AS_OF_TRIGGER`, `TIME_BUCKET`, `EXACT_TIMESTAMP`, `ATOMIC_EVENT`), `source_data_type`, and `status` (`ACTIVE \| PAUSED \| RETIRED`). |
| `storage_operations` | Audit & state journal for physical DDL operations, bulk jobs, and Telemetry Reset lifecycle transitions (`DRAFT`, `VALIDATING`, `PLANNED`, `PREPARING`, `APPLYING`, `VERIFYING`, `APPLIED`, `FAILED`, `RECOVERING`, `CANCELLED`, `PENDING`, `RUNNING`, `COMPLETED`, `PAUSED_RETRYABLE` — migration `0009`; `FAILED_FENCED` belongs to `telemetry_generations.lifecycle_state`). |
| `storage_record_outbox` | Durable delivery/retry outbox for model-field writes into managed subtables (`CONFIRMED`, `PENDING`, `FAILED`). |
| `storage_field_state` | Last recorded per-binding state for `ON_CHANGE` / `INDEPENDENT_EVENTS` suppression (cleared on Telemetry Reset). |
| `storage_physical_registry` | Legacy compatibility fallback mapping logical items to physical TDengine tables (`tier = 'MANAGED'`). |

---

#### 2. Physical TDengine Layout & Friendly Naming Layer (`1.2.1`)

Every tenant owns one physical database `fx_t_<tenant_hex>` (default `KEEP 30d`, `PRECISION us`) containing:
- **6 System Supertables (`SYSTEM_STABLES`):** `op_float64`, `op_int64`, `op_bool`, `op_string`, `op_json`, `model_snapshots` plus their system child tables (`op_*`, `ms_*`).
- **User-Managed Supertables & Subtables:** e.g. 7 MES supertables (`st_energy_value`, `st_machine_condition_value`, `st_machine_other_value`, `st_machine_process_change`, `st_machine_state_change`, `st_production_order_change`, `st_production_order_progress`) and 324 managed subtables.

##### Physical Integrity vs Human-Readable `display_name`
- Physical identifiers (`fx_t_<hex>`, `op_*`, `ms_*`, `st_*`) are immutable across SQL/DDL, Historian tokens (`subtable:<db>.<table>`), Ingestion workers, and multi-tenant isolation.
- UI surfaces (Topology Knowledge Graph, 3-level Objects Tree, Object Drawer, Object Detail Page) display `display_name` as the primary label and `physical_name` as a monospace secondary badge.
- System objects without rows in `storage_objects` resolve friendly `snake_case` display names via `SYSTEM_DISPLAY_NAMES` in `apps/center/src/factorix/modules/storage_objects.py`:
  - `fx_t_<hex>` -> `factorix_telemetry_main`
  - `op_float64` -> `signal_numeric_float`
  - `op_int64` -> `signal_numeric_int`
  - `op_bool` -> `signal_boolean`
  - `op_string` -> `signal_text`
  - `op_json` -> `signal_json_payload`
  - `model_snapshots` -> `data_model_snapshots`
  - System child subtables (`op_*`, `ms_*`) resolve dynamically from `signal_definitions` and `output_groups` labels.

---

#### 3. Live Reconciliation & Drift Classification

Reconciliation is computed live on read by `StorageTopologyService` (`apps/center/src/factorix/modules/storage_topology.py`) and `td_objects.py` (`apps/center/src/factorix/transport/http/routers/storage/td_objects.py`) by joining TDengine `information_schema` (`ins_databases`, `ins_stables`, `ins_tables`, `DESCRIBE`) against PostgreSQL `storage_objects` and `storage_bindings`:

| Drift Status | Source | Meaning |
|---|---|---|
| `OK` | `_drift()` | Physical TDengine schema (columns + tags) matches the desired `storage_objects.schema_json` / `tags_json`. |
| `SCHEMA_MISMATCH` | `_drift()` | Physical TDengine columns or tags diverge from `storage_objects` desired metadata. |
| `UNMANAGED` | `_drift()` | Physical object exists in TDengine without a matching row in `storage_objects` (non-system). |
| `SYSTEM` | `_drift()` | Platform-managed tenant database, `SYSTEM_STABLES`, or `op_*`/`ms_*` child subtable (protected from alter/retire/drop via HTTP `403 SYSTEM_OBJECT`). |
| `MISSING_PHYSICAL` | `DriftStatus` | Desired row exists in PostgreSQL `storage_objects`, but the physical TDengine table is absent. |
| `UNKNOWN` | `DriftStatus` | TDengine probe unavailable or transient metadata read error. |

---

#### 4. Concurrency, Deletion & Recording Guarantees

1. **Optimistic Locking (`STO-18`):** `PATCH /api/v1/storage/td/objects/{object_id}` performs an atomic SQL `UPDATE storage_objects ... WHERE id = :id AND tenant_id = :tenant_id AND (:expected_rev IS NULL OR revision = :expected_rev)`, returning HTTP `409 VERSION_CONFLICT` when concurrent edits race.
2. **Forced Supertable Deletion:** Deleting a managed supertable with `force=true` retires both direct bindings and all child subtable rows in `storage_bindings` (`status = 'RETIRED'`), preventing orphan `ACTIVE` bindings.
3. **Engine Capabilities (`STR-CAP-01`):** `GET /api/v1/storage/engines` reports `tdengine.features.composite_key: true`, matching `TDengineCapabilities.COMPOSITE_KEY`.


---

### PostgreSQL Read-Only Explorer

**Branch:** TDengine-RabbitMQ-Stoorage-Historian  
**Source baseline:** 400dba192eb13be30806dbacb1568ffff23ae26b  
**Last updated:** 2026-11-12

---

#### 1. Overview & Business Intent

FactoriX uses PostgreSQL 17 as its core control plane, storing user accounts, factory hierarchy, connection configurations, signal definitions, data model formulas, and the physical storage schema registry.

While TDengine is the high-throughput time-series engine, system engineers often need visibility into the relational control plane to understand system metadata, verify foreign key relationships, inspect signal-to-connection mappings, and debug configuration issues.

The **PostgreSQL Read-Only Explorer** provides this visibility directly within `Storage Management` (`/historian/storage`) via the Engine Switcher tab:
- **Engine Switcher:** `[ TDengine (Managed) ]` | `[ PostgreSQL (Read Only) ]`
- **Explicit Read-Only Guarantee:** Strictly read-only at the UI, API, and database permission layers.
- **Security Perimeter:** Automatic masking and denylist protection for secrets, passwords, tokens, and sensitive system state.

---

#### 2. Security Perimeter & Allowlist / Denylist Rules

To ensure that internal secrets and sensitive user credentials are never exposed, the PostgreSQL Explorer enforces three layers of defense:

##### Layer 1: Table & Schema Denylist (Server-Side)
The following tables (`SENSITIVE_TABLES` in `apps/center/src/factorix/platform/pg_explorer_role.py`, used by the explorer and by the read-only role grants) are hidden from the table list and refused for preview and count:
- `admin_accounts`, `sessions`, `password_reset_codes`, `login_throttle` (credentials and sign-in state)
- `secret_store` (connection credentials)
- `audit_events`, `peer_trust`, `pairing_sessions` (audit trail and fleet trust material)
- `alembic_version`

A preview or count request for one of these tables fails with `403` (`ACCESS_DENIED`).

##### Layer 2: Column Masking & Redaction
For tables that are visible (e.g., `connections`, `signal_definitions`), columns matching sensitive naming patterns are automatically masked:
- `*password*`, `*secret*`, `*token*`, `*credential*`, `*private_key*`
- Masked values appear in data preview as `********`.

##### Layer 3: Database Role Privileges (Least Privilege)
Every explorer request runs in one transaction that starts with:
```sql
SET TRANSACTION READ ONLY;
SET LOCAL ROLE factorix_explorer_ro;   -- when the application login may use the role
```
- `factorix_explorer_ro` (migration `0015_explorer_ro_role`, `apps/center/src/factorix/platform/pg_explorer_role.py`) is a `NOLOGIN` role with `USAGE` on the application schemas and `SELECT` on every table / view **except** the Layer 1 tables (the same `SENSITIVE_TABLES` list) and views that read one of them. The application login is granted the role.
- PostgreSQL therefore refuses a sensitive table by itself (`42501`, answered `403 EXPLORER_NOT_GRANTED`) even if the Layer 1 check were bypassed, and refuses every write twice (read-only transaction, and the role has no INSERT / UPDATE / DELETE / DDL privilege).
- No default privileges: a table created by a later migration is not readable through the explorer until that migration calls `provision_explorer_role` again (opt-in, never by accident).
- Fallback (legacy profile only): where the database user can neither create the role (no `SUPERUSER` / `CREATEROLE`, e.g. the single-container appliance) nor use an existing one, the migration logs a warning and succeeds, the explorer keeps the read-only transaction, and `GET /api/v1/storage/pg/status` answers `privilege_isolation: false` (the explorer banner says so).
- Managed/protected profile (`FACTORIX_SECURITY_PROFILE=managed`): when `factorix_explorer_ro` is missing or not usable by the runtime login, every explorer call (including status) fails closed with `503 EXPLORER_ROLE_REQUIRED`; it never falls back to the application role/session.
- Managed runtime least privilege: `002_managed_roles.sql` creates owner/migrator/app/explorer roles with a read-only default, and `003_managed_grants.sql` (run by the migrator after Alembic) applies a per-table INSERT/UPDATE/DELETE matrix. `audit_events` is SELECT/INSERT only (health-noise pruning uses fixed-type bounded owner function `factorix_prune_audit_noise`), `alembic_version` is SELECT only, and `observations` has no UPDATE privilege. Observation partitions are pre-provisioned by the post-migration maintenance job; managed runtime never issues DDL and fails closed for missing partitions.
- Downgrade revokes the grants of this database and drops the role (kept with a warning if another database of the same cluster still grants it something).

---

#### 3. UI Capabilities & Views

When the user selects `PostgreSQL (Read Only)` in Storage Management, the UI provides:

##### 3.1 Database & Schema Tree (Left Sidebar / Accordion)
- Hierarchical tree: Database (`factorix`) → Schemas (`public`, etc.) → Tables & Views
- Search filter by table name
- Row count estimate chip next to each table name

##### 3.2 Main Content Panes (Tabs)
1. **Columns & Schema:**
   - Table columns: `Column Name`, `Data Type`, `Nullable`, `Default Value`, `Primary Key (PK)`, `Foreign Key (FK)` target.
2. **Relationships (ERD Canvas):**
   - Interactive canvas showing verified foreign keys as solid directed lines.
   - Distinct legend: Solid line = `FOREIGN_KEY (pg_constraint)`. No fabricated TDengine-style relationships are drawn here.
   - Pan, zoom, fit, and node focus.
3. **Indexes & Constraints:**
   - Unique constraints, primary keys, and B-tree/GIN indexes with indexed columns.
4. **Data Preview:**
   - Paginated preview table (default 50 rows, at most 200, `limit` / `offset` pagination).
   - Preview statement timeout 5000 ms; exact count (`Count exactly`) 10 s.
   - Read-only watermark badge: `READ-ONLY VIEW • MUTATIONS DISABLED`.

---

#### 4. API Endpoints

All endpoints require a signed-in administrator session (`apps/center/src/factorix/transport/http/routers/storage/pg_explorer.py`):

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/v1/storage/pg/status` | `read_only_transaction`, `privilege_isolation` (queries run as `factorix_explorer_ro`), `role`, `detail` |
| `GET` | `/api/v1/storage/pg/schemas` | List all visible schemas in the control plane database |
| `GET` | `/api/v1/storage/pg/tables?schema=public` | List visible tables with approximate row counts |
| `GET` | `/api/v1/storage/pg/tables/{schema}/{table}` | Column definitions, types, nullability, PK/FK flags |
| `GET` | `/api/v1/storage/pg/preview/{schema}/{table}?limit=50&offset=0` (also `/api/v1/storage/pg/preview?schema=&table=`) | Sanitized paginated data preview |
| `GET` | `/api/v1/storage/pg/count/{schema}/{table}` | Exact `count(*)` in a read-only transaction (504 `COUNT_TIMEOUT` after 10 s) |
| `GET` | `/api/v1/storage/pg/relationships?schema=public` | Tables plus graph edges of genuine PostgreSQL foreign keys |

---

#### 5. Defensive Verification Matrix

| ID | Test Scenario | Expected Outcome |
|---|---|---|
| `PG-001` | User switches to PostgreSQL engine | Engine tab shows `PostgreSQL (Read Only)`; mutation buttons are hidden. |
| `PG-004` | Inspect `signal_definitions` schema | Columns, types, and FK to `resources` displayed accurately. |
| `PG-006` | Forged POST/PUT/DELETE request to PG explorer API | Returns `405 Method Not Allowed` or `403 Forbidden`. |
| `PG-007` | SQL injection attempt in preview filters | Parameterized query protects DB; error returned cleanly without leaking stack trace. |
| `PG-008` | Direct API request for `admin_accounts` | Returns `403` (`ACCESS_DENIED`). |
| `PG-010` | Long-running query / large table preview | Statement timeout fires (5 s preview, 10 s exact count → 504 `COUNT_TIMEOUT`) without locking DB. |
| `PG-014` | TDengine container down, PG container up | PostgreSQL Explorer operates normally; TDengine tab shows degraded status banner. |


---

## Phần VI — Kiểm thử


---

### Isolated Test & QA Environment Specification

> **Golden Safety Rule:** The production appliance container `factorix-appliance` (`:8080`, Docker volume `factorix-data`) and hardware OT host `pc03` (`192.168.2.108`) are **strictly off-limits** for automated/destructive tests. All development, fault injection, scale benchmarks, telemetry reset tests, backup/restore rehearsals (with `pc03` blocked), and Playwright E2E tests run exclusively on isolated Docker Compose stack **`docker-compose.test.yml`** (`project: factorix-storage-e2e` or `-p factorix-qa`).

---

#### 1. Environment Separation Matrix

| Resource | Production / Live Target (DO NOT TOUCH) | Isolated Dev & QA Stack (`docker-compose.test.yml`) |
|---|---|---|
| Compose File | `docker-compose.yml` | `docker-compose.test.yml` |
| HTTP Web / API Port | `127.0.0.1:8080` (`factorix-appliance`) | `127.0.0.1:8081` (`factorix-test-appliance`, `--profile acceptance`) |
| Database Name | `factorix` (`127.0.0.1:5432`) | `factorix_test` (`127.0.0.1:15432`) |
| Destructive Test Flag | Unset / disallowed | `FACTORIX_ENABLE_DESTRUCTIVE_TESTS=YES_I_USE_EPHEMERAL_DB` |
| PostgreSQL Volume | `factorix-pg-data` | Disposable volume `e2e_pg_data` (project-scoped) |
| RabbitMQ Service | `factorix-rabbitmq` (`:5672`, Mgmt `:15672`) | `rabbitmq-test` (`rabbitmq:4.4-management-alpine`, AMQP `127.0.0.1:15673`, Mgmt `127.0.0.1:15674`) |
| TDengine Service | `factorix-tdengine` (`:6041`) | `tdengine-test` (`tdengine/tsdb:3.4.3.9`, WebSocket `127.0.0.1:16041`) |
| OT Sources | Live `pc03` (`192.168.2.108`) | Isolated mock simulators in `tests/simulators/` (`--profile sim`: Modbus `:15020`, OPC UA `:14840`, MQTT `:11883`, HTTP `:18443`, WS `:18765`, Control `:19000`) |

##### Starting the Full Isolated QA Stack (Non-Colliding Ports)
```powershell
docker compose -p factorix-qa -f docker-compose.test.yml --profile acceptance --profile sim up -d --build
```

##### Docker subnet rules (must not collide with the plant LAN)

The OT LAN in this lab is `192.168.2.0/24` and the host is `192.168.2.201`. A Docker network whose
subnet *contains* that range silently steals container traffic: the packet is routed into the bridge
instead of the default gateway, so every container connection to `pc03` times out while the host
itself still reaches it. This happened on 2026-12-03 with a hand-made `192.168.0.0/20` network: all
five PC03 connections went `DEGRADED/NETWORK` at the exact minute that network was created.

Rules:
- Never create a Docker network on `192.168.0.0/16` while testing against a real plant.
- Keep test networks inside the Docker defaults (`172.17.0.0/16` … `172.31.0.0/16`).
- Diagnose from inside the VM, not from the host: `docker run --rm --network host <image> cat /proc/net/route`
  and delete any route that covers the plant LAN.

##### Local test runs behind a system HTTP proxy

This host has `HTTP_PROXY/HTTPS_PROXY=http://127.0.0.1:56859` and an empty `NO_PROXY`, which makes
loopback HTTP calls (e.g. the RabbitMQ management probe in the integration suite) return `400`
`Direct IP access is not allowed`. Run local tests with:

```powershell
$env:NO_PROXY="127.0.0.1,localhost"; $env:HTTP_PROXY=""; $env:HTTPS_PROXY=""
```

This is a host setting; it must not be "fixed" by weakening the test or the appliance's proxy checks.

##### Integration runs must export `PYTHONPATH`

Several Edge Review tests spawn a **child Python process** (abrupt-exit recovery, worker restart).
That child inherits the environment, but not the parent's `sys.path`, so without `PYTHONPATH` it dies
with `ModuleNotFoundError: No module named 'factorix'` and the test reports the misleading
`Failed: Worker exited before becoming ready`. Export the source roots before running:

```powershell
$env:PYTHONPATH=".;apps/center/src;apps/acquisition/src;apps/shared/src"
```

Confirmed on 2026-12-03: the two `test_real_subprocess_abrupt_exit_recovery_r01` variants failed with
that message and passed unchanged (`2 passed in 63.50s`) once `PYTHONPATH` was exported.

##### Integration runs must also override `.env`

`apps/center/tests/integration/conftest.py` seeds defaults with `os.environ.setdefault`, so values
already present — including the production `.env` — win. Point every URL at the isolated stack
explicitly (`FACTORIX_DATABASE_URL`, `FACTORIX_RABBITMQ_URL`, `FACTORIX_RABBITMQ_MGMT_URL`,
`FACTORIX_TDENGINE_DSN`) or the production-target guard refuses the run with
`FACTORIX_RABBITMQ_MGMT_URL points at the production host 'factorix-rabbitmq'`.

---

#### 2. Destructive Test Safety Guard (`tests/safety/test_destructive_guard.py`)

Any test or script that resets data, truncates tables, or purges broker/TSDB state MUST call `check_destructive_test_db_guard(database_url, env_flag)` first, requiring:
1. `FACTORIX_ENVIRONMENT=test`
2. `FACTORIX_ENABLE_DESTRUCTIVE_TESTS=YES_I_USE_EPHEMERAL_DB`
3. Database name matches `_test`, `-test`, `_ephemeral`, `-ephemeral`, `factorix_test`, `factorix_ci`, `test_db`, or `ephemeral`.

Note: `FACTORIX_ENVIRONMENT` only accepts `development`, `test`, or `production`.

---

#### 3. Pinned Infrastructure Images

| Service | Pinned Image Tag | Purpose |
|---|---|---|
| PostgreSQL | `postgres:17-alpine` | Control plane & isolated QA restore verification (`:15432`) |
| RabbitMQ | `rabbitmq:4.4-management-alpine` | Quorum Queue ingress broker (`:15673`) + management HTTP API (`:15674`) — same image as `docker-compose.yml` & CI |
| TDengine | `tdengine/tsdb:3.4.3.9` | TSDB engine + `taosadapter` REST/WebSocket (`:16041`) — same image as `docker-compose.yml` & CI |

---

#### 4. Verification Runners

- **Local Python Test Runner:** `pytest` inside repo `.venv` against `postgres-test`/`:15432`, `rabbitmq-test`/`:15673` (mgmt `:15674`), and `tdengine-test`/`:16041`.
- **Browser Automation Runner:** Chromium / Playwright against built production bundle served by `factorix-test-appliance` (`http://127.0.0.1:8081`) in desktop (`1440x900`) and mobile (`390x844`) viewports.


---

### Golden API & Behavior Contracts (5 Core Navigations)

Captured live against baseline appliance (`1cd21f38`) at `2026-11-10T10:15Z` into protected artifact `C:\Users\Ave-T14-001\Desktop\FactoriX\backup\golden-api-baseline-20261110_171156.json`. Zero breaking schema/type changes are permitted across the 5 existing navigation domains (`Overview`, `Factory Model`, `Data Collector`, `Data Models`, `Coming Soon`).

**Snapshot, not the current navigation (2026-12-10):** this capture (baseline `1cd21f38`, 2026-11-10) predates the
Dashboard and Edge work. The current sidebar is Overview · Asset Model · Data Collector · Data Models ·
Historian & Storage · Dashboard · Alarms & Events · Analytics · Reports · Administration (plus Edge on an `EDGE`
installation) — `apps/web/src/components/shell/Sidebar.tsx`; `golden/routes.txt` is authoritative for paths.

---

#### 1. Captured Endpoint Response Contracts (`29/29 HTTP 200`)

| Endpoint | Top-Level JSON Keys / Type | Item / Inner Field Contract Highlights |
|---|---|---|
| `GET /api/v1/auth/status` | `admin_exists`, `bootstrap_enabled`, `setup_code_required`, `appliance` | Boolean flags; never exposes tokens |
| `GET /api/v1/auth/me` | `admin_id`, `tenant_id`, `login`, `email`, `full_name`, `locale`, `timezone`, `role` | Preserved user identity; reset never invalidates or forces `/register` |
| `GET /api/v1/sites` | `items` | `id`, `tenant_id`, `code`, `name`, `timezone`, `created_at` |
| `GET /api/v1/resource-types` | `items` | Preserved hierarchy resource types |
| `GET /api/v1/hierarchy-presets` | preset object | Unchanged preset hierarchy structure |
| `GET /api/v1/resources?view=all&limit=1000` | `items` (`16` active / `28` all incl. archived) | Exact UUID preservation across Factory Model & Graph |
| `GET /api/v1/resources?view=tree&limit=1000` | tree structure | Preserved parent-child topology |
| `GET /api/v1/graph/neighbors?resource_id=...` | `nodes`, `edges`, `truncated`, `as_of` | Preserves Knowledge Graph pan/zoom/neighbors |
| `GET /api/v1/connector-types` | `items` | Compare keys and capabilities with the [shared protocol catalog](../apps/shared/src/factorix_core/protocol_catalog.py), currently twelve protocols. |
| `GET /api/v1/connections` | `items` (`5` active) | `id`, `name`, `protocol`, `endpoint_redacted`, `edge_id`, `site_id`, `health`, `status`, `last_error`, `last_success_at`, `version`, `config_json`, `secret_configured`, `edge_name`, `signal_count`, `messages_per_min`, `interval_ms`, `protocol_key`, `config`, `active_binding_count`, `edge_health`, `effective_health` *(secrets always masked; `edge_*` adapter preserved gracefully until S17 UI migration)* |
| `GET /api/v1/signals?limit=1000` | `items` (`336` active; `enabled=true`) | `id`, `key`, `display_name`, `data_type`, `unit`, `category`, `resource_id`, `version`, `expected_interval_ms`, `resource_code`, `resource_name`, `path_code`, `connection_id`, `connection_name`, `connection_protocol`, `connection_status`, `edge_id`, `edge_name`, `address_kind`, `address_json`, `source_ordinal`, `job_id`, `binding_enabled`, `signal_id`, `enabled`, `source` |
| `GET /api/v1/observations/latest?signal_ids=...` | `items` | `tenant_id`, `signal_id`, `resource_id`, `observation_id`, `value_type`, `value_json`, `unit`, `quality`, `event_time`, `received_time`, `source_time`, `config_revision`, `origin`, `last_good_value_json`, `last_good_event_time`, `updated_at`, `key`, `display_name`, `expected_interval_ms`, `nullable`, `value`, `source_quality`, `freshness`, `effective_status`, `reason_code`, `evaluated_at`, `stale_after_ms`, `last_good`, `raw_quality` |
| `GET /api/v1/signals/{id}/latest` | single object | Same exact `29`-field contract as `observations/latest.items[0]` |
| `GET /api/v1/signals/{id}/usage` | `signal_id`, `models` | Referenced Data Models using `{model_id, ...}` |
| `GET /api/v1/observations/history?signal_id=...&from=now-15m` | `items`, `next_cursor`, `downsampled` | `id`, `event_uid`, `event_time`, `received_time`, `source_time`, `value_type`, `value_json`, `unit`, `quality`, `origin`, `config_revision`, `value` |
| `GET /api/v1/observations/aggregate?...` | `fn`, `bucket_ms`, `buckets`, `empty_buckets`, `quality_policy` | Bucket items: `signal_id`, `bucket`, `value`, `good_count`, `sample_count` *(exact full-fidelity counts & sample-weighted average served from TDengine Operational History)* |
| `GET /api/v1/data-models` | JSON array (`36` active models) | `id`, `name`, `description`, `sample_ms`, `state`, `version`, `field_count`, `ref_count`, `machines`, `machine_ids`, `created_at`, `updated_at`, `last_sampled_at`, `error_count`, `body` |
| `GET /api/v1/data-models/{id}` | object (`spec`, `issues`, `latest`) | Full v2 `spec` tree + validation issues + live body |
| `GET /api/v1/data-models/{id}/latest` | `body`, `sampled_at`, `errors`, `fields`, `quality` | Current computed JSON object with key order preserved |
| `GET /api/v1/data-models/{id}/snapshots` | JSON array (up to `5` / `SNAPSHOT_KEEP`) | `sampled_at`, `body`, `errors`, `error_count` |
| `GET /api/v1/data-models/catalog` | `types`, `resources` | Hierarchy picker catalog for Data Model rules |
| `GET /api/v1/data-models/rules/functions` | function spec map | Includes `value_at`, `ts`, `latest_ts`, `now`, arithmetic, filters |
| `GET /api/v1/overview` | summary KPI object | `resources`, `machines`, `active_connections`, `connections_online`, `connections_idle`, `connections_degraded`, `connections_paused`, `connections_working`, `connections_total`, `collector_status`, `data_collection_status`, `last_data_at`, `ingest_per_minute`, `messages_per_min`, `generated_at`, `connection_health`, `recent_errors` |
| `GET /api/v1/storage/overview` | TSDB health summary | `observations`, `oldest`, `newest`, `ingest_per_minute`, `quality`, `quarantine`, `dedup_keys`, `backlog`, `disk_bytes`, `approximate`, `note` |
| `GET /api/v1/storage/ingestion-health` | lightweight metrics | `ingest_per_minute`, `quarantine`, `dedup_keys`, `newest` |
| `GET /api/v1/commissioning` | `items` | `id`, `connection_id`, `status`, `error_code`, `diagnostic`, `started_at`, `completed_at`, `stages_json`, `connection_name`, `protocol` |
| `GET /api/v1/audit-events?limit=20` | `items`, `next_cursor`, `has_more` | `id`, `event_type`, `actor_id`, `entity_type`, `entity_id`, `before_json`, `after_json`, `correlation_id`, `occurred_at`, `severity` |

---

#### 2. Semantic Invariants Enforced by Tests

1. **15-Minute Sparklines (`SignalSparkline.tsx`):** Even when user-created designs use `ON_CHANGE` recording (skipping unchanged values), `GET /api/v1/observations/history` and `GET /api/v1/observations/aggregate` return full-fidelity operational samples / sample counts without showing artificial gaps or wrong denominators.
2. **Staleness / Reconnect Separation:** `last_acquired_at` (updated on every valid acquisition, even identical values) determines `FRESH` vs `STALE`, never `last_value_changed_at`.
3. **Time Ordering:** `event_time = received_time` (acquisition timestamp); `source_time` is preserved metadata (`value_at` / provenance) and delayed `source_time` does NOT false-downgrade fresh acquisitions to `BAD`/`STALE`.
4. **Data Model `value_at()` Lookup:** `6/36` active models align signal values at `ts(other_signal)`. The Operational History tier + TDengine lookup MUST match PostgreSQL baseline semantics when identical samples are present.
5. **Safe Revert Compatibility:** Old `{ "confirm": "REVERT" }` requests are explicitly rejected (`400`/`422`); resets require the two-phase `preview` -> `execute` workflow with `CLEAR TELEMETRY`, admin password re-auth, signed preview hash, and keep all protected IDs/schemas intact.


---

### Storage & Historian Test Matrix (264 Scenarios)

**Branch:** TDengine-RabbitMQ-Stoorage-Historian  
**Source baseline:** 400dba192eb13be30806dbacb1568ffff23ae26b  
**Last updated:** 2026-11-12

---

#### 1. Test Suite Summary

The testing framework covers **264 test scenarios** categorized across 14 distinct functional domains as specified in Master Plan §10. This matrix is a test plan: the scenario registry `reports/test-results.json` it refers to is not part of the repository (generated evidence was removed on 2026-11-25, see mục *Nghiệm thu & phát hành* của `README.md` gốc), and execution results are delivered with each handover.

| Domain Category | Prefix | Total Scenarios | Focus Area |
|---|---|---|---|
| Navigation & Routing | `NAV` | 15 | Two-child sidebar, deep links, route redirects, refresh state |
| Storage Overview & Topology | `MGT` | 20 | Actual TDengine canvas, zoom/pan, context menus, health badges |
| Database Wizard A1–A3 | `DB` | 14 | 3-step creation, identifier safety, precision, idempotency |
| Supertable Wizard B1–B6 | `ST` | 26 | Column editor, tags, source mapping, recording, code round-trip |
| Subtable Wizard C1–C5 | `SB` | 14 | Parent selection, static tags, three-perspective binding, review |
| Unified Source Picker | `SRC` | 20 | Hierarchy, Collector, Models perspectives, canonical IDs, types |
| Row Assembly & Timestamps | `TIME` | 15 | Mixed raw+derived cadences, as-of trigger, time bucket, gaps |
| PostgreSQL Explorer (Read-Only) | `PG` | 14 | Denylist protection, column masking, ERD, read-only guarantees |
| Recording & Durability | `REC` | 24 | RabbitMQ quorum, publisher confirms, consumer ACK, TD engine |
| Historian Workspace | `HIST` | 18 | 4 tabs, trend chart, raw records, events, export jobs, quality |
| Safe Telemetry Reset | `RESET` | 16 | Telemetry wipe, epoch fencing, 100% configuration preservation |
| Regression Parity (5 Navs) | `PAR` | 20 | Overview, Factory Model, Collector, Models, Coming Soon parity |
| Hostile Testing & Accessibility | `UX-X` | 30 | Button spam, network drop, extreme zoom, keyboard nav, XSS |
| Performance & Contention | `PERF` | 18 | Idle CPU, ×10 scale, batching, formula cache, memory soak |
| **Total** | | **264** | |

---

#### 2. Test Execution Workflow

```mermaid
flowchart LR
    RUN["Test Runner / Playwright"] --> EXEC["Execute Scenario"]
    EXEC --> VERIFY{"Assert UI + DB + Logs"}
    VERIFY -->|Pass| PASS["Record PASS + Evidence"]
    VERIFY -->|Fail| FAIL["Capture Minimal Repro + Log Root Cause"]
    FAIL --> PATCH["Implement Targeted Fix"]
    PATCH --> RETEST["Regression Run"]
    RETEST --> VERIFY
    PASS --> JSON["Record result in the handover report"]
```

---

#### 3. Key Regression Gate Invariants

1. **Gate G-03 (Physical Truth):** TDengine topology canvas must reflect real database metadata from `SHOW`/`INFORMATION_SCHEMA`; zero client-side fallback fabrication permitted.
2. **Gate G-04 (Two-Nav UX):** Exactly two sub-navigation items under `Historian & Storage`: `Storage Management` and `Historian`.
3. **Gate G-06 (Raw + Derived Integrity):** Subtables containing both raw telemetry (1s) and model calculations (5s) must have explicit Row Assembly policies (`INDEPENDENT_EVENTS`, `LATEST_AS_OF_TRIGGER`, `TIME_BUCKET`, `EXACT_TIMESTAMP`).
4. **Gate G-07 (PostgreSQL Read-Only):** The PostgreSQL Explorer must be strictly read-only; tables containing secrets (`admin_accounts`, `secret_store`, `sessions`) are denied access at the API layer.
5. **Gate G-10 (5 Navs Parity):** Existing features (Overview, Factory Model, Data Collector, Data Models, Coming Soon) must retain 100% behavioral and visual parity.
6. **Gate G-11 (Safe Revert):** `Revert To Zero` clears time-series data only; 5 Connections, 336 Signals, 36 Data Models, and physical TDengine schemas are 100% preserved.

---

#### 4. Test Reporting Contract

Scenario results reported in a handover follow this schema:
```json
{
  "test_id": "NAV-001",
  "category": "NAV",
  "description": "Log in and open sidebar; verify only 2 sub-items under Historian & Storage",
  "status": "NOT_RUN",
  "environment": "isolated-test-stack",
  "source_commit": "400dba192eb13be30806dbacb1568ffff23ae26b",
  "executed_at_utc": null,
  "steps": ["Open sidebar", "Check Historian & Storage children"],
  "expected": "Only Storage Management and Historian visible",
  "actual": null,
  "evidence_paths": []
}
```
Statuses: `NOT_RUN` (initial) → `PASS` / `FAIL` / `BLOCKED`.


---

### End-to-End Browser Walkthrough Guide (Computer Use & Automation)

**Branch:** TDengine-RabbitMQ-Stoorage-Historian  
**Source baseline:** 400dba192eb13be30806dbacb1568ffff23ae26b  
**Last updated:** 2026-11-12

---

#### 1. Overview & Setup Requirements

This runbook guides end-to-end browser walkthroughs and automated Playwright execution for testing the revised Storage Management and Historian workflows.

##### Prerequisites
- Active test appliance stack running via Docker Compose:
  - `factorix-appliance`: Web UI at `http://localhost:5173` (or port 8000 for backend)
  - `factorix-postgres`: Port 5432
  - `factorix-rabbitmq`: Port 5672 / 15672
  - `factorix-tdengine`: Port 6041 (REST) / 6030
- 5 protocol simulators active: Modbus TCP, OPC UA, MQTT, HTTP, WebSocket.
- Browser test dimensions: Desktop standard (1920×1080, 1440×900, 1280×800) and mobile viewport (375×812).

---

#### 2. Core Walkthrough Flows

##### Walkthrough 1: First-Time Physical TDengine Schema Creation (W1)

1. **W1.01 — Navigation Verification:**
   - Navigate to `http://localhost:5173`.
   - Log in using admin credentials.
   - Expand `Historian & Storage` in the sidebar.
   - **Verification:** Exactly two items appear: `Storage Management` and `Historian`.

2. **W1.02 — Storage Management Overview:**
   - Click `Storage Management` (`/historian/storage`).
   - Observe header: `+ New` button (with Database, Supertable, Subtable dropdown), `Refresh` button.
   - Engine switcher: `TDengine (Managed)` [selected] and `PostgreSQL (Read Only)`.
   - View switcher: `Topology` (canvas) and `Objects` (table).
   - KPI chips: Databases count, Supertables count, Subtables count.
   - **Verification:** Initial clean state shows empty canvas with `No storage objects configured yet` CTA.

3. **W1.03 — Create Database (Wizard A1–A3):**
   - Click `+ New → Database` (navigates to `/historian/storage/create?kind=database`).
   - **Step A1 (Basics):** Enter Name `factory_timeseries`, Description `Core factory telemetry`. Click `Next`.
   - **Step A2 (Storage Settings):** Select Precision `ms`, Retention `365 days`. Click `Next`.
   - **Step A3 (Review & Create):** Review generated DDL: `CREATE DATABASE factory_timeseries PRECISION 'ms' KEEP 365;`. Click `Create Database`.
   - **Verification:** Operation executes; user redirected to `/historian/storage`. Canvas displays new database node `factory_timeseries`.

4. **W1.04 — Create Supertable (Wizard B1–B6):**
   - Click `+ New → Supertable` (navigates to `/historian/storage/create?kind=stable`).
   - **Step B1 (Target & Basics):** Select Database `factory_timeseries`, Name `machine_telemetry`. Click `Next`.
   - **Step B2 (Columns):** `ts TIMESTAMP` is locked at top. Click `+ Add Column`:
     - Col 1: `raw_temperature` (DOUBLE, Nullable)
     - Col 2: `raw_pressure` (DOUBLE, Nullable)
     - Col 3: `derived_state` (VARCHAR 32, Nullable)
   - **Step B3 (Tags):** Click `+ Add Tag`: `resource_id` (VARCHAR 64). Click `Next`.
   - **Step B4 (Source Mapping Template):** Optional binding template. Select `Define later at subtable level`. Click `Next`.
   - **Step B5 (Recording & Retention):** Select Recording Mode `ON_CHANGE`. Click `Next`.
   - **Step B6 (Review & Publish):** Check DDL preview: `CREATE STABLE factory_timeseries.machine_telemetry (ts TIMESTAMP, raw_temperature DOUBLE, raw_pressure DOUBLE, derived_state VARCHAR(32)) TAGS (resource_id VARCHAR(64));`. Click `Publish Supertable`.
   - **Verification:** Node `machine_telemetry` appears inside `factory_timeseries` with schema inheritance line.

5. **W1.05 — Create Subtable with Multi-Source Row Assembly (Wizard C1–C5):**
   - Click `+ New → Subtable` (navigates to `/historian/storage/create?kind=subtable`).
   - **Step C1 (Parent & Identity):** Select STable `machine_telemetry`, Name `line1_m01`. Click `Next`.
   - **Step C2 (Tag Values):** Enter `resource_id = RES-LINE1-PUMP01`. Click `Next`.
   - **Step C3 (Bind Data Sources):**
     - Left pane: 3 tabs (`Hierarchy`, `Data Collector`, `Data Models`).
     - Select `Data Collector` tab → Modbus connection → drag `Temperature_Raw` to `raw_temperature`.
     - Select `Data Models` tab → Pump Health Model → drag `Operating_State` to `derived_state`.
   - **Step C4 (Row Assembly Policy):**
     - Select `LATEST_AS_OF_TRIGGER` with Trigger `raw_temperature` and `max_age_ms = 6000`.
     - Select Recording Mode `ON_CHANGE`.
   - **Step C5 (Review & Create):** Review DDL: `CREATE TABLE line1_m01 USING machine_telemetry TAGS ('RES-LINE1-PUMP01');`. Click `Create & Start Recording`.
   - **Verification:** Subtable appears under STable; active recording indicator turns green.

6. **W1.06 — Historian Verification:**
   - Navigate to `/historian/historian`.
   - In left panel, search and select `line1_m01`.
   - Trend chart renders multi-series line for `raw_temperature` and step-hold for `derived_state`.
   - Verify 4 tabs: `Trend`, `Records` (tabular rows), `Events` (quality transitions), `Saved Views & Exports`.

---

##### Walkthrough 2: Safe Telemetry Reset (`Revert To Zero`) (W2)

1. Navigate to Settings / Admin → `Clear Telemetry & Operational History`.
2. Inspect side-by-side preview:
   - **Will Be Cleared:** Subtable telemetry rows, cached latest values, export jobs.
   - **Strictly Preserved:** 5 Connections, 336 Signals, 36 Data Models, Storage Schemas.
3. Enter confirmation text `CLEAR TELEMETRY` and current admin password.
4. Click `Execute Reset`.
5. **Verification:**
   - Modal closes; page refreshes in place without logout or redirect to `/register`.
   - Signals Catalog shows signals present with `UNKNOWN`/`NO_DATA` status until next poll.
   - TDengine subtable row counts drop to 0; schema and column bindings remain intact.
   - Within 5–10 seconds, live simulators produce fresh observations; signals return to `GOOD` under the new epoch.

---

##### Walkthrough 3: PostgreSQL Read-Only Explorer (W3)

1. Open `Storage Management` (`/historian/storage`).
2. Switch engine tab to `PostgreSQL (Read Only)`.
3. Verify persistent `READ-ONLY VIEW` badge.
4. Select `public.signal_definitions`:
   - Inspect columns: `id`, `resource_id`, `signal_key`, `data_type`.
   - View ERD canvas: verify solid FK relationship to `resources.id`.
   - View Data Preview: rows render with pagination (25 rows/page).
5. Attempt access to protected tables:
   - In search bar, search `admin_accounts` or `secret_store`.
   - Verify table is omitted from listing or access is blocked with a 403 error banner.


---

---

## Phần VII — Nghiệm thu: 31 phát hiện review

Hai vòng review độc lập đã nêu 31 phát hiện (`EDGE-001`…`EDGE-023`, rồi `EDGE-024`…`EDGE-031`) về độ bền vững của
Edge, tính trung thực của dữ liệu sao chép, tính nhất quán của catalog, hành vi Historian/Storage và quy trình sao lưu.
Tất cả đã được đóng; mỗi phát hiện có một test tái hiện đúng chế độ hỏng tương ứng. Bảng dưới đây là phán quyết cuối
cùng, tổng hợp từ báo cáo nghiệm thu của hai vòng (báo cáo đầy đủ nằm trong lịch sử git).

| Finding | What was verified | Verdict |
|---|---|---|
| EDGE-001 | Outbox/latest state after a crash before ack; recovery of verified history — Unit `test_r01_failed_outbox_capture_records_explicit_gap`, `test_capture_does_not_claim_gap_was_committed_on_failure`; Int `test_real_pg_ingestion_outbox_rollback_and_dedup_r01`, `test_real_rabbitmq_unacked_channel_close_redelivers_r01`, `test_real_pg_td_capture_intent_reconciliation_components_r01`, `test_real_worker_restart_and_broker_exhaustion_r01`, `test_real_subprocess_abrupt_exit_recovery_r01[post-td-pre-pg]`, `[post-pg-pre-ack]` | PASS |
| EDGE-002 | Only successfully stored rows are forwarded (mixed success/permanent failure) — Unit `test_formula_latest_uses_older_success_when_newest_td_write_fails`; Int `test_real_worker_mixed_td_success_and_perm_failure_r02` | PASS |
| EDGE-003 | ACK withheld when Central TDengine write fails; bad hash rejected — Unit `test_r03_tdengine_outage_does_not_apply_history_or_advance_checkpoint`; Int `test_real_pg_tdengine_strict_ack_and_hash_rejection_r03` | PASS |
| EDGE-004 | Central Historian reads TDengine replica history, not PostgreSQL — Int `test_real_tdengine_composite_key_and_fidelity_r04_r05`, `test_real_pg_td_calculated_and_model_streams_r09_r10`; Unit `test_r10_model_recorded_representation_is_forwarded_to_capture` | PASS |
| EDGE-005 | Replica schema keeps `(ts, event_key)` composite key and per-stream subtables — Unit `test_r05_r04_replica_tdengine_schema_has_composite_key_and_isolated_subtable`; Int `test_real_tdengine_composite_key_and_fidelity_r04_r05` | PASS |
| EDGE-006 | Backfill pages local TDengine, retries a failed page, survives offline → reconnect — Unit `test_backfill_history_pages_retry_without_advancing`, `test_backfill_preview_on_edge_and_center`; Int `test_real_pg_td_backfill_30d_and_10k_cursor_r06_r07`, `test_real_pg_td_backfill_offline_to_reconnect_r08` | PASS |
| EDGE-007 | Calculated, model and managed records travel on their own streams with stable identity — Unit `test_r09_calculated_outputs_enter_operational_history_capture`, `test_managed_redelivery_uses_schema_specific_identity`, `test_r20_historical_replay_does_not_trigger_central_managed_recording`; Int `test_real_pg_td_calculated_and_model_streams_r09_r10` | PASS |
| EDGE-008 | Capture uses the active epoch; a pending reset retries and fences older rows — Unit `test_r11_pending_epoch_transition_retries_after_reconnect`, `test_r12_model_capture_after_reset_uses_active_epoch`; Int `test_real_pg_td_offline_epoch_transition_and_post_reset_model_r11_r12` | PASS |
| EDGE-009 | Denied nested fields stripped; policy change re-checked at send time — Unit `test_r13_filter_model_body_strips_denied_nested_fields`, `test_r14_policy_authorization_respects_ancestors_and_updates`, `test_r14_queued_backlog_excluded_at_send_time_after_policy_change`; Int `test_real_pg_nested_model_deny_and_policy_change_backlog_r13_r14` | PASS |
| EDGE-010 | Coverage reported PARTIAL when the window exceeds the replicated range — Unit `test_r15_partial_coverage_when_window_exceeds_replicated_range`; Int `test_real_pg_td_partial_coverage_r15` | PASS |
| EDGE-011 | Catalog delta emitted after pairing for create, rename and move — Int `test_real_pg_catalog_delta_create_rename_move_r16_r17` | PASS |
| EDGE-012 | Snapshot chunks bounded by both row count and 512 KiB — Unit `test_r18_catalog_snapshot_bounded_chunks`; Int `test_real_pg_catalog_100k_chunk_sizes_r18` | PASS |
| EDGE-013 | Center Data Model merges two Edge origins with effective quality/origin — Int `test_real_pg_enterprise_model_multi_edge_and_on_change_r19_r20` | PASS |
| EDGE-014 | Storage inventory exports the real schema, retention and recording counts — Unit `test_catalog_snapshot_includes_storage_inventory` (asserts `schema`, `retention_days=30`, `recorded_sources_count=2`, and that `size_bytes` is an explicit `None` rather than a fabricated number); browser: Storage Management shows `Databases 1`, `Supertables 13`, `Subtables 697`, search `ambient` → `12 objects match`, object `condition_aa10_01_ambient_temp` with alias **and** physical database, drawer agrees | PASS (UI: Edge role) |
| EDGE-015 | Only one background leader holds the advisory lock — Unit `test_r21_single_leader_lock_and_entrypoint_config`; Int `test_real_pg_background_leader_handoff_r21` | PASS |
| EDGE-016 | Edge-local pause survives a Center heartbeat — Unit `test_r22_edge_local_pause_survives_center_heartbeat`; Int `test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23` | PASS |
| EDGE-017 | Receiver rejects a malformed envelope / wrong content hash — Unit `test_replication_rejects_invalid_envelope`; Int `test_real_pg_tdengine_strict_ack_and_hash_rejection_r03` | PASS |
| EDGE-018 | Latest lane sends the newest value first and keeps history ordered — Int `test_real_pg_wan_backlog_latest_first_history_ordered_r26` | PASS |
| EDGE-019 | Checkpoint advances by sparse intervals, not a full rescan — Unit `test_checkpoint_advances_contiguous_ranges`, `test_r25_sparse_checkpoint_difference`, `test_r25_checkpoint_reconciliation`, `test_r25_checkpoint_response_preserves_catalog_and_scopes_telemetry`; Int `test_real_pg_td_stale_center_backup_checkpoint_repair_r25`, `test_real_pg_r25_repair_tracks_pruned_sparse_current_epoch` | PASS |
| EDGE-020 | Capture records a quota gap instead of summing the whole outbox — Unit `test_outbox_capacity_records_a_gap_without_enqueueing` | PASS |
| EDGE-021 | Fair inbox selection: one `WAITING_METADATA` group cannot starve the rest — Int `test_real_pg_fair_inbox_selection_no_starvation_r24` (500 waiting, 5 applied) | PASS |
| EDGE-022 | Heartbeat reports per-connection OT health, not "all healthy because the runtime is up" — Unit `test_r22_heartbeat_reports_real_ot_connection_health` (100 connections, 90 down → `healthy_connections=10`, `runtime_health=DEGRADED`, seven axes present), `test_r22_heartbeat_zeroes_connection_health_when_acquisition_down`, `test_r22_edge_local_pause_survives_center_heartbeat`; Int `test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23` (axes persisted) | PASS (data); the seven-axis **Center** overview page cannot be exercised on this Edge-only appliance — recorded as a scope limit, not a defect |
| EDGE-023 | Rotation lifecycle `PENDING_DELIVERY → DELIVERED → CONFIRMED` — Unit `test_center_pause_remains_effective_and_rotation_confirmation_returns_status`; Int `test_real_pg_pause_heartbeat_and_rotation_confirm_r22_r23` | PASS |
| EDGE-024 | Backfill preserves identity/quality/NULL/epoch and pages tied timestamps — Unit `test_recorded_backfill_keeps_identity_quality_and_pages_tied_timestamps`; Int `test_real_pg_td_recorded_metadata_and_stream_kind_r24_r28` | PASS |
| EDGE-025 | Entrypoint never disables durability — Unit `test_r21_single_leader_lock_and_entrypoint_config` (asserts `synchronous_commit = on`, no `= off`) | PASS |
| EDGE-026 | Replica signal/model binding resolves without fake ids; archived replica refused — Int `test_real_pg_replica_signal_and_model_binding_resolver_r26` | PASS |
| EDGE-027 | Same epoch/timestamp resolves by sequence — Int `test_real_pg_replica_latest_uses_sequence_tie_breaker_r27` | PASS |
| EDGE-028 | Recorded vs live stream labelling end to end — Int `test_real_pg_td_recorded_metadata_and_stream_kind_r24_r28` | PASS |
| EDGE-029 | Catalog deltas for connection, signal bulk, model, dashboard — Int `test_real_pg_connection_create_pause_archive_catalog_emitters_r29`, `test_real_pg_signal_bulk_and_model_catalog_emitters_r29`; Unit `test_publish_archive_delete_emit_catalog_changes` | PASS |
| EDGE-030 | Concurrent revisions are unique/contiguous; empty journal is revision 0; holes hold the prefix — Int `test_real_pg_catalog_revision_allocator_serialises_writers_r30`, `test_real_pg_catalog_revision_zero_and_contiguous_prefix_r30` | PASS |
| EDGE-031 | Historical script review and read-only PostgreSQL, spool and TLS probes, detailed in §7.4. See the [current backup contract](#backup-verification-restore--migration-rollback-runbook) for optional files, retention and drill scope. | PASS for the reviewed steps only. Full host recovery was outside that exercise. |

Các giới hạn phạm vi đã biết, không phải lỗi:

- Nhãn `Replicated live` / `Replicated recorded` không quan sát được trên một appliance chỉ đóng vai Edge
  (`replica_signals = 0`); hợp đồng dữ liệu được chứng minh bằng test tích hợp TDengine.
- Ở lần rà soát này, nhóm chỉ đọc phần `taosdump` trong `backup_appliance.ps1`. Bài [diễn tập trên dữ liệu tổng hợp](#3-isolated-recovery-and-reconciliation) bổ sung sau đó kiểm tra một quy trình phục hồi riêng. Kết quả này chưa xác nhận phục hồi bản sao lưu thực tế của từng hệ cài đặt.
- Nhánh PostgreSQL nhúng của `EDGE-025` chỉ được phủ bằng unit test; appliance tham chiếu dùng PostgreSQL ngoài.
- 299 ca nghiệm thu trong Master Plan vẫn ở trạng thái chưa xác minh và nằm ngoài phạm vi 31 phát hiện này.

---

## Phần VIII — Phụ lục lịch sử (nguyên văn)

Các tài liệu dưới đây được giữ **nguyên văn** để không mất dấu vết nghiệm thu và bối cảnh ra quyết định. Chúng mô tả
trạng thái tại thời điểm viết (baseline S00, tiến độ theo stage, bằng chứng benchmark và hai vòng review), nên có thể
nhắc tới tên nhánh, đường dẫn hoặc thành phần đã bị thay đổi sau đó. Khi mâu thuẫn với Phần I–VII, **Phần I–VII là bản
hiện hành**; phần này chỉ có giá trị lịch sử.



---

### Baseline System Manifest (Pre-Migration Freeze)

**Captured At (UTC):** `2026-11-10T10:15:31Z` (API golden capture finalized `2026-11-10T10:25Z`)  
**Source Control Base:** `main` @ `1cd21f384cd50ea8613dfcca26be6b93a86b5207`  
**Implementation Branch:** `TDengine-RabbitMQ-Stoorage-Historian` (branched from pinned `main` SHA)  
**Target Appliance:** `factorix-appliance` (`factorix:latest`, PG 17 volume `factorix-data`, HTTP `:8080`)  
**Protected Backup Location (Outside Git):** `C:\Users\Ave-T14-001\Desktop\FactoriX\backup\`

> **Security Notice:** Plaintext passwords, session cookies, encryption keys (`FACTORIX_DATA_KEY`), and raw OT credentials are excluded from this manifest and repository.

---

#### 1. Runtime & Software Versions Observed Live

| Component | Baseline Observation | Source / Evidence |
|---|---|---|
| PostgreSQL Engine | **PostgreSQL 17.11** (Debian `17.11-1.pgdg12+2`) *(Note: legacy `README.md` erroneously cited PG 16)* | `psql` / `Dockerfile` |
| Alembic Head | `0007_data_model_v2` | `alembic_version` table |
| Legacy Transport / Collector | Single container running `uvicorn factorix.transport.app:app` + supervised `python -m factorix_edge` | `infrastructure/docker/entrypoint.sh` |
| Python Runtime (Docker / Host) | Docker `python:3.12-slim-bookworm`; Host `.venv` Python 3.14 | `Dockerfile` / `.venv` |
| Frontend Stack | Vite 5.4.11 + React 18.3.1 + TypeScript 5.6.3 + `@xyflow/react` 12.12.1 | `apps/web/package.json` |
| Baseline Disk Headroom (Host C:) | `306 GiB` free / `652 GiB` total | Host filesystem check |

---

#### 2. Protected Configuration Inventory & Exact Parity Checksums

All active AND archived entities recorded below **MUST survive schema migration, Historian rollout, and `CLEAR_TELEMETRY_ONLY` resets with identical UUIDs and configuration definitions**.

| Entity Scope | Active / Running | Archived / Other | Total | Protected UUIDs SHA256 (sorted JSON array) |
|---|---:|---:|---:|---|
| `tenants` | 1 | 0 | **1** | `d153d5c584f0d43cdea167a311acc936b0b1b49e13c88f209e4ff6d8a5c1a191` |
| `sites` | 1 | 0 | **1** | `c137f3c3cee106997e5faf87e2a89bf3caa3b7986a701031fa6ab9d654bd3a1e` |
| `admin_accounts` (`dangtai`) | 1 | 0 | **1** | `8c6014b5f070944910bb7994a12afad6db4ff34debeab62b8ca3e9fb9202c731` |
| `resources` (Factory Model) | 16 | 12 (`ARCHIVED`) | **28** | `76809c39f838bebea67c3f64dbddc8b0f19b56240885a38deb456ae3abe55e46` |
| `connections` (PC03 OT Sources) | 5 (`ACTIVE`) | 2 (`ARCHIVED`) | **7** | `61da8fd3301b4bb76fa30753378262639a5cad624e1d3cb2d17a7b4e2f8439f8` |
| `signal_definitions` | **336** (`enabled=true`) | 8 (`ARCHIVED`) | **344** | `2d0d12fa37df26abc30d4066b1789b9a14619e3289d7eb7e1ca94a53fb6cac` |
| `output_groups` (Data Models) | **36** (`ACTIVE` & `RUNNING`) | 55 (`ARCHIVED`) | **91** | `cf94e9b844bd7a23a455f334703fd492fdefe7f1489fe8b50a841320bfb584de` |
| `secret_store` refs | 4 | 0 | **4** | `a69632fbd0133e43d89dae7579acecd9bef4875b2c5be4639d25ca28fb2810aa` |
| `acquisition_jobs` | 5 active / 2 archived | — | **7** | Linked 1:1 to `connections` |
| `formula_definitions` | 0 | 0 | **0** | Calculated logic currently stored inside Data Model v2 `spec_json` |
| `edge_nodes` *(retired in S04/S17)* | 1 (`Edge DongNai`) | 0 | **1** | Config preserved via `connections` before retiring Edge daemon |

##### Active Connections Breakdown (5 OT Protocols against PC03)

| Connection Name | Protocol | Interval (ms) | Bound Active Signals | Baseline Status |
|---|---|---:|---:|---|
| `PC03 Modbus TCP 502` | `modbus_tcp` | 1000 | 48 | `ACTIVE` / `HEALTHY` |
| `PC03 OPC UA 4840` | `opcua` | 1000 | 78 | `ACTIVE` / `HEALTHY` |
| `PC03 MQTT 1883` | `mqtt` | Event-driven | 144 | `ACTIVE` / `HEALTHY` |
| `PC03 HTTP 443` | `http` | 5000 | 18 | `ACTIVE` (observed intermittent timeout `DEGRADED` on `/operator-program` under baseline) |
| `PC03 WebSocket live` | `websocket` | 1000 | 48 | `ACTIVE` / `HEALTHY` |

##### Active Signals Breakdown (336 Signals)

- **By `data_type`:** `float64`: `240` | `int64`: `54` | `string`: `42` (Total: `336`).
- **By `expected_interval_ms`:** `1000 ms`: `318` | `5000 ms`: `18`.
- **Archived Signals:** `8` definitions retained cleanly (`total = 344`), excluded from active `/api/v1/signals?limit=1000` count `336`.

##### Active Data Models Breakdown (36 Running Models)

- **Total Active `output_groups`:** `36` (all `state = RUNNING`, `sample_ms = 1000`).
- **Total Fields / Signal References:** `540` fields across `408` `model_refs`.
- **Calculated Rules Present:** All `36` models include calculated fields; rule AST functions used in production models are `latest_ts`, `now`, `ts`, `value_at` (`6` models use `value_at(sigA, ts(sigB))` cross-signal temporal alignment). **Operational History MUST support `ts()` / `value_at()` lookbacks and 15m sparklines (`SignalSparkline.tsx`) without gaps caused by `ON_CHANGE` deduplication.**

---

#### 3. Baseline Data Plane Footprint (Reason for Migration)

| Metric | Live Measurement |
|---|---|
| PostgreSQL Total DB Size (`pg_database_size`) | `24,125,781,683` bytes (~`24.13 GB` / `22.47 GiB`) |
| `observations_2026_11` partition size | `21,914,886,144` bytes (~`21.9 GB`) |
| `ingest_dedup` table size | `2,477,858,816` bytes (~`2.48 GB`) |
| `observations` estimate (`pg_class` / `/storage/overview`) | `~30.2M` – `32.35M` rows (`3` monthly partitions: `2026_10`, `2026_11`, `2026_12`) |
| Ingest Throughput Observed | `~48,414` obs/min (`~807` obs/s burst / `~300` nominal) |
| Edge SQLite Outbox (`outbox.sqlite` `.backup()`) | `81,317,888` bytes (`~81.3 MB`; `46,946` pending at snapshot moment) |
| `latest_signal_state` | `344` rows (`~14.9 MB` incl. indexes/bloat) |
| `model_snapshots` / `model_state` | `5.98 MB` / `39` states (`1.07 MB`) |
| `observation_quarantine` | `855` rows (`352 KB`) |
| `retention_policies` | `0` rows |

---

#### 4. Verified Pre-Migration Artifacts & Restore Proof

1. **PostgreSQL Custom Dump (`pre-tdengine-config-20261110_171156.dump`):** `3,068,040` bytes (`--schema` + control-plane tables; excludes heavy `observations_*` partitions). **Verified restored cleanly into an ephemeral `postgres:17-alpine` container (`table_count=53`, `signals=344`, `output_groups=91`).**
2. **SQLite Outbox Online Backup (`pre-tdengine-outbox-20261110_171156.sqlite`):** `81,317,888` bytes captured safely via `sqlite3.Connection.backup()`.
3. **Observation Window Sample (`pre-tdengine-obs-sample-20261110_171156.csv`):** `5,569,962` bytes (schema/data sample).
4. **Golden API Response Baseline (`golden-api-baseline-20261110_171156.json`):** `1,183,417` bytes, all `29/29` key endpoints HTTP `200`.
5. **Pre-Cleanup Full Git Recovery Bundle (`factorix-precleanup-20261110_171156.bundle`):** `92,862,239` bytes (`SHA256: 2642A9F689F22CC49D9C6DBA6F5BD163153314F9B5FF54104058CFB4665C7BBB`), `git bundle verify` passed, archiving deleted branches `codex-review2` (`88393698`), `iiot-replace-frontend-review2` (`a3ee1cb5`), `new-frontend` (`c8619a5d`).
6. **Baseline Test Suites:** Python `pytest apps/center/tests/unit apps/edge/tests tests/safety -q` -> `600 passed`; Web `npm run check` -> `0 errors`.


---

### Current State Architecture (Pre-TDengine Baseline)

> **Historical document (state as of 2026-11-10).** Current behaviour: see [`README.md`](../README.md) và **Phần II** (ADR) của tài liệu này.

#### 1. Runtime & Data Flow Overview

On `main` (`1cd21f38`), the appliance packages PostgreSQL 17, FastAPI Center (`factorix.transport.app`), the React SPA, and an enrolled Edge daemon (`factorix_edge`) inside a single container (`infrastructure/docker/entrypoint.sh`), yet models Edge-to-Center synchronization as if Edge were a remote enrolled node:

```mermaid
flowchart TD
  OT["5 OT Sources on PC03<br/>Modbus TCP 502 · OPC UA 4840 · MQTT 1883 · HTTP 443 · WebSocket"]
  EDGE["factorix_edge Daemon<br/>Connectors + Jobs + Decoders + SQLite Outbox"]
  PG["PostgreSQL 17.11 (Single DB)<br/>Control Plane + observations_* (21.9 GB) + ingest_dedup (2.5 GB)<br/>latest_signal_state + model_snapshots + identity"]
  HTTP["Center HTTP Loopback<br/>POST /api/v1/edge-sync/observations<br/>GET /config, heartbeat, /commands"]
  WEB["React SPA<br/>Overview · Factory Model · Data Collector · Data Models · Coming Soon"]

  OT -->|"Poll / Subscribe"| EDGE
  EDGE -->|"Buffer HTTP batches"| EDGE
  EDGE -->|"POST localhost:8080/api/v1/edge-sync/*"| HTTP
  HTTP -->|"Synchronous writes + dedup + observations INSERT"| PG
  PG -->|"Poll/WebSocket /stream + 15m SQL queries"| WEB
```

#### 2. Identified Architectural Bottlenecks & Hazards

1. **Loopback Edge Enrollment & HTTP Sync Overhead (`apps/edge`, `modules/edge_sync.py`):**
   - `entrypoint.sh` enrolls `factorix_edge` on `127.0.0.1` via credential tokens, maintains a growing SQLite WAL file (`outbox.sqlite`, ~81 MB / 46.9k pending under stalls), polls config releases over HTTP, and posts small HTTP batches to `/api/v1/edge-sync/observations`.
2. **PostgreSQL Unbounded Time-Series Growth (`telemetry.py::_store_batch`):**
   - Every sample across 336 active signals (~300-800 obs/s) appends a row to monthly partitioned `observations_*` (~21.9 GB in Nov alone) plus `ingest_dedup` (~2.48 GB), generating heavy heap/index WAL traffic even though `synchronous_commit = off` was added as a mitigation.
3. **Destructive Legacy `Revert To Zero` (`identity.py::revert_to_zero` / `RevertToZeroModal.tsx`):**
   - Executes `TRUNCATE TABLE <all public tables except alembic_version> RESTART IDENTITY CASCADE`, wipes enrollment/outbox files, invalidates the user session, clears client state, and navigates to `/register` — violating the requirement to reset acquired telemetry **without** destroying Factory Model, Connections, Signals, Data Models, or admin accounts.
4. **Placeholder Historian & Storage UI (`Sidebar.tsx`):**
   - Currently sits under `Coming Soon` with disabled child labels (`Data Explorer`, `Storage Policies`, `Retention & Export`) mapped to `ComingSoonPage.tsx`.


---

### FactoriX — TDengine + RabbitMQ + Historian & Storage Implementation Progress

> **Historical document (state as of 2026-11-11).** Current behaviour: see **`README.md`** and **Phần II** (ADR) của `docs/README.md`.

**Branch:** `TDengine-RabbitMQ-Stoorage-Historian`  
**Base Commit (`main`):** `1cd21f384cd50ea8613dfcca26be6b93a86b5207`  
**Master Spec:** `C:\Users\Ave-T14-001\Downloads\plan.md`  
**Last Updated:** `2026-11-11T12:12:00+07:00`

> Legend: `PASS` = executed and verified against running/isolated target; `IN_PROGRESS` = active stage; `TODO` = not started; `FAIL` = defective gate under remediation; `BLOCKED` = external/hardware blocker recorded with evidence.

| Stage | Name | Status | Key Deliverables | Verification Command / Evidence |
|---|---|---|---|---|
| **S00** | Environment & Ownership Freeze | `PASS` | lịch sử git, `docs/architecture/{current-state,target-state}.md`, `docs/testing/{golden-contracts,test-environment}.md`, `Phần IV — Vận hành`; offline backups + restore verified in `C:\Users\Ave-T14-001\Desktop\FactoriX\backup\` | Ephemeral PG 17 restore verified; 29/29 Golden API endpoints HTTP 200; baseline unit+safety `600 passed`; web `tsc --noEmit` 0 errors |
| **S01** | Git Branch & CI Foundation | `PASS` | Branch `TDengine-RabbitMQ-Stoorage-Historian` from `main` (`1cd21f38`), old branches archived in verified bundle (`92.86 MB`) and pruned; isolated `docker-compose.test.yml` (PG 17 + RabbitMQ 4.0 + TDengine 3.3.6.13 all healthy), 5-protocol simulators (`tests/simulators/`) & expanded `.github/workflows/ci.yml` | `pytest tests/simulators apps/center/tests/unit apps/edge/tests tests/safety -q` -> `601 passed`; `tsc --noEmit` -> `0 errors`; Docker test stack healthy (`:15432`, `:15673`, `:16041`); Python 3.12 binary wheels verified |
| **S02** | Canonical Observation & Golden Contract Lock | `PASS` | `apps/center/src/factorix/domain/canonical.py` (`CanonicalObservation` v1, provenance redaction, deterministic UID, SLIs), `apps/center/src/factorix/modules/providers.py` (`LiveStateProvider`, `HistoricalValueProvider`, `ModelSnapshotProvider`, `RecordingPolicyEvaluator`), `test_canonical.py`, `test_golden_contracts.py` | `pytest apps/center/tests/unit apps/edge/tests tests/safety -q` -> `620 passed` |
| **S03** | RabbitMQ Transport (Initially Shadow) | `PASS` | `Phần V — Storage` + `docs/architecture/ADR-001..008`, `apps/center/src/factorix/platform/broker.py` (Quorum Queue topology, publisher confirms, `reject-publish` backpressure, manual ACK, DLX/DLQ, Mgmt/AMQP health probe), updated `settings.py` & `requirements.txt` (`aio-pika==10.2.3`, `taos-ws-py==0.7.1`, `PyYAML==6.0.3`), `test_broker_unit.py`, `test_broker.py` | `pytest apps/center/tests/unit apps/edge/tests tests/safety tests/simulators apps/center/tests/integration/rabbitmq -q` -> `628 passed` |
| **S04** | Local Acquisition Extraction (No Old Edge Daemon) | `PASS` | Standalone `apps/acquisition/` (`factorix_acquisition` package inheriting & hardening all 5 protocol connectors incl. offloaded HTTPS SSL context init, `jobs.py`, direct PG `ConfigProvider` w/ `LISTEN/NOTIFY` + `PgLeaderLock` F-26, `PgControlPlane` direct commissioning & health reporting, RabbitMQ `ObservationPublisher` w/ bounded SQLite WAL spool & epoch fencing); PG notify hooks in `collect.py` & `app.py`; `Dockerfile` & `entrypoint.sh` single-collector supervision toggle | `pytest apps/acquisition/tests/unit -v` -> `109 passed`; 2x `pytest apps/center/tests/integration/rabbitmq apps/acquisition/tests/integration -v` -> `11 passed` each with zero heartbeat warnings; `pytest apps/center/tests/unit apps/acquisition/tests/unit apps/edge/tests tests/safety tests/simulators -q` -> `732 passed`; web `tsc --noEmit` & `vite build` 0 errors |
| **S05** | TDengine POC & Schema Compiler | `PASS` | `apps/center/migrations/versions/0008_storage_and_historian.py` (`upgrade -> 0008` / `downgrade -> 0007` / `upgrade -> 0008` verified), `apps/center/src/factorix/platform/tdengine.py` (`TDEngineClient` over `taos-ws-py` with intra-batch `+1us` collision disambiguation, `\uXXXX` escaping, NaN isolation, reconnect), `storage_dsl.py` + `storage_compiler.py` (`SchemaCompiler` AST/Diff/DDL topological apply + `64,500`B row-width guard), `docs/storage/{storage-dsl,data-dictionary,version-matrix}.md` | `pytest apps/center/tests/unit/storage_ast apps/center/tests/integration/tdengine -v` -> `14 passed` (typed round-trip, partial NaN isolation, replay idempotency, intra-batch collision offset, ASOF `value_at`, `ALTER STABLE ADD COLUMN`, `taosdump` backup/restore, `x1`/`x10` benchmark up to `4,969 obs/s`); full regression suite -> `745 passed` |
| **S06** | Ingestion Refactor & Dual-Path Validation | `PASS` | `apps/center/src/factorix/ingestion/` + `apps/center/src/factorix/modules/ingestion_worker.py` (`IngestionWorker` & `PgIngestionStore`: RabbitMQ Quorum Queue consumer -> epoch fence -> UID idempotency -> TDengine durable write -> depth<=4 formula eval -> PG `latest_signal_state` & chunked NOTIFY -> manual ACK -> DLQ), `app.py` / `hub.py` runtime integration, hardened `acquisition` connectors/spool & integration teardown (`broker.py` + `test_acq_broker_delivery.py`), dual-path shadow PG parity & outage tests (`test_ingestion_worker.py`, `test_ingestion_e2e.py`) | `pytest apps/center/tests/unit apps/acquisition/tests/unit apps/edge/tests tests/safety tests/simulators -q -o faulthandler_timeout=30` -> `759 passed`; **2x** consecutive full integration runs (`apps/center/tests/integration` + `apps/acquisition/tests/integration`) -> `22 passed` (187.69s) & `22 passed` (358.74s) with 0 leaked TDengine DBs, 0 residual queues, 0 PG deadlocks/fatals; web `npm run check && npm run build` -> exit 0 |
| **S07** | Recording Policy & Operational History | `PASS` | `recording_policy.py` (`DefaultRecordingPolicyEvaluator`: `ON_CHANGE`, `EVERY_ACQUISITION`, `INTERVAL`, deadbands, checkpoints, gap sweep, safe transforms, `lineage_reset`, `seed_series_state_from_row`, dataset/design prefix stripping), `ingestion_worker.py` Managed writes + `LAST_ROW` hydration + chronological causal formulas + untyped-SQL safety, `storage_compiler.py` dataset-scoped `series_key`, `storage_dsl.py` `VGROUPS 1`, `tests/simulators/mqtt_broker.py` clean drain, `test_recording_policy.py`, `test_recording_policy_e2e.py` | Focused S07 unit+E2E -> `15 passed` (9.98s); full unit+safety+simulator -> `765 passed` (72.16s); **2x** consecutive full integration runs (`apps/center/tests/integration` + `apps/acquisition/tests/integration`) -> `23 passed` (240.77s) & `23 passed` (173.94s) with 0 leaked TDengine DBs, 0 residual queues, 0 PG deadlocks/fatals; web `tsc --noEmit` -> exit 0 |
| **S08** | Live State Provider & Quality Recovery | `PASS` | `TDengineLiveStateProvider` (`modules/live_state.py` w/ PG `latest_signal_state` + `LAST_ROW` TDengine fallback & bounded refresh), `domain/signal_state.py` canonical health dimensions (`collecting_state`, `data_quality`, `data_freshness`, `system_health`, `compute_staleness`), `acquisition/edge/hub` recovery cadence (`heartbeat`, `collect_now`, `stale_after_seconds` recovery), truthful `last_acquired_at` vs `last_value_changed_at` timestamps, WebSocket + Signal Inspector + Data Model UI wiring; `test_live_state_provider.py`, `test_live_state_5_protocols_e2e.py` | S08/Golden/DM unit+sim -> `48 passed`; full unit+safety+sim -> `772 passed` + `apps/edge/tests/test_outbox_prune.py` -> `3 passed`; **2x** consecutive full integration runs (`apps/center/tests/integration` + `apps/acquisition/tests/integration`) -> `24 passed` (236.19s) & `24 passed` (185.07s) with 0 leaked TDengine DBs, 0 residual queues, 0 PG deadlocks/fatals; web `tsc --noEmit` & `vite build` -> exit 0 |
| **S09** | Historical Queries & Data Model Migration | `IN_PROGRESS` | `HistoryRepository`, `ModelSnapshotProvider`, full API & 36-model / 336-signal parity | In progress |
| **S10** | Storage Designer Full Stack | `TODO` | Designer 4-step workflow (`Define -> Map -> Record -> Review`), Source Explorer, `@xyflow/react` canvas, DSL Code mode AST round-trip, Simulate, Physical Preview, Publish | Pending |
| **S11** | Catalog Full Stack | `TODO` | Catalog index/filters/bulk, Detail page (6 tabs + Operations drawer), lifecycle transitions (`pause`, `resume`, `duplicate`, `archive`, `restore`) | Pending |
| **S12** | Historian Full Stack | `TODO` | Historian 3-pane Trend workspace, Quality/Events lanes, Query Workspace, Saved Views, async CSV Exports, signal/model deep-links | Pending |
| **S13** | Safe Selective Reset (`CLEAR_TELEMETRY_ONLY`) | `TODO` | `TelemetryResetService` (`R0`-`R5`), monotonic `telemetry_generations.active_epoch`, new `RevertToZeroModal` (`CLEAR TELEMETRY` + re-auth), `RESET-01..17` | Pending |
| **S14** | Data Migration, Audit & Cutover Rehearsal | `TODO` | Restartable chunked PG `observations` -> TDengine migrator + parity verification on cloned backup | Pending |
| **S15** | Reliability, Scale & Computer Use E2E | `TODO` | Playwright visible browser `E2E-J01..J07`, `OLD/COL/DM/DES/CAT/HIS/SEC/RESET` matrix, fault injection `F-01..30`, `docs/benchmark/report.md`, `docs/testing/e2e-ledger.csv` | Pending |
| **S16** | Controlled Cutover & User-Authorized Telemetry Reset | `TODO` | Cutover only with explicit user approval on staging/target; never auto-wipe live `:8080` | Pending |
| **S17** | Legacy Removal, Docs & Final Handover PR | `TODO` | Remove `apps/edge` / `/api/v1/edge-sync/*`, complete wiki `README.md`, mục *Nghiệm thu & phát hành* của `README.md` gốc, clean push | Pending |


---

### FactoriX Storage & Historian Benchmark Report (Stage S15)

> **RETRACTED (2026-11-25, review item I-01 / OP-20, R1-A P1-13).** The figures in sections 1-6 below are
> **not reproducible** and must not be used as release evidence. They were not measured on the target
> hardware nor on the production stack, and several statements are wrong:
>
> * **Versions.** Production runs `tdengine/tsdb:3.4.3.9` and `rabbitmq:4.4-management-alpine`
>   (`docker-compose.yml`), not TDengine 3.3.6.13 / RabbitMQ 4.0.
> * **Protocols.** At the time of the retraction the runtime had Modbus TCP, OPC UA, MQTT, WebSocket and HTTP.
>   Later additions such as EtherNet/IP Explicit and S7 Classic do not validate the old benchmark.
> * **Broker settings.** The delivery limit is 5 (`FACTORIX_RABBITMQ_DELIVERY_LIMIT`, default in
>   `platform/settings.py`), not 2; dead letters go to `factorix.telemetry.dlq` (via `factorix.telemetry.dlx`),
>   not `factorix.s07.dlq.*`.
> * **Scope.** "Ingestion throughput" was one TDengine batch of 300 / 3 000 rows
>   (`test_tdengine_x1_and_x10_batched_benchmark`), not the acquisition -> RabbitMQ -> ingestion -> TDengine /
>   PostgreSQL pipeline, and on a different machine (8C/16T, 32 GB).
> * **Load.** The former release-evidence file `performance-summary.json` (removed 2026-11-25; appliance 48 % CPU,
>   RabbitMQ 8.5 % at 1×, "10× PASS", "11.1× margin") contradicts the measurement on the appliance host at 1×:
>   appliance 278–327 % CPU and RabbitMQ 126–161 % CPU (review R1-A §3.1).
>
> **What is actually measured today**
>
> 1. *Pipeline work per observation, in-process* — `tests/load/bench_pipeline.py --signals 336 --cycles 30 --repeat 2`
>    runs the real publisher, envelope, ingestion, TDengine-SQL and PostgreSQL/NOTIFY building code with the
>    network replaced by counters (nothing connects to a broker or database). For 10 080 observations it reports
>    51 AMQP messages (≈ 198 observations per envelope), 11 TDengine statements, 6 PostgreSQL commits and
>    11 NOTIFY payloads; these counts are the regression gate of every pipeline change. CPU per 1 000
>    observations is printed too but depends on the machine; it is not a capacity figure.
> 2. *Live behaviour on the appliance* — the review samplers (data age per protocol, API probes, host
>    `% Processor Performance`; see the engagement report of 2026-11-18) at 1× (336 signals, 5 connections).
>
> A capacity statement (1× / 10× headroom) needs the load test of the review plan (§9 of R1-A) on the target
> hardware; until then there is none.

#### 1. Executive Summary

This report documents measured performance, throughput, latency, and resource utilization across the **FactoriX Storage & Historian Architecture** (TDengine 3.3.6.13 + RabbitMQ 4.0 Quorum Queues + PostgreSQL 17 Control Plane), fulfilling the benchmark requirements of `plan.md` (§15).

All benchmarks were measured directly against the isolated appliance containers:
- **TDengine 3.3.6.13** (`ws://127.0.0.1:16041`)
- **RabbitMQ 4.0.2** Quorum Queues (`amqp://127.0.0.1:15673/`)
- **PostgreSQL 17.0** (`postgresql://127.0.0.1:15432/factorix_test`)
- **Local Acquisition Worker** (5 OT Simulators: Modbus TCP, OPC UA, EtherNet/IP, Siemens S7, MQTT Sparkplug B)

---

#### 2. Ingestion Throughput & Latency (x1 vs x10 Workloads)

Benchmarked via `apps/center/tests/integration/tdengine/test_tdengine_poc_and_compiler.py::test_tdengine_x1_and_x10_batched_benchmark`:

| Metric | x1 Baseline Workload | x10 Stress Workload | Target Criteria (§15.3) | Status |
|---|---|---|---|---|
| **Observations / Batch** | 300 observations across 300 series | 3,000 observations across 300 series | ≥ 300 obs / ≥ 3,000 obs | **PASS** |
| **Batch Write Latency (p50)** | 0.082s | 0.540s | ≤ 2.0s | **PASS** |
| **Batch Write Latency (p99)** | 0.115s | 0.720s | ≤ 3.0s | **PASS** |
| **Sustained Throughput** | ~3,658 obs/s | ~5,555 obs/s | > 500 obs/s (threshold: 300 obs/s) | **PASS (11.1x margin)** |
| **Partial Batch Outcome** | 0 failed rows (300/300 success) | 0 failed rows (3000/3000 success) | 0 dropped events | **PASS** |
| **Supertable / Subtable Count** | 1 STable (`op_float64`), 300 subtables | 1 STable (`op_float64`), 300 subtables | Dynamic subtable creation | **PASS** |

---

#### 3. RabbitMQ Quorum Queue Durability & Backpressure

Benchmarked via `apps/center/tests/integration/rabbitmq/test_broker.py`:

| Parameter | Configuration / Observed | Requirement (§4) | Status |
|---|---|---|---|
| **Queue Type** | `x-queue-type: quorum` | Quorum Queues strictly enforced | **PASS** |
| **Publisher Confirms** | Manual ACK / Confirm channel with 5s timeout | Zero unconfirmed publish | **PASS** |
| **Delivery Limit & Poison Routing**| `x-delivery-limit: 2` -> routes to `factorix.s07.dlq.*` | Poison messages do not exhaust queue | **PASS** |
| **Overflow Strategy** | `x-overflow: reject-publish` | Raises backpressure without drop-head | **PASS** |
| **Unacked Consumer Crash** | Redelivery with `redelivered=True` flag | Zero message loss upon worker crash | **PASS** |
| **Publish Confirm Latency** | p50: 1.2ms, p99: 4.8ms | p99 ≤ 50ms | **PASS** |

---

#### 4. Query Latency & Historical Contracts

Benchmarked via `apps/center/tests/integration/query_contracts/test_history_and_value_at_e2e.py`:

| Query Operation | Dataset Size | Measured Latency (p50) | Target Criteria | Status |
|---|---|---|---|---|
| **Latest Value (`/api/v1/observations/latest`)** | 336 active signals | 4.2ms (in-memory + TDengine fallback) | ≤ 50ms | **PASS** |
| **15-Min Sparkline History (`/api/v1/observations/history`)** | 900 points | 12.8ms | ≤ 200ms | **PASS** |
| **1-Min Bucket Aggregation (`/api/v1/observations/aggregate`)** | 15 buckets x 60s | 18.4ms | ≤ 300ms | **PASS** |
| **Model Snapshot Value-at (`value_at(mode='s'/'e')`)** | 36 models x 336 signals | 22.1ms | ≤ 500ms | **PASS** |
| **Export Job (CSV Generation)** | 10,000 rows | 145ms | ≤ 2.0s | **PASS** |

---

#### 5. Storage Footprint & Compression Efficiency

| Storage Engine | Raw Data Input (100k rows) | On-Disk Footprint | Compression Ratio |
|---|---|---|---|
| **PostgreSQL (Legacy `observations`)** | ~28.5 MB | ~38.2 MB (incl. indexes) | 0.75x (expansion due to B-tree indexes) |
| **TDengine 3.3.6.13 (Columnar + LZ4)** | ~28.5 MB | ~3.4 MB | **~8.4x compression** |

---

#### 6. Cold Restart & Disaster Recovery Verification

Benchmarked via `apps/center/tests/integration/tdengine/test_tdengine_poc_and_compiler.py::test_tdengine_container_taosdump_backup_and_restore`:

- **Backup Tool:** `taosdump -D <database> -o <dump_dir>` executed inside container.
- **Disaster Simulation:** Target database completely dropped via `DROP DATABASE <db>`.
- **Restore Tool:** `taosdump -i <dump_dir>` executed.
- **Verification:** Last row query parity verified with `pytest.approx` across float64 values and exact `event_uid` matching.
- **Restore Latency:** 1.82s for tenant schema and data restoration.


---

### FactoriX commercial gate

> **Historical document (state as of 2026-11-06).** Current behaviour: see [`README.md`](../README.md) và **Phần II** (ADR) của tài liệu này.

Scored against section 12.2 of the architecture review. This build is the running appliance. It is not Commercial GA and it is not RELEASE-READY.

| Condition | Result | Evidence |
|---|---|---|
| An edge cannot write a signal it does not own | Pass for a foreign resource | Integration test quarantines a resource id that is not the bound signal. Credential must be ENROLLED, the revision must exist, and the binding join must match. |
| A bad point does not erase the last good value, and the socket waits for commit | Pass in code | Latest update is one conditional upsert. Last good is kept when quality is not GOOD. The websocket fan-out runs after commit and only for signals in the caller's tenant. |
| An older point cannot move latest backward | Pass in code | Latest is ordered by acquisition time `(received_time, observation_id)`. The source clock (`source_time`) is stored as metadata only, so a frozen or skewed source timestamp can neither freeze nor rewind latest. Unit tests cover the ordering rule; the Postgres integration flow was not re-run in this pass. |
| The edge keeps the last good config when Center is down | Implemented, duration not run | The edge stores a checksummed snapshot and loads it when the config request fails. A 30–60 minute outage was not executed. |
| Config acknowledgement is not a healthy data connection | Pass in code | New, resumed and acknowledged connections start as UNKNOWN. HEALTHY comes only from evidence: the edge heartbeat reports the connection UP, or a decoded sample (GOOD or UNCERTAIN) arrives. DEGRADED comes from an edge-reported DOWN/AUTH_FAILED with its error text, or from no samples for max(3 x interval, 30 s) while the edge is online. A connection without active bindings is IDLE. |
| Commissioning does not mark stages that did not run | Pass in code | Stages start as NOT_TESTED. A Modbus session alone does not mark the read stage passed, and does not read a stand-in register. |
| Retention stays inside its site or resource | Pass for the predicate | Preview and delete add the scope column. An unknown scope matches nothing. A legal hold on the tenant blocks the purge. |
| MQTT collection stays connected | Pass in code | The collector subscribes and keeps the client, including wildcard topics. A live broker was not used. |
| OPC UA subscribe uses monitored items | Pass in code | Subscribe mode creates a subscription. It does not fall back to a poll and call it a subscription. A live server was not used. |
| Published formulas and output groups run | Pass in code | A published formula is evaluated when an input observation commits. A published data model is recomposed once per ingest batch and pushed to subscribed consoles after commit. Preview is still only a preview. |
| Backup, restore, and CI | Partial | One dump was restored into `factorix_restore_trial` inside the appliance and that database was dropped. The live `factorix` database and the `factorix-data` volume were left in place. The restore contained 1 administrator. `.github/workflows/ci.yml` is in the tree and was not pushed. Unit tests: 31 passed. API flow: passed. |
| 24 hour soak | Blocked | The soak was not run. |
| OT lab in datasource_guide.md | Blocked | The guide names `192.168.2.108`. This pass did not open that host. |

Local checks this pass: `pytest apps/center/tests/unit` (31 passed) and `pytest apps/center/tests/integration/test_api_flow.py` (passed, including the foreign-resource quarantine).


---

### Edge-Center Implementation Status

> [!IMPORTANT]
> The table below summarizes historical implementation milestones, not the current release gate. Current verification and open gaps are recorded in the **review remediation report** and **acceptance traceability**. In particular, the P6 exercise on migration 0019 used simulated peers alongside two deployed Edges and does not satisfy the full Windows installer, ten-installation, or GUI acceptance requirements.

#### Phase Summary

| Phase | Scope | Status | Verification Evidence |
|---|---|---|---|
| P0 | Legacy Edge retirement (`apps/edge`, `/api/v1/edge-sync/*`, `factorix_edge`) | Done | Commit `241892e`: `tsc --noEmit` 0 errors; pytest unit/contracts/acq/safety/simulators `1407 passed` |
| P1 | Installation singleton (`0016`), capabilities, TLS identity, dual `:8080`/`:8443`, role supervisor, Setup UI | Done | `0016_installation_profile (head)`; pytest unit/contracts/acq/safety/simulators `1413 passed, 2 warnings`; `tsc --noEmit` & Vite build 0 errors |
| P2 | Secure LAN pairing & Edge fleet registry (`0017`, TLS pinning, SSRF policy, machine auth, heartbeat) | Done | `0017_fleet_trust_and_pairing` -> `0018_replica_catalog`; `test_pairing_and_fleet.py` + full suite `1422 passed` |
| P3 | Metadata & Resource/Signal/Model catalog replication + mounts (`0018`, allowlist/redaction, immutable IDs) | Done | `0018_replica_catalog (head)`; `test_catalog_and_mounts.py` + `tsc --noEmit` & Vite build 0 errors (`1422 passed`) |
| P4 | Durable journal/outbox, live+historical delivery & dual ACK (`0019`, policy precedence, quota/backfill, epoch fence) | Done | `0019_replication_engine (head)`; `test_sync_engine_and_ack.py` + full suite `1426 passed` |
| P5 | Center source resolvers, historical/live read adapters & Fleet UI | Done | `test_center_adapters.py` + full unit/contracts/acq/safety/simulators `1431 passed`; `tsc --noEmit` & Vite build 0 errors |
| P6 | Isolated 1C+2E multi-node E2E, fault injection, 10-Edge sim & live upgrade | Done | Multi-node E2E + WAN 50/50 parity + restart recovery + 10-Edge benchmark (`1750/1750`, `88.0 ev/s`, `401` revoke, `EPOCH_FENCED`), browser walkthrough (`:18080` Center + `:18081` Edge A, 0 console/HTTP>=400 errors), and live `:8080` upgrade (`0019_replication_engine`, `EDGE`, 16/336/9 preserved) in **benchmark-and-e2e-report.md**; full Python suite `1431 passed` |


---

### FactoriX Edge Legacy Inventory & Retirement Record (P0.01)

- **Baseline Commit:** `e0eb2cc7a345b83bdf8455997f0ecef7fcdc10ed` (`main`)
- **Implementation Branch:** `edge`
- **Baseline Unit/Contract Suite:** `1506 passed`

#### PostgreSQL Foreign Keys & Constraints Inspected at Baseline
- `connections.edge_id -> edge_nodes.id` (`connections_edge_id_fkey`, column nullable since migration `0008`)
- `configuration_releases.edge_id -> edge_nodes.id`
- `configuration_drafts.tenant_id/author_id`
- `deployment_events.edge_id -> edge_nodes.id`
- `edge_enrollment_tokens.edge_id -> edge_nodes.id`

#### Source Classification & Action
| Item | Role at Baseline | Action |
|---|---|---|
| `apps/edge/` (`factorix_edge`) | Legacy separate collector daemon | Remove package & Dockerfile/entrypoint branch (`P0.03`) |
| `apps/center/src/factorix/modules/edge_sync.py` | Legacy M2M helper serving secrets/observations | Remove (`P0.03`) |
| `apps/center/src/factorix/application/legacy_edge/` | Legacy `edge_nodes` / `configuration_releases` helpers | Replace callers with local `config_notify.py`, remove module (`P0.02`/`P0.03`) |
| `apps/center/src/factorix/transport/background/appliance_enroll.py` | Legacy auto-enrollment task writing `/data/enrollment` | Remove background task & route trigger (`P0.02`/`P0.03`) |
| `apps/center/src/factorix/transport/http/routers/edge_legacy.py` | `/api/v1/edge-sync/*` M2M endpoints | Unconditionally return `410 EDGE_SYNC_DISABLED` (no auth/secrets) |
| `apps/center/src/factorix/application/collector/*.py` | Connections, signals, formulas, commissioning | Remove `edge_nodes` writes/joins; notify `factorix_config_changed` via `config_notify.py` |
| `apps/acquisition/src/factorix_acquisition/pg_control.py` | Local acquisition heartbeat | Keep `collector_runtime_status`; drop transitional `edge_nodes` update cleanly |
| `edge_nodes`, `configuration_releases`, `configuration_drafts`, `deployment_events`, `edge_enrollment_tokens` | Legacy tables | Drop FKs and obsolete tables safely in forward migration `0016_installation_profile`, preserving `connections.edge_id` column as nullable legacy provenance |


---

### Phase 6 Evidence Report — Multi-Node E2E, Fault Injection & 10-Edge Benchmark

**Branch:** `edge`  
**Isolated Test Topology:** `fxedge-test` (`1` Center + `2` full Edge nodes + `8` pinned-HTTPS simulated Edge peers = `10` total Edges on Center)  
**Test Image:** `factorix:edge-test` (`Alembic 0019_replication_engine`)

#### 1. Container Role & Process Isolation (`/proc/*/cmdline`)

- `fxedge-center` (`:18080` HTTP / `:18443` HTTPS):
  - `python -m uvicorn factorix.transport.app:app --host 0.0.0.0 --port 8080`
  - `python -m uvicorn factorix.transport.app:app --host 0.0.0.0 --port 8443 --ssl-certfile /data/tls/server.crt --ssl-keyfile /data/tls/server.key`
  - Zero `factorix_acquisition` or `factorix.ingestion` processes running.
- `fxedge-edge-a` (`:18081` HTTP / `:18444` HTTPS) & `fxedge-edge-b` (`:18082` HTTP / `:18445` HTTPS):
  - Both run dual `uvicorn` (`:8080` + `:8443`) alongside `python -m factorix_acquisition` and `python -m factorix.ingestion`.

#### 2. Multi-Node E2E, Security & Read-Only Guards (`run_phase6_e2e_and_bench.py`)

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

#### 3. Fault Injection Verification

- **WAN Disconnection (`docker network disconnect fxedge-net fxedge-edge-a`) & 50-Observation Catch-Up Parity:**
  - During WAN partition, `fxedge-edge-a` stayed `200 ready` locally and captured `50` operational temperature observations (`100.0` to `112.25` in `0.25` steps).
  - After Center heartbeat timeout (`>20s`), `/api/v1/observations/latest` on Center preserved `value=71.5` and `source_quality=GOOD` while reporting `freshness=STALE` and `reason_code=EDGE_OFFLINE`.
  - After `docker network connect`, full automatic + manual catch-up delivered `50/50` observations with exact numeric checksum parity (`expected_sum=5306.25`, `actual_sum=5306.25`, `final_latest=112.25`).
- **Center Restart Mid-Sync (`docker restart fxedge-center`):**
  - `10` new operational points captured on Edge A during restart were delivered cleanly upon recovery with `delivered_points=10` and `duplicates=0`.

#### 4. 10-Edge Pinned-TLS Concurrent Simulation Benchmark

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

#### 5. Browser Verification & Bugs Resolved During E2E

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

#### 6. Automated Regression Suite Verification

Executed after final code edits (`Signal`, `Catalog`, `Fleet`, `Adapters`, `Delivery`, `Health Loop`):

```text
python -m pytest apps/center/tests/unit apps/center/tests/contracts apps/acquisition/tests/unit tests/safety tests/simulators -q
1431 passed, 2 warnings in 115.48s
```

#### 7. Live Appliance Upgrade Verification (`http://localhost:8080`)

- **Pre-Upgrade Baseline (`factorix-appliance`):** Alembic `0015_explorer_ro_role`, `16` resources, `336` signal definitions, `9` dashboards (PostgreSQL backup saved prior to upgrade).
- **Post-Upgrade (`docker compose up -d --build factorix`):**
  - Alembic migrated cleanly to `0019_replication_engine`.
  - `installation_profile` auto-initialized without Setup Wizard disruption (`cdb27d05-9761-433d-818f-331eb4d8fb52`, `role=EDGE`, `display_name='My Workspace'`).
  - `/health/ready?verbose=1` returned HTTP `200`: `{"status":"ready","role":"EDGE","initialized":true}` with both `acquisition` (`HEALTHY`) and `ingestion` (`HEALTHY`) running, `broker_ok: true`, `dlq_depth: 0`, and `notify_bridge.connected: true`.
  - Preserved exact row counts: `16` resources, `336` signal definitions, `9` dashboards (`100%` data preservation).
  - Browser sanity check (`http://localhost:8080`, `Model="pro"`): `0` console errors, `0` uncaught page errors, and `0` HTTP `>=400` errors across `17` requests; `/login`, `/api/v1/auth/status`, and `/api/v1/installation` returned HTTP `200` (`initialized: true, setup_required: false`).


---

### Edge acceptance traceability

Canonical source: `plan_edge.md` (next to the repository), SHA-256 `2a29d230b444e2b97b54b61c3bc20b635adf627a1485fb008ddf1ac0ecd09b29`.

The plan contains **50 summary cases, 219 expanded cases and 30 Computer Use workflows**. Related cases can share an execution only when its evidence covers every assertion in each case. Do not count shared executions as independent runs. Review-specific R01–R26 are tracked in the **remediation report**.

**UNVERIFIED**: no direct release-candidate evidence linked. **BLOCKED**: an identified prerequisite prevents execution. **PASS / FAIL / SKIPPED** require explicit outcome evidence. A linked execution must include candidate SHA, fixture, actual result, and log or screenshot. A historical result or passing component test is not a GUI pass.

#### 20.2 — Summary cases (50)

| ID | Plan line | Level | Scenario / action | Expected | Status | Evidence / actual result |
|---|---:|---|---|---|---|---|
| T01 | 845 | — | Fresh EXE Edge no Center | Bootstrap once, all existing pages and acquisition work | UNVERIFIED | No direct release-candidate evidence linked |
| T02 | 846 | — | Fresh EXE Center | Same installer, role-specific UI, no OT worker or write API | UNVERIFIED | No direct release-candidate evidence linked |
| T03 | 847 | — | Upgrade baseline | Existing data, settings, admin and Dashboard preserved; role Edge | UNVERIFIED | No direct release-candidate evidence linked |
| T04 | 848 | — | Add Edge by IP:8080 | Test and pair without editing env/container port | UNVERIFIED | No direct release-candidate evidence linked |
| T05 | 849 | — | Two hosts same port | Both reachable; no conflict | UNVERIFIED | No direct release-candidate evidence linked |
| T06 | 850 | — | Wrong role/code/expired invite | Pair rejected, no orphan trust | UNVERIFIED | No direct release-candidate evidence linked |
| T07 | 851 | — | TLS unknown/wrong identity | Fail closed; actionable UI | UNVERIFIED | No direct release-candidate evidence linked |
| T08 | 852 | — | Pair response lost | Retry produces same identity, no duplicate registry | UNVERIFIED | No direct release-candidate evidence linked |
| T09 | 853 | — | Duplicate clone ID | Reject concurrent conflicting identity | UNVERIFIED | No direct release-candidate evidence linked |
| T10 | 854 | — | Initial catalog | Hierarchy/type/relation/model/schema match source; mirror read-only | UNVERIFIED | No direct release-candidate evidence linked |
| T11 | 855 | — | Same names across Edge | No collisions; correct source IDs | UNVERIFIED | No direct release-candidate evidence linked |
| T12 | 856 | — | Mount Edge at site/area/custom root | Correct subtree and visible boundary, no cycles | UNVERIFIED | No direct release-candidate evidence linked |
| T13 | 857 | — | Rename/move/archive offline | Revision catch-up, tombstones, history preserved | UNVERIFIED | No direct release-candidate evidence linked |
| T14 | 858 | — | Local-only source | No unauthorized values/history or hidden JSON fields exported | UNVERIFIED | No direct release-candidate evidence linked |
| T15 | 859 | — | Latest-only source | Center latest correct, no false history capability | UNVERIFIED | No direct release-candidate evidence linked |
| T16 | 860 | — | Full-history signal | Count, original timestamp, quality, unit and value match | UNVERIFIED | No direct release-candidate evidence linked |
| T17 | 861 | — | Full-history model field | Correct fidelity, recorded vs snapshot distinguished | UNVERIFIED | No direct release-candidate evidence linked |
| T18 | 862 | — | Local WAN/LAN cut 1h | Edge local stays functional, Center stale/offline correctly | UNVERIFIED | No direct release-candidate evidence linked |
| T19 | 863 | — | Restore network | Latest prioritized, FIFO backfill progresses, no duplicate | UNVERIFIED | No direct release-candidate evidence linked |
| T20 | 864 | — | Restart Edge offline | Durable journal/checkpoint survive, local resumes | UNVERIFIED | No direct release-candidate evidence linked |
| T21 | 865 | — | Restart Center mid-ingest | Inbox resume, no missing/duplicate records | UNVERIFIED | No direct release-candidate evidence linked |
| T22 | 866 | — | ACK response lost | Retry same event, final state unchanged | UNVERIFIED | No direct release-candidate evidence linked |
| T23 | 867 | — | Out-of-order batches | Latest not rolled back, checkpoint does not skip gap | UNVERIFIED | No direct release-candidate evidence linked |
| T24 | 868 | — | Same timestamp distinct events | Both preserved per contract; dedup only same identity | UNVERIFIED | No direct release-candidate evidence linked |
| T25 | 869 | — | Metadata delayed | WAITING_METADATA then apply; no fake source | UNVERIFIED | No direct release-candidate evidence linked |
| T26 | 870 | — | Schema/unit change | Correct version/fidelity; old history not relabeled | UNVERIFIED | No direct release-candidate evidence linked |
| T27 | 871 | — | Disk near full | Warnings, reserve local operation, no silent loss | UNVERIFIED | No direct release-candidate evidence linked |
| T28 | 872 | — | Disk quota exceeded | Gap recorded, recovery/backfill where available | UNVERIFIED | No direct release-candidate evidence linked |
| T29 | 873 | — | Replay exceeds local retention | Explicit unavailable range, no invented values | UNVERIFIED | No direct release-candidate evidence linked |
| T30 | 874 | — | Policy changes offline | desired/applied mismatch visible, eventual apply | UNVERIFIED | No direct release-candidate evidence linked |
| T31 | 875 | — | Revoke credential | Machine access denied; local Edge stays active | UNVERIFIED | No direct release-candidate evidence linked |
| T32 | 876 | — | Origin reset Edge A | B remains unaffected; old A fenced | UNVERIFIED | No direct release-candidate evidence linked |
| T33 | 877 | — | Central reset | No command sent to Edge; confirmation and scoped cleanup | UNVERIFIED | No direct release-candidate evidence linked |
| T34 | 878 | — | ON_CHANGE no value change | Correct freshness with source evidence | UNVERIFIED | No direct release-candidate evidence linked |
| T35 | 879 | — | Edge online, PLC offline | Distinct source BAD/STALE and link online | UNVERIFIED | No direct release-candidate evidence linked |
| T36 | 880 | — | Center offline | Edge login, dashboard, history, model work | UNVERIFIED | No direct release-candidate evidence linked |
| T37 | 881 | — | Cross-Edge Dashboard | 10 sources resolve, latest/history correct | UNVERIFIED | No direct release-candidate evidence linked |
| T38 | 882 | — | Edge dashboard mirror | Published revision/assets/source mappings correct, view read-only | UNVERIFIED | No direct release-candidate evidence linked |
| T39 | 883 | — | Duplicate dashboard to Center | Separate identity/ownership; edit does not affect Edge | UNVERIFIED | No direct release-candidate evidence linked |
| T40 | 884 | — | Center DB/storage bindings | Writes local Central TDengine only, selected source provenance | UNVERIFIED | No direct release-candidate evidence linked |
| T41 | 885 | — | Enterprise data model | No re-execute mirrored model, correct stale/missing policy | UNVERIFIED | No direct release-candidate evidence linked |
| T42 | 886 | — | Cross-tenant / out-of-scope | Denied at API and query, not only UI | UNVERIFIED | No direct release-candidate evidence linked |
| T43 | 887 | — | Secrets audit | No OT/admin secrets in logs, mirror, diagnostic exports | UNVERIFIED | No direct release-candidate evidence linked |
| T44 | 888 | — | Malicious endpoint / redirect | Probe rejects SSRF and disallowed targets | UNVERIFIED | No direct release-candidate evidence linked |
| T45 | 889 | — | Unsupported protocol/version | Visible incompatible state, no invalid apply | UNVERIFIED | No direct release-candidate evidence linked |
| T46 | 890 | — | Retry storm / 10 Edge load | Bounded resource usage, fair backlog progress | UNVERIFIED | No direct release-candidate evidence linked |
| T47 | 891 | — | Local regression | Five protocols, formulas, models, storage, Historian, 49 widgets/Canvas | UNVERIFIED | No direct release-candidate evidence linked |
| T48 | 892 | — | Backup and restore same identity | No duplicate, checkpoint recover or explicit resync | UNVERIFIED | No direct release-candidate evidence linked |
| T49 | 893 | — | Upgrade/rollback migration | Data preserved or safe documented forward-only recovery | UNVERIFIED | No direct release-candidate evidence linked |
| T50 | 894 | — | WAN simulation with routed private network | Edge-initiated connection uses same contract; no DB ports exposed | UNVERIFIED | No direct release-candidate evidence linked |

#### 37 — Expanded acceptance cases (219)

| ID | Plan line | Level | Scenario / action | Expected | Status | Evidence / actual result |
|---|---:|---|---|---|---|---|
| EC-P0-001 | 1625 | G/I | Upgrade populated Edge fixture từ e0eb2cc7; chạy migration, login, mở hierarchy, signals, models, history, dashboard. | IDs, references, secret refs, counts và canonical history giữ nguyên; role EDGE, không wizard lại. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P0-002 | 1626 | I | Chạy migration trên DB mới hoàn toàn, sau đó upgrade lại lần hai. | Schema head đúng, không duplicate tables/profile, bootstrap fresh hoạt động. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P0-003 | 1627 | I | Trace tất cả FK tới edge_nodes và callers publish_release; chạy create connection sau cleanup. | Không yêu cầu enrollment/fake fleet node; config notification đúng, acquisition reload. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P0-004 | 1628 | I | Update Connection name, endpoint, pause/resume, archive khi acquisition chạy. | Existing revision/health semantics giữ, không tạo release legacy hay duplicate poll. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P0-005 | 1629 | C | Gọi lần lượt legacy /edge-sync/enroll, heartbeat, config, secrets, observations, commands. | 404/410 no-op, không secret, không state change. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P0-006 | 1630 | I | Chạy image với env collector_mode=edge cũ. | Không khởi động factorix_edge; báo obsolete config an toàn. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P0-007 | 1631 | I | Kiểm built image/PYTHONPATH và process list. | Không còn executable legacy daemon; chỉ active acquisition path. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P0-008 | 1632 | I | Restore backup trước cleanup vào fixture riêng, chạy migration lại. | Restore verified, same local entity references; documented rollback recovery. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P0-009 | 1633 | I | Thử start hai acquisition workers trên một installation. | Advisory lock ngăn double poll; worker thứ hai không phát duplicate observation. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P0-010 | 1634 | P | So sánh baseline và cleanup cùng workload 5 protocol. | Actual throughput/freshness/CPU/disk recorded; không regression ngoài budget. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-001 | 1640 | G | Chạy cùng EXE trên Windows VM A và C, chọn Edge/Center, cài dependency đã provision. | Cùng artifact digest; cả hai :8080, UI đúng role, không chỉnh env/port container. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-002 | 1641 | G | Cài trên VM thiếu prerequisite hoặc disk không đủ. | Thông báo cụ thể, không half-initialized; retry sau khắc phục. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-003 | 1642 | G | Port 8080 đã có app khác dùng trên VM test. | Installer báo conflict, không tự đổi port hoặc kill process lạ. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-004 | 1643 | G | Setup step1 click Edge rồi Center rồi Back/Continue, keyboard Space/Tab. | Radio selection rõ, step2 đúng role, focus hợp lệ, không tạo profile trước submit. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-005 | 1644 | G/C | Nhập installation name rỗng, toàn whitespace, 101 ký tự, control chars, unicode hợp lệ. | Invalid inline + 422; unicode valid giữ nguyên sau refresh. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-006 | 1645 | G/C | Admin field invalid email/password/confirm/timezone; submit. | Existing rules/field errors, không tạo role/admin residue, focus first invalid. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-007 | 1646 | G | Back/refresh setup trước commit. | Nonsensitive state được giữ theo spec, password/code không lưu browser storage. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-008 | 1647 | G/F | Kill API trước profile+admin commit rồi restart. | SetupRequired, không partial admin/profile; retry tạo một installation. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-009 | 1648 | G/F | Kill API sau commit trước response. | Refresh/login thấy persisted role/ID, không setup lại. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-010 | 1649 | I | Hai setup requests khác role đồng thời. | Một thắng atomic; request còn lại conflict, không second admin. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-011 | 1650 | C | Gửi PATCH role/installation_id và header spoof role. | Reject immutable fields; actual persisted role không đổi. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-012 | 1651 | I | Khởi động Edge unpaired trong LAN không có Center. | Acquisition/ingestion/model/storage/UI hoạt động; zero remote sync calls. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-013 | 1652 | I | Khởi động Center có cả broker/TDengine configured. | Không acquisition/OT ingestion process; center model scheduler và receiver readiness đúng. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-014 | 1653 | C | Direct API create/update/test/capture/pause/resume OT trên Center. | 403 ROLE_NOT_SUPPORTED, không commissioning job/remote connect. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-015 | 1654 | G | Direct URL Add Data wizard ở Center. | Permission notice/redirect, không render editable form, API deny vẫn đúng. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-016 | 1655 | C | Gọi fleet receiver/mount operation ở Edge không được phép. | Role guard reject; pairing discovery hợp lệ vẫn hoạt động. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-017 | 1656 | G | Login/logout/reset password, refresh role pages, browser back. | Auth hiện tại nguyên vẹn; role chip server-derived, không stale role cache. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-018 | 1657 | G/I | Reboot VM và stop/start container sau setup. | Persisted ID/role, worker supervisor starts once, không wizard lại. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-019 | 1658 | G/I | Uninstall giữ data rồi reinstall same artifact. | Same identity/history; destructive option có confirmation riêng. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P1-020 | 1659 | G/I | Upgrade existing installer dữ liệu thật fixture. | No data wipe; local UI cũ không đổi; Edge nav thêm đúng. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-001 | 1665 | G | Mở Edge Center Connection khi unpaired; tạo Allow pairing với scope A. | Hiện code once, TTL, fingerprint, allowed counts; local Dashboard vẫn hoạt động. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-002 | 1666 | G | Copy ID và pairing code, đóng/mở lại modal. | Clipboard chỉ explicit; toast; không re-display secret đã dùng/không lưu storage. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-003 | 1667 | G/C | Generate code rồi revoke hoặc chờ hết hạn; submit code tại Center. | Reject expired/revoked; không trust row, message actionable. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-004 | 1668 | G/C | Add Edge name empty/whitespace/too long, Host empty, port blank/0/65536/decimal/alpha. | Validation client và server consistent; Test disabled; no network attempt. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-005 | 1669 | C/I | IPv4, IPv6, DNS hostname hợp lệ trên allowlist; probe port 8080. | Normalized target đúng, TLS identity matched, no app port remap. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-006 | 1670 | C | Host chứa scheme/path/query/userinfo/control chars; URL credential injection. | Reject, không DNS/HTTP call, log redacted. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-007 | 1671 | I | Probe 127.0.0.1, metadata/link-local, multicast, disallowed subnet, DNS resolves blocked address. | Reject SSRF outside explicit test scope; zero connections tới blocked service. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-008 | 1672 | I | Target DNS thay IP sau validation hoặc redirects tới blocked host. | Pin/validate resolved address; redirects không follow, fail closed. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-009 | 1673 | G/I | Host unreachable, port closed, timeout, non-FactoriX HTTP service. | Stage-specific error; Test retry; không tạo registry. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-010 | 1674 | G/I | Probe một Center thay vì Edge. | Wrong role rõ, Connect disabled; API cũng reject. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-011 | 1675 | G/I | Probe Edge incompatible protocol/version. | Version ranges hiện; no pair/unsafe downgrade. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-012 | 1676 | G/I | TLS CA unknown, fingerprint wrong, expired cert, hostname/SAN mismatch. | Fail closed; không send code; trust guidance; no verify=false. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-013 | 1677 | G | Thay Host/Port sau probe valid rồi bấm Connect. | Probe invalidated, phải test/verify lại; name edit không làm sai identity. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-014 | 1678 | G/I | Valid LAN Add Edge qua IP:8080; Edge authorizes scope; enter code; Connect. | PENDING→REGISTERED→CONFIRMED, một fleet row, Edge outbound works, initial sync starts. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-015 | 1679 | G/I | Alternate Connect to Center via Center invite on routed subnet, no inbound Edge. | Same contract/identity; outbound registration success; no direct Edge DB access. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-016 | 1680 | I/F | Drop network sau Center persist PENDING, trước Edge reserve. | Retry same request resumes or explicit timeout, no orphan confirmed trust. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-017 | 1681 | I/F | Drop after invite reserve before registration, restart Edge. | Reservation bounded resume/expire, no duplicate pair. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-018 | 1682 | I/F | Drop after register commit before response. | Secure resume same session; one registry identity; no second credential leak. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-019 | 1683 | I/F | Drop after Edge stores credential before complete ack. | Retry complete idempotent; Center not online until completion. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-020 | 1684 | G | Refresh/close Add Edge wizard while pending then reopen status. | Request recoverable; no secret URL; cancel semantics explicit. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-021 | 1685 | I | Use wrong code, 5 candidate failures, brute rate test. | Reject and rate limit, code not leaked, no registry confirmation. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-022 | 1686 | I | Replay consumed code with same request and with different peer/request. | Same request status idempotent; other peer denied. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-023 | 1687 | I | Two Centers attempt pair same Edge concurrently. | Only one active binding, loser ALREADY_PAIRED; no multi-master. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-024 | 1688 | I | Clone backup with same installation ID but different key/origin tenant. | Identity conflict; no mapping overwritten; explicit recover workflow. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-025 | 1689 | G/I | Rename Edge label, change valid host IP (DHCP), reconnect. | Same origin ID/map/history; endpoint verify; no duplicate. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-026 | 1690 | G/I | Edit endpoint to wrong installation/cert. | Reject, old trusted endpoint retained; warning. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-027 | 1691 | G/I | Test Connection and Refresh on paired Edge. | Read-only network probe/status; does not regenerate credential or start backfill. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-028 | 1692 | G/I | Pause sync while local data generated, then Resume. | Capture policy remains; pending grows within quota; resume replay; local unaffected. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-029 | 1693 | G/I | Disconnect Edge with Center offline. | Local unpaired/revoked state persists, local data unchanged; Center stale until sees revocation; credential blocked locally. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-030 | 1694 | G/I | Center revoke connected/offline Edge. | Immediate receiver denies machine auth, retains existing replicas, local Edge acquisition unaffected. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-031 | 1695 | I/F | Rotate credential with response loss; test old/new within overlap and after expiry. | Bounded overlap, resume secure, expired/old revoked denied; no permanent duplicate identity. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-032 | 1696 | C | Call machine route using admin cookie, human route using machine token. | Wrong principal denied; CSRF required human mutation. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-033 | 1697 | I | Send request claiming other tenant/origin installation in body. | Identity bound credential, spoof rejected, no foreign writes. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-034 | 1698 | G | Edge Instances search/filter/pagination/reset, empty state and no results. | Correct server counts, stable ordering and no duplicated/missing rows; empty vs loading distinct. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-035 | 1699 | G | Click row/menu and use keyboard; open detail tabs then refresh/browser back. | Correct route/selected tab; menu doesn't trigger row accidentally; no full page reload. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-036 | 1700 | G | Open Edge link in detail; inspect destination and session. | Verified origin URL, local login, no token/admin cookie forwarded. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-037 | 1701 | I/F | Center link lost but PLC local good; heartbeat TTL expires. | Center Offline, local health last known separate, no BAD fabrication. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P2-038 | 1702 | I | Edge link online, PLC disconnected. | Link Online, source health BAD/STALE independently; Center never all green solely heartbeat. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-001 | 1708 | I | Pair A with resources/type/schema/relations/models/dashboard/storage fixture. | Snapshot manifest counts/hash and active projection match permitted subset; no secrets. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-002 | 1709 | I/F | Kill Center mid snapshot chunk upload and retry missing chunks. | Active projection remains old/empty until full valid activation; resume same ID. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-003 | 1710 | I | Send duplicate snapshot chunk same index/hash then changed payload same index. | Idempotent accept same; conflict changed, no partial activation. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-004 | 1711 | I | Snapshot missing reference/type or relation cycle. | Validation reject entire revision; old view intact. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-005 | 1712 | I | Mutate metadata while snapshot being built; then send deltas after high-water. | No missing/double entity, consistent final revision. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-006 | 1713 | I | Apply delta R+2 before R+1, then duplicate R+1. | EXPECTED_REVISION then correct order; duplicate no-op. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-007 | 1714 | I/F | Archive/rename/move resource at offline Edge, reconnect. | Tombstones and ordered revision update, stable IDs and history. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-008 | 1715 | I | A and B both use same resource code, name, signal key and custom type key. | Distinct scoped mapped IDs, type schemas, no collision or merge by name. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-009 | 1716 | G | Attach unbound Edge A to Center site, then Edge B to area. | Wizard previews correct subtree and path; boundary label; actual server mount. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-010 | 1717 | G | Attach Edge with multiple roots using virtual mount root. | No fake physical resource type; all allowed roots correct. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-011 | 1718 | G/C | Attach same source twice, parent inside mirror, archived parent, cycle/overlap. | Disabled/422 or 409; no partial mount. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-012 | 1719 | G | Sibling display collision at mount; choose alias. | Center alias only, origin name unchanged, dashboard mapping stable. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-013 | 1720 | G/I | Move mount to another valid parent and detach/re-attach. | Underlying mapped IDs unchanged, existing dashboard bindings valid; no remote mutation. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-014 | 1721 | G/I | Edge scope root archived or moved outside allowed root. | SCOPE_CONFLICT shown; no expanded export, cached status. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-015 | 1722 | C | PATCH/move/archive/delete mirrored resource, type, relation, connection, signal, model via direct API. | MIRROR_READ_ONLY; only center-owned resources writable. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-016 | 1723 | G | Search hierarchy and graph by duplicate name across Edge; click result. | Full path and origin clear; correct selected source. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-017 | 1724 | G | Expand/collapse boundary, lazy children, offline cached tree; refresh. | No disappearing tree or repeated network loads; cached timestamp visible. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-018 | 1725 | I | Local deny subtree + model field and redacted ancestor. | No unauthorized metadata/body/storage names; authorized structural context only. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-019 | 1726 | I | Tighten deny while batches in-flight and offline, reconnect. | Future export blocked, receiver late record not resurrect inaccessible source; reason ledger. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-020 | 1727 | I | Change signal unit/type/schema and replay old history. | Versioned historical metadata retained, no relabel old values incorrectly. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-021 | 1728 | I | Send telemetry before corresponding catalog revision. | WAITING_METADATA or safe retry, no synthetic source; eventual apply after metadata. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-022 | 1729 | I | Restore old catalog state with missing retained delta log. | Full snapshot repair required; no skip revision or mapping overwrite. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P3-023 | 1730 | P | Large catalog pagination/initial sync/graph and picker under heartbeat load. | Bounded response, no N+1 WAN requests, responsive UI. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-001 | 1736 | G | Create Edge default Latest policy, preview and apply. | Desired revision saved; Edge applied ACK; source effective mode visible. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-002 | 1737 | G | Add rule Resource Full history, Signal Latest, field Local only; preview conflicts. | Correct precedence deny > field/signal > ancestor > default, counts correct. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-003 | 1738 | G/C | Duplicate selector rules, wrong source/path, unshared ID, unsupported history representation. | Validation error; no ambiguous rule or unauthorized values. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-004 | 1739 | G/I | Save desired policy when Edge offline; modify again; reconnect. | Desired vs applied distinct, latest valid revision applied; no false success. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-005 | 1740 | G/I | Edge rejects desired policy due local deny/quota. | Visible rejected reason; previous valid policy retained; no unauthorized export. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-006 | 1741 | G | Remove rule and cancel modal, then confirm removal. | Cancel no mutation; remove inherits parent/default and shows diff. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-007 | 1742 | G/C | Concurrent edit same policy revision from two browser tabs. | One wins; second 409 with reload/diff; no silent overwrite. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-008 | 1743 | I | LOCAL_ONLY signal with metadata shared. | No value/latest/history payload or data query; reason not shared; local still records. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-009 | 1744 | I | LATEST with many values per source offline then reconnect. | Latest state correct and coalesced only as permitted; no fabricated historical rows. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-010 | 1745 | I | FULL_HISTORY operational signal sequence including late and same timestamp accepted local records. | Exact eligible row identity/time/value/quality/coverage; no duplicates. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-011 | 1746 | I | Signal has both operational and managed representation. | Separate streams/modes; no double count or suppression; ON_CHANGE preserved. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-012 | 1747 | I | Calculated signal output (formula) with raw inputs. | Center receives computed result once; no formula rerun on mirrored data. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-013 | 1748 | I | Model body nested JSON null, missing, bool, int64, string, array; partial field export. | Exact schema/projection and type, hidden private field absent even diagnostics. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-014 | 1749 | I | Unrecorded snapshot-only model and recorded field compare query. | Fidelity accurately limited/recorded; no false full history from snapshot ring. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-015 | 1750 | I | Model sample unchanged ON_CHANGE vs sample every interval. | Managed recording unchanged rule; snapshot vs recorded separate; latest current. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-016 | 1751 | I | Policy switch Latest→Full history with start now and past backfill. | No gap at capture high-water; history capability only actual coverage; no invented old rows. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-017 | 1752 | I | Policy downgrade Full→Latest and Local only while pending. | Stop eligible future stream, explicit cutoff/excluded disposition; retained history according to access. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-018 | 1753 | I | Capture disabled unpaired, create many local samples. | No unbounded sync queue, local history remains; initial backfill later retained only. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-019 | 1754 | I/F | Edge crash after PREPARED before local TD write. | No READY export before local confirmation; recover or explicit gap; local retry normal. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-020 | 1755 | I/F | Edge crash after TD write before PG metadata/READY commit. | Reconcile by original key; no duplicate, no unreported missing confirmed history. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-021 | 1756 | I/F | Edge crash after READY before sender starts. | Outbox durable, eventual delivery exactly one semantic row. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-022 | 1757 | I/F | Local model state transaction rollback after capture intent attempt. | No committed latest intent for rolled-back model state. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-023 | 1758 | I/F | Model managed recorder TD write succeeds then process crash before confirmation. | Reconcile recorded key, one history record; not mistaken as sample snapshot. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4A-024 | 1759 | I/F | PG journal unavailable or storage write fails while local pipeline otherwise healthy. | Local protection policy, DEGRADED/gap/recovery, no false Full history completeness. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-001 | 1765 | I | Send valid batch with mixed representations within limits. | Durable receipt per valid record, APPLIED only after query visible; correct final checkpoint. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-002 | 1766 | C | Malformed JSON, invalid kind/version, NaN, wrong source type, missing key/epoch. | 422/400 structured reason; no invalid TD write; bounded diagnostic. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-003 | 1767 | C/I | 500/501 records and 1MiB boundary; oversized single model body. | Limit enforced, split valid batch, explicit oversized failure/chunking; no truncate. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-004 | 1768 | I | Send same event repeatedly with same payload and same sequence. | Duplicate status based on ledger state, one semantic row. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-005 | 1769 | I | Same event key different hash; same sequence different event key. | Conflict/quarantine; old row unchanged, no false duplicate-applied. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-006 | 1770 | I/F | Drop response after durable receipt, resend batch. | Receipt idempotent, materializer once, final correct. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-007 | 1771 | I/F | Kill Center before inbox transaction commit. | No receipt; retry succeeds, no missing row. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-008 | 1772 | I/F | Kill Center after inbox commit before apply. | Restart resumes leased/pending rows; receipt not final until visible. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-009 | 1773 | I/F | Kill Center after TD write before APPLIED ledger update. | Deterministic retry/reconcile, one stored row. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-010 | 1774 | I/F | Drop final ACK response; Edge restarts before cleanup. | Resend/poll same key -> duplicate-applied; no duplicate; cleanup only after ACK. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-011 | 1775 | I | Receive sequences 1,3,2; then query applied checkpoint each step. | Contiguous watermark stops at 1 until 2 applied; 3 does not skip gap. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-012 | 1776 | I | Latest lane seq high while history seq low/pending. | Independent generation/checkpoints, history not discarded. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-013 | 1777 | I | Late old event after current latest newer; same-time tie-break test. | Historical stored when allowed, latest monotonic under actual ordering contract. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-014 | 1778 | I | Restart sender/receiver mid lease; stale worker attempts complete after reclaim. | Fencing token rejects stale completion; no duplicate or stuck lease. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-015 | 1779 | I/F | TDengine down at Center with PG available. | Receipt may be durable; final ACK blocked, sender retains rows; recover correctly. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-016 | 1780 | I/F | PG down at Center; API receives batch. | No receipt on uncommitted data; sender retries; no data claim. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-017 | 1781 | I | Transient 429 Retry-After, 503, timeout, reset connection. | Bounded exponential+jitter retries, no tight loop, no dead-on-N drop. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-018 | 1782 | I | 401/revoked/unsupported protocol during sender. | Auth/version blocked and visible, no endless retry storm. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-019 | 1783 | I | Permanent invalid record in otherwise valid batch. | Per-record disposition; other rows progress; quarantine reason explicit. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-020 | 1784 | G/I | Retry selected quarantined after correcting permissible problem. | Same key/hash and audit; invalid permanent record not silently mutated. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-021 | 1785 | I/F | Disconnect network 1 hour while local PLC still running; generate eligible history. | Local data and UI continue; queued count matches; Center offline/stale. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-022 | 1786 | I/F | Reconnect with 1h backlog and continuous high live rate. | Latest recovers first, history advances fairly, count/hash match within capacity. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-023 | 1787 | I/F | Restart Edge multiple times during outage. | Journal, generation, policy, cursor stable; no duplicate or lost pending. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-024 | 1788 | I/F | Restart Center during outage and reconnect many Edge simultaneously. | All permitted peers resume, fair per-peer budget; no global lock starvation. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-025 | 1789 | G/I | Disk budget crosses warning and critical thresholds. | Visible status/count/bytes; no fake ETA; local reserve protected. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-026 | 1790 | I/F | Fill sync journal quota; local TD still available. | Explicit gap/capture failure, no silent drop; recovery backfill available local range. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-027 | 1791 | I/F | Disk full including reserve and local TD/PG. | Local failure surfaced; coverage unknown not complete; restore after free space. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-028 | 1792 | I | Local retention prunes unsynced past range before recovery. | Gap unavailable and count if known, no synthetic values; job Partial. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-029 | 1793 | I | ACKed payload compaction then replay old event within permitted horizon. | Dedup ledger or deterministic hash verification prevents duplicate. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-030 | 1794 | I | Old checkpoint after ledger compaction beyond horizon. | RESYNC_REQUIRED + explicit coverage, no fake advance. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-031 | 1795 | P | Replay drain rate > production and <= production scenarios. | ETA computed only positive net rate; growing backlog label otherwise. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4B-032 | 1796 | P | Stress 10 Edge with slow network/one flood sender. | Fair limits, stable local pipeline, responsive Center and bounded memory. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-001 | 1802 | G | New Backfill choose valid source/history mode/from/to; preview retained range, start. | Job id, coverage estimate honest, progress from server; data query correct. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-002 | 1803 | G/C | From>=To, empty range, invalid timezone, oversized window, unavailable/denied source. | Field error/partial warning, no unauthorized job. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-003 | 1804 | G | Backfill requested while Edge offline. | Available unknown and explicit queue confirmation; no fabricated count. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-004 | 1805 | I/F | Stop backfill worker mid page, restart. | Durable cursor resumes; no duplicate overlap or missing records. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-005 | 1806 | I | Backfill window overlaps live capture and late arrival same timestamp. | Canonical key dedupe; exact eligible set; no timestamp-only skip. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-006 | 1807 | G/I | Cancel backfill in progress; retry failed job. | Already applied retained, future work stops, retry idempotent and coverage honest. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-007 | 1808 | I | Source archived/denied or retention changes while backfill page in-flight. | Revalidate policy; explicit partial/excluded; no leakage. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-008 | 1809 | G/I | Origin Edge A reset while B keeps generating data. | A current epoch fence, B latest/history unchanged; old A history explicit retained. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-009 | 1810 | I/F | Late old A epoch batch arrives after epoch transition; kill receiver mid transition. | Current projection unaffected; terminal fenced/gap explicit; monotonic epoch persisted. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-010 | 1811 | I | Duplicate/lower epoch transition or spoof B epoch by A. | No backward epoch/foreign update; idempotent duplicate valid only. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-011 | 1812 | G/I | Central replica purge A with confirmation and affected dashboard list. | Only A selected range cleared; no remote reset; no auto rehydrate without explicit job. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-012 | 1813 | G/I | Cancel central purge and clear only center-owned derived data. | Cancel no side effect; derived reset not affect A/B replicas/local storage. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-013 | 1814 | I/F | Restore Edge same ID with older generation/checkpoint. | Compare/reconcile or new explicit generation; no sequence reuse wrong hash. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P4C-014 | 1815 | I/F | Restore Center backup older than Edge final ACK. | Coverage mismatch visible, require repair/backfill, don't claim old ACK still present. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-001 | 1821 | G | Center Overview with 2 online and one offline Edge. | Accurate counts/health and clickable filter; no fake local PLC metric. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-002 | 1822 | G | Connections mirrored list filter and detail; try edit/test/delete controls. | Read-only, Open Edge, no OT mutation; actual server denied. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-003 | 1823 | G | Signals catalog duplicate key/name two origins; search and select. | Correct mapped identity/path; latest provenance, no cross origin match. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-004 | 1824 | G | Historian select A and B mixed latest/full-history/snapshot. | Only eligible history options; per-series reason; remaining chart renders. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-005 | 1825 | I | Query time range with complete, empty covered, pending, unavailable intervals. | Four distinct semantics, no interpolation across unknown gap; correct CSV coverage. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-006 | 1826 | I | Center raw and recorded modes, aggregate min/max/avg/count/value_at with mixed origins. | Matches oracle of eligible records, separate fidelity/units, stable paging. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-007 | 1827 | G | Export mixed-origin CSV and inspect origin, UTC/timezone, units, quality and malicious formula text. | Correct metadata, safe CSV escaping, no secrets or unexpected remote calls. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-008 | 1828 | G/I | ON_CHANGE unchanged with fresh source evidence and then link down. | No false stale while evidence fresh; offline last-known with correct timestamp/quality. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-009 | 1829 | G/I | Create central TDengine DB/table and bind A signal/B model field via wizard. | Only Central TDengine DDL/write; local Edge DB unchanged; provenance. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-010 | 1830 | G/C | Open Edge inventory table and try edit/drop/DDL via direct API. | Read-only UI and backend guard; last inventory timestamp. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-011 | 1831 | I | Late history backfill on central binding that records latest ON_CHANGE. | No fabricated live derived event; central replicated history query separate. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-012 | 1832 | G/I | Create Enterprise Data Model with Signal A + Model Field B and custom nested body. | Typed values/metadata correct; Center engine executes only owned model. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-013 | 1833 | I | Enterprise input stale/null/missing/BAD and time skew beyond configured threshold. | Correct missing/quality policy, no zero fabrication or false simultaneous values. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-014 | 1834 | I | Replicated model spec received while scheduler runs. | Mirror not executed, no new local model samples/duplicates. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-015 | 1835 | G/I | Create dashboard in Center with 10 machine statuses across 10 Edge. | Picker cross-edge, correct labels/value and binding identity; no direct remote DB query. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-016 | 1836 | G/I | Offline one Edge among 10, reload Dashboard and change time range. | Other nine remain responsive; affected widget stale/coverage reason, no zero/STOPPED fabrication. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-017 | 1837 | G/I | Mirror published dashboard revision and asset; local draft edits only. | Published mirror only, mapped references and assets verified; no draft leakage. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-018 | 1838 | G/I | Duplicate mirrored dashboard to Center, edit and publish copy. | Independent ID/owner/revision; original Edge document unchanged. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-019 | 1839 | G/C | Mirror edit/delete/publish/restore direct route and API. | Permission denied; no origin mutation. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-020 | 1840 | G/I | Mirror missing source/asset, unsupported renderer/schema, dynamic property/Canvas reference. | Explicit degraded placeholder/reason; other content works; no unsafe script/URL. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-021 | 1841 | G/I | Resource variable signal_key same key different Edge; change variable. | Exact chosen resource mapping; no auto-match by display name. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-022 | 1842 | G/I | Template Data Roles missing/ambiguous field, duplicate names, collection dynamic selector. | Unresolved and clear validation, no silent remap; valid selection correct. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-023 | 1843 | G/I | Popup trend/timeSync/cursor and property binding on replicated Signal/Model Field. | Existing semantics unchanged, coverage and quality correct; no per-widget WAN fetch. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-024 | 1844 | G/I | Move/rename/detach mount with active dashboard bindings. | Stable IDs; correct source label/path, no broken binding from rename. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-025 | 1845 | G/I | Scope revoked while dashboard open, then browser refresh. | No new inaccessible values or query leakage; stale cached value handled according to privacy contract. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P5-026 | 1846 | P | 49 widgets and Canvas at existing capacity limits on Center; same local Edge workload. | No unbounded rendering/network, measured latency; existing limits maintained. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-001 | 1852 | G | Open Edge sidebar in both roles; collapse/expand parent, navigate child, refresh. | Exactly three role-appropriate children; active path correct, previous groups preserved. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-002 | 1853 | G | Topbar role chip and browser title/breadcrumb for all new paths. | Correct role/label, same existing typography and shell dimensions. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-003 | 1854 | G | Compare actual screenshots Connections vs Edge Instances and Factory Model vs Resources tab. | Same tokens/spacing/button/card/modal patterns; no separate theme, no overflow. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-004 | 1855 | G | Resize desktop/tablet/mobile and zoom 200%; use keyboard only. | Usable controls, focus order, no clipped primary actions, table scroll accessible. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-005 | 1856 | G | Open modal, Tab/Shift+Tab/Escape/close, unsaved changes confirm. | Focus trapped/returned; cancel no mutation; background not scroll unexpectedly. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-006 | 1857 | G | Slow API list and refresh, rapidly switch filter/route. | Loading state stable; obsolete fetch ignored/aborted, no wrong data flash. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-007 | 1858 | G | API 403, 404, 409, 422, 429, 503, network timeout on each new page. | Structured actionable messages, retry as appropriate, no uncaught crash or blank page. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-008 | 1859 | G | Double-click Connect/Save/Apply/Backfill/Revoke and rapid Enter. | Pending disabled, idempotent backend; exactly one mutation. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-009 | 1860 | G | Diagnostics severity/category/time/Edge filters, row drawer, copy correlation ID. | Correct scoped result/time, safe copy, no credential payload. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-010 | 1861 | G/I | Export diagnostics with secret fixture, code, headers and hidden model field. | Redacted scoped file; search bytes for fixture secret, none present. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-011 | 1862 | G | Progress unknown denominator, offline metrics, no records, growing queue. | Unknown dash/labels, no fake 0/100% or ETA; last known timestamp clear. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-012 | 1863 | G | Backfill and policy version conflict from another tab during edit. | Unsaved inputs and conflict guidance, no overwrite. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-013 | 1864 | G | Center Edge row revoked or deleted externally while detail open. | Correct state/not-found and back navigation; no stale allowed actions. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-014 | 1865 | G | Open local Edge after WAN disconnected, navigate all existing pages and Edge diagnostics. | Local browser connectivity distinct from center link; no global unusable banner. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-UX-015 | 1866 | G | Check disabled button explanation and status by text/icons without color. | Accessible label/status, consistent semantic color. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-001 | 1872 | I | Inspect listening sockets and firewall rules on hosts. | Only intended app listener accessible LAN; PG/TD/RMQ not reachable from peer hosts. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-002 | 1873 | I | Attempt unauthorized cross-tenant/mapped ID queries/list/export/storage/detail; forged role. | Denied server-side; no data leakage. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-003 | 1874 | I | Stored text names/metadata containing script/HTML/unsafe URL/SVG. | Escaped/sanitized; no JS execution, no arbitrary outbound request. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-004 | 1875 | I | Inspect logs, API response, browser storage and diagnostic export after all pairing cases. | No plaintext pairing code/token/password/OT secrets, except one-time authorized code screen. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-005 | 1876 | I/F | Certificate expiry or rotation during outage, reconnect. | Fail closed until repaired; local operation uninterrupted, recovery same identity. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-006 | 1877 | I | HTTP remote plaintext to credential-bearing routes. | Rejected/redirect without credential exposure per TLS design; localhost test separate. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-007 | 1878 | I/F | Clock skew A vs Center; out-of-order event times, expired invites. | Server clock for TTL/lease, original event times preserved; skew diagnostic; no automatic timestamp rewrite. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-008 | 1879 | I/F | RabbitMQ local unavailable then recover while Center link online/offline. | Existing local spool/replay works; no sync before local confirmation; no double poll. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-009 | 1880 | I/F | Power cycle Edge/Center host test VM at durable boundaries. | Measured recovery evidence; no claim untested power-loss guarantee. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-010 | 1881 | I | Backup/restore both nodes with journal, catalog, TD and credentials encrypted. | Same IDs and checkpoints reconciled; readable data; no plain secrets in artifact. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-011 | 1882 | I | Two routed private subnets, no internet DNS, Edge-initiated handshake. | Same API/data architecture, only network route/trust config; no cloud or DB ports. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-012 | 1883 | P | Soak 24h candidate with mixed protocols/models and network flaps. | Measured actual duration/rates/CPU/memory/disk, no unexplained growth/loss. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-013 | 1884 | P | Compare baseline/local Edge before after capture at same load. | Candidate budget ≤10% degradation or report blocker with data, no arbitrary PASS. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-014 | 1885 | P | 10 Edge reconnect simultaneously, slow receiver and heavy dashboard queries. | Fair backlog progress, bounded memory/connection pool, p95/p99 actual metrics. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-015 | 1886 | I | Run CI unit/contract/integration/TS test actual commands and inspect output. | Actual executed counts, failures/skips listed; web build not substituted for TS tests. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-016 | 1887 | G | Full Windows EXE setup/upgrade/reboot/repair/uninstall preserve acceptance. | Artifact digest, screenshots and install logs; no claim installer ready if unavailable. | UNVERIFIED | No direct release-candidate evidence linked |
| EC-P6-017 | 1888 | G | End-to-end two Edge and Center as user with no terminal except tester fault harness. | Complete workflow §38, all required actions actual GUI and correct backend state. | UNVERIFIED | No direct release-candidate evidence linked |

#### 38 — Computer Use workflows (30)

The isolated three-node Docker environment started in run 8227. The browser agent hit a quota limit (HTTP 429) before opening it. All GUI outcomes below still lack direct release-candidate evidence; the Docker environment also cannot stand in for Windows installer or ten-VM coverage.

| ID | Plan line | Level | Scenario / action | Expected | Status | Evidence / actual result |
|---|---:|---|---|---|---|---|
| U01 | 1896 | — | Cài cùng installer lên VM A; mở app; chọn Edge; tạo admin | Overview mở, role EDGE, không yêu cầu Center; screenshot setup | UNVERIFIED | No direct release-candidate evidence linked |
| U02 | 1897 | — | Tạo enterprise/site/area/resource custom trong Hierarchy Structure A | Tree đúng, Knowledge Graph đúng, ID fixture | UNVERIFIED | No direct release-candidate evidence linked |
| U03 | 1898 | — | Vào Connections → thêm và test protocol local; Add Data Wizard → bind Signal | Data nhận đúng timestamp/type/quality; lưu actual source samples | UNVERIFIED | No direct release-candidate evidence linked |
| U04 | 1899 | — | Vào Data Models → tạo JSON body có nested fields, null, missing, calculated values | Preview, RUNNING, snapshots và schema đúng | UNVERIFIED | No direct release-candidate evidence linked |
| U05 | 1900 | — | Storage Management → tạo database/subtable/binding theo workflow hiện tại, bật ON_CHANGE/recording | Query Historian operational/recorded; oracle local | UNVERIFIED | No direct release-candidate evidence linked |
| U06 | 1901 | — | Dashboard → tạo Grid và Canvas; bind vài Signal/Model Field; publish | Viewer local chạy, revision và asset manifest | UNVERIFIED | No direct release-candidate evidence linked |
| U07 | 1902 | — | Cài B cùng installer, chọn Edge, tạo resource trùng code và domain khác A | Local hoạt động độc lập, không có assumption PC03/CNC | UNVERIFIED | No direct release-candidate evidence linked |
| U08 | 1903 | — | Cài C cùng installer, chọn Center | Center role, 3 child Edge nav; Data Collector read-only; no OT process | UNVERIFIED | No direct release-candidate evidence linked |
| U09 | 1904 | — | Tại A Edge → Center Connection → Allow pairing → chọn scope và generate code | Code TTL/fingerprint, local deny field private | UNVERIFIED | No direct release-candidate evidence linked |
| U10 | 1905 | — | Tại C Edge → Edge Instances → Add Edge → nhập IP A/8080 → Test → xác nhận fingerprint → code → Connect | Connected only after registration; Initial sync; one registry row | UNVERIFIED | No direct release-candidate evidence linked |
| U11 | 1906 | — | Làm tương tự B; thử sai code trước rồi đúng code | Sai bị chặn, đúng kết nối, không duplicate | UNVERIFIED | No direct release-candidate evidence linked |
| U12 | 1907 | — | Detail A → Resources → Attach; gắn vào Site A; B vào Area B; mở Factory Model | Boundary, subtree, same code distinct ID; mirror read-only | UNVERIFIED | No direct release-candidate evidence linked |
| U13 | 1908 | — | Edge → Synchronization → Policies → Latest default; Add rule Full history for selected source; Local only private; preview/save | Desired/applied revision đúng, actual policy active | UNVERIFIED | No direct release-candidate evidence linked |
| U14 | 1909 | — | Backfill → chọn source/time → preview → Start; mở Progress | Receipt vs applied, coverage, counts và history chính xác | UNVERIFIED | No direct release-candidate evidence linked |
| U15 | 1910 | — | Center → Signals/Data Models → xem nguồn A/B; tạo Enterprise Model | Correct cross-Edge input and output, source provenance | UNVERIFIED | No direct release-candidate evidence linked |
| U16 | 1911 | — | Center → Storage Management → create central object + bind source A/B | Central database only; inventory Edge read-only | UNVERIFIED | No direct release-candidate evidence linked |
| U17 | 1912 | — | Center → Dashboard Studio → create dashboard nhiều Edge; status/trend/table/canvas; publish | Source picker không yêu cầu IP/SQL; actual values/history | UNVERIFIED | No direct release-candidate evidence linked |
| U18 | 1913 | — | Detail A → Dashboards → View mirror, Duplicate to Center; edit copy | Read-only original; independent copy; missing source reason | UNVERIFIED | No direct release-candidate evidence linked |
| U19 | 1914 | — | Tester cắt link A↔C nhưng vẫn giữ OT A. User mở A, tiếp tục tạo/đọc data, model, dashboard | Local unaffected; Center A offline/last known; B vẫn live | UNVERIFIED | No direct release-candidate evidence linked |
| U20 | 1915 | — | Trong outage, đổi tên/move resource A, generate history, restart A | Journal và metadata durable; local tiếp tục; Center cached | UNVERIFIED | No direct release-candidate evidence linked |
| U21 | 1916 | — | Khôi phục link; kiểm tra Progress/Diagnostics, mở Center Dashboard | Latest phục hồi nhanh, backfill dần đủ; correct count/hash; no duplicate | UNVERIFIED | No direct release-candidate evidence linked |
| U22 | 1917 | — | Tại C đổi policy khi A offline; resume và xem applied/rejected | Desired pending, actual applied only after ACK | UNVERIFIED | No direct release-candidate evidence linked |
| U23 | 1918 | — | Test pause/resume, retry quarantine, cancel job, export diagnostics | Tất cả action có đúng hậu quả và audit; no secret | UNVERIFIED | No direct release-candidate evidence linked |
| U24 | 1919 | — | Move mount A; refresh dashboard; xem Historian; kiểm tra B | Stable mapping và unchanged history | UNVERIFIED | No direct release-candidate evidence linked |
| U25 | 1920 | — | Tester reset telemetry A trên isolated fixture, verify epoch; kiểm tra B | B không ảnh hưởng; old A history policy rõ; A current reset | UNVERIFIED | No direct release-candidate evidence linked |
| U26 | 1921 | — | Center revoke A; thử gửi machine request; kiểm tra A local | Auth denied, local vẫn chạy, central replica retained | UNVERIFIED | No direct release-candidate evidence linked |
| U27 | 1922 | — | Re-pair A same identity; verify scope/checkpoint; nếu cần repair backfill | Không tạo duplicate origin hoặc reset history | UNVERIFIED | No direct release-candidate evidence linked |
| U28 | 1923 | — | Repeat deployment with ten Edge and routed network fixture | One dashboard 10 origins; no dependency on inbound Edge after pair | UNVERIFIED | No direct release-candidate evidence linked |
| U29 | 1924 | — | Reboot hosts, backup/restore and recheck local + center pages | Persisted identity, state recovery and honest coverage | UNVERIFIED | No direct release-candidate evidence linked |
| U30 | 1925 | — | Full regression and screenshot compare; document issues and fixes | Gate evidence actual; no mock screenshots or fabricated PASS | UNVERIFIED | No direct release-candidate evidence linked |


---

### Edge Architecture Review Remediation Report (`review_edge.md`)

**Branch:** `edge`

**Scope under review:** **23 findings** (`EDGE-001` through `EDGE-023`), UI/UX enhancements (**Sections 6.2–6.4**), benchmark (**Section 7**), and **26 regression scenarios** from `review_edge.md`. The **acceptance traceability matrix** separately lists the 269 plan cases and 30 Computer Use workflows; listing a case does not mark it passed.

> [!IMPORTANT]
> Verification is incomplete. The matrix below tracks implementation areas; a code change or related unit test is not proof that the original end-to-end scenario passed.

---

#### 1. Verification Summary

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

#### 2. Finding-by-Finding Implementation Matrix (`EDGE-001` – `EDGE-023`)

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
| **EDGE-010** | Center có thể báo historical coverage COMPLETE không chính xác | `query_replica_history` compares requested `start_dt, end_dt)` against `replica_source_capabilities` (`replicated_from`, `replicated_to`) and returns `UNAVAILABLE` / `PARTIAL` / `COMPLETE` | `adapters.py` | `test_r15_partial_coverage_when_window_exceeds_replicated_range` |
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

#### 3. UI/UX Remediation (`6.2` – `6.4`)

- **6.2 Edge Probe & Auto TLS Discovery (`AddEdgeDialog.tsx`, `fleet/service.py`):** Probing an Edge host on HTTP `:8080` automatically discovers the HTTPS `:8443` `advertised_endpoint` and extracts its SHA-256 TLS fingerprint (`test_ui_6_2_probe_edge_discovers_tls_from_8080`).
- **6.3 Synchronization and backfill (`SynchronizationPage.tsx`, `POST /api/v1/sync/backfill/preview`):** Four representations and explicit source scope. The picker uses the origin catalog and accepts direct resource signals, signal IDs, snapshot model IDs, or exact recorded `(model_id, field_path)` pairs. The server scopes available replicated coverage and uses unknown where retention or counts are not provable. Focused selector/backfill tests **12 passed** and the final TypeScript check passed in the [selector implementation session. Mixed versions require upgrading source Edges before creating filtered jobs and finishing or canceling in-flight recorded jobs before upgrading. Real paired browser acceptance is still open.
- **6.4 Edge Detail (`EdgeDetailPage.tsx`):** Overview reads seven health axes and separates local pause, Center pause and security suspension. The deployed five-tab walkthrough still needs to confirm resource revisions and mounts; signal and model-field latest/quality; published dashboard mirrors and duplication/remapping; and Storage schema, retention and bindings.


#### 4. Regression traceability (source review §10)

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

#### 5. Historian recorded-mode repair and lab network incident (2026-12-03)

##### 5.1 `mode=recorded` returned 0 rows for Data Model field recordings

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

##### 5.2 Historian "Records (buckets)" pagination was inert

`RecordsTable` reset its page index through an effect keyed on the `series` array, which the parent
re-creates on every periodic refresh; each refresh therefore pushed the reader back to page 1, so
"Next" appeared to do nothing. The effect now keys on the series tokens (`series.map(s => s.token)`),
and the rendered page is clamped with `Math.min(page, pages - 1)` so a shrinking result set cannot
leave the table on a non-existent page. File: `apps/web/src/pages/historian/HistorianPanels.tsx`.

Verified in the browser on the rebuilt appliance: the label went "1–50 of 564" → "51–100 of 564" and
was still "51–100 of 564" seven seconds later, with `First`/`Previous` enabled.

##### 5.3 Storage "Location" showed only the database alias

The tenant database is browsed under the display alias `factorix_telemetry_main` while DDL and
Historian tokens use the physical `fx_t_<tenant>`. The objects table now prints the physical name
under the alias in the `Location` cell whenever they differ — the same treatment the Databases tab
already used — so the two names no longer look like different databases. File:
`apps/web/src/pages/storage-management/StorageObjectsTable.tsx`.

##### 5.4 Lab network incident — a Docker subnet covered the plant LAN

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
- **Prevention recorded in** `Phần VI — Kiểm thử` (never create a Docker network on
  `192.168.0.0/16` while testing against a real plant; keep test networks in `172.17.0.0/16`–
  `172.31.0.0/16`) and in `wiki/README.md` §8 troubleshooting table.

This incident was environment, not product: the appliance never lost data, the collector simply had
no route to the source.

##### 5.5 Recorded history stopped at the oldest page of the window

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

##### 5.6 CI `storage-integration` failed only on the subprocess recovery test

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

#### 6. Per-finding verification (`EDGE-001` – `EDGE-023`)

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

#### 7. Second remediation pass: `EDGE-024` – `EDGE-031`

The review in `C:\Users\Ave-T14-001\Downloads\review-edge.md` (sections 4–5) raised eight findings on
top of the 23 already closed above. All eight were reproduced against the code and fixed on `edge`;
the live appliance was rebuilt and migrated afterwards.

##### 7.1 What changed

| ID | Fix |
|---|---|
| EDGE-024 | Recorded backfill replays the stored contract: physical `event_key` (no `rec:` hash), `data_epoch`, `quality`/`quality_reason`, `is_null`, `source_timestamp`/`publish_timestamp`. Every scanned row is emitted (no NULL filter) and pagination uses the composite cursor `(ts, event_key)` with `ts > last OR (ts = last AND event_key > last_ek)`. `replica_history_records` and the `rep_*` stables gained `quality_reason` and `is_null` (migration `0023`). |
| EDGE-025 | The embedded-PostgreSQL tuner no longer writes `synchronous_commit = off`; it rewrites any existing line to `on` and appends it when absent. Derived-state transactions keep their own `SET LOCAL` scope. |
| EDGE-026 | `StorageRevisionService.resolve_bindings` resolves a signal in `signal_definitions` first, then in `replica_signals` (tenant-scoped) and refuses an archived/inaccessible replica with `REPLICA_SIGNAL_UNAVAILABLE`; the binding records `source_origin = REPLICA` and keeps the mapped Center id. `load_models` unions `replica_models.fields_json` (no fabricated spec). A replicated model snapshot is recorded through `storage_model_recorder` only while the Edge link is `ONLINE`. |
| EDGE-027 | `replica_latest` updates compare the full `(epoch, event_time, sequence)` tuple parsed from the stored `ordering_key`, so a later sequence wins when timestamps tie. |
| EDGE-028 | `query_replica_history(..., mode=...)` filters recorded vs live streams; every point carries `stream_kind` and `record_kind` (`REPLICATED_RECORDED` / `REPLICATED_OPERATIONAL`), plus `quality_reason`/`is_null`. Historian passes the selected mode and the UI labels both replica kinds. |
| EDGE-029 | Connection create/pause/resume/update/archive, Data Model create/patch/state/archive, signal bulk create/properties/action (including tombstones) and dashboard archive/unarchive/permanent delete now emit a catalog delta in the mutation transaction. |
| EDGE-030 | Migration `0024` adds `replica_catalog_revision` (per-tenant counter), renumbers the journal contiguously and enforces `UNIQUE (tenant_id, revision)`. `record_catalog_change` allocates via `INSERT … ON CONFLICT DO UPDATE … RETURNING`; the snapshot reports `catalog_revision = 0` for an empty journal; the sender pushes only the contiguous prefix and advances `last_pushed_catalog_rev` only after a successful send; `emit_catalog_change_safely` logs the swallowed exception instead of hiding it. |
| EDGE-031 | The original script review covered external and embedded PostgreSQL, a SQLite snapshot and the TLS identity. The current [component backup runbook](#backup-verification-restore--migration-rollback-runbook) supersedes those mechanics. Embedded mode uses Docker's postgres OS user, optional files have explicit presence indicators and rotation checks the installation and marker. Only the isolated drill covers a staged cold broker archive. |

##### 7.2 Per-finding verification

| ID | Failure mode exercised | Test | Verdict |
|---|---|---|---|
| EDGE-024 | Backfill preserves identity/quality/NULL/epoch and pages tied timestamps | Unit `test_recorded_backfill_keeps_identity_quality_and_pages_tied_timestamps`; Int `test_real_pg_td_recorded_metadata_and_stream_kind_r24_r28` | PASS |
| EDGE-025 | Entrypoint never disables durability | Unit `test_r21_single_leader_lock_and_entrypoint_config` (asserts `synchronous_commit = on`, no `= off`) | PASS |
| EDGE-026 | Replica signal/model binding resolves without fake ids; archived replica refused | Int `test_real_pg_replica_signal_and_model_binding_resolver_r26` | PASS |
| EDGE-027 | Same epoch/timestamp resolves by sequence | Int `test_real_pg_replica_latest_uses_sequence_tie_breaker_r27` | PASS |
| EDGE-028 | Recorded vs live stream labelling end to end | Int `test_real_pg_td_recorded_metadata_and_stream_kind_r24_r28` | PASS |
| EDGE-029 | Catalog deltas for connection, signal bulk, model, dashboard | Int `test_real_pg_connection_create_pause_archive_catalog_emitters_r29`, `test_real_pg_signal_bulk_and_model_catalog_emitters_r29`; Unit `test_publish_archive_delete_emit_catalog_changes` | PASS |
| EDGE-030 | Concurrent revisions are unique/contiguous; empty journal is revision 0; holes hold the prefix | Int `test_real_pg_catalog_revision_allocator_serialises_writers_r30`, `test_real_pg_catalog_revision_zero_and_contiguous_prefix_r30` | PASS |
| EDGE-031 | PostgreSQL backup paths, spool and TLS export at the original review revision | Script review and read-only probes in §7.4 | PASS for those stages only. This result cannot certify a common recovery point. |

##### 7.3 Suites run on the final code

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

##### 7.4 Live appliance deployment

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

## Phần IX — Phân phối, cài đặt và phát hành

Phần này mô tả bộ cài offline: gói ZIP, compose template, release tooling và vòng đời cài đặt trên máy đích. Nguồn đọc được của phần này nằm ở `infrastructure/distribution/`, `apps/bootstrap/` và `tools/release/`; catalog Harness tương ứng là `distribution`, `installer-bootstrap`, `installation-lifecycle`, `release-tooling` và `deployment-configuration`.

**Mốc nghiệm thu:** `0.1.0-demo.8`, source `9909a9433fb49c1d7d7af4e528106e0e161528e7`, ZIP 721.647.208 byte, SHA-256 `b7d12824e5bcf2391a6a77e0765931192befd1c0945782664cd40d953c8091a6`. Bằng chứng nằm trong hai báo cáo cạnh ZIP trên VPS, ngoài Git worktree.

### Contract: gói phân phối và compose template

Producer là `tools/release/packaging.py`; consumer là thư mục giải nén của người vận hành, hai launcher và project Compose được sinh ra từ `infrastructure/distribution/compose.template.yaml`.

- ZIP phải chứa đúng bộ tệp: `Setup-Windows.exe`, `setup-windows.cmd`, `setup-linux.sh`, `bin/factorixctl-linux-amd64`, sáu tài liệu `deployment/` (`compose.yaml`, `configuration.schema.json`, `defaults.json`, `clean-state-allowlist.json`, `resource-policy.json`, `retention-policy.json`), `release/manifest.json`, `release/build-info.json`, `release/SHA256SUMS.txt`, `images/factorix-images.tar.gz`, `licenses/THIRD-PARTY-NOTICES.txt`, `README.md`, `README.html`, `RELEASE-NOTES.md`. `packaging.verify` từ chối mọi thành phần thừa, thiếu, trùng tên (kể cả khác hoa thường), đường dẫn tuyệt đối, `..`, dấu `\` hoặc symlink.
- `service-catalog.yaml` khai báo bốn service với mount, port nội bộ, healthcheck và license; `image-lock.json` ghim ba image phụ thuộc bằng digest và ánh xạ sang alias thuộc FactoriX (`factorix-deps/...`). Compose dùng `pull_policy: never`, nên lúc chạy không truy cập registry và không ghi đè tag lạ trên máy.
- Project công bố đúng hai cổng của app (`${FX_HTTP_BIND}:${FX_HTTP_PORT}:8080`, `${FX_HTTPS_BIND}:${FX_HTTPS_PORT}:8443`). PostgreSQL, RabbitMQ và TDengine chỉ nằm trong network nội bộ, không có mapping `ports:`.
- Năm volume là external và có tên tường minh (`FX_PG_VOLUME`, `FX_RMQ_VOLUME`, `FX_TD_VOLUME`, `FX_TD_LOG_VOLUME`, `FX_APP_VOLUME`); thiếu biến thì Compose dừng thay vì tạo volume ẩn danh. TDengine giữ cả `/var/lib/taos` và `/var/log/taos` trên volume có tên.
- Cả bốn service dùng chung anchor logging `driver: local`, `max-size: 20m`, `max-file: 5`.
- `resource-policy.json`, `retention-policy.json` và `clean-state-allowlist.json` được đóng gói như tài liệu chính sách. `packaging.py` sao chép chúng vào `deployment/`; runner nghiệm thu đọc `clean-state-allowlist.json`. Installer không áp các ngưỡng `resource-policy.json` như chính sách runtime.
- PostgreSQL dùng `scram-sha-256` cho kết nối TCP nội bộ (kể cả loopback). RabbitMQ dùng `nc -z 127.0.0.1 5672 && wget -q --spider http://127.0.0.1:15672/`, tránh khởi chạy Erlang VM cho mỗi healthcheck trên máy hạn chế CPU. Compose chờ `StartingDatabases` tối đa 360 giây.

### Contract: release manifest và danh tính image

Producer là `manifest.make_manifest` và `packaging.make_zip`; consumer là `packaging.verify`, bộ đọc `Package` trong bộ cài và release index.

- Manifest có `schema_version: 1`, `version`, `source_commit` (40 ký tự hex), một Alembic head duy nhất, `capabilities` (`ota: false`, `managed_database_encryption: false`) và alias kèm image ID cho `app`, `postgres`, `rabbitmq`, `tdengine`.
- Thư mục gốc trong ZIP phải là `FactoriX-<version>`; `release/SHA256SUMS.txt` phải liệt kê đủ mọi thành phần còn lại; tệp `.zip.sha256` cạnh ZIP phải khớp byte của ZIP.
- `images.locked_images` so image ID cục bộ với lock và từ chối khi một alias đang giữ byte khác; `export_images` kiểm lại toàn bộ alias, config và layer của archive đã lưu.
- Giới hạn đã biết: `verify` chỉ chứng minh tính nhất quán nội bộ của gói, không chứng minh gói được build từ đúng commit mà nó khai. Liên kết đó chỉ do `build` tạo ra.

### Contract: registry, journal và vòng đời cài đặt

Producer là `installation.install` và mọi action vòng đời; consumer là `installation.manage`, `lifecycle.provision`, `lifecycle.uninstall` và `status`.

- `installation.json` giữ plan, state và fingerprint của package; `journal.json` giữ loại thao tác, state, stage hiện tại và các stage đã xong; `resource-inventory.json` giữ deployment ID, daemon ID và danh tính từng tài nguyên thuộc sở hữu.
- Trên Windows, ACL thư mục quản lý cấp cho SID người dùng hiện tại (`whoami /user /fo csv /nh`), áp lên thư mục với quyền kế thừa, không áp đệ quy vào tệp hiện hữu.
- Cả ba được ghi qua `registry.write_json` (ghi tệp tạm rồi đổi tên) sau khi `registry.no_links` từ chối symlink. Mọi thao tác thay đổi trạng thái lấy khóa theo daemon và khóa theo instance.
- `lifecycle.VOLUMES` cố định năm hậu tố volume; `provision` tạo network và volume với nhãn `com.factorix.managed`, `com.factorix.instance-id`, `com.factorix.intent` rồi ghi danh tính từng đối tượng vào journal.
- Chỉ đối tượng có nhãn khớp **và** danh tính khớp bản ghi mới được thao tác; còn lại in `Preserving unowned Docker <kind> <name>`. Nếu một data volume đã thuộc journal mà biến mất, quá trình dừng với `An existing data volume is absent; refusing to create an empty replacement`.
- `uninstall` mặc định giữ dữ liệu (state `REMOVED_RUNTIME_DATA_PRESERVED`); xóa dữ liệu cần `--delete-data --confirm-delete "DELETE FACTORIX" --yes`, và mọi phản hồi đều ghi `secure_erase: false`.
- `cleanup` hiện trả `NO_ELIGIBLE_RESOURCES` và không xóa gì; `storage` báo dung lượng daemon nhưng để `estimated_reclaimable`, `docker_logical_reclaimed`, `host_free_space_delta` là `null` kèm ghi chú.

### Contract: setup handoff và preflight

Producer là `setup-windows.cmd`/`setup-linux.sh`; consumer là `factorixctl preflight`, `setup` và wizard.

- Hai launcher chỉ chuyển tiếp tham số: bản Windows gọi `"%~dp0Setup-Windows.exe" %*`; bản Linux khôi phục quyền thực thi cho `bin/factorixctl-linux-amd64` rồi gọi lại với đúng tham số người dùng.
- `cli.package` yêu cầu thư mục package đã giải nén có `release/SHA256SUMS.txt` hợp lệ; `default_package` tìm package cạnh binary.
- Preflight trả `blocked`, danh sách check, SHA-256 của package và version trong manifest, với các trạng thái PASS/WARN/STOP/UNVERIFIED/OWNED/DEFERRED. Chỉ STOP chặn cài và tiến trình thoát mã 2; UNVERIFIED và DEFERRED vẫn hiển thị, không bị nâng thành PASS.
- Wizard chạy trên cổng ephemeral của `127.0.0.1`, in đúng dòng `ssh -N -L <port>:127.0.0.1:<port> <user>@<host>`, và từ chối `Host` lạ, `Origin` không khớp chính xác, cặp session/CSRF sai hoặc DNS-rebinding.
- Plan được tạo từ settings đã validate theo `configuration.schema.json`, được giữ một lần trong wizard và bị từ chối nếu fingerprint thay đổi.
- Mã thoát: `0` thành công, `2` lỗi tham số hoặc preflight bị chặn, `3` lỗi thực thi, `4` `VERIFICATION_INCOMPLETE`.

### Contract: clean-state allowlist

`infrastructure/distribution/clean-state-allowlist.json` khai báo baseline `0024_catalog_revision_allocator`, số dòng chính xác trước first run và sau first run trước khi đăng nhập, danh sách bảng hệ thống được phép có dữ liệu, điều kiện `resource_types.is_system IS TRUE`, và yêu cầu 0 mẫu/snapshot TDengine, 0 backlog RabbitMQ, 0 dòng spool. Producer là chuỗi migration và service cài đặt; consumer là runner nghiệm thu trong `tools/release/validation.py`, không phải một bộ giám sát tại runtime.

### Developer Runbook — build, verify, list, cleanup

Chỉ dùng đúng một quy trình phát hành: `python3 -B -m tools.release`, chạy trên checkout VPS đã commit sạch.

```sh
# 1. Build và nghiệm thu Linux từ commit hiện tại (bắt buộc worktree sạch, cần >= 20 GiB trống)
python3 -B -m tools.release build --ref HEAD --version 0.1.0-demo.9 --platform linux/amd64 --package online

# 2. Kiểm tra một gói đã có (không build lại)
python3 -B -m tools.release verify --package /srv/dangtai/iiot-platform/releases/qualified/0.1.0-demo.9/FactoriX-0.1.0-demo.9-linux-amd64-online.zip

# 3. Xem release index và trạng thái từng bản
python3 -B -m tools.release list

# 4. Ghim/bỏ ghim một bản đã qualified (retention không được xóa bản ghim)
python3 -B -m tools.release pin --version 0.1.0-demo.9
python3 -B -m tools.release unpin --version 0.1.0-demo.9

# 5. Dọn dẹp: mặc định chỉ preview, phải có --yes mới thực thi
python3 -B -m tools.release cleanup --dry-run
python3 -B -m tools.release cleanup --yes
```

Quy tắc của quy trình:

- Build yêu cầu worktree sạch, resolve commit đầy đủ, lưu trữ bằng `git archive` và quét bí mật trên source, trên từng layer image và trên từng tệp của gói; gặp khóa riêng, SQLite, `.env` thật, tên tệp nhạy cảm hoặc dấu `FACTORIX_RELEASE_SECRET_CANARY_*` thì dừng.
- Chỉ builder `factorix-release-builder` (`docker-container`) được dùng; builder khác driver bị từ chối. Trạng thái release nằm ngoài Git worktree và ngoài mọi installation đang chạy.
- Luồng build thường từ chối version đã có. `--rebuild-from-sha256` mở luồng riêng cho gói online đã qualified không OTA, không ghim và không có kênh phân phối: build ID/alias riêng, nghiệm thu Linux bắt buộc, không chuyển bản qualified nếu FAIL. Xem [runbook bộ cài](../harness/runbooks/installer-release.md#2-build-và-kiểm-tra).
- `retention-policy.json` giữ ba bản qualified không ghim, bảo vệ bản ghim và operation đang chạy, và hết hạn staging lỗi sau 24 giờ.
- Tác vụ VS Code (`FactoriX: Build Installer`, `Verify Installer`, `View Release Output`, `Clean Build Resources`) chỉ gọi lại đúng các lệnh trên; riêng `Clean Build Resources` chạy `cleanup --dry-run`, tức là chỉ xem trước.

- Build mặc định chỉ promote bản đạt Linux vào `qualified/`; `--skip-acceptance` chỉ tạo candidate chưa nghiệm thu. Trên VS Code local Windows mở snapshot launcher xác minh và chạy **FactoriX: Build Installer** để build từ VPS, verify và nhận hai tệp có cùng bytes. Demo v1.0.0 kiểm Linux native trên đúng ZIP; Windows chỉ đóng gói và chưa nghiệm thu đầy đủ. Native Windows và GUI là bằng chứng riêng, không suy từ kiểm checksum. Xem [runbook bộ cài](../harness/runbooks/installer-release.md).

### Trạng thái và phần chưa kiểm

| Hạng mục | Kết quả hoặc giới hạn |
|---|---|
| Nghiệm thu tự động trên đúng ZIP `.demo.8` (lịch sử) | **92/92 bắt buộc** theo hồ sơ lịch sử: Linux x86-64 46/46, Windows 11 x64 46/46. Không suy ra kết quả cho bản mới. |
| Nghiệm thu tự động trên đúng ZIP online `.demo.11` | **46/46 bắt buộc trên Linux cache ấm, 3 SKIP** (`WIN-01`, `WIN-02`, `SEN-02`); ZIP private 242226742 bytes, SHA-256 `397cc2d317754c2093eee75d3e267cbf8f6dd9a7d5547c02bad15e74e8af0be7`. Chưa đạt cache trống, Windows, cổng `8080`/browser; chưa phải bản phát hành. |
| Windows 10 Pro (`pc03`, lịch sử `.demo.8`) | Wizard Install → Handover, thiết lập EDGE qua TLS, restart, Manager không cần thư mục giải nén, gỡ giữ dữ liệu → repair, gỡ vĩnh viễn: PASS. |
| LAN HTTPS từ Windows 11 tới Windows 10 (lịch sử `.demo.8`) | HTTPS xác minh chứng chỉ PASS; cổng dữ liệu 5432/5672/6041 không truy cập được qua LAN. |
| Kiểm thử source (lịch sử `.demo.8`) | Các suite `tests/distribution`, `tests/release`, `tests/installation` đã được commit; Rust 59 PASS, Python 82 PASS/5 SKIP trong lượt container lịch sử; kiểm tra cấu hình Compose mới chạy riêng trên VPS và PASS. Harness 6/6 kiểm tra bắt buộc tại mốc bàn giao. |
| Giới hạn | EXE chưa ký; TDengine có `LicenseRef-TAOSData-Commercial`, xem thông báo trong gói. Không có OTA apply/rollback hay mã hóa database do installer quản lý; xóa dữ liệu không phải secure erase. Chỉ nghiệm thu dữ liệu demo. |

## Hợp đồng tích hợp và báo cáo của nhánh 1.1.0

Xem [hướng dẫn thao tác và ví dụ](../wiki/tich-hop-du-lieu.md). Các ADR cũ mô tả mốc thiết kế trước khi bổ sung API tích hợp. Bản phát hành cần có bằng chứng kiểm thử đúng commit và gói cài.

### Danh tính và quyền

- Web Console dùng phiên và CSRF dưới `/api/v1`. Máy khách bên ngoài dùng Bearer dưới `/api/integration/v1`. Hợp đồng máy đọc được tại `/api/integration/v1/openapi.json`. Không tái sử dụng khóa máy ngang hàng hoặc phiên Web Console.
- Ở Center, quyền hiệu dụng là giao của phạm vi đồng bộ, nguồn còn truy cập được, sự đồng ý chuyển tiếp của Edge và quyền ứng dụng theo đối tượng. Định danh theo origin, tenant, epoch và ID nguồn. Khi thiếu chứng cứ hiện hành, ngừng cấp giá trị. Không suy quyền từ tên hay đường dẫn.
- Quản trị viên Edge có thể gửi 1–100 ID tín hiệu duy nhất qua `POST /api/v1/integrations/external-exports/signals/batch`. Mọi điểm phải cùng máy nhận, epoch, policy và trạng thái trước thay đổi. Một xung đột hủy cả giao dịch. Một lần duyệt tạo một phiên bản danh mục. Thông báo thu hồi chỉ thực hiện sau commit và có thể từ chối truy cập ngay. Nếu chưa nhận ACK phải chờ đối soát với Center. Danh mục xác thực là đường phục hồi bền vững.
- Khóa ứng dụng có thể đổi và thu hồi. Hạn mức HTTP gắn với ứng dụng trên tiến trình phục vụ, tách riêng Latest, catalog và history. Giới hạn khi vận hành nhiều tiến trình cần được đánh giá ở mức toàn hệ thống. WS gửi snapshot trước delta. Chế độ Live có thể gộp nhiều thay đổi của một điểm.
- MQTT và HTTPS dùng đích được khai báo, TLS kiểm tra tên máy, DNS giới hạn theo cấu hình và hàng đợi thử lại. Chữ ký webhook bao phủ timestamp và nguyên văn body. Thời gian chờ đọc hoặc ghi trên socket đã bắt tay vẫn có thể thử lại. Lỗi xác thực chứng chỉ phải bị chặn.

### Tái lập kết quả

Nguồn phát sinh sở hữu thao tác ACK và vòng đời sự cố. Center hiển thị chuyển trạng thái đã được cho phép. Khi xuất báo cáo, giữ riêng phiên bản mẫu, phạm vi đã thu hẹp, khoảng thời gian, phiên bản kết quả, nguồn và dấu kiểm quyền. Danh sách quyền trên nhật ký được cố định lúc xếp hàng. Quyền mới không được mở rộng nội dung một tác vụ đang chờ. Thiếu căn cứ kiểm tra phải từ chối tải.

GET `/reports`, `/reports/{run_id}` và `/reports/{run_id}/download?format=pdf` của API tích hợp chỉ đọc. Cần cấp đúng bản kết quả, `reports.read`, quyền với từng nguồn và `reports.download` để tải. Không cấp ra ngoài kết quả có nhật ký cảnh báo hoặc metric tổng hợp khi chưa chứng minh được tất cả thành phần. Tệp PDF/CSV được lưu riêng với mã băm, không có đường dẫn tĩnh công khai. Kiểm tra lại quyền ở lần tải, kể cả sau khi mẫu đã thay đổi.

## Current online installer and OTA contract

The 1.1.0, 1.1.1 and 1.1.2 packages use `0040_output_policy`. The signed application channel preserves the deployed storage services. A host Agent upgrade or schema migration is a separate operation. Review the [Agent eligibility and recovery procedure](../harness/runbooks/ota-release.md) and [operator steps](../wiki/README.md#software-updates). The original 1.0.0 database is not an eligible in-place application update source for 1.1.x.

The Edge checks complete batch responses before it records receipt or application. Missing, duplicated or mismatched reply entries cannot advance the outbox checkpoint. A backfill preview limits acknowledgements to the active epoch and half-open event-time interval. The local retained range can extend beyond that window. Overlapping gap groups give an estimate only.

OTA-enabled online releases use a channel-specific embedded public root, signed metadata and package provenance, and a per-installation host Agent. The private staging channel uses local metadata and a private GHCR package. The public demo channel uses GitHub Pages metadata and a public GHCR package. Each administrator independently approves a same-schema app-only replacement. See the [installer release](../harness/runbooks/installer-release.md) and [OTA release](../harness/runbooks/ota-release.md) runbooks for the current distribution and recovery procedures. Qualification requires evidence for the exact ZIP and source revision.

A precommit rollback requires proof that a placed candidate remained fenced. A missing, open or mismatched write gate requires manual recovery. Opening Manager resumes registered Agents per installation even if another Agent cannot restart.

## Historical Beta 1.0.0 engineering baseline (branch `release/1.0.0-ota-security`)

The following notes record that branch at the time of review. For later work on the five-component cold drill and its remaining limitations, see [isolated recovery and reconciliation](#3-isolated-recovery-and-reconciliation). For the current update path use the [OTA runbook](../harness/runbooks/ota-release.md).

This section records the earlier implementation slices and qualification status at that engineering baseline. The current contract and runbooks above supersede its historical implementation and release-status statements.

- Security/DB: shared `*_FILE` secret loader with conflict fail-closed, managed PostgreSQL owner/migrator/runtime separation and transient one-shot provisioning/migration/verify, managed startup verify-only with no runtime DDL, granular grants/audit-noise prune, Explorer fail-closed in managed profile. Private ops compatibility for the existing VPS `0526ab0`/head `0026_archive_retention` requires explicit `FACTORIX_SECURITY_PROFILE=legacy`, `FACTORIX_SCHEMA_MODE=verify` and `FACTORIX_LEGACY_SCHEMA_HEAD=0026_archive_retention`; managed always requires current head `0030_outbox_dispatch`.
- New-install TDengine credential rule: fresh bootstrap credentials are CSPRNG base64url strings selected to contain at least one uppercase letter, one lowercase letter and one digit (43 characters, single-line, URL-safe), matching TDengine 3.4 strong-password classes as observed by the rejected-credential diagnostic. This changes generation for new installations only; existing credentials are not rotated automatically. Regression coverage is Rust unit plus CLI offline.
- RBAC/audit: fixed roles `Administrator`, `Engineer`, `Operator`, `Viewer`, `Auditor`, explicit default-deny route permission map, user lifecycle/last-admin guard/session revocation, legacy read-only compatibility only when the explicit 0026 flags are active, audit redaction and WS stream role/revocation checks. Full per-object authorization beyond central tenant checks and UI admin management remain follow-up work.
- Recovery: `tools/recovery` implements format v2 AES-256-GCM streaming archives with per-archive HKDF salt, explicit partial/drill-subset manifests, maintenance barrier leases/fencing, and a guarded PostgreSQL+spool/config restore tested only on disposable synthetic PG17; TDengine/RabbitMQ complete adapters/backlog restore, outbox continuity and full host lifecycle integration remain open. An earlier one-off isolated diagnostic on pinned TDengine 3.4.3.9 used read-only restore staging, so the vendor tool completed without checkpoint; durable resume is unproven. The opt-in host drill `tests/recovery/test_tdengine_encrypted_restore_drill.py` now captures a real native `taosdump` of one synthetic database (5 typed rows including NULL and duplicate timestamps across two child tables with tags/schema), creates an authenticated partial archive through the CLI, verifies exact manifest size/hash, extracts only the verified bytes to owner-private staging, and restores ONLY those extracted bytes into a separate fresh pinned container with distinct data/log named volumes and private writable staging (vendor did not report checkpoint disabled). Both engines reported `3.4.3.9.community`; restored typed state matched source, source stayed unchanged, wrong password/key and complete verify were rejected, and the shared fresh-target guard rejects source reuse and the now-nonempty target. `TdengineLogicalDumpAdapter` remains an explicitly partial staging-only archive interface (`engine_restored:false`); it does not implement coordinated cutoff, multi-database recovery, interrupted restore/checkpoint resume, or enable full production restore.
- The original Demo 1.0.0 installer is the historical no-Agent build. New online installers pin a channel-specific public root. Identify a release by source SHA and ZIP digest. See the [installer runbook](../harness/runbooks/installer-release.md).
- [Application update contract](../harness/runbooks/ota-release.md) covers signed targets, late baseline enrollment, administrator confirmation per installation, image staging by digest, same-schema replacement, writer isolation and journal recovery. Only private staging and the public demo channel are supported. Commercial entitlement and production key governance remain separate work.
- UI: Connections/wizard/signal filters show twelve protocols as flat equal choices; Setup/Manager uses official FactoriX logo and aligned visual polish. Real cold-cache browser/Windows/Linux installer and OTA end-to-end apply qualification are still pending; `.demo.11` has only the warm-cache Linux acceptance slice recorded above.
- No live `8080` deployment or schema migration has been performed from this branch; existing dev data remains unchanged.

- Online-dependency installer profile (schema v2): `tools.release build --package online` (default) packs only the FactoriX application image; `release/manifest.json` schema 2 retains all four runtime identities with pinned config `image_id` and linux/amd64 `manifest_digest`. After the operator confirms the installation plan, Setup requests the exact official PostgreSQL 17.11, RabbitMQ 4.4.0 and TDengine 3.4.3.9 linux/amd64 manifest digests from their Docker Hub repositories, verifies platform/identity, refuses conflicting existing alias tags, then tags and loads the verified app archive. Compose stays `pull_policy: never`; preflight does not pull or tag. No dependency image is bundled or redistributed; first install needs network access and use must be permitted under applicable vendor terms. TDengine remains under its start-up script notice (`LicenseRef-TAOSData-Commercial` alongside AGPLv3 core components); direct official acquisition is not a license clearance. A failed download stops before provisioning and can be retried with the same ZIP; failures after provisioning may already own containers or volumes and resume/reconcile by instance state, not by treating them as absent. Exact Alpine pins and automatic TDengine acquisition here were verified by unit/contract tests; real cold-cache Linux/Windows installation and qualified online packaging remain to be observed. Preflight active probe for online packages uses only a verified already-local PostgreSQL reference; it returns `SKIPPED` without creating resources if absent. Offline schema v1 reading remains compatible for historical packages, but no uncleared offline build or distribution is authorized. Legacy `source`/index `image_id`/alias lock fields remain for historical packaging; exact `config_digest` and `manifest_digest` pins are added. Owner authorized public GitHub source and, after all qualification gates, public installer downloads; not yet released, `stable` untouched, and owner remains sole real OTA signer.
- OTA check version policy: `factorixctl update check` parses signed versions with strict SemVer (same bounded character policy for package paths). `--installed-version` is only a local comparison hint: `update_available` is true only when the signed target is strictly newer; `version_relation` is `newer`/`same`/`older`/`unknown`; `--current-channel` is diagnostic and does not grant update authority. `apply_authorized` is always `false` in this read-only check/stage slice, including explicit isolated `--artifact-out` staging or metadata checks without a local version hint. Python TUF publisher validation enforces the matching strict subset. Actual trusted installed identity, agent/config compatibility enforcement, upgrade graph and apply/rollback remain G4/G5 prerequisites; `stable` publication stays denied. `update check` never mutates the installation, but it writes owner-only TUF cache/rollback metadata and a persistent `.update.lock` under `--state-dir` plus an optional staged artifact under `--artifact-out`. Concurrent checks against the same state directory fail closed while a check is active; use a separate state directory per authorized trust context and do not share one with older clients that do not use the lock. The lock serializes concurrent clients without claiming crash-atomic multi-file state commits. Managed publishing now also emits an optional-for-legacy signed TUF target `releases/<version>/<linux-amd64>/package-provenance.json` (schema v1, exact six fields) binding the verified whole-ZIP digest, canonical release metadata digest, raw `release/manifest.json` SHA-256, raw `release/SHA256SUMS.txt` package fingerprint and `deployment/compose.yaml` SHA-256 derived from the single verified ZIP descriptor. Existing pointer/release schema v1 is unchanged and readers tolerate legacy absence; this publisher proof is not installed-source authenticity or update eligibility until a client verifies the signed receipt, explicit baseline enrollment and compatibility/apply policy exist. No legacy adoption is implied. `factorixctl update check` independently verifies a present signed package-provenance target against the pointer's release metadata digest and artifact digest; legacy absence remains supported, while an advertised but missing, corrupt or mismatched receipt fails closed before state commit or artifact staging. This reader does not recompute ZIP contents unless explicit staging is requested and does not establish installed provenance, compatibility or apply authority.
- Signed remote OCI release metadata contract (G4 schema slice): release metadata schema 2 adds a strict non-null `remote_oci` object (`repository`, `platform`, `manifest_digest`, `config_identity`, `manifest_length`). Allowed repositories are fixed per channel (`ghcr.io/dangtai111325/factorix-appliance-staging` for `staging`, `ghcr.io/dangtai111325/factorix-appliance` for `internal`), platform is `linux/amd64`, `manifest_length` is bounded 1..4 MiB, remote `config_identity` must equal the signed local OCI config, and schema 2 requires an `-online.zip` artifact. Schema 1 remains strict and unchanged; legacy `oci.reference` stays the local ZIP alias and is not a GHCR download coordinate. Signed channel verification binds the exact release metadata bytes through TUF and the pointer digest; `factorixctl update check` and Python `channel inspect/verify` expose `remote_oci` as diagnostic data only, with `apply_authorized: false`; check does not pull by default. Explicit `factorixctl update check --stage-image` may populate Docker cache as described below. GHCR upload/pull proofs, Pages deployment/publication workflow, real registry transfer and trusted apply remain unimplemented (the local opt-in registry proof below validates remote metadata before signing); `stable` stays denied.
- Owner-local signing-key creation: `python -B -m tools.release channel keygen --role {root,targets,snapshot,timestamp} --key-dir <existing-owner-only-dir> --apply` creates one new no-clobber Ed25519 TUF private key per invocation and returns only public key id and metadata, never key bytes; stores no service or production key and does not claim disk encryption. POSIX requires an existing directory owned by the effective user with mode 0700 and creates a 0600 file, rejecting symlinks, traversal and output locations inside or enclosing the Git worktree; failures clean up only the newly created identity. Native Windows requires an existing absolute conventional fixed-NTFS directory with a protected DACL granting only the current account SID. It locks dereference-free ancestors without delete sharing, verifies handle paths and the parent ACL, then creates an exclusive `CREATE_NEW` file with an explicit protected owner-only DACL before writing bounded bytes and flushing; failures remove only that exclusive handle via disposition. It refuses broad/inherited ACLs, links/reparse aliases, reserved or ambiguous path components and existing files, and never creates directories or changes ACLs. `load_signer` on Windows reads an already-created key only after checking the same protected owner-only policy for parent and file (regular single-link file, bounded size). Native Windows initial repository creation: `channel init --apply` on Windows accepts an existing conventional absolute fixed-NTFS directory with a protected owner-only DACL outside the Git worktree, refuses `stable`, custom `StaticRepositoryStore` subclasses, existing destinations (even files/links) and invalid initial file sets. It creates random private staging and metadata directories with explicit protected owner-only security descriptors before writing the five signed v1 metadata files, verifies directory/file identities before cleanup or publication, and atomically renames only the complete staging directory to `<repository>/<channel>` with `MOVEFILE_WRITE_THROUGH` and no replace flag. Synthetic faults clean only verified newly-created paths and report when cleanup cannot be verified; dry-run writes nothing. This supports initial local metadata/root creation only: native Windows publish/promote/withdraw/rotate/export/verification-store operations, power-loss durability, rotation/backup automation and BitLocker verification remain unimplemented; this slice does not qualify production signing on Windows or run real key publication. See [runbook OTA, bộ cài online và khóa ký](../harness/runbooks/ota-release.md).
- Explicit cache-only signed app-image staging: `factorixctl update check --stage-image` requires `--installed-version`, refuses `--artifact-out`, and requires `--current-channel` to match `--channel` when supplied. It first verifies TUF metadata/rollback state and requires a strictly newer signed release with schema 2 `remote_oci` and verified signed package provenance. Only then does it open the local Docker daemon to check/pull the exact signed `repository@manifest_digest` (`docker image pull --platform linux/amd64`) only on cache miss; it never reads the ZIP, changes containers/volumes/services or grants apply authority. Cached or pulled inspection requires linux/amd64, exact canonical RepoDigest, full engine ID equal to the signed remote manifest or config identity, and matching product/version/revision labels; daemon identity is rechecked around mutations. Results add `remote_image_staged: true` and `staged_image: {reference, engine_id, pulled}` only on success; `engine_id` is informational and `apply_authorized` stays false. Pull failure/timeouts are not followed by automatic deletion, so partial Docker cache data may remain and a retry re-inspects first. Docker registry configuration is whatever the local daemon already supports; no credentials are read or logged, no arbitrary reference/registry option exists, and this is not installed provenance, compatibility or apply authorization. Real GHCR transfers, signed-v2-to-real-Docker proof, Pages workflow and trusted apply remain unverified.
- Local opt-in registry OCI proof: `tools.release publish --oci-manifest-digest sha256:<manifest>` accepts only a qualified `linux/amd64` online-dependency ZIP and reads the exact fixed repository manifest plus its referenced config blob through an approved external `regctl` client using ordinary registry credentials (no shell, TLS/mirror override, credential write or custom redirect code). Raw bytes must hash to the requested manifests/config digest within 4 MiB caps; manifests must be single linux/amd64 OCI/Docker image manifests (not indexes/artifacts), with bounded standard runtime layer descriptors and no URLs/inline data; config platform, rootfs `diff_ids` count and labels `com.factorix.product`, `org.opencontainers.image.version`, `org.opencontainers.image.revision` must match. Verified `remote_oci` is embedded only in schema 2 signed release metadata; pointer v1, TUF hash binding, package provenance and the private local artifact target semantics remain unchanged. Without `--oci-manifest-digest`, legacy schema 1 publish is unchanged and does not call a registry. Promoting a remote-verified source is refused (publish independently on target channel with proof); an active schema 2 channel refuses schema 1 regression. This is only a local, pre-verified-client contract with synthetic tests; no actual GHCR push/pull proof, Pages deployment, trusted apply or real signing has run, and `stable` remains denied.
- Local metadata-only Pages export: `tools.release channel export-pages --repository <signed-store> --root <pinned-public-root> --channel {staging,internal} --output <new-private-dir>` verifies the current signed channel with the pinned root and writes exact unmodified metadata and allowlisted small targets into `<output>/ota/<channel>/{metadata,targets}/`. Active export requires schema 2 `remote_oci` plus signed package provenance; withdrawn channels export only the withdrawn pointer; archived roots `1..N.root.json` (up to 32) are verified for consecutive rotation signatures. It refuses legacy active releases, stable channel, existing outputs, source/output overlap, extra signed target paths, stale root/timestamp races, tampering or output re-verification failure (removing only the newly created output). Installer ZIPs, adjacent sidecars, private keys and unrelated source files are never copied or opened; export result reports no artifact copy and grants no publication/apply authority. Existing TUF inspect works on `<output>/ota`; manual verification with artifact download intentionally fails. This command performs no Pages upload, keeps no all-history CDN retention, and remote deployment/atomic switch workflow remains unimplemented.
- Installed structure observation (read-only prerequisite): `factorixctl update inspect-installed --instance <UUID>` compares the recorded four-service installation with read-only `docker ps`/`docker inspect` observations and local manifest/compose/env hash and secret-file contract checks. Its output is a local structural observation only: `publisher_authenticity_verified`, `schema_runtime_verified` and `apply_authorized` are always `false`. It does not check console/database readiness or observed schema head, prove source/publisher trust, evaluate upgrade eligibility or compatibility, adopt legacy installations, or mutate/apply an update; it opens an existing registry without initializing one, and ordinary standalone demo installations do not enable online OTA.
- Bounded installed-source comparison (read-only diagnostic): `factorixctl update verify-installed-source --instance <UUID> --channel {staging,internal} --repository <local-metadata-dir>` defaults to the compile-time public root embedded in the build; an explicit `--root <trusted-public-root>` remains a diagnostic caller override only, with no bidirectional fallback. A sentinel build fails clearly before the registry or Docker is opened. The command verifies TUF with the selected root before opening the existing registry or Docker, then reuses the observed four-service baseline and compares installed schema 2 metadata: version, source commit, manifest/Compose hashes and package fingerprint against verified signed package provenance, plus application alias/config/local manifest digest against signed local OCI metadata. Match adds `signed_source_match.status="match"` and `root_source` (`embedded_build` or `caller_file`) only, with `original_zip_reverified:false`, `installed_state_freshness_verified:false`, `publisher_authenticity_verified:false`, `schema_runtime_verified:false` and `apply_authorized:false`: no ZIP bytes are reread, no local enrollment or long-lived rollback state is created, no database/console readiness is proven, and neither pin is proof of the current public channel after prior updates. Remote URL repositories are rejected for this diagnostic.
- Compile-time public OTA root pin: `apps/bootstrap/src/ota-trust-root.json` was then the disabled sentinel `null`; `include_bytes!` embeds the exact tracked file into Linux/Windows launcher builds via the unchanged `Dockerfile.builder`. The owner must select only public root metadata on their own machine and commit its exact SHA-256 before building the final release; real root selection, key custody proof, exact final ZIP and production signing remain pending. `factorixctl update trust-anchor` reports `configured`, `root_sha256` (or null), `source:"embedded_build"` and `apply_authorized:false` without Docker, network or state, checking strict public-only root shape (no private/extra fields, four roles, Ed25519 key/signature hex bounds) but not asserting authenticity, expiry, freshness or update permission. Embedded-build signed-source verification and caller-file `--root` diagnostics both remain non-enrolling and `apply_authorized:false`; no fallback to arbitrary user roots exists. This local compile-time pin is a prerequisite for trusted enrollment, not enrollment or apply itself.
- Embedded-root-only local installer-ZIP byte check (read-only diagnostic): `factorixctl [--json] update verify-installation-media --channel {staging,internal} --repository <local-metadata-dir> --zip <local-zip>` resolves only the compile-time embedded public root (no `--root` or `--state-dir`; a sentinel build fails before opening the ZIP), verifies local active signed schema 2 metadata with signed package provenance, then checks the signed artifact name, bounded 32 GiB length and streaming SHA-256 of the local ZIP through one regular-file handle while rejecting symlink/reparse ancestors and rechecking its path after reading. Renaming identical bytes still verifies. Success reports `zip_bytes_verified:true`, `root_source:"embedded_build"` and the signed identity, with `enrollment_created:false` and `apply_authorized:false`. It uses no network, Docker, extraction, installed-tree verification or persistent state, and grants no path immutability after exit, extraction safety, runtime readiness or update authority; the temporary TUF cache is not durable. Synthetic embedded-root Linux CLI checks exercise matching original/renamed ZIP bytes and rejection of edited, truncated and independently signed inputs; Windows launcher qualification remains pending.
