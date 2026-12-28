import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatTimestamp as time } from '../../lib/format';
import { queryHistorianSeries, type HistorianSeriesResult } from '../../lib/storagePhysicalApi';
import { historyPlotLayers, historyPlotPoints, historyRange } from '../dataSources/recentHistoryPlot';
import type { Incident, Transition } from './alarmApi';
import { incidentHistoryUrl, incidentHistoryWindow } from './alarmNavigation';

export function AlarmClockGuide() {
  return <p className="text-xs leading-relaxed text-fx-muted">
    Local times. Occurred is when the owner recorded the transition. Received marks the start of the
    database transaction here. It may precede the transition within that transaction. These times alone
    cannot establish network delay or clock drift.
  </p>;
}

export function TransitionTimes({ row }: { row: Transition }) {
  return <div className="tabular-nums">
    <span>Occurred </span><time dateTime={row.occurred_at}>{time(row.occurred_at)}</time>
    <p className="text-xs text-fx-muted">Received <time dateTime={row.received_at}>{time(row.received_at)}</time></p>
    {row.source_at && <p className="text-xs text-fx-muted">Source <time dateTime={row.source_at}>{time(row.source_at)}</time></p>}
  </div>;
}

export function ActorLabel({ row }: { row: Transition }) {
  if (!row.actor) return <>System</>;
  const label = !row.replica && row.actor_label;
  return <span title={row.actor} className="break-words">
    {label || (row.replica ? 'Origin account · ' : 'Account · ') + row.actor}
  </span>;
}

export function TrendLink({ item }: { item: Transition | Incident }) {
  const url = incidentHistoryUrl(item);
  return url ? <Link className="text-fx-primary underline" to={url}>Historian trend · ±15 min</Link> : null;
}

type Window = NonNullable<ReturnType<typeof incidentHistoryWindow>>;
type PlotSeries = Pick<HistorianSeriesResult, 'status' | 'points' | 'bucket_ms' | 'unit' | 'truncated' |
  'fidelity' | 'integer_precision_limited' | 'data_epoch' | 'series_key'>;

export function IncidentPlot({ series, range, epoch }: { series?: PlotSeries; range: Window; epoch?: number }) {
  if (!series || series.series_key !== range.token) return <p>History unavailable for this source.</p>;
  if (series.fidelity?.toLowerCase() === 'latest_only') return <p>Only the latest snapshot is mirrored here.</p>;
  if (epoch != null && series.data_epoch != null && series.data_epoch !== epoch) {
    return <p>History belongs to a different data epoch. Check the source before comparing.</p>;
  }
  if (series.status === 'NO_DATA' || (series.status === 'OK' && !series.points.length)) {
    return <p>No retained samples in the activation window.</p>;
  }
  if (series.status !== 'OK') return <p>History unavailable for this source.</p>;
  if (series.integer_precision_limited) return <p>Open Historian Records to review exact large integers.</p>;
  const points = historyPlotPoints(series.points).filter(p => p.t >= range.from && p.t < range.to);
  // Keep the time axis fixed even when coverage is sparse or the incident just started.
  const blank = { v: null, unverified: null, aggregate: false };
  const chart = historyPlotLayers([{ ...blank, t: range.from }, ...points, { ...blank, t: range.to }], series.bucket_ms);
  if (!chart) return <p>No plottable numeric values. Check records and quality in Historian.</p>;
  return <figure className="space-y-1">
    <figcaption>
      {chart.aggregate ? 'Bucket averages · quality unavailable' : 'Numeric readings'} · {historyRange(chart.min, chart.max)} {series.unit}
      <span className="block text-xs text-fx-muted">Dashed marker at activation · {time(new Date(range.at).toISOString())}</span>
      {chart.unknown.dots.length > 0 && <span className="block text-xs text-amber-800">
        Amber dots · {chart.unknown.dots.length} unverified readings included in range.
      </span>}
      {series.truncated && <span className="block text-xs text-amber-800">Only part of this window is shown.</span>}
    </figcaption>
    <svg role="img" aria-label="History from 15 minutes before to 15 minutes after activation"
      viewBox="0 0 300 70" className="w-full max-h-36 bg-slate-50">
      <line x1="150" x2="150" y1="1" y2="69" stroke="#64748b" strokeDasharray="3 3" />
      {chart.main.dots.map(([x, y], i) => <circle key={i} cx={x} cy={y} r="1.5" fill="#134074" />)}
      {chart.unknown.dots.map(([x, y], i) => <circle key={'u' + i} cx={x} cy={y} r="1.5" fill="#B45309" />)}
    </svg>
    <div className="flex justify-between text-xs text-fx-muted"><span>−15 min</span><span>Activation</span><span>+15 min</span></div>
  </figure>;
}

function LoadTrend({ range, epoch }: { range: Window; epoch?: number }) {
  const [result, setResult] = useState<{ series?: HistorianSeriesResult } | null>(null);
  const { token, from, to } = range;
  useEffect(() => {
    const controller = new AbortController();
    queryHistorianSeries({
      sources: [token], mode: 'operational', resolution: 'auto', max_points: 180,
      start: new Date(from).toISOString(), end: new Date(to).toISOString(),
    }, controller.signal)
      .then(res => { if (!controller.signal.aborted) setResult({ series: res.series_list[0] }); })
      .catch(() => { if (!controller.signal.aborted) setResult({}); });
    return () => controller.abort();
  }, [token, from, to]);
  return result ? <IncidentPlot range={range} epoch={epoch} series={result.series} /> : <p role="status">Loading trend…</p>;
}

export function IncidentTrend({ item }: { item: Incident }) {
  const [open, setOpen] = useState(false);
  const range = incidentHistoryWindow(item);
  if (!range) return null;
  return <details className="rounded border border-fx-border p-2" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer font-semibold">Preview trend around activation · ±15 min</summary>
    {open && <LoadTrend key={item.id + range.token + range.at} range={range} epoch={item.origin_epoch} />}
  </details>;
}
