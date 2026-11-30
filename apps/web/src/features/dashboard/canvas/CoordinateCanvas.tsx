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
  createCanvasShapeObject,
  createCanvasSymbolObject,
  DEFAULT_CANVAS_SETTINGS,
  groupCanvasObjects,
  newCanvasObjectId,
  structuredCloneSafe,
  ungroupCanvasObject,
} from '../document';
import { mergeOptions, useSymbolTypes } from '../registry';
import { evaluatePropertyBindings, prefersReducedMotion } from '../properties';
import { useCanvasObjectData, useRuntime, useWidgetData } from '../runtime/RuntimeProvider';
import { WIDGET_RENDERERS } from '../widgets';
import { hexAlpha } from '../widgets/shared';
import type {
  CanvasEndpoint,
  CanvasObject,
  CanvasShapeKind,
  DashboardDocument,
  DashboardWidget,
  NavTarget,
  SymbolManifest,
  ThemeTokens,
} from '../types';
import type { CanvasViewActions } from '../components/DashboardCanvas';
import { WidgetFrame } from '../components/WidgetFrame';
import { SymbolRenderer } from './SymbolRenderer';

export interface CanvasModeEditProps {
  selectedObjectId: string | null;
  onSelectObject: (id: string | null) => void;
  onChangeDocument: (next: DashboardDocument, coalesce?: string) => void;
  onDropWidgetType?: (type: string, x: number, y: number) => void;
}

interface CoordinateCanvasProps {
  document: DashboardDocument;
  mode: 'view' | 'edit';
  edit?: CanvasModeEditProps;
  view?: CanvasViewActions;
  onNavigate: (target: NavTarget) => void;
  className?: string;
}

function getEndpointXY(
  ep: CanvasEndpoint | null | undefined,
  byId: Map<string, CanvasObject>,
  symbolMap: Map<string, SymbolManifest>,
): [number, number] {
  if (!ep) return [0, 0];
  if (ep.object_id) {
    const target = byId.get(ep.object_id);
    if (target) {
      const g = target.geometry;
      const sym = target.symbol_ref ? symbolMap.get(target.symbol_ref.id) : undefined;
      if (sym && ep.port_id) {
        const port = sym.ports.find((p) => p.id === ep.port_id);
        if (port) {
          return [g.x + port.x * g.w, g.y + port.y * g.h];
        }
      }
      return [g.x + g.w / 2, g.y + g.h / 2];
    }
  }
  return [ep.x ?? 0, ep.y ?? 0];
}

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
  const byId = useMemo(() => new Map(objects.map((o) => [o.id, o])), [objects]);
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

  const handlePortClick = (objectId: string, portId: string) => {
    if (mode !== 'edit' || !edit) return;
    if (!pendingPort) {
      setPendingPort({ object_id: objectId, port_id: portId });
      return;
    }
    if (pendingPort.object_id === objectId && pendingPort.port_id === portId) {
      setPendingPort(null);
      return;
    }
    const conn = createCanvasConnectorObject(
      doc,
      pendingPort,
      { object_id: objectId, port_id: portId },
      'orthogonal',
    );
    edit.onChangeDocument({ ...doc, objects: [...objects, conn] });
    edit.onSelectObject(conn.id);
    setPendingPort(null);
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
        const obj = createCanvasSymbolObject(doc, sym, { x, y });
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
    const del = new Set(selectedIds);
    const widgetIdsToDrop = new Set(objects.filter((o) => del.has(o.id) && o.kind === 'widget' && o.widget_id).map((o) => o.widget_id!));
    const remObjs = objects.filter((o) => {
      if (del.has(o.id)) return false;
      if (o.kind === 'connector' && ((o.from?.object_id && del.has(o.from.object_id)) || (o.to?.object_id && del.has(o.to.object_id)))) return false;
      return true;
    }).map((o) => (o.parent_id && del.has(o.parent_id) ? { ...o, parent_id: null } : o));
    const remWidgets = doc.widgets.filter((w) => !widgetIdsToDrop.has(w.id));
    edit.onChangeDocument({ ...doc, objects: remObjs, widgets: remWidgets });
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

  const ordered = useMemo(() => objects.slice().sort((a, b) => a.geometry.z_index - b.geometry.z_index), [objects]);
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
          onDragOver={mode === 'edit' ? (e) => e.preventDefault() : undefined}
          onDrop={handleDrop}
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
                    showPorts={mode === 'edit'}
                    onPortClick={(pid) => handlePortClick(obj.id, pid)}
                    onAction={(series) => {
                      if (mode !== 'view') return;
                      if (obj.action.kind === 'trend' || obj.action.kind === 'inspect') {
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

                {obj.kind === 'image' && obj.style.image_data && (
                  <img
                    src={obj.style.image_data}
                    alt={obj.label || 'Canvas image'}
                    style={{ width: '100%', height: '100%', objectFit: 'contain', opacity: obj.style.opacity ?? 1, pointerEvents: 'none' }}
                  />
                )}

                {obj.kind === 'widget' && obj.widget_id && widgetById.get(obj.widget_id) && (
                  <CanvasWidgetNode
                    widget={widgetById.get(obj.widget_id)!}
                    mode={mode}
                    view={view}
                    onNavigate={onNavigate}
                  />
                )}

                {isSel && !obj.locked && obj.kind !== 'group' && (
                  <div
                    onMouseDown={(e) => startResize(obj, e)}
                    title="Drag to resize"
                    style={{
                      position: 'absolute',
                      right: -5,
                      bottom: -5,
                      width: 10,
                      height: 10,
                      borderRadius: 2,
                      background: theme.accent,
                      border: `1.5px solid ${theme.surface}`,
                      cursor: 'nwse-resize',
                    }}
                  />
                )}
              </div>
            );
          })}

          {!objects.length && (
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

  const [x1, y1] = getEndpointXY(obj.from, byId, symbolMap);
  const [x2, y2] = getEndpointXY(obj.to, byId, symbolMap);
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
  onPortClick: (portId: string) => void;
  onAction: (series: ReturnType<typeof useCanvasObjectData>) => void;
}> = ({ obj, manifest, theme, showPorts, onPortClick, onAction }) => {
  const series = useCanvasObjectData(obj);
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
    <div style={{ width: '100%', height: '100%' }} onClick={() => onAction(series)}>
      <SymbolRenderer
        manifest={manifest}
        object={obj}
        series={series}
        theme={theme}
        width={obj.geometry.w}
        height={obj.geometry.h}
        showPorts={showPorts}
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

const CanvasWidgetNode: React.FC<{
  widget: DashboardWidget;
  mode: 'view' | 'edit';
  view?: CanvasViewActions;
  onNavigate: (target: NavTarget) => void;
}> = ({ widget, mode, onNavigate }) => {
  const { defs, theme, timeRange } = useRuntime();
  const def = defs.get(widget.type);
  const options = useMemo(() => mergeOptions(def, widget.options), [def, widget.options]);
  const data = useWidgetData(widget);
  const range = widget.time.mode === 'custom' ? widget.time.range : timeRange;
  const renderer = WIDGET_RENDERERS[widget.type];
  return (
    <WidgetFrame
      widget={widget}
      def={def}
      options={options}
      data={data}
      theme={theme}
      mode={mode}
      range={range}
      renderer={renderer}
      onNavigate={onNavigate}
    />
  );
};
