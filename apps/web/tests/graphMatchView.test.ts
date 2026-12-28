import assert from 'node:assert/strict';
import test from 'node:test';
import { assetViewport, graphMatchView, graphZoomTarget } from '../src/pages/04_KnowledgeGraph/graphMatchView';

const resource = { id: 'peer-asset' };
const group = { id: 'telemetry-peer-asset' };
const adjacent = { x: -200, y: 420, width: 560, height: 90 };

test('graph search prioritizes the machine when the pair would center on empty space', () => {
  for (const height of [2960, 6100]) {
    const view = graphMatchView(resource.id, { ...adjacent, height }, 1568, 718);
    assert.deepEqual(view.nodes, [resource]);
  }
  assert.deepEqual(graphMatchView(resource.id, adjacent, 320, 558).nodes, [resource]);
});

test('graph search keeps a nearby group only for the matched origin', () => {
  assert.deepEqual(graphMatchView(resource.id, adjacent, 1100, 558).nodes, [resource, group]);
  assert.deepEqual(graphMatchView(resource.id, null, 1100, 558).nodes, [resource]);
  assert.deepEqual(graphMatchView(resource.id, adjacent, 0, 0).nodes, [resource]);
});

test('large trees open at a readable asset while small trees fit and distant targets remain visible', () => {
  const asset = { x: 320, y: 3700, width: 220, height: 90 };
  for (const width of [350, 1100, 1568]) {
    const viewport = assetViewport({ x: 0, y: 0, width: 2400, height: 8300 }, asset, width, 718);
    assert.ok(viewport.zoom >= 0.8);
    assert.ok(viewport.x + asset.x * viewport.zoom >= 0);
    assert.ok(viewport.x + (asset.x + asset.width) * viewport.zoom <= width);
    assert.equal(viewport.y + (asset.y + asset.height / 2) * viewport.zoom, 359);
  }
  assert.equal(assetViewport(asset, asset, 1100, 718).zoom, 1);
});

test('return from Fit prefers the selected asset, then a visible match or branch without crossing origins', () => {
  const visible = new Set(['root', 'match', 'asset']);
  assert.equal(graphZoomTarget(visible, 'asset', 'match', 'root'), 'asset');
  assert.equal(graphZoomTarget(visible, 'hidden', 'match', 'root'), 'match');
  assert.equal(graphZoomTarget(visible, undefined, 'hidden', 'root'), 'root');
  assert.equal(graphZoomTarget(new Set(), 'hidden'), undefined);
});
