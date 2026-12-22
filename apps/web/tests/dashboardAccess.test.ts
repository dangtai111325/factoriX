import assert from 'node:assert/strict';
import test from 'node:test';
import { canWriteDashboard, dashboardActions } from '../src/features/dashboard/access';

test('only local, interactive dashboards allow an explicit writer to edit', () => {
  const writer = ['dashboard.read', 'dashboard.write'];
  assert.equal(canWriteDashboard(undefined), false);
  assert.equal(canWriteDashboard(['dashboard.read', 'config.write']), false);
  assert.equal(canWriteDashboard(writer), true);
  assert.equal(canWriteDashboard(writer, true), false);
  assert.equal(canWriteDashboard(writer, false, true), false);
});

test('read-only cards keep export and open, hiding new actions by default', () => {
  const items = ['open', 'edit', 'dup', 'export', 'exportRoles', 'tpl', 'delete', 'future'].map(key => ({ key }));
  assert.deepEqual(dashboardActions(items, false).map(item => item.key), ['open', 'export', 'exportRoles']);
  assert.deepEqual(dashboardActions(items, true), items);
});
