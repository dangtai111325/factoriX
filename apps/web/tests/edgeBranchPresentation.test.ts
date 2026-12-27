import test from 'node:test';
import assert from 'node:assert/strict';
import { edgeBranchPresentation, edgeBranchContainerStyle, edgeBranchRowStyle, mountedResourceType, visibleEdgeBranch } from '../src/components/tree/edgeBranchPresentation';

const rows = [
  { id: 'enterprise' },
  { id: 'area', parent_id: 'enterprise' },
  { id: 'branch-alpha', parent_id: 'area', origin_installation_id: 'origin-a', edge_label: 'Edge Alpha', mirrored: true },
  { id: 'line-a', parent_id: 'branch-alpha', origin_installation_id: 'origin-a', mirrored: true },
  { id: 'machine-a', parent_id: 'line-a', mirrored: true },
  { id: 'branch-beta', parent_id: 'area', originInstallationId: 'origin-b', edgeLabel: 'Edge Beta', readOnly: true },
  { id: 'machine-b', parentId: 'branch-beta', originInstallationId: 'origin-b', readOnly: true },
  { id: 'local-child', parentId: 'branch-alpha', mirrored: false },
  { id: 'unknown-mirror', mirrored: true, edge_label: 'Edge Alpha' },
];

test('Center branch follows real origin identity and verified parent links, never an Edge display name', () => {
  const branches = edgeBranchPresentation(rows, true);
  for (const id of ['branch-alpha', 'line-a', 'machine-a']) {
    assert.equal(branches.get(id)?.originId, 'origin-a');
    assert.equal(branches.get(id)?.label, 'Edge Alpha');
    assert.deepEqual(branches.get(id)?.colors, branches.get('branch-alpha')?.colors);
  }
  assert.equal(branches.get('branch-beta')?.label, 'Edge Beta');
  assert.equal(branches.get('machine-b')?.originId, 'origin-b');
  assert.equal(branches.get('branch-alpha')?.colors.accent, '#1D4ED8');
  assert.equal(branches.get('branch-beta')?.colors.accent, '#C2410C');
  assert.equal(branches.get('branch-alpha')?.isRoot, true);
  assert.equal(branches.get('branch-beta')?.isRoot, true);
  assert.equal(branches.get('machine-a')?.isRoot, false);
  for (const id of ['enterprise', 'area', 'local-child', 'unknown-mirror']) assert.equal(branches.has(id), false);
  assert.equal(edgeBranchPresentation(rows, false).size, 0);
  assert.deepEqual(edgeBranchRowStyle(undefined), {});
});

test('origin assignment remains stable when resource order changes and labels change', () => {
  const first = edgeBranchPresentation(rows, true);
  const shuffled = rows.slice().reverse().map((row) => ({ ...row, edge_label: 'Renamed Edge' }));
  const second = edgeBranchPresentation(shuffled, true);
  for (const [id, branch] of first) assert.deepEqual(second.get(id)?.colors, branch.colors);
});

test('presentation supplements a matching mapped ID without coloring an unrelated local resource', () => {
  const branches = edgeBranchPresentation([
    { id: 'local', name: 'Plant' },
    { id: 'plant', name: 'Plant', mirrored: true },
    { id: 'plant', origin_installation_id: 'origin-actual', edge_label: 'Edge actual', mirrored: true },
    { id: 'descendant', parentId: 'plant', readOnly: true },
    { id: 'foreign', parentId: 'plant', origin_installation_id: 'other-edge', mirrored: true },
  ], true);
  assert.equal(branches.has('local'), false);
  assert.equal(branches.get('plant')?.label, 'Edge actual');
  assert.equal(branches.get('descendant')?.originId, 'origin-actual');
  assert.equal(branches.get('foreign')?.originId, 'other-edge');
  assert.equal(branches.get('foreign')?.isRoot, true);
});

