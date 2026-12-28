/**
 * R3 Specialized / Analytical / Capability-Gated widgets:
 * - sankey
 * - wind_rose
 * - geomap (local XY plane with user-positioned markers, zero network calls)
 * - gantt
 * - deviation_chart
 * - operating_envelope
 * - spc
 * - frequency_spectrum
 * - capability_distribution
 */
import React, { useMemo } from 'react';
import type { SeriesData, WidgetRendererProps } from '../../types';
import { displayNumber } from '../../../../lib/displayFormat';
import { polarDistribution, polarStart } from '../polarDistribution';
import { deviationTrace, deviationReadings } from '../deviation';
import { StateTimelineWidget } from '../StateTimelineWidget';
import { formatNumber, formatValue, isNumber } from '../../format';
import { isNumericSeries, modeValue, numericPoints, timeFull, timeTick } from '../data';
import { PositionedMarkers } from '../PositionedMarkers';
import { contributions, contributionGraph } from '../contributions';
import { envelope } from '../envelope';
import { binHistogram, computeSPC, normalPDF, spcHistoryIssue, spectrumForHistory } from '../transforms';
import { EChart, categoryAxisStyle, esc, timeAxis, tooltipBase, valueAxisStyle, type ChartOption } from '../EChart';
import {
  BodyMessage,
  decimalsOf,
  fontScale,
  FOOTNOTE_H,
  Footnote,
  hexAlpha,
  optBool,
  optEnum,
  optInt,
  optNum,
  optNumOrNull,
  optThresholds,
  seriesColor,
} from '../shared';

function byRole(series: SeriesData[], role: string, fallbackIndex: number): SeriesData | undefined {
  return (
    series.find((s) => (s.role ?? s.binding?.role) === role) ??
    (series.every((s) => !(s.role ?? s.binding?.role)) ? series[fallbackIndex] : undefined)
  );
}

// ------------------------------------------------------------------------------------------ 24. Sankey flow

