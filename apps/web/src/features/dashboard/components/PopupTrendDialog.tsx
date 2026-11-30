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
import { rangeStatsBetween, sampleAtTime } from '../runtime/timeSync';
import type { RelativeRange, SeriesData } from '../types';
import { EChart, tooltipBase, valueAxisStyle, timeAxis, type ChartOption } from '../widgets/EChart';
import { formatDuration, isNumericSeries, numericPoints, stats, timeFull, withGaps } from '../widgets/data';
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
  const [selectedTokens, setSelectedTokens] = useState<Set<string>>(() => new Set());

  const tokens = useMemo(
    () =>
      series
        .map((s, idx) => ({
          token: s.resolved?.ok && s.resolved.token ? s.resolved.token : null,
          label: s.label,
          unit: s.unit || '',
          color: seriesColor(s, idx, theme),
          series: s,
        }))
        .filter((x): x is typeof x & { token: string } => Boolean(x.token)),
    [series, theme],
  );

  useEffect(() => {
    if (!open) return;
    setSelectedTokens(new Set(tokens.map((t) => t.token)));
  }, [open, tokens]);

  const params = useMemo<HistoryParams>(
    () => ({
      range: { kind: 'relative', last: span },
      mode: 'operational',
      resolution: 'auto',
      maxPoints: Math.min(2000, limits.default_points || 1500),
      liveAppend: true,
    }),
    [span, limits.default_points],
  );

  useEffect(() => {
    if (!open || !tokens.length) return;
    const keys = tokens.map((t) => store.retainHistory(t.token, params));
    return () => keys.forEach((k) => store.releaseHistory(k));
  }, [open, tokens, params, store]);

  useSyncExternalStore(store.subscribe, store.getVersion);
  const syncState = useSyncExternalStore(timeSync.subscribe, timeSync.getSnapshot);

  const timeRange = useMemo(() => resolveTimeRange({ kind: 'relative', last: span }, serverNowMs()), [span, store.lastUpdateAt]);

  const loadedSeries = useMemo(() => {
    return tokens.map((t, idx) => {
      const hEntry = store.getHistory(entryKeyOf(t.token, params));
      const pts = hEntry?.data
        ? hEntry.data.points
        : t.series.history?.points || [];
      const numPts = numericPoints(pts);
      const bucketMs = hEntry?.data?.bucket_ms ?? t.series.history?.bucket_ms;
      const gapped = withGaps(numPts, bucketMs);
      return {
        ...t,
        index: idx,
        loading: Boolean(hEntry?.loading && !hEntry.data),
        error: hEntry?.error || null,
        pts,
        numPts,
        gapped,
        st: stats(numPts),
        bucketMs,
      };
    });
  }, [tokens, store, params, store.getVersion()]);

  const activeList = loadedSeries.filter((s) => selectedTokens.has(s.token) && isNumericSeries(s.series));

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
      legend: { bottom: 0, type: 'scroll', textStyle: { color: theme.text, fontSize: 11 } },
      xAxis: timeAxis(theme, 1, timeRange, 760),
      yAxis: { type: 'value', scale: true, ...valueAxisStyle(theme, 1) },
      dataZoom: [{ type: 'inside', xAxisIndex: 0 }],
      series: activeList.map((s, idx) => ({
        name: s.unit ? `${s.label} (${s.unit})` : s.label,
        type: 'line',
        showSymbol: false,
        connectNulls: false,
        color: s.color,
        lineStyle: { width: 1.8 },
        data: s.gapped.data,
        markLine: idx === 0 && markLines.length ? { silent: true, symbol: 'none', animation: false, data: markLines } : undefined,
      })),
    };
  }, [activeList, theme, timeRange, syncState.cursorA, syncState.cursorB]);

  const onEvents = useMemo(
    () => ({
      click: (p: any) => {
        const ts = Array.isArray(p?.value) ? p.value[0] : p?.axisValue;
        if (!isNumber(ts)) return;
        if (p?.event?.event?.shiftKey) timeSync.setCursorB(ts);
        else timeSync.setCursorA(ts);
      },
    }),
    [timeSync],
  );

  const exportCsv = () => {
    const header = ['timestamp_iso', ...activeList.map((s) => `"${(s.label + (s.unit ? ` (${s.unit})` : '')).replace(/"/g, '""')}"`)];
    const rowMap = new Map<number, Array<string>>();
    activeList.forEach((s, idx) => {
      for (const p of s.numPts) {
        let row = rowMap.get(p.t);
        if (!row) {
          row = new Array<string>(activeList.length).fill('');
          rowMap.set(p.t, row);
        }
        row[idx] = p.v === null ? '' : String(p.v);
      }
    });
    const lines = [header.join(',')];
    Array.from(rowMap.entries())
      .sort((a, b) => a[0] - b[0])
      .forEach(([t, vals]) => lines.push([new Date(t).toISOString(), ...vals].join(',')));
    const blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8' });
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
                onClick={() => setSpan(sp)}
                className={`px-2.5 py-1 rounded-md text-[12px] font-semibold transition ${
                  span === sp ? 'bg-[#111B37] text-white shadow-sm' : 'text-[#475569] hover:text-[#111B37]'
                }`}
              >
                {sp}
              </button>
            ))}
          </div>
          <div className="flex items-center gap-2 text-[11px] text-[#64748B]">
            <span>Click chart to set Cursor A · Shift+Click for Cursor B</span>
            {(syncState.cursorA !== null || syncState.cursorB !== null) && (
              <Button size="sm" variant="ghost" icon={<RotateCcw className="w-3 h-3" />} onClick={() => timeSync.clearCursors()}>
                Clear A/B
              </Button>
            )}
            <Button size="sm" variant="outline" icon={<Download className="w-3.5 h-3.5" />} onClick={exportCsv} disabled={!activeList.length}>
              Export CSV
            </Button>
          </div>
        </div>

        <div className="flex flex-wrap gap-1.5">
          {loadedSeries.map((s) => {
            const checked = selectedTokens.has(s.token);
            return (
              <button
                key={s.token}
                type="button"
                onClick={() =>
                  setSelectedTokens((prev) => {
                    const next = new Set(prev);
                    if (next.has(s.token) && next.size > 1) next.delete(s.token);
                    else next.add(s.token);
                    return next;
                  })
                }
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium border transition ${
                  checked ? 'bg-white border-[#94A3B8] text-[#111B37]' : 'bg-slate-50 border-[#E2E8F0] text-[#94A3B8]'
                }`}
              >
                <span className="w-2 h-2 rounded-full" style={{ background: checked ? s.color : '#CBD5E1' }} />
                <span>{s.label}</span>
                {s.unit && <span className="text-[#64748B]">({s.unit})</span>}
              </button>
            );
          })}
        </div>

        <div className="rounded-xl border p-2" style={{ background: theme.surface, borderColor: theme.border }}>
          {activeList.length ? (
            <EChart option={option} width={820} height={320} theme={theme} onEvents={onEvents} ariaLabel="Ad hoc popup trend chart" />
          ) : (
            <div className="h-[240px] flex items-center justify-center text-[13px]" style={{ color: theme.text_muted }}>
              No numeric series selected for trend inspection.
            </div>
          )}
        </div>

        {syncState.cursorA !== null && syncState.cursorB !== null && (
          <div className="rounded-lg border border-blue-200 bg-blue-50/70 px-3 py-2 text-[12px] flex flex-wrap items-center gap-4 text-[#111B37]">
            <span className="font-semibold">A/B Window Δt: {formatDuration(Math.abs(syncState.cursorB - syncState.cursorA))}</span>
            <span className="text-[#475569]">A: {timeFull(syncState.cursorA)}</span>
            <span className="text-[#475569]">B: {timeFull(syncState.cursorB)}</span>
          </div>
        )}

        <div className="overflow-x-auto rounded-lg border border-[#E3EAF3]">
          <table className="w-full text-left text-[12px]" style={TABULAR}>
            <thead className="bg-slate-50 text-[#475569] border-b border-[#E3EAF3]">
              <tr>
                <th className="py-1.5 px-2.5 font-semibold">Series</th>
                <th className="py-1.5 px-2.5 font-semibold text-right">Last</th>
                <th className="py-1.5 px-2.5 font-semibold text-right">Min</th>
                <th className="py-1.5 px-2.5 font-semibold text-right">Max</th>
                <th className="py-1.5 px-2.5 font-semibold text-right">Avg</th>
                {syncState.cursorA !== null && <th className="py-1.5 px-2.5 font-semibold text-right text-blue-700">At A</th>}
                {syncState.cursorB !== null && <th className="py-1.5 px-2.5 font-semibold text-right text-red-700">At B</th>}
                {syncState.cursorA !== null && syncState.cursorB !== null && (
                  <th className="py-1.5 px-2.5 font-semibold text-right">Δ (B - A)</th>
                )}
              </tr>
            </thead>
            <tbody className="divide-y divide-[#EEF2F6]">
              {activeList.map((s) => {
                const aSample = syncState.cursorA !== null ? sampleAtTime(s.pts, syncState.cursorA) : null;
                const bSample = syncState.cursorB !== null ? sampleAtTime(s.pts, syncState.cursorB) : null;
                const win =
                  syncState.cursorA !== null && syncState.cursorB !== null
                    ? rangeStatsBetween(s.pts, syncState.cursorA, syncState.cursorB)
                    : null;
                const dv =
                  aSample && bSample && aSample.value !== null && bSample.value !== null ? bSample.value - aSample.value : null;
                return (
                  <tr key={s.token}>
                    <td className="py-1.5 px-2.5 font-medium text-[#111B37]">
                      <span className="inline-block w-2 h-2 rounded-full mr-1.5" style={{ background: s.color }} />
                      {s.label} {s.unit ? <span className="text-[#64748B]">({s.unit})</span> : null}
                    </td>
                    <td className="py-1.5 px-2.5 text-right" style={{ fontFamily: MONO }}>{formatValue(s.st.last)}</td>
                    <td className="py-1.5 px-2.5 text-right" style={{ fontFamily: MONO }}>{formatValue(win ? win.min : s.st.min)}</td>
                    <td className="py-1.5 px-2.5 text-right" style={{ fontFamily: MONO }}>{formatValue(win ? win.max : s.st.max)}</td>
                    <td className="py-1.5 px-2.5 text-right" style={{ fontFamily: MONO }}>{formatValue(win ? win.avg : s.st.avg)}</td>
                    {syncState.cursorA !== null && (
                      <td className="py-1.5 px-2.5 text-right text-blue-700" style={{ fontFamily: MONO }}>
                        {formatValue(aSample?.value ?? null)}
                      </td>
                    )}
                    {syncState.cursorB !== null && (
                      <td className="py-1.5 px-2.5 text-right text-red-700" style={{ fontFamily: MONO }}>
                        {formatValue(bSample?.value ?? null)}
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
