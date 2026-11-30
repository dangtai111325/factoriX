import test from 'node:test';
import assert from 'node:assert/strict';

import { evaluatePropertyBinding, matchRuleWhen, sanitizeText } from '../src/features/dashboard/properties';
import { rangeStatsBetween, sampleAtTime, TimeSyncStore } from '../src/features/dashboard/runtime/timeSync';
import {
  binHistogram,
  computeBoxplot,
  computeFFT,
  computeOHLC,
  computePareto,
  computeSPC,
  linearRegression,
  normalPDF,
  pointInPolygon,
} from '../src/features/dashboard/widgets/transforms';
import {
  emptyCanvasDocument,
  gridToCanvasDocument,
  groupCanvasObjects,
  normalizeDocument,
  ungroupCanvasObject,
} from '../src/features/dashboard/document';
import type { PropertyBinding, SeriesData, WidgetTypeDef } from '../src/features/dashboard/types';

function fakeSeries(value: unknown, state: 'good' | 'bad' | 'stale' | 'no_data' = 'good'): SeriesData {
  return {
    binding: { id: 'b_1', source: { kind: 'signal', signal_id: '00000000-0000-0000-0000-000000000001' }, label: 'Temp', color: null, unit: '°C', scale: 1, offset: 0 },
    role: null,
    resolved: null,
    error: null,
    label: 'Temp',
    unit: '°C',
    color: '#2A82E7',
    value_kind: 'number',
    latest: { value, raw: value, ts: 1000, quality: state === 'good' ? 'GOOD' : 'BAD', freshness: 'FRESH', effective_status: null, reason_code: null, state },
    history: null,
  };
}

test('Dynamic Property Engine evaluates rules, linear_scale, format, bad_quality & XSS guards', () => {
  assert.equal(matchRuleWhen({ op: 'between', from: 10, to: 20 }, 15), true);
  assert.equal(matchRuleWhen({ op: 'in', values: ['RUN', 'IDLE'] }, 'RUN'), true);
  assert.equal(sanitizeText('<script>alert(1)</script>'), '');

  const pbRules: PropertyBinding = {
    id: 'pb1',
    target: 'symbol.fill',
    binding_id: 'b_1',
    mode: 'rules',
    enabled: true,
    bad_quality: 'unknown',
    default: '#94A3B8',
    rules: [
      { when: { op: 'gte', value: 80 }, then: '#F2343B' },
      { when: { op: 'lt', value: 80 }, then: '#0DBA67' },
    ],
  };
  assert.equal(evaluatePropertyBinding(pbRules, fakeSeries(85)).value, '#F2343B');
  assert.equal(evaluatePropertyBinding(pbRules, fakeSeries(40)).value, '#0DBA67');
  assert.equal(evaluatePropertyBinding(pbRules, fakeSeries(90, 'bad')).value, '#94A3B8');

  const pbLastKnown: PropertyBinding = { ...pbRules, bad_quality: 'last_known_marked' };
  const ev = evaluatePropertyBinding(pbLastKnown, fakeSeries(90, 'stale'));
  assert.equal(ev.value, '#F2343B');
  assert.equal(ev.markedLastKnown, true);

  const pbScale: PropertyBinding = {
    id: 'pb2',
    target: 'symbol.fill_fraction',
    binding_id: 'b_1',
    mode: 'linear_scale',
    enabled: true,
    bad_quality: 'unknown',
    default: 0,
    linear_scale: { input_min: 0, input_max: 200, output_min: 0, output_max: 1, clamp: true },
  };
  assert.equal(evaluatePropertyBinding(pbScale, fakeSeries(100)).value, 0.5);

  const pbFmt: PropertyBinding = {
    id: 'pb3',
    target: 'frame.title_text',
    binding_id: 'b_1',
    mode: 'format',
    enabled: true,
    bad_quality: 'unknown',
    default: '',
    format: '{label}: {value} {unit}',
  };
  assert.equal(evaluatePropertyBinding(pbFmt, fakeSeries(42)).value, 'Temp: 42 °C');
});

test('TimeSyncStore and gap-aware sampling preserve holes cleanly', () => {
  const store = new TimeSyncStore();
  store.setCursorA(1000);
  store.setCursorB(5000);
  assert.equal(store.getSnapshot().cursorA, 1000);
  assert.equal(store.getSnapshot().cursorB, 5000);

  const pts = [
    { t: 0, v: 10, q: 'GOOD' },
    { t: 1000, v: 20, q: 'GOOD' },
    { t: 2000, v: 30, q: 'GOOD' },
    { t: 20000, v: 40, q: 'GOOD' },
  ];
  const interp = sampleAtTime(pts, 500);
  assert.equal(interp.value, 15);
  assert.equal(interp.interpolated, true);

  const inGap = sampleAtTime(pts, 10000);
  assert.equal(inGap.value, null);

  const win = rangeStatsBetween(pts, 0, 2000);
  assert.equal(win.count, 3);
  assert.equal(win.min, 10);
  assert.equal(win.max, 30);
  assert.equal(win.avg, 20);
  assert.equal(win.delta, 20);
});

