/**
 * Schema v2 Coordinate Process Canvas (§20): fixed design-space plane (width × height) for P&ID,
 * SCADA process mimics, floor plans, and layered HMI compositions. Supports zoom/pan, snap grid,
 * symbols (all 61 native SVG manifests), shapes, orthogonal/straight flow connectors, labels,
 * images, nested groups (depth <= 3), and embedded widgets (all 49 types).
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlignHorizontalJustifyStart,
  AlignVerticalJustifyStart,
  Copy,
  Group,
  Layers,
  Maximize2,
  Minimize2,
  Trash2,
  Ungroup,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import {
  createCanvasConnectorObject,
  createCanvasCustomSymbolObject,
  createCanvasShapeObject,
  createCanvasSymbolObject,
  DEFAULT_CANVAS_SETTINGS,
  groupCanvasObjects,
  MAX_CANVAS_OBJECTS,
  newCanvasObjectId,
  removeCanvasObjects,
  structuredCloneSafe,
  ungroupCanvasObject,
} from '../document';
import { useSymbolTypes } from '../registry';
import { evaluatePropertyBindings, prefersReducedMotion } from '../properties';
import { useCanvasObjectData, useRuntime } from '../runtime/RuntimeProvider';
import { hexAlpha } from '../widgets/shared';
import { formatValue, stateColor } from '../format';
import type {
  CanvasObject,
  CanvasShapeKind,
  DashboardDocument,
  NavTarget,
  SeriesData,
  SymbolManifest,
  ThemeTokens,
} from '../types';
import type { CanvasViewActions } from '../components/DashboardCanvas';
import { WidgetCell } from '../components/WidgetCell';
import { SymbolLiveDataDialog } from '../components/SymbolLiveDataDialog';
import { BBOX_ANCHORS, bboxAnchorXY, findAnchorTarget, hasBBoxAnchors, isBBoxPort, resolveEndpoint } from './connectionGeometry';
import { canStart, drawings, startDrawing } from './starterDrawings';
import { SymbolRenderer } from './SymbolRenderer';

export interface CanvasModeEditProps {
  selectedObjectId: string | null;
  onSelectObject: (id: string | null) => void;
  onChangeDocument: (next: DashboardDocument, coalesce?: string) => void;
  onDropSymbol?: (id: string) => void;
  onDropWidgetType?: (type: string, x: number, y: number) => void;
  /** Server-provided canvas object cap; the canvas refuses to create beyond it. */
  maxObjects?: number;
  /** True when the registry advertises the new P&ID fields (custom symbols, readouts, bbox anchors). */
  pidFeatures?: boolean;
}

interface CoordinateCanvasProps {
  document: DashboardDocument;
  mode: 'view' | 'edit';
  edit?: CanvasModeEditProps;
  view?: CanvasViewActions;
  onNavigate: (target: NavTarget) => void;
  className?: string;
}

interface ConnectState {
  pointerId: number;
  fromId: string;
  fromPort: string;
  /** Screen coordinates where the gesture started, so the click threshold is zoom independent. */
  sx: number;
  sy: number;
  /** Latest pointer position in canvas world units. */
  x: number;
  y: number;
  moved: boolean;
  target: { objectId: string; portId: string } | null;
  /** Selection at gesture start, so a later change can cancel the gesture. */
  selection: string | null;
}

/** Inline readouts chosen in the Inspector, in their configured order. */
function readoutSeries(obj: CanvasObject, series: SeriesData[]): SeriesData[] {
  const ids = obj.display_binding_ids;
  if (!ids || !ids.length) return [];
  const byBinding = new Map(series.map((s) => [s.binding.id, s]));
  return ids.map((id) => byBinding.get(id)).filter((s): s is SeriesData => !!s);
}

/** Orthogonal connector path; saved waypoints win, otherwise split at the horizontal midpoint. */
function orthogonalPath(x1: number, y1: number, x2: number, y2: number, points: number[][]): string {
  if (points.length) {
    const mid = points.map((pt) => `${pt[0]},${pt[1]}`).join(' L ');
    return `M ${x1},${y1} L ${mid} L ${x2},${y2}`;
  }
  const midX = (x1 + x2) / 2;
  return `M ${x1},${y1} L ${midX},${y1} L ${midX},${y2} L ${x2},${y2}`;
}

