# FactoriX Edge Legacy Inventory & Retirement Record (P0.01)

- **Baseline Commit:** `e0eb2cc7a345b83bdf8455997f0ecef7fcdc10ed` (`main`)
- **Implementation Branch:** `edge`
- **Baseline Unit/Contract Suite:** `1506 passed`

## PostgreSQL Foreign Keys & Constraints Inspected at Baseline
- `connections.edge_id -> edge_nodes.id` (`connections_edge_id_fkey`, column nullable since migration `0008`)
- `configuration_releases.edge_id -> edge_nodes.id`
- `configuration_drafts.tenant_id/author_id`
- `deployment_events.edge_id -> edge_nodes.id`
- `edge_enrollment_tokens.edge_id -> edge_nodes.id`

## Source Classification & Action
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
