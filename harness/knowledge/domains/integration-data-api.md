# Public v1 Data API, Explorer, history and stream

Public discovery and OpenAPI describe v1. Scoped reads project points, topology, models, dashboards, alarms, reports and monitoring. Application-bound cursors, quality, measured ages, history modes and WebSocket subscriptions preserve source identity. Console Explorer dispatches JSON reads as the selected app.

## Investigating a change

Compare the point serving UUID with its origin installation and original UUID. Inspect the advertised history modes before requesting a range. Explorer selects an enabled application and invokes its scoped handlers.

Batch Latest reads revalidate credentials before and after reading. A WebSocket subscription can share overlapping reads within one principal. A committed change wakes due subscriptions without skipping the configured minimum interval. Model snapshot history uses committed field outcomes and the matching evaluation receipt. An unavailable receipt is not a Latest fallback.

## Source

- [__init__.py](../../../apps/center/src/factorix/transport/http/data_api_v1/__init__.py)
- [stream.py](../../../apps/center/src/factorix/transport/http/data_api_v1/stream.py)
- [points.py](../../../apps/center/src/factorix/application/data_api/points.py)
- [history.py](../../../apps/center/src/factorix/application/data_api/history.py)
- [ExplorerPage.tsx](../../../apps/web/src/features/integrations/ExplorerPage.tsx)

## Tests

- [test_data_api_contract_http.py](../../../apps/center/tests/unit/test_data_api_contract_http.py)
- [test_data_api_history.py](../../../apps/center/tests/unit/test_data_api_history.py)
- [test_data_api_stream.py](../../../apps/center/tests/unit/test_data_api_stream.py)
- [test_data_api_admission.py](../../../apps/center/tests/unit/test_data_api_admission.py)
- [test_external_reports.py](../../../apps/center/tests/unit/test_external_reports.py)
- [test_integration_data_http.py](../../../apps/center/tests/integration/test_integration_data_http.py)
- [test_external_report_download.py](../../../apps/center/tests/integration/test_external_report_download.py)
- [explorerHistory.test.ts](../../../apps/web/tests/explorerHistory.test.ts)
- [explorerExamples.test.ts](../../../apps/web/tests/explorerExamples.test.ts)

## Evidence boundary

Explorer previews JSON. Binary report downloads use the public download route and a current eligible key. An unavailable value or missing sample age must stay explicit.

[Edge–Center acceptance runbook](../../runbooks/edge-center-acceptance.md) · [Verification runbook](../../runbooks/verification.md)
