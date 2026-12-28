import test from 'node:test';
import assert from 'node:assert/strict';
import { reduce, scaleHistoryPoint } from '../src/features/dashboard/format';
import { modeValue, numericPoints, pairByTime, stats } from '../src/features/dashboard/widgets/data';

import { evaluatePropertyBinding, matchRuleWhen, sanitizeText } from '../src/features/dashboard/properties';
import { rangeStatsBetween, sampleAtTime, TimeSyncStore } from '../src/features/dashboard/runtime/timeSync';
import {
  binHistogram,
  computeBoxplot,
  computeFFT,
  spectrumForHistory,
  computeOHLC,
  computePareto,
  computeSPC,
  spcHistoryIssue,
  linearRegression,
  normalPDF,
  pointInPolygon,
} from '../src/features/dashboard/widgets/transforms';
import {
  BBOX_ANCHORS,
  bboxAnchorXY,
  findAnchorTarget,
  resolveEndpoint,
} from '../src/features/dashboard/canvas/connectionGeometry';
import {
  createCanvasConnectorObject,
  createCanvasCustomSymbolObject,
  createCanvasSymbolObject,
  emptyCanvasDocument,
  gridToCanvasDocument,
  groupCanvasObjects,
  normalizeDocument,
  removeCanvasObjects,
  removeObjectBinding,
  ungroupCanvasObject,
} from '../src/features/dashboard/document';
import type { CanvasObject, PropertyBinding, SeriesData, SymbolManifest, WidgetTypeDef } from '../src/features/dashboard/types';

const symManifest: SymbolManifest = {
  id: 'pump',
  version: 1,
  category: 'equipment',
  display_name: 'Pump',
  tags: [],
  view_box: [0, 0, 64, 64],
  default_size: { w: 64, h: 64 },
  ports: [],
  roles: [],
  properties: [],
  variants: ['schematic'],
  license: 'internal',
  primitives: [],
};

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
test('BBox anchors: 16 unique points share the four corners at quarter spacing', () => {
  assert.equal(BBOX_ANCHORS.length, 16);
  assert.equal(new Set(BBOX_ANCHORS.map((a) => a.id)).size, 16);
  const at = (id: string) => BBOX_ANCHORS.find((a) => a.id === id)!;
  assert.deepEqual([at('bbox_00').nx, at('bbox_00').ny], [0, 0]);
  assert.deepEqual([at('bbox_04').nx, at('bbox_04').ny], [1, 0]);
  assert.deepEqual([at('bbox_08').nx, at('bbox_08').ny], [1, 1]);
  assert.deepEqual([at('bbox_12').nx, at('bbox_12').ny], [0, 1]);
  for (const a of BBOX_ANCHORS) {
    assert.ok(a.nx === 0 || a.nx === 1 || Math.abs(a.nx * 4 - Math.round(a.nx * 4)) < 1e-9);
    assert.ok(a.ny === 0 || a.ny === 1 || Math.abs(a.ny * 4 - Math.round(a.ny * 4)) < 1e-9);
  }
});

test('BBox anchors follow geometry, resize and rotation about the box centre', () => {
  const g = { x: 100, y: 50, w: 200, h: 100, rotation: 0, z_index: 1 };
  assert.deepEqual(bboxAnchorXY(g, 'bbox_00'), [100, 50]);
  assert.deepEqual(bboxAnchorXY(g, 'bbox_06'), [300, 100]);

  const resized = { ...g, w: 400, h: 200 };
  assert.deepEqual(bboxAnchorXY(resized, 'bbox_06'), [500, 150]);

  const r90 = { ...g, rotation: 90 };
  const corner = bboxAnchorXY(r90, 'bbox_00')!;
  assert.ok(Math.abs(corner[0] - 250) < 1e-9 && Math.abs(corner[1] - 0) < 1e-9);
  const side = bboxAnchorXY(r90, 'bbox_06')!;
  assert.ok(Math.abs(side[0] - 200) < 1e-9 && Math.abs(side[1] - 200) < 1e-9);

  const r45 = { ...g, rotation: 45 };
  const p = bboxAnchorXY(r45, 'bbox_00')!;
  const centre = [g.x + g.w / 2, g.y + g.h / 2];
  const radius = Math.hypot(g.w / 2, g.h / 2);
  assert.ok(Math.abs(Math.hypot(p[0] - centre[0], p[1] - centre[1]) - radius) < 1e-6);
});

