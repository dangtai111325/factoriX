import test from 'node:test';
import assert from 'node:assert/strict';
import {
  activeReferenceEdges,
  allowedChildTypes,
  buildAttributesPayload,
  confirmedMove,
  undoResourceMove,
  confirmResourceCreation,
  formatAttributeValue,
  incomingReferences,
  isMirroredResource,
  outgoingReferences,
  parseAttributeInput,
  possibleParents,
  promotionDestination,
  resolveHierarchySelection,
  referencePathsFor,
  resourceDisplayPath,
  uniqueResourcesById,
  type AttributeEditorRow,
  type ResourceRelationEdge,
} from '../src/utils/resourceHierarchy';
import type { ResourceNode } from '../src/types';

function node(id: string, parentId?: string, extra: Partial<ResourceNode> = {}): ResourceNode {
  return { id, code: id, name: id, type: 'machine', status: 'idle', parentId, ...extra };
}

function row(partial: Partial<AttributeEditorRow> & Pick<AttributeEditorRow, 'key'>): AttributeEditorRow {
  return {
    type: 'text',
    valueText: '',
    inherit: true,
    unit: '',
    optionsText: '',
    hasLocal: false,
    definedLocally: false,
    resetToInherited: false,
    inheritedValueText: '',
    inheritedFromName: null,
    ...partial,
  };
}

test('mirrored resources are detected and excluded from possible parents', () => {
  assert.equal(isMirroredResource({ id: 'm1', mirrored: true }), true);
  assert.equal(isMirroredResource({ id: 'm2', read_only: 'true' }), true);
  assert.equal(isMirroredResource({ id: 'm3', attributes: { read_only: 'true' } }), true);
  assert.equal(isMirroredResource(node('local')), false);

  const resources = [
    node('root', undefined, { name: 'Root', type: 'enterprise' }),
    node('line-a', 'root', { name: 'Line A', type: 'line' }),
    node('line-b', 'root', { name: 'Line B', type: 'line' }),
    node('machine', 'line-a', { name: 'Main unit', type: 'machine' }),
    node('child', 'machine', { name: 'Sub unit', type: 'machine' }),
    node('mirror', 'line-b', { name: 'Mirror', type: 'machine', attributes: { read_only: 'true' } }),
  ];
  const ids = possibleParents(resources, 'machine').map((item) => item.id);
  assert.deepEqual(ids.sort(), ['line-a', 'line-b', 'root']);
  assert.equal(ids.includes('machine'), false);
  assert.equal(ids.includes('child'), false);
  assert.equal(ids.includes('mirror'), false);
});

test('shared asset rows are deduplicated by id preserving first occurrence', () => {
  const first = node('shared', undefined, { name: 'First' });
  const dup = node('shared', undefined, { name: 'Duplicate' });
  const other = node('other');
  const unique = uniqueResourcesById([first, dup, other]);
  assert.deepEqual(unique.map((item) => item.id), ['shared', 'other']);
  assert.equal(unique[0].name, 'First');
});

test('secondary REFERENCES edges stay separate from primary containment', () => {
  const edges: ResourceRelationEdge[] = [
    { id: 'r1', from_id: 'line-b', to_id: 'shared', relation_code: 'REFERENCES', from_name: 'Line B', from_path: 'F/LINE-B' },
    { id: 'r2', from_id: 'line-c', to_id: 'shared', relation_code: 'REFERENCES', valid_to: '2026-01-01T00:00:00Z' },
    { id: 'c1', from_id: 'line-b', to_id: 'shared', relation_code: 'CONTAINS' },
  ];
  const resources = [
    node('f', undefined, { name: 'Factory' }),
    node('line-b', 'f', { name: 'Line B' }),
    node('line-a', 'f', { name: 'Line A' }),
    node('shared', 'line-a', { name: 'Shared Machine' }),
  ];
  assert.deepEqual(activeReferenceEdges(edges).map((edge) => edge.id), ['r1']);
  assert.deepEqual(incomingReferences(edges, 'shared').map((edge) => edge.id), ['r1']);
  assert.deepEqual(outgoingReferences(edges, 'line-b').map((edge) => edge.id), ['r1']);
  assert.equal(resourceDisplayPath(resources, 'shared'), 'Factory › Line A › Shared Machine');

  const paths = referencePathsFor(resources, edges, 'shared');
  assert.equal(paths.length, 1);
  assert.equal(paths[0].anchorId, 'line-b');
  assert.equal(paths[0].anchorPath, 'F/LINE-B');
  assert.equal(paths[0].path, 'F/LINE-B → Shared Machine');
});

