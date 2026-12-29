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

test('starter descriptions, device labels and solid lines match their process roles', () => {
  const map = fixture();
  const samples = drawings.map((drawing) => {
    const objects = startDrawing(emptyCanvasDocument(), map, drawing).objects!;
    const devices = objects.filter(o => o.kind === 'symbol');
    const symbols = new Map(devices.map(o => [o.id, o.symbol_ref!.id]));
    const links = objects.filter(o => o.kind === 'connector');
    assert.ok(devices.every(o => o.style.show_label));
    assert.ok(links.every(o => o.style.dash === ''));
    return {
      title: drawing.title,
      description: drawing.description,
      devices: devices.map(o => [o.symbol_ref!.id, o.label]),
      links: links.map(o => [
        symbols.get(o.from!.object_id!), o.from!.port_id, symbols.get(o.to!.object_id!), o.to!.port_id,
        o.label, o.style.stroke_width,
      ]),
    };
  });
  assert.deepEqual(samples, [
    {
      title: 'Differential pressure',
      description: 'Follow the high- and low-pressure connections from the orifice plate to PDT-101.',
      devices: [
        ['transmitter_dp', 'PDT-101'],
        ['orifice_plate', 'ORIFICE PLATE'],
        ['valve_gate', 'ISOLATION VALVE'],
        ['valve_control', 'CONTROL VALVE'],
      ],
      links: [
        ['orifice_plate', 'upstream', 'transmitter_dp', 'high', 'HIGH-PRESSURE TAP', 1],
        ['orifice_plate', 'downstream', 'transmitter_dp', 'low', 'LOW-PRESSURE TAP', 1],
        ['valve_gate', 'out', 'orifice_plate', 'in', 'UPSTREAM', 4],
        ['orifice_plate', 'out', 'valve_control', 'in', 'DOWNSTREAM', 4],
      ],
    },
    {
      title: 'Water transfer',
      description: 'Trace water from TK-201 through P-201, the check valve and the flow meter.',
      devices: [
        ['pump_centrifugal', 'P-201'],
        ['vessel_vertical', 'TK-201'],
        ['valve_check', 'CHECK VALVE'],
        ['meter_flow', 'FLOW METER'],
      ],
      links: [
        ['vessel_vertical', 'right', 'pump_centrifugal', 'inlet', 'SUCTION', 4],
        ['pump_centrifugal', 'outlet', 'valve_check', 'in', 'DISCHARGE', 4],
        ['valve_check', 'out', 'meter_flow', 'in', 'DELIVERY', 4],
      ],
    },
    {
      title: 'Condensate return',
      description: 'Follow condensate through the Y-strainer, steam trap, sight glass and check valve.',
      devices: [
        ['steam_trap', 'STEAM TRAP'],
        ['strainer_y', 'Y-STRAINER'],
        ['sight_glass', 'SIGHT GLASS'],
        ['valve_check', 'CHECK VALVE'],
      ],
      links: [
        ['strainer_y', 'out', 'steam_trap', 'in', 'TRAP INLET', 4],
        ['steam_trap', 'out', 'sight_glass', 'in', 'CONDENSATE', 4],
        ['sight_glass', 'out', 'valve_check', 'in', 'RETURN', 4],
      ],
    },
  ]);
});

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
