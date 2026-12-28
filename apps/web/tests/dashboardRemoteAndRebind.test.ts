import { acceptModelSample, modelFieldQuality } from '../src/features/dashboard/runtime/modelPath';
import test from 'node:test';
import assert from 'node:assert/strict';

import { ApiError } from '../src/api/client';
import { sourceKey } from '../src/features/dashboard/document';
import { dashboardWriteUnconfirmed } from '../src/features/dashboard/api';
import { summarizeFreshness } from '../src/features/dashboard/runtime/freshness';
import { capabilityBadge, issueSourceLabel } from '../src/features/dashboard/sources';
import { diagnoseBindings, diagnosticFromResolved, matchRebindCandidates, sourceErrorDetail } from '../src/features/dashboard/diagnostics';
import { seriesLegendCaptions, seriesLegendLabel, seriesLegendLabels } from '../src/features/dashboard/widgets/data';
import { LATEST_POLICY_NOTE, isLatestOnlySeries, provenanceSummary } from '../src/pages/historian/historianModel';
import { editablePanel, panelDocument } from '../src/features/dashboard/panel';
import { optionVisible, widgetLiveAppend } from '../src/features/dashboard/registry';
import type { DashboardDocument, DashboardWidget, OptionSpec, WidgetTypeDef, ResolvedSource, SeriesData, SourceItem } from '../src/features/dashboard/types';

function item(raw: Partial<SourceItem> & { token: string; kind: 'signal' | 'model_field'; key: string }): SourceItem {
  return {
    label: raw.key,
    value_type: 'float64',
    unit: null,
    quality: null,
    freshness: null,
    last_value: null,
    has_last_value: false,
    last_at: null,
    resource_id: null,
    source: raw.kind === 'signal' ? { kind: 'signal', signal_id: raw.signal_id || raw.token } : { kind: 'model_field', model_id: raw.model_id || 'm1', field_path: raw.field_path || 'x' },
    value_kind: 'number',
    capabilities: null,
    ...raw,
  };
}

test('ambiguous save acknowledgements stay distinct from conflicts and validation rejections', () => {
  assert.equal(dashboardWriteUnconfirmed(new TypeError('Failed to fetch')), true);
  assert.equal(dashboardWriteUnconfirmed(new DOMException('aborted', 'AbortError')), true);
  for (const status of [408, 500, 502, 504]) assert.equal(dashboardWriteUnconfirmed(new ApiError(status, 'timeout')), true);
  for (const status of [403, 409, 422]) assert.equal(dashboardWriteUnconfirmed(new ApiError(status, 'rejected')), false);
});

test('series legend label includes Factory / Machine / Signal / unit and Edge origin', () => {
  const local: SeriesData = {
    binding: { id: 'b1', source: { kind: 'signal', signal_id: 's1' }, label: null, color: null, unit: null, scale: 1, offset: 0 },
    role: null,
    resolved: {
      source: { kind: 'signal', signal_id: 's1' }, ok: true, kind: 'signal', token: 's1', key: 'measured_speed',
      label: 'Spindle speed', unit: 'rpm',
      resource: { id: 'm1', name: 'Main unit', code: 'MA', path: ['Production', 'Assembly'] },
    },
    error: null,
    label: 'Spindle speed',
    unit: 'rpm',
    color: '#2563EB',
    value_kind: 'number',
    latest: null,
    history: null,
  };
  assert.equal(seriesLegendLabel(local), 'Production / Assembly / Main unit / measured_speed / rpm');

  const mirrored: SeriesData = {
    ...local,
    readOnly: true,
    provenance: { owner_kind: 'EDGE_MIRROR', origin_label: 'Remote node', link_status: 'ONLINE', effective_mode: 'LATEST', read_only: true },
  };
  assert.match(seriesLegendLabel(mirrored), /^Edge: Remote node \/ Production \/ Assembly \/ Main unit \/ measured_speed \/ rpm$/);

  const alias = { ...mirrored, binding: { ...local.binding!, label: 'Speed' } };
  const remote = { ...alias, provenance: { ...mirrored.provenance!, origin_label: 'Edge Beta' } };
  assert.deepEqual(seriesLegendCaptions([alias, remote]), ['Edge Remote node · Speed · rpm', 'Edge Beta · Speed · rpm']);
  assert.deepEqual(seriesLegendCaptions([local]), [seriesLegendLabel(local)]);
  assert.deepEqual(seriesLegendCaptions([alias, alias]), seriesLegendLabels([alias, alias]));
  assert.match(seriesLegendLabel(remote), /Production .*Main unit .*measured_speed/);

  const duplicate = seriesLegendLabels([local, { ...local }]);
  assert.equal(duplicate[0], duplicate[1].replace(/ \(2\)$/, ''));
  assert.ok(duplicate[1].endsWith(' (2)'));
});

