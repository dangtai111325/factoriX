import test from 'node:test';
import assert from 'node:assert/strict';
import type { DashboardExport, SourceCatalog, SourceItem } from '../src/features/dashboard/types';
import { mappedDraft, parsePortable, portableDashboard, proposals } from '../src/features/dashboard/portableDashboard';

const signal = (id: string, origin?: string): SourceItem => ({
  kind: 'signal', token: id, resource_id: 'asset', key: 'feed', value_type: 'float64',
  source: { kind: 'signal', signal_id: id }, unit: 'kg', origin_installation_id: origin,
} as SourceItem);
const catalog = (...items: SourceItem[]): SourceCatalog => ({
  items, models: [], resources: [{ id: 'asset', code: 'KF-301', path: 'Changed parent' }],
} as SourceCatalog);
const source = signal('original');
const data = { format: 'factorix.dashboard', document: {
  variables: [{ default: 'site-id' }], widgets: [{ bindings: [{ source: source.source }] }],
  objects: [{ bindings: [{ source: source.source }, { source: { kind: 'role', role: 'input_1' } }] }],
} } as DashboardExport;
const bundle = portableDashboard(data, catalog(source));

test('portable drafts deduplicate widget and object references and reserve existing roles', () => {
  assert.equal(bundle.roles.length, 1);
  assert.equal(bundle.fixed, 1);
  assert.equal(bundle.roles[0].id, 'input_2');
  assert.equal(bundle.dashboard.document.variables[0].default, null);
  assert.equal(data.document.variables[0].default, 'site-id');
  assert.ok(!JSON.stringify(bundle).includes('original'));
  const items = catalog(signal('new', 'a'), signal('other', 'b'));
  const reviewed = proposals(parsePortable(JSON.parse(JSON.stringify(bundle))), items, 'a');
  const draft = mappedDraft(bundle, reviewed);
  assert.deepEqual(draft.document.widgets[0].bindings[0].source, signal('new').source);
  assert.deepEqual(draft.document.objects?.[0].bindings[0].source, signal('new').source);
  assert.equal(bundle.dashboard.document.widgets[0].bindings[0].source.kind, 'role');
});

test('no guessing across ambiguity, missing grants, origin, asset and unit changes', () => {
  const duplicate = catalog(signal('a'), signal('b'));
  assert.equal(proposals(bundle, duplicate, 'local')[0].status, 'Ambiguous');
  for (const items of [catalog(), catalog(signal('a', 'peer')), catalog({ ...signal('a'), unit: null }),
    catalog({ ...signal('a'), resource_id: null }), catalog({ ...signal('a'), read_only: true })]) {
    const rows = proposals(bundle, items, 'local');
    assert.equal(rows[0].status, 'Unresolved');
    assert.equal(mappedDraft(bundle, rows).document.widgets[0].bindings[0].source.kind, 'role');
  }
  const collision = { ...bundle, roles: [...bundle.roles, { ...bundle.roles[0], id: 'input_3' }] };
  assert.ok(proposals(collision, catalog(signal('target')), 'local').every((r) => r.status === 'Ambiguous'));
  assert.throws(() => portableDashboard(data, catalog()));
  assert.throws(() => parsePortable({ ...bundle, dashboard: data }));
  assert.throws(() => parsePortable({ ...bundle, roles: [] }));
});