export function SankeyWidget({ options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const weightMode = optEnum(o, 'weight_mode', ['latest', 'sum', 'avg'] as const, 'latest');
  const orientation = optEnum(o, 'orientation', ['horizontal', 'vertical'] as const, 'horizontal');
  const nodeWidth = optInt(o, 'node_width', 16, 8, 40);
  const nodeGap = optInt(o, 'node_gap', 12, 4, 40);
  const edgeOpacity = optNum(o, 'edge_opacity', 0.45, 0.1, 1.0);
  const labelMode = optEnum(o, 'node_label', ['name', 'total', 'both'] as const, 'both');
  const showTotal = optBool(o, 'show_balance', true);
  const fs = fontScale(size, theme);
  const weights = useMemo(() => contributions(data.series, weightMode, timeRange), [data.series, weightMode, timeRange]);

  if (data.series.length < 2) return <BodyMessage theme={theme} text="At least 2 numeric sources required" hint={mode === 'edit' ? 'Bind sources with the same unit' : null} />;
  if (weights.error) return <BodyMessage theme={theme} text={weights.error} hint={weights.notes.join(' · ')} />;

  const { entries, total, unit, notes } = weights;
  const { nodes, links } = contributionGraph(entries);
  const height = Math.max(40, size.height - FOOTNOTE_H);
  const crossSize = orientation === 'horizontal' ? height : size.width;
  const option: ChartOption = {
    tooltip: { trigger: 'item', ...tooltipBase(theme, fs) },
    series: [
      {
        type: 'sankey',
        orient: orientation,
        nodeWidth,
        nodeGap: Math.min(nodeGap, Math.max(0, Math.floor(crossSize * 0.6 / entries.length))),
        emphasis: { focus: 'adjacency' },
        label: {
          color: theme.text, fontSize: 11, overflow: 'truncate', width: Math.max(45, size.width * 0.28),
          formatter: ({ name, value }: { name: string; value: number }) => {
            const text = formatValue(value, { unit });
            return labelMode === 'name' ? name : labelMode === 'total' ? text : `${name} · ${text}`;
          },
        },
        labelLayout: { hideOverlap: true },
        lineStyle: { color: 'gradient', curveness: 0.45, opacity: edgeOpacity },
        data: nodes.map(({ sourceIndex: i, ...n }) => ({
          ...n, itemStyle: { color: i < 0 ? theme.accent : seriesColor(data.series[i], i, theme) },
        })),
        links,
      },
    ],
  };

  return <>
    <EChart option={option} width={size.width} height={height} theme={theme} ariaLabel="Positive contributions grouped by resource" />
    <Footnote theme={theme} height={FOOTNOTE_H} items={[
      'By resource · no pipe paths', ...notes, showTotal ? `Included ${formatValue(total, { unit })}` : '',
      `${entries.length} of ${data.series.length} signals · ${weightMode}`,
    ]} />
  </>;
}

// ------------------------------------------------------------------------------------------ 25. Polar distribution (wind rose)

export function WindRoseWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const angleUnit = optEnum(o, 'angle_unit', ['degree', 'radian'] as const, 'degree');
  const sectors = optInt(o, 'sectors', 16, 4, 36);
  const norm = optEnum(o, 'normalization', ['count', 'percent'] as const, 'count');
  const tol = optInt(o, 'pair_tolerance_ms', 1000, 0, 600000);
  const fs = fontScale(size, theme);

  const angS = byRole(data.series, 'angle', 0);
  const magS = byRole(data.series, 'magnitude', 1);

  const north = optEnum(o, 'angle_origin', ['north', 'east'] as const, 'north') === 'north';
  const clockwise = optEnum(o, 'angle_direction', ['clockwise', 'counterclockwise'] as const, 'clockwise') === 'clockwise';
  const built = useMemo(() => polarDistribution(angS?.history ?? null, magS?.history ?? null, {
    sectors, radians: angleUnit === 'radian', tolerance: tol, edges: o.magnitude_edges ?? [], percent: norm === 'percent',
  }), [angS, magS, tol, sectors, angleUnit, norm, o.magnitude_edges]);

  if (!angS || !magS) return <BodyMessage theme={theme} text="Angle and Magnitude roles required" hint={mode === 'edit' ? 'Bind angle + magnitude numeric series' : null} />;
  if (!isNumericSeries(angS) || !isNumericSeries(magS)) return <BodyMessage theme={theme} text="Use two numeric sources" />;
  if (built.error !== null) return <BodyMessage theme={theme} text="No polar distribution" hint={built.error} />;

  const unit = magS.unit ? ' ' + magS.unit : '';
  const multiband = built.bands.length > 1;
  const fmt = (n: number) => displayNumber(n, { maximumFractionDigits: 2 });
  const labels = Array.from({ length: sectors }, (_, i) => fmt(i * 360 / sectors) + '°');
  const notes = [
    `${built.used} GOOD pairs · ${sectors} sectors · ${norm === 'percent' ? '% of pairs' : 'count'}`,
    '0° ' + (north ? 'north' : 'east') + (clockwise ? ' · clockwise' : ' · counterclockwise'),
  ];
  if (built.negative) notes.push(`${built.negative} negative magnitudes omitted`);
  if (built.rejected) notes.push(`${built.rejected} pairs excluded by quality`);
  if (built.unmatched) notes.push(`${built.unmatched} unpaired readings`);
  if (!multiband) notes.push('Set magnitude edges to split the bars into bands');
  const option: ChartOption = {
    tooltip: {
      ...tooltipBase(theme, fs), trigger: 'item',
      formatter: (item: any) => {
        const i = item.dataIndex, band = built.bands[item.seriesIndex];
        if (!band || !built.total[i]) return '';
        const count = band.counts[i];
        return [
          '<b>' + esc(labels[i]) + ' · ' + esc(item.seriesName) + '</b>',
          count + ' pairs · ' + fmt(count * 100 / built.used) + '% of all pairs',
          'Sector total ' + built.total[i] + ' · mean ' + fmt(built.means[i]) + esc(unit) + ' · peak ' + fmt(built.peak[i]) + esc(unit),
        ].join('<br/>');
      },
    },
    legend: {
      show: multiband, selectedMode: false, type: 'scroll', bottom: 0,
      textStyle: { color: theme.text, fontSize: 10 }, pageTextStyle: { color: theme.text_muted },
    },
    polar: { radius: multiband ? '64%' : '73%', center: ['50%', multiband ? '45%' : '50%'] },
    angleAxis: {
      type: 'category', boundaryGap: true, clockwise, startAngle: polarStart(sectors, north, clockwise), data: labels,
      axisLine: { lineStyle: { color: theme.chart_axis } }, axisLabel: { color: theme.text_muted, fontSize: 10, hideOverlap: true },
    },
    radiusAxis: {
      min: 0, minInterval: norm === 'count' ? 1 : undefined,
      axisLabel: { color: theme.text_muted, fontSize: 9.5, formatter: (v: number) => fmt(v) + (norm === 'percent' ? '%' : '') },
      splitLine: { lineStyle: { color: theme.chart_grid } },
    },
    series: built.bands.map((band, i) => ({
      id: 'magnitude-' + i,
      name: multiband ? (band.high === null ? '≥ ' + band.low : band.low + ' – <' + band.high) + unit : 'All magnitudes',
      type: 'bar', data: band.values, coordinateSystem: 'polar', stack: 'magnitude',
      itemStyle: { color: theme.palette[i % theme.palette.length] || theme.accent, borderColor: theme.surface, borderWidth: 0.5 },
    })),
  };
  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)} theme={theme} replaceMerge={['series']} ariaLabel="Polar distribution by bearing and magnitude" />
      <Footnote theme={theme} items={notes} height={FOOTNOTE_H} />
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 26. Offline geomap

