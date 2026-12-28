# MQTT and webhook output delivery and integration metrics

Destination management, durable event/value work, delivery attempts and retry eligibility. Scope is checked again at delivery. Metrics measure activity and delivery outcomes at named boundaries.

## Investigating a change

Inspect the destination trigger, scoped point or rule IDs and active state, then follow the durable job and recorded attempt. Alarm delivery and periodic value delivery have different eligibility checks.

## Output policy

POST /api/v1/integrations/outputs accepts optional numeric fields. GET on the same path returns the effective values with each destination. Duplicating an output copies these options. The defaults preserve existing routes.

- MQTT defaults to qos 1. Only periodic and change triggers accept qos 0. Webhook uses null. QoS 0 completes locally without broker acknowledgement, marks the successful attempt BEST_EFFORT and never retries or replays that event. QoS 1 waits for PUBACK and retries with the same event ID. Retain is always off.
- For change triggers, deadband is an optional finite positive absolute threshold in each point's unit. A numeric change must exceed it relative to the last successful snapshot. A quality, freshness, usability, type, unit or origin change still publishes. Other values use exact comparison. The encrypted baseline is cleared on state transitions and lost access.

## Webhook key rotation

Pause an active webhook and wait for pending tests and in-flight attempts to finish. POST /api/v1/integrations/outputs/{output_id}/rotate-secret accepts the current revision as a positive integer in the JSON body. The route requires administrator access and protected transport. It is available for DRAFT and PAUSED webhooks. A stale revision, active route or busy destination returns 409. The response contains the updated output and a one-time webhook_secret. Replace the receiver key before sending a test or resuming delivery. There is no overlap period. The receiver must reject the old key. Eligible queued alarm and report events retain their IDs, attempt counts and expiry, and use the new key on the next attempt.

For an MQTT Latest retry, a newer snapshot may replace the pending body while retaining the original due time. If the value returns inside the deadband after a lost acknowledgement, the worker still replaces the transient value. Event routes and attempted webhook deliveries retain their retry identity.

## Source

- [integration_outputs.py](../../../apps/center/src/factorix/transport/http/routers/integration_outputs.py)
- [worker.py](../../../apps/center/src/factorix/application/integration_outputs/worker.py)
- [transport.py](../../../apps/center/src/factorix/application/integration_outputs/transport.py)
- [events.py](../../../apps/center/src/factorix/application/integration_outputs/events.py)
- [integration_metrics.py](../../../apps/center/src/factorix/application/integration_metrics.py)
- [OutputsPage.tsx](../../../apps/web/src/features/integrations/OutputsPage.tsx)

## Tests

- [test_integration_outputs.py](../../../apps/center/tests/unit/test_integration_outputs.py)
- [test_output_acceptance_transport.py](../../../apps/center/tests/unit/test_output_acceptance_transport.py)
- [test_integration_metrics.py](../../../apps/center/tests/unit/test_integration_metrics.py)
- [test_integration_outputs.py](../../../apps/center/tests/integration/test_integration_outputs.py)\n- [test_output_acceptance_delivery.py](../../../apps/center/tests/integration/test_output_acceptance_delivery.py)
- [test_integration_metrics.py](../../../apps/center/tests/integration/test_integration_metrics.py)

## Evidence boundary

An HTTP response or MQTT acknowledgement measures the transport boundary. Downstream application processing requires evidence from the recipient.

[Edge–Center acceptance runbook](../../runbooks/edge-center-acceptance.md) · [Verification runbook](../../runbooks/verification.md)

The [outbound wire contract](../../../docs/output-v1.md) covers offline fixtures, exact integer encoding, acknowledgement boundaries and redelivery. Re-check retry delay across MQTT snapshot replacement. Separate synthetic deliveries, replay and live evidence.