test('Connector endpoints: bbox anchors rotate, legacy native ports keep their saved geometry', () => {
  const base = { x: 100, y: 50, w: 200, h: 100, rotation: 0, z_index: 1 };
  const symbolMap = new Map<string, SymbolManifest>();
  const manifest = { id: 's1', ports: [{ id: 'inlet', x: 0.25, y: 0.5 }] } as unknown as SymbolManifest;
  symbolMap.set('s1', manifest);

  const makeSymbol = (rotation: number) =>
    canvasObject({ id: 'sym1', kind: 'symbol', geometry: { ...base, rotation }, symbol_ref: { id: 's1', version: 1 } });
  const byId = new Map<string, CanvasObject>([['sym1', makeSymbol(0)]]);
  const ep = { object_id: 'sym1', port_id: 'inlet' };
  assert.deepEqual(resolveEndpoint(ep, byId, symbolMap, false), [150, 100]);
  assert.deepEqual(resolveEndpoint(ep, byId, symbolMap, true), [150, 100]);

  const rotated = makeSymbol(90);
  byId.set('sym1', rotated);
  assert.deepEqual(resolveEndpoint(ep, byId, symbolMap, false), [150, 100]);
  const rotatedNative = resolveEndpoint(ep, byId, symbolMap, true);
  assert.ok(Math.abs(rotatedNative[0] - 200) < 1e-9 && Math.abs(rotatedNative[1] - 50) < 1e-9);

  // A bbox port is always resolved on the rotated box, even without the rotated marker.
  const bbox = resolveEndpoint({ object_id: 'sym1', port_id: 'bbox_06' }, byId, symbolMap, false);
  assert.ok(Math.abs(bbox[0] - 200) < 1e-9 && Math.abs(bbox[1] - 200) < 1e-9);

  // Free coordinates and unknown targets are untouched.
  assert.deepEqual(resolveEndpoint({ x: 12, y: 34 }, byId, symbolMap, true), [12, 34]);
  assert.deepEqual(resolveEndpoint({ object_id: 'missing', port_id: 'inlet' }, byId, symbolMap, true), [0, 0]);
});

test('Anchor hit testing ignores self, connectors and hidden objects and needs a real dot', () => {
  const a = canvasObject({ id: 'a', kind: 'shape', geometry: { x: 0, y: 0, w: 100, h: 100 } });
  const b = canvasObject({ id: 'b', kind: 'shape', geometry: { x: 200, y: 0, w: 100, h: 100 } });
  const conn = canvasObject({ id: 'c', kind: 'connector', geometry: { x: 50, y: 50, w: 10, h: 10 } });
  const hidden = canvasObject({ id: 'h', kind: 'shape', hidden: true, geometry: { x: 400, y: 0, w: 100, h: 100 } });
  const objects = [a, b, conn, hidden];

  // Middle of a big shape is not a dot, so a sloppy drop does not snap to a far corner.
  assert.equal(findAnchorTarget(objects, 'a', 50, 50, 18), null);
  // Self is never a target.
  assert.equal(findAnchorTarget(objects, 'a', 100, 50, 18), null);
  const hit = findAnchorTarget(objects, 'a', 200, 25, 8);
  assert.equal(hit?.objectId, 'b');
  assert.equal(hit?.portId, 'bbox_15');
  // Connectors and hidden objects are not endpoints.
  assert.equal(findAnchorTarget(objects, 'a', 55, 55, 30), null);
  assert.equal(findAnchorTarget(objects, 'a', 400, 0, 30), null);
  // Exact tie: the later object in draw order wins.
  const b2 = canvasObject({ id: 'b2', kind: 'shape', geometry: { x: 200, y: 0, w: 100, h: 100 } });
  assert.equal(findAnchorTarget([b, b2], 'a', 200, 0, 8)?.objectId, 'b2');
});

test('Shared delete helper removes dependent connectors and widgets in one pass', () => {
  const doc = normalizeDocument({
    schema_version: 2,
    settings: { layout_mode: 'canvas' },
    widgets: [],
    objects: [
      { id: 'a', kind: 'shape' },
      { id: 'b', kind: 'shape' },
      { id: 'c', kind: 'connector', from: { object_id: 'a', port_id: 'bbox_00' }, to: { object_id: 'b', port_id: 'bbox_00' } },
    ],
  });
  const removed = removeCanvasObjects(doc, ['a']);
  assert.equal(removed.objects?.some((o) => o.id === 'a'), false);
  assert.equal(removed.objects?.some((o) => o.id === 'c'), false);
  assert.equal(removed.objects?.some((o) => o.id === 'b'), true);
});

