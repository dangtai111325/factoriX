# Historian multi-series reads, events, saved views and CSV exports

Reading stored history: latest values, range queries, events, saved views and CSV exports. This is the query side of the platform and the layer that decides whether a range is aggregated in the database or streamed raw.

## What it owns

- The historian service: latest, query, sources, events, views and export jobs.
- The repository that executes the actual TDengine reads and the as-of lookup.
- The HTTP surface under the storage router that exposes all of it.

## Entry points

- [apps/center/src/factorix/modules/historian_service.py](../../../apps/center/src/factorix/modules/historian_service.py)
- [apps/center/src/factorix/modules/historian_sources.py](../../../apps/center/src/factorix/modules/historian_sources.py)
- [apps/center/src/factorix/modules/history_repository.py](../../../apps/center/src/factorix/modules/history_repository.py)
- [apps/center/src/factorix/application/history/query_service.py](../../../apps/center/src/factorix/application/history/query_service.py)
- [apps/center/src/factorix/transport/http/routers/storage/historian.py](../../../apps/center/src/factorix/transport/http/routers/storage/historian.py)

## Where the data lives

- Time-series points live in TDengine, one database per tenant.
- Export payloads and job state live in PostgreSQL until they expire.
- PostgreSQL observations are a legacy fallback, only reachable on epoch 1.

## How to verify

- [apps/center/tests/unit/test_history_query_service.py](../../../apps/center/tests/unit/test_history_query_service.py)
- [apps/center/tests/unit/history/test_history_repository.py](../../../apps/center/tests/unit/history/test_history_repository.py)
- [apps/center/tests/unit/history/test_historian_legacy_modes.py](../../../apps/center/tests/unit/history/test_historian_legacy_modes.py)
- [apps/center/tests/unit/storage_api/test_storage_designs_and_historian_service.py](../../../apps/center/tests/unit/storage_api/test_storage_designs_and_historian_service.py)
- [apps/center/tests/integration/query_contracts/test_history_and_value_at_e2e.py](../../../apps/center/tests/integration/query_contracts/test_history_and_value_at_e2e.py)

## Related flows

- `value-at` — value_at: the value of a signal at a past instant
- `historian-query` — A Historian chart: request, source resolution, series read, gaps

## Invariants that hold here

- `value-at-read-path` — value_at prefers TDengine and falls back only for epoch 1

## Gotchas

- Hard limits are in the code, not the docs: at most 20 series per query, 1500 points by default with a 5000 cap, and a 366-day maximum window. A request outside them is rejected rather than silently truncated.
- Series are read concurrently but bounded to four at a time.
- A long range is aggregated into interval buckets; a short one returns raw points with a cursor. The shape of the response differs, so check which mode you got.

Read [runtime compatibility](../../../docs/industrial-runtime.md) before changing summary units or timestamp pagination. Contrast raw endpoints with bucket means, include missing or unusable samples in coverage accounting and verify export limits.
