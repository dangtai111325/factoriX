/** Editable monitoring sketches. No customer addresses, commands or inferred live bindings. */
import { createCanvasConnectorObject, createCanvasSymbolObject, MAX_CANVAS_OBJECTS } from '../document';
import type { CanvasObject, DashboardDocument, SymbolManifest } from '../types';

type Device = [symbol: string, label: string, x: number, y: number, fontSize?: number];
type Link = [source: number, from: string, destination: number, to: string, label: string, strokeWidth: 1 | 4];
interface Drawing {
  title: string;
  description: string;
  devices: Device[];
  links: Link[];
}

export const drawings: Drawing[] = [
  {
    title: 'Differential pressure',
    description: 'Follow the high- and low-pressure connections from the orifice plate to PDT-101.',
    devices: [
      // Keep the tag between the two pressure taps on the smallest canvas.
      ['transmitter_dp', 'PDT-101', 360, 32, 11],
      ['orifice_plate', 'ORIFICE PLATE', 360, 268],
      ['valve_gate', 'ISOLATION VALVE', 100, 268],
      ['valve_control', 'CONTROL VALVE', 640, 252],
    ],
    links: [
      [1, 'upstream', 0, 'high', 'HIGH-PRESSURE TAP', 1],
      [1, 'downstream', 0, 'low', 'LOW-PRESSURE TAP', 1],
      [2, 'out', 1, 'in', 'UPSTREAM', 4],
      [1, 'out', 3, 'in', 'DOWNSTREAM', 4],
    ],
  },
  {
    title: 'Water transfer',
    description: 'Trace water from TK-201 through P-201, the check valve and the flow meter.',
    devices: [
      ['pump_centrifugal', 'P-201', 271, 170],
      ['vessel_vertical', 'TK-201', 52, 144],
      ['valve_check', 'CHECK VALVE', 498, 145],
      ['meter_flow', 'FLOW METER', 696, 140],
    ],
    links: [
      [1, 'right', 0, 'inlet', 'SUCTION', 4],
      [0, 'outlet', 2, 'in', 'DISCHARGE', 4],
      [2, 'out', 3, 'in', 'DELIVERY', 4],
    ],
  },
  {
    title: 'Condensate return',
    description: 'Follow condensate through the Y-strainer, steam trap, sight glass and check valve.',
    devices: [
      ['steam_trap', 'STEAM TRAP', 278, 176],
      ['strainer_y', 'Y-STRAINER', 44, 182],
      ['sight_glass', 'SIGHT GLASS', 484, 174],
      ['valve_check', 'CHECK VALVE', 696, 173],
    ],
    links: [
      [1, 'out', 0, 'in', 'TRAP INLET', 4],
      [0, 'out', 2, 'in', 'CONDENSATE', 4],
      [2, 'out', 3, 'in', 'RETURN', 4],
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
  for (const [id, label, x, y, fontSize] of drawing.devices) {
    const node = createCanvasSymbolObject(next, symbols.get(id)!, undefined, true);
    node.label = label;
    if (fontSize !== undefined) node.style.font_size = fontSize;
    node.geometry = { ...node.geometry, x: left + x * scale, y: top + y * scale,
      w: node.geometry.w * scale, h: node.geometry.h * scale };
    objects.push(node);
  }
  for (const [a, from, b, to, label, strokeWidth] of drawing.links) {
    const link = createCanvasConnectorObject(next, { object_id: objects[a].id, port_id: from },
      { object_id: objects[b].id, port_id: to });
    link.anchor_geometry = 'rotated';
    link.label = label;
    link.style = { ...link.style, dash: '', stroke_width: strokeWidth };
    objects.push(link);
  }
  return next;
}
