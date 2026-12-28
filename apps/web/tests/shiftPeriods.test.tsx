import React from 'react';
import { strict as assert } from 'node:assert';
import test from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server.browser';
import { ProductionWindow } from '../src/features/reports/ProductionWindow';
import { localStamp, productionDate, suggestedSiteZone, shiftProblems, nextAvailablePeriod, validZone } from '../src/features/reports/shiftPeriods';

const siteZone = 'Asia/Ho_Chi_Minh';
const instant = '2026-12-27T17:00:01Z';

test('Production date follows the site midnight until a specific date has been selected', () => {
  assert.equal(productionDate(instant, siteZone, null), '2026-12-28');
  assert.equal(productionDate(instant, 'UTC', null), '2026-12-27');
  assert.equal(productionDate(instant, siteZone, '2026-12-27'), '2026-12-27');
  assert.equal(validZone('Invalid/Zone'), false);
  assert.equal(validZone('+07:00'), false);
  assert.equal(localStamp('invalid', siteZone), '');
  const sites = [{ id: 'sg', timezone: siteZone }, { id: 'kr', timezone: 'Asia/Seoul' }];
  assert.equal(suggestedSiteZone(sites, 'sg'), siteZone);
  assert.equal(suggestedSiteZone(sites, 'missing'), null);
  assert.equal(suggestedSiteZone(sites, undefined, true), null);
  assert.equal(suggestedSiteZone(sites.slice(0, 1), undefined, true), siteZone);
  assert.equal(suggestedSiteZone(sites.slice(0, 1)), null);
});

test('Production windows show both dates across midnight and retain UTC for cross-site comparisons', () => {
  const html = renderToStaticMarkup(<ProductionWindow name="Night" range={{
    timezone: siteZone, from: '2026-12-27T15:00:00+00:00', to: '2026-12-27T23:00:00+00:00',
  }} />);
  for (const text of ['Night', '2026-12-27 22:00 UTC+7', '2026-12-28 06:00 UTC+7',
    '2026-12-27 15:00:00 UTC', '2026-12-27 23:00:00 UTC']) assert.ok(html.includes(text), html);
  assert.equal(localStamp('2026-11-01T05:30:00Z', 'America/New_York'), '2026-11-01 01:30 UTC-4');
  assert.equal(localStamp('2026-11-01T06:30:00Z', 'America/New_York'), '2026-11-01 01:30 UTC-5');
});

const period = (name: string, start_local: string, end_local: string) => ({ name, start_local, end_local });
const night = period('Night', '22:00', '06:00');
const day = period('Day', '06:00', '14:00');
const evening = period('Evening', '14:00', '22:00');

test('Period validation identifies both conflicting rows and precise wall-clock ranges', () => {
  const issues = shiftProblems([night, period('Early', '00:00', '08:00')]);
  assert.deepEqual(issues.map(i => i.row).sort(), [0, 1]);
  assert.ok(issues.every(i => i.field === 'times' && i.message.includes('00:00–06:00')));
  const double = shiftProblems([night, period('Overlap', '23:00', '01:00')]);
  assert.ok(double.every(i => i.message.includes('23:00–24:00') && i.message.includes('00:00–01:00')));
  const duplicate = shiftProblems([night, { ...day, name: ' NIGHT ' }]);
  assert.equal(duplicate.length, 2);
  assert.ok(duplicate.every(i => i.field === 'name'));
  assert.deepEqual(shiftProblems([night, day, evening]), []);
  assert.equal(shiftProblems([period('', '12:00', '12:00')]).length, 2);
  assert.equal(shiftProblems([period('A', '', '08:00')])[0]?.field, 'times');
});

test('Add period finds a free slot, handles wraparound and stops when no minute remains', () => {
  assert.deepEqual(nextAvailablePeriod([night]), { ...day, name: '' });
  assert.deepEqual(nextAvailablePeriod([night, day]), { ...evening, name: '' });
  assert.deepEqual(nextAvailablePeriod([day, evening]), { ...night, name: '' });
  assert.equal(nextAvailablePeriod([night, day, evening]), null);
  assert.deepEqual(nextAvailablePeriod([period('A', '00:00', '23:59')]), period('', '23:59', '00:00'));
  assert.equal(nextAvailablePeriod([period('A', '00:00', '')]), null);
  assert.equal(nextAvailablePeriod(Array(24).fill(night)), null);
});
