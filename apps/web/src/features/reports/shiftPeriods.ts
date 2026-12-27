import type { ShiftPeriod } from './reportTypes';

type Bounds = [start: number, end: number];
export type ShiftProblem = { row: number; field: 'name' | 'times'; message: string };
export type SiteZone = { id: string; timezone?: string };
const MINUTES = 1440;
const clock = (minute: number) => String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0');

function minute(value: string) {
  if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(value)) return null;
  return Number(value.slice(0, 2)) * 60 + Number(value.slice(3));
}

/** Match the service's repeating half-open wall clock intervals. The API
 * additionally validates a real calendar date for DST gaps and repeated hours. */
function intervals(period: ShiftPeriod): Bounds[] {
  const start = minute(period.start_local);
  const end = minute(period.end_local);
  if (start == null || end == null || end === start) return [];
  if (end > start) return [[start, end]];
  return end === 0 ? [[start, MINUTES]] : [[start, MINUTES], [0, end]];
}

export function shiftProblems(periods: ShiftPeriod[]): ShiftProblem[] {
  const problems: ShiftProblem[] = [];
  const ranges = periods.map(intervals);
  const names = periods.map(p => p.name.trim().toLowerCase());
  for (let a = 0; a < periods.length; a++) {
    if (!names[a]) problems.push({ row: a, field: 'name', message: 'Enter a period name.' });
    if (!ranges[a].length) {
      problems.push({ row: a, field: 'times', message: 'Enter different start and end times.' });
    }
    for (let b = 0; b < a; b++) {
      if (names[a] && names[a] === names[b]) {
        for (const row of [a, b]) problems.push({ row, field: 'name',
          message: 'Periods ' + (b + 1) + ' and ' + (a + 1) + ' need different names.' });
      }
      const overlaps: string[] = [];
      for (const [x, y] of ranges[a]) {
        for (const [u, v] of ranges[b]) {
          const start = Math.max(x, u), end = Math.min(y, v);
          if (start < end) overlaps.push(clock(start) + '–' + clock(end));
        }
      }
      if (overlaps.length) {
        const message = 'Periods ' + (b + 1) + ' and ' + (a + 1) + ' overlap at ' + overlaps.join(' and ') + ' local time.';
        for (const row of [a, b]) problems.push({ row, field: 'times', message });
      }
    }
  }
  return problems;
}

export function nextAvailablePeriod(periods: ShiftPeriod[]): ShiftPeriod | null {
  if (periods.length >= 24) return null;
  const busy = new Uint8Array(MINUTES);
  for (const period of periods) {
    const slots = intervals(period);
    if (!slots.length) return null;
    for (const [start, end] of slots) busy.fill(1, start, end);
  }
  const from = minute(periods[periods.length - 1]?.end_local || '') ?? 0;
  for (let delta = 0; delta < MINUTES; delta++) {
    const start = (from + delta) % MINUTES;
    if (busy[start]) continue;
    let end = start;
    while (end - start < 480 && !busy[end % MINUTES]) end++;
    return { name: '', start_local: clock(start), end_local: clock(end % MINUTES) };
  }
  return null;
}

export function validZone(zone?: string | null): zone is string {
  if (!zone || zone.length > 80 || zone.startsWith('+') || zone.startsWith('-')) return false;
  try {
    new Intl.DateTimeFormat('en', { timeZone: zone });
    return true;
  } catch { return false; }
}

export function suggestedSiteZone(sites: SiteZone[], siteId?: string, allowCommon = false) {
  if (!siteId && !allowCommon) return null;
  const scoped = siteId ? sites.filter(s => s.id === siteId) : sites;
  const first = scoped[0]?.timezone;
  return validZone(first) && scoped.every(s => s.timezone === first) ? first : null;
}

export function localStamp(iso: string, zone: string) {
  const date = new Date(iso);
  if (!Number.isFinite(+date) || !validZone(zone)) return '';
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: zone, hourCycle: 'h23', timeZoneName: 'shortOffset',
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  }).formatToParts(date);
  const get = (type: string) => parts.find(p => p.type === type)?.value || '';
  return get('year') + '-' + get('month') + '-' + get('day') + ' ' + get('hour') + ':' + get('minute') + ' ' +
    get('timeZoneName').replace('GMT', 'UTC');
}

export function productionDate(instant: string, zone: string, explicit: string | null) {
  return explicit ?? localStamp(instant, zone).slice(0, 10);
}
