# Report definitions, historical computation, schedules and private artifacts

Versioned templates and shifts, supported history-mode selection, time-window calculations, schedules, leased runs and private rendered artifacts. External report metadata and downloads are authorized on the current run and its inputs.

## Investigating a change

Resolve template revision and shift bounds, then inspect each input history mode, coverage, run state and rendered artifact. Check run access and the current grants on each input when diagnosing an external download.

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
- [test_reports.py](../../../apps/center/tests/integration/test_reports.py)
- [test_external_report_download.py](../../../apps/center/tests/integration/test_external_report_download.py)
- [reportModel.test.ts](../../../apps/web/tests/reportModel.test.ts)

## Evidence boundary

Latest-only data cannot establish historical coverage. A completed run alone does not make its private artifact downloadable by an application.

[Edge–Center acceptance runbook](../../runbooks/edge-center-acceptance.md) · [Verification runbook](../../runbooks/verification.md)
