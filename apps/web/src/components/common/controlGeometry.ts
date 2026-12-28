type Anchor = Pick<DOMRect, 'left' | 'right' | 'top' | 'bottom'>;

/** Position from a control relative to its anchored parent.
 * The first control in a wrapped toolbar is often near the left edge,
 * even when the desktop design right-aligns its menu. */
export function placeMenu(
  anchor: Anchor, width: number, viewportWidth: number, viewportHeight: number, align: 'left' | 'right',
) {
  const margin = 8;
  const gap = 6;
  const desiredLeft = align === 'right' ? anchor.right - width : anchor.left;
  const left = Math.max(margin, Math.min(viewportWidth - width - margin, desiredLeft)) - anchor.left;
  const below = viewportHeight - anchor.bottom - gap - margin;
  const above = anchor.top - gap - margin;
  const upwards = below < 300 && above > below;
  return { left, upwards, maxHeight: Math.max(100, Math.floor(upwards ? above : below)) };
}
