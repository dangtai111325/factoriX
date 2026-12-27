import assert from 'node:assert/strict';
import test from 'node:test';
import { configureDisplay, displayLocale, displayTimeZone, displayTimestamp, displayNumber, offsetLabel, fromDisplayInput } from '../src/lib/displayFormat';
import { formatCurrentSignalValue, formatValue } from '../src/lib/format';
import { formatClock, formatNumber, toLocalInput } from '../src/pages/historian/historianModel';

test('account number and timezone preferences affect the UI without rewriting source values', () => {
  try {
    const instant = Date.parse('2026-12-27T17:00:00.000Z');
    configureDisplay({ locale: 'vi_VN', timezone: 'Asia/Ho_Chi_Minh' });
    assert.equal(displayNumber(1234.56), '1.234,56');
    assert.equal(formatNumber(1234.5), '1.234,5');
    assert.equal(formatCurrentSignalValue(1234.5, 'GOOD'), '1.234,5');
    assert.equal(formatValue(1234.5), '1234.5');
    assert.equal(formatCurrentSignalValue('9007199254740993', 'GOOD'), '9007199254740993');
    assert.equal(formatClock(instant), '00:00:00');
    assert.equal(displayTimestamp(instant + 12), '2026-12-28 00:00:00.012');
    assert.equal(offsetLabel(instant), 'UTC+07:00');
    assert.equal(fromDisplayInput(toLocalInput(instant)), instant);
    assert.equal(fromDisplayInput('2026-02-31T12:00'), null);
    assert.equal(fromDisplayInput('2026-12-27T00:00Z'), null);
    assert.notEqual(formatNumber(0.00000001234), '0');
    configureDisplay({ locale: 'en-US', timezone: 'UTC' });
    assert.equal(formatNumber(1234.5), '1,234.5');
    assert.equal(displayTimestamp(instant, false), '2026-12-27 17:00:00');
    assert.equal(displayTimestamp('invalid'), '—');
  } finally { configureDisplay(); }
});

test('custom ranges reject missing or ambiguous DST times and invalid profile falls back to browser', () => {
  try {
    configureDisplay({ timezone: 'America/New_York' });
    assert.equal(fromDisplayInput('2026-03-08T02:30:00'), null);
    assert.equal(fromDisplayInput('2026-11-01T01:30:00'), null);
    assert.equal(fromDisplayInput('2026-11-01T03:00:00'), Date.parse('2026-11-01T08:00Z'));
    assert.equal(offsetLabel(Date.parse('2026-06-30T12:00Z')), 'UTC-04:00');
    assert.equal(offsetLabel(Date.parse('2026-12-30T12:00Z')), 'UTC-05:00');
    configureDisplay({ locale: 'not_a_locale_1234_?', timezone: 'Invalid/Place' });
    assert.equal(displayLocale(), Intl.NumberFormat().resolvedOptions().locale);
    assert.equal(displayTimeZone(), Intl.DateTimeFormat().resolvedOptions().timeZone);
  } finally { configureDisplay(); }
});