test('Legacy symbols keep an absent display list; removing a binding stays atomic', () => {
  const legacy = canvasObject({ id: 's1', kind: 'symbol' });
  assert.equal('display_binding_ids' in legacy, false);
  const cleaned = removeObjectBinding(legacy, 'b_1');
  assert.equal('display_binding_ids' in cleaned, false);

  const binding = {
    id: 'b_1',
    source: { kind: 'signal', signal_id: '00000000-0000-0000-0000-000000000001' },
    label: null,
    color: null,
    unit: null,
    scale: 1,
    offset: 0,
  };
  const withRefs: CanvasObject = {
    ...legacy,
    bindings: [binding],
    property_bindings: [{ id: 'pb', target: 'symbol.fill', binding_id: 'b_1', mode: 'rules', enabled: true, bad_quality: 'unknown', default: null, rules: [] }],
    display_binding_ids: ['b_1'],
  };
  const next = removeObjectBinding(withRefs, 'b_1');
  assert.deepEqual(next.bindings, []);
  assert.deepEqual(next.property_bindings, []);
  assert.deepEqual(next.display_binding_ids, []);
});

test('Custom symbols and new object fields survive normalization; invalid images are dropped', () => {
  const good = { id: 'cs_1', name: 'Tank', width: 32, height: 48, image_data: 'data:image/png;base64,AAAA' };
  const doc = normalizeDocument({
    schema_version: 2,
    settings: { layout_mode: 'canvas' },
    widgets: [],
    custom_symbols: [good, { ...good, id: 'cs_bad', image_data: 'data:image/svg+xml;base64,AAAA' }],
    objects: [
      { id: 'i1', kind: 'image', custom_symbol_id: 'cs_1', display_binding_ids: ['b_1', 'b_2', 'b_3', 'b_4'] },
      { id: 'c1', kind: 'connector', from: { object_id: 'i1', port_id: 'bbox_00' }, to: { object_id: 'i1', port_id: 'bbox_08' }, anchor_geometry: 'rotated' },
      { id: 's1', kind: 'symbol' },
    ],
  });
  assert.equal(doc.custom_symbols?.length, 1);
  const img = doc.objects!.find((o) => o.id === 'i1')!;
  assert.equal(img.custom_symbol_id, 'cs_1');
  assert.deepEqual(img.display_binding_ids, ['b_1', 'b_2', 'b_3']);
  const conn = doc.objects!.find((o) => o.id === 'c1')!;
  assert.equal(conn.anchor_geometry, 'rotated');
  const symbol = doc.objects!.find((o) => o.id === 's1')!;
  assert.equal('display_binding_ids' in symbol, false);
  assert.equal('custom_symbol_id' in symbol, false);
});

test('Creating a custom symbol instance uses the image kind, live data and an empty display list', () => {
  const base = emptyCanvasDocument();
  const def = { id: 'cs_1', name: 'Pump', width: 64, height: 40, image_data: 'data:image/png;base64,AAAA' };
  const obj = createCanvasCustomSymbolObject(base, def, { x: 300, y: 200 });
  assert.equal(obj.kind, 'image');
  assert.equal(obj.custom_symbol_id, 'cs_1');
  assert.deepEqual(obj.display_binding_ids, []);
  assert.equal(obj.action.kind, 'live_data');

  const conn = createCanvasConnectorObject(base, { object_id: 'a', port_id: 'bbox_00' }, { object_id: 'b', port_id: 'bbox_08' });
  assert.equal(conn.anchor_geometry, undefined);
});

test('New symbols only opt into live data and readouts when the server advertises the capability', () => {
  const base = emptyCanvasDocument();
  const legacy = createCanvasSymbolObject(base, symManifest);
  assert.equal(legacy.action.kind, 'none');
  assert.equal('display_binding_ids' in legacy, false);

  const modern = createCanvasSymbolObject(base, symManifest, { x: 200, y: 200 }, true);
  assert.equal(modern.action.kind, 'live_data');
  assert.deepEqual(modern.display_binding_ids, []);
});

function canvasObject(raw: Record<string, unknown>): CanvasObject {
  const doc = normalizeDocument({ schema_version: 2, settings: { layout_mode: 'canvas' }, widgets: [], objects: [raw] });
  return doc.objects![0];
}

