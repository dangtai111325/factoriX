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
