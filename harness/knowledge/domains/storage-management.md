# TDengine storage objects, storage DSL, compiler and topology

The Storage Designer: a declarative document that describes databases, super tables and their fields, compiled into TDengine DDL and applied through a tracked operation.

## What it owns

- The storage DSL, its validation bounds and its compiler.
- Storage objects and revisions, and the operation state machine that applies them.
- Bindings between signals or model fields and a recorded series.

## Entry points

- [apps/center/src/factorix/modules/storage_objects.py](../../../apps/center/src/factorix/modules/storage_objects.py)
- [apps/center/src/factorix/modules/storage_revisions.py](../../../apps/center/src/factorix/modules/storage_revisions.py)
- [apps/center/src/factorix/modules/storage_dsl.py](../../../apps/center/src/factorix/modules/storage_dsl.py)
- [apps/center/src/factorix/modules/storage_compiler.py](../../../apps/center/src/factorix/modules/storage_compiler.py)
- [apps/center/src/factorix/modules/storage_topology.py](../../../apps/center/src/factorix/modules/storage_topology.py)
- [apps/center/src/factorix/transport/http/routers/storage/router.py](../../../apps/center/src/factorix/transport/http/routers/storage/router.py)

## Where the data lives

- The design document is stored as a draft, then as an immutable published revision.
- The applied schema is read back from TDengine and recorded on the operation.
- Bulk jobs and their failure detail are persisted so a long apply can be resumed or inspected.

## How to verify

- [apps/center/tests/unit/storage_ast/test_storage_dsl_and_compiler.py](../../../apps/center/tests/unit/storage_ast/test_storage_dsl_and_compiler.py)
- [apps/center/tests/unit/test_storage_bulk_jobs_durable.py](../../../apps/center/tests/unit/test_storage_bulk_jobs_durable.py)
- [apps/center/tests/unit/test_storage_name_validation.py](../../../apps/center/tests/unit/test_storage_name_validation.py)
- [apps/center/tests/unit/test_storage_physical_backend.py](../../../apps/center/tests/unit/test_storage_physical_backend.py)
- [apps/center/tests/unit/test_storage_objects_publish_and_model_field_recording.py](../../../apps/center/tests/unit/test_storage_objects_publish_and_model_field_recording.py)
- [apps/center/tests/integration/tdengine/test_tdengine_poc_and_compiler.py](../../../apps/center/tests/integration/tdengine/test_tdengine_poc_and_compiler.py)

## Related flows

- `on-change-recording` — ON_CHANGE recording: what actually becomes a stored row
- `historian-query` — A Historian chart: request, source resolution, series read, gaps

## Invariants that hold here

- `storage-verify-before-applied` — A storage object is APPLIED only after read-back

## Gotchas

- Compilation is versioned. A document written for one API version is not silently reinterpreted by another.
- The DSL is bounded on purpose: 512 KB document, depth 24, 32 datasets, 256 fields per dataset, 16 tags, retention between 1 and 3650 days.
- APPLIED means verified by read-back, not merely executed.
- TDengine integration fixtures use recent, minute-aligned timestamps: a pinned calendar date ages out of the operational database's 30-day KEEP and fails with `Timestamp data out of range`; keep minute alignment and the relative offsets when changing them.

## Direct signal binding

Storage setup accepts compatible direct signals as well as model fields. Check recording state and confirm a real recorded event through the Historian Stored representation; a valid binding or a current Latest value alone does not establish that recording has succeeded.
