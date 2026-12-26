import { test } from 'node:test';
import assert from 'node:assert/strict';
import { reportTabs, canOpenReportSchedules } from '../src/features/reports/reportNavigation';

test('schedule access is separate from the two report menu entries', () => {
  const read = ['reports.read', 'reports.download'];
  assert.deepEqual(reportTabs(read).map(t => t.path), ['/reports/library', '/reports/generated']);
  assert.equal(canOpenReportSchedules(read), false);
  const manage = [...read, 'reports.schedule'];
  assert.equal(canOpenReportSchedules(manage), true);
  assert.deepEqual(reportTabs(manage), reportTabs(read));
  assert.deepEqual(reportTabs(['reports.schedule']), []);
  assert.equal(canOpenReportSchedules(['reports.schedule']), false);
});