test('matchRebindCandidates offers explicit old → new candidates without mutating the source', () => {
  const source = { kind: 'signal' as const, signal_id: 'old-signal' };
  const items = [
    item({ token: 'sig-2', kind: 'signal', key: 'speed', signal_id: 'sig-2', resource_id: 'm2' }),
    item({ token: 'sig-1', kind: 'signal', key: 'speed', signal_id: 'sig-1', resource_id: 'm1', read_only: true, origin_label: 'Edge Local' }),
    item({ token: 'sig-3', kind: 'signal', key: 'other', signal_id: 'sig-3', resource_id: 'm1' }),
  ];
  const cands = matchRebindCandidates(source, items, { oldKey: 'speed', resourceId: 'm1', currentToken: 'old-signal' });
  assert.deepEqual(cands.map((c) => c.token), ['sig-1', 'sig-2']);
  assert.equal(cands[0].confidence, 'high');
  assert.equal(cands[0].matchReason, 'same_signal_key_same_resource');
  assert.equal(cands[0].readOnly, true);
  assert.equal(cands[0].originLabel, 'Edge Local');
  assert.deepEqual(cands[0].source, { kind: 'signal', signal_id: 'sig-1' });
  assert.equal(cands[1].confidence, 'medium');
  assert.deepEqual(source, { kind: 'signal', signal_id: 'old-signal' });

  const fields = [
    item({ token: 'mod:m2:spindle/load', kind: 'model_field', key: 'load', model_id: 'm2', model_name: 'Other', field_path: 'spindle/load', resource_id: 'm2' }),
    item({ token: 'mod:m1:spindle/load', kind: 'model_field', key: 'load', model_id: 'm1', model_name: 'Spindle', field_path: 'spindle/load', resource_id: 'm1' }),
    item({ token: 'mod:m3:spindle/load', kind: 'model_field', key: 'load', model_id: 'm3', model_name: 'Replacement', field_path: 'spindle/load', resource_id: 'm1' }),
    item({ token: 'mod:m1:status', kind: 'model_field', key: 'status', model_id: 'm1', model_name: 'Spindle', field_path: 'status', resource_id: 'm1' }),
  ];
  const fc = matchRebindCandidates({ kind: 'model_field', model_id: 'm1', field_path: 'spindle/load' }, fields, { resourceId: 'm1' });
  assert.deepEqual(fc.map((c) => c.token), ['mod:m1:spindle/load', 'mod:m3:spindle/load', 'mod:m2:spindle/load']);
  assert.equal(fc[0].matchReason, 'same_field_same_model');
  assert.equal(fc[0].confidence, 'high');
  assert.equal(fc[1].matchReason, 'same_field_same_resource');
  assert.equal(fc[1].confidence, 'medium');
  assert.equal(fc[2].matchReason, 'same_field_path');
  assert.equal(fc[2].confidence, 'low');
  // A signal without the old key produces no guessed candidates.
  assert.deepEqual(matchRebindCandidates(source, items, {}), []);
});