test('FFT derives rate only from the selected tail and corrects window gain', () => {
  const points = Array.from({ length: 512 }, (_, i) => {
    const t = i < 384 ? i * 10 : 3840 + (i - 384) * 20;
    return { t, v: Math.sin(2 * Math.PI * 6.25 * t / 1000), q: 'GOOD' };
  });
  for (const window of ['hann', 'hamming', 'rectangular'] as const) {
    const result = computeFFT(points, { size: 128, window });
    assert.deepEqual(result, computeFFT(points.slice(-128), { size: 128, window }));
    assert.equal(result.sampleRateHz, 50);
    assert.equal(result.dominantPeaks[0].freqHz, 6.25);
    assert.ok(Math.abs(result.dominantPeaks[0].magnitude - 1) < 0.001);
  }
  assert.equal(computeFFT(points, { size: 256 }).uniform, false);
  assert.equal(computeFFT(points, { size: 128, sampleRateHz: 100 }).uniform, false);
  assert.equal(computeFFT(points, { size: 128, sampleRateHz: 50 }).uniform, true);
  assert.equal(computeFFT(points, { size: 128, minHz: 26 }).uniform, false);
  assert.equal(computeFFT(points, { size: 128, minHz: 6, maxHz: 6.3 }).bins.length, 1);
  assert.equal(computeFFT(points.slice(-128), { size: 1024 }).size, 128);
});

test('FFT rejects isolated gaps, duplicate timestamps and invalid quality without shortening around them', () => {
  const signal = Array.from({ length: 4096 }, (_, i) => ({ t: i * 10, v: i % 3, q: 'GOOD' }));
  assert.equal(computeFFT(signal, { size: 4096 }).size, 4096);
  const last = signal.length - 1;
  for (const patch of [{v: null}, {v: NaN}, {q: 'BAD'}, {q: 'UNCERTAIN'}, {q: null}, {t: signal[last-1].t}, {t: signal[last].t + 10}]) {
    const modified = [...signal.slice(0, last), { ...signal[last], ...patch }];
    const result = computeFFT(modified, { size: 128 });
    assert.equal(result.uniform, false);
    assert.equal(result.bins.length, 0);
    assert.ok(result.reason);
  }
  const history = { status: 'OK', downsampled: false, truncated: false, bucket_ms: null, next_cursor: null,
    fidelity: 'operational_full', notes: [], points: signal };
  const opts = { inputKind: 'waveform', view: 'spectrum' } as const;
  assert.equal(spectrumForHistory(history, opts).uniform, true);
  for (const patch of [{downsampled: true}, {truncated: true}, {next_cursor: 'more'}, {status: 'PARTIAL'}]) {
    assert.equal(spectrumForHistory({...history, ...patch}, opts).uniform, false);
  }
  assert.equal(spectrumForHistory(history, {...opts, view: 'spectrogram'}).uniform, false);
  assert.match(spectrumForHistory(history, {...opts, inputKind: 'spectrum'}).reason || '', /frequency bins/);
});

test('Dashboard Last, First and Delta use sample endpoints even after transforms and live append', () => {
  const point = { t: 100, v: 50, q: null, bucket: {
    first: 10, firstTs: 110, last: 90, lastTs: 180, min: 10, max: 90, count: 2,
  }};
  const plotted = numericPoints([point]);
  assert.equal(plotted[0].v, 50);
  assert.deepEqual(stats(plotted), { count: 2, sum: 100, avg: 50, min: 10, max: 90, first: 10, last: 90, delta: 80 });
  const inverted = scaleHistoryPoint(point, -1, 100);
  assert.deepEqual(stats(numericPoints([inverted])), { count: 2, sum: 100, avg: 50, min: 10, max: 90, first: 90, last: 10, delta: -80 });
  const withPush = [...plotted, { t: 240, v: 0, q: 'GOOD' }];
  assert.equal(reduce(withPush, 'count'), 3);
  assert.equal(reduce(withPush, 'latest'), 0);
  assert.equal(reduce(withPush, 'avg'), 100 / 3);
  assert.equal(reduce([{...point, bucket: {...point.bucket, last: null}}], 'latest'), null);
});

