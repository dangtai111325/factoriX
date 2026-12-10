# Live state provider and latest_signal_state commit

The current value of every signal, held for fast reads by the console and the model engine. It answers what is true now; history answers what happened.

## What it owns

- The latest-state table and the service that reads and writes it.
- The ordering rule that decides whether an incoming observation replaces the stored one.

## Entry points

- [apps/center/src/factorix/modules/live_state.py](../../../apps/center/src/factorix/modules/live_state.py)
- [apps/center/src/factorix/application/ingestion/latest_state.py](../../../apps/center/src/factorix/application/ingestion/latest_state.py)
- [apps/center/src/factorix/application/live/latest_api.py](../../../apps/center/src/factorix/application/live/latest_api.py)

## Where the data lives

- PostgreSQL holds the latest row per signal plus its timestamps and quality.
- The live feed is a notification path on top of that row, not a second source of truth.

## How to verify

- [apps/center/tests/unit/live_state/test_live_state_provider.py](../../../apps/center/tests/unit/live_state/test_live_state_provider.py)
- [apps/center/tests/unit/test_live_freshness.py](../../../apps/center/tests/unit/test_live_freshness.py)
- [apps/center/tests/unit/test_ingestion_worker.py](../../../apps/center/tests/unit/test_ingestion_worker.py)

## Related flows

- `broker-ack` — Broker delivery is acknowledged only after the durable commit
- `signal-stale` — A value stops updating: STALE versus DELAYED versus BAD

## Invariants that hold here

- `latest-state-monotonic` — Latest state does not regress on replay

## Gotchas

- Replay must not move a signal backwards; ordering is explicit.
- Reads here are cheap by design; do not add per-read recomputation of freshness.
