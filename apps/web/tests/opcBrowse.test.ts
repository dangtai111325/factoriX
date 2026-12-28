import assert from 'node:assert/strict';
import test from 'node:test';
import { browseNodeLabel, confirmedPath, findBrowsedNodes, objectsPath, rememberFolder, type VisitedFolder } from '../src/pages/06_AddDataWizard/opcBrowse';

const line = [...objectsPath, { nodeId: 'i=103', label: 'Assembly' }];
const node = { node_id: 'ns=3;s=machine', display_name: 'Unit', browse_name: 'machine', node_class: 'Object', has_children: true };

test('accessible names disambiguate repeated machine names and visited-only search resolves exact NodeId parents', () => {
  assert.equal(browseNodeLabel(node), 'Unit (ns=3;s=machine)');
  const other = { ...node, node_id: 'i=9' };
  let visited = rememberFolder([], { path: objectsPath, nodes: [other] });
  assert.equal(findBrowsedNodes(visited, 'machine.temperature').length, 0);
  assert.equal(findBrowsedNodes(visited, node.node_id).length, 0);
  visited = rememberFolder(visited, { path: line, nodes: [node] });
  assert.deepEqual(findBrowsedNodes(visited, 'ns=3;s=mach'), [{ node, path: line }]);
  assert.equal(findBrowsedNodes(visited, 'UNIT').length, 2);
  visited = rememberFolder(visited, { path: line, nodes: [] });
  assert.equal(findBrowsedNodes(visited, 'ns=3').length, 0);
  assert.equal(findBrowsedNodes(visited, '').length, 0);
});

test('a bookmark cannot cross connection, revision or a missing root', () => {
  const remembered = { connection: 'one', version: 5, path: line };
  assert.deepEqual(confirmedPath(remembered, 'one', 5), line);
  assert.equal(confirmedPath(remembered, 'two', 5), null);
  assert.equal(confirmedPath(remembered, 'one', 6), null);
  assert.equal(confirmedPath({ ...remembered, path: line.slice(1) }, 'one', 5), null);
  let folders: VisitedFolder[] = [];
  for (let i = 0; i < 55; i += 1) {
    folders = rememberFolder(folders, { path: [{ nodeId: 'i=' + i, label: String(i) }], nodes: [] });
  }
  assert.equal(folders.length, 40);
  assert.equal(folders[0].path[0].label, '54');
});