test('typed attribute parsing preserves numbers, booleans, dates and enum options', () => {
  assert.deepEqual(parseAttributeInput('number', ' 250 '), { ok: true, value: 250 });
  assert.deepEqual(parseAttributeInput('boolean', 'false'), { ok: true, value: false });
  assert.deepEqual(parseAttributeInput('text', 'Siemens'), { ok: true, value: 'Siemens' });
  assert.deepEqual(parseAttributeInput('date', '2026-02-28'), { ok: true, value: '2026-02-28' });
  assert.equal(parseAttributeInput('date', '2026-02-30').ok, false);
  assert.deepEqual(parseAttributeInput('enum', 'manual', ['manual', 'automatic']), { ok: true, value: 'manual' });
  assert.equal(parseAttributeInput('enum', 'other', ['manual', 'automatic']).ok, false);
  assert.equal(parseAttributeInput('number', 'not-a-number').ok, false);
  assert.deepEqual(parseAttributeInput('text', '   '), { ok: true, value: undefined });
  assert.equal(formatAttributeValue(false), 'false');
  assert.equal(formatAttributeValue(250), '250');
});

test('buildAttributesPayload skips untouched inherited rows and emits overrides/resets', () => {
  const untouchedInherited = row({
    key: 'company',
    valueText: 'Operations',
    inheritedValueText: 'Operations',
    inheritedFromName: 'Enterprise',
  });
  const skipped = buildAttributesPayload([untouchedInherited]);
  assert.equal(skipped.ok, true);
  assert.deepEqual(skipped.ok && skipped.attributes, []);

  const powerOverride = row({
    key: 'rated_power_kw',
    type: 'number',
    valueText: '250',
    inheritedValueText: '100',
    unit: 'kW',
    hasLocal: true,
    definedLocally: true,
    inheritedFromName: 'Line A',
  });
  const enabledOverride = row({
    key: 'enabled',
    type: 'boolean',
    valueText: 'false',
    inheritedValueText: 'true',
    hasLocal: true,
    definedLocally: true,
    inherit: false,
  });
  const resetRow = row({
    key: 'timezone',
    valueText: 'Asia/Ho_Chi_Minh',
    inheritedValueText: 'Asia/Ho_Chi_Minh',
    hasLocal: false,
    definedLocally: true,
    resetToInherited: true,
    inheritedFromName: 'Parent group',
  });
  const enumRow = row({
    key: 'mode',
    type: 'enum',
    valueText: 'automatic',
    inheritedValueText: 'manual',
    optionsText: 'manual, automatic',
    hasLocal: true,
    definedLocally: true,
  });
  const built = buildAttributesPayload([powerOverride, enabledOverride, resetRow, enumRow]);
  assert.equal(built.ok, true);
  if (!built.ok) return;
  const byKey = new Map(built.attributes.map((item) => [item.key, item]));
  assert.deepEqual(byKey.get('rated_power_kw'), {
    key: 'rated_power_kw',
    type: 'number',
    inherit: true,
    unit: 'kW',
    options: null,
    value: 250,
  });
  assert.equal(byKey.get('enabled')?.value, false);
  assert.equal(byKey.get('enabled')?.inherit, false);
  assert.equal(byKey.get('timezone')?.reset_to_inherited, true);
  assert.equal(byKey.get('timezone')?.value, undefined);
  assert.deepEqual(byKey.get('mode')?.options, ['manual', 'automatic']);
  assert.equal(byKey.get('mode')?.value, 'automatic');
});

test('buildAttributesPayload rejects duplicates, bad names and missing enum options', () => {
  assert.equal(buildAttributesPayload([row({ key: 'dup', valueText: 'a', hasLocal: true }), row({ key: 'dup', valueText: 'b', hasLocal: true })]).ok, false);
  assert.equal(buildAttributesPayload([row({ key: '_secret', valueText: 'x', hasLocal: true })]).ok, false);
  assert.equal(buildAttributesPayload([row({ key: 'mode', type: 'enum', optionsText: '', valueText: 'x', hasLocal: true })]).ok, false);
});

test('the insertion picker suggests Area under Enterprise and Plant under Area', () => {
  assert.ok(allowedChildTypes('enterprise').includes('area'));
  assert.ok(allowedChildTypes('area').includes('plant'));
  assert.ok(allowedChildTypes('enterprise').includes('site'));
});