export function GeomapWidget(props: WidgetRendererProps) {
  return <PositionedMarkers {...props} kind="geomap" />;
}

// ------------------------------------------------------------------------------------------ 27. Interval Gantt

export function GanttWidget(props: WidgetRendererProps) {
  return <StateTimelineWidget {...props} gantt />;
}

// ------------------------------------------------------------------------------------------ 28. Deviation chart

export function DeviationChartWidget({ widget, options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const devMode = optEnum(o, 'mode', ['absolute', 'percent', 'ratio'] as const, 'absolute');
  const constant = o.reference_value === undefined ? 0 : optNumOrNull(o, 'reference_value');
  const tolerance = optInt(o, 'pair_tolerance_ms', 1000, 0, 600000);
  const yMin = optNumOrNull(o, 'y_min');
  const yMax = optNumOrNull(o, 'y_max');
  const showRaw = optBool(o, 'show_raw', true);
  const thresholds = optThresholds(o);
  const fs = fontScale(size, theme);
  const actual = byRole(data.series, 'actual', 0);
  const reference = byRole(data.series, 'reference', 1);
  const expectsReference = data.series.length > 1 || (widget.bindings?.length ?? 0) > 1 || widget.bindings?.some(b => b.role === 'reference');

  const built = useMemo(() => actual && deviationTrace(actual, reference, {
    mode: devMode, constant, tolerance, start: timeRange.start, end: timeRange.end,
  }), [actual, reference, devMode, constant, tolerance, timeRange.start, timeRange.end]);

  if (!built) return <BodyMessage theme={theme} text="Actual source required" hint={mode === 'edit' ? 'Bind a measurement and choose a reference source or constant' : null} />;
  if (!reference && expectsReference) return <BodyMessage theme={theme} text="Reference source missing" hint="Check the reference binding or remove it to use a constant." />;
  if (built.error !== null) return <BodyMessage theme={theme} text="No comparable readings" hint={built.error} />;
  if (yMin !== null && yMax !== null && yMin >= yMax) return <BodyMessage theme={theme} text="Set Y min below Y max" />;

  const baseline = devMode === 'ratio' ? 1 : 0;
  const inputUnit = built.unit ? ' ' + built.unit : '';
  const outputUnit = devMode === 'percent' ? '%' : devMode === 'ratio' ? '' : inputUnit;
  const fmt = (v: number) => displayNumber(v, { maximumSignificantDigits: 12 });
  const title = devMode === 'ratio' ? 'Ratio' : 'Deviation';
  const formula = devMode === 'ratio' ? 'Actual ÷ reference' : devMode === 'percent' ? '100 × (actual − reference) ÷ |reference|' : 'Actual − reference';
  const notes = [
    ...built.notes, formula,
    reference ? 'GOOD pairs · ' + built.valid : 'Constant reference · ' + fmt(constant!) + inputUnit,
  ];
  const visible = (v: number) => (yMin === null || v >= yMin) && (yMax === null || v <= yMax);
  const levels = thresholds.filter(t => visible(t.value));
  if (levels.length < thresholds.length) notes.unshift('Some thresholds are outside the specified Y range');
  if (thresholds.length) notes.push(...thresholds.map(t => (t.label || 'Threshold') + ' ' + fmt(t.value) + outputUnit));
  const guides: ChartOption[] = levels.map(t => ({
    yAxis: t.value,
    lineStyle: { color: t.color, type: 'dashed', width: 1.3 },
    label: {
      show: size.width >= 240, position: 'insideEndTop', color: t.color, fontSize: 10,
      formatter: () => (t.label ? t.label + ' ' : '') + fmt(t.value) + outputUnit,
    },
  }));
  if (visible(baseline) && !levels.some(t => t.value === baseline)) {
    guides.push({ yAxis: baseline, lineStyle: { color: theme.text_muted, type: 'dotted' }, label: { show: false } });
  }
  // A markLine alone cannot expand the axis. Include guides in auto bounds
  // while leaving explicit operator limits in control.
  const values = built.data.map(point => point[1]).filter(isNumber);
  const bounds = [...values, ...guides.map(g => g.yAxis as number)];
  const low = yMin ?? Math.min(...bounds);
  const high = yMax ?? Math.max(...bounds);
  if (low > high || !values.some(visible)) return <BodyMessage theme={theme} text="All readings outside the Y range" hint="Check the bounds or switch to automatic Y limits." />;

  const option: ChartOption = {
    animation: false,
    grid: { left: 10, right: 12, top: 24, bottom: 16, containLabel: true },
    tooltip: {
      trigger: 'axis', ...tooltipBase(theme, fs),
      formatter: (items: any) => {
        const i = (Array.isArray(items) ? items[0] : items)?.dataIndex;
        const pt = built.data[i], detail = built.details[i];
        if (!pt || !detail || pt[1] === null) return 'No verified comparison';
        const rows = [esc(timeFull(pt[0])), title + ' <b>' + esc(fmt(pt[1]) + outputUnit) + '</b>'];
        rows.push(...deviationReadings(detail, showRaw, value => fmt(value) + inputUnit, timeFull).map(esc));
        return rows.join('<br/>');
      },
    },
    xAxis: timeAxis(theme, fs, timeRange, size.width),
    yAxis: {
      type: 'value', scale: true, ...valueAxisStyle(theme, fs),
      min: yMin ?? (low < high ? low : undefined), max: yMax ?? (low < high ? high : undefined),
      axisLabel: { color: theme.text_muted, fontSize: 10, formatter: (v: number) => fmt(v) + (devMode === 'percent' ? '%' : '') },
    },
    series: [{
      name: title + (outputUnit ? ' (' + outputUnit.trim() + ')' : ''), type: 'line',
      connectNulls: false, data: built.data, color: theme.accent,
      // A lone valid pair between two gaps must remain visible.
      showSymbol: true, symbol: 'circle', symbolSize: (_v: unknown, params: any) => {
        const i = params.dataIndex;
        return !built.details[i - 1] && !built.details[i + 1] ? 6 : 3;
      },
      lineStyle: { width: 1.8 },
      markLine: { silent: true, symbol: 'none', animation: false, precision: -1, data: guides },
    }],
  };

  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)} theme={theme} ariaLabel="Deviation chart" />
      <Footnote theme={theme} items={notes} height={FOOTNOTE_H} />
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 29. Operating envelope