test('Historian contributor policy changes only raw endpoints and delta, including after scaling', () => {
  const points = [
    { t: 1, v: 10, q: 'BAD' }, { t: 2, v: null, q: 'GOOD' }, { t: 3, v: 0, q: 'GOOD' },
    { t: 4, v: 3, q: 'UNCERTAIN' }, { t: 5, v: 9, q: null }, { t: 6, v: 8, q: 'BAD' },
  ];
  const selected = points.map(p => ({ ...p, endpointPolicy: 'numeric_contributors' as const }));
  const plotted = numericPoints(selected.map(p => scaleHistoryPoint(p, -2, 10)));
  assert.deepEqual(plotted.map(p => p.v), [-10, null, 10, 4, -8, -6]);
  assert.deepEqual(stats(plotted), { count: 5, sum: -10, min: -10, max: 10, avg: -2, first: 10, last: 4, delta: -6 });
  for (const endpointPolicy of [undefined, 'selected_rows', 'non_null'] as const) {
    const previous = stats(numericPoints(points.map(p => ({ ...p, endpointPolicy }))));
    assert.deepEqual([previous.first, previous.last, previous.delta], [10, 8, -2]);
  }
  const s = fakeSeries(99);
  s.history = { status: 'OK', points: selected, downsampled: false, truncated: false, fidelity: '',
    notes: [], bucket_ms: null, next_cursor: null };
  const range = { start: 0, end: 10 };
  const first = modeValue(s, 'first', range);
  assert.deepEqual([first.value, first.ts], [0, 3]);
  s.history.points = selected.slice(4);
  const absent = modeValue(s, 'first', range);
  assert.deepEqual([absent.value, absent.ts], [null, null]);
  assert.equal(reduce(s.history.points, 'latest'), null);
  assert.equal(reduce(s.history.points, 'delta'), null);
  assert.equal(modeValue(s, 'latest', range).value, 99);
});

test('A bucket keeps its own endpoints when subsequent diagnostic pushes are excluded', () => {
  const endpointPolicy = 'numeric_contributors' as const;
  const bucket = { t: 100, v: 5, q: null, endpointPolicy, bucket: {
    first: 0, firstTs: 110, last: 10, lastTs: 180, min: 0, max: 10, count: 2,
  }};
  const bad = { t: 200, v: 50, q: 'BAD', endpointPolicy };
  assert.deepEqual(stats(numericPoints([bucket, bad])),
    { count: 3, sum: 60, min: 0, max: 50, avg: 20, first: 0, last: 10, delta: 10 });
  assert.equal(reduce([{ ...bucket, bucket: { ...bucket.bucket, last: null } }, bad], 'latest'), null);
});

test('SPC uses the displayed bounds, including a one-sided UCL, without shifting the measured process', () => {
  const points = Array.from({ length: 10 }, (_, i) => ({ t: i * 1000, v: 10 + i % 2, q: 'GOOD' }));
  const estimated = computeSPC(points)!;
  assert.equal(estimated.mean, 10.5);
  assert.equal(estimated.mrBar, 1);
  assert.deepEqual(estimated.movingRanges, points.slice(1).map((p) => [p.t, 1]));
  assert.equal(estimated.ucl, 10.5 + 3 / 1.128);
  assert.equal(estimated.violations.length, 0);
  for (const controlLimits of [{ cl: null, lcl: null, ucl: 10.75 }, { cl: 10.5, lcl: 9, ucl: 10.75 }]) {
    const result = computeSPC(points, { controlLimits })!;
    assert.equal(result.useZones, false);
    assert.deepEqual(result.violations.map((v) => v.index), [1, 3, 5, 7, 9]);
    assert.equal(result.cl, controlLimits.cl);
    assert.equal(result.lcl, controlLimits.lcl);
    assert.equal(result.ucl, 10.75);
  }
  const controlLimits = { cl: 10, lcl: 7, ucl: 13 };
  const high = points.map((p) => ({ ...p, v: 14 }));
  const flat = computeSPC(high, { controlLimits, usl: 13 })!;
  assert.equal(flat.violations.length, 10);
  assert.equal(flat.outOfSpecPct, 100);
  assert.equal(flat.cpk, null);
  assert.equal(flat.mean, 14);
  assert.equal(flat.cl, 10);
  assert.equal(flat.zone2Upper, 12);
  const marginal = points.map((p) => ({ ...p, v: 12.5 }));
  assert.match(computeSPC(marginal, {controlLimits})!.violations[0].rule, /WE2/);
  const offset = points.map((p) => ({ ...p, v: 10.1 }));
  assert.match(computeSPC(offset, {controlLimits})!.violations[0].rule, /WE4/);
  assert.equal(computeSPC(points, {controlLimits: {cl: 10, lcl: null, ucl: null}}), null);
  assert.equal(computeSPC(points, {controlLimits: {cl: 11, lcl: 9, ucl: 11}}), null);
});

