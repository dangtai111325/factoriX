# Center ingestion pipeline: decode, epoch fence, dedup, TDengine write, ACK

The Center's write path: consume broker messages, decode and validate them, apply policy and formulas, write history, update latest state, publish to the live feed, and only then acknowledge.

## What it owns

- The ingestion worker, its two lanes and their batching.
- Decode, validation, epoch fencing, dedup and the persistence ordering.
- The broker consumer and its outcome mapping.

## Entry points

- [apps/center/src/factorix/application/ingestion/worker.py](../../../apps/center/src/factorix/application/ingestion/worker.py)
- [apps/center/src/factorix/application/ingestion/persist.py](../../../apps/center/src/factorix/application/ingestion/persist.py)
- [apps/center/src/factorix/ingestion/__main__.py](../../../apps/center/src/factorix/ingestion/__main__.py)
- [apps/center/src/factorix/platform/broker.py](../../../apps/center/src/factorix/platform/broker.py)

## Where the data lives

- History goes to TDengine; latest metadata and runtime caches go to PostgreSQL.
- The live feed is notified after the commit, so a console never shows a value that is not stored.

## How to verify

- [apps/center/tests/unit/test_ingestion_worker.py](../../../apps/center/tests/unit/test_ingestion_worker.py)
- [apps/center/tests/unit/test_ingest_batch.py](../../../apps/center/tests/unit/test_ingest_batch.py)
- [apps/center/tests/integration/ingestion/test_ingestion_e2e.py](../../../apps/center/tests/integration/ingestion/test_ingestion_e2e.py)
- [apps/center/tests/integration/ingestion/test_live_state_5_protocols_e2e.py](../../../apps/center/tests/integration/ingestion/test_live_state_5_protocols_e2e.py)
- [apps/center/tests/contracts/test_obs_batch_golden.py](../../../apps/center/tests/contracts/test_obs_batch_golden.py)

## Related flows

- `start-collecting` — Start collecting: an operator config change becomes running acquisition jobs
- `broker-ack` — Broker delivery is acknowledged only after the durable commit
- `on-change-recording` — ON_CHANGE recording: what actually becomes a stored row
- `telemetry-reset` — Clear telemetry: fence, purge, verify, resume

## Invariants that hold here

- `ack-after-durable-commit` — Broker ACK only after the write is durable
- `epoch-fence` — Old-epoch telemetry is unreadable after a reset
- `event-uid-dedup` — Duplicate deliveries collapse on the event UID

## Gotchas

- Order matters: epoch fence, history write, policy and formula work, latest commit, publish, then ACK.
- A poison item is dead-lettered, not retried forever, and per-item rejects are acknowledged once quarantine evidence is durable.
- Dedup is keyed on dataset, series and event UID, which is what makes redelivery safe.