export function OperatingEnvelopeWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const showPoints = optBool(o, 'show_points', true);
  const trajectory = optBool(o, 'show_trajectory', false);
  const xScale = optEnum(o, 'x_scale', ['linear', 'log'] as const, 'linear');
  const yScale = optEnum(o, 'y_scale', ['linear', 'log'] as const, 'linear');
  const kind = optEnum(o, 'region_kind', ['rectangle', 'polygon'] as const, 'rectangle');
  const inclusive = optEnum(o, 'boundary_policy', ['inclusive', 'exclusive'] as const, 'inclusive') === 'inclusive';
  const tolerance = optInt(o, 'pair_tolerance_ms', 1000, 0, 600000);
  const opacity = optNum(o, 'reference_opacity', 0.15, 0, 0.5);
  const fs = fontScale(size, theme);
  const sx = byRole(data.series, 'x', 0), sy = byRole(data.series, 'y', 1);
  const built = useMemo(() => envelope(sx?.history || null, sy?.history || null, {
    regions: o.regions, kind, inclusive, tolerance, logX: xScale === 'log', logY: yScale === 'log',
  }), [sx?.history, sy?.history, o.regions, kind, inclusive, tolerance, xScale, yScale]);

  if (!sx || !sy || !isNumericSeries(sx) || !isNumericSeries(sy)) {
    return <BodyMessage theme={theme} text="X and Y numeric sources required" hint={mode === 'edit' ? 'Bind both axis roles.' : null} />;
  }
  if (sx.error || sy.error) return <BodyMessage theme={theme} tone="warning" text="Resolve both data sources before comparing." />;
  if (!built.points) return <BodyMessage theme={theme} tone="warning" text={built.error} />;
  if (!showPoints && (!trajectory || built.points.length - built.breaks.size < 2)) {
    return <BodyMessage theme={theme} text="Enable Show points to see individual samples." />;
  }

  const { points, regions, inside, omitted, breaks } = built;
  const notes = [
    inside === null ? 'No regions configured · points only' :
      inside + '/' + points.length + ' inside any region · boundaries ' + (inclusive ? 'included' : 'excluded'),
    inside === null ? 'Set regions under Thresholds.' : regions.map(r => r.label).join(', '),
    'GOOD raw pairs · tolerance ' + tolerance + ' ms',
    omitted ? omitted + ' source samples omitted (quality, scale or unmatched)' : '',
    trajectory && breaks.size ? breaks.size + ' trajectory breaks' : '',
  ];
  const option: ChartOption = {
    grid: { left: 10, right: 16, top: 28, bottom: 32, containLabel: true },
    tooltip: { trigger: 'item', ...tooltipBase(theme, fs) },
    xAxis: { type: xScale === 'log' ? 'log' : 'value', scale: true, name: sx.label, nameLocation: 'middle', nameGap: 24, ...valueAxisStyle(theme, fs) },
    yAxis: { type: yScale === 'log' ? 'log' : 'value', scale: true, name: sy.label, ...valueAxisStyle(theme, fs) },
    series: [
      ...regions.map(region => ({
        name: region.label, type: 'custom', silent: true, clip: true, z: 1,
        // Give ECharts the complete data extent, including regions outside the observed samples.
        data: region.vertices, encode: { x: 0, y: 1 },
        renderItem: (params: { dataIndex: number }, api: { coord: (v: [number, number]) => number[] }) => {
          if (params.dataIndex !== 0) return;
          const color = region.color || theme.accent;
          return { type: 'polygon', shape: { points: region.vertices.map(vertex => api.coord(vertex)) },
            style: { fill: hexAlpha(color, opacity), stroke: color, lineWidth: 1.5 } };
        },
      })),
      ...(trajectory ? [{
        type: 'line', showSymbol: false, silent: true, connectNulls: false, z: 2,
        lineStyle: { width: 1.5, color: theme.accent },
        data: points.flatMap((p, i) => breaks.has(i) ? [[null, null], [p.x, p.y]] : [[p.x, p.y]]),
      }] : []),
      ...(showPoints ? [{
        type: 'scatter', symbolSize: 6, z: 3,
        data: points.map(p => ({ value: [p.x, p.y], name: p.inside === null ? 'XY sample' : p.inside ? 'Inside' : 'Outside',
          itemStyle: { color: p.inside === false ? theme.warning : theme.accent } })),
      }] : []),
    ],
  };

  return <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
    <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)} theme={theme}
      ariaLabel={'Operating envelope · ' + notes[0]} />
    <Footnote theme={theme} items={notes} height={FOOTNOTE_H} />
  </div>;
}

