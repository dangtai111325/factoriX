import type { Condition } from './alarmApi';
import type { RuleInput } from './ruleModel';

export const previewQualities = ['GOOD', 'UNCERTAIN', 'BAD', 'STALE', 'UNKNOWN'] as const;
export const previewFreshness = ['FRESH', 'DELAYED', 'STALE', 'UNKNOWN', 'NO_DATA'] as const;
export type SampleRow = {
  at: string;
  value: string;
  quality: typeof previewQualities[number];
  freshness: typeof previewFreshness[number];
};
export const maxSamples = 500;
export const numericCondition = (condition: Condition) => ['HIGH', 'HIGH_HIGH', 'LOW', 'LOW_LOW'].includes(condition);

function localTime(ms: number) {
  return new Date(ms - new Date(ms).getTimezoneOffset() * 60_000).toISOString().slice(0, -1);
}

export function nextSample(rule: RuleInput, now: number, last?: SampleRow): SampleRow {
  const previous = last && Date.parse(last.at);
  const at = localTime(typeof previous === 'number' && Number.isFinite(previous) ? previous + 1000 : now);
  if (last) return { ...last, at };
  const condition = rule.condition;
  let value = '';
  if (numericCondition(condition) && typeof rule.threshold === 'number') {
    value = String(rule.threshold + (condition.startsWith('HIGH') ? 1 : -1));
  } else if (condition === 'BOOLEAN' || condition === 'STATE') value = String(rule.threshold ?? '');
  else if (condition === 'EDGE_OFFLINE' || condition === 'CONNECTION_LOST') value = 'OFFLINE';
  const quality = condition === 'BAD_QUALITY' || condition === 'MODEL_INVALID' ? 'BAD' : 'GOOD';
  return { at, value, quality, freshness: condition === 'STALE' ? 'STALE' : 'FRESH' };
}

function sampleValue(value: string, condition: Condition, index: number) {
  if (value === '') return null;
  if (condition === 'BOOLEAN') {
    if (value !== 'true' && value !== 'false') throw new Error('Row ' + index + ' needs a Boolean value.');
    return value === 'true';
  }
  if (!numericCondition(condition)) return value;
  const number = Number(value);
  if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?$/.test(value.trim()) ||
    !Number.isFinite(number) || (Number.isInteger(number) && !Number.isSafeInteger(number))) {
    throw new Error('Enter a finite, safely representable number in row ' + index + ' or leave it blank for no value.');
  }
  return number;
}

export function tableSamples(rows: SampleRow[], condition: Condition) {
  if (!rows.length || rows.length > maxSamples) throw new Error('Enter 1 to 500 test samples.');
  let previous = -Infinity;
  return rows.map((row, i) => {
    const at = Date.parse(row.at);
    if (!Number.isFinite(at)) throw new Error('Enter a local time in row ' + (i + 1) + '.');
    if (at <= previous) throw new Error('Row ' + (i + 1) + ' must be later than the previous sample.');
    previous = at;
    return { ...row, at: new Date(at).toISOString(), value: sampleValue(row.value, condition, i + 1) };
  });
}

export function jsonSamples(raw: string) {
  const parsed: unknown = JSON.parse(raw);
  if (!Array.isArray(parsed) || parsed.length < 1 || parsed.length > maxSamples) {
    throw new Error('Enter a JSON array of 1 to 500 samples.');
  }
  if (parsed.some(row => typeof row?.value === 'number' &&
      (!Number.isFinite(row.value) || (Number.isInteger(row.value) && !Number.isSafeInteger(row.value))))) {
    throw new Error('A numeric value cannot be represented safely in this browser.');
  }
  return parsed;
}
