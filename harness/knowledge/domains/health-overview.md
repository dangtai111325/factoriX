# Connection health, collector status, probes and overview

Whether the platform is actually working: readiness and liveness probes, pipeline health, broker depth, collector status and the overview aggregation an operator sees first.

## What it owns

- Probe endpoints and their role-aware behaviour.
- The health service that merges collector and edge reports and sweeps stale ones.
- Pipeline and broker-depth health computations.

## Entry points

- [apps/center/src/factorix/application/health/health_service.py](../../../apps/center/src/factorix/application/health/health_service.py)
- [apps/center/src/factorix/application/health/broker_depth.py](../../../apps/center/src/factorix/application/health/broker_depth.py)
- [apps/center/src/factorix/domain/health.py](../../../apps/center/src/factorix/domain/health.py)
- [apps/center/src/factorix/transport/http/routers/probes.py](../../../apps/center/src/factorix/transport/http/routers/probes.py)
- [apps/center/src/factorix/transport/http/routers/overview.py](../../../apps/center/src/factorix/transport/http/routers/overview.py)

## Where the data lives

- Health rows and report windows live in PostgreSQL.
- Liveness is process-local; readiness also reflects dependencies and, outside the Center role, local OT.

## How to verify

- [apps/center/tests/unit/test_pipeline_health.py](../../../apps/center/tests/unit/test_pipeline_health.py)
- [apps/center/tests/unit/test_health_single_writer.py](../../../apps/center/tests/unit/test_health_single_writer.py)
- [apps/center/tests/unit/test_broker_depth.py](../../../apps/center/tests/unit/test_broker_depth.py)
- [apps/center/tests/unit/test_connection_health_windowed.py](../../../apps/center/tests/unit/test_connection_health_windowed.py)

## Related flows

- `signal-stale` — A value stops updating: STALE versus DELAYED versus BAD
- `center-ot-egress` — Center-owned OT configuration reaching a device: allowlist, secret, failure attribution

## Invariants that hold here

- `single-writer-health` — One writer owns connection health

## Gotchas

- Readiness deliberately skips local OT checks when the process role is Center.
- One component writes connection health; reports from acquisition and edges are merged as evidence.
- Do not turn a degraded dependency into an unready process without checking which probe you are editing.
