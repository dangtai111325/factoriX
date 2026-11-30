/**
 * R1 Universal Table, Matrix & Comparison widgets:
 * - asset_comparison
 * - summary_table
 * - sparkline_matrix
 * - status_history
 * - heatmap_matrix
 * - pareto
 */
import React, { useMemo, useState } from 'react';
import type { Mapping, SeriesData, WidgetRendererProps } from '../../types';
import { formatValue, isNumber, mapValue, thresholdColor, type ValueMode } from '../../format';
import { historyNotes, isNumericSeries, modeValue, numericPoints, stats, timeTick, uniqueNotes, unitOf, VALUE_MODES } from '../data';
import { computePareto } from '../transforms';
import { EChart, esc, categoryAxisStyle, tooltipBase, valueAxisStyle, type ChartOption } from '../EChart';
import {
  BodyMessage,
  decimalsOf,
  fontScale,
  FOOTNOTE_H,
  Footnote,
  hexAlpha,
  isDegraded,
  MONO,
  optBool,
  optColor,
  optEnum,
  optInt,
  optMappings,
  optNumOrNull,
  optThresholds,
  seriesColor,
  StateDot,
  TABULAR,
} from '../shared';

function optStringList(o: Record<string, unknown>, key: string, def: string[]): string[] {
  const v = o[key];
  return Array.isArray(v) && v.every((x) => typeof x === 'string') ? (v as string[]) : def;
}

// ------------------------------------------------------------------------------------------ 6. Asset comparison