test('diagnoseBindings reports missing binding origin / lifecycle / source ID and candidates', () => {
  const oldSource = { kind: 'signal' as const, signal_id: 'old-id' };
  const resolved: ResolvedSource = {
    source: oldSource,
    ok: false,
    error: {
      code: 'ARCHIVED',
      message: "Signal 'speed' is archived.",
      source_kind: 'signal',
      source_id: 'old-id',
      origin_kind: 'EDGE_MIRROR',
      origin_label: 'Remote node',
      origin_installation_id: 'oiid-1',
      lifecycle_status: 'ARCHIVED',
      link_status: 'OFFLINE',
      key: 'speed',
      resource_id: 'm1',
    },
  };
  const items = [
    item({ token: 'new-id', kind: 'signal', key: 'speed', signal_id: 'new-id', resource_id: 'm1', unit: 'rpm' }),
  ];
  const okResolved: ResolvedSource = {
    source: { kind: 'model_field', model_id: 'm1', field_path: 'status' },
    ok: true,
    token: 'mod:m1:status',
    kind: 'model_field',
  };
  const diags = diagnoseBindings(
    [
      { source: oldSource, resolved },
      { source: { kind: 'model_field', model_id: 'm1', field_path: 'status' }, resolved: okResolved },
      { source: { kind: 'role', role: 'main' }, resolved: null },
    ],
    items,
  );
  assert.equal(diags.length, 1);
  const d = diags[0];
  assert.equal(d.status, 'missing');
  assert.equal(d.code, 'ARCHIVED');
  assert.equal(d.originKind, 'EDGE_MIRROR');
  assert.equal(d.originLabel, 'Remote node');
  assert.equal(d.lifecycleStatus, 'ARCHIVED');
  assert.equal(d.sourceId, 'old-id');
  assert.equal(d.candidates[0].token, 'new-id');
  assert.ok(d.hint && /Edge/i.test(d.hint));

  const detail = sourceErrorDetail(resolved.error);
  assert.ok(detail.some((l) => l.includes('Edge mirror') && l.includes('Remote node')));
  assert.ok(detail.some((l) => l.includes('Lifecycle: ARCHIVED')));
  assert.ok(detail.some((l) => l.includes('Source ID: old-id')));

  const direct = diagnosticFromResolved(oldSource, resolved, items);
  assert.equal(direct?.candidates.length, 1);
});

test('capability badge distinguishes Edge LATEST (latest only) from no history', () => {
  const latestOnly = capabilityBadge({
    latest: true, live: true, historical: false, history_modes: [],
    fidelity: 'latest_only', notes: ['Edge replication mode is LATEST; configure FULL_HISTORY for historical series.'],
  });
  assert.equal(latestOnly.label, 'Latest only');
  assert.equal(latestOnly.tone, 'warning');
  assert.match(latestOnly.title, /LATEST/);
  const none = capabilityBadge({ latest: true, live: true, historical: false, history_modes: [], fidelity: 'unavailable', notes: [] });
  assert.equal(none.label, 'No history');
});

test('historian LATEST policy helpers explain snapshot-only replication', () => {
  assert.match(LATEST_POLICY_NOTE, /never counted as stored history/i);
  const s = {
    provenance: {
      owner_kind: 'EDGE_MIRROR', origin_label: 'Remote node', link_status: 'ONLINE',
      effective_mode: 'LATEST', read_only: true,
    },
    readOnly: true,
    fidelity: 'latest_only',
  };
  assert.equal(isLatestOnlySeries(s), true);
  const summary = provenanceSummary(s);
  const edge = provenanceSummary({ ...s, provenance: { ...s.provenance, origin_label: 'Edge Beta' } });
  assert.equal(edge?.split(' · ')[0], 'Edge Beta');
  assert.ok(summary && summary.includes('Remote node'));
  assert.match(summary || '', /LATEST/);
  assert.match(summary || '', /history not replicated/i);
  assert.match(summary || '', /read-only mirror/i);
  assert.equal(isLatestOnlySeries({ provenance: { effective_mode: 'FULL_HISTORY' }, fidelity: 'operational_full' }), false);
});

