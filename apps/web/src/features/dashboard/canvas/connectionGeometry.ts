/**
 * P&ID canvas connection geometry.
 *
 * Every symbol, shape, label and image exposes 16 fixed anchors: 5 evenly spaced points per side with the
 * four corners shared, so `bbox_00` … `bbox_15` walk the perimeter clockwise from the top-left corner.
 * The same helper resolves anchors, native manifest ports and legacy connectors, so preview, rendering and
 * hit testing can never disagree.
 */
import type { CanvasEndpoint, CanvasGeometry, CanvasObject, SymbolManifest, SymbolPort } from '../types';

/** Convert manifest units once. Unversioned client-created ports retain normalized coordinates. */
export function normalizedPort(manifest: SymbolManifest, port: SymbolPort): [number, number] {
  if (manifest.port_space !== 'view_box_v1') return [port.x, port.y];
  const [x, y, width, height] = manifest.view_box;
  return [(port.x - x) / width, (port.y - y) / height];
}

export const BBOX_PORT_PREFIX = 'bbox_';
export const BBOX_PORT_COUNT = 16;

export interface BboxAnchor {
  id: string;
  nx: number;
  ny: number;
}

export interface BboxTarget {
  objectId: string;
  portId: string;
  distance: number;
}

export const BBOX_ANCHORS: readonly BboxAnchor[] = (() => {
  const steps = [0, 0.25, 0.5, 0.75, 1];
  const points: Array<{ nx: number; ny: number }> = [];
  for (const t of steps) points.push({ nx: t, ny: 0 });
  for (const t of steps.slice(1)) points.push({ nx: 1, ny: t });
  for (const t of [...steps].reverse().slice(1)) points.push({ nx: t, ny: 1 });
  for (const t of [...steps].reverse().slice(1, 4)) points.push({ nx: 0, ny: t });
  return points.map((p, i) => ({ id: `${BBOX_PORT_PREFIX}${String(i).padStart(2, '0')}`, ...p }));
})();

export function isBBoxPort(portId: string | null | undefined): boolean {
  return typeof portId === 'string' && portId.startsWith(BBOX_PORT_PREFIX);
}

export function bboxAnchor(portId: string | null | undefined): BboxAnchor | null {
  if (!isBBoxPort(portId)) return null;
  return BBOX_ANCHORS.find((a) => a.id === portId) ?? null;
}

/** Objects that expose the 16 anchors. Connectors, widgets and groups are never endpoints. */
export function hasBBoxAnchors(obj: CanvasObject): boolean {
  return (obj.kind === 'symbol' || obj.kind === 'shape' || obj.kind === 'label' || obj.kind === 'image') && !obj.hidden;
}

export function canBeConnectionEndpoint(obj: CanvasObject | undefined): boolean {
  return !!obj && hasBBoxAnchors(obj);
}

function rotateAround(nx: number, ny: number, g: CanvasGeometry, rotation: number): [number, number] {
  const dx = (nx - 0.5) * g.w;
  const dy = (ny - 0.5) * g.h;
  if (!rotation) return [g.x + g.w / 2 + dx, g.y + g.h / 2 + dy];
  const rad = (rotation * Math.PI) / 180;
  const cos = Math.cos(rad);
  const sin = Math.sin(rad);
  return [g.x + g.w / 2 + dx * cos - dy * sin, g.y + g.h / 2 + dy * cos + dx * sin];
}

export function bboxAnchorXY(g: CanvasGeometry, portId: string): [number, number] | null {
  const anchor = bboxAnchor(portId);
  if (!anchor) return null;
  return rotateAround(anchor.nx, anchor.ny, g, g.rotation || 0);
}

/**
 * Resolve one connector endpoint. `rotated` is set only on connectors created by the anchor tool, so a
 * legacy connector saved before this feature keeps its exact position on the unrotated box.
 */
export function resolveEndpoint(
  ep: CanvasEndpoint | null | undefined,
  byId: Map<string, CanvasObject>,
  symbolMap: Map<string, SymbolManifest>,
  rotated: boolean,
): [number, number] {
  if (!ep) return [0, 0];
  if (ep.object_id) {
    const target = byId.get(ep.object_id);
    if (target) {
      const g = target.geometry;
      if (ep.port_id && isBBoxPort(ep.port_id)) {
        const anchor = bboxAnchorXY(g, ep.port_id);
        if (anchor) return anchor;
      }
      const sym = target.symbol_ref ? symbolMap.get(target.symbol_ref.id) : undefined;
      const port = sym && ep.port_id ? sym.ports.find((p) => p.id === ep.port_id) : undefined;
      if (port && sym) {
        const [x, y] = normalizedPort(sym, port);
        return rotated ? rotateAround(x, y, g, g.rotation || 0) : [g.x + x * g.w, g.y + y * g.h];
      }
      return [g.x + g.w / 2, g.y + g.h / 2];
    }
  }
  return [ep.x ?? 0, ep.y ?? 0];
}

export function pointInBox(g: CanvasGeometry, x: number, y: number): boolean {
  const rotation = g.rotation || 0;
  let lx = x;
  let ly = y;
  if (rotation) {
    const rad = (-rotation * Math.PI) / 180;
    const cx = g.x + g.w / 2;
    const cy = g.y + g.h / 2;
    const dx = x - cx;
    const dy = y - cy;
    lx = cx + dx * Math.cos(rad) - dy * Math.sin(rad);
    ly = cy + dx * Math.sin(rad) + dy * Math.cos(rad);
  }
  return lx >= g.x && lx <= g.x + g.w && ly >= g.y && ly <= g.y + g.h;
}

/**
 * Nearest eligible anchor within `radius` world units. Dropping inside a large symbol only connects when the
 * pointer is near an actual dot, so a large tank cannot silently grab a corner far from the pointer.
 * Later objects win exact ties, matching the draw order (higher z_index draws later).
 */
export function findAnchorTarget(
  objects: CanvasObject[],
  fromObjectId: string,
  x: number,
  y: number,
  radius: number,
): BboxTarget | null {
  let best: BboxTarget | null = null;
  for (const obj of objects) {
    if (obj.id === fromObjectId || !hasBBoxAnchors(obj)) continue;
    for (const anchor of BBOX_ANCHORS) {
      const [ax, ay] = rotateAround(anchor.nx, anchor.ny, obj.geometry, obj.geometry.rotation || 0);
      const distance = Math.hypot(ax - x, ay - y);
      if (distance > radius) continue;
      if (!best || distance <= best.distance) best = { objectId: obj.id, portId: anchor.id, distance };
    }
  }
  return best;
}

/** Orthogonal preview used while dragging; the saved connector reuses the same mid-split path. */
export function previewPath(x1: number, y1: number, x2: number, y2: number): string {
  const midX = (x1 + x2) / 2;
  return `M ${x1},${y1} L ${midX},${y1} L ${midX},${y2} L ${x2},${y2}`;
}