test('many installations receive different accents, including collisions and repeated display names', () => {
  const origins = Array.from({ length: 40 }, (_, index) => ({
    id: `resource-${index}`,
    origin_installation_id: `uuid-${index}`,
    edge_label: 'Identical Edge name',
    mirrored: true,
  }));
  const first = edgeBranchPresentation(origins, true);
  const second = edgeBranchPresentation(origins.slice().reverse(), true);
  assert.equal(new Set([...first.values()].map((branch) => branch.colors.accent)).size, origins.length);
  assert.equal(new Set([...first.values()].map((branch) => branch.label)).size, origins.length);
  for (const [id, branch] of first) assert.deepEqual(second.get(id), branch);
});

// Calculate the contrast ratio of the explicit hex and generated HSL palette values.
function rgb(color: string): number[] {
  if (color.startsWith('#')) return [1, 3, 5].map((offset) => parseInt(color.slice(offset, offset + 2), 16) / 255);
  const match = /^hsl\(([\d.]+) ([\d.]+)% ([\d.]+)%\)$/.exec(color);
  assert.ok(match, color);
  const h = Number(match[1]) / 60, s = Number(match[2]) / 100, l = Number(match[3]) / 100;
  const c = (1 - Math.abs(2 * l - 1)) * s, x = c * (1 - Math.abs(h % 2 - 1)), m = l - c / 2;
  const triples = [[c, x, 0], [x, c, 0], [0, c, x], [0, x, c], [x, 0, c], [c, 0, x]];
  return triples[Math.floor(h)].map((channel) => channel + m);
}
function contrast(a: string, b: string): number {
  const luminance = (color: string) => rgb(color)
    .map((v) => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
    .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
  const left = luminance(a), right = luminance(b);
  return (Math.max(left, right) + 0.05) / (Math.min(left, right) + 0.05);
}

test('branch labels and accents remain readable on normal and selected backgrounds', () => {
  const origins = Array.from({ length: 35 }, (_, index) => ({ id: String(index), origin_installation_id: `id-${index}` }));
  for (const branch of edgeBranchPresentation(origins, true).values()) {
    const { colors } = branch;
    assert.ok(contrast(colors.label, colors.selectedBackground) >= 4.5, colors.label);
    assert.ok(contrast(colors.accent, colors.background) >= 3, colors.accent);
    assert.ok(contrast(colors.accent, colors.selectedBackground) >= 3, colors.accent);
    assert.notEqual(edgeBranchRowStyle(branch, false).backgroundColor, edgeBranchRowStyle(branch, true).backgroundColor);
    assert.equal(edgeBranchRowStyle(branch).borderInlineStart, undefined);
    assert.equal(edgeBranchRowStyle(branch, true).borderRadius, 0);
    assert.equal(edgeBranchContainerStyle(branch).borderInlineStart, `3px solid ${colors.accent}`);
  }
});


test('only the mounted branch wrapper draws the continuous stripe', () => {
  const branches = edgeBranchPresentation(rows, true);
  const root = branches.get('branch-alpha')!;
  const child = branches.get('machine-a')!;
  assert.equal(edgeBranchContainerStyle(root).borderInlineStart, '3px solid #1D4ED8');
  assert.deepEqual(edgeBranchContainerStyle(child), {});
  assert.equal(edgeBranchRowStyle(root).borderInlineStart, undefined);
  assert.equal(edgeBranchRowStyle(child).borderInlineStart, undefined);
  assert.equal(visibleEdgeBranch(child, true)?.isRoot, false);
  assert.equal(visibleEdgeBranch(child, false)?.isRoot, true);
  assert.deepEqual(edgeBranchContainerStyle(undefined), {});
});

test('mounted placeholder resources retain their real type before the full catalog arrives', () => {
  assert.equal(mountedResourceType('plant'), 'plant');
  assert.equal(mountedResourceType(' PLANT '), 'plant');
  assert.equal(mountedResourceType('functional_position'), 'functional_position');
  assert.equal(mountedResourceType('custom_pressure_station'), 'custom_pressure_station');
  assert.equal(mountedResourceType(''), '');
});
