# Publisher confirms, spool durability and replay control

Getting observations from the Edge into the broker without losing them: the publisher, its backpressure, and the bounded local spool used during broker outages.

## What it owns

- The publisher fast path and its partial-publish handling.
- The SQLite spool, its size bound, pruning and schema upgrade path.
- The gap and storage-error signals an operator sees when delivery degrades.

## Entry points

- [apps/acquisition/src/factorix_acquisition/publisher.py](../../../apps/acquisition/src/factorix_acquisition/publisher.py)
- [apps/acquisition/src/factorix_acquisition/spool.py](../../../apps/acquisition/src/factorix_acquisition/spool.py)
- [apps/acquisition/src/factorix_acquisition/replay.py](../../../apps/acquisition/src/factorix_acquisition/replay.py)
- [apps/acquisition/src/factorix_acquisition/mapping.py](../../../apps/acquisition/src/factorix_acquisition/mapping.py)

## Where the data lives

- The spool is a local SQLite database on the Edge appliance.
- Live observations take priority over spool replay in every drain.

## How to verify

- [apps/acquisition/tests/unit/test_acq_publisher.py](../../../apps/acquisition/tests/unit/test_acq_publisher.py)
- [apps/acquisition/tests/unit/test_acq_spool_epoch.py](../../../apps/acquisition/tests/unit/test_acq_spool_epoch.py)
- [apps/acquisition/tests/unit/test_acq_spool_prune.py](../../../apps/acquisition/tests/unit/test_acq_spool_prune.py)
- [apps/acquisition/tests/unit/test_acq_spool_publisher.py](../../../apps/acquisition/tests/unit/test_acq_spool_publisher.py)
- [apps/acquisition/tests/unit/test_acq_spool_schema_upgrade.py](../../../apps/acquisition/tests/unit/test_acq_spool_schema_upgrade.py)
- [apps/acquisition/tests/unit/test_acq_replay.py](../../../apps/acquisition/tests/unit/test_acq_replay.py)
- [apps/acquisition/tests/unit/test_acq_mapping.py](../../../apps/acquisition/tests/unit/test_acq_mapping.py)
- [apps/acquisition/tests/integration/test_acq_broker_delivery.py](../../../apps/acquisition/tests/integration/test_acq_broker_delivery.py)

## Related flows

- `broker-ack` — Broker delivery is acknowledged only after the durable commit
- `telemetry-reset` — Clear telemetry: fence, purge, verify, resume

## Invariants that hold here

- `spool-only-on-broker-outage` — Local spool covers broker outages, never normal latency

## Gotchas

- The spool is for broker unavailability only. Entering it on a slow confirm turns a latency blip into disk growth.
- Spool overflow is reported as a gap; it must never be a silent drop.

For admission, replay and graceful stop use [runtime boundaries](../../../docs/industrial-runtime.md). Check batch deadlines, recovery after a broker rejection and storage accounting with retained WAL. A brief successful broker connection does not prove backlog progress.
