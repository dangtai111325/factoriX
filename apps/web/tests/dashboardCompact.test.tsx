import React from 'react';
import { configureDisplay } from '../src/lib/displayFormat';
import { formatNumber, formatTime } from '../src/features/dashboard/format';
import { fromLocalInput, rangeFromParams, toLocalInput } from '../src/features/dashboard/timeRange';
import { timeFull, timeTick } from '../src/features/dashboard/widgets/data';
import { renderToStaticMarkup as render } from 'react-dom/server.browser';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DashboardHeading, DashboardSampleTime } from '../src/features/dashboard/components/DashboardHeading';
import { WidgetFrame, type WidgetFrameProps } from '../src/features/dashboard/components/WidgetFrame';
import { HistoryTableWidget } from '../src/features/dashboard/widgets/HistoryTableWidget';
import { SparklineMatrixWidget, SummaryTableWidget } from '../src/features/dashboard/widgets/ex/R1TableAndCompareWidgets';
import { CollectionWidget } from '../src/features/dashboard/widgets/ex/R1ValueAndListWidgets';
import { trendCsv } from '../src/features/dashboard/runtime/trend';
import { DividerWidget } from '../src/features/dashboard/widgets/DividerWidget';
import { placeMenu } from '../src/components/common/controlGeometry';
import { BUILTIN_TOKENS } from '../src/features/dashboard/theme';
import type { HistoryPoint, WidgetRendererProps } from '../src/features/dashboard/types';

const theme = BUILTIN_TOKENS.factorix_light;
const label = 'Factory with a complete process description and a long asset name';

test('phone and tablet menus stay within viewport near both sides of the toolbar', () => {
  for (const [width, height] of [[320, 568], [375, 812], [768, 840], [1440, 900], [2048, 1152]]) {
    for (const left of [12, width / 3, width - 135]) {
      for (const align of ['left', 'right'] as const) {
        const panel = Math.min(0.92 * width, align === 'left' ? 340 : 460);
        const anchor = { left, right: left + 120, top: 80, bottom: 112 };
        const pos = placeMenu(anchor, panel, width, height, align);
        const x = left + pos.left;
        assert.ok(x >= 8 && x + panel <= width - 8);
        assert.equal(pos.upwards, false);
        assert.ok(112 + 6 + pos.maxHeight <= height - 8);
        const low = { ...anchor, top: height - 126, bottom: height - 94 };
        const above = placeMenu(low, panel, width, height, align);
        assert.equal(above.upwards, true);
        assert.ok(low.top - 6 - above.maxHeight >= 8);
      }
    }
  }
});

test('compact dashboard heading keeps site and link state outside collapsed metadata', () => {
  const html = render(<DashboardHeading
    dash={{ name: 'Unit summary', description: label, revision: 3, published_at: '' }}
    remote={{ origin_label: 'Remote', origin_installation_id: 'site', link_status: 'OFFLINE',
      capability: 'read_only_viewer', updated_at: null }}
    back="All dashboards" actions="Kiosk"
  />);
  assert.match(html, /<h1[^>]*>Unit summary<\/h1>/);
  assert.match(html, /Read-only Edge mirror · Remote · Link OFFLINE/);
  assert.ok(html.indexOf('Link OFFLINE') < html.indexOf('<details'));
  assert.match(html, /<summary[^>]*>Details · Revision 3 · mirrored —<\/summary>/);
  assert.ok(html.includes(label));
  assert.doesNotMatch(html, /Invalid Date/);
});

