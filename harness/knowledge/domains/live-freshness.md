# Signal quality, freshness, effective status and live push

The judgement of whether a value can be trusted right now. Freshness is computed once, on the server, from the interval, the connection state and the delivery evidence, and then carried to every consumer.

## What it owns

- The freshness classifier and the verdict it produces.
- The per-signal pipeline evidence collected while a sample travels through ingestion.
- The stale and delayed reason codes surfaced to the console.

## Entry points

- [apps/center/src/factorix/domain/signal_state.py](../../../apps/center/src/factorix/domain/signal_state.py)
- [apps/center/src/factorix/domain/quality.py](../../../apps/center/src/factorix/domain/quality.py)
- [apps/center/src/factorix/application/live/freshness_service.py](../../../apps/center/src/factorix/application/live/freshness_service.py)
- [apps/center/src/factorix/application/live/latest_api.py](../../../apps/center/src/factorix/application/live/latest_api.py)
- [apps/center/src/factorix/transport/hub.py](../../../apps/center/src/factorix/transport/hub.py)
- [apps/center/src/factorix/transport/ws/stream.py](../../../apps/center/src/factorix/transport/ws/stream.py)

## Where the data lives

- Evidence is held in memory for the current pipeline window, not in a table.
- The threshold is derived from the configured interval, not stored per signal.

## How to verify

- [apps/center/tests/unit/test_freshness_service.py](../../../apps/center/tests/unit/test_freshness_service.py)
- [apps/center/tests/unit/test_live_freshness.py](../../../apps/center/tests/unit/test_live_freshness.py)
- [apps/center/tests/unit/test_signal_state.py](../../../apps/center/tests/unit/test_signal_state.py)
- [apps/center/tests/contracts/test_freshness_matrix.py](../../../apps/center/tests/contracts/test_freshness_matrix.py)
- [apps/center/tests/unit/live_state/test_live_state_provider.py](../../../apps/center/tests/unit/live_state/test_live_state_provider.py)

## Related flows

- `signal-stale` — A value stops updating: STALE versus DELAYED versus BAD
- `dashboard-realtime` — Dashboard realtime: published document, resolved sources, pushed values

## Invariants that hold here

- `freshness-single-threshold` — One staleness threshold and one verdict per signal
- `server-side-verdict` — Freshness verdicts are server-authoritative

## Gotchas

- There is one threshold function. A second copy of the arithmetic will drift.
- Precedence is deliberate: offline connection and stalled delivery outrank a merely old timestamp.
- The browser must not promote a value to good on its own.

## Delivery evidence

Measure source clock, acquisition, Edge commit, WSS delivery, Center commit and visible render independently. Keep missing clocks and unmatched samples visible in the results. A fresh heartbeat can coexist with paused replication, expired measurements and an incomplete aggregate. See [distributed acceptance](../../runbooks/edge-center-acceptance.md).

The browser stream hub coalesces a burst for 50 ms. The application store batches React updates for 80 ms. These are scheduling windows, not latency guarantees. Signals table and Live bound the rendered page to 100 rows. Measure visible rows and real acquisition times under load and on background tabs separately. The host-to-host clock offset matters when matching browser observations to server time.
