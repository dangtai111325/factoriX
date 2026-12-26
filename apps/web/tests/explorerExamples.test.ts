import assert from 'node:assert/strict';
import test from 'node:test';
import { activeApplication } from '../src/features/integrations/explorerApi';
import { curlExample, safeExample } from '../src/features/integrations/explorerExamples';

const key = {
  id: 'key-id', prefix: 'prefix', issued_at: '2026-12-01T00:00:00Z',
  expires_at: '2026-12-31T00:00:00Z', revoked_at: null, last_used_at: null,
};
const now = Date.parse('2026-12-26T00:00:00Z');

test('Explorer only offers enabled applications with a currently active key', () => {
  assert.equal(activeApplication({ enabled: true, credentials: [key] }, now), true);
  assert.equal(activeApplication({ enabled: false, credentials: [key] }, now), false);
  assert.equal(activeApplication({ enabled: true, credentials: [] }, now), false);
  assert.equal(activeApplication({ enabled: true, credentials: [{ ...key, revoked_at: '2026-12-25T00:00:00Z' }] }, now), false);
  assert.equal(activeApplication({ enabled: true, credentials: [{ ...key, expires_at: '2026-12-26T00:00:00Z' }] }, now), false);
  assert.equal(activeApplication({ enabled: true, credentials: [{ ...key, issued_at: 'invalid' }] }, now), false);
});

test('copied response examples remove values, identifiers and arbitrary text', () => {
  const result = safeExample({
    point_id: 'private-id', value: { secret: 'private-value' }, quality: 'GOOD',
    reason: 'private-reason', unexpected: 'private-extra', items: [{ name: 'private-name' }],
  });
  const json = JSON.stringify(result);
  assert.doesNotMatch(json, /private/);
  assert.match(json, /GOOD/);
  assert.match(json, /redacted/);
});

test('cURL examples use placeholders and an environment variable', () => {
  const get = curlExample({ method: 'GET', path: '/points/{point_id}/latest' }, 'https://example.test');
  assert.match(get, /REPLACE_POINT_ID/);
  assert.match(get, /\$FACTORIX_API_KEY/);
  const model = curlExample({ method: 'GET', path: '/models/{model_id}/schema' }, 'https://example.test');
  assert.match(model, /REPLACE_MODEL_ID/);
  const asset = curlExample({ method: 'GET', path: '/assets/{asset_id}' }, 'https://example.test');
  assert.match(asset, /REPLACE_ASSET_ID/);
  const post = curlExample({ method: 'POST', path: '/points/latest' }, 'https://example.test');
  assert.match(post, /point_ids/);
  assert.match(post, /REPLACE_POINT_ID/);
});