// ------------------------------------------------------------------------------------------ 30. SPC control chart

export function SpcWidget({ options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const limitMode = optEnum(o, 'limit_mode', ['supplied', 'baseline_compute'] as const, 'supplied');
  const showMR = optBool(o, 'show_mr', true);
  const chartType = o.chart_type ?? 'individuals_mr';
  const clOpt = optNumOrNull(o, 'center_line');
  const uclOpt = optNumOrNull(o, 'ucl');
  const lclOpt = optNumOrNull(o, 'lcl');
  const uslOpt = optNumOrNull(o, 'usl');
  const lslOpt = optNumOrNull(o, 'lsl');
  const decimals = decimalsOf(o);
  const fs = fontScale(size, theme);
  const s = data.series[0];

  const { spc, issue } = useMemo(() => {
    const issue = spcHistoryIssue(s?.history);
    const points = s?.history?.points;
    if (issue || !points || points.length < 5) return { spc: null, issue: issue ?? 'Need at least 5 consecutive GOOD samples.' };
    if (limitMode === 'supplied' && uclOpt === null && lclOpt === null) {
      return { spc: null, issue: 'Enter UCL or LCL, or choose Baseline compute for an exploratory chart.' };
    }
    const controlLimits = limitMode === 'supplied' ? { cl: clOpt, ucl: uclOpt, lcl: lclOpt } : undefined;
    const spc = computeSPC(numericPoints(points), { usl: uslOpt, lsl: lslOpt, controlLimits });
    return { spc, issue: spc ? null : 'Check the limits. LCL must be below CL and UCL, and LSL below USL.' };
  }, [s, uslOpt, lslOpt, clOpt, uclOpt, lclOpt, limitMode]);

  if (!s) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind one numeric quality characteristic' : null} />;
  if (chartType !== 'individuals_mr') return <BodyMessage theme={theme} tone="warning" text="Only Individuals / MR is supported. Subgroup and attribute charts are unavailable." />;
  if (!isNumericSeries(s)) return <BodyMessage theme={theme} tone="warning" text="Source must be numeric" />;
  if (!spc) return <BodyMessage theme={theme} tone="warning" text={issue || 'SPC unavailable'} />;

  const { cl, ucl, lcl } = spc;
  const violSet = new Set(spc.violations.map((v) => v.index));
  const markLines = [
    { name: 'CL', yAxis: cl, color: theme.good },
    { name: 'UCL', yAxis: ucl, color: theme.bad },
    { name: 'LCL', yAxis: lcl, color: theme.bad },
  ].filter((line) => line.yAxis !== null).map(({ name, yAxis, color }) => ({
    yAxis, lineStyle: { color, type: name === 'CL' ? 'solid' : 'dashed', width: 1.3 },
    label: { position: 'insideEndTop', formatter: name + ' ' + formatValue(yAxis, { decimals }), color },
  }));
  const levels = [cl, ucl, lcl].filter((v): v is number => v !== null);
  const drawMR = showMR && size.height - FOOTNOTE_H >= 180;
  const x = timeAxis(theme, fs, timeRange, size.width);
  const style = valueAxisStyle(theme, fs);
  const option: ChartOption = {
    grid: [
      { left: 10, right: 16, top: 20, bottom: drawMR ? '42%' : 20, containLabel: true },
      ...(drawMR ? [{ left: 10, right: 16, top: '68%', bottom: 8, containLabel: true }] : []),
    ],
    tooltip: { trigger: 'axis', ...tooltipBase(theme, fs) },
    xAxis: drawMR ? [{ ...x, show: false }, { ...x, gridIndex: 1 }] : [x],
    yAxis: [
      { type: 'value', scale: true, ...style,
        min: ({ min }: { min: number }) => Math.min(min, ...levels),
        max: ({ max }: { max: number }) => Math.max(max, ...levels) },
      ...(drawMR ? [{ type: 'value', name: 'MR', gridIndex: 1, min: 0, ...style }] : []),
    ],
    series: [
      {
        name: s.label, type: 'line', showSymbol: true,
        symbolSize: (_v: unknown, params: any) => (violSet.has(params.dataIndex) ? 8 : 4),
        lineStyle: { color: theme.accent, width: 1.7 },
        data: spc.points.map((pt, idx) => ({
          value: [pt.ts, pt.value],
          itemStyle: { color: violSet.has(idx) ? theme.bad : theme.accent },
        })),
        markLine: { silent: true, symbol: 'none', data: markLines },
      },
      ...(drawMR ? [{
        name: 'Moving range', type: 'line', xAxisIndex: 1, yAxisIndex: 1,
        data: spc.movingRanges, showSymbol: false, lineStyle: { color: theme.accent, width: 1.4 },
        markLine: { silent: true, symbol: 'none', data: [{ yAxis: spc.mrBar, label: { position: 'insideEndTop', formatter: 'MR̄ ' + formatValue(spc.mrBar, { decimals }) } }] },
      }] : []),
    ],
  };

  const notes = [
    limitMode === 'supplied' ? 'Supplied limits' : 'Window estimate',
    spc.useZones ? `WE flags: ${spc.violations.length}` : `Outside limits: ${spc.violations.length}`,
    ...(showMR && !drawMR ? [`MR̄ ${formatValue(spc.mrBar, { decimals })} · Expand for chart`] : []),
    ...(spc.cpk !== null ? [`Est. Cpk ${formatNumber(spc.cpk, 2)} (n=${spc.points.length})`] : []),
  ];

  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)} theme={theme} ariaLabel="SPC control chart" />
      <Footnote theme={theme} items={notes} height={FOOTNOTE_H} />
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 31. Frequency spectrum (FFT)

