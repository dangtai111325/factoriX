/**
 * R2 Analytical, Distribution & Bridge widgets:
 * - pivot_table
 * - heatmap_distribution
 * - calendar_heatmap
 * - boxplot
 * - waterfall
 * - ohlc
 */
import React, { useMemo } from 'react';
import type { WidgetRendererProps } from '../../types';
import { formatValue, isNumber, thresholdColor, type ValueMode } from '../../format';
import { isNumericSeries, modeValue, numericPoints, timeTick, VALUE_MODES } from '../data';
import { displayTimeZone } from '../../../../lib/displayFormat';
import { calendarPeriods, pivotPeriods } from '../periods';
import { computeBoxplot, computeOHLC } from '../transforms';
import { EChart, esc, categoryAxisStyle, tooltipBase, valueAxisStyle, type ChartOption } from '../EChart';
import {
  BodyMessage,
  decimalsOf,
  fontScale,
  FOOTNOTE_H,
  Footnote,
  hexAlpha,
  MONO,
  optBool,
  optColor,
  optEnum,
  optInt,
  optNum,
  optNumOrNull,
  optThresholds,
  seriesColor,
  TABULAR,
} from '../shared';

// ------------------------------------------------------------------------------------------ 12. Pivot table

export function PivotTableWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const reducer = optEnum(o, 'reducer', ['count', 'sum', 'min', 'max', 'avg', 'first', 'last'] as const, 'avg');
  const bucket = optEnum(o, 'bucket', ['none', 'hour', 'day', 'week', 'month'] as const, 'hour');
  const emptyCell = optEnum(o, 'empty_cell', ['blank', 'zero'] as const, 'blank');
  const showRowTotals = optBool(o, 'show_row_totals', true);
  const showColTotals = optBool(o, 'show_column_totals', true);
  const maxCats = optInt(o, 'max_categories', 20, 2, 50);
  const sort = optEnum(o, 'sort', ['label_asc', 'label_desc', 'value_asc', 'value_desc'] as const, 'label_asc');
  const cellStyle = optEnum(o, 'cell_style', ['plain', 'heat', 'threshold'] as const, 'plain');
  const thresholds = useMemo(() => optThresholds(o), [o.thresholds]);
  const decimals = decimalsOf(o);

  const pivot = useMemo(() => pivotPeriods(data.series, bucket, reducer, maxCats, sort),
    [data.series, bucket, reducer, maxCats, sort]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No sources" hint={mode === 'edit' ? 'Bind sources for pivot cross-tab' : null} />;

  return (
    <div style={{ width: size.width, height: size.height, overflow: 'auto' }}>
      <Footnote theme={theme} height={FOOTNOTE_H} items={[
        ...pivot.notes, displayTimeZone(), emptyCell === 'zero' ? '0* means missing · excluded from totals' : '',
      ]} />
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, ...TABULAR }}>
        <thead>
          <tr style={{ borderBottom: `1px solid ${theme.border}`, background: theme.surface_alt }}>
            <th style={{ textAlign: 'left', padding: '5px 8px', color: theme.text_muted, fontWeight: 600 }}>Source</th>
            {pivot.cols.map((c) => (
              <th key={c} style={{ textAlign: 'right', padding: '5px 8px', color: theme.text_muted, fontWeight: 600, whiteSpace: 'nowrap' }}>{c}</th>
            ))}
            {showRowTotals && <th style={{ textAlign: 'right', padding: '5px 8px', color: theme.text, fontWeight: 700 }}>{reducer.toUpperCase()} · range</th>}
          </tr>
        </thead>
        <tbody>
          {pivot.rows.map((r, idx) => (
            <tr key={idx} style={{ borderBottom: `1px solid ${theme.chart_grid}` }}>
              <td style={{ padding: '5px 8px', fontWeight: 600, color: theme.text, whiteSpace: 'nowrap' }}>{r.label}{r.unit ? ' · ' + r.unit : ''}</td>
              {pivot.cols.map((c) => {
                const v = r.cells.get(c) ?? null;
                let bg: string | undefined;
                let fg = theme.text;
                if (isNumber(v) && cellStyle === 'heat' && pivot.maxV > pivot.minV) {
                  const ratio = (v - pivot.minV) / (pivot.maxV - pivot.minV);
                  bg = hexAlpha(theme.accent, 0.06 + 0.34 * ratio);
                } else if (isNumber(v) && cellStyle === 'threshold') {
                  fg = thresholdColor(v, thresholds, theme.text);
                }
                return (
                  <td key={c} style={{ textAlign: 'right', padding: '5px 8px', fontFamily: MONO, background: bg, color: fg }}>
                    {v === null ? (emptyCell === 'zero' ? '0*' : '—') : formatValue(v, { decimals })}
                  </td>
                );
              })}
              {showRowTotals && (
                <td style={{ textAlign: 'right', padding: '5px 8px', fontFamily: MONO, fontWeight: 700, color: theme.text }}>
                  {r.rowTotal === null ? '—' : formatValue(r.rowTotal, { decimals })}
                </td>
              )}
            </tr>
          ))}
          {showColTotals && !pivot.mixed && pivot.rows.length > 1 && (
            <tr style={{ borderTop: `2px solid ${theme.border}`, background: theme.surface_alt, fontWeight: 700 }}>
              <td style={{ padding: '5px 8px', color: theme.text }}>Column {reducer.toUpperCase()}</td>
              {pivot.cols.map((c, i) => {
                const agg = pivot.totals[i];
                return (
                  <td key={c} style={{ textAlign: 'right', padding: '5px 8px', fontFamily: MONO, color: theme.text }}>
                    {formatValue(agg, { decimals })}
                  </td>
                );
              })}
              {showRowTotals && <td />}
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 13. Time distribution (2D histogram over time)

export function HeatmapDistributionWidget({ options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const bucketMs = optInt(o, 'time_bucket_ms', 60000, 1000, 86400000);
  const binCount = optInt(o, 'bin_count', 20, 2, 100);
  const norm = optEnum(o, 'normalization', ['count', 'column_fraction', 'density'] as const, 'count');
  const showLegend = optBool(o, 'show_legend', true);
  const fs = fontScale(size, theme);

  const s = data.series[0];
  const built = useMemo(() => {
    if (!s || !isNumericSeries(s)) return null;
    const pts = numericPoints(s.history?.points).filter((p): p is { t: number; v: number; q: string | null } => p.v !== null);
    if (pts.length < 4) return { xLabels: [], yLabels: [], cells: [], maxC: 1 };
    let lo = Infinity;
    let hi = -Infinity;
    for (const p of pts) {
      if (p.v < lo) lo = p.v;
      if (p.v > hi) hi = p.v;
    }
    const spanV = Math.max(1e-9, hi - lo);
    const binsY = Math.min(binCount, 40);
    const spanT = Math.max(1000, timeRange.end - timeRange.start);
    const colsX = Math.max(4, Math.min(36, Math.round(spanT / bucketMs)));
    const effBucket = spanT / colsX;

    const counts: number[][] = Array.from({ length: colsX }, () => new Array<number>(binsY).fill(0));
    const colSums = new Array<number>(colsX).fill(0);
    for (const p of pts) {
      const xi = Math.min(colsX - 1, Math.max(0, Math.floor((p.t - timeRange.start) / effBucket)));
      const yi = Math.min(binsY - 1, Math.max(0, Math.floor(((p.v - lo) / spanV) * binsY)));
      counts[xi][yi]++;
      colSums[xi]++;
    }

    const cells: Array<[number, number, number]> = [];
    let maxC = 0;
    for (let xi = 0; xi < colsX; xi++) {
      for (let yi = 0; yi < binsY; yi++) {
        const raw = counts[xi][yi];
        if (!raw) continue;
        const val = norm === 'column_fraction' || norm === 'density' ? Number((raw / Math.max(1, colSums[xi])).toFixed(3)) : raw;
        if (val > maxC) maxC = val;
        cells.push([xi, yi, val]);
      }
    }
    const xLabels = Array.from({ length: colsX }, (_, xi) => timeTick(timeRange.start + xi * effBucket, spanT));
    const yLabels = Array.from({ length: binsY }, (_, yi) => formatValue(lo + ((yi + 0.5) / binsY) * spanV));
    return { xLabels, yLabels, cells, maxC: Math.max(1e-6, maxC) };
  }, [s, bucketMs, binCount, norm, timeRange]);

  if (!s) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind one numeric series' : null} />;
  if (!isNumericSeries(s)) return <BodyMessage theme={theme} tone="warning" text="Source must be numeric" />;
  if (!built?.cells.length) return <BodyMessage theme={theme} text="Insufficient numeric history" />;

  const option: ChartOption = {
    grid: { left: 8, right: 12, top: 12, bottom: showLegend ? 46 : 22, containLabel: true },
    tooltip: { position: 'top', ...tooltipBase(theme, fs) },
    xAxis: { type: 'category', data: built.xLabels, ...categoryAxisStyle(theme, fs) },
    yAxis: { type: 'category', data: built.yLabels, ...categoryAxisStyle(theme, fs) },
    visualMap: {
      min: 0,
      max: built.maxC,
      show: showLegend,
      orient: 'horizontal',
      left: 'center',
      bottom: 2,
      itemWidth: 10,
      itemHeight: 90,
      textStyle: { color: theme.text_muted, fontSize: 10 },
      inRange: { color: [hexAlpha(theme.accent, 0.1), theme.accent, '#1D4ED8'] },
    },
    series: [{ type: 'heatmap', data: built.cells }],
  };

  return <EChart option={option} width={size.width} height={size.height} theme={theme} ariaLabel="Time distribution heatmap" />;
}

// ------------------------------------------------------------------------------------------ 14. Calendar heatmap

export function CalendarHeatmapWidget({ options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const reducer = optEnum(o, 'aggregation', ['avg', 'min', 'max', 'sum', 'count', 'last'] as const, 'avg');
  const days = optInt(o, 'range_days', 90, 1, 366);
  const grain = optEnum(o, 'grain', ['day', 'hour'] as const, 'day');
  const layout = optEnum(o, 'layout', ['weeks', 'months'] as const, 'weeks');
  const monday = o.week_start !== 'sunday';
  const showWeekdays = optBool(o, 'show_weekdays', true);
  const showMonths = optBool(o, 'show_months', true);
  const fs = fontScale(size, theme);
  const s = data.series[0];
  const built = useMemo(() => s && calendarPeriods(s, { grain, layout, monday, days, range: timeRange, reducer }),
    [s, grain, layout, monday, days, timeRange.start, timeRange.end, reducer]);

  if (!s) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind a numeric series' : null} />;
  if (!isNumericSeries(s)) return <BodyMessage theme={theme} tone="warning" text="Source must be numeric" />;
  if (!built?.items.length) return <BodyMessage theme={theme} text="No calendar history in selected window"
    hint={built?.notes.join(' · ') || 'Check the range, data quality and source history'} />;

  const values = built.items.map(i => i.value[2]);
  const min = optNumOrNull(o, 'color_min') ?? Math.min(...values);
  const max = optNumOrNull(o, 'color_max') ?? Math.max(...values);
  if (min > max) return <BodyMessage theme={theme} text="Check color limits" hint="Color min must be below color max" />;
  const diverging = o.palette === 'diverging';
  const unit = reducer === 'count' ? 'samples' : s.unit;
  const option: ChartOption = {
    grid: { top: 10, bottom: 10, left: 8, right: 10, containLabel: true },
    tooltip: {
      ...tooltipBase(theme, fs),
      formatter: ({ data }: { data: (typeof built.items)[number] }) =>
        `<b>${esc(data.key)}</b><br/>${esc(s.label)} · ${esc(formatValue(data.value[2], { unit }))}<br/>${esc(reducer)} · n=${data.n}`,
    },
    visualMap: {
      min, max: min === max ? max + Math.max(1e-6, Math.abs(max) * 1e-6) : max,
      dimension: 2, show: false,
      inRange: { color: diverging ? ['#2563EB', '#E2E8F0', '#DC2626'] : ['#DBEAFE', theme.accent, '#1E3A8A'] },
      outOfRange: { color: theme.text_muted },
    },
    xAxis: {
      type: 'category', data: built.x, ...categoryAxisStyle(theme, fs),
      axisLabel: { color: theme.text_muted, fontSize: 10, hideOverlap: true, show: showMonths || grain === 'hour',
        formatter: (v: string) => grain === 'hour' && !showMonths ? v.slice(8) : v },
    },
    yAxis: {
      type: 'category', inverse: true, data: built.y, ...categoryAxisStyle(theme, fs),
      axisLabel: { color: theme.text_muted, fontSize: 10, hideOverlap: true,
        show: grain === 'hour' || layout === 'months' || showWeekdays },
    },
    series: [{ type: 'heatmap', data: built.items, itemStyle: { borderWidth: 1, borderColor: theme.border } }],
  };
  return <>
    <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)} theme={theme} ariaLabel="Calendar heatmap" />
    <Footnote theme={theme} height={FOOTNOTE_H} items={[
      displayTimeZone(), `${reducer} per ${grain}`, ...built.notes,
      `Scale ${formatValue(min)} to ${formatValue(max, { unit })}`, 'Empty cells have no measurement',
    ]} />
  </>;
}

// ------------------------------------------------------------------------------------------ 15. Box plot

export function BoxplotWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const orientation = optEnum(o, 'orientation', ['vertical', 'horizontal'] as const, 'vertical');
  const showOutliers = optBool(o, 'show_outliers', true);
  const showMean = optBool(o, 'show_mean', false);
  const minSamples = optInt(o, 'min_samples', 4, 1, 100);
  const fs = fontScale(size, theme);

  const built = useMemo(() => {
    const names: string[] = [];
    const boxes: Array<[number, number, number, number, number]> = [];
    const outliers: Array<[number, number]> = [];
    const means: Array<[number, number]> = [];
    data.series.filter(isNumericSeries).forEach((s) => {
      const vals = numericPoints(s.history?.points).map((p) => p.v).filter((v): v is number => v !== null);
      if (vals.length < minSamples) return;
      const bp = computeBoxplot(vals);
      if (!bp) return;
      const idx = names.length;
      names.push(s.label);
      boxes.push([bp.whiskerLo, bp.q1, bp.median, bp.q3, bp.whiskerHi]);
      means.push([idx, bp.mean]);
      if (showOutliers) bp.outliers.forEach((ov) => outliers.push([idx, ov]));
    });
    return { names, boxes, outliers, means };
  }, [data.series, minSamples, showOutliers]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind numeric series for distribution quantiles' : null} />;
  if (!built.names.length) return <BodyMessage theme={theme} text={`Need at least ${minSamples} points per series`} />;

  const vert = orientation === 'vertical';
  const catAxis = { type: 'category', data: built.names, ...categoryAxisStyle(theme, fs) };
  const valAxis = { type: 'value', scale: true, ...valueAxisStyle(theme, fs) };

  const option: ChartOption = {
    grid: { left: 10, right: 14, top: 18, bottom: 20, containLabel: true },
    tooltip: { trigger: 'item', ...tooltipBase(theme, fs) },
    xAxis: vert ? catAxis : valAxis,
    yAxis: vert ? valAxis : catAxis,
    series: [
      {
        name: 'Boxplot',
        type: 'boxplot',
        data: built.boxes.map((b, idx) => ({ value: b, itemStyle: { color: hexAlpha(seriesColor(data.series[idx], idx, theme), 0.25), borderColor: seriesColor(data.series[idx], idx, theme), borderWidth: 1.8 } })),
      },
      ...(showOutliers && built.outliers.length
        ? [{ name: 'Outlier', type: 'scatter', symbolSize: 5, itemStyle: { color: theme.warning }, data: vert ? built.outliers : built.outliers.map(([i, v]) => [v, i]) }]
        : []),
      ...(showMean && built.means.length
        ? [{ name: 'Mean', type: 'scatter', symbol: 'diamond', symbolSize: 7, itemStyle: { color: theme.accent }, data: vert ? built.means : built.means.map(([i, v]) => [v, i]) }]
        : []),
    ],
  };

  return <EChart option={option} width={size.width} height={size.height} theme={theme} ariaLabel="Box plot" />;
}

// ------------------------------------------------------------------------------------------ 16. Waterfall bridge

export function WaterfallWidget({ options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const startVal = optNum(o, 'start', 0);
  const order = optEnum(o, 'order', ['configured', 'value_desc'] as const, 'configured');
  const showTotal = optBool(o, 'show_total', true);
  const posColor = optColor(o, 'positive_color') ?? theme.good;
  const negColor = optColor(o, 'negative_color') ?? theme.bad;
  const totColor = optColor(o, 'subtotal_color') ?? theme.accent;
  const showLabels = optBool(o, 'show_labels', true);
  const valueMode = optEnum<ValueMode>(o, 'value_mode', VALUE_MODES, 'latest');
  const decimals = decimalsOf(o);
  const fs = fontScale(size, theme);

  const built = useMemo(() => {
    const raw = data.series
      .filter(isNumericSeries)
      .map((s) => {
        const mv = modeValue(s, valueMode, timeRange);
        return { label: s.label, delta: isNumber(mv.value) ? mv.value : 0 };
      });
    if (order === 'value_desc') raw.sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta));

    const names = ['Start', ...raw.map((r) => r.label)];
    const baseData: number[] = [0];
    const barData: Array<{ value: number; itemStyle: { color: string } }> = [{ value: startVal, itemStyle: { color: totColor } }];

    let running = startVal;
    for (const r of raw) {
      const prev = running;
      running += r.delta;
      baseData.push(Math.min(prev, running));
      barData.push({ value: Math.abs(r.delta), itemStyle: { color: r.delta >= 0 ? posColor : negColor } });
    }
    if (showTotal) {
      names.push('Total');
      baseData.push(0);
      barData.push({ value: running, itemStyle: { color: totColor } });
    }
    return { names, baseData, barData, running };
  }, [data.series, valueMode, timeRange, startVal, order, showTotal, posColor, negColor, totColor]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind numeric delta series' : null} />;

  const option: ChartOption = {
    grid: { left: 10, right: 12, top: 20, bottom: 20, containLabel: true },
    tooltip: { trigger: 'axis', ...tooltipBase(theme, fs) },
    xAxis: { type: 'category', data: built.names, ...categoryAxisStyle(theme, fs) },
    yAxis: { type: 'value', ...valueAxisStyle(theme, fs) },
    series: [
      { type: 'bar', stack: 'wf', silent: true, itemStyle: { borderColor: 'transparent', color: 'transparent' }, data: built.baseData },
      { type: 'bar', stack: 'wf', label: { show: showLabels, position: 'top', formatter: (p: any) => formatValue(p.value, { decimals }) }, data: built.barData },
    ],
  };

  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)} theme={theme} ariaLabel="Waterfall bridge chart" />
      <Footnote theme={theme} items={[`Start ${formatValue(startVal, { decimals })}`, `End ${formatValue(built.running, { decimals })}`]} height={FOOTNOTE_H} />
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 17. OHLC range candle

export function OhlcWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const bucketMs = optInt(o, 'bucket_ms', 60000, 1000, 86400000);
  const upColor = optColor(o, 'up_color') ?? theme.good;
  const downColor = optColor(o, 'down_color') ?? theme.bad;
  const fs = fontScale(size, theme);
  const s = data.series[0];

  const candles = useMemo(() => {
    if (!s || !isNumericSeries(s)) return [];
    return computeOHLC(numericPoints(s.history?.points), bucketMs);
  }, [s, bucketMs]);

  if (!s) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind one numeric history series' : null} />;
  if (!isNumericSeries(s)) return <BodyMessage theme={theme} tone="warning" text="Source must be numeric" />;
  if (!candles.length) return <BodyMessage theme={theme} text="No samples in window" />;

  const span = Math.max(1000, candles[candles.length - 1].ts - candles[0].ts);
  const option: ChartOption = {
    grid: { left: 10, right: 12, top: 18, bottom: 20, containLabel: true },
    tooltip: { trigger: 'axis', ...tooltipBase(theme, fs) },
    xAxis: { type: 'category', data: candles.map((c) => timeTick(c.ts, span)), ...categoryAxisStyle(theme, fs) },
    yAxis: { type: 'value', scale: true, ...valueAxisStyle(theme, fs) },
    series: [
      {
        type: 'candlestick',
        // ECharts order: [open, close, lowest, highest]
        data: candles.map((c) => [c.open, c.close, c.low, c.high]),
        itemStyle: { color: upColor, color0: downColor, borderColor: upColor, borderColor0: downColor },
      },
    ],
  };

  return <EChart option={option} width={size.width} height={size.height} theme={theme} ariaLabel="OHLC range chart" />;
}
