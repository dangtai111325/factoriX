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

## Committed updates and browser delivery

For a v2 notification, the live read resolves local PostgreSQL and recovered rows first. Only unresolved IDs go through the replica lookup and its current sharing checks. A local read seeds the provider before freshness evaluation. The notification bridge must not promote an existing restored entry by writing its display row back as verified. A new post-start acquisition can verify it. Mirrored rows need a real acquisition time and raw quality to seed the model cache. A missing measurement cannot supply a current timestamp.

The hub observes deliveries even without browser subscribers. Refresh browser freshness once per signal when a tenant-matched subscriber needs the message. Keep the periodic sweep for subscribed values that stop changing.

## How to verify

- [Local and replica selection](../../../apps/center/tests/unit/live_state/test_latest_lookup.py)
- [Notification and cache contract](../../../apps/center/tests/contracts/test_notify_payloads.py)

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
