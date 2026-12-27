# Data Model v2: spec body, Custom Rules and sampling engine

Derived values: a JSON body recomputed from other signals by a restricted rule language, sampled on a schedule and published as a live frame.

## What it owns

- The model document and its body renderer.
- The rule language, its function registry and its evaluation budget.
- The engine that samples models, writes state, keeps a snapshot ring and prunes it.

Before saving a changed model, resolve which field identities the edit retires. A live consumer blocks the edit with MODEL_FIELD_IN_USE. Inspect alarm rules, outputs, application grants, report blocks, dashboard drafts and published revisions, and active storage bindings. Rebind the consumer before resubmitting. Only administrators see the bounded list of affected consumers.

## Entry points

- [apps/center/src/factorix/domain/body.py](../../../apps/center/src/factorix/domain/body.py)
- [apps/center/src/factorix/domain/rules.py](../../../apps/center/src/factorix/domain/rules.py)
- [apps/center/src/factorix/modules/data_models.py](../../../apps/center/src/factorix/modules/data_models.py)
- [apps/center/src/factorix/modules/data_model_impact.py](../../../apps/center/src/factorix/modules/data_model_impact.py)
- [apps/center/src/factorix/modules/models_engine.py](../../../apps/center/src/factorix/modules/models_engine.py)
- [apps/center/src/factorix/transport/data_models_api.py](../../../apps/center/src/factorix/transport/data_models_api.py)

## Where the data lives

- Model definitions live in PostgreSQL; model state and the snapshot ring live beside them.
- Custom rules can read current values and look up a value at a past instant, but cannot perform IO.

## How to verify

- [apps/center/tests/unit/test_dm2_body.py](../../../apps/center/tests/unit/test_dm2_body.py)
- [apps/center/tests/unit/test_dm2_rules.py](../../../apps/center/tests/unit/test_dm2_rules.py)
- [apps/center/tests/unit/test_dm2_engine.py](../../../apps/center/tests/unit/test_dm2_engine.py)
- [apps/center/tests/unit/test_dm2_api.py](../../../apps/center/tests/unit/test_dm2_api.py)
- [apps/center/tests/unit/test_dm2_rule_budget_and_field_quality.py](../../../apps/center/tests/unit/test_dm2_rule_budget_and_field_quality.py)
- [apps/center/tests/unit/test_dm2_data_clean.py](../../../apps/center/tests/unit/test_dm2_data_clean.py)
- [apps/center/tests/unit/test_dm2_migration.py](../../../apps/center/tests/unit/test_dm2_migration.py)
- [apps/center/tests/integration/models_parity/test_36_models_336_signals_parity.py](../../../apps/center/tests/integration/models_parity/test_36_models_336_signals_parity.py)

## Related flows

- `value-at` — value_at: the value of a signal at a past instant

## Invariants that hold here

- `value-at-read-path` — value_at prefers TDengine and falls back only for epoch 1

## Gotchas

- The rule language is deliberately not Python. There is no eval, no import and no filesystem access.
- Sampling is clamped between 200 ms and one hour, defaulting to one second, and each cycle has a time budget so one slow model cannot starve the rest.
- The engine is the only writer of model state. Writing model_state from a request handler will be overwritten on the next cycle.

## Quality on a live evaluation

A model_body event keeps the ordered body string intact. Its fields array carries sample-specific path, quality and optional reason from the same evaluation as the managed recording. A strict missing input invalidates dependent totals. Diagnostic status and coverage can still be valid observations of an incomplete result. Dashboard subscribers replace the field verdicts with the body, discard older responses and prefer a push on an equal timestamp. A legacy push without fields has unknown quality. The REST source summary can also reflect current source status while a model is paused.

Signal engineering units are optional operator metadata. A new strict summary requires all three units explicitly. The wizard must not populate them from keys or example placeholders. Validate configured input units exactly. Changing labels does not convert numeric values. See the [operator guide](../../../wiki/van-hanh-edge-center.md).

## Catalog and Fields

At phone width, open a model below the fold. Its header must be visible on entry. Check the native resource disclosure in list and detail with a fleet-wide model, including the last name and keyboard access. A long description is previewed in the list and available in full under Description in detail.

The default list and the live preview grid use the same paginated summaries and selection. Switching views does not reset the page. The Fields disclosure starts collapsed for each newly opened model. Expand it before inspecting rules, functions or calculations. The evaluated body and its errors stay visible independently. Refreshing samples must not reset the disclosure.

## Archive a paused model

Only an Administrator can retire a single paused, locally owned model via `POST /api/v1/data-models/{model_id}/archive` with its current positive integer version. Check live references, publications, pending work and the [catalog integration tests](../../../apps/center/tests/integration/test_model_catalog_acceptance.py). A successful archive clears the active latest state and emits a tombstone. Existing retention rules apply to the archived object and its dependent records. Permanent deletion remains a separate capability and operation. The UI exposes no archive undo.

For strict summaries, check [the unit resolver](../../../apps/center/src/factorix/modules/model_field_units.py) against the current schema revision. Review [the model guide](../../../wiki/data-models.md) for the optional multi-origin profile, schema preview and safe copying. Test both generated and explicit fields and replica metadata.
