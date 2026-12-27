import assert from 'node:assert/strict';
import test from 'node:test';
import { canAccessIntegrations, integrationTabs } from '../src/features/integrations/navigation';
import { endpoints, endpointPermitted, resolvePath, quoteShell } from '../src/features/integrations/explorerModel';

test('integration navigation is limited to administrators and has unique routes', () => {
  for (const role of [undefined, null, 'VIEWER', 'ENGINEER', 'OPERATOR', 'AUDITOR']) {
    assert.equal(canAccessIntegrations(role), false);
  }
  assert.equal(canAccessIntegrations(' administrator '), true);
  assert.deepEqual(integrationTabs.map(tab => tab.path), ['/integrations/explorer', '/integrations/applications']);
  assert.equal(new Set(integrationTabs.map(tab => tab.path)).size, integrationTabs.length);
});

test('endpoint browser lists only readable operations from the published schema', () => {
  const schema = { paths: {
    '/api/integration/v1/points/{point_id}/latest': { get: { parameters: [{ name: 'id', in: 'path', required: true }] }, delete: {} },
    '/api/integration/v1/points/latest': { post: {} },
    '/api/integration/v1/applications': { post: {}, patch: {} },
    '/api/integration/v1/history/query': { post: {} },
    '/api/integration/v1/history/aggregate/details': { post: {}, get: {} },
  } };
  assert.deepEqual(endpoints(schema).map(e => e.key).sort(), [
    'GET /points/{point_id}/latest', 'POST /history/query', 'POST /points/latest', 'POST /history/aggregate/details',
  ].sort());
  assert.equal(endpoints(schema).find(e => e.method === 'GET')?.parameters[0].name, 'id');
});

test('path substitution rejects empty and unsafe identifiers', () => {
  assert.equal(resolvePath('/points/{id}/latest', { id: 'a b' }), '/points/a%20b/latest');
  for (const id of ['', '..', '/', 'a?b', 'a#b', 'a\\b']) {
    assert.throws(() => resolvePath('/points/{id}/latest', { id }));
  }
  assert.equal(quoteShell("a'b"), "'a'\\''b'");
});

test('Explorer only enables routes covered by the selected application scope', () => {
  for (const path of ['/assets', '/assets/{asset_id}/relations', '/asset-types', '/origins', '/models',
    '/dashboards', '/points', '/points/{point_id}/history/availability', '/history/aggregate', '/system/health']) {
    assert.equal(endpointPermitted(path, []), false, path);
  }
  assert.equal(endpointPermitted('/assets/{asset_id}/points', ['assets.read']), false);
  assert.equal(endpointPermitted('/assets/{asset_id}/points', ['assets.read', 'signals.read']), true);
  assert.equal(endpointPermitted('/models/{model_id}/latest', ['models.read']), false);
  assert.equal(endpointPermitted('/system/health', ['assets.read', 'signals.read', 'monitoring.read']), false);
  assert.equal(endpointPermitted('/history/aggregate', ['history.read']), true);
  assert.equal(endpointPermitted('/history/aggregate/details', ['history.read']), true);
  assert.equal(endpointPermitted('/history/aggregate/details', ['signals.read']), false);
});
