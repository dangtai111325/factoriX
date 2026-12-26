import { test } from 'node:test';
import assert from 'node:assert/strict';
import { reportTabs, canOpenReportSchedules } from '../src/features/reports/reportNavigation';

test('report navigation and direct schedule links use the same capabilities', () => {
  const read = ['reports.read', 'reports.download'];
  assert.deepEqual(reportTabs(read).map(t => t.path), ['/reports/library', '/reports/generated']);
  assert.equal(canOpenReportSchedules(read), false);
  const manage = [...read, 'reports.schedule'];
  assert.equal(canOpenReportSchedules(manage), true);
  assert.ok(reportTabs(manage).some(t => t.path === '/reports/schedules'));
  assert.deepEqual(reportTabs(['reports.schedule']), []);
  assert.equal(canOpenReportSchedules(['reports.schedule']), false);
});
