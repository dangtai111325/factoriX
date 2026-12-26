import test from 'node:test';
import assert from 'node:assert/strict';
import { auditOnly, sessionDestination } from '../src/features/auth/loginDestination';

test('audit-only accounts start on their allowed route and never restore operational filters', () => {
  const permissions = ['auth.self', 'audit.read'];
  assert.equal(auditOnly(permissions), true);
  for (const path of [undefined, '/overview', '/collector/signals?factoryId=other', '/administration/audit-other']) {
    assert.equal(sessionDestination(permissions, path), '/administration/audit');
  }
  assert.equal(sessionDestination(permissions, '/administration/audit?outcome=FAILED'), '/administration/audit?outcome=FAILED');
});

test('audit access for administrators does not restrict normal navigation', () => {
  for (const permissions of [['audit.read', 'metadata.read'], ['metadata.read']]) {
    assert.equal(auditOnly(permissions), false);
    assert.equal(sessionDestination(permissions, '/collector/signals'), '/collector/signals');
    assert.equal(sessionDestination(permissions, '//outside.example'), '/overview');
  }
});
