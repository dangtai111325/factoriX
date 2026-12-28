/** Editable monitoring sketches. No customer addresses, commands or inferred live bindings. */
import { createCanvasConnectorObject, createCanvasSymbolObject, MAX_CANVAS_OBJECTS } from '../document';
import type { CanvasObject, DashboardDocument, SymbolManifest } from '../types';

type Device = [symbol: string, label: string, x: number, y: number];
type Link = [source: number, from: string, destination: number, to: string, label: string, sense?: boolean];
interface Drawing {
  title: string;
  description: string;
  devices: Device[];
  links: Link[];
}

export const drawings: Drawing[] = [
  {
    title: 'Differential pressure',
    description: 'Trace both taps from an orifice plate to the transmitter.',
    devices: [
      ['transmitter_dp', 'PDT-101', 360, 32],
      ['orifice_plate', 'FE-101', 360, 268],
      ['valve_gate', 'Isolation', 100, 268],
      ['valve_control', 'Control valve', 640, 252],
    ],
    links: [
      [1, 'upstream', 0, 'high', 'High side', true],
      [1, 'downstream', 0, 'low', 'Low side', true],
      [2, 'out', 1, 'in', 'Upstream'],
      [1, 'out', 3, 'in', 'Downstream'],
    ],
  },
  {
    title: 'Water transfer',
    description: 'Follow a tank, pump, check valve and flow meter.',
    devices: [
      ['pump_centrifugal', 'P-201', 271, 170],
      ['vessel_vertical', 'TK-201', 52, 144],
      ['valve_check', 'Check valve', 498, 145],
      ['meter_flow', 'FT-201', 696, 140],
    ],
    links: [
      [1, 'right', 0, 'inlet', 'Suction'],
      [0, 'outlet', 2, 'in', 'Discharge'],
      [2, 'out', 3, 'in', 'Delivery'],
    ],
  },
  {
    title: 'Condensate return',
    description: 'Monitor a strainer, steam trap, sight glass and check valve.',
    devices: [
      ['steam_trap', 'ST-301', 278, 176],
      ['strainer_y', 'Y strainer', 44, 182],
      ['sight_glass', 'Sight glass', 484, 174],
      ['valve_check', 'Check valve', 696, 173],
    ],
    links: [
      [1, 'out', 0, 'in', 'Trap inlet'],
      [0, 'out', 2, 'in', 'Condensate'],
      [2, 'out', 3, 'in', 'Return'],
    ],
  },
];

export function canStart(
  doc: DashboardDocument, symbols: Map<string, SymbolManifest>, drawing: Drawing, limit = MAX_CANVAS_OBJECTS,
): boolean {
  const cfg = doc.settings.canvas;
  if (doc.settings.layout_mode !== 'canvas' || !cfg || cfg.width < 840 || cfg.height < 420 ||
      doc.widgets.length || doc.objects?.length || limit < drawing.devices.length + drawing.links.length) return false;
  const hasPort = (index: number, port: string) =>
    symbols.get(drawing.devices[index][0])?.ports.some((p) => p.id === port) === true;
  return drawing.devices.every(([id]) => symbols.has(id)) &&
    drawing.links.every(([a, from, b, to]) => hasPort(a, from) && hasPort(b, to));
}

/** One document edit so one Undo restores the original empty canvas. */
export function startDrawing(
  doc: DashboardDocument, symbols: Map<string, SymbolManifest>, drawing: Drawing, limit?: number,
): DashboardDocument {
  if (!canStart(doc, symbols, drawing, limit)) return doc;
  const cfg = doc.settings.canvas!;
  const scale = Math.min(cfg.width / 840, cfg.height / 420, 3);
  const left = (cfg.width - 840 * scale) / 2;
  const top = (cfg.height - 420 * scale) / 2;
  const objects: CanvasObject[] = [];
  const next = { ...doc, objects };
  for (const [id, label, x, y] of drawing.devices) {
    const node = createCanvasSymbolObject(next, symbols.get(id)!, undefined, true);
    node.label = label;
    node.geometry = { ...node.geometry, x: left + x * scale, y: top + y * scale,
      w: node.geometry.w * scale, h: node.geometry.h * scale };
    objects.push(node);
  }
  for (const [a, from, b, to, label, sense] of drawing.links) {
    const link = createCanvasConnectorObject(next, { object_id: objects[a].id, port_id: from },
      { object_id: objects[b].id, port_id: to });
    link.anchor_geometry = 'rotated';
    link.label = label;
    if (sense) link.style = { ...link.style, dash: '6 4', stroke_width: 2 };
    objects.push(link);
  }
  return next;
}
