import React from 'react';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { renderToStaticMarkup as render } from 'react-dom/server.browser';
import { CalculationEvidence, sampleAge } from '../src/features/dataSources/CalculationEvidence';
import type { CalculationObservation, Evidence } from '../src/features/dataSources/api';

const observed: CalculationObservation = {
  point_id: 'source-id', label: 'Power', origin_label: 'Origin', asset_path: ['Group', 'Main unit'], key: 'power_kw',
  unit: 'kW', availability: 'PRESENT', quality: 'GOOD', sample_at: '2026-12-27T17:00:00Z', received_time_used: false,
};
const item: NonNullable<Evidence['calculation']> = {
  evidence: 'COALESCE_METADATA', evaluated_at: '2026-12-27T17:00:01Z', site_timezone: 'Asia/Ho_Chi_Minh',
  display_expression: 'coalesce([Origin · Main unit · Power], 0)', expression: 'coalesce({{sig:source-id}}, 0)',
  evaluation_id: 'evaluation-id', schema_revision: 14, observations: [observed],
  decisions: {calls: 1, fallbacks: 0, unresolved: 0},
};

test('formula names, local production date, UTC and actual zero precede raw identifiers', () => {
  const html = render(<CalculationEvidence item={item} latest={{value_json: 0, quality: 'GOOD'}} />);
  assert.match(html, /28 Dec 2026, 00:00:01 · Asia\/Ho_Chi_Minh/);
  assert.match(html, /2026-12-27 17:00:01.000 UTC/);
  assert.match(html, /Result · 0 · GOOD/);
  assert.match(html, /Formula revision 14/);
  assert.match(html, /Origin › Group › Main unit › Power/);
  assert.ok(html.indexOf('Origin · Main unit · Power') < html.indexOf('source-id'));
  assert.match(html, /No coalesce fallback used/);
  assert.match(html, /1.0 s old/);
});

test('fallback and held value are separate, no substitute is shown as a verified process value', () => {
  const fallback = render(<CalculationEvidence item={{...item,
    decisions: { calls: 1, fallbacks: 1, unresolved: 0 },
    observations: [{...observed, quality: 'NO_DATA', sample_at: null, availability: 'MISSING'}],
  }} latest={{value_json: null, quality: 'NO_DATA'}} />);
  assert.match(fallback, /Fallback used in 1 of 1/);
  assert.match(fallback, /No sample available/);
  assert.match(fallback, /Result · Unavailable · NO_DATA/);
  const stale = render(<CalculationEvidence item={{...item, observations: [{...observed,
    quality: 'STALE', sample_at: '2026-12-27T16:55:01Z'}]}} latest={null} />);
  assert.match(stale, /No coalesce fallback used/);
  assert.match(stale, /Previous value retained/);
  assert.match(stale, /5 min 0 s old/);
});

test('legacy evidence, invalid timezone, absent timestamps and clock skew retain explicit uncertainty', () => {
  const legacy = render(<CalculationEvidence item={{evidence: 'OUTPUT_ONLY', evaluated_at: item.evaluated_at,
    site_timezone: 'Invalid/Zone'}} latest={null} />);
  assert.match(legacy, /cannot be verified/);
  assert.match(legacy, /2026-12-27 17:00:01.000 UTC/);
  assert.doesNotMatch(legacy, /No coalesce fallback used|Invalid Date|Invalid\/Zone/);
  assert.equal(sampleAge(null, item.evaluated_at), 'Age unknown');
  assert.match(sampleAge('2026-12-27T17:00:03Z', item.evaluated_at), /Check clocks/);
});

test('real and fallback zeros remain distinguishable even when the result is stale', () => {
  const latest = { value_json: 0, quality: 'GOOD', freshness: 'STALE' };
  const fallback = render(<CalculationEvidence item={{
    ...item, decisions: { calls: 1, fallbacks: 1, unresolved: 0 },
    observations: [{ ...observed, availability: 'NULL', received_time_used: true }],
  }} latest={latest} />);
  const measured = render(<CalculationEvidence item={item} latest={latest} />);
  for (const html of [measured, fallback]) {
    assert.match(html, /Result · 0 · GOOD/);
    assert.match(html, /This result is stale/);
    assert.match(html, /retained for this evaluation/);
    assert.doesNotMatch(html, /Previous calculations/);
  }
  assert.match(fallback, /Fallback used in 1 of 1/);
  assert.match(fallback, /Sample was null/);
  assert.match(fallback, /Time since receipt · 1.0 s old/);
  assert.match(measured, /No coalesce fallback used/);
  assert.doesNotMatch(measured, /Time since receipt/);
});

test('an unresolved call cannot be presented as an ordinary successful first input', () => {
  const html = render(<CalculationEvidence item={{ ...item,
    decisions: { calls: 2, fallbacks: 0, unresolved: 1 },
    observations: [{ ...observed, availability: 'MISSING', quality: 'NO_DATA' }],
  }} latest={null} />);
  assert.match(html, /1 of 2 coalesce calls returned no value/);
  assert.doesNotMatch(html, /No coalesce fallback used/);
});

test('historical decisions have their own times, zero verdict and input age', () => {
  const html = render(<CalculationEvidence item={{ ...item, recent: [{
    evidence: 'COALESCE_METADATA', evaluated_at: '2026-12-27T17:00:00Z', evaluation_id: 'previous',
    schema_revision: 14, zero: true, decisions: {calls: 1, fallbacks: 1, unresolved: 0},
    observations: [{...observed, quality: 'STALE', sample_at: '2026-12-27T16:59:50Z'}],
  }] }} latest={{ value_json: 8 }} />);
  for (const text of ['Previous calculations (1)', 'Result · 8', 'Result was zero', 'No coalesce fallback used',
    'Fallback used in 1 of 1', '10.0 s old', 'Evaluation ID · previous']) assert.ok(html.includes(text), text);
});