test('dashboard labels and range inputs follow profile settings while preserving instants', () => {
  for (const at of [null, NaN]) assert.equal(render(<DashboardSampleTime at={at} />), '');
  const at = Date.parse('2026-12-27T17:23:14.025Z');
  try {
    configureDisplay({ timezone: 'Asia/Ho_Chi_Minh', locale: 'vi-VN' });
    const html = render(<DashboardSampleTime at={at} />);
    assert.match(html, /2026-12-28 00:23:14 Asia\//);
    assert.match(html, /2026-12-27T17:23:14.025Z/);
    assert.doesNotMatch(html, /fresh/i);
    assert.equal(formatNumber(1234.5, 1), '1.234,5');
    assert.equal(formatTime(at), '2026-12-28 00:23:14');
    assert.equal(timeTick(at, 900_000), '00:23:14');
    assert.equal(timeFull(at), '2026-12-28 00:23:14.025 UTC+07:00');
    assert.equal(toLocalInput(at), '2026-12-28T00:23:14.025');
    assert.equal(fromLocalInput(toLocalInput(at)), at);
    configureDisplay({ timezone: 'UTC' });
    assert.match(render(<DashboardSampleTime at={at} />), /2026-12-27 17:23:14 UTC/);
    assert.equal(formatTime(0), '1970-01-01 00:00:00');
  } finally { configureDisplay(); }
});

test('an ambiguous local hour requires an explicit instant and both offsets stay distinguishable', () => {
  try {
    configureDisplay({ timezone: 'America/New_York' });
    assert.equal(fromLocalInput('2026-03-08T02:15'), null);
    assert.equal(fromLocalInput('2026-11-01T01:30'), null);
    assert.equal(rangeFromParams(new URLSearchParams({ from: '2026-11-01T01:30', to: '2026-11-01T03:00' })), null);
    const from = '2026-11-01T05:30:00.000Z', to = '2026-11-01T06:30:00.000Z';
    assert.deepEqual(rangeFromParams(new URLSearchParams({ from, to })), { kind: 'absolute', start: from, end: to });
    assert.match(timeFull(Date.parse(from)), /01:30:00.000 UTC-04:00/);
    assert.match(timeFull(Date.parse(to)), /01:30:00.000 UTC-05:00/);
  } finally { configureDisplay(); }
});

test('long section labels are buttons in view, never a drag obstacle in edit', () => {
  const props = { options: { label }, theme, size: { width: 310, height: 30 } } as WidgetRendererProps;
  const html = render(<DividerWidget {...props} mode="view" />);
  assert.ok(html.includes('aria-label="Section name · ' + label + '"'));
  assert.match(html, /<button[^>]*aria-haspopup="dialog"/);
  assert.doesNotMatch(html, /role="separator"/);
  const edit = render(<DividerWidget {...props} mode="edit" />);
  assert.match(edit, /role="separator"/);
  assert.doesNotMatch(edit, /<button/);
});

test('long panel titles, mirror origins and notes have explicit touch and keyboard actions', () => {
  const props = {
    widget: { type: 'history_table', id: 'w_table', title: label },
    options: { description: 'Checkpoint status' }, theme, mode: 'view',
    data: { status: 'ready', series: [{ readOnly: true, provenance: { origin_label: 'Operations' } }], warnings: ['Limited range'] },
    range: { kind: 'relative', last: '1h' },
  } as unknown as WidgetFrameProps;
  const html = render(<WidgetFrame {...props} />);
  assert.ok(html.includes('aria-label="Panel details · ' + label + '"'));
  assert.match(html, /aria-label="Edge mirror · Read-only Edge mirror from Operations/);
  assert.match(html, /aria-label="Panel notes · Limited range"/);
  assert.equal((html.match(/aria-haspopup="dialog"/g) || []).length, 3);
  assert.doesNotMatch(render(<WidgetFrame {...props} mode="edit" />), /aria-haspopup="dialog"/);
});

test('full action menu fits beyond a clipped one-row widget at both ends of the viewport', () => {
  for (const align of ['left', 'right'] as const) {
    for (const left of [12, 335]) {
      const anchor = { left, right: left + 28, top: 732, bottom: 760 };
      const pos = placeMenu(anchor, 220, 375, 812, align);
      assert.ok(left + pos.left >= 8 && left + pos.left + 220 <= 367);
      assert.ok(pos.upwards && pos.maxHeight >= 160);
      const top = placeMenu({ ...anchor, top: 24, bottom: 52 }, 220, 375, 812, align);
      assert.ok(!top.upwards && top.maxHeight >= 160);
    }
  }
});

test('a missing last historical contributor never falls back to a live value in the sparkline matrix', () => {
  const series = [{ label: 'Flow', binding: { id: 'flow' }, latest: { value: 777 }, history: {
    points: [{ t: 100, v: 321, q: 'BAD', endpointPolicy: 'numeric_contributors' }], status: 'OK',
  } }];
  const props = { theme, size: { width: 250, height: 120 }, mode: 'view', data: { series },
    options: { columns: ['latest'] } } as unknown as WidgetRendererProps;
  const html = render(<SparklineMatrixWidget {...props} />);
  assert.match(html, />—</);
  assert.doesNotMatch(html, />777|>321/);
});

test('sparkline matrix shows the historical endpoint, timestamp and quality together even when live data differs', () => {
  const t = Date.parse('2026-12-27T17:00:01.123Z');
  const renderHistory = (points: HistoryPoint[]) => {
    const series = [{ label: 'Flow', binding: { id: 'flow' }, latest: { value: 777, quality: 'STALE', ts: t + 60000 },
      history: { points, status: points.length ? 'OK' : 'NO_DATA' } }];
    const props = { theme, size: { width: 460, height: 120 }, mode: 'view', data: { series },
      options: { columns: ['latest', 'quality'], decimals: 0 } } as unknown as WidgetRendererProps;
    const html = render(<SparklineMatrixWidget {...props} />);
    assert.match(html, />Last in range</);
    assert.match(html, />Last sample quality</);
    assert.doesNotMatch(html, />777<|>STALE</);
    assert.ok(!html.includes(timeFull(t + 60000)));
    return html;
  };
  const raw = (time: number, v: number | null, q: string): HistoryPoint =>
    ({ t: time, v, q, endpointPolicy: 'numeric_contributors' });
  const excluded = raw(t + 1000, 900, 'BAD');
  const measured = renderHistory([raw(t, 0, 'GOOD'), excluded, raw(t + 2000, null, 'GOOD')]);
  assert.match(measured, />0</);
  assert.match(measured, />GOOD</);
  assert.ok(measured.includes(timeFull(t)));
  assert.ok(!measured.includes(timeFull(t + 1000)));
  assert.doesNotMatch(measured, />BAD<|>900</);

  const bucket: HistoryPoint = { t, v: 50, q: null, bucket: {
    first: 10, firstTs: t + 100, last: 90, lastTs: t + 500, lastQuality: 'UNCERTAIN', min: 10, max: 90, count: 2,
  } };
  const aggregate = renderHistory([bucket, excluded]);
  assert.match(aggregate, />90</);
  assert.match(aggregate, />UNCERTAIN</);
  assert.ok(aggregate.includes(timeFull(t + 500)));
  assert.ok(!aggregate.includes(timeFull(t)));
  const legacy = renderHistory([{ ...bucket, bucket: { ...bucket.bucket!, lastTs: null, lastQuality: undefined } }]);
  assert.match(legacy, />90</);
  assert.match(legacy, />—</);
  assert.ok(!legacy.includes(timeFull(t)));
  for (const rows of [[], [excluded]]) {
    const empty = renderHistory(rows);
    assert.equal(empty.match(/>—</g)?.length, 2);
    assert.ok(!empty.includes(timeFull(t + 1000)));
  }
});

test('collection cards show the historical mode and range independently of live age and quality', () => {
  const start = Date.parse('2026-08-01T01:00:00Z');
  const history = { status: 'OK', points: [{ t: start, v: 20, q: 'GOOD' }, { t: start + 1000, v: 40, q: 'GOOD' }] };
  function card(value_mode: string, state: string, withLatest = true) {
    const latest = withLatest ? { ts: Date.now(), value: 777, state } : null;
    const props = { theme, size: { width: 350, height: 170 }, mode: 'view', options: { value_mode, decimals: 0 },
      timeRange: { start, end: start + 3600000 }, onPopupTrend: () => {},
      data: { series: [{ label: 'Flow', binding: { id: 'flow' }, latest, history }] } } as unknown as WidgetRendererProps;
    return render(<CollectionWidget {...props} />);
  }
  const avg = card('avg', 'bad');
  assert.match(avg, />30</);
  assert.match(avg, /Avg · /);
  assert.doesNotMatch(avg, /ago|>777</);
  assert.equal(avg, card('avg', 'good'));
  assert.equal(avg, card('avg', 'good', false));
  assert.match(avg, />Trend</);
  const latest = card('latest', 'good');
  assert.match(latest, />777</);
  assert.match(latest, /ago/);
  assert.doesNotMatch(latest, /Avg · /);
});

test('narrow history keeps source and quality, while counts follow the profile without changing CSV', () => {
  const t = Date.parse('2026-12-27T17:00:01Z');
  const raw = Array.from({ length: 1234 }, (_, i) => ({ t: t + (i - 1233) * 1000, v: 1.234, q: 'GOOD' }));
  const series = ['Flow', 'Return flow'].map(label => ({
    label, binding: { id: label }, history: { points: raw, status: 'OK', truncated: false, downsampled: false },
  }));
  const props = {
    theme, size: { width: 225, height: 270 }, mode: 'view', data: { series },
    options: { decimals: 3, metrics: ['last', 'count', 'coverage'] },
  } as unknown as WidgetRendererProps;
  try {
    configureDisplay({ timezone: 'Asia/Ho_Chi_Minh', locale: 'vi-VN' });
    const html = render(<HistoryTableWidget {...props} />);
    for (const part of ['overflow-x:auto', 'Series', 'Quality', 'Return flow', '2026-12-28 00:00:01', '1,234']) {
      assert.ok(html.includes(part), part);
    }
    assert.match(html, /tabindex="0"/i);
    const summary = render(<SummaryTableWidget {...props} />);
    assert.match(summary, />1\.234</);
    assert.match(summary, /100,0%/);
    assert.ok(trendCsv([{ caption: 'Flow', raw, exact: true }])?.endsWith('2026-12-27T17:00:01.000Z,1.234,"GOOD"'));
  } finally { configureDisplay(); }
});
