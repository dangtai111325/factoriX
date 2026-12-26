import { InlineNotice } from '../../components/common/InlineNotice';
import { RemoteLoadingState } from '../../components/common/RemoteResourceState';
import React, { useEffect, useState } from 'react';
import { queryHistorianSeries, type HistorianSeriesResult } from '../../lib/storagePhysicalApi';
import { serverNowMs } from '../../lib/serverClock';
import type { Source } from './api';
import { historyPlotPoints, historyRange } from './recentHistoryPlot';

export function RecentHistory({ source }: { source: Source }) {
  const [answer, setAnswer] = useState<{ series?: HistorianSeriesResult; error?: string }>();
  useEffect(() => {
    const ctrl = new AbortController(), end = serverNowMs();
    const token = source.kind === 'signal' ? source.point_id : 'mod:' + source.model_id + ':' + source.field_path;
    setAnswer(undefined);
    queryHistorianSeries({ sources: [token], start: new Date(end - 3600000).toISOString(), end: new Date(end).toISOString(),
      mode: source.capabilities.history_modes.includes('operational') ? 'operational' : 'recorded',
      resolution: 'auto', max_points: 100 }, ctrl.signal)
      .then(r => { if (!ctrl.signal.aborted) setAnswer({ series: r.series_list[0] }); })
      .catch(e => { if (!ctrl.signal.aborted) setAnswer({ error: e.message }); });
    return () => ctrl.abort();
  }, [source]);
  if (!answer) return <RemoteLoadingState subject="recent history" className="!py-3" />;
  if (answer.error) return <InlineNotice>{answer.error}</InlineNotice>;
  const series = answer.series;
  if (!series?.points.length) return <p>No retained samples in the last hour.</p>;
  const points = historyPlotPoints(series.points);
  const valid = points.filter((p): p is typeof p & { v: number } => Number.isFinite(p.t) && p.v !== null);
  if (!valid.length) return <p>Last hour · {series.total} samples. No verified numeric samples or numeric buckets to plot.</p>;
  const ts = points.filter(p => Number.isFinite(p.t)).map(p => p.t);
  const t0 = Math.min(...ts), t1 = Math.max(...ts), dt = Math.max(1, t1 - t0);
  const min = Math.min(...valid.map(p => p.v)), max = Math.max(...valid.map(p => p.v));
  let fresh = true, previousTime: number | null = null;
  const commands = points.map(p => {
    if (p.v === null || !Number.isFinite(p.t)) { fresh = true; return ''; }
    if (series.bucket_ms && previousTime !== null && p.t - previousTime > series.bucket_ms * 1.5) fresh = true;
    const move = fresh; fresh = false; previousTime = p.t;
    return (move ? 'M' : 'L') + (5 + (p.t - t0) / dt * 290) + ' ' + (max === min ? 35 : 65 - (p.v - min) / (max - min) * 60);
  }).join(' ');
  const aggregate = valid.some(p => p.aggregate);
  return <figure className="my-3">
    <figcaption className="mb-2 space-y-1">
      <span className="block font-semibold">Last hour · {series.total} samples</span>
      <span className="tabular-nums" title={min + ' – ' + max}>{historyRange(min, max)} {series.unit || source.unit}</span>
      {aggregate && <span className="block text-xs text-fx-muted">Bucket averages, quality not provided</span>}
    </figcaption>
    <svg role="img" aria-label={aggregate ? 'Recent numeric bucket averages' : 'Recent good numeric samples'}
      viewBox="0 0 300 70" className="w-full max-h-36 bg-slate-50">
      <path d={commands} fill="none" stroke="#134074" strokeWidth="2"/>
      {valid.length === 1 && <circle cx={5 + (valid[0].t - t0) / dt * 290} cy="35" r="3" fill="#134074"/>}
    </svg>
    <small className="text-xs text-fx-muted">{new Date(t0).toLocaleTimeString()} – {new Date(t1).toLocaleTimeString()}</small>
  </figure>;
}
