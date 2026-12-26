import { test } from 'node:test';
import assert from 'node:assert/strict';
import { incidentHistoryUrl } from '../src/features/alarms/alarmNavigation';

test('incident history uses the serving token and original activation window', () => {
  const url = incidentHistoryUrl({ historian_token: 'serving-point', source_kind: 'signal',
    activated_at: '2026-12-26T10:00:00Z' });
  assert.ok(url);
  const parsed = new URL(url, 'https://fixture.invalid');
  assert.equal(parsed.pathname, '/historian/historian');
  assert.equal(parsed.searchParams.get('source_id'), 'serving-point');
  assert.equal(parsed.searchParams.get('from'), '2026-12-26T09:45:00.000Z');
  assert.equal(parsed.searchParams.get('to'), '2026-12-26T10:15:00.000Z');
  assert.equal(parsed.searchParams.get('live'), '0');
});

test('model field token is preserved and missing evidence has no history link', () => {
  const item = { historian_token: 'mod:serving-model:a/b', source_kind: 'model_field' as const,
    activated_at: '2026-12-26T10:00:00Z' };
  assert.equal(new URL(incidentHistoryUrl(item)!, 'https://fixture.invalid').searchParams.get('source_id'), item.historian_token);
  assert.equal(incidentHistoryUrl({ ...item, historian_token: null }), null);
  assert.equal(incidentHistoryUrl({ ...item, activated_at: 'invalid' }), null);
  assert.equal(incidentHistoryUrl({ ...item, source_kind: 'edge' }), null);
});
