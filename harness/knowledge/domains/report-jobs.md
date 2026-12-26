# Report definitions, historical computation, schedules and private artifacts

Versioned templates and shifts, supported history-mode selection, time-window calculations, schedules, leased runs and private rendered artifacts. External report metadata and downloads are authorized on the current run and its inputs.

## Investigating a change

Resolve template revision and shift bounds, then inspect each input history mode, coverage, run state and rendered artifact. Check run access and the current grants on each input when diagnosing an external download.

A ratio accepts ordered numerator and denominator pairs. The engine sums compatible totals on common evidence before dividing. Reject duplicate contributors, incompatible units and counters that would need unverified allocation across an interval boundary. A model snapshot requires an exact receipt, field, epoch and revision. Missing provenance cannot prove batch identity or a counter reset.

Inspect REPORT_SCHEDULE_SKIPPED and REPORT_SCHEDULE_CAUGHT_UP in the audit log after an interruption. The worker checks disk pressure before historical reads and before publishing artifacts. At 95% it returns REPORT_STORAGE_CRITICAL. A new run is needed after space is available. The PDF renderer uses the bundled FactoriX logo. Custom company logos require separate approval and storage.

## Source

- [reports.py](../../../apps/center/src/factorix/transport/http/routers/reports.py)
- [catalog.py](../../../apps/center/src/factorix/application/reports/catalog.py)
- [calculations.py](../../../apps/center/src/factorix/application/reports/calculations.py)
- [engine.py](../../../apps/center/src/factorix/application/reports/engine.py)
- [jobs.py](../../../apps/center/src/factorix/application/reports/jobs.py)
- [worker.py](../../../apps/center/src/factorix/application/reports/worker.py)
- [ReportsPage.tsx](../../../apps/web/src/features/reports/ReportsPage.tsx)

## Tests

- [test_report_calculations.py](../../../apps/center/tests/unit/test_report_calculations.py)
- [test_report_render.py](../../../apps/center/tests/unit/test_report_render.py)
- [test_external_reports.py](../../../apps/center/tests/unit/test_external_reports.py)
- [test_reports.py](../../../apps/center/tests/integration/test_reports.py)\n- [test_report_acceptance.py](../../../apps/center/tests/integration/test_report_acceptance.py)
- [test_external_report_download.py](../../../apps/center/tests/integration/test_external_report_download.py)
- [reportModel.test.ts](../../../apps/web/tests/reportModel.test.ts)

## Evidence boundary

Latest-only data cannot establish historical coverage. A completed run alone does not make its private artifact downloadable by an application.

[Edge–Center acceptance runbook](../../runbooks/edge-center-acceptance.md) · [Verification runbook](../../runbooks/verification.md)

Open Schedules from Report Library when permitted. Generated Reports is the second sidebar destination. Before releasing a file, verify the current actor, source authorization and session again after the artifact read. Cover revocation during rendering and download with [report integration tests](../../../apps/center/tests/integration/test_reports.py).