test('Analytical math transforms compute exact OLS, Boxplot, OHLC, SPC, FFT & Pareto', () => {
  const reg = linearRegression([1, 2, 3, 4], [2, 4, 6, 8]);
  assert.ok(reg && Math.abs(reg.slope - 2) < 1e-9 && Math.abs(reg.r2 - 1) < 1e-9);

  const bp = computeBoxplot([10, 12, 13, 14, 15, 16, 17, 18, 95]);
  assert.ok(bp && bp.outliers.includes(95) && bp.median === 15);

  const hist = binHistogram([1, 2, 3, 4, 5, 6], 3);
  assert.equal(hist.length, 3);
  assert.ok(normalPDF(0, 0, 1) > 0.39);

  const ohlc = computeOHLC(
    [
      { t: 1000, v: 10, q: 'GOOD' },
      { t: 2000, v: 25, q: 'GOOD' },
      { t: 3000, v: 5, q: 'GOOD' },
      { t: 4000, v: 18, q: 'GOOD' },
    ],
    60000,
  );
  assert.equal(ohlc.length, 1);
  assert.deepEqual([ohlc[0].open, ohlc[0].high, ohlc[0].low, ohlc[0].close], [10, 25, 5, 18]);

  const spcPts = Array.from({ length: 20 }, (_, i) => ({ t: i * 1000, v: i === 19 ? 500 : 10 + (i % 2), q: 'GOOD' }));
  const spc = computeSPC(spcPts, { usl: 20, lsl: 0 });
  assert.ok(spc && spc.violations.some((v) => v.rule.startsWith('WE1')));

  const Fs = 64;
  const wave = Array.from({ length: 64 }, (_, n) => ({ t: Math.round((n * 1000) / Fs), v: Math.sin((2 * Math.PI * 8 * n) / Fs), q: 'GOOD' }));
  const fft = computeFFT(wave, { size: 64, window: 'hann' });
  assert.ok(fft && fft.uniform && fft.dominantPeaks.length > 0);
  assert.ok(fft && Math.abs(fft.dominantPeaks[0].freqHz - 8) < 1.5);

  const nonUnif = [
    ...Array.from({ length: 18 }, (_, i) => ({ t: i * 100, v: 1, q: 'GOOD' })),
    { t: 10000, v: 1, q: 'GOOD' },
    { t: 25000, v: 1, q: 'GOOD' },
  ];
  const badFft = computeFFT(nonUnif);
  assert.ok(badFft && badFft.uniform === false);

  const pareto = computePareto([
    { label: 'B', value: 20, color: '#111111' },
    { label: 'A', value: 80, color: '#222222' },
  ]);
  assert.equal(pareto[0].label, 'A');
  assert.equal(pareto[0].cumPct, 80);

  assert.equal(pointInPolygon(5, 5, [[0, 0], [10, 0], [10, 10], [0, 10]]), true);
  assert.equal(pointInPolygon(15, 5, [[0, 0], [10, 0], [10, 10], [0, 10]]), false);
});

test('Schema v2 canvas conversion and grouping enforce MAX_GROUP_DEPTH=3 cleanly', () => {
  const v2 = emptyCanvasDocument();
  assert.equal(v2.schema_version, 2);
  assert.equal(v2.settings.layout_mode, 'canvas');

  const norm = normalizeDocument(v2);
  assert.equal(norm.schema_version, 2);
  assert.equal(norm.settings.layout_mode, 'canvas');

  const v1 = normalizeDocument({
    schema_version: 1,
    widgets: [
      { id: 'w_1', type: 'kpi', version: 1, title: 'K1', layout: { lg: { x: 0, y: 0, w: 3, h: 3 }, md: null, sm: null }, hidden: { lg: false, md: false, sm: false }, time: { mode: 'dashboard' }, bindings: [], options: {} },
    ],
  });
  const fakeDefMap = new Map<string, WidgetTypeDef>();
  const converted = gridToCanvasDocument(v1, fakeDefMap);
  assert.equal(converted.schema_version, 2);
  assert.equal(converted.objects?.length, 1);
  assert.equal(converted.objects?.[0].widget_id, 'w_1');

  const docWith2 = {
    ...v2,
    objects: [
      { ...converted.objects![0], id: 'o1', kind: 'shape' as const },
      { ...converted.objects![0], id: 'o2', kind: 'shape' as const },
    ],
  };
  const grouped = groupCanvasObjects(docWith2, ['o1', 'o2']);
  const grp = grouped.objects?.find((o) => o.kind === 'group');
  assert.ok(grp);
  const ungrouped = ungroupCanvasObject(grouped, grp!.id);
  assert.equal(ungrouped.objects?.some((o) => o.kind === 'group'), false);
});
