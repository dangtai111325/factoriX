# Edge to Center catalog replication, durable inbox/outbox and backfill

How an Edge sends recorded history to its Center and how the Center accepts it: pairing, heartbeat, catalog sync, batch ingest, acknowledgements, epoch changes and backfill.

## What it owns

- The sender cycle and its lease and backoff behaviour.
- Batch packing, contiguous range advancement and checkpoint reconciliation.
- The replication HTTP surface on both sides.

## Entry points

- [apps/center/src/factorix/application/replication/delivery.py](../../../apps/center/src/factorix/application/replication/delivery.py)
- [apps/center/src/factorix/application/replication/capture.py](../../../apps/center/src/factorix/application/replication/capture.py)
- [apps/center/src/factorix/application/replication/catalog_export.py](../../../apps/center/src/factorix/application/replication/catalog_export.py)
- [apps/center/src/factorix/application/replication/catalog_import.py](../../../apps/center/src/factorix/application/replication/catalog_import.py)
- [apps/center/src/factorix/application/replication/mounts.py](../../../apps/center/src/factorix/application/replication/mounts.py)
- [apps/center/src/factorix/application/replication/policy.py](../../../apps/center/src/factorix/application/replication/policy.py)
- [apps/center/src/factorix/transport/http/routers/replication.py](../../../apps/center/src/factorix/transport/http/routers/replication.py)

## Where the data lives

- Pending ranges, checkpoints and backfill jobs are persisted so a restart resumes rather than restarts.
- Applied checkpoints are reported back to the Center and reconciled on a timer.

## How to verify

- [apps/center/tests/unit/replication/test_sync_engine_and_ack.py](../../../apps/center/tests/unit/replication/test_sync_engine_and_ack.py)
- [apps/center/tests/unit/replication/test_catalog_and_mounts.py](../../../apps/center/tests/unit/replication/test_catalog_and_mounts.py)
- [apps/center/tests/unit/replication/test_catalog_import_batches.py](../../../apps/center/tests/unit/replication/test_catalog_import_batches.py)
- [apps/center/tests/unit/replication/test_backfill_recorded_fidelity.py](../../../apps/center/tests/unit/replication/test_backfill_recorded_fidelity.py)
- [apps/center/tests/unit/replication/test_backfill_selectors.py](../../../apps/center/tests/unit/replication/test_backfill_selectors.py)
- [apps/center/tests/unit/replication/test_edge_review_regressions.py](../../../apps/center/tests/unit/replication/test_edge_review_regressions.py)
- [apps/center/tests/unit/replication/test_center_adapters.py](../../../apps/center/tests/unit/replication/test_center_adapters.py)
- [apps/center/tests/integration/test_edge_review_integration.py](../../../apps/center/tests/integration/test_edge_review_integration.py)

## Related flows

- `edge-reconnect` — Edge reconnects to Center: leases, backoff, and dual acknowledgement

## Invariants that hold here

- `replication-contiguous-ack` — Edge acknowledges only contiguous applied history

## Gotchas

- Acknowledgement covers only a contiguous applied prefix; a hole keeps the range open.
- Epoch transitions must be flushed in order, otherwise the Center rejects the batch as stale.
- Backoff is capped, so an unreachable Center does not turn into a hot retry loop.
