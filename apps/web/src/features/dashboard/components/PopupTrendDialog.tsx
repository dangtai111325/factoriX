/**
 * Ad Hoc / Popup Trend modal (§19): opens from any bound widget, table row, KPI, collection item,
 * or Canvas mimic symbol to inspect multi-series history, place A/B cursors with Δt/Δv/min/max/avg
 * readout, switch time spans, and export CSV — reusing the dashboard runtime store (no extra WS).
 */
import React, { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { Download, RotateCcw, X } from 'lucide-react';
import { Dialog } from '../../../pages/13_DataModels/ui';
import { Button } from '../../../components/common/Button';
import { formatValue, isNumber } from '../format';
import { resolveTimeRange } from '../timeRange';
import { serverNowMs } from '../../../lib/liveStream';
import { entryKeyOf, type HistoryParams } from '../runtime/store';
import { useRuntime } from '../runtime/RuntimeProvider';
import { measuredAt, trendCsv, trendData, trendWindow, visibleCursor } from '../runtime/trend';
import { displayTimeZone } from '../../../lib/displayFormat';
import type { RelativeRange, SeriesData } from '../types';
import { EChart, tooltipBase, valueAxisStyle, timeAxis, type ChartOption } from '../widgets/EChart';
import { formatDuration, isNumericSeries, timeFull, uniqueLabels } from '../widgets/data';
import { MONO, TABULAR, seriesColor } from '../widgets/shared';

const SPANS: RelativeRange[] = ['15m', '1h', '6h', '24h', '7d'];

export interface PopupTrendDialogProps {
  open: boolean;
  title?: string;
  series: SeriesData[];
  onClose: () => void;
}

export const PopupTrendDialog: React.FC<PopupTrendDialogProps> = ({ open, title, series, onClose }) => {
  const { store, limits, theme, timeSync } = useRuntime();
  const [span, setSpan] = useState<RelativeRange>('1h');
  const [fixedEnd, setFixedEnd] = useState<number | null>(null);
  const [hidden, setHidden] = useState<Set<string>>(() => new Set());
  const [cursor, setCursor] = useState<'A' | 'B'>('A');
  const [exportNotice, setExportNotice] = useState('');
  const [width, setWidth] = useState(0);
  const chartRef = React.useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = chartRef.current;
    if (!open || !el) return;
    const measure = () => setWidth(Math.floor(el.clientWidth));
    measure();
    const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(measure) : null;
    observer?.observe(el);
    window.addEventListener('resize', measure);
    return () => { observer?.disconnect(); window.removeEventListener('resize', measure); };
  }, [open]);

  const tokens = useMemo(() => {
    const captions = uniqueLabels(series.map(s => s.unit ? `${s.label} (${s.unit})` : s.label));
    return series.flatMap((s, idx) => {
      const token = s.resolved?.ok && !s.error ? s.resolved.token : null;
      if (!token || !isNumericSeries(s) || s.resolved?.capabilities?.historical === false) return [];
      return [{
        token, id: JSON.stringify([token, s.binding.id, idx]), caption: captions[idx],
        color: seriesColor(s, idx, theme), binding: s.binding,
      }];
    });
  }, [series, theme]);

  const params = useMemo<HistoryParams>(() => {
    const fixed = fixedEnd === null ? null : resolveTimeRange({ kind: 'relative', last: span }, fixedEnd);
    return {
      range: fixed ? { kind: 'absolute', start: new Date(fixed.start).toISOString(), end: new Date(fixed.end).toISOString() }
        : { kind: 'relative', last: span },
      mode: 'operational', resolution: fixed ? 'raw' : 'auto',
      maxPoints: Math.min(2000, limits.default_points || 1500),
      liveAppend: !fixed,
    };
  }, [span, limits.default_points, fixedEnd]);

  const selectionKey = JSON.stringify([...new Set(tokens.filter(t => !hidden.has(t.id)).map(t => t.token))]);
  const selected = useMemo(() => JSON.parse(selectionKey) as string[], [selectionKey]);
  const keys = useMemo(() => selected.map(t => entryKeyOf(t, params)), [selected, params]);
  useEffect(() => {
    if (!open) return;
    const retained = selected.map(token => store.retainHistory(token, params));
    return () => retained.forEach(k => store.releaseHistory(k));
  }, [open, selected, params, store]);

  // Many source updates can arrive in the same second. Limit expensive redraws while
  // keeping A/B keyboard input and source choices immediately responsive.
  const subscribeHistory = React.useCallback((notify: () => void) => {
    let timer: number | null = null;
    let last = 0;
    const fire = () => { timer = null; last = performance.now(); notify(); };
    const off = store.subscribe(() => {
      if (timer !== null) return;
      const wait = 500 - (performance.now() - last);
      if (wait <= 0) fire();
      else timer = window.setTimeout(fire, wait);
    });
    return () => { off(); if (timer !== null) window.clearTimeout(timer); };
  }, [store]);
  const signature = useSyncExternalStore(subscribeHistory, () => store.signature([], [], keys));
  const pinnedA = useSyncExternalStore(timeSync.subscribe, () => timeSync.getSnapshot().cursorA);
  const pinnedB = useSyncExternalStore(timeSync.subscribe, () => timeSync.getSnapshot().cursorB);
  const timeRange = useMemo(() => resolveTimeRange(params.range, serverNowMs()), [params, signature]);
  const syncState = {
    cursorA: visibleCursor(pinnedA, timeRange),
    cursorB: visibleCursor(pinnedB, timeRange),
  };

  const activeList = useMemo(() => tokens.filter(t => !hidden.has(t.id)).map(t => {
    const key = entryKeyOf(t.token, params);
    return { ...t, key, ...trendData(store.getHistory(key), t.binding, timeRange) };
  }), [tokens, hidden, store, params, timeRange, signature]);

  const times = useMemo(() => [...new Set(activeList.flatMap(s => s.exact
    ? s.pts.filter(p => p.v !== null).map(p => p.t) : []))].sort((a, b) => a - b), [activeList]);
  const showUnknown = activeList.some(s => s.unknown);
  const ready = showUnknown || activeList.some(s => s.st.count);
  const pending = activeList.some(s => s.loading);
  const failed = activeList.filter(s => s.failed);
  const canExport = fixedEnd !== null && !store.contactLost && activeList.length > 0 && activeList.every(s => s.exact);
  const hasWindow = syncState.cursorA !== null && syncState.cursorB !== null;
  const setPinned = (value: number, which = cursor) => {
    if (which === 'A') timeSync.setCursorA(value);
    else timeSync.setCursorB(value);
  };

  const option = useMemo<ChartOption>(() => {
    const markLines: Array<Record<string, unknown>> = [];
    if (syncState.cursorA !== null) {
      markLines.push({ xAxis: syncState.cursorA, lineStyle: { color: '#2563EB', width: 1.5, type: 'dashed' }, label: { formatter: 'A', color: '#2563EB' } });
    }
    if (syncState.cursorB !== null) {
      markLines.push({ xAxis: syncState.cursorB, lineStyle: { color: '#DC2626', width: 1.5, type: 'dashed' }, label: { formatter: 'B', color: '#DC2626' } });
    }
    return {
      grid: { left: 10, right: 16, top: 24, bottom: 42, containLabel: true },
      tooltip: { trigger: 'axis', ...tooltipBase(theme, 1) },
      legend: { bottom: 0, type: 'scroll', selectedMode: false, textStyle: { color: theme.text, fontSize: 11 } },
      xAxis: timeAxis(theme, 1, timeRange, width),
      yAxis: { type: 'value', scale: true, ...valueAxisStyle(theme, 1) },
      dataZoom: [{ type: 'inside', xAxisIndex: 0 }],
      series: activeList.filter(s => s.st.count || s.unknown).flatMap((s, idx) => {
        const lines: ChartOption[] = [];
        if (s.st.count) lines.push({
          name: s.caption, id: s.id, type: 'line',
          showSymbol: s.st.count < 200 || !!s.unknown, symbolSize: 5, symbol: 'circle', triggerLineEvent: true,
          connectNulls: false, color: s.color,
          lineStyle: { width: 1.8 }, data: s.gapped.data,
        });
        if (s.unknown) lines.push({
          name: s.caption + ' · quality unknown', id: 'unknown-' + s.id, type: 'line',
          showSymbol: true, symbol: 'emptyCircle', symbolSize: 5,
          connectNulls: false, color: s.color,
          lineStyle: { type: 'dashed', width: 1.6 }, data: s.unknown,
        });
        if (idx === 0 && markLines.length) {
          lines[0].markLine = { silent: true, symbol: 'none', animation: false, data: markLines };
        }
        return lines;
      }),
    };
  }, [activeList, theme, timeRange, width, syncState.cursorA, syncState.cursorB]);

  const onEvents = useMemo(
    () => ({
      click: (p: any) => {
        if (String(p?.seriesId).startsWith('unknown-')) return;
        const ts = Array.isArray(p?.value) ? p.value[0] : p?.axisValue;
        if (!isNumber(ts) || !times.includes(ts)) return;
        setPinned(ts, p?.event?.event?.shiftKey ? 'B' : cursor);
      },
    }),
    [timeSync, times, cursor],
  );

  const exportCsv = () => {
    if (!canExport || store.contactLost || store.signature([], [], keys) !== signature) {
      setExportNotice('Readings changed. Check the updated results and try exporting again.');
      return;
    }
    const csv = trendCsv(activeList);
    if (!csv) {
      setExportNotice('A complete CSV could not be produced. Check the selected sources.');
      return;
    }
    setExportNotice('');
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${(title || 'popup_trend').replace(/[^A-Za-z0-9_-]+/g, '_')}_${span}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  if (!open) return null;

  return (
    <Dialog open={open} onClose={onClose} title={title || 'Ad Hoc Trend Analysis'} width="xl">
      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1 bg-slate-100 p-1 rounded-lg">
            {SPANS.map((sp) => (
              <button
                key={sp}
                type="button"
                aria-pressed={span === sp}
                onClick={() => setSpan(sp)}
                className={`px-2.5 py-1 rounded-md text-[12px] font-semibold transition ${
                  span === sp ? 'bg-[#111B37] text-white shadow-sm' : 'text-[#475569] hover:text-[#111B37]'
                }`}
              >
                {sp}
              </button>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-700">
            <Button size="sm" variant="outline" onClick={() => setFixedEnd(fixedEnd === null ? serverNowMs() : null)}>
              {fixedEnd === null ? 'Review raw samples' : 'Resume live'}
            </Button>
            {failed.length > 0 && <Button size="sm" variant="outline" onClick={() => store.retryHistory(failed.map(s => s.key))}>
              Retry failed sources
            </Button>}
            <Button size="sm" variant="outline" icon={<Download className="w-3.5 h-3.5" />} onClick={exportCsv} disabled={!canExport}>
              Export CSV
            </Button>
          </div>
        </div>
        <div className="space-y-1 text-xs text-slate-600">
          <p>{fixedEnd === null ? 'Live window' : 'Fixed raw window'} · {displayTimeZone()} · {timeFull(timeRange.start)} → {timeFull(timeRange.end)}</p>
          {exportNotice && <p role="status" className="text-amber-800">{exportNotice}</p>}
          {store.contactLost && <p role="status" className="text-amber-800">Connection lost. Readings may be out of date.</p>}
          {showUnknown && <p className="text-amber-800">Dashed lines and open circles show model snapshots with unknown quality. Freshness applies to current values only. Statistics and A/B use GOOD readings only.</p>}
          {series.length > tokens.length && <p>{series.length - tokens.length} sources without available numeric history excluded.</p>}
          {fixedEnd === null ? <p>Choose Review raw samples to fix the window for export and exact A/B comparison.</p>
            : !canExport ? <p>Each visible source needs raw samples with unique timestamps and at least one GOOD reading. Try a shorter range or hide sources with missing data.</p>
            : <p>CSV includes all returned samples in UTC and their quality, even those excluded from calculations. Model snapshots may cover only part of the selected time range.</p>}
        </div>

        <div className="flex flex-wrap gap-1.5">
          {tokens.map((s) => {
            const checked = !hidden.has(s.id);
            return (
              <button
                key={s.id}
                type="button"
                aria-pressed={checked}
                disabled={checked && activeList.length === 1}
                onClick={() => setHidden(prev => {
                  const next = new Set(prev);
                  if (next.has(s.id)) next.delete(s.id);
                  else next.add(s.id);
                  return next;
                })}
                className={`inline-flex min-w-0 max-w-full items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium border transition ${
                  checked ? 'bg-white border-[#94A3B8] text-[#111B37]' : 'bg-slate-50 border-[#E2E8F0] text-slate-500'
                }`}
              >
                <span className="w-2 h-2 rounded-full shrink-0" style={{ background: checked ? s.color : '#CBD5E1' }} />
                <span className="truncate" title={s.caption}>{s.caption}</span>
              </button>
            );
          })}
        </div>

        <div className="rounded-xl border p-2" style={{ background: theme.surface, borderColor: theme.border }}>
          <div ref={chartRef} className="min-w-0">
            {ready ? width > 0 && (
              <EChart option={option} width={width} height={width < 450 ? 225 : 320} theme={theme} onEvents={onEvents} ariaLabel="Ad hoc popup trend chart" />
            ) : (
              <div className="h-[130px] flex items-center justify-center text-[13px]" role="status" style={{ color: theme.text_muted }}>
                {pending ? 'Loading history for this window…' : !tokens.length ? 'Choose numeric sources with history to inspect a trend.'
                  : failed.length ? 'Could not read history. Retry the failed sources.' : 'No GOOD readings. Try a longer window.'}
              </div>
            )}
          </div>
        </div>

        {times.length > 0 && <div className="flex items-center flex-wrap gap-2 text-xs text-slate-700">
          <span>Set cursor</span>
          {(['A', 'B'] as const).map(which =>
            <button type="button" key={which} aria-pressed={cursor === which} onClick={() => setCursor(which)}
              className={`h-8 w-8 rounded border font-bold ${cursor === which ? 'border-blue-700 text-blue-800 bg-blue-50' : 'border-slate-300'}`}>{which}</button>)}
          <button type="button" className="h-8 rounded border px-2" onClick={() => setPinned(times[0], 'A')}>First → A</button>
          <input type="range" min={0} max={times.length - 1} step={1}
            aria-label={`Cursor ${cursor} sample`} className="min-w-24 flex-1"
            value={Math.max(0, times.indexOf((cursor === 'A' ? syncState.cursorA : syncState.cursorB) ?? NaN))}
            onChange={e => setPinned(times[Number(e.target.value)])} />
          <button type="button" className="h-8 rounded border px-2" onClick={() => setPinned(times[times.length - 1], 'B')}>Last → B</button>
          {(pinnedA !== null || pinnedB !== null) && <Button size="sm" variant="ghost" icon={<RotateCcw className="w-3 h-3" />} onClick={() => timeSync.clearCursors()}>
            Clear A/B
          </Button>}
        </div>}
        {!times.length && (pinnedA != null || pinnedB != null) && (
          <Button size="sm" variant="ghost" onClick={() => timeSync.clearCursors()}>Clear A/B</Button>
        )}
        {(pinnedA != null || pinnedB != null) && !hasWindow && <p className="text-xs text-slate-700">
          A · {pinnedA == null ? 'unset' : syncState.cursorA === null ? 'outside window' : timeFull(pinnedA)}
          {' · '}B · {pinnedB == null ? 'unset' : syncState.cursorB === null ? 'outside window' : timeFull(pinnedB)}
        </p>}
        {syncState.cursorA !== null && syncState.cursorB !== null && (
          <div className="rounded-lg border border-blue-200 bg-blue-50/70 px-3 py-2 text-[12px] flex flex-wrap items-center gap-4 text-[#111B37]">
            <span className="font-semibold">A/B Window Δt: {formatDuration(Math.abs(syncState.cursorB - syncState.cursorA))}</span>
            <span className="text-[#475569]">A: {timeFull(syncState.cursorA)}</span>
            <span className="text-[#475569]">B: {timeFull(syncState.cursorB)}</span>
          </div>
        )}

        <p className="text-xs text-slate-600">
          {times.length > 0 && 'Pick a sample with the slider or a chart point. Shift-click sets B. '}
          A/B uses exact GOOD measurements. A dash means no exact reading. Last is the last GOOD value in the full window.
        </p>
        <div className="overflow-x-auto rounded-lg border border-[#E3EAF3]">
          <table className="w-full text-left text-[12px]" style={TABULAR}>
            <thead className="bg-slate-50 text-[#475569] border-b border-[#E3EAF3]">
              <tr>
                <th className="py-1.5 px-2.5 font-semibold">Series</th>
                <th className="py-1.5 px-2.5 font-semibold text-right">Last</th>
                <th className="py-1.5 px-2.5 font-semibold text-right">Min{hasWindow ? ' A/B' : ''}</th>
                <th className="py-1.5 px-2.5 font-semibold text-right">Max{hasWindow ? ' A/B' : ''}</th>
                <th className="py-1.5 px-2.5 font-semibold text-right">Avg{hasWindow ? ' A/B' : ''}</th>
                {syncState.cursorA !== null && <th className="py-1.5 px-2.5 font-semibold text-right text-blue-700">At A</th>}
                {syncState.cursorB !== null && <th className="py-1.5 px-2.5 font-semibold text-right text-red-700">At B</th>}
                {syncState.cursorA !== null && syncState.cursorB !== null && (
                  <th className="py-1.5 px-2.5 font-semibold text-right">Δ (B - A)</th>
                )}
              </tr>
            </thead>
            <tbody className="divide-y divide-[#EEF2F6]">
              {activeList.map((s) => {
                const aSample = s.exact ? measuredAt(s.pts, syncState.cursorA) : null;
                const bSample = s.exact ? measuredAt(s.pts, syncState.cursorB) : null;
                const win = syncState.cursorA !== null && syncState.cursorB !== null
                  ? trendWindow(s.exact ? s.pts : [], syncState.cursorA, syncState.cursorB) : s.st;
                const dv = aSample !== null && bSample !== null ? bSample - aSample : null;
                return (
                  <tr key={s.id}>
                    <td className="py-1.5 px-2.5 font-medium text-[#111B37]">
                      <span className="inline-block w-2 h-2 rounded-full mr-1.5" style={{ background: s.color }} />
                      {s.caption}
                      {s.notes.map(note => <span key={note} className="block text-[11px] text-amber-800">{note}</span>)}
                    </td>
                    <td className="py-1.5 px-2.5 text-right" style={{ fontFamily: MONO }}>{formatValue(s.st.last)}</td>
                    <td className="py-1.5 px-2.5 text-right" style={{ fontFamily: MONO }}>{formatValue(win.min)}</td>
                    <td className="py-1.5 px-2.5 text-right" style={{ fontFamily: MONO }}>{formatValue(win.max)}</td>
                    <td className="py-1.5 px-2.5 text-right" style={{ fontFamily: MONO }}>{formatValue(win.avg)}</td>
                    {syncState.cursorA !== null && (
                      <td className="py-1.5 px-2.5 text-right text-blue-700" style={{ fontFamily: MONO }}>
                        {formatValue(aSample)}
                      </td>
                    )}
                    {syncState.cursorB !== null && (
                      <td className="py-1.5 px-2.5 text-right text-red-700" style={{ fontFamily: MONO }}>
                        {formatValue(bSample)}
                      </td>
                    )}
                    {syncState.cursorA !== null && syncState.cursorB !== null && (
                      <td className="py-1.5 px-2.5 text-right font-semibold" style={{ fontFamily: MONO }}>
                        {dv === null ? '—' : `${dv >= 0 ? '+' : ''}${formatValue(dv)}`}
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        <div className="flex justify-end">
          <Button variant="primary" size="sm" icon={<X className="w-3.5 h-3.5" />} onClick={onClose}>
            Close
          </Button>
        </div>
      </div>
    </Dialog>
  );
};
