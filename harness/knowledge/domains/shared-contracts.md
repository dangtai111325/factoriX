# Shared wire contracts: NOTIFY channels, runtime status, TDengine naming and SQL

The wire contracts shared by Acquisition, Center and the browser: the canonical observation, the batch envelope, notification channels, provider protocols and the golden files that pin them.

## What it owns

- The canonical telemetry event and its schema version.
- PostgreSQL notification channel names and payload limits.
- Store provider protocols that keep PostgreSQL, TDengine and test doubles interchangeable.

## Entry points

- [apps/shared/src/factorix_core/contracts/notify.py](../../../apps/shared/src/factorix_core/contracts/notify.py)
- [apps/shared/src/factorix_core/contracts/runtime_status.py](../../../apps/shared/src/factorix_core/contracts/runtime_status.py)
- [apps/shared/src/factorix_core/tdengine/naming.py](../../../apps/shared/src/factorix_core/tdengine/naming.py)
- [apps/shared/src/factorix_core/tdengine/sql.py](../../../apps/shared/src/factorix_core/tdengine/sql.py)
- [apps/shared/src/factorix_core/time.py](../../../apps/shared/src/factorix_core/time.py)

## Where the data lives

- Contracts are code plus golden JSON fixtures, and the fixtures are the reference.
- Nothing here persists data; these are shapes and constants.

## How to verify

- [apps/center/tests/unit/test_golden_contracts.py](../../../apps/center/tests/unit/test_golden_contracts.py)
- [apps/center/tests/unit/test_shared_kernel_equivalence.py](../../../apps/center/tests/unit/test_shared_kernel_equivalence.py)
- [apps/center/tests/contracts/test_route_table.py](../../../apps/center/tests/contracts/test_route_table.py)
- [apps/center/tests/contracts/test_response_shapes.py](../../../apps/center/tests/contracts/test_response_shapes.py)
- [apps/center/tests/contracts/test_notify_payloads.py](../../../apps/center/tests/contracts/test_notify_payloads.py)
- [apps/center/tests/contracts/test_runtime_status_contract.py](../../../apps/center/tests/contracts/test_runtime_status_contract.py)
- [apps/center/tests/contracts/test_obs_batch_golden.py](../../../apps/center/tests/contracts/test_obs_batch_golden.py)

## Related flows

None of the twelve catalogued flows runs through this domain directly.

## Invariants that hold here

- `uns-identity-uuid` — Topic names are projections, identity is the signal UUID

## Gotchas

- Changing a contract means changing the golden files and every producer and consumer in the same commit.
- Notification payloads are size-bounded; a payload above the limit is dropped by PostgreSQL, not truncated.
- The canonical event is versioned; a new field must stay backwards compatible with the declared version.
