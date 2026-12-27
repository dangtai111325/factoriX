import React, { useEffect, useState } from 'react';
import { queryHistorianSeries } from '../../lib/storagePhysicalApi';
import { extendStateHistory, stateTimeline, type StateCache, type StateTimeline } from './stateTrend';
import { serverNowMs } from '../../lib/serverClock';
import type { SignalItem } from '../../types';
import { HistorianTrendChart } from '../historian/HistorianTrendChart';
import {
  findGaps, formatClock, formatDateTime, formatDuration, formatValue, indexResponse, isLatestOnlySeries,
  normalizeSeries, SERIES_COLORS, statusText,
} from '../historian/historianModel';

const WINDOWS = { '15m': 15 * 60_000, '1h': 3_600_000, '6h': 6 * 3_600_000 };

interface TrendChartProps {
  selectedSignals: SignalItem[];
  timeframe: keyof typeof WINDOWS;
  onTimeframeChange: (tf: keyof typeof WINDOWS) => void;
  onRemove: (signal: SignalItem) => void;
  onClear: () => void;
}

type Range = { startMs: number; endMs: number };
type Result = Range & { series: StateTimeline[] };

function describe(signal: SignalItem) {
  return [signal.originLabel, signal.resourcePath, signal.displayName || signal.key || signal.name].filter(Boolean).join(' · ');
}

