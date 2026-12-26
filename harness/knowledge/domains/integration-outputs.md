# MQTT and webhook output delivery and integration metrics

Destination management, durable event/value work, delivery attempts and retry eligibility. Scope is checked again at delivery. Metrics measure activity and acknowledged deliveries at named boundaries.

## Investigating a change

Inspect the destination trigger, scoped point or rule IDs and active state, then follow the durable job and recorded attempt. Alarm delivery and periodic value delivery have different eligibility checks.

## Source

- [integration_outputs.py](../../../apps/center/src/factorix/transport/http/routers/integration_outputs.py)
- [worker.py](../../../apps/center/src/factorix/application/integration_outputs/worker.py)
- [transport.py](../../../apps/center/src/factorix/application/integration_outputs/transport.py)
- [events.py](../../../apps/center/src/factorix/application/integration_outputs/events.py)
- [integration_metrics.py](../../../apps/center/src/factorix/application/integration_metrics.py)
- [OutputsPage.tsx](../../../apps/web/src/features/integrations/OutputsPage.tsx)

## Tests

- [test_integration_outputs.py](../../../apps/center/tests/unit/test_integration_outputs.py)
- [test_integration_metrics.py](../../../apps/center/tests/unit/test_integration_metrics.py)
- [test_integration_outputs.py](../../../apps/center/tests/integration/test_integration_outputs.py)
- [test_integration_metrics.py](../../../apps/center/tests/integration/test_integration_metrics.py)

## Evidence boundary

An HTTP response or MQTT acknowledgement measures the transport boundary. Downstream application processing requires evidence from the recipient.

[Edge–Center acceptance runbook](../../runbooks/edge-center-acceptance.md) · [Verification runbook](../../runbooks/verification.md)
