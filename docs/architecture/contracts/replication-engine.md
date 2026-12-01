# Durable Replication Engine Contract (Phase 4)

## Schema (`0019_replication_engine`)
- `sync_policies` & `sync_policy_status`: desired vs applied policy revision tracking (`LOCAL_ONLY`, `LATEST`, `FULL_HISTORY`), deterministic precedence (`local_deny > field > signal/model > closest resource ancestor > Edge default`).
- `replication_outbox`: distinct `PREPARED` -> `READY` -> `IN_FLIGHT` -> `RECEIPTED` -> `ACKED` (or `REPAIR`/`GAP`/`QUARANTINED`/`FENCED`). Sequence allocated monotonically via `replication_checkpoints.next_send_seq` under `SET LOCAL synchronous_commit = on`.
- `replication_inbox`: durable Center receiver queue enforcing semantic identity `(tenant_id, origin_installation_id, stream_kind, event_key)` and rejecting hash mismatches with `IDENTITY_CONFLICT`.
- `replica_latest`, `replica_history_records`, `replica_source_capabilities`: monotonic latest state (guarded by `(origin_epoch, event_time)`), durable replica historical store + optional `fx_rep_{tenant}` TDengine writes, and per-source coverage capabilities.
- `replication_backfill_jobs` & `replication_gap_ranges`: idempotent keyset-paged backfill (`(event_time, event_uid)`) and capacity/epoch gap ledgers.

## Guarantees
- **No WAN awaits inside ingestion/model capture:** `persist.py` & `models_engine.py` append locally inside the PG boundary; `run_edge_sender_cycle` sends bounded `<=500` record / `<=1 MiB` batches with pre-committed leases.
- **Receipt vs Applied ACK:** `POST /api/v1/replication/ingest/batch` marks `RECEIPTED` only; `ACKED` occurs only after Center materializer marks `APPLIED`.
- **Fair Scheduling:** Sender reserves dedicated slices for both live (`latest_*`) and historical (`*_operational`, `*_recorded`, `*_snapshot`) streams so continuous live traffic never starves backfill.
- **Epoch Isolation:** Edge reset transitions advance `replica_origin_epochs` only for that `(origin_installation_id, origin_tenant_id)` and never affect other Edge installations.
