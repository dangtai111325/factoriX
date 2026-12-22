import { getViewportForBounds, type Rect } from '@xyflow/react';

const READABLE_PAIR_ZOOM = 0.8;
const MATCH_VIEW = { padding: 0.18, maxZoom: 1.15, duration: 250 };

/** A distant signal group must never pull the matched resource off screen. */
export function graphMatchView(id: string, pair: Rect | null, width: number, height: number) {
  const nodes = [{ id }];
  if (pair && width > 0 && height > 0) {
    const { zoom } = getViewportForBounds(pair, width, height, 0, MATCH_VIEW.maxZoom, MATCH_VIEW.padding);
    if (zoom >= READABLE_PAIR_ZOOM) nodes.push({ id: `telemetry-${id}` });
  }
  return { ...MATCH_VIEW, nodes };
}
