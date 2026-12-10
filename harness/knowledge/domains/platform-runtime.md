# Center process runtime: settings, database, broker, TDengine, app and background loops

The composition root and platform services: settings, database session, broker, TDengine client, error handling, mail, security primitives, background loops, route registration and static app serving.

## What it owns

- Process startup and shutdown. Schema migrations are not applied here; the container entrypoint runs them first.
- Background loops for leadership, health sweeping and notification bridging.
- The route table that replays deferred registrations onto the FastAPI app, plus the compatibility re-exports used during the router split.

## Entry points

- [apps/center/src/factorix/main.py](../../../apps/center/src/factorix/main.py)
- [apps/center/src/factorix/transport/app.py](../../../apps/center/src/factorix/transport/app.py)
- [apps/center/src/factorix/platform/settings.py](../../../apps/center/src/factorix/platform/settings.py)
- [apps/center/src/factorix/platform/db.py](../../../apps/center/src/factorix/platform/db.py)
- [apps/center/src/factorix/platform/broker.py](../../../apps/center/src/factorix/platform/broker.py)
- [apps/center/src/factorix/platform/tdengine.py](../../../apps/center/src/factorix/platform/tdengine.py)
- [apps/center/src/factorix/transport/background/health_loop.py](../../../apps/center/src/factorix/transport/background/health_loop.py)
- [apps/center/src/factorix/transport/background/notify_bridge.py](../../../apps/center/src/factorix/transport/background/notify_bridge.py)

## Where the data lives

- Configuration comes from environment variables; no secrets are compiled in.
- PostgreSQL, RabbitMQ and TDengine clients are process-wide.

## How to verify

- [apps/center/tests/unit/test_broker_unit.py](../../../apps/center/tests/unit/test_broker_unit.py)
- [apps/center/tests/unit/test_broker_depth.py](../../../apps/center/tests/unit/test_broker_depth.py)
- [apps/center/tests/unit/test_tdengine_client.py](../../../apps/center/tests/unit/test_tdengine_client.py)
- [apps/center/tests/unit/test_pipeline_health.py](../../../apps/center/tests/unit/test_pipeline_health.py)
- [apps/center/tests/unit/test_settings_removed_vars.py](../../../apps/center/tests/unit/test_settings_removed_vars.py)
- [apps/center/tests/unit/test_release_readiness_m2_m3.py](../../../apps/center/tests/unit/test_release_readiness_m2_m3.py)

## Related flows

- `edge-reconnect` — Edge reconnects to Center: leases, backoff, and dual acknowledgement

## Invariants that hold here

- `edge-single-leader` — One acquisition process owns an edge at a time

## Gotchas

- Routes are registered through the deferred table, not by importing routers for side effects. Adding a router means registering it there.
- The compatibility shim re-exports names from the old monolithic module; new code should import the specific module.
- Background loops run in one place per process; do not start them from a request handler.
