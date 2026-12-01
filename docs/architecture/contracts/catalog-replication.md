# Catalog Replication & Factory Mount Contract (Phase 3)

## Schema (`0018_replica_catalog`)
- `replica_identity_map`: immutable mapping `(tenant_id, origin_installation_id, origin_tenant_id, kind, origin_id) -> center_id`. Survives renames, moves, detach/re-attach, and re-pairing.
- `replica_catalog_staging` & `replica_catalog_state`: bounded chunk staging with SHA-256 verification and atomic single-transaction activation (`SET LOCAL synchronous_commit = on`).
- Normalized read-only projection tables: `replica_types`, `replica_resources`, `replica_relations`, `replica_connections`, `replica_signals`, `replica_models`, `replica_dashboards`, `replica_storage_inventory`.

## Privacy & Allowlists
- Export (`catalog_export.py`) selects explicit safe columns only — zero `config_json` secrets, `secret_ref`s, private model constants, or unpublished dashboard drafts.
- Edge `export_scope_json` (`denied_resource_ids`, `denied_signal_ids`, `denied_field_paths`, or `SELECTED` mode) is enforced **before** network serialization; cross-scope relations are omitted with a count rather than leaked.
- All Center mutations targeting a mapped mirrored UUID (`patch/archive/restore/move/relation`) fail closed with `403 MIRROR_READ_ONLY`.