test('promotion destination stays unknown until impact for the current resource arrives', () => {
  assert.equal(promotionDestination('cell-a', null), null);
  assert.equal(promotionDestination('cell-b', { resource_id: 'cell-a', parent_id: null }), null);
  assert.equal(promotionDestination('cell-a', { resource_id: 'cell-a' }), null);
  assert.equal(promotionDestination('cell-a', { resource_id: 'cell-a', parent_id: null }), 'the top level');
  assert.equal(promotionDestination('cell-a', { resource_id: 'cell-a', parent_id: 'line', parent_name: 'Line A' }), 'Line A');
  assert.equal(promotionDestination('cell-a', { resource_id: 'cell-a', parent_id: 'line' }), 'its parent');
});

test('a later selection survives removal of the previously selected resource', () => {
  const line = node('line');
  const previouslySelected = node('cell-a', 'line');
  const next = node('cell-b', 'line');
  const refreshed = [line, next];

  assert.equal(resolveHierarchySelection(refreshed, 'cell-b', previouslySelected)?.id, 'cell-b');
  assert.equal(resolveHierarchySelection(refreshed, 'cell-a', previouslySelected)?.id, 'line');
  assert.equal(resolveHierarchySelection(refreshed, 'line', next)?.id, 'line');
  assert.equal(resolveHierarchySelection([], 'cell-a', previouslySelected), undefined);
});

test('Undo uses the move receipt version even if the original list is stale', () => {
  const before = node('M', 'A', { attributes: { version: '7' } });
  const moved = confirmedMove(before, 'B', { id: 'M', parent_id: 'B', version: 8 });
  assert.equal(moved?.attributes?.version, '8');
  assert.equal(moved?.parentId, 'B');
  assert.equal(before.attributes?.version, '7');
  const undone = confirmedMove(moved!, 'A', { id: 'M', parent_id: 'A', version: 9 });
  assert.equal(undone?.attributes?.version, '9');
  for (const receipt of [undefined, { id: 'other', parent_id: 'B', version: 8 },
    { id: 'M', parent_id: 'A', version: 8 }, { id: 'M', parent_id: 'B', version: 7 },
    { id: 'M', parent_id: 'B', version: 9 }]) {
    assert.equal(confirmedMove(before, 'B', receipt), undefined);
  }
});

test('confirmed site survives a failed scope reload without offering another create', async () => {
  const site = { id: 'site-root' };
  assert.deepEqual(await confirmResourceCreation(site, async () => { throw Error('offline'); }),
    { id: 'site-root', reloadFailed: true });
  assert.deepEqual(await confirmResourceCreation(site, async () => {}), { id: 'site-root', reloadFailed: false });
  assert.deepEqual(await confirmResourceCreation(site), { id: 'site-root', reloadFailed: false });
  await assert.rejects(() => confirmResourceCreation(null), /Reload the model/);
  await assert.rejects(() => confirmResourceCreation({ id: '  ' }), /Reload the model/);
});

test('Undo checks parent and version, and never retries against a newer revision', async () => {
  const moved = node('M', 'B', { attributes: { version: '8' } });
  let current = { id: 'M', parent_id: 'B', version: 8 };
  const read = async () => current;
  let writes = 0;
  const move = async (resource: ResourceNode, parent: string) => {
    writes++;
    if (Number(resource.attributes?.version) !== current.version) return { success: false, error: 'Conflict' };
    current = { ...current, parent_id: parent, version: current.version + 1 };
    return { success: true };
  };
  for (const changed of [{ parent_id: 'C', version: 8 }, { parent_id: 'B', version: 9 }]) {
    current = { id: 'M', ...changed };
    const result = await undoResourceMove(moved, 'A', read, move);
    assert.equal(result.success, false);
    assert.match(result.error!, /changed/);
    assert.equal(writes, 0);
  }
  current = { id: 'M', parent_id: 'B', version: 8 };
  const race = await undoResourceMove(moved, 'A', read, (resource, parent) => {
    current = { id: 'M', parent_id: 'C', version: 9 };
    return move(resource, parent);
  });
  assert.deepEqual(race, { success: false, error: 'Conflict' });
  assert.equal(writes, 1);
  assert.equal(current.parent_id, 'C');
  current = { id: 'M', parent_id: 'B', version: 8 };
  assert.equal((await undoResourceMove(moved, 'A', read, move)).success, true);
  assert.deepEqual(current, { id: 'M', parent_id: 'A', version: 9 });
});