export function FrequencySpectrumWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const freqUnit = optEnum(o, 'frequency_unit', ['hz', 'khz'] as const, 'hz');
  const win = optEnum(o, 'window', ['hann', 'rectangular'] as const, 'hann');
  const fftSize = optInt(o, 'fft_size', 1024, 128, 16384);
  const axisScale = optEnum(o, 'axis_scale', ['linear', 'log'] as const, 'linear');
  const showPeaks = optBool(o, 'show_peaks', true);
  const fs = fontScale(size, theme);
  const s = data.series[0];

  const inputKind = optEnum(o, 'input_kind', ['spectrum', 'waveform'] as const, 'spectrum');
  const view = optEnum(o, 'view', ['spectrum', 'spectrogram'] as const, 'spectrum');
  const sampleRateHz = optNumOrNull(o, 'sample_rate_hz');
  const minHz = optNumOrNull(o, 'frequency_min');
  const maxHz = optNumOrNull(o, 'frequency_max');
  const fft = useMemo(() => spectrumForHistory(s?.history, {
    inputKind, view, size: fftSize, window: win, logScale: axisScale === 'log', sampleRateHz, minHz, maxHz,
  }), [s?.history, inputKind, view, fftSize, win, axisScale, sampleRateHz, minHz, maxHz]);

  if (!s) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind uniform high-rate numeric series' : null} />;
  if (!isNumericSeries(s)) return <BodyMessage theme={theme} tone="warning" text="Source must be numeric" />;
  if (data.series.length > 1) return <BodyMessage theme={theme} tone="warning" text="Bind one waveform per spectrum for a single sample rate." />;
  if (!fft.uniform || !fft.bins.length) {
    return <BodyMessage theme={theme} tone="warning" text={fft?.reason || 'Uniform cadence history required for FFT'} />;
  }

  const div = freqUnit === 'khz' ? 1000 : 1;
  const label = (hz: number) => String(Number((hz / div).toPrecision(7)));
  const unit = freqUnit === 'khz' ? 'kHz' : 'Hz';
  const peak = fft.dominantPeaks[0];
  const peakIndex = peak ? fft.bins.indexOf(peak) : -1;
  const peakAlign = peakIndex < fft.bins.length / 4 ? 'left' : peakIndex >= fft.bins.length * 0.75 ? 'right' : 'center';
  const amplitudeStyle = valueAxisStyle(theme, fs);
  const option: ChartOption = {
    // Reserve space for both axis names and for a marker on a peak at max Y.
    grid: { left: 10, right: 44, top: 44, bottom: 12, containLabel: true },
    tooltip: { trigger: 'axis', ...tooltipBase(theme, fs) },
    xAxis: { type: 'category', data: fft.bins.map((b) => label(b.freqHz)), name: unit, nameGap: 8, ...categoryAxisStyle(theme, fs) },
    yAxis: { type: 'value', name: axisScale === 'log' ? 'dB' : 'Amplitude', nameGap: 26, ...amplitudeStyle,
      nameTextStyle: { ...amplitudeStyle.nameTextStyle, align: 'left' } },
    series: [
      {
        type: 'bar',
        data: fft.bins.map((b) => b.magnitude),
        itemStyle: { color: theme.accent, borderRadius: [2, 2, 0, 0] },
        markPoint: showPeaks && fft.dominantPeaks.length
          ? {
              symbol: 'circle',
              symbolSize: 8,
              data: fft.dominantPeaks.map((pk, index) => ({
                name: `Peak ${label(pk.freqHz)} ${unit}`,
                coord: [label(pk.freqHz), pk.magnitude],
                label: { show: index === 0, position: 'top', align: peakAlign, distance: 3, fontSize: 11,
                  color: theme.text, formatter: label(pk.freqHz) },
                itemStyle: { color: theme.warning },
              })),
            }
          : undefined,
      },
    ],
  };

  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)} theme={theme} ariaLabel="Frequency spectrum" />
      <Footnote theme={theme} items={[
        ...(showPeaks ? fft.dominantPeaks.map((p) => `Peak ${label(p.freqHz)} ${unit}`) : []),
        ...(axisScale === 'log' ? ['dB relative to 1 unit, minimum −120 dB'] : []),
        `N ${fft.size}${fft.size === fftSize ? '' : ` of ${fftSize} requested`}`,
        `Fs ≈ ${formatNumber(fft.sampleRateHz, 2)} Hz`, `Nyquist ${formatNumber(fft.nyquistHz, 2)} Hz`, `${win} window`,
      ]} height={FOOTNOTE_H} />
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 32. Capability distribution (Cp/Cpk)

