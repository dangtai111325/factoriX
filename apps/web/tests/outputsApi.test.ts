import assert from 'node:assert/strict';
import test from 'node:test';
import { outputEndpointValid, outputScope } from '../src/features/integrations/outputsApi';
import { integrationRouteCapability, integrationTabsFor } from '../src/features/integrations/navigation';

test('output endpoints require TLS and forbid credentials, query and fragment', () => {
  assert.equal(outputEndpointValid('https://example.test/hook', 'webhook'), true);
  assert.equal(outputEndpointValid('mqtts://broker.example:8883', 'mqtt'), true);
  for (const endpoint of ['http://example.test', 'https://user:pass@example.test', 'https://example.test/?key=x', 'https://example.test/#x']) {
    assert.equal(outputEndpointValid(endpoint, 'webhook'), false, endpoint);
  }
  assert.equal(outputEndpointValid('mqtts://broker.example/topic', 'mqtt'), false);
});

test('output scope contains only selected point grants and values permission', () => {
  const grant = { origin_id: 'origin', origin_tenant_id: null, origin_epoch: null, source_kind: 'signal',
    source_id: 'source', field_path: null, field_id: null, include_descendants: false };
  const result = outputScope([{ grant, point_id: 'point', label: 'Signal', path: 'Line', origin_name: 'Edge', permissions: ['values.read'] }]);
  assert.deepEqual(result, { scope: { permissions: ['values.read'], grants: [grant] }, point_ids: ['point'] });
});

test('output and delivery navigation requires management capabilities', () => {
  assert.equal(integrationTabsFor([]).length, 2);
  assert.equal(integrationTabsFor(['outputs.manage']).length, 3);
  assert.equal(integrationTabsFor(['deliveries.read']).length, 3);
  assert.equal(integrationRouteCapability('/integrations/outputs'), 'outputs.manage');
  assert.equal(integrationRouteCapability('/integrations/deliveries'), 'deliveries.read');
});