/** Use the same authorized history, aggregation, units and gap rules as Historian. */
export const TrendChart: React.FC<TrendChartProps> = ({
  selectedSignals, timeframe, onTimeframeChange, onRemove, onClear,
}) => {
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState(false);
  const [zoom, setZoom] = useState<Range | null>(null);
  const [picked, setPicked] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    const cache = new Map<string, StateCache>();
    setPicked('');
    setResult(null);
    setError(false);
    const load = async () => {
      const endMs = zoom?.endMs ?? serverNowMs();
      const startMs = zoom?.startMs ?? endMs - WINDOWS[timeframe];
      try {
        const response = await queryHistorianSeries({
          sources: selectedSignals.map((s) => s.id),
          start: new Date(startMs).toISOString(), end: new Date(endMs).toISOString(),
          mode: 'operational', resolution: 'auto', max_points: 600,
        }, controller.signal);
        if (controller.signal.aborted) return;
        const index = indexResponse(response);
        const series: StateTimeline[] = [];
        // At most five extra requests per refresh across all signals, one at a time.
        // Keep the existing cancellation scope, so changing selection or zoom stops the walk.
        let remaining = 5;
        for (const [i, signal] of selectedSignals.entries()) {
          const row = index.get(signal.id);
          if (!row) { cache.delete(signal.id); continue; }
          const extended = await extendStateHistory(row, startMs, cache, async (end, max_points) => {
            if (controller.signal.aborted || remaining <= 0) return undefined;
            remaining--;
            const page = await queryHistorianSeries({
              sources: [signal.id], start: new Date(startMs).toISOString(), end,
              mode: 'operational', resolution: 'auto', max_points,
            }, controller.signal);
            return indexResponse(page).get(signal.id);
          });
          if (controller.signal.aborted) return;
          const label = describe(signal);
          series.push(stateTimeline({ ...normalizeSeries(extended, SERIES_COLORS[i], label), label }, startMs, endMs));
        }
        setResult({ startMs, endMs, series });
        setError(false);
      } catch {
        if (controller.signal.aborted) return;
        setResult(null);
        setPicked('');
        setError(true);
      } finally {
        if (!controller.signal.aborted && !zoom) timer = window.setTimeout(load, 5000);
      }
    };
    void load();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [selectedSignals, timeframe, zoom]);

  const visible = result?.series.filter((s) => s.points.length > 0) ?? [];
  return (
    <section className="bg-white border border-[#CBD5E1] rounded-xl p-4 space-y-3" aria-label="Comparative Trend">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong className="text-[13px] text-[#111B37]">Comparative Trend ({selectedSignals.length}/4)</strong>
        <div className="flex items-center gap-1 text-xs">
          {zoom && <button className="text-blue-700 px-2 py-1" onClick={() => setZoom(null)}>Reset zoom</button>}
          {(Object.keys(WINDOWS) as Array<keyof typeof WINDOWS>).map((tf) => (
            <button type="button" key={tf} aria-pressed={!zoom && timeframe === tf}
              onClick={() => { setZoom(null); onTimeframeChange(tf); }}
              className={`rounded px-2 py-1 ${!zoom && timeframe === tf ? 'bg-slate-800 text-white' : 'text-slate-600 hover:bg-slate-100'}`}>
              {tf}
            </button>
          ))}
          <button type="button" className="ml-2 text-blue-700 hover:underline" onClick={onClear}>Clear all</button>
        </div>
      </div>
      <div className="flex flex-wrap gap-2">
        {selectedSignals.map((signal, i) => {
          const series = result?.series.find((s) => s.token === signal.id);
          const label = describe(signal);
          const note = !result ? null : !series ? 'Source unavailable' : isLatestOnlySeries(series) ? 'Latest only'
            : statusText(series.status) || [
                series.downsampled && 'Aggregated',
                series.truncated ? 'Point limit reached' : series.coverage === 'PARTIAL' && 'Partial history',
              ].filter(Boolean).join(' · ');
          return (
            <button type="button" key={signal.id} onClick={() => onRemove(signal)} aria-label={`Remove ${label} from trend`}
              title={[label, ...(series?.notes ?? [])].join('\n')} className="inline-flex max-w-full items-center gap-1.5 rounded border border-slate-200 px-2 py-1 text-xs hover:border-slate-500">
              <span className="h-2 w-2 shrink-0 rounded-full" style={{ backgroundColor: SERIES_COLORS[i] }} />
              <span className="truncate">{label}</span>
              {series?.unit && <span>{series.unit}</span>}
              {note && <span className="text-slate-600">{note}</span>}
              <span aria-hidden="true">×</span>
            </button>
          );
        })}
      </div>
      {error ? (
        <p role="alert" className="text-sm text-red-700">Could not load trend history. {zoom ? 'Reset zoom to retry.' : 'Retrying automatically.'}</p>
      ) : result && visible.length ? (
        <HistorianTrendChart series={visible} tableHint={false} compareSeries={[]} mode="operational" layout="lanes"
          startMs={result.startMs} endMs={result.endMs} markers={[]}
          gapsBySeries={new Map(visible.map((s) => [s.token, findGaps(s, result.startMs, result.endMs)]))}
          onBrush={(startMs, endMs) => setZoom({ startMs, endMs })}
          onPick={(s, p) => setPicked([s.label, formatDateTime(p.t, true), formatValue(p.raw, s.unit), p.q].filter(Boolean).join(' · '))}
        />
      ) : (
        <p role="status" className="py-3 text-center text-sm text-slate-600">
          {result ? 'No operational history available for this time range.' : 'Loading history…'}
        </p>
      )}
      {visible.map((s) => {
        const win = s.stateWindow;
        if (!win && !s.truncated) return null;
        const from = win?.measuredFrom ?? s.points[0].t;
        const to = win?.measuredUntil ?? s.points[s.points.length - 1].t;
        return (
          <div key={s.token} className="text-xs text-slate-700 break-words">
            <strong>{s.label}</strong> · {formatClock(from)}–{formatClock(to)}
            {s.truncated && <span className="ml-2 text-amber-800">Partial range · earlier states not loaded</span>}
            {win && (
              <details>
                <summary className="cursor-pointer">
                  Start · {win.initial === null ? 'Unknown' : win.initial || 'Empty text'} · GOOD coverage {win.coveragePct}% · {win.changes} observed changes · {win.durations.size} states
                  {win.missingMs > 0 && ` · Gaps ${formatDuration(win.missingMs)}`}
                </summary>
                <p>Durations and changes use only GOOD readings within the server hold limit. Time before the first reading is unknown.</p>
                <ul className="max-h-36 overflow-auto">
                  {Array.from(win.durations, ([state, ms]) => (
                    <li key={state}>{state || 'Empty text'} · {ms < 1000 ? ms + ' ms' : formatDuration(ms)}</li>
                  ))}
                </ul>
              </details>
            )}
          </div>
        );
      })}
      {picked && <p className="break-words text-xs text-slate-700">{picked}</p>}
    </section>
  );
};