export function AssetComparisonWidget({ options: o, data, theme, size, timeRange, mode, onPopupTrend }: WidgetRendererProps) {
  const rowLabel = optEnum(o, 'row_label', ['name', 'path'] as const, 'name');
  const valueMode = optEnum<ValueMode>(o, 'value_mode', VALUE_MODES, 'latest');
  const sortDir = optEnum(o, 'sort_dir', ['asc', 'desc'] as const, 'desc');
  const pageSize = optInt(o, 'page_size', 25, 10, 100);
  const showTotals = optBool(o, 'show_totals', false);
  const showUnit = optBool(o, 'show_unit', false);
  const decimals = decimalsOf(o);
  const [sortCol, setSortCol] = useState<string | null>(null);

  const { columns, rows } = useMemo(() => {
    const colSpecs = Array.isArray(o.columns)
      ? (o.columns as Array<{ key?: string; label?: string }>).filter((c) => c && typeof c.key === 'string')
      : [];

    // Group series by asset (resolved resource or source label)
    const rowMap = new Map<string, { asset: string; path: string; series: SeriesData[]; values: Map<string, { val: unknown; num: number | null; unit: string; state: ReturnType<typeof modeValue>['state']; s: SeriesData }> }>();
    const metricCols = new Set<string>(colSpecs.map((c) => c.key!));

    data.series.forEach((s) => {
      const r = s.resolved?.resource;
      const rKey = r?.id || s.label;
      const asset = r?.name || s.label;
      const metricKey = colSpecs.length ? (s.binding.label || s.resolved?.key || s.label) : (s.unit ? `Value (${s.unit})` : 'Value');
      metricCols.add(metricKey);
      const mv = modeValue(s, valueMode, timeRange);
      const rec = {
        val: mv.value,
        num: isNumber(mv.value) ? mv.value : null,
        unit: unitOf(s) || '',
        state: mv.state,
        s,
      };
      const existing = rowMap.get(rKey);
      if (existing) {
        existing.series.push(s);
        existing.values.set(metricKey, rec);
      } else {
        const m = new Map<string, typeof rec>();
        m.set(metricKey, rec);
        rowMap.set(rKey, { asset, path: r?.code || asset, series: [s], values: m });
      }
    });

    const cols = Array.from(metricCols);
    const list = Array.from(rowMap.values());
    if (sortCol) {
      list.sort((a, b) => {
        const va = a.values.get(sortCol)?.num ?? -Infinity;
        const vb = b.values.get(sortCol)?.num ?? -Infinity;
        return sortDir === 'asc' ? va - vb : vb - va;
      });
    }
    return { columns: cols, rows: list.slice(0, pageSize) };
  }, [data.series, o.columns, valueMode, timeRange, sortCol, sortDir, pageSize]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No assets bound" hint={mode === 'edit' ? 'Bind signals across multiple resources to compare' : null} />;

  return (
    <div style={{ width: size.width, height: size.height, overflow: 'auto' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, ...TABULAR }}>
        <thead>
          <tr style={{ borderBottom: `1px solid ${theme.border}`, background: theme.surface_alt }}>
            <th style={{ textAlign: 'left', padding: '6px 8px', color: theme.text_muted, fontWeight: 600 }}>Asset / Source</th>
            {columns.map((c) => (
              <th
                key={c}
                onClick={() => setSortCol(c)}
                style={{ textAlign: 'right', padding: '6px 8px', color: theme.text_muted, fontWeight: 600, cursor: 'pointer', whiteSpace: 'nowrap' }}
              >
                {c} {sortCol === c ? (sortDir === 'asc' ? '↑' : '↓') : ''}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, rIdx) => (
            <tr
              key={rIdx}
              onClick={() => onPopupTrend?.(r.series, r.asset)}
              style={{ borderBottom: `1px solid ${theme.chart_grid}`, cursor: onPopupTrend ? 'pointer' : 'default' }}
            >
              <td style={{ padding: '6px 8px', fontWeight: 600, color: theme.text }}>{rowLabel === 'path' ? r.path : r.asset}</td>
              {columns.map((c) => {
                const cell = r.values.get(c);
                if (!cell) return <td key={c} style={{ textAlign: 'right', padding: '6px 8px', color: theme.text_muted }}>—</td>;
                return (
                  <td key={c} style={{ textAlign: 'right', padding: '6px 8px', fontFamily: MONO, color: isDegraded(cell.state) ? theme.text_muted : theme.text }}>
                    {formatValue(cell.val, { decimals, unit: cell.unit, showUnit })}
                  </td>
                );
              })}
            </tr>
          ))}
          {showTotals && rows.length > 1 && (
            <tr style={{ borderTop: `2px solid ${theme.border}`, fontWeight: 700, background: theme.surface_alt }}>
              <td style={{ padding: '6px 8px', color: theme.text }}>Average</td>
              {columns.map((c) => {
                const nums = rows.map((r) => r.values.get(c)?.num).filter(isNumber);
                const avg = nums.length ? nums.reduce((a, b) => a + b, 0) / nums.length : null;
                return (
                  <td key={c} style={{ textAlign: 'right', padding: '6px 8px', fontFamily: MONO, color: theme.text }}>
                    {formatValue(avg, { decimals })}
                  </td>
                );
              })}
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 7. Summary statistics table

type StatMetric = 'last' | 'first' | 'min' | 'max' | 'avg' | 'sum' | 'count' | 'delta' | 'stddev' | 'coverage';

const METRIC_LABEL: Record<StatMetric, string> = {
  last: 'Last',
  first: 'First',
  min: 'Min',
  max: 'Max',
  avg: 'Avg',
  sum: 'Sum',
  count: 'Count',
  delta: 'Delta',
  stddev: 'StdDev',
  coverage: 'Good %',
};

export function SummaryTableWidget({ options: o, data, theme, size, mode, onPopupTrend }: WidgetRendererProps) {
  const metrics = optStringList(o, 'metrics', ['last', 'min', 'max', 'avg']) as StatMetric[];
  const orientation = optEnum(o, 'orientation', ['source_rows', 'metric_rows'] as const, 'source_rows');
  const showUnits = optBool(o, 'show_units', false);
  const showCoverage = optBool(o, 'show_coverage', true);
  const pageSize = optInt(o, 'page_size', 25, 10, 100);
  const highlight = optEnum(o, 'highlight', ['none', 'row_minmax', 'thresholds'] as const, 'none');
  const thresholds = useMemo(() => optThresholds(o), [o.thresholds]);
  const decimals = decimalsOf(o);

  const activeMetrics = useMemo(() => {
    const base = metrics.length ? metrics : (['last', 'min', 'max', 'avg'] as StatMetric[]);
    return showCoverage && !base.includes('coverage') ? [...base, 'coverage' as StatMetric] : base;
  }, [metrics, showCoverage]);

  const rows = useMemo(() => {
    return data.series.slice(0, pageSize).map((s, idx) => {
      const pts = numericPoints(s.history?.points);
      const valid = pts.filter((p): p is { t: number; v: number; q: string | null } => p.v !== null);
      const st = stats(pts);
      const sum = valid.reduce((a, p) => a + p.v, 0);
      const first = valid.length ? valid[0].v : null;
      const delta = st.last !== null && first !== null ? st.last - first : null;
      const variance = st.avg !== null && valid.length > 1 ? valid.reduce((a, p) => a + (p.v - st.avg!) ** 2, 0) / valid.length : null;
      const stddev = variance !== null ? Math.sqrt(variance) : null;
      const goodCount = pts.filter((p) => (p.q || 'GOOD').toUpperCase() === 'GOOD' && p.v !== null).length;
      const coverage = pts.length ? (goodCount / pts.length) * 100 : null;
      return {
        s,
        color: seriesColor(s, idx, theme),
        unit: unitOf(s) || '',
        vals: { last: st.last, first, min: st.min, max: st.max, avg: st.avg, sum: valid.length ? sum : null, count: valid.length, delta, stddev, coverage } as Record<StatMetric, number | null>,
      };
    });
  }, [data.series, pageSize, theme]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind numeric series for statistics' : null} />;

  const renderVal = (m: StatMetric, v: number | null, unit: string) => {
    if (v === null) return '—';
    if (m === 'count') return v.toLocaleString('en-US');
    if (m === 'coverage') return `${v.toFixed(1)}%`;
    return formatValue(v, { decimals, unit, showUnit: showUnits });
  };

  return (
    <div style={{ width: size.width, height: size.height, overflow: 'auto' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, ...TABULAR }}>
        <thead>
          <tr style={{ borderBottom: `1px solid ${theme.border}`, background: theme.surface_alt }}>
            <th style={{ textAlign: 'left', padding: '6px 8px', color: theme.text_muted, fontWeight: 600 }}>
              {orientation === 'source_rows' ? 'Source' : 'Metric'}
            </th>
            {orientation === 'source_rows'
              ? activeMetrics.map((m) => (
                  <th key={m} style={{ textAlign: 'right', padding: '6px 8px', color: theme.text_muted, fontWeight: 600 }}>
                    {METRIC_LABEL[m] || m}
                  </th>
                ))
              : rows.map((r, idx) => (
                  <th key={idx} style={{ textAlign: 'right', padding: '6px 8px', color: theme.text_muted, fontWeight: 600 }}>
                    {r.s.label}
                  </th>
                ))}
          </tr>
        </thead>
        <tbody>
          {orientation === 'source_rows'
            ? rows.map((r, idx) => (
                <tr key={idx} onClick={() => onPopupTrend?.([r.s], r.s.label)} style={{ borderBottom: `1px solid ${theme.chart_grid}`, cursor: onPopupTrend ? 'pointer' : 'default' }}>
                  <td style={{ padding: '6px 8px', fontWeight: 600, color: theme.text }}>
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                      <span style={{ width: 8, height: 8, borderRadius: '50%', background: r.color }} />
                      {r.s.label}
                    </span>
                  </td>
                  {activeMetrics.map((m) => {
                    const v = r.vals[m];
                    const color = highlight === 'thresholds' && m !== 'count' && m !== 'coverage' ? thresholdColor(v, thresholds, theme.text) : theme.text;
                    return (
                      <td key={m} style={{ textAlign: 'right', padding: '6px 8px', fontFamily: MONO, color }}>
                        {renderVal(m, v, r.unit)}
                      </td>
                    );
                  })}
                </tr>
              ))
            : activeMetrics.map((m) => (
                <tr key={m} style={{ borderBottom: `1px solid ${theme.chart_grid}` }}>
                  <td style={{ padding: '6px 8px', fontWeight: 600, color: theme.text }}>{METRIC_LABEL[m] || m}</td>
                  {rows.map((r, idx) => (
                    <td key={idx} style={{ textAlign: 'right', padding: '6px 8px', fontFamily: MONO, color: theme.text }}>
                      {renderVal(m, r.vals[m], r.unit)}
                    </td>
                  ))}
                </tr>
              ))}
        </tbody>
      </table>
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 8. Sparkline matrix

function MiniSparkline({ pts, color, height, trendStyle, fixedMin, fixedMax }: { pts: Array<{ t: number; v: number | null }>; color: string; height: number; trendStyle: 'line' | 'area' | 'step'; fixedMin: number | null; fixedMax: number | null }) {
  const valid = pts.filter((p): p is { t: number; v: number } => p.v !== null);
  if (valid.length < 2) return <span style={{ fontSize: 11, color: '#94A3B8' }}>—</span>;
  const W = 120;
  const H = height;
  let lo = fixedMin ?? Infinity;
  let hi = fixedMax ?? -Infinity;
  if (fixedMin === null || fixedMax === null) {
    for (const p of valid) {
      if (fixedMin === null && p.v < lo) lo = p.v;
      if (fixedMax === null && p.v > hi) hi = p.v;
    }
  }
  const spanY = Math.max(1e-9, hi - lo);
  const t0 = valid[0].t;
  const tSpan = Math.max(1, valid[valid.length - 1].t - t0);
  const coords = valid.map((p) => {
    const x = ((p.t - t0) / tSpan) * (W - 4) + 2;
    const y = H - 3 - ((p.v - lo) / spanY) * (H - 6);
    return [x, Math.max(2, Math.min(H - 2, y))] as [number, number];
  });
  let d = '';
  coords.forEach(([x, y], i) => {
    if (i === 0) d += `M${x.toFixed(1)},${y.toFixed(1)}`;
    else if (trendStyle === 'step') d += ` H${x.toFixed(1)} V${y.toFixed(1)}`;
    else d += ` L${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const areaD = `${d} L${coords[coords.length - 1][0].toFixed(1)},${H - 2} L${coords[0][0].toFixed(1)},${H - 2} Z`;
  return (
    <svg width="100%" height={H} viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" aria-hidden="true">
      {trendStyle === 'area' && <path d={areaD} fill={hexAlpha(color, 0.16)} />}
      <path d={d} fill="none" stroke={color} strokeWidth={1.6} strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  );
}

export function SparklineMatrixWidget({ options: o, data, theme, size, mode, onPopupTrend }: WidgetRendererProps) {
  const sparkH = optInt(o, 'sparkline_height', 36, 24, 100);
  const cols = optStringList(o, 'columns', ['latest', 'trend']);
  const scaleMode = optEnum(o, 'scale_mode', ['independent', 'shared_by_unit', 'fixed'] as const, 'independent');
  const fixedMin = optNumOrNull(o, 'fixed_min');
  const fixedMax = optNumOrNull(o, 'fixed_max');
  const trendStyle = optEnum(o, 'trend_style', ['line', 'area', 'step'] as const, 'line');
  const pageSize = optInt(o, 'page_size', 20, 5, 50);
  const decimals = decimalsOf(o);

  if (!data.series.length) return <BodyMessage theme={theme} text="No sources" hint={mode === 'edit' ? 'Bind numeric series for sparklines' : null} />;

  return (
    <div style={{ width: size.width, height: size.height, overflow: 'auto' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, ...TABULAR }}>
        <thead>
          <tr style={{ borderBottom: `1px solid ${theme.border}`, background: theme.surface_alt }}>
            <th style={{ textAlign: 'left', padding: '5px 8px', color: theme.text_muted, fontWeight: 600 }}>Source</th>
            {cols.map((c) => (
              <th key={c} style={{ textAlign: c === 'trend' ? 'center' : 'right', padding: '5px 8px', color: theme.text_muted, fontWeight: 600, textTransform: 'capitalize' }}>
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {data.series.slice(0, pageSize).map((s, idx) => {
            const pts = numericPoints(s.history?.points);
            const st = stats(pts);
            const col = seriesColor(s, idx, theme);
            const first = pts.find((p) => p.v !== null)?.v ?? null;
            const delta = st.last !== null && first !== null ? st.last - first : null;
            return (
              <tr key={s.binding.id || idx} onClick={() => onPopupTrend?.([s], s.label)} style={{ borderBottom: `1px solid ${theme.chart_grid}`, cursor: onPopupTrend ? 'pointer' : 'default' }}>
                <td style={{ padding: '4px 8px', fontWeight: 600, color: theme.text, maxWidth: 160, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{s.label}</td>
                {cols.map((c) => {
                  if (c === 'trend') {
                    return (
                      <td key={c} style={{ padding: '4px 8px', minWidth: 110 }}>
                        <MiniSparkline
                          pts={pts}
                          color={col}
                          height={sparkH}
                          trendStyle={trendStyle}
                          fixedMin={scaleMode === 'fixed' ? fixedMin : null}
                          fixedMax={scaleMode === 'fixed' ? fixedMax : null}
                        />
                      </td>
                    );
                  }
                  const val =
                    c === 'latest'
                      ? formatValue(st.last ?? s.latest?.value ?? null, { decimals, unit: s.unit, showUnit: true })
                      : c === 'min'
                        ? formatValue(st.min, { decimals })
                        : c === 'max'
                          ? formatValue(st.max, { decimals })
                          : c === 'avg'
                            ? formatValue(st.avg, { decimals })
                            : c === 'delta'
                              ? delta === null
                                ? '—'
                                : `${delta >= 0 ? '+' : ''}${formatValue(delta, { decimals })}`
                              : c === 'unit'
                                ? s.unit || '—'
                                : c === 'quality'
                                  ? s.latest?.quality || '—'
                                  : '—';
                  return (
                    <td key={c} style={{ textAlign: 'right', padding: '4px 8px', fontFamily: MONO, color: theme.text }}>
                      {val}
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 9. Status history matrix

export function StatusHistoryWidget({ options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const bucketMs = optInt(o, 'bucket_ms', 60000, 1000, 86400000);
  const mappings = useMemo(() => optMappings(o), [o.mappings]);
  const showLabels = optBool(o, 'show_labels', false);
  const rowH = optInt(o, 'row_height', 24, 16, 64);
  const cellGap = optInt(o, 'cell_gap', 1, 0, 4);
  const missingColor = optColor(o, 'missing_color') ?? theme.surface_alt;
  const sort = optEnum(o, 'sort', ['source_order', 'label'] as const, 'source_order');

  const span = Math.max(1000, timeRange.end - timeRange.start);
  const numCols = Math.max(4, Math.min(48, Math.round(span / bucketMs)));
  const effBucket = span / numCols;

  const seriesList = useMemo(() => {
    const arr = data.series.slice();
    if (sort === 'label') arr.sort((a, b) => a.label.localeCompare(b.label));
    return arr;
  }, [data.series, sort]);

  if (!seriesList.length) return <BodyMessage theme={theme} text="No sources" hint={mode === 'edit' ? 'Bind status or discrete sources' : null} />;

  return (
    <div style={{ width: size.width, height: size.height, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 6 }}>
      {seriesList.map((s, rIdx) => {
        const pts = s.history?.points || [];
        const cells = Array.from({ length: numCols }, (_, ci) => {
          const bStart = timeRange.start + ci * effBucket;
          const bEnd = bStart + effBucket;
          let matched: { v: unknown; q: string | null } | null = null;
          for (let i = pts.length - 1; i >= 0; i--) {
            if (pts[i].t >= bStart && pts[i].t <= bEnd) {
              matched = { v: pts[i].v, q: pts[i].q };
              break;
            }
          }
          if (!matched) return { color: missingColor, label: 'No data' };
          const map = mapValue(matched.v, mappings as Mapping[]);
          const col =
            map?.color ||
            (typeof matched.v === 'boolean'
              ? matched.v
                ? theme.good
                : theme.stale
              : isNumber(matched.v)
                ? matched.v > 0
                  ? theme.good
                  : theme.stale
                : seriesColor(s, rIdx, theme));
          return { color: col, label: map?.label || String(matched.v ?? '—') };
        });

        return (
          <div key={s.binding.id || rIdx} style={{ display: 'flex', alignItems: 'center', gap: 8, height: rowH }}>
            <div style={{ width: 110, flexShrink: 0, fontSize: 11.5, fontWeight: 600, color: theme.text, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {s.label}
            </div>
            <div style={{ flex: 1, height: '100%', display: 'grid', gridTemplateColumns: `repeat(${numCols}, minmax(0, 1fr))`, gap: cellGap }}>
              {cells.map((c, ci) => (
                <div
                  key={ci}
                  title={`${s.label}: ${c.label}`}
                  style={{
                    background: c.color,
                    borderRadius: 2,
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    fontSize: 9,
                    color: c.color === missingColor ? theme.text_muted : '#FFFFFF',
                    overflow: 'hidden',
                  }}
                >
                  {showLabels ? c.label : null}
                </div>
              ))}
            </div>
          </div>
        );
      })}
      <div style={{ display: 'flex', justifyContent: 'space-between', paddingLeft: 118, fontSize: 10, color: theme.text_muted }}>
        <span>{timeTick(timeRange.start, span)}</span>
        <span>{timeTick((timeRange.start + timeRange.end) / 2, span)}</span>
        <span>{timeTick(timeRange.end, span)}</span>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 10. Matrix heatmap

export function HeatmapMatrixWidget({ options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const bucketMs = optInt(o, 'bucket_ms', 60000, 1000, 86400000);
  const agg = optEnum(o, 'aggregation', ['avg', 'min', 'max', 'sum', 'count', 'last'] as const, 'avg');
  const palette = optEnum(o, 'palette', ['theme', 'viridis', 'blue_red'] as const, 'theme');
  const showValues = optBool(o, 'show_values', false);
  const decimals = decimalsOf(o);
  const fs = fontScale(size, theme);

  const built = useMemo(() => {
    const span = Math.max(1000, timeRange.end - timeRange.start);
    const cols = Math.max(4, Math.min(32, Math.round(span / bucketMs)));
    const effBucket = span / cols;
    const xLabels = Array.from({ length: cols }, (_, ci) => timeTick(timeRange.start + ci * effBucket, span));
    const yLabels = data.series.filter(isNumericSeries).map((s) => s.label);
    const cells: Array<[number, number, number | null]> = [];
    let minV = Infinity;
    let maxV = -Infinity;

    data.series.filter(isNumericSeries).forEach((s, yi) => {
      const pts = numericPoints(s.history?.points);
      for (let xi = 0; xi < cols; xi++) {
        const t0 = timeRange.start + xi * effBucket;
        const t1 = t0 + effBucket;
        const vals = pts.filter((p) => p.t >= t0 && p.t <= t1 && p.v !== null).map((p) => p.v!);
        if (!vals.length) continue;
        let v: number;
        if (agg === 'min') v = Math.min(...vals);
        else if (agg === 'max') v = Math.max(...vals);
        else if (agg === 'sum') v = vals.reduce((a, b) => a + b, 0);
        else if (agg === 'count') v = vals.length;
        else if (agg === 'last') v = vals[vals.length - 1];
        else v = vals.reduce((a, b) => a + b, 0) / vals.length;
        if (v < minV) minV = v;
        if (v > maxV) maxV = v;
        cells.push([xi, yi, Number(v.toFixed(decimals ?? 2))]);
      }
    });
    return { xLabels, yLabels, cells, minV: Number.isFinite(minV) ? minV : 0, maxV: Number.isFinite(maxV) ? maxV : 1 };
  }, [data.series, timeRange, bucketMs, agg, decimals]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind numeric series' : null} />;

  const colors =
    palette === 'viridis'
      ? ['#440154', '#31688E', '#35B779', '#FDE725']
      : palette === 'blue_red'
        ? ['#2563EB', '#E2E8F0', '#DC2626']
        : ['#DBEAFE', theme.accent, '#1E3A8A'];

  const option: ChartOption = {
    grid: { left: 8, right: 12, top: 10, bottom: 26, containLabel: true },
    tooltip: { position: 'top', ...tooltipBase(theme, fs) },
    xAxis: { type: 'category', data: built.xLabels, ...categoryAxisStyle(theme, fs) },
    yAxis: { type: 'category', data: built.yLabels, ...categoryAxisStyle(theme, fs) },
    visualMap: { min: built.minV, max: Math.max(built.minV + 1e-6, built.maxV), show: false, inRange: { color: colors } },
    series: [
      {
        type: 'heatmap',
        data: built.cells,
        label: { show: showValues && built.cells.length <= 200, fontSize: 10 },
      },
    ],
  };

  return <EChart option={option} width={size.width} height={size.height} theme={theme} ariaLabel="Matrix heatmap" />;
}

// ------------------------------------------------------------------------------------------ 11. Pareto chart

export function ParetoWidget({ options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const valueMode = optEnum(o, 'value_mode', ['latest', 'count', 'sum', 'avg'] as const, 'latest');
  const refPct = optNumOrNull(o, 'reference_percent') ?? 80;
  const maxCats = optInt(o, 'max_categories', 15, 2, 50);
  const showCum = optBool(o, 'show_cumulative', true);
  const showLabels = optBool(o, 'show_labels', true);
  const decimals = decimalsOf(o);
  const fs = fontScale(size, theme);

  const items = useMemo(() => {
    const raw = data.series
      .filter(isNumericSeries)
      .map((s, i) => {
        const mv = modeValue(s, valueMode, timeRange);
        return { label: s.label, value: isNumber(mv.value) ? Math.max(0, mv.value) : 0, color: seriesColor(s, i, theme) };
      })
      .slice(0, maxCats);
    return computePareto(raw);
  }, [data.series, valueMode, timeRange, maxCats, theme]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind positive numeric series' : null} />;
  if (!items.length) return <BodyMessage theme={theme} text="No positive numeric values" />;

  const option: ChartOption = {
    grid: { left: 8, right: 12, top: 20, bottom: 20, containLabel: true },
    tooltip: { trigger: 'axis', ...tooltipBase(theme, fs) },
    xAxis: { type: 'category', data: items.map((i) => i.label), ...categoryAxisStyle(theme, fs) },
    yAxis: [
      { type: 'value', ...valueAxisStyle(theme, fs) },
      { type: 'value', min: 0, max: 100, axisLabel: { color: theme.text_muted, formatter: '{value}%' }, splitLine: { show: false } },
    ],
    series: [
      {
        name: 'Value',
        type: 'bar',
        data: items.map((i) => ({ value: i.value, itemStyle: { color: i.color, borderRadius: [4, 4, 0, 0] } })),
        label: { show: showLabels, position: 'top', formatter: (p: any) => formatValue(p.value, { decimals }) },
      },
      ...(showCum
        ? [
            {
              name: 'Cumulative %',
              type: 'line',
              yAxisIndex: 1,
              smooth: 0.2,
              data: items.map((i) => Number(i.cumPct.toFixed(1))),
              lineStyle: { color: theme.warning, width: 2 },
              itemStyle: { color: theme.warning },
              markLine: { silent: true, symbol: 'none', data: [{ yAxis: refPct, lineStyle: { type: 'dashed', color: theme.bad } }] },
            },
          ]
        : []),
    ],
  };

  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)} theme={theme} ariaLabel="Pareto chart" />
      <Footnote theme={theme} items={[`${items.length} ranked sources`, `${refPct}% cutoff`]} height={FOOTNOTE_H} />
    </div>
  );
}