test('freshness includes unresolved sources which have no live subscription', () => {
  const counts = { fresh: 1, stale: 0, delayed: 0, noData: 0, bad: 0, unresolved: 1, unknown: 0, contactLost: false };
  assert.deepEqual(summarizeFreshness(counts), { ...counts, total: 2, state: 'mixed' });
  assert.equal(summarizeFreshness({ ...counts, fresh: 0 }).state, 'bad');
  assert.equal(summarizeFreshness({ ...counts, unresolved: 0 }).state, 'fresh');
  assert.equal(summarizeFreshness({ ...counts, fresh: 0, unresolved: 0 }).state, 'empty');
});

test('model quality changes with each body and a late HTTP result cannot regress it', () => {
  assert.equal(acceptModelSample(null, 100, false), true);
  assert.equal(acceptModelSample(100, 101, true), true);
  assert.equal(acceptModelSample(101, 100, false), false);
  assert.equal(acceptModelSample(101, 101, false), false);
  assert.equal(acceptModelSample(101, 101, true), true);
  assert.equal(acceptModelSample(101, null, false), false);
  assert.equal(modelFieldQuality([{ path: 'rate', quality: 'bad', reason: 'TIME_SKEW' }])?.get('rate')?.reason, 'TIME_SKEW');
  assert.deepEqual(modelFieldQuality([{ path: 'rate', quality: 'good' }])?.get('rate'), { quality: 'good', reason: null });
  assert.equal(modelFieldQuality(undefined), null);
});

test('recorded trends and sparklines reject live points even for saved dashboards with live append enabled', () => {
  const trend = { category: 'trend', data: { history: 'required' } } as WidgetTypeDef;
  const toggle = { key: 'live_append' } as OptionSpec;
  assert.equal(widgetLiveAppend(trend, {}), true);
  assert.equal(widgetLiveAppend(trend, { live_append: false }), false);
  assert.equal(optionVisible(toggle, { history_mode: 'operational' }), true);
  const recorded = { history_mode: 'recorded' };
  assert.equal(optionVisible(toggle, recorded), false);
  assert.equal(widgetLiveAppend(trend, recorded), false);
  assert.equal(widgetLiveAppend(trend, { ...recorded, live_append: true, sparkline: true }), false);
});

test('panel edit preserves sibling drafts, layout, canvas objects and settings, even with duplicate titles', () => {
  const widget = { id: 'w1', type: 'gauge', title: 'Speed', layout: { lg: { x: 4 } } } as DashboardWidget;
  const sibling = { ...widget, id: 'w2', options: { color: 'orange' } };
  const doc = { widgets: [sibling, widget], variables: [], settings: {}, objects: [] } as unknown as DashboardDocument;
  const result = panelDocument(doc, { ...widget, title: 'Velocity', layout: { ...widget.layout, sm: widget.layout.lg }, options: { color: 'blue' } });
  assert.equal(result.widgets[0], sibling);
  assert.equal(result.widgets[1].title, 'Velocity');
  assert.equal(result.widgets[1].layout, widget.layout);
  assert.equal(widget.title, 'Speed');
  assert.equal(result.settings, doc.settings);
  assert.equal(result.objects, doc.objects);
  assert.equal(editablePanel(doc, { ...widget, id: 'deleted' }), null);
  assert.equal(editablePanel({ ...doc, widgets: [widget, widget] }, widget), null);
  assert.throws(() => panelDocument(doc, { ...widget, type: 'trend' }));
});

test('published and re-bound model fields with the same path retain independent resolution cache entries', () => {
  const legacy = { kind: 'model_field' as const, model_id: 'model', field_path: 'total' };
  const first = { ...legacy, point_id: 'served-one', field_id: 'origin-one' };
  const replacement = { ...legacy, point_id: 'served-two', field_id: 'origin-two' };
  assert.equal(new Set([legacy, first, replacement].map(sourceKey)).size, 3);
  assert.equal(sourceKey({ ...first }), sourceKey(first));
});

