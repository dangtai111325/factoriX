# Signal catalog, bindings, formulas and bulk operations

The catalog of what is collected: connections, signals, formulas and mappings, plus the bulk operations that maintain them at scale.

## What it owns

- Connection and signal CRUD, including address and resource reassignment.
- Formula and mapping definitions applied during ingestion.
- Bulk property edits and the usage report that shows what depends on a signal.

## Entry points

- [apps/center/src/factorix/application/collector/signals.py](../../../apps/center/src/factorix/application/collector/signals.py)
- [apps/center/src/factorix/application/collector/signal_bulk.py](../../../apps/center/src/factorix/application/collector/signal_bulk.py)
- [apps/center/src/factorix/application/collector/formulas.py](../../../apps/center/src/factorix/application/collector/formulas.py)
- [apps/center/src/factorix/transport/http/routers/signals.py](../../../apps/center/src/factorix/transport/http/routers/signals.py)
- [apps/center/src/factorix/domain/source_address.py](../../../apps/center/src/factorix/domain/source_address.py)

## Where the data lives

- All of it is tenant-scoped PostgreSQL metadata, replicated to Edges as catalog changes.
- Signal identity is a UUID; names and topic projections are attributes.

## How to verify

- [apps/center/tests/unit/test_signal_bulk_properties_and_usage.py](../../../apps/center/tests/unit/test_signal_bulk_properties_and_usage.py)
- [apps/center/tests/unit/test_signal_binding_pause.py](../../../apps/center/tests/unit/test_signal_binding_pause.py)
- [apps/center/tests/unit/test_patch_signal_readdress_audit.py](../../../apps/center/tests/unit/test_patch_signal_readdress_audit.py)
- [apps/center/tests/unit/test_collector_address_commissioning_and_resource_moves.py](../../../apps/center/tests/unit/test_collector_address_commissioning_and_resource_moves.py)
- [apps/center/tests/unit/test_collector_pause_lock_order_and_archive_impact.py](../../../apps/center/tests/unit/test_collector_pause_lock_order_and_archive_impact.py)

## Related flows

None of the twelve catalogued flows runs through this domain directly.

## Gotchas

- Changing a signal address is not a rename: it changes what the Edge polls, so commissioning must follow.
- A compatibility shim still re-exports the older module path. New code should import the application modules directly.
- Pausing a signal stops recording but keeps its history readable.

## Comparing live cards

The Live comparison keeps up to four selected signal IDs across pages. Remove revoked sources when the current catalog changes. Use Historian operational queries with explicit time bounds and automatic resolution. The chart shares the Historian gap and quality model. Preserve the distinction between Latest only, unavailable history, empty data and an actual request failure. The user can remove a selected signal without navigating back to its page.

## Signal label regression check

At 320px and desktop width, filter the table by an unbroken key longer than 45 characters. Open the row on Edge and its mirror on Center. Verify that the table offers the full display name on hover, the inspector wraps it, and the last detail is reachable without covering the actions. Center must still show the origin and read-only state. On Edge, open Edit signal. Check the entire key fits inside the dialog, type a Unicode draft, cancel, and reopen to verify the original name and immutable key. Do not save the test value.
