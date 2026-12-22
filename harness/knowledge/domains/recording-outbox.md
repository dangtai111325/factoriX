# Recording modes and the model-field recording outbox

The policy layer that decides which incoming samples become recorded history, and the write path that performs it.

## What it owns

- The three recording modes and their evaluators.
- Managed targets derived from storage bindings and from model-field recording.
- Subtable write planning and the guards that keep an interval sweep from running away.

## Entry points

- [apps/center/src/factorix/modules/recording_policy.py](../../../apps/center/src/factorix/modules/recording_policy.py)
- [apps/center/src/factorix/modules/storage_model_recorder.py](../../../apps/center/src/factorix/modules/storage_model_recorder.py)
- [apps/center/src/factorix/application/ingestion/policy.py](../../../apps/center/src/factorix/application/ingestion/policy.py)

## Where the data lives

- Policy definitions are rows attached to a tenant, not code.
- The baseline used by change detection is in memory per managed series and is rebuilt after a lineage reset.

## How to verify

- [apps/center/tests/unit/recording_policy/test_recording_policy.py](../../../apps/center/tests/unit/recording_policy/test_recording_policy.py)
- [apps/center/tests/unit/test_storage_recording_errors.py](../../../apps/center/tests/unit/test_storage_recording_errors.py)
- [apps/center/tests/unit/test_storage_objects_publish_and_model_field_recording.py](../../../apps/center/tests/unit/test_storage_objects_publish_and_model_field_recording.py)
- [apps/center/tests/integration/tdengine/test_recording_policy_e2e.py](../../../apps/center/tests/integration/tdengine/test_recording_policy_e2e.py)
- [apps/center/tests/unit/test_ws_h_round4_recorder_reset.py](../../../apps/center/tests/unit/test_ws_h_round4_recorder_reset.py)

## Related flows

- `on-change-recording` — ON_CHANGE recording: what actually becomes a stored row

## Invariants that hold here

- `on-change-baseline` — ON_CHANGE writes from a defined baseline

## Gotchas

- ON_CHANGE suppresses identical value-and-quality pairs. If a signal looks frozen, check whether the policy is doing exactly that.
- An interval fill is capped per step, so a very long silence produces several steps rather than one enormous insert.
- Every-acquisition mode is the expensive one; it writes once per sample with no deduplication by value.

## Reconciliation across installations

Separate required Edge history from Center recordings of received values and stored model snapshots. A replayed history record does not reconstruct missed Center calculations. Verify physical values and quality after durable confirmation, including null totals during partial coverage. See [distributed acceptance](../../runbooks/edge-center-acceptance.md).
