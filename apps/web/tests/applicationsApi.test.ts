import assert from 'node:assert/strict';
import test from 'node:test';
import {
  changeScope, createApplication, expiryUtc, grantIdentity, issueKey, listApplications, revokeKey, searchGrants,
  removesAccess, listExternalExports, setEnabled, setExternalExport, listAssetExports, setAssetExport, type Application, type Credential, type Grant,
} from '../src/features/integrations/applicationsApi';

const source: Grant = {
  origin_id: 'origin-1', origin_tenant_id: 'tenant-1', origin_epoch: 1,
  source_kind: 'signal', source_id: 'signal-1', field_path: null, field_id: null, include_descendants: false,
};

test('source selection remains distinct across origins, epochs and field replacements', () => {
  for (const change of [{ origin_id: 'origin-2' }, { origin_epoch: 2 }, { origin_tenant_id: 'tenant-2' },
    { field_id: 'new-id' }, { field_path: 'other/path' }]) {
    assert.notEqual(grantIdentity({ ...source, ...change }), grantIdentity(source));
  }
  assert.equal(grantIdentity({ ...source }), grantIdentity(source));
});

test('key expiry uses UTC and must be in the future', () => {
  const now = Date.parse('2026-12-24T09:00:00Z');
  assert.equal(expiryUtc('2026-12-24T09:01', now), '2026-12-24T09:01:00.000Z');
  for (const value of ['', 'invalid', '2026-12-24T09:00', '2026-12-24T08:59']) {
    assert.equal(expiryUtc(value, now), null);
  }
});

test('management requests carry CSRF, never send keys, and compare scope revisions', async t => {
  const requests: Array<[string, string, unknown]> = [];
  const fetchMock = t.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    assert.equal(init.cache, 'no-store');
    assert.equal(init.credentials, 'same-origin');
    const headers = new Headers(init.headers);
    assert.equal(headers.has('authorization'), false);
    if (init.method !== 'GET') assert.equal(headers.get('X-CSRF-Token'), 'session-test');
    requests.push([init.method!, path, init.body && JSON.parse(String(init.body))]);
    return Response.json({ items: [] });
  });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: { cookie: 'fx_csrf=session-test' } });
  t.after(() => {
    Reflect.deleteProperty(globalThis, 'document');
    fetchMock.mock.restore();
  });
  const scope = { permissions: ['values.read'], grants: [source] };
  const expires_at = '2027-01-01T00:00:00Z';
  const key: Credential = {
    id: 'key', prefix: 'prefix', expires_at, issued_at: '2026-12-25T00:00:00Z',
    revoked_at: null, last_used_at: null,
  };
  const app: Application = {
    id: 'app', name: 'MES', description: '', enabled: true, scope_revision: 3, scope, credentials: [key],
  };
  const signal = new AbortController().signal;
  await listApplications(signal);
  await searchGrants('x & y', signal);
  await createApplication({ name: app.name, description: '', scope, expires_at });
  await changeScope(app, scope);
  await setEnabled(app, false);
  await issueKey(app, expires_at);
  await issueKey(app, expires_at, key);
  await revokeKey(app, key);
  const base = '/api/v1/integrations';
  const path = base + '/applications';
  assert.deepEqual(requests, [
    ['GET', path, undefined],
    ['GET', base + '/grants?q=x+%26+y&limit=50&kind=signal', undefined],
    ['POST', path, { name: 'MES', description: '', scope, expires_at }],
    ['PUT', path + '/app/scope', { scope, scope_revision: 3 }],
    ['PUT', path + '/app/enabled', { enabled: false, scope_revision: 3 }],
    ['POST', path + '/app/keys', { expires_at }],
    ['POST', path + '/app/keys/key/rotate', { expires_at }],
    ['POST', path + '/app/keys/key/revoke', {}],
  ]);
});

test('external sharing is opt-in per signal, bound to the confirmed Center and policy', async t => {
  const item = {
    signal_id: 'signal-1', label: 'Motor temperature', path: 'Line / Motor', enabled: false,
    peer_installation_id: 'center-1', origin_epoch: 3, policy_revision: 5,
  };
  const path = '/api/v1/integrations/external-exports';
  const calls: Array<[string, string, unknown]> = [];
  const mock = t.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    calls.push([init.method!, url, init.body && JSON.parse(String(init.body))]);
    if (init.method === 'GET') return Response.json({ items: [item] });
    assert.equal(new Headers(init.headers).get('X-CSRF-Token'), 'session-test');
    return Response.json({ ...item, enabled: JSON.parse(String(init.body)).enabled, catalog_revision: 9 });
  });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: { cookie: 'fx_csrf=session-test' } });
  t.after(() => {
    Reflect.deleteProperty(globalThis, 'document');
    mock.mock.restore();
  });
  const { items } = await listExternalExports('motor & line', new AbortController().signal);
  assert.equal(items[0].enabled, false);
  assert.equal(calls.length, 1);
  const result = await setExternalExport(items[0], true);
  assert.equal(result.catalog_revision, 9);
  assert.deepEqual(calls, [
    ['GET', path + '?q=motor+%26+line&limit=50', undefined],
    ['PUT', path + '/signal-1', {
      enabled: true, peer_installation_id: 'center-1', origin_epoch: 3, policy_revision: 5,
    }],
  ]);
  assert.equal((await setExternalExport({ ...item, enabled: true }, false)).enabled, false);
  assert.deepEqual(calls[2][2], { enabled: false, peer_installation_id: 'center-1', origin_epoch: 3, policy_revision: 5 });
  await assert.rejects(setExternalExport({ ...item, peer_installation_id: 'center-2' }, true));
});

test('asset sharing is separately confirmed and bound to the exact asset policy', async t => {
  const item = {
    asset_id: 'asset-1', label: 'Line', path: 'Site / Line', enabled: false,
    peer_installation_id: 'center-1', origin_epoch: 3, policy_revision: 5,
  };
  const calls: Array<[string, string, unknown]> = [];
  const mock = t.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    calls.push([init.method!, url, init.body && JSON.parse(String(init.body))]);
    if (init.method === 'GET') return Response.json({ items: [item] });
    return Response.json({ ...item, enabled: JSON.parse(String(init.body)).enabled, catalog_revision: 9 });
  });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: { cookie: 'fx_csrf=session-test' } });
  t.after(() => { Reflect.deleteProperty(globalThis, 'document'); mock.mock.restore(); });
  const { items } = await listAssetExports('line', new AbortController().signal);
  assert.equal(calls.length, 1);
  assert.equal((await setAssetExport(items[0], true)).enabled, true);
  const path = '/api/v1/integrations/external-exports/assets';
  assert.deepEqual(calls, [
    ['GET', path + '?q=line&limit=50', undefined],
    ['PUT', path + '/asset-1', { enabled: true, peer_installation_id: 'center-1', origin_epoch: 3, policy_revision: 5 }],
  ]);
  await assert.rejects(setAssetExport({ ...item, peer_installation_id: 'center-2' }, true));
});

test('scope removal includes narrowed descendants and permissions', () => {
  const previous = { grants: [{ ...source, include_descendants: true }], permissions: ['values.read'] };
  assert.equal(removesAccess(previous, previous), false);
  assert.equal(removesAccess(previous, { ...previous, grants: [source] }), true);
  assert.equal(removesAccess(previous, { ...previous, grants: [] }), true);
  assert.equal(removesAccess(previous, { ...previous, permissions: [] }), true);
});