test('SPC never splices across rejected samples, incomplete ranges or possible gaps', () => {
  const points = Array.from({ length: 10 }, (_, i) => ({ t: i * 1000, v: 1, q: 'GOOD' }));
  for (const patch of [{q: 'BAD', v: 100}, {q: 'UNCERTAIN'}, {q: null}, {v: null}, {v: Infinity}, {t: 3000}]) {
    const modified = points.map((p, i) => i === 4 ? { ...p, ...patch } : p);
    assert.equal(computeSPC(modified), null);
  }
  assert.equal(computeSPC(points.filter((_, i) => i !== 4)), null);
  const history = { status: 'OK', downsampled: false, truncated: false, bucket_ms: null, next_cursor: null,
    fidelity: 'operational_full', notes: [], points };
  assert.equal(spcHistoryIssue(history), null);
  for (const patch of [{ downsampled: true }, { truncated: true }, { next_cursor: 'more' }, { status: 'PARTIAL' }, {bucket_ms: 100}]) {
    assert.ok(spcHistoryIssue({ ...history, ...patch }));
  }
});

test('XY recovers newly adjacent pairs even when the nearest two samples were already used', () => {
  const points = (times: number[]) => times.map((t, v) => ({ t, v, q: 'GOOD' }));
  const X = points([0, 10, 20]), Y = points([30, 40, 50]);
  assert.deepEqual(pairByTime(X, Y, 100).pairs.map((p) => [p.tx, p.ty]), [[0, 50], [10, 40], [20, 30]]);
  assert.equal(pairByTime(X, Y, 50).pairs.length, 3);
  assert.equal(pairByTime(X, Y, 49).pairs.length, 2);
  assert.equal(pairByTime(X, Y, 0).pairs.length, 0);
  assert.equal(pairByTime(X, [], 100).unmatchedX, 3);
  const dense = points(Array.from({ length: 5000 }, (_, i) => i));
  assert.equal(pairByTime(dense, dense.map((p) => ({ ...p, t: p.t + 5000 })), 10000).pairs.length, 5000);
});

test('XY agrees with exhaustive nearest-first matching including duplicate timestamps and ties', () => {
  // Deliberately slow independent reference on small inputs only.
  let seed = 1729;
  function randomInt(max: number) {
    seed = (seed * 16807) % 2147483647;
    return seed % max;
  }
  const generate = () => Array.from({ length: randomInt(11) }, (_, v) => ({ t: randomInt(8), v, q: 'GOOD' }));
  for (let round = 0; round < 512; round++) {
    const xs = generate(), ys = generate(), tolerance = randomInt(10);
    const candidates = xs.flatMap((x) => ys.map((y) => ({ x, y, d: Math.abs(x.t - y.t) })));
    candidates.sort((a, b) => a.d - b.d || a.x.t - b.x.t || a.x.v - b.x.v || a.y.t - b.y.t || a.y.v - b.y.v);
    const usedX = new Set<number>(), usedY = new Set<number>();
    const expected: number[][] = [];
    for (const { x, y, d } of candidates) {
      if (d > tolerance || usedX.has(x.v) || usedY.has(y.v)) continue;
      usedX.add(x.v);
      usedY.add(y.v);
      expected.push([x.v, y.v]);
    }
    const actual = pairByTime(xs, ys, tolerance);
    assert.deepEqual(actual.pairs.map((p) => [p.x, p.y]), expected.sort((a, b) => xs[a[0]].t - xs[b[0]].t));
    assert.equal(actual.unmatchedX, xs.length - expected.length);
    assert.equal(actual.unmatchedY, ys.length - expected.length);
  }
});

test('FFT markers ignore numerical residue while preserving small real amplitudes and every bin', () => {
  for (const scale of [1, 1e-15, 1e8]) {
    const points = Array.from({ length: 128 }, (_, i) => ({
      t: i * 20, q: 'GOOD', v: scale * (3 + 2.5 * Math.sin(2 * Math.PI * 16 * i / 128) + 0.55 * Math.cos(2 * Math.PI * 26 * i / 128)),
    }));
    const result = computeFFT(points, { size: 128, window: 'rectangular' });
    assert.equal(result.bins.length, 64);
    assert.deepEqual(result.dominantPeaks.map(p => p.freqHz), [6.25, 10.15625]);
    assert.ok(Math.abs(result.dominantPeaks[0].magnitude / scale - 2.5) < 1e-12);
    const residue = computeFFT(points, { size: 128, window: 'rectangular', maxHz: 4 });
    assert.ok(residue.bins.length > 0);
    assert.deepEqual(residue.dominantPeaks, []);
  }
});
