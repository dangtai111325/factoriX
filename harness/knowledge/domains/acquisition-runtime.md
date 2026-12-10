# Acquisition worker lifecycle, leader lock and config reconciliation

The Edge acquisition daemon. One process owns the OT polling for an Edge appliance, decides whether it is the active leader, keeps its job set in sync with the Center configuration, and publishes observations upward. Everything else in the acquisition tree is a connector, a codec or a delivery helper that this runtime drives.

## What it owns

- The supervisor and lifecycle: start, config reconciliation, leadership changes, shutdown.
- The mapping from a Center configuration snapshot to per-connection job specs.
- The health and status surface the Center reads to decide whether an Edge is collecting.
- The rule that exactly one process polls devices for an Edge, enforced by a PostgreSQL advisory lock.

## Entry points

- [apps/acquisition/src/factorix_acquisition/__main__.py](../../../apps/acquisition/src/factorix_acquisition/__main__.py)
- [apps/acquisition/src/factorix_acquisition/runtime.py](../../../apps/acquisition/src/factorix_acquisition/runtime.py)
- [apps/acquisition/src/factorix_acquisition/config_provider.py](../../../apps/acquisition/src/factorix_acquisition/config_provider.py)
- [apps/acquisition/src/factorix_acquisition/pg_control.py](../../../apps/acquisition/src/factorix_acquisition/pg_control.py)

## Where the data lives

- Job specs and connection fingerprints are derived, never persisted locally.
- A last-known-good config file lets a restart proceed when PostgreSQL is unreachable.
- Runtime status is written for the Center to consume; the daemon itself holds no history.

## How to verify

- [apps/acquisition/tests/unit/test_acq_runtime.py](../../../apps/acquisition/tests/unit/test_acq_runtime.py)
- [apps/acquisition/tests/unit/test_acq_config_provider.py](../../../apps/acquisition/tests/unit/test_acq_config_provider.py)
- [apps/acquisition/tests/unit/test_acq_leadership_and_health.py](../../../apps/acquisition/tests/unit/test_acq_leadership_and_health.py)
- [apps/acquisition/tests/unit/test_acq_pg_control.py](../../../apps/acquisition/tests/unit/test_acq_pg_control.py)
- [apps/acquisition/tests/integration/test_acq_config_reconcile.py](../../../apps/acquisition/tests/integration/test_acq_config_reconcile.py)

## Related flows

- `start-collecting` — Start collecting: an operator config change becomes running acquisition jobs
- `modbus-timeout` — A Modbus unit stops answering: one timeout per cycle, values degrade to BAD
- `center-ot-egress` — Center-owned OT configuration reaching a device: allowlist, secret, failure attribution

## Invariants that hold here

- `edge-single-leader` — One acquisition process owns an edge at a time

## Gotchas

- Leadership loss stops jobs and connectors before the process stops serving; do not add a code path that keeps polling after demotion.
- The config loop is the only place that should add or remove jobs. Editing the job table directly bypasses fingerprint comparison and will not converge.
- A connector construction failure is reported per job, not raised out of the supervisor, so one bad endpoint does not stop the daemon.
