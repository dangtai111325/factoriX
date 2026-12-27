import test from 'node:test';
import assert from 'node:assert/strict';
import type { DashboardExport, DashboardImportResult, SourceCatalog, SourceItem } from '../src/features/dashboard/types';
import { importContents, importWarnings, mappedDraft, parsePortable, portableDashboard, proposals } from '../src/features/dashboard/portableDashboard';

const signal = (id: string, origin?: string): SourceItem => ({
  kind: 'signal', token: id, resource_id: 'asset', key: 'mass', value_type: 'float64',
  source: { kind: 'signal', signal_id: id }, unit: 'kg', origin_installation_id: origin,
} as SourceItem);
const catalog = (...items: SourceItem[]): SourceCatalog => ({
  items, models: [], resources: [{ id: 'asset', code: 'UNIT-SOURCE', path: 'Changed parent' }],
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

test('prefix replacement is literal, scoped and opt-in, with no fallback across type or unit', () => {
  const original = { ...bundle, roles: [{ ...bundle.roles[0], key: 's7_mass' }] };
  const local = catalog(signal('local'));
  const rule = { from: 's7_', to: '' };
  assert.equal(proposals(original, local, 'local')[0].status, 'Unresolved');
  assert.equal(proposals(original, local, 'local', rule)[0].item?.token, 'local');
  for (const change of [{ value_type: 'int64' }, { unit: null }, { key: 's7_mass' }]) {
    const incompatible = catalog({ ...signal('other'), ...change });
    assert.equal(proposals(original, incompatible, 'local', rule)[0].status, 'Unresolved');
  }
  assert.equal(proposals(original, local, 'local', { from: 's._', to: '' })[0].status, 'Unresolved');
  assert.equal(original.roles[0].key, 's7_mass');
});

test('comma-separated prefixes use longest match once and disclose incompatible units without binding', () => {
  const model = { ...bundle, roles: [{ ...bundle.roles[0], key: 'src_raw_mass' }] };
  const rule = { from: 'src_, s7_, src_raw_', to: '' };
  const local = signal('local');
  assert.equal(proposals(model, catalog(local), 'local', rule)[0].status, 'Matched');
  const [different] = proposals(model, catalog({ ...local, unit: 'V' }), 'local', rule);
  assert.equal(different.item, null);
  assert.match(different.reason, /Unit mismatch .*V/);
  const [wrongType] = proposals(model, catalog({ ...local, value_type: 'bool' }), 'local', rule);
  assert.equal(wrongType.reason, 'Different data type');
});

test('canvas import counts objects and groups unresolved role uses by owner and binding identity', () => {
  assert.equal(importContents({ widgets: [], objects: [{}, {}] }), '2 canvas objects');
  assert.equal(importContents({ widgets: [{}] }), '1 widget');
  const owner = (id: string) => ({ id, bindings: [{ id: 'b', source: { kind: 'role', role: 'input_2' } }] });
  const result = {
    document: { widgets: [], objects: [owner('x'), owner('y')] },
    warnings: ['Review link', ...['x', 'y'].map((widget_id) => ({ code: 'UNBOUND', message: 'Unbound', widget_id, binding_id: 'b' }))],
  } as unknown as DashboardImportResult;
  const rows = proposals(bundle, catalog({ ...signal('new'), unit: null }), 'local');
  assert.deepEqual(importWarnings(result, rows), [
    { message: 'Review link', count: 1 },
    { message: 'UNIT-SOURCE / mass · input_2 · Unit mismatch (source kg, target unset)', count: 2 },
  ]);
});
