import assert from 'node:assert/strict';
import test from 'node:test';
import { canStart, drawings, startDrawing } from '../src/features/dashboard/canvas/starterDrawings';
import { emptyCanvasDocument, emptyDocument } from '../src/features/dashboard/document';
import type { SymbolManifest } from '../src/features/dashboard/types';

function fixture() {
  const map = new Map<string, SymbolManifest>();
  for (const sketch of drawings) {
    for (const [index, [id]] of sketch.devices.entries()) {
      const names = sketch.links.flatMap(([a, from, b, to]) => a === index ? [from] : b === index ? [to] : []);
      const allPorts = new Set([...(map.get(id)?.ports.map(p => p.id) || []), ...names]);
      map.set(id, { id, version: 1, display_name: id, default_size: { w: 100, h: 100 },
        variants: ['schematic'], ports: [...allPorts].map(name => ({ id: name, x: 0, y: 0 })) } as SymbolManifest);
    }
  }
  return map;
}

test('start process sketches as a single detached edit with no customer data', () => {
  const map = fixture();
  for (const sketch of drawings) {
    const doc = emptyCanvasDocument();
    assert.equal(canStart(doc, map, sketch), true);
    const next = startDrawing(doc, map, sketch);
    assert.deepEqual(doc, emptyCanvasDocument());
    assert.equal(startDrawing(next, map, sketch), next);
    const objects = next.objects!;
    const ids = new Set(objects.map(o => o.id));
    assert.equal(ids.size, sketch.devices.length + sketch.links.length);
    for (const node of objects) {
      assert.deepEqual(node.bindings, []);
      if (node.kind === 'symbol') {
        assert.ok(node.geometry.x >= 0 && node.geometry.x + node.geometry.w <= doc.settings.canvas!.width);
        assert.ok(node.geometry.y >= 0 && node.geometry.y + node.geometry.h <= doc.settings.canvas!.height);
      } else {
        assert.ok(objects.some(o => o.kind === 'symbol' && o.id === node.from!.object_id));
        assert.ok(objects.some(o => o.kind === 'symbol' && o.id === node.to!.object_id));
        assert.equal(node.anchor_geometry, 'rotated');
      }
    }
  }
});

test('do not offer a partial sketch when a capability, port, or space is missing', () => {
  const map = fixture(), sketch = drawings[0], doc = emptyCanvasDocument();
  assert.equal(canStart(emptyDocument(), map, sketch), false);
  assert.equal(canStart(doc, map, sketch, 7), false);
  assert.equal(canStart(doc, new Map(), sketch), false);
  doc.settings.canvas!.height = 300;
  assert.equal(canStart(doc, map, sketch), false);
  map.get('transmitter_dp')!.ports = [];
  assert.equal(canStart(emptyCanvasDocument(), map, sketch), false);
});
