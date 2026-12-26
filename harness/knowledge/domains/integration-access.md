# Application credentials, exact grants and Edge onward consent

Each enabled application has scoped grants and revocable credentials. Edge ownership, current pairing policy, epoch and model schema govern onward export at Center. Result-only consent is specific to the receiving model field and revision.

## Investigating a change

Start with the application grant, then check the resource owner and origin. A replica must still belong to the paired peer, epoch and policy revision. Batch signal consent applies to at most 100 explicitly selected signals in one transaction.

The one-time secret dialog is bound to the current authorized session. When connectivity drops, keep the reveal only in memory for that session. Closing the dialog or changing the user clears it. Copying requires a deliberate action. Never log, persist or reconstruct a secret from metadata.

## Source

- [integrations.py](../../../apps/center/src/factorix/transport/http/routers/integrations.py)
- [service.py](../../../apps/center/src/factorix/application/integration_access/service.py)
- [external_export.py](../../../apps/center/src/factorix/application/replication/external_export.py)
- [integrations_consent.py](../../../apps/center/src/factorix/transport/http/routers/integrations_consent.py)
- [EdgeExportConsent.tsx](../../../apps/web/src/features/integrations/EdgeExportConsent.tsx)

## Tests

- [test_integration_access.py](../../../apps/center/tests/unit/test_integration_access.py)
- [test_integration_admin_http.py](../../../apps/center/tests/unit/test_integration_admin_http.py)
- [test_integration_credentials.py](../../../apps/center/tests/integration/test_integration_credentials.py)
- [test_data_api_signal_catalog.py](../../../apps/center/tests/integration/test_data_api_signal_catalog.py)
- [test_data_api_model_identity.py](../../../apps/center/tests/integration/test_data_api_model_identity.py)
- [edgeExportBatch.test.ts](../../../apps/web/tests/edgeExportBatch.test.ts)

## Evidence boundary

Edge confirmation records the local decision. A withdrawal that lacks Center acknowledgement must still be shown as pending confirmation.

[Edge–Center acceptance runbook](../../runbooks/edge-center-acceptance.md) · [Verification runbook](../../runbooks/verification.md)
