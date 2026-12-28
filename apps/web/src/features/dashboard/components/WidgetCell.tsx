import React, { useEffect, useMemo, useRef } from 'react';
import type { CanvasEditProps, CanvasViewActions } from './DashboardCanvas';
import type { DashboardWidget, NavTarget } from '../types';
import { useRuntime, useWidgetData, type VisibilityGate } from '../runtime/RuntimeProvider';
import { ChartLine, Copy, Database, EllipsisVertical, Maximize2, Pencil, Table2, Trash2 } from 'lucide-react';
import { IconMenu } from '../../../pages/13_DataModels/ui';
import { mergeOptions } from '../registry';
import { WIDGET_RENDERERS } from '../widgets';
import { WidgetFrame } from './WidgetFrame';

const iconBtn = 'dash-no-drag inline-flex items-center justify-center w-6 h-6 rounded-md transition-colors hover:bg-black/5 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-400';

export const WidgetCell: React.FC<{
  widget: DashboardWidget;
  mode: 'view' | 'edit';
  selected?: boolean;
  edit?: CanvasEditProps;
  view?: CanvasViewActions;
  onNavigate: (target: NavTarget) => void;
  className?: string;
}> = React.memo(function WidgetCell({ widget, mode, selected, edit, view, onNavigate, className }) {
  const { defs, theme, timeRange, onPopupTrend } = useRuntime();
  const def = defs.get(widget.type);
  const options = useMemo(() => mergeOptions(def, widget.options), [def, widget.options]);
  // Off-screen widgets skip re-renders (a 40-widget dashboard is mostly below the fold).
  const cellRef = useRef<HTMLDivElement>(null);
  const gate = useMemo<VisibilityGate>(() => ({ visible: { current: true }, onVisible: new Set() }), []);
  useEffect(() => {
    const el = cellRef.current;
    if (!el || typeof IntersectionObserver === 'undefined') return;
    const io = new IntersectionObserver(
      (entries) => {
        const vis = entries.some((e) => e.isIntersecting);
        const was = gate.visible.current;
        gate.visible.current = vis;
        if (vis && !was) gate.onVisible.forEach((f) => f());
      },
      { rootMargin: '200px' },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [gate]);
  const data = useWidgetData(widget, gate);
  const range = widget.time.mode === 'custom' ? widget.time.range : timeRange;
  const renderer = WIDGET_RENDERERS[widget.type];
  const title = widget.title || def?.label || widget.type;

  let controls: React.ReactNode = null;
  if (edit) {
    controls = (
      <div className="flex items-center gap-0.5 dash-no-drag" style={{ color: theme.text_muted }}>
        {def && def.data.max_bindings > 0 && (
          <button type="button" className={iconBtn} title="Edit data" aria-label={`Edit data of ${title}`} onClick={() => edit.onChooseData(widget.id)}>
            <Database className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
        )}
        <button type="button" className={iconBtn} title="Duplicate" aria-label={`Duplicate ${title}`} onClick={() => edit.onDuplicate(widget.id)}>
          <Copy className="w-3.5 h-3.5" aria-hidden="true" />
        </button>
        <button type="button" className={iconBtn} title="Delete (Del)" aria-label={`Delete ${title}`} onClick={() => edit.onDelete(widget.id)}>
          <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
        </button>
      </div>
    );
  } else if (view) {
    const items = [
      ...(def && def.data.max_bindings > 0 && onPopupTrend && data.series.length > 0
        ? [{ key: 'trend', label: 'Ad Hoc Trend', icon: <ChartLine className="w-3.5 h-3.5" />, onSelect: () => onPopupTrend(data.series, title) }]
        : []),
      ...(def && def.data.max_bindings > 0
        ? [{ key: 'data', label: 'View data', icon: <Table2 className="w-3.5 h-3.5" />, onSelect: () => view.onViewData(widget) }]
        : []),
      ...(view.onEditPanel
        ? [{ key: 'edit', label: 'Edit panel', icon: <Pencil className="w-3.5 h-3.5" />, onSelect: () => view.onEditPanel?.(widget) }]
        : []),
      { key: 'full', label: 'View full screen', icon: <Maximize2 className="w-3.5 h-3.5" />, onSelect: () => view.onFullscreen(widget) },
    ];
    controls = (
      <div className="dash-widget-menu dash-no-drag">
        <IconMenu floating label={`Actions for ${title}`} icon={<EllipsisVertical className="w-4 h-4" />} items={items} />
      </div>
    );
  }

  return (
    <div
      ref={cellRef}
      className={`h-full w-full ${className || ''}`}
      onMouseDown={edit ? () => edit.onSelect(widget.id) : undefined}
      onFocusCapture={edit ? () => edit.onSelect(widget.id) : undefined}
      style={selected ? { outline: '2px solid #2A82E7', outlineOffset: 2, borderRadius: theme.radius } : undefined}
      aria-label={edit ? `${title} widget${selected ? ', selected' : ''}` : undefined}
      role={edit ? 'group' : undefined}
    >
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
        controls={controls}
        selected={selected}
        onChooseData={edit ? () => edit.onChooseData(widget.id) : undefined}
      />
    </div>
  );
});
