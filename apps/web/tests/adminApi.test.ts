import assert from 'node:assert/strict';
import test from 'node:test';
import { auditPath, hasPermission } from '../src/features/administration/adminApi';

test('administration access requires an explicit permission', () => {
  const user = { admin_id: 'a', tenant_id: 't', login: 'u', email: '', locale: 'en', timezone: 'UTC', role: 'ADMINISTRATOR' };
  assert.equal(hasPermission(user, 'admin.users'), false);
  assert.equal(hasPermission({ ...user, permissions: ['audit.read'] }, 'audit.read'), true);
  assert.equal(hasPermission({ ...user, permissions: ['audit.read'] }, 'admin.users'), false);
});
test('audit search preserves filters and opaque cursor without embedding empty values', () => {
  const url = new URL(auditPath({ event_type: 'USER_UPDATED', actor_id: '', from_time: '2026-01-01T00:00:00Z' }, 'time|id'), 'https://local.invalid');
  assert.equal(url.searchParams.get('event_type'), 'USER_UPDATED');
  assert.equal(url.searchParams.get('cursor'), 'time|id');
  assert.equal(url.searchParams.has('actor_id'), false);
});

test('audit search preserves names, literals and opaque cursors separately', () => {
  const url = new URL(auditPath({ q: '  A&B_70% ', severity: 'WARN' }, 'time|id'), 'https://local.invalid');
  assert.equal(url.searchParams.get('q'), 'A&B_70%');
  assert.equal(url.searchParams.get('cursor'), 'time|id');
  assert.equal(url.searchParams.get('severity'), 'WARN');
});
