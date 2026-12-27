import React from 'react';
import { renderToStaticMarkup as render } from 'react-dom/server.browser';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { PreviewSampleTable } from '../src/features/alarms/PreviewSampleTable';
import { jsonSamples, nextSample, tableSamples } from '../src/features/alarms/previewSamples';
import { ruleInitial } from '../src/features/alarms/ruleModel';

const base = Date.parse('2026-12-28T00:00:00.001Z');
const high = { ...ruleInitial(), condition: 'HIGH' as const, threshold: 80, clear_threshold: 70 };
const first = nextSample(high, base);
const second = nextSample(high, base, first);

test('operator table uses named controls and offers missing evidence', () => {
  const html = render(<PreviewSampleTable rule={high} rows={[first]} onChange={() => {}} />);
  for (const label of ['Sample time 1', 'Sample value 1', 'Sample quality 1', 'Sample freshness 1', 'Remove sample 1']) {
    assert.ok(html.includes(label));
  }
  assert.match(html, /datetime-local/);
  assert.match(html, /Add missing signal/);
  assert.match(html, /NO_DATA/);
});

test('conversion preserves local milliseconds and value types across rule conditions', () => {
  const rows = tableSamples([first, second], 'HIGH');
  assert.equal(rows[0].value, 81);
  assert.equal(rows[0].at, new Date(base).toISOString());
  assert.equal(rows[1].at, new Date(base + 1000).toISOString());
  assert.equal(tableSamples([{ ...first, value: '0012' }], 'STATE')[0].value, '0012');
  assert.equal(tableSamples([{ ...first, value: 'false' }], 'BOOLEAN')[0].value, false);
  assert.equal(tableSamples([{ ...first, value: '', quality: 'UNKNOWN', freshness: 'NO_DATA' }], 'HIGH')[0].value, null);
  assert.deepEqual(jsonSamples(JSON.stringify(rows)), rows);
});

test('reject duplicate times, unsafe numbers, empty and oversized data', () => {
  assert.throws(() => tableSamples([first, first], 'HIGH'), /later/);
  assert.throws(() => tableSamples([], 'HIGH'));
  assert.throws(() => tableSamples(Array(501).fill(first), 'HIGH'));
  for (const value of ['1e999', '0x16', 'NaN', '9007199254740993', ' ']) {
    assert.throws(() => tableSamples([{ ...first, value }], 'HIGH'));
  }
  assert.throws(() => jsonSamples('[{"value":9007199254740993}]'));
  assert.throws(() => jsonSamples('[]'));
});