test('Studio warnings identify the field, origin and position within each widget', () => {
  const items = ['Edge Alpha', 'Edge Beta'].map((origin_label, i) => item({
    token: 'mod:m' + i + ':load', kind: 'model_field', key: 'load', field_path: 'load', model_id: 'm' + i, origin_label,
  }));
  const bindings = items.map((source, i) => ({
    id: 'b' + i, label: 'Output', source: source.source!, unit: null, color: null, scale: 1, offset: 0,
  }));
  const catalog = { byToken: new Map(items.map((s) => [s.token, s])), resourcesById: new Map() };
  assert.match(issueSourceLabel(bindings, 'b0', catalog), /Source 1 · Edge Alpha · Output · load/);
  assert.match(issueSourceLabel(bindings, 'b1', catalog), /Source 2 · Edge Beta · Output · load/);
  assert.match(issueSourceLabel([bindings[1]], 'b1', catalog), /Source 1 · Edge Beta/);
  assert.equal(issueSourceLabel(bindings, 'b1', { ...catalog, byToken: new Map() }), 'Source 2 · Output · load');
  assert.equal(issueSourceLabel(bindings, 'unknown', catalog), 'Source unknown');
});

test('validation keeps six warning links distinct across three charts and four model fields', () => {
  const items = ['flow', 'pressure', 'speed', 'power'].map((field, i) => item({
    kind: 'model_field', token: 'mod:m' + (i % 2) + ':' + field, model_id: 'm' + (i % 2),
    field_path: field, key: field, origin_label: i % 2 ? 'Edge Beta' : 'Edge Alpha',
  }));
  const catalog = { byToken: new Map(items.map(s => [s.token, s])), resourcesById: new Map() };
  const rows = [[0, 1], [2, 3], [1, 0]].flatMap((fields, chart) => {
    const bindings = fields.map((field, i) => ({
      id: 'link-' + chart + '-' + i, label: 'Output', source: items[field].source!,
      unit: null, color: null, scale: 1, offset: 0,
    }));
    return bindings.map(b => issueSourceLabel(bindings, b.id, catalog));
  });
  assert.deepEqual(rows, [
    'Source 1 · Edge Alpha · Output · flow', 'Source 2 · Edge Beta · Output · pressure',
    'Source 1 · Edge Alpha · Output · speed', 'Source 2 · Edge Beta · Output · power',
    'Source 1 · Edge Beta · Output · pressure', 'Source 2 · Edge Alpha · Output · flow',
  ]);
});

test('Studio never assigns an equipment group to an independent model field or repeats its path', () => {
  const model = 'Line summary · Combined';
  const title = model + ' · output.rate';
  const value = item({
    kind: 'model_field', token: 'mod:m:output.rate', model_id: 'm', model_name: model, field_path: 'output.rate',
    label: title, key: 'output.rate', resource_id: 'meter',
  });
  const resource = { id: 'meter', name: 'Meter', parent_id: null, path: ['Area'], code: 'M', type_key: 'unit', origin_label: 'Unrelated site' };
  const catalog = { byToken: new Map([[value.token, value]]), resourcesById: new Map([[resource.id, resource]]) };
  const binding = { id: 'slot', source: value.source!, label: 'Throughput', unit: null, color: null, scale: 1, offset: 0 };
  assert.equal(issueSourceLabel([binding], 'slot', catalog), 'Source 1 · Throughput · ' + title);
  value.provenance = { origin_label: 'Known site' };
  assert.equal(issueSourceLabel([{ ...binding, label: title }], 'slot', catalog), 'Source 1 · Known site · ' + title);
  const sensor = item({ kind: 'signal', token: 'rate', resource_id: 'meter', key: 'rate' });
  catalog.byToken.set(sensor.token, sensor);
  assert.equal(issueSourceLabel([{ ...binding, source: sensor.source! }], 'slot', catalog),
    'Source 1 · Unrelated site · Area · Meter · Throughput · rate');
});