export function CapabilityDistributionWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const showHist = optBool(o, 'show_histogram', true);
  const lslOpt = optNumOrNull(o, 'lsl');
  const uslOpt = optNumOrNull(o, 'usl');
  const binCount = optInt(o, 'bin_count', 20, 2, 100);
  const minSamples = optInt(o, 'min_samples', 30, 2, 1000);
  const showIndices = optBool(o, 'show_indices', false);
  const decimals = decimalsOf(o);
  const fs = fontScale(size, theme);
  const s = data.series[0];

  const built = useMemo(() => {
    if (!s || !isNumericSeries(s)) return null;
    if (spcHistoryIssue(s.history)) return null;
    const pts = numericPoints(s.history?.points);
    const vals = pts.map((p) => p.v).filter((v): v is number => v !== null);
    if (vals.length < minSamples) return { tooFew: true as const, count: vals.length };
    const bins = binHistogram(vals, binCount);
    const spc = computeSPC(pts, { usl: uslOpt, lsl: lslOpt, checkRules: false });
    const mean = spc?.mean ?? vals.reduce((a, b) => a + b, 0) / vals.length;
    const sigma = spc?.sigma ?? Math.sqrt(vals.reduce((a, v) => a + (v - mean) ** 2, 0) / vals.length);
    const normCurve = sigma > 0 ? bins.map((b) => Number(normalPDF(b.center, mean, sigma).toFixed(5))) : [];
    return { tooFew: false as const, bins, normCurve, spc, mean, sigma, count: vals.length };
  }, [s, binCount, minSamples, uslOpt, lslOpt]);

  if (!s) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind numeric quality characteristic' : null} />;
  if (!isNumericSeries(s)) return <BodyMessage theme={theme} tone="warning" text="Source must be numeric" />;
  if (!built) return <BodyMessage theme={theme} tone="warning" text={spcHistoryIssue(s.history) || 'Capability analysis unavailable'} />;
  if (built.tooFew) return <BodyMessage theme={theme} text={`Need at least ${minSamples} samples (have ${built.count})`} />;
  if (lslOpt !== null && uslOpt !== null && lslOpt >= uslOpt) return <BodyMessage theme={theme} tone="warning" text="LSL must be below USL." />;

  const markLines: Array<Record<string, unknown>> = [];
  if (lslOpt !== null) markLines.push({ xAxis: built.bins.findIndex((b) => b.x1 >= lslOpt), lineStyle: { color: theme.bad, type: 'dashed' }, label: { formatter: `LSL ${formatValue(lslOpt, { decimals })}` } });
  if (uslOpt !== null) markLines.push({ xAxis: built.bins.findIndex((b) => b.x1 >= uslOpt), lineStyle: { color: theme.bad, type: 'dashed' }, label: { formatter: `USL ${formatValue(uslOpt, { decimals })}` } });

  const option: ChartOption = {
    grid: { left: 10, right: 12, top: 20, bottom: 20, containLabel: true },
    tooltip: { trigger: 'axis', ...tooltipBase(theme, fs) },
    xAxis: { type: 'category', data: built.bins.map((b) => formatValue(b.center, { decimals })), ...categoryAxisStyle(theme, fs) },
    yAxis: [
      { type: 'value', name: 'Density', ...valueAxisStyle(theme, fs) },
    ],
    series: [
      ...(showHist
        ? [{ name: 'Empirical', type: 'bar', data: built.bins.map((b) => Number(b.density.toFixed(5))), itemStyle: { color: hexAlpha(theme.accent, 0.5), borderColor: theme.accent } }]
        : []),
      {
        name: 'Normal Fit',
        type: 'line',
        smooth: true,
        showSymbol: false,
        lineStyle: { color: theme.good, width: 2 },
        data: built.normCurve,
        markLine: markLines.length ? { silent: true, symbol: 'none', data: markLines.filter((m) => (m.xAxis as number) >= 0) } : undefined,
      },
    ],
  };

  const notes = [
    `n=${built.count}`,
    `μ=${formatValue(built.mean, { decimals })}`,
    `σ=${formatValue(built.sigma, { decimals })}`,
    ...(showIndices && built.spc?.cp !== null && built.spc?.cp !== undefined ? [`Est. Cp=${formatNumber(built.spc.cp, 2)}`] : []),
    ...(showIndices && built.spc?.cpk !== null && built.spc?.cpk !== undefined ? [`Est. Cpk=${formatNumber(built.spc.cpk, 2)}`] : []),
  ];

  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)} theme={theme} ariaLabel="Capability distribution chart" />
      <Footnote theme={theme} items={notes} height={FOOTNOTE_H} />
    </div>
  );
}
