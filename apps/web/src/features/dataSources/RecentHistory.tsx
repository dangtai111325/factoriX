import { InlineNotice } from '../../components/common/InlineNotice';
import { RemoteLoadingState } from '../../components/common/RemoteResourceState';
import React, { useEffect, useState } from 'react';
import { queryHistorianSeries, type HistorianSeriesResult } from '../../lib/storagePhysicalApi';
import { serverNowMs } from '../../lib/serverClock';
import type { Source } from './api';
import { historyPlotLayers, historyPlotPoints, historyRange } from './recentHistoryPlot';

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
  if (series.integer_precision_limited) return <InlineNotice>Large integers cannot be plotted exactly. Open Historian Records for exact values.</InlineNotice>;
  const layers = historyPlotLayers(historyPlotPoints(series.points), series.bucket_ms);
  if (!layers) return <p>Last hour · {series.total} samples. No plottable numeric values. Check quality in Historian.</p>;
  const { t0, t1, min, max, main, unknown, aggregate } = layers;
  return <figure className="my-3">
    <figcaption className="mb-2 space-y-1">
      <span className="block font-semibold">Last hour · {series.total} samples</span>
      <span className="tabular-nums" title={min + ' – ' + max}>{historyRange(min, max)} {series.unit || source.unit}</span>
      {aggregate && <span className="block text-xs text-fx-muted">Bucket averages, quality not provided</span>}
      {unknown.dots.length > 0 && (
        <span className="block text-xs text-amber-800">
          Dashed line · {unknown.dots.length} unverified readings included in range. GOOD numeric readings · {main.dots.length}.
        </span>
      )}
    </figcaption>
    <svg role="img" aria-label={aggregate ? 'Recent numeric bucket averages' : unknown.dots.length ? 'Recent readings, dashed for unverified values' : 'Recent good numeric samples'}
      viewBox="0 0 300 70" className="w-full max-h-36 bg-slate-50">
      <path d={main.path} fill="none" stroke="#134074" strokeWidth="2"/>
      {main.dots.map(([x, y], i) => <circle key={i} cx={x} cy={y} r={1.5} fill="#134074"/>)}
      <path d={unknown.path} fill="none" stroke="#B45309" strokeDasharray="3 4" strokeWidth="1.5"/>
      {unknown.dots.map(([x, y], i) => <circle key={'unknown-' + i} cx={x} cy={y} r={1} fill="#B45309"/>)}
    </svg>
    <small className="text-xs text-fx-muted">{new Date(t0).toLocaleTimeString()} – {new Date(t1).toLocaleTimeString()}</small>
  </figure>;
}
