import assert from 'node:assert/strict';
import test from 'node:test';
import { deliveryOutcome, matchingOutputSource, outputEndpointValid, outputPolicy, outputScope } from '../src/features/integrations/outputsApi';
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

test('delivery settings cannot leak across transport and trigger changes', () => {
  assert.deepEqual(outputPolicy('mqtt', 'periodic', 0, '5'), { qos: 0 });
  assert.deepEqual(outputPolicy('mqtt', 'change', 1, '0.5'), { qos: 1, deadband: 0.5 });
  assert.deepEqual(outputPolicy('webhook', 'change', 0, ''), {});
  assert.deepEqual(outputPolicy('webhook', 'change', 1, '2'), { deadband: 2 });
  for (const trigger of ['alarm', 'report'] as const) {
    assert.deepEqual(outputPolicy('mqtt', trigger, 0, '5'), { qos: 1 });
    assert.deepEqual(outputPolicy('webhook', trigger, 0, '5'), {});
  }
  for (const threshold of ['0', '-1', '1e500', 'NaN']) {
    assert.throws(() => outputPolicy('mqtt', 'change', 1, threshold), RangeError);
  }
});

test('a successful send is labelled with the available acknowledgement', () => {
  assert.equal(deliveryOutcome({ kind: 'mqtt', qos: 0 }), 'Best effort · no acknowledgement');
  assert.equal(deliveryOutcome({ kind: 'mqtt', qos: 1 }), 'Broker acknowledged');
  assert.equal(deliveryOutcome({ kind: 'webhook' }), 'Receiver accepted');
});

test('deep-linked outputs require one eligible exact point and never fall back to a label', () => {
  const point = { kind: 'model_field', pointId: 'point' } as const;
  const grant = { origin_id: 'origin', origin_tenant_id: null, origin_epoch: null, source_kind: 'model_field',
    source_id: 'model', field_path: 'v', field_id: 'field', include_descendants: false };
  const item = { grant, point_id: 'point', label: 'Power', path: 'Line', origin_name: 'Edge', permissions: ['values.read'] };
  assert.equal(matchingOutputSource(point, [item]), item);
  for (const items of [[], [item, item], [{ ...item, point_id: 'other' }], [{ ...item, permissions: [] }],
    [{ ...item, grant: { ...grant, source_kind: 'signal' } }]]) {
    assert.equal(matchingOutputSource(point, items), null);
  }
});
