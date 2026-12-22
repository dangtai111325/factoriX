import type { DashboardDocument, DashboardWidget } from './types';

export function editablePanel(doc: DashboardDocument, published: DashboardWidget): DashboardWidget | null {
  const matches = doc.widgets.filter((widget) => widget.id === published.id);
  return matches.length === 1 && matches[0].type === published.type ? matches[0] : null;
}

/** Patch only fields owned by the panel editor. Preserve the draft's original layout and sibling documents. */
export function panelDocument(doc: DashboardDocument, edited: DashboardWidget): DashboardDocument {
  const original = editablePanel(doc, edited);
  if (!original) throw new Error('The draft no longer contains this panel.');
  const { title, time, bindings, options, property_bindings } = edited;
  const changed = { ...original, title, time, bindings, options, property_bindings };
  return { ...doc, widgets: doc.widgets.map((widget) => widget === original ? changed : widget) };
}