export const CoordinateCanvas: React.FC<CoordinateCanvasProps> = ({
  document: doc,
  mode,
  edit,
  view,
  onNavigate,
  className = '',
}) => {
  const { theme, onPopupTrend } = useRuntime();
  const { catalog: symbolCatalog } = useSymbolTypes();
  const outerRef = useRef<HTMLDivElement>(null);
  const [boxSize, setBoxSize] = useState({ w: 1200, h: 720 });
  const [zoomMode, setZoomMode] = useState<'auto' | number>('auto');
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [pendingPort, setPendingPort] = useState<{ object_id: string; port_id: string } | null>(null);
  const [connect, setConnect] = useState<ConnectState | null>(null);
  const connectRef = useRef<ConnectState | null>(null);
  const [hoverId, setHoverId] = useState<string | null>(null);
  const [showNativePorts, setShowNativePorts] = useState(false);
  const pidFeatures = !!edit?.pidFeatures;
  const [liveDataId, setLiveDataId] = useState<string | null>(null);
  const planeRef = useRef<HTMLDivElement>(null);

  const canvasCfg = doc.settings.canvas || DEFAULT_CANVAS_SETTINGS;
  const cw = canvasCfg.width || 1920;
  const ch = canvasCfg.height || 1080;

  useEffect(() => {
    const el = outerRef.current;
    if (!el) return;
    const apply = () => setBoxSize({ w: Math.max(200, el.clientWidth), h: Math.max(200, el.clientHeight) });
    apply();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(apply);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // Keep local multi-selection synced with inspector selection
  useEffect(() => {
    if (!edit) return;
    if (edit.selectedObjectId && !selectedIds.includes(edit.selectedObjectId)) {
      setSelectedIds([edit.selectedObjectId]);
    } else if (!edit.selectedObjectId) {
      setSelectedIds([]);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [edit?.selectedObjectId]);

  const symbolMap = useMemo(() => {
    const m = new Map<string, SymbolManifest>();
    for (const s of symbolCatalog?.symbol_types || []) m.set(s.id, s);
    return m;
  }, [symbolCatalog]);

  const objects = doc.objects || [];
  const examples = mode === 'edit' && edit && pidFeatures && !objects.length
    ? drawings.filter((drawing) => canStart(doc, symbolMap, drawing, edit.maxObjects))
    : [];
  const byId = useMemo(() => new Map(objects.map((o) => [o.id, o])), [objects]);
  const ordered = useMemo(() => objects.slice().sort((a, b) => a.geometry.z_index - b.geometry.z_index), [objects]);
  const widgetById = useMemo(() => new Map(doc.widgets.map((w) => [w.id, w])), [doc.widgets]);

  const autoScale =
    canvasCfg.scale_mode === 'actual'
      ? 1
      : canvasCfg.scale_mode === 'fill'
        ? Math.max(0.2, boxSize.w / cw)
        : Math.max(0.2, Math.min((boxSize.w - 24) / cw, (boxSize.h - 48) / ch));
  const effScale = zoomMode === 'auto' ? autoScale : zoomMode;

  const snapVal = useCallback(
    (v: number) => (canvasCfg.snap ? Math.round(v / canvasCfg.grid_size) * canvasCfg.grid_size : Math.round(v)),
    [canvasCfg.snap, canvasCfg.grid_size],
  );

  const customSymbolMap = useMemo(() => {
    const m = new Map<string, { id: string; image_data: string; width: number; height: number }>();
    for (const c of doc.custom_symbols || []) m.set(c.id, c);
    return m;
  }, [doc.custom_symbols]);

  /** Pointer coordinates → canvas world units, using the scaled plane rectangle (zoom + pan applied). */
  const toWorld = useCallback(
    (clientX: number, clientY: number): [number, number] => {
      const plane = planeRef.current;
      if (!plane) return [0, 0];
      const rect = plane.getBoundingClientRect();
      const borderX = (plane.clientLeft || 0) * effScale;
      const borderY = (plane.clientTop || 0) * effScale;
      return [(clientX - rect.left - borderX) / effScale, (clientY - rect.top - borderY) / effScale];
    },
    [effScale],
  );

  /** True when the pointer is over the visible part of the plane (it may be clipped by the scroller). */
  const pointerOverPlane = useCallback((clientX: number, clientY: number): boolean => {
    const plane = planeRef.current;
    const rect = plane?.getBoundingClientRect();
    if (!rect) return false;
    const inside = (r: { left: number; right: number; top: number; bottom: number }) =>
      clientX >= r.left && clientX <= r.right && clientY >= r.top && clientY <= r.bottom;
    const viewport = plane?.parentElement?.getBoundingClientRect();
    return inside(rect) && (!viewport || inside(viewport));
  }, []);

  const connectEndpoints = useCallback(
    (from: { object_id: string; port_id: string }, to: { object_id: string; port_id: string }) => {
      if (mode !== 'edit' || !edit) return;
      if (from.object_id === to.object_id) return;
      const fromObj = byId.get(from.object_id);
      const toObj = byId.get(to.object_id);
      if (!fromObj || !toObj || !hasBBoxAnchors(fromObj) || !hasBBoxAnchors(toObj)) return;
      // Bbox anchors and the anchor marker are new-schema fields; an old registry must never receive them.
      if (!pidFeatures && (isBBoxPort(from.port_id) || isBBoxPort(to.port_id))) return;
      if (objects.length >= (edit.maxObjects ?? MAX_CANVAS_OBJECTS)) {
        setPendingPort(null);
        return;
      }
      const conn = createCanvasConnectorObject(doc, from, to, 'orthogonal');
      // Only a native manifest port needs the rotated resolver; bbox anchors rotate by definition.
      if (pidFeatures && (!isBBoxPort(from.port_id) || !isBBoxPort(to.port_id))) conn.anchor_geometry = 'rotated';
      edit.onChangeDocument({ ...doc, objects: [...objects, conn] });
      edit.onSelectObject(conn.id);
      setSelectedIds([conn.id]);
      setPendingPort(null);
    },
    [byId, doc, edit, mode, objects, pidFeatures],
  );

  const handlePortClick = useCallback(
    (objectId: string, portId: string) => {
      if (mode !== 'edit' || !edit) return;
      if (!pendingPort) {
        setPendingPort({ object_id: objectId, port_id: portId });
        return;
      }
      if (pendingPort.object_id === objectId) {
        setPendingPort(null);
        return;
      }
      connectEndpoints(pendingPort, { object_id: objectId, port_id: portId });
    },
    [mode, edit, pendingPort, connectEndpoints],
  );

  /** Stable: clear every trace of a gesture. No state that only a drag owns survives. */
  const cancelGesture = useCallback(() => {
    const current = connectRef.current;
    connectRef.current = null;
    setConnect(null);
    setPendingPort(null);
    const plane = planeRef.current;
    if (current && plane?.hasPointerCapture?.(current.pointerId)) {
      try {
        plane.releasePointerCapture(current.pointerId);
      } catch {
        /* the pointer may already be gone */
      }
    }
  }, []);

  const endAnchorGesture = useCallback(
    (commit: boolean, clientX?: number, clientY?: number) => {
      const current = connectRef.current;
      if (!current) return;
      if (!commit) {
        cancelGesture();
        return;
      }
      connectRef.current = null;
      setConnect(null);
      const plane = planeRef.current;
      if (plane?.hasPointerCapture?.(current.pointerId)) {
        try {
          plane.releasePointerCapture(current.pointerId);
        } catch {
          /* the pointer may already be gone */
        }
      }
      const moved =
        current.moved ||
        (clientX !== undefined && clientY !== undefined && Math.hypot(clientX - current.sx, clientY - current.sy) > 4);
      if (!moved) {
        handlePortClick(current.fromId, current.fromPort);
        return;
      }
      let hit: { objectId: string; portId: string } | null = null;
      if (clientX !== undefined && clientY !== undefined && pointerOverPlane(clientX, clientY)) {
        const [wx, wy] = toWorld(clientX, clientY);
        const found = findAnchorTarget(ordered, current.fromId, wx, wy, 18 / effScale);
        if (found) hit = { objectId: found.objectId, portId: found.portId };
      }
      // A real drag that ends in empty space abandons any pending click-to-connect too.
      setPendingPort(null);
      if (hit) connectEndpoints({ object_id: current.fromId, port_id: current.fromPort }, { object_id: hit.objectId, port_id: hit.portId });
    },
    [cancelGesture, connectEndpoints, effScale, handlePortClick, ordered, pointerOverPlane, toWorld],
  );

  const beginAnchorDrag = (obj: CanvasObject, portId: string, e: React.PointerEvent) => {
    if (mode !== 'edit' || !edit || connectRef.current) return;
    if (!e.isPrimary || e.button !== 0) return;
    e.preventDefault();
    e.stopPropagation();
    const [x, y] = toWorld(e.clientX, e.clientY);
    const next: ConnectState = {
      pointerId: e.pointerId,
      fromId: obj.id,
      fromPort: portId,
      sx: e.clientX,
      sy: e.clientY,
      x,
      y,
      moved: false,
      target: null,
      selection: edit?.selectedObjectId ?? null,
    };
    connectRef.current = next;
    setConnect(next);
    try {
      planeRef.current?.setPointerCapture(e.pointerId);
    } catch {
      /* capture is a convenience; the plane handlers still work without it */
    }
  };

  const handleAnchorMove = (e: React.PointerEvent) => {
    const current = connectRef.current;
    if (!current || current.pointerId !== e.pointerId) return;
    const moved = current.moved || Math.hypot(e.clientX - current.sx, e.clientY - current.sy) > 4;
    const [x, y] = toWorld(e.clientX, e.clientY);
    const found = moved && pointerOverPlane(e.clientX, e.clientY)
      ? findAnchorTarget(ordered, current.fromId, x, y, 18 / effScale)
      : null;
    const next: ConnectState = {
      ...current,
      x,
      y,
      moved,
      target: found ? { objectId: found.objectId, portId: found.portId } : null,
    };
    connectRef.current = next;
    setConnect(next);
  };

  const handleAnchorUp = (e: React.PointerEvent) => {
    const current = connectRef.current;
    if (!current || current.pointerId !== e.pointerId) return;
    endAnchorGesture(true, e.clientX, e.clientY);
  };

  const handleAnchorCancel = (e: React.PointerEvent) => {
    const current = connectRef.current;
    if (!current || current.pointerId !== e.pointerId) return;
    endAnchorGesture(false);
  };

  /** Changing selection, document or edit mode must not leave a live gesture behind. */
  useEffect(() => {
    if (connectRef.current) cancelGesture();
  }, [doc, mode, edit?.selectedObjectId, edit?.pidFeatures, showNativePorts, cancelGesture]);

  // Escape or window blur cancels a drag or a pending click-to-connect.
  const gestureActive = !!connect || !!pendingPort;
  useEffect(() => {
    if (!gestureActive) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      e.preventDefault();
      cancelGesture();
    };
    const onBlur = () => cancelGesture();
    window.addEventListener('keydown', onKey);
    window.addEventListener('blur', onBlur);
    return () => {
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('blur', onBlur);
    };
  }, [gestureActive, cancelGesture]);

  useEffect(() => {
    if (mode === 'edit') return;
    connectRef.current = null;
    setConnect(null);
    setPendingPort(null);
  }, [mode]);

  // A document switch (open/duplicate/undo to another dashboard) must not leave a live gesture behind.
  useEffect(() => {
    return () => {
      connectRef.current = null;
    };
  }, []);

  // Drag-move & resize handling
  const dragRef = useRef<{
    kind: 'move' | 'resize' | 'pan';
    objId?: string;
    startX: number;
    startY: number;
    origMap?: Map<string, { x: number; y: number; w: number; h: number }>;
    origPan?: { x: number; y: number };
  } | null>(null);

  useEffect(() => {
    const onMove = (e: MouseEvent) => {
      const d = dragRef.current;
      if (!d) return;
      if (d.kind === 'pan' && d.origPan) {
        setPan({ x: d.origPan.x + (e.clientX - d.startX), y: d.origPan.y + (e.clientY - d.startY) });
        return;
      }
      if (!edit || !d.origMap) return;
      const dx = (e.clientX - d.startX) / effScale;
      const dy = (e.clientY - d.startY) / effScale;
      const nextObjs = objects.map((o) => {
        const orig = d.origMap!.get(o.id);
        if (!orig || o.locked) return o;
        if (d.kind === 'move') {
          return { ...o, geometry: { ...o.geometry, x: snapVal(orig.x + dx), y: snapVal(orig.y + dy) } };
        }
        if (d.kind === 'resize' && o.id === d.objId) {
          return { ...o, geometry: { ...o.geometry, w: Math.max(16, snapVal(orig.w + dx)), h: Math.max(16, snapVal(orig.h + dy)) } };
        }
        return o;
      });
      edit.onChangeDocument({ ...doc, objects: nextObjs }, `canvas-${d.kind}`);
    };
    const onUp = () => {
      dragRef.current = null;
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
    return () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
  }, [edit, doc, objects, effScale, snapVal]);

  const startMove = (obj: CanvasObject, e: React.MouseEvent) => {
    if (mode !== 'edit' || !edit || obj.locked) return;
    e.stopPropagation();
    const isShift = e.shiftKey;
    const activeIds = isShift
      ? selectedIds.includes(obj.id)
        ? selectedIds
        : [...selectedIds, obj.id]
      : selectedIds.includes(obj.id)
        ? selectedIds
        : [obj.id];
    setSelectedIds(activeIds);
    edit.onSelectObject(obj.id);

    // Include child objects of selected groups
    const expanded = new Set(activeIds);
    let added = true;
    while (added) {
      added = false;
      for (const o of objects) {
        if (o.parent_id && expanded.has(o.parent_id) && !expanded.has(o.id)) {
          expanded.add(o.id);
          added = true;
        }
      }
    }
    const origMap = new Map<string, { x: number; y: number; w: number; h: number }>();
    expanded.forEach((id) => {
      const target = byId.get(id);
      if (target) origMap.set(id, { ...target.geometry });
    });
    dragRef.current = { kind: 'move', startX: e.clientX, startY: e.clientY, origMap };
  };

  const startResize = (obj: CanvasObject, e: React.MouseEvent) => {
    if (mode !== 'edit' || !edit || obj.locked) return;
    e.stopPropagation();
    const origMap = new Map([[obj.id, { ...obj.geometry }]]);
    dragRef.current = { kind: 'resize', objId: obj.id, startX: e.clientX, startY: e.clientY, origMap };
  };

  const handleDrop = (e: React.DragEvent) => {
    if (mode !== 'edit' || !edit) return;
    e.preventDefault();
    const rect = e.currentTarget.getBoundingClientRect();
    const x = snapVal((e.clientX - rect.left) / effScale);
    const y = snapVal((e.clientY - rect.top) / effScale);

    const symId = e.dataTransfer.getData('application/fx-symbol');
    if (symId) {
      const sym = symbolMap.get(symId);
      if (sym) {
        const obj = createCanvasSymbolObject(doc, sym, { x, y }, pidFeatures);
        edit.onDropSymbol?.(sym.id);
        edit.onChangeDocument({ ...doc, objects: [...objects, obj] });
        edit.onSelectObject(obj.id);
        return;
      }
    }
    const customId = e.dataTransfer.getData('application/fx-custom-symbol');
    if (customId && pidFeatures) {
      const def = (doc.custom_symbols || []).find((c) => c.id === customId);
      if (def) {
        const obj = createCanvasCustomSymbolObject(doc, def, { x, y });
        edit.onChangeDocument({ ...doc, objects: [...objects, obj] });
        edit.onSelectObject(obj.id);
        return;
      }
    }
    const shapeId = e.dataTransfer.getData('application/fx-shape') as CanvasShapeKind | 'label';
    if (shapeId) {
      const obj = createCanvasShapeObject(doc, shapeId, { x, y });
      edit.onChangeDocument({ ...doc, objects: [...objects, obj] });
      edit.onSelectObject(obj.id);
      return;
    }
    const wType = e.dataTransfer.getData('text/plain');
    if (wType && edit.onDropWidgetType) {
      edit.onDropWidgetType(wType, x, y);
    }
  };

  const deleteSelected = () => {
    if (!edit || !selectedIds.length) return;
    edit.onChangeDocument(removeCanvasObjects(doc, selectedIds));
    setSelectedIds([]);
    edit.onSelectObject(null);
  };

  const duplicateSelected = () => {
    if (!edit || selectedIds.length !== 1) return;
    const orig = byId.get(selectedIds[0]);
    if (!orig || orig.kind === 'widget' || orig.kind === 'group') return;
    const copy = structuredCloneSafe(orig);
    copy.id = newCanvasObjectId(doc, copy.kind === 'symbol' ? 'sym' : 'obj');
    copy.geometry = { ...copy.geometry, x: copy.geometry.x + 24, y: copy.geometry.y + 24, z_index: copy.geometry.z_index + 1 };
    edit.onChangeDocument({ ...doc, objects: [...objects, copy] });
    edit.onSelectObject(copy.id);
  };

  const alignSelected = (axis: 'left' | 'top') => {
    if (!edit || selectedIds.length < 2) return;
    const sel = objects.filter((o) => selectedIds.includes(o.id) && !o.locked);
    if (sel.length < 2) return;
    const target = axis === 'left' ? Math.min(...sel.map((o) => o.geometry.x)) : Math.min(...sel.map((o) => o.geometry.y));
    edit.onChangeDocument({
      ...doc,
      objects: objects.map((o) =>
        selectedIds.includes(o.id) && !o.locked ? { ...o, geometry: { ...o.geometry, [axis === 'left' ? 'x' : 'y']: target } } : o,
      ),
    });
  };

  const connectors = ordered.filter((o) => o.kind === 'connector' && !o.hidden);
  const nonConnectors = ordered.filter((o) => o.kind !== 'connector' && !o.hidden);

  const selectedObj = selectedIds.length === 1 ? byId.get(selectedIds[0]) : undefined;

  return (
    <div
      ref={outerRef}
      className={`relative w-full h-full flex flex-col overflow-hidden select-none ${className}`}
      style={{ background: canvasCfg.background || theme.canvas }}
      onMouseDown={(e) => {
        if (e.button === 1 || (mode === 'view' && e.button === 0 && e.target === outerRef.current)) {
          dragRef.current = { kind: 'pan', startX: e.clientX, startY: e.clientY, origPan: pan };
        }
      }}
    >
      {/* Canvas Zoom / Edit Toolbar */}
      <div
        className="shrink-0 flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 border-b text-[11px]"
        style={{ background: theme.surface, borderColor: theme.border, color: theme.text }}
      >
        <div className="flex items-center gap-1.5">
          <span className="font-semibold" style={{ color: theme.text_muted }}>
            Process Canvas ({cw}×{ch})
          </span>
          {pendingPort && (
            <span className="px-2 py-0.5 rounded-full bg-blue-100 text-blue-800 font-semibold">
              Click destination port to connect ·{' '}
              <button type="button" onClick={() => setPendingPort(null)} className="underline">
                Cancel
              </button>
            </span>
          )}
        </div>

        {mode === 'edit' && edit && selectedIds.length > 0 && (
          <div className="flex items-center gap-1">
            {selectedIds.length >= 2 && (
              <>
                <button type="button" onClick={() => alignSelected('left')} title="Align left edges" className="p-1 rounded hover:bg-slate-100">
                  <AlignHorizontalJustifyStart className="w-3.5 h-3.5" />
                </button>
                <button type="button" onClick={() => alignSelected('top')} title="Align top edges" className="p-1 rounded hover:bg-slate-100">
                  <AlignVerticalJustifyStart className="w-3.5 h-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => edit.onChangeDocument(groupCanvasObjects(doc, selectedIds))}
                  title="Group selected"
                  className="p-1 rounded hover:bg-slate-100"
                >
                  <Group className="w-3.5 h-3.5" />
                </button>
              </>
            )}
            {selectedObj?.kind === 'group' && (
              <button
                type="button"
                onClick={() => edit.onChangeDocument(ungroupCanvasObject(doc, selectedObj.id))}
                title="Ungroup"
                className="p-1 rounded hover:bg-slate-100"
              >
                <Ungroup className="w-3.5 h-3.5" />
              </button>
            )}
            {selectedIds.length === 1 && selectedObj?.kind !== 'widget' && selectedObj?.kind !== 'group' && (
              <button type="button" onClick={duplicateSelected} title="Duplicate object" className="p-1 rounded hover:bg-slate-100">
                <Copy className="w-3.5 h-3.5" />
              </button>
            )}
            <button type="button" onClick={deleteSelected} title="Delete selected" className="p-1 rounded hover:bg-red-50 text-red-600">
              <Trash2 className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        <div className="flex items-center gap-1">
          {mode === 'edit' && pidFeatures && (
            <label
              className="flex items-center gap-1 px-1 text-[10.5px] cursor-pointer"
              style={{ color: theme.text_muted }}
              title="Show the symbol's own inlet/outlet ports (in addition to the 16 connection points)"
            >
              <input type="checkbox" checked={showNativePorts} onChange={(e) => setShowNativePorts(e.target.checked)} />
              Ports
            </label>
          )}
          <button type="button" onClick={() => setZoomMode(Math.max(0.25, +(effScale - 0.1).toFixed(2)))} title="Zoom out" className="p-1 rounded hover:bg-slate-100">
            <ZoomOut className="w-3.5 h-3.5" />
          </button>
          <span className="w-11 text-center font-mono">{Math.round(effScale * 100)}%</span>
          <button type="button" onClick={() => setZoomMode(Math.min(2.5, +(effScale + 0.1).toFixed(2)))} title="Zoom in" className="p-1 rounded hover:bg-slate-100">
            <ZoomIn className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => {
              setZoomMode('auto');
              setPan({ x: 0, y: 0 });
            }}
            className="px-1.5 py-0.5 rounded border text-[10.5px] font-medium"
            style={{ borderColor: theme.border }}
          >
            <Maximize2 className="w-3 h-3 inline mr-0.5" />
            Fit
          </button>
          <button
            type="button"
            onClick={() => {
              setZoomMode(1);
              setPan({ x: 0, y: 0 });
            }}
            className="px-1.5 py-0.5 rounded border text-[10.5px] font-medium"
            style={{ borderColor: theme.border }}
          >
            <Minimize2 className="w-3 h-3 inline mr-0.5" />
            100%
          </button>
        </div>
      </div>

      {examples.length > 0 && edit && (
        <section aria-label="Start a process drawing" className="shrink-0 px-3 py-2 border-b max-h-[42%] overflow-y-auto"
          style={{ color: theme.text, background: theme.surface, borderColor: theme.border }}>
          <h3 className="text-sm font-semibold">Start a process drawing</h3>
          <p className="text-xs mt-1" style={{ color: theme.text_muted }}>
            Choose a monitoring sketch or drag symbols onto the canvas. Select each device to link real data.
          </p>
          <div className="grid gap-2 mt-2" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(min(185px, 100%), 1fr))' }}>
            {examples.map((drawing) => (
              <button type="button" key={drawing.title} className="text-left p-2 border rounded-lg hover:shadow-sm focus-visible:ring-2"
                style={{ borderColor: theme.border }} onClick={() => {
                  const next = startDrawing(doc, symbolMap, drawing, edit.maxObjects);
                  const first = next.objects?.[0];
                  if (!first || next === doc) return;
                  edit.onChangeDocument(next);
                  setSelectedIds([first.id]);
                  edit.onSelectObject(first.id);
                }}>
                <span className="block text-xs font-bold">{drawing.title}</span>
                <span className="block text-xs mt-0.5" style={{ color: theme.text_muted }}>{drawing.description}</span>
              </button>
            ))}
          </div>
          <p className="text-xs mt-1.5" style={{ color: theme.text_muted }}>No live sources are selected. Undo removes the sketch in one step.</p>
        </section>
      )}

      {/* Scrollable / Pannable Plane Viewport */}
      <div
        className="flex-1 min-h-0 overflow-auto relative flex items-center justify-center p-3"
        onMouseDown={(e) => {
          if (e.target === e.currentTarget && mode === 'edit' && edit) {
            setSelectedIds([]);
            edit.onSelectObject(null);
          }
        }}
      >
        <div
          ref={planeRef}
          onDragOver={mode === 'edit' ? (e) => e.preventDefault() : undefined}
          onDrop={handleDrop}
          onPointerMove={handleAnchorMove}
          onPointerUp={handleAnchorUp}
          onPointerCancel={handleAnchorCancel}
          onLostPointerCapture={(e) => {
            const current = connectRef.current;
            if (current && current.pointerId === e.pointerId) cancelGesture();
          }}
          style={{
            width: cw,
            height: ch,
            transform: `translate(${pan.x}px, ${pan.y}px) scale(${effScale})`,
            transformOrigin: 'center center',
            position: 'relative',
            flexShrink: 0,
            background: canvasCfg.background || theme.surface,
            borderRadius: 10,
            border: `1px solid ${theme.border}`,
            boxShadow: theme.dark ? '0 8px 32px rgba(0,0,0,0.45)' : '0 4px 20px rgba(15,23,42,0.06)',
            overflow: 'hidden',
          }}
        >
          {/* Optional Edit Snap Grid */}
          {mode === 'edit' && canvasCfg.snap && (
            <svg width={cw} height={ch} style={{ position: 'absolute', inset: 0, pointerEvents: 'none', opacity: 0.45 }}>
              <defs>
                <pattern id="fx-canvas-grid" width={canvasCfg.grid_size * 2} height={canvasCfg.grid_size * 2} patternUnits="userSpaceOnUse">
                  <circle cx={1} cy={1} r={0.9} fill={theme.border} />
                </pattern>
              </defs>
              <rect width={cw} height={ch} fill="url(#fx-canvas-grid)" />
            </svg>
          )}

          {/* Connectors SVG layer */}
          <svg width={cw} height={ch} style={{ position: 'absolute', inset: 0, pointerEvents: mode === 'edit' ? 'auto' : 'none', zIndex: 1 }}>
            {connectors.map((c) => (
              <CanvasConnectorNode
                key={c.id}
                obj={c}
                byId={byId}
                symbolMap={symbolMap}
                theme={theme}
                selected={selectedIds.includes(c.id)}
                onClick={mode === 'edit' && edit ? () => { setSelectedIds([c.id]); edit.onSelectObject(c.id); } : undefined}
              />
            ))}
          </svg>

          {/* Foreground Canvas Objects */}
          {nonConnectors.map((obj) => {
            const isSel = mode === 'edit' && selectedIds.includes(obj.id);
            const g = obj.geometry;
            return (
              <div
                key={obj.id}
                onMouseDown={(e) => startMove(obj, e)}
                onMouseEnter={() => {
                  if (mode === 'edit') setHoverId(obj.id);
                }}
                onMouseLeave={() => setHoverId((prev) => (prev === obj.id ? null : prev))}
                style={{
                  position: 'absolute',
                  left: g.x,
                  top: g.y,
                  width: g.w,
                  height: g.h,
                  transform: g.rotation ? `rotate(${g.rotation}deg)` : undefined,
                  zIndex: Math.max(2, 10 + g.z_index),
                  outline: isSel ? `2px solid ${theme.accent}` : obj.kind === 'group' && mode === 'edit' ? `1px dashed ${theme.border}` : undefined,
                  outlineOffset: 2,
                  cursor: mode === 'edit' && !obj.locked ? 'move' : obj.action.kind !== 'none' ? 'pointer' : 'default',
                }}
              >
                {obj.kind === 'symbol' && (
                  <CanvasSymbolNode
                    obj={obj}
                    manifest={obj.symbol_ref ? symbolMap.get(obj.symbol_ref.id) : undefined}
                    theme={theme}
                    showPorts={mode === 'edit' && (pidFeatures ? showNativePorts : true)}
                    interactive={mode === 'view'}
                    onPortClick={(pid) => handlePortClick(obj.id, pid)}
                    onAction={(series) => {
                      if (mode !== 'view') return;
                      if (obj.action.kind === 'live_data') {
                        if (obj.bindings.length) setLiveDataId(obj.id);
                      } else if (obj.action.kind === 'trend' || obj.action.kind === 'inspect') {
                        onPopupTrend?.(series, obj.label);
                      } else if (obj.action.kind === 'dashboard' && obj.action.dashboard_id) {
                        onNavigate({ kind: 'dashboard', dashboard_id: obj.action.dashboard_id, carry_variables: obj.action.carry_variables });
                      } else if (obj.action.kind === 'page' && obj.action.page) {
                        onNavigate({ kind: 'page', page: obj.action.page });
                      }
                    }}
                  />
                )}

                {obj.kind === 'shape' && <CanvasShapeNode obj={obj} theme={theme} />}

                {obj.kind === 'label' && (
                  <div
                    style={{
                      width: '100%',
                      height: '100%',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      color: obj.style.text_color || theme.text,
                      fontSize: obj.style.font_size || 14,
                      fontWeight: 700,
                      opacity: obj.style.opacity ?? 1,
                      background: obj.style.fill || 'transparent',
                      border: obj.style.stroke ? `${obj.style.stroke_width}px solid ${obj.style.stroke}` : undefined,
                      borderRadius: 6,
                      padding: '2px 8px',
                    }}
                  >
                    {obj.text || obj.label}
                  </div>
                )}

                {obj.kind === 'image' && (obj.custom_symbol_id || obj.style.image_data) && (
                  <CanvasImageNode
                    obj={obj}
                    theme={theme}
                    interactive={mode === 'view'}
                    imageData={
                      (obj.custom_symbol_id ? customSymbolMap.get(obj.custom_symbol_id)?.image_data : null) || obj.style.image_data || null
                    }
                    onAction={() => {
                      if (mode === 'view' && obj.action.kind === 'live_data' && obj.bindings.length) setLiveDataId(obj.id);
                    }}
                  />
                )}

                {obj.kind === 'widget' && obj.widget_id && widgetById.get(obj.widget_id) && (
                  <WidgetCell
                    widget={widgetById.get(obj.widget_id)!}
                    mode={mode}
                    view={view}
                    onNavigate={onNavigate}
                  />
                )}

                {mode === 'edit' &&
                  pidFeatures &&
                  hasBBoxAnchors(obj) &&
                  (isSel ||
                    hoverId === obj.id ||
                    pendingPort?.object_id === obj.id ||
                    (!!connect && (connect.fromId === obj.id || connect.target?.objectId === obj.id))) && (
                    <div style={{ position: 'absolute', inset: 0, zIndex: 40, pointerEvents: 'none' }}>
                      {BBOX_ANCHORS.map((anchor) => {
                        const active = connect?.target?.objectId === obj.id && connect?.target?.portId === anchor.id;
                        const source = connect?.fromId === obj.id && connect?.fromPort === anchor.id;
                        const isPending = pendingPort?.object_id === obj.id && pendingPort?.port_id === anchor.id;
                        const hit = Math.max(12, 20 / effScale);
                        const hitW = Math.min(hit, g.w * 0.18);
                        const hitH = Math.min(hit, g.h * 0.18);
                        const dot = Math.max(2, Math.min(8, Math.min(hitW, hitH) * 0.4));
                        return (
                          <button
                            key={anchor.id}
                            type="button"
                            aria-label={`Connection point ${anchor.id}`}
                            title="Drag to connect, or press Enter to start or complete a connection"
                            onPointerDown={(e) => beginAnchorDrag(obj, anchor.id, e)}
                            onMouseDown={(e) => e.stopPropagation()}
                            onClick={(e) => {
                              e.stopPropagation();
                              if (e.detail === 0) handlePortClick(obj.id, anchor.id);
                            }}
                            style={{
                              position: 'absolute',
                              left: `${anchor.nx * 100}%`,
                              top: `${anchor.ny * 100}%`,
                              width: hitW,
                              height: hitH,
                              padding: 0,
                              border: 'none',
                              background: 'transparent',
                              transform: 'translate(-50%, -50%)',
                              pointerEvents: 'auto',
                              touchAction: 'none',
                              cursor: 'crosshair',
                              display: 'flex',
                              alignItems: 'center',
                              justifyContent: 'center',
                            }}
                          >
                            <span
                              style={{
                                width: dot,
                                height: dot,
                                borderRadius: '50%',
                                background: active || source || isPending ? theme.accent : theme.surface,
                                border: `${Math.max(1, 1.5 / effScale)}px solid ${theme.accent}`,
                                boxSizing: 'border-box',
                                opacity: active || source || isPending ? 1 : 0.9,
                                pointerEvents: 'none',
                              }}
                            />
                          </button>
                        );
                      })}
                    </div>
                  )}

                {isSel && !obj.locked && obj.kind !== 'group' && (
                  <div
                    onMouseDown={(e) => startResize(obj, e)}
                    title="Drag to resize"
                    style={{
                      position: 'absolute',
                      right: -10,
                      bottom: -10,
                      width: 12,
                      height: 12,
                      borderRadius: 2,
                      background: theme.accent,
                      border: `1.5px solid ${theme.surface}`,
                      cursor: 'nwse-resize',
                      zIndex: 20,
                    }}
                  />
                )}
              </div>
            );
          })}

          {connect && (() => {
            const sourceObj = byId.get(connect.fromId);
            const from = sourceObj ? bboxAnchorXY(sourceObj.geometry, connect.fromPort) : null;
            const targetObj = connect.target ? byId.get(connect.target.objectId) : undefined;
            const to = targetObj && connect.target ? bboxAnchorXY(targetObj.geometry, connect.target.portId) : null;
            const [x1, y1] = from || [connect.x, connect.y];
            const [x2, y2] = to || [connect.x, connect.y];
            return (
              <svg width={cw} height={ch} style={{ position: 'absolute', inset: 0, zIndex: 70, pointerEvents: 'none' }}>
                <path
                  d={orthogonalPath(x1, y1, x2, y2, [])}
                  fill="none"
                  stroke={theme.accent}
                  strokeWidth={2 / effScale}
                  strokeDasharray={`${6 / effScale} ${4 / effScale}`}
                  opacity={0.9}
                />
                <circle cx={x1} cy={y1} r={4 / effScale} fill={theme.accent} />
                <circle
                  cx={x2}
                  cy={y2}
                  r={(to ? 6 : 4) / effScale}
                  fill={to ? theme.accent : 'none'}
                  stroke={theme.accent}
                  strokeWidth={2 / effScale}
                />
              </svg>
            );
          })()}

          {!objects.length && !examples.length && (
            <div
              style={{
                position: 'absolute',
                inset: 0,
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'center',
                gap: 6,
                color: theme.text_muted,
                pointerEvents: 'none',
              }}
            >
              <Layers className="w-8 h-8 opacity-40" />
              <div style={{ fontSize: 13, fontWeight: 600 }}>Process Mimic Canvas is empty</div>
              <div style={{ fontSize: 11.5 }}>
                {mode === 'edit' ? 'Drag or click symbols, shapes, and widgets from the left panel onto this canvas.' : 'No published canvas objects.'}
              </div>
            </div>
          )}
        </div>
      </div>

      <SymbolLiveDataDialog object={liveDataId ? byId.get(liveDataId) || null : null} theme={theme} onClose={() => setLiveDataId(null)} />
    </div>
  );
};

// ------------------------------------------------------------------ Canvas child node adapters

const CanvasConnectorNode: React.FC<{
  obj: CanvasObject;
  byId: Map<string, CanvasObject>;
  symbolMap: Map<string, SymbolManifest>;
  theme: ThemeTokens;
  selected: boolean;
  onClick?: () => void;
}> = ({ obj, byId, symbolMap, theme, selected, onClick }) => {
  const series = useCanvasObjectData(obj);
  const dyn = useMemo(() => evaluatePropertyBindings(obj.property_bindings, series), [obj.property_bindings, series]);
  if (dyn.values['symbol.visible'] === false) return null;

  const [x1, y1] = resolveEndpoint(obj.from, byId, symbolMap, obj.anchor_geometry === 'rotated');
  const [x2, y2] = resolveEndpoint(obj.to, byId, symbolMap, obj.anchor_geometry === 'rotated');
  const d = obj.route === 'straight' ? `M ${x1},${y1} L ${x2},${y2}` : orthogonalPath(x1, y1, x2, y2, obj.points || []);

  const stroke =
    (typeof dyn.values['symbol.stroke'] === 'string' ? dyn.values['symbol.stroke'] : null) ||
    obj.style.stroke ||
    theme.chart_axis;
  const anim = !prefersReducedMotion() && (dyn.values['symbol.animation'] === 'flow' || (series[0]?.latest?.value === true) || (typeof series[0]?.latest?.value === 'number' && series[0].latest.value > 0));

  return (
    <g onClick={onClick} style={{ cursor: onClick ? 'pointer' : undefined }}>
      <path d={d} fill="none" stroke="transparent" strokeWidth={14} />
      <path
        d={d}
        fill="none"
        stroke={selected ? theme.accent : stroke}
        strokeWidth={(obj.style.stroke_width || 2.5) + (selected ? 1 : 0)}
        strokeLinecap="round"
        strokeLinejoin="round"
        opacity={obj.style.opacity ?? 1}
        className={anim ? 'fx-sym-flow' : undefined}
        strokeDasharray={obj.style.dash || undefined}
      />
      <circle cx={x1} cy={y1} r={3.5} fill={stroke} />
      <circle cx={x2} cy={y2} r={3.5} fill={stroke} />
    </g>
  );
};

const CanvasSymbolNode: React.FC<{
  obj: CanvasObject;
  manifest: SymbolManifest | undefined;
  theme: ThemeTokens;
  showPorts: boolean;
  interactive: boolean;
  onPortClick: (portId: string) => void;
  onAction: (series: ReturnType<typeof useCanvasObjectData>) => void;
}> = ({ obj, manifest, theme, showPorts, interactive, onPortClick, onAction }) => {
  const series = useCanvasObjectData(obj);
  const readouts = obj.display_binding_ids === undefined ? undefined : readoutSeries(obj, series);
  const actionable = interactive && obj.action.kind === 'live_data' && obj.bindings.length > 0;
  if (!manifest) {
    return (
      <div
        style={{
          width: '100%',
          height: '100%',
          borderRadius: 6,
          border: `1px dashed ${theme.border}`,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          fontSize: 11,
          color: theme.text_muted,
        }}
      >
        {obj.symbol_ref?.id || 'Symbol'}
      </div>
    );
  }
  return (
    <div
      style={{ width: '100%', height: '100%' }}
      role={actionable ? 'button' : undefined}
      tabIndex={actionable ? 0 : undefined}
      aria-label={actionable ? `Open live data for ${obj.label || obj.id}` : undefined}
      onClick={() => onAction(series)}
      onKeyDown={
        actionable
          ? (ev) => {
              if (ev.key === 'Enter' || ev.key === ' ') {
                ev.preventDefault();
                onAction(series);
              }
            }
          : undefined
      }
    >
      <SymbolRenderer
        manifest={manifest}
        object={obj}
        series={series}
        theme={theme}
        width={obj.geometry.w}
        height={obj.geometry.h}
        showPorts={showPorts}
        readouts={readouts}
        onPortClick={(pid) => onPortClick(pid)}
      />
    </div>
  );
};

const CanvasShapeNode: React.FC<{ obj: CanvasObject; theme: ThemeTokens }> = ({ obj, theme }) => {
  const { w, h } = obj.geometry;
  const fill = obj.style.fill || hexAlpha(theme.accent, 0.08);
  const stroke = obj.style.stroke || theme.chart_axis;
  const sw = obj.style.stroke_width || 2;
  const kind = obj.shape_kind || 'rect';
  return (
    <svg width="100%" height="100%" viewBox={`0 0 ${w} ${h}`} style={{ opacity: obj.style.opacity ?? 1, overflow: 'visible' }}>
      {kind === 'rect' && <rect x={sw / 2} y={sw / 2} width={w - sw} height={h - sw} fill={fill} stroke={stroke} strokeWidth={sw} strokeDasharray={obj.style.dash || undefined} />}
      {kind === 'rounded_rect' && <rect x={sw / 2} y={sw / 2} width={w - sw} height={h - sw} rx={12} fill={fill} stroke={stroke} strokeWidth={sw} strokeDasharray={obj.style.dash || undefined} />}
      {kind === 'ellipse' && <ellipse cx={w / 2} cy={h / 2} rx={Math.max(2, w / 2 - sw)} ry={Math.max(2, h / 2 - sw)} fill={fill} stroke={stroke} strokeWidth={sw} />}
      {kind === 'diamond' && <polygon points={`${w / 2},${sw} ${w - sw},${h / 2} ${w / 2},${h - sw} ${sw},${h / 2}`} fill={fill} stroke={stroke} strokeWidth={sw} />}
      {(kind === 'line' || kind === 'arrow') && (
        <>
          <line x1={0} y1={h / 2} x2={kind === 'arrow' ? w - 10 : w} y2={h / 2} stroke={stroke} strokeWidth={sw} strokeDasharray={obj.style.dash || undefined} />
          {kind === 'arrow' && <polygon points={`${w},${h / 2} ${w - 12},${h / 2 - 5} ${w - 12},${h / 2 + 5}`} fill={stroke} />}
        </>
      )}
      {obj.text && (
        <text x={w / 2} y={h / 2} textAnchor="middle" dominantBaseline="central" fill={obj.style.text_color || theme.text} fontSize={obj.style.font_size || 13} fontWeight="600">
          {obj.text}
        </text>
      )}
    </svg>
  );
};

/** Up to three operator-chosen values under a symbol or imported image; never blocks the canvas. */
const ReadoutOverlay: React.FC<{ readouts: SeriesData[]; theme: ThemeTokens }> = ({ readouts, theme }) => {
  if (!readouts.length) return null;
  return (
    <div
      style={{
        position: 'absolute',
        left: '50%',
        top: '100%',
        transform: 'translateX(-50%)',
        marginTop: 2,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        gap: 1,
        pointerEvents: 'none',
        whiteSpace: 'nowrap',
        lineHeight: 1.2,
      }}
    >
      {readouts.map((s) => {
        const state = s.latest?.state ?? 'unknown';
        return (
          <div
            key={s.binding.id}
            title={`${s.label}: ${formatValue(s.latest?.value, { unit: s.unit, showUnit: true })}`}
            style={{
              display: 'flex',
              alignItems: 'baseline',
              gap: 4,
              background: hexAlpha(theme.surface, 0.85),
              padding: '0 4px',
              borderRadius: 4,
              fontSize: 10.5,
              maxWidth: 200,
              overflow: 'hidden',
            }}
          >
            <span style={{ color: theme.text_muted, overflow: 'hidden', textOverflow: 'ellipsis' }}>{s.label}</span>
            <span
              style={{
                fontWeight: 700,
                color: state === 'good' ? theme.text : stateColor(state, theme),
                fontVariantNumeric: 'tabular-nums',
              }}
            >
              {formatValue(s.latest?.value, { unit: s.unit, showUnit: true })}
            </span>
          </div>
        );
      })}
    </div>
  );
};

const CanvasImageNode: React.FC<{
  obj: CanvasObject;
  imageData: string | null;
  theme: ThemeTokens;
  interactive: boolean;
  onAction: () => void;
}> = ({ obj, imageData, theme, interactive, onAction }) => {
  const series = useCanvasObjectData(obj);
  const actionable =
    interactive && !!obj.custom_symbol_id && obj.action.kind === 'live_data' && obj.bindings.length > 0;
  const readouts = useMemo(() => readoutSeries(obj, series), [obj, series]);
  if (!imageData) {
    return (
      <div
        style={{
          width: '100%',
          height: '100%',
          borderRadius: 6,
          border: `1px dashed ${theme.border}`,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          fontSize: 11,
          color: theme.text_muted,
        }}
      >
        {obj.label || 'Image'}
      </div>
    );
  }
  return (
    <div
      style={{ width: '100%', height: '100%', position: 'relative' }}
      role={actionable ? 'button' : undefined}
      tabIndex={actionable ? 0 : undefined}
      aria-label={actionable ? `Open live data for ${obj.label || obj.id}` : undefined}
      onClick={onAction}
      onKeyDown={(ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault();
          onAction();
        }
      }}
    >
      <img
        src={imageData}
        alt={obj.label || 'Canvas image'}
        style={{ width: '100%', height: '100%', objectFit: 'contain', opacity: obj.style.opacity ?? 1, pointerEvents: 'none' }}
      />
      <ReadoutOverlay readouts={readouts} theme={theme} />
    </div>
  );
};
