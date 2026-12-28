/** R1 charts load on demand. Keep tables and SVG sparklines free of ECharts imports. */
import React, { useMemo } from 'react';
import type { WidgetRendererProps } from '../../types';
import { formatValue } from '../../format';
import { isNumericSeries, numericPoints, stats, timeTick } from '../data';
import { contributions } from '../contributions';
import { computePareto } from '../transforms';
import { EChart, categoryAxisStyle, tooltipBase, valueAxisStyle, type ChartOption } from '../EChart';
import {
  BodyMessage, decimalsOf, fontScale, FOOTNOTE_H, Footnote, optBool, optEnum, optInt, optNumOrNull, seriesColor,
} from '../shared';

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
        const part = pts.filter((p) => p.t >= t0 && p.t < t1 && p.v !== null);
        if (!part.length) continue;
        const v = stats(part)[agg];
        if (v == null) continue;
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

  const group = optEnum(o, 'others', ['group', 'show_omitted'] as const, 'group') === 'group';
  const showPercent = optBool(o, 'show_percent', true);
  const weights = useMemo(() => contributions(data.series, valueMode, timeRange), [data.series, valueMode, timeRange]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind positive numeric series' : null} />;
  if (weights.error) return <BodyMessage theme={theme} text={weights.error} hint={weights.notes.join(' · ')} />;

  const { entries, total, unit, notes } = weights;
  const items = computePareto(entries.map(({ source, index, label, value }) => ({
    label, value, color: seriesColor(source, index, theme),
  })), maxCats, group ? theme.text_muted : undefined);
  const tail = entries.length > maxCats ? entries.length - maxCats + Number(group) : 0;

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
        name: unit || 'Value',
        tooltip: { valueFormatter: (value: number) => {
          const share = showPercent ? ` (${formatValue(value / total * 100, { decimals: 1 })}%)` : '';
          return formatValue(value, { decimals }) + share;
        } },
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
              tooltip: { valueFormatter: (v: number) => formatValue(v, { decimals: 1 }) + '%' },
              data: items.map((i) => i.cumPct),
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
      <Footnote theme={theme} items={[
        ...notes, tail ? `${tail} ${group ? 'grouped' : 'omitted'} · included in total` : '',
        `${entries.length} ranked sources · ${valueMode}`, `Total ${formatValue(total, { unit })}`,
        showCum ? `${refPct}% cutoff` : '',
      ]} height={FOOTNOTE_H} />
    </div>
  );
}
