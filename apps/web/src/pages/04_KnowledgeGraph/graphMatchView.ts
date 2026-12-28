import { getViewportForBounds, type Rect } from '@xyflow/react';

const READABLE_PAIR_ZOOM = 0.8;
const MATCH_VIEW = { padding: 0.18, maxZoom: 1.15, duration: 250 };

/** A viewport-only shortcut must stay inside the current origin and visible branch. */
export function graphZoomTarget(visible: ReadonlySet<string>, ...candidates: (string | undefined)[]) {
  return candidates.find((id): id is string => Boolean(id && visible.has(id)));
}

/** A distant signal group must never pull the matched resource off screen. */
export function graphMatchView(id: string, pair: Rect | null, width: number, height: number) {
  const nodes = [{ id }];
  if (pair && width > 0 && height > 0) {
    const { zoom } = getViewportForBounds(pair, width, height, 0, MATCH_VIEW.maxZoom, MATCH_VIEW.padding);
    if (zoom >= READABLE_PAIR_ZOOM) nodes.push({ id: `telemetry-${id}` });
  }
  return { ...MATCH_VIEW, nodes };
}

/** Prefer a readable branch on first load. The Fit control still frames the entire tree. */
export function assetViewport(bounds: Rect, anchor: Rect, width: number, height: number) {
  const fit = getViewportForBounds(bounds, width, height, 0.01, 1, 0.14);
  if (fit.zoom >= READABLE_PAIR_ZOOM) return fit;
  const zoom = Math.min(0.9, Math.max(READABLE_PAIR_ZOOM, (width - 120) / 1480));
  const offset = Math.min(64, width - anchor.width * zoom - 16);
  return {
    x: Math.max(16, offset) - anchor.x * zoom,
    y: height / 2 - (anchor.y + anchor.height / 2) * zoom,
    zoom,
  };
}
