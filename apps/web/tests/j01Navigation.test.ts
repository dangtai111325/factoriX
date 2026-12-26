import { test } from 'node:test';
import assert from 'node:assert/strict';
import { canAccessIntegrations, integrationRouteCapability, integrationTabsFor } from '../src/features/integrations/navigation';
import { reportTabs, canOpenReportSchedules } from '../src/features/reports/reportNavigation';

test('integration management navigation is restricted to administrator and advertised features', () => {
  for (const role of ['ENGINEER', 'OPERATOR', 'VIEWER', 'AUDITOR', 'UNKNOWN']) assert.equal(canAccessIntegrations(role), false);
  assert.equal(canAccessIntegrations('ADMINISTRATOR'), true);
  assert.equal(integrationRouteCapability('/integrations/outputs'), 'outputs.manage');
  assert.equal(integrationRouteCapability('/integrations/deliveries'), 'deliveries.read');
  assert.ok(!integrationTabsFor([]).some(t => t.path === '/integrations/outputs'));
  assert.ok(integrationTabsFor(['outputs.manage']).some(t => t.path === '/integrations/outputs'));
});

test('read-only report users have no schedule navigation or direct schedule access', () => {
  const read = ['reports.read', 'reports.download'];
  assert.equal(canOpenReportSchedules(read), false);
  assert.ok(!reportTabs(read).some(t => t.path === '/reports/schedules'));
  assert.equal(canOpenReportSchedules([...read, 'reports.schedule']), true);
});
