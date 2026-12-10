# CLEAR_TELEMETRY_ONLY reset saga and epoch fence

Clearing telemetry while keeping configuration: a staged, audited operation that fences the old epoch, quiesces writers, purges the broker, clears time-series data and runtime caches, verifies what must survive, and resumes.

## What it owns

- The staged executor R0 to R5 and its per-stage failure handling.
- The reset session lock that prevents two resets at once.
- The inventory and preview that tell an operator what will be deleted and what is preserved.

## Entry points

- [apps/center/src/factorix/application/reset/service.py](../../../apps/center/src/factorix/application/reset/service.py)
- [apps/center/src/factorix/application/reset/telemetry_reset.py](../../../apps/center/src/factorix/application/reset/telemetry_reset.py)
- [apps/center/src/factorix/application/reset/inventory.py](../../../apps/center/src/factorix/application/reset/inventory.py)
- [apps/center/src/factorix/application/reset/broker_purge.py](../../../apps/center/src/factorix/application/reset/broker_purge.py)
- [apps/center/src/factorix/application/reset/router.py](../../../apps/center/src/factorix/application/reset/router.py)

## Where the data lives

- Reset runs and their stage outcomes are recorded for audit.
- Data that must survive (configuration, users, storage designs) is listed explicitly and verified before resume.

## How to verify

- [apps/center/tests/unit/reset/test_telemetry_reset_and_migrator.py](../../../apps/center/tests/unit/reset/test_telemetry_reset_and_migrator.py)
- [apps/center/tests/unit/test_ws_h_round4_recorder_reset.py](../../../apps/center/tests/unit/test_ws_h_round4_recorder_reset.py)

## Related flows

- `telemetry-reset` — Clear telemetry: fence, purge, verify, resume

## Invariants that hold here

- `epoch-fence` — Old-epoch telemetry is unreadable after a reset

## Gotchas

- Stage order is the safety property. The epoch fence is committed before anything is deleted.
- A broker purge failure is non-fatal because the fence already makes the old backlog unusable; a failure after that point must not leave the system quiesced.
- Only one reset may run at a time; the lock is released on both success and failure.
