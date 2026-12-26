import { test } from 'node:test';
import assert from 'node:assert/strict';
import { consolePageTitle, routeBreadcrumb } from '../src/components/shell/routeBreadcrumbs';
import { alarmTabs } from '../src/features/alarms/alarmNavigation';
import { integrationTabsFor } from '../src/features/integrations/navigation';
import { reportTabs } from '../src/features/reports/reportNavigation';

test('new navigation tabs have matching breadcrumbs on direct links', () => {
  for (const [group, tabs] of [
    ['Alarms & Events', alarmTabs],
    ['Integrations', integrationTabsFor(['outputs.manage', 'deliveries.read'])],
    ['Reports', reportTabs(['reports.read', 'reports.schedule'])],
  ] as const) {
    for (const tab of tabs) assert.deepEqual(routeBreadcrumb(tab.path), { group, title: tab.label });
  }
  assert.deepEqual(routeBreadcrumb('/integrations'), { title: 'Integrations' });
  assert.deepEqual(routeBreadcrumb('/alarms'), { group: 'Operation', title: 'Alarms & Events' });
});

test('contextual routes retain their breadcrumbs outside the menu', () => {
  assert.deepEqual(alarmTabs.map(tab => tab.path), ['/alarms/active', '/alarms/rules']);
  assert.deepEqual(routeBreadcrumb('/alarms/history'), { group: 'Alarms & Events', title: 'Alarm History' });
  assert.deepEqual(routeBreadcrumb('/reports/schedules'), { group: 'Reports', title: 'Schedules' });
});

test('administration and existing detail routes retain their labels', () => {
  for (const [path, title] of [
    ['/administration/health', 'System Health'], ['/administration/settings', 'System Settings'],
    ['/administration/users', 'Users & Roles'], ['/administration/audit', 'Audit Log'],
    ['/administration/software-updates', 'Software Updates'],
  ]) assert.deepEqual(routeBreadcrumb(path), { group: 'Administration', title });
  assert.deepEqual(routeBreadcrumb('/dashboards/example/edit'), { group: 'Dashboard', title: 'Studio' });
  assert.deepEqual(routeBreadcrumb('/unknown'), { title: 'FactoriX' });
});

test('both planned Data Analyst links keep their original URLs and identify the selected tab', () => {
  assert.deepEqual(routeBreadcrumb('/analytics/workspace'), { group: 'Data Analyst', title: 'Analysis Workspace' });
  assert.deepEqual(routeBreadcrumb('/analytics/advanced'), { group: 'Data Analyst', title: 'Advanced Trends' });
});

test('browser titles use the current breadcrumb on deep links and trailing slashes', () => {
  assert.equal(consolePageTitle('/administration/users/'), 'Users & Roles · Administration · FactoriX');
  assert.equal(consolePageTitle('/dashboards/line-1/edit'), 'Studio · Dashboard · FactoriX');
  assert.equal(consolePageTitle('/edge/instances/line-1'), 'Edge Instances · Edge · FactoriX');
  assert.equal(consolePageTitle('/reports/generated'), 'Generated Reports · Reports · FactoriX');
  assert.equal(consolePageTitle('/unknown'), 'Page not found · FactoriX');
});
