# TDengine Actual vs Desired Topology Reconciliation

> **Status:** Authoritative for Release 1.0 (`Dashboard` branch, schema migrations `0009`–`0015`). Replaces obsolete drafts that referenced non-existent `storage_object_specs`, `storage_object_revisions`, or `storage_topology_snapshots` tables.

---

## 1. Authoritative Control-Plane Tables (PostgreSQL)

Physical storage metadata and recording configuration live in the following PostgreSQL tables (`apps/center/migrations/versions/0009_storage_drafts_lifecycle.py` & `0010_storage_model_recording.py`):

| Table | Role |
|---|---|
| `storage_objects` | Managed catalog of TDengine objects (`object_type`: `database`, `stable`, `subtable`), storing `physical_db`, `physical_name`, `parent_id`, `parent_name`, `display_name`, `description`, `status` (`ACTIVE \| PAUSED \| RETIRED \| PURGED \| ERROR`), `schema_json`, `tags_json`, `recording_json`, `binding_revision`, and optimistic-locking `revision`. |
| `storage_object_drafts` | Uncommitted wizard drafts for creating/editing databases, supertables, and subtables before execution. |
| `storage_bindings` | Links canonical sources (`source_kind`: `signal \| model_field`) to target subtable columns with `row_assembly_policy` (`INDEPENDENT_EVENTS`, `LATEST_AS_OF_TRIGGER`, `TIME_BUCKET`, `EXACT_TIMESTAMP`, `ATOMIC_EVENT`), `source_data_type`, and `status` (`ACTIVE \| PAUSED \| RETIRED`). |
| `storage_operations` | Audit & state journal for physical DDL operations, bulk jobs, and Telemetry Reset lifecycle transitions (`RUNNING`, `COMPLETED`, `FAILED_FENCED`, etc.). |
| `storage_record_outbox` | Durable delivery/retry outbox for model-field writes into managed subtables (`CONFIRMED`, `PENDING`, `FAILED`). |
| `storage_field_state` | Last recorded per-binding state for `ON_CHANGE` / `INDEPENDENT_EVENTS` suppression (cleared on Telemetry Reset). |
| `storage_physical_registry` | Legacy compatibility fallback mapping logical items to physical TDengine tables (`tier = 'MANAGED'`). |

---

## 2. Physical TDengine Layout & Friendly Naming Layer (`1.2.1`)

Every tenant owns one physical database `fx_t_<tenant_hex>` (default `KEEP 30d`, `PRECISION us`) containing:
- **6 System Supertables (`SYSTEM_STABLES`):** `op_float64`, `op_int64`, `op_bool`, `op_string`, `op_json`, `model_snapshots` plus their system child tables (`op_*`, `ms_*`).
- **User-Managed Supertables & Subtables:** e.g. 7 MES supertables (`st_energy_value`, `st_machine_condition_value`, `st_machine_other_value`, `st_machine_process_change`, `st_machine_state_change`, `st_production_order_change`, `st_production_order_progress`) and 324 managed subtables.

### Physical Integrity vs Human-Readable `display_name`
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

## 3. Live Reconciliation & Drift Classification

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

## 4. Concurrency, Deletion & Recording Guarantees

1. **Optimistic Locking (`STO-18`):** `PATCH /api/v1/storage/td/objects/{object_id}` performs an atomic SQL `UPDATE storage_objects ... WHERE id = :id AND tenant_id = :tenant_id AND (:expected_rev IS NULL OR revision = :expected_rev)`, returning HTTP `409 VERSION_CONFLICT` when concurrent edits race.
2. **Forced Supertable Deletion:** Deleting a managed supertable with `force=true` retires both direct bindings and all child subtable rows in `storage_bindings` (`status = 'RETIRED'`), preventing orphan `ACTIVE` bindings.
3. **Engine Capabilities (`STR-CAP-01`):** `GET /api/v1/storage/engines` reports `tdengine.features.composite_key: true`, matching `TDengineCapabilities.COMPOSITE_KEY`.
