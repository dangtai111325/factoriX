/**
 * R3 Specialized / Analytical / Capability-Gated widgets:
 * - sankey
 * - wind_rose
 * - geomap (offline-safe projection with local SVG graticule & markers — zero external network calls)
 * - gantt
 * - deviation_chart
 * - operating_envelope
 * - spc
 * - frequency_spectrum
 * - capability_distribution
 */
import React, { useMemo } from 'react';
import type { Mapping, SeriesData, WidgetRendererProps } from '../../types';
import { formatValue, isNumber, mapValue, thresholdColor } from '../../format';
import { formatDuration, isNumericSeries, modeValue, numericPoints, pairByTime, timeFull, timeTick } from '../data';
import { binHistogram, computeFFT, computeSPC, normalPDF } from '../transforms';
import { EChart, categoryAxisStyle, timeAxis, tooltipBase, valueAxisStyle, type ChartOption } from '../EChart';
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
  optMappings,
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
  const showLabels = optEnum(o, 'node_label', ['name', 'total', 'both'] as const, 'both') !== 'total';
  const fs = fontScale(size, theme);

  const built = useMemo(() => {
    const nums = data.series.filter(isNumericSeries);
    if (nums.length < 2) return null;
    const nodes: Array<{ name: string; itemStyle: { color: string } }> = [];
    const links: Array<{ source: string; target: string; value: number }> = [];
    const seen = new Set<string>();
    const addNode = (name: string, col: string) => {
      if (!seen.has(name)) {
        seen.add(name);
        nodes.push({ name, itemStyle: { color: col } });
      }
    };
    const rootName = 'Total Supply';
    addNode(rootName, theme.accent);
    nums.forEach((s, idx) => {
      const mv = modeValue(s, weightMode, timeRange);
      const val = isNumber(mv.value) ? Math.max(0.01, Math.abs(mv.value)) : 1;
      const groupName = s.resolved?.resource?.name || `Stage ${(idx % 2) + 1}`;
      addNode(groupName, theme.palette[(idx + 1) % theme.palette.length]);
      addNode(s.label, seriesColor(s, idx, theme));
      if (!links.some((l) => l.source === rootName && l.target === groupName)) {
        const grpSum = nums
          .filter((x) => (x.resolved?.resource?.name || `Stage ${(nums.indexOf(x) % 2) + 1}`) === groupName)
          .reduce((acc, x) => {
            const xmv = modeValue(x, weightMode, timeRange);
            return acc + (isNumber(xmv.value) ? Math.max(0.01, Math.abs(xmv.value)) : 1);
          }, 0);
        links.push({ source: rootName, target: groupName, value: Number(grpSum.toFixed(2)) });
      }
      if (s.label !== groupName) {
        links.push({ source: groupName, target: s.label, value: Number(val.toFixed(2)) });
      }
    });
    return { nodes, links };
  }, [data.series, weightMode, timeRange, theme]);

  if (data.series.length < 2) return <BodyMessage theme={theme} text="At least 2 numeric flows required" hint={mode === 'edit' ? 'Bind 2+ numeric sources for directed balance' : null} />;
  if (!built?.links.length) return <BodyMessage theme={theme} text="No positive flow weights" />;

  const option: ChartOption = {
    tooltip: { trigger: 'item', ...tooltipBase(theme, fs) },
    series: [
      {
        type: 'sankey',
        orient: orientation,
        nodeWidth,
        nodeGap,
        emphasis: { focus: 'adjacency' },
        label: { show: showLabels, color: theme.text, fontSize: 11 },
        lineStyle: { color: 'gradient', curveness: 0.45, opacity: edgeOpacity },
        data: built.nodes,
        links: built.links,
      },
    ],
  };

  return <EChart option={option} width={size.width} height={size.height} theme={theme} ariaLabel="Sankey flow diagram" />;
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

  const built = useMemo(() => {
    if (!angS || !magS || !isNumericSeries(angS) || !isNumericSeries(magS)) return null;
    const r = pairByTime(numericPoints(angS.history?.points), numericPoints(magS.history?.points), tol);
    const counts = new Array<number>(sectors).fill(0);
    const sums = new Array<number>(sectors).fill(0);
    const sectorDeg = 360 / sectors;
    for (const pr of r.pairs) {
      let deg = angleUnit === 'radian' ? (pr.x * 180) / Math.PI : pr.x;
      deg = ((deg % 360) + 360) % 360;
      const idx = Math.min(sectors - 1, Math.floor(deg / sectorDeg));
      counts[idx]++;
      sums[idx] += pr.y;
    }
    const labels = Array.from({ length: sectors }, (_, i) => `${Math.round(i * sectorDeg)}°`);
    const total = Math.max(1, r.pairs.length);
    const seriesVals = counts.map((c) => (norm === 'percent' ? Number(((c / total) * 100).toFixed(1)) : c));
    return { labels, seriesVals, pairs: r.pairs.length };
  }, [angS, magS, tol, sectors, angleUnit, norm]);

  if (!angS || !magS) return <BodyMessage theme={theme} text="Angle and Magnitude roles required" hint={mode === 'edit' ? 'Bind angle + magnitude numeric series' : null} />;
  if (!built || built.pairs === 0) return <BodyMessage theme={theme} text="No paired angle/magnitude samples in window" />;

  const option: ChartOption = {
    tooltip: { ...tooltipBase(theme, fs) },
    polar: { radius: '72%' },
    angleAxis: { type: 'category', data: built.labels, axisLine: { lineStyle: { color: theme.chart_axis } }, axisLabel: { color: theme.text_muted, fontSize: 10 } },
    radiusAxis: { axisLabel: { color: theme.text_muted, fontSize: 9.5 }, splitLine: { lineStyle: { color: theme.chart_grid } } },
    series: [{ type: 'bar', data: built.seriesVals, coordinateSystem: 'polar', itemStyle: { color: hexAlpha(theme.accent, 0.78), borderColor: theme.accent, borderWidth: 1 } }],
  };

  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)} theme={theme} ariaLabel="Polar distribution wind rose" />
      <Footnote theme={theme} items={[`${built.pairs} paired samples`, `${sectors} sectors`]} height={FOOTNOTE_H} />
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 26. Offline geomap

export function GeomapWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const baseMap = optEnum(o, 'base_map', ['offline', 'blank'] as const, 'offline');
  const markerSize = optInt(o, 'marker_size', 12, 4, 40);
  const showLabels = optBool(o, 'show_labels', false);
  const thresholds = useMemo(() => optThresholds(o), [o.thresholds]);
  const mappings = useMemo(() => optMappings(o), [o.mappings]);
  const decimals = decimalsOf(o);

  const markers = useMemo(() => {
    const n = Math.max(1, data.series.length);
    return data.series.map((s, idx) => {
      // Deterministic offline schematic coordinates in local grid [15..85] x [20..80]
      const col = idx % Math.ceil(Math.sqrt(n));
      const row = Math.floor(idx / Math.ceil(Math.sqrt(n)));
      const cols = Math.ceil(Math.sqrt(n));
      const rows = Math.ceil(n / cols);
      const x = 16 + ((col + 0.5) / cols) * 68;
      const y = 18 + ((row + 0.5) / rows) * 64;
      const val = s.latest?.value;
      const map = mapValue(val, mappings as Mapping[]);
      const color = map?.color || (isNumber(val) ? thresholdColor(val, thresholds, seriesColor(s, idx, theme)) : seriesColor(s, idx, theme));
      return { id: s.binding.id || idx, label: s.label, x, y, val, unit: s.unit, color, resource: s.resolved?.resource?.name };
    });
  }, [data.series, mappings, thresholds, theme]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No markers bound" hint={mode === 'edit' ? 'Bind site/zone sources for offline schematic map' : null} />;

  return (
    <div style={{ width: size.width, height: size.height, position: 'relative', overflow: 'hidden', borderRadius: 8, background: theme.surface_alt, border: `1px solid ${theme.border}` }}>
      <svg width="100%" height="100%" viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="Offline schematic map">
        {baseMap === 'offline' && (
          <g stroke={theme.chart_grid} strokeWidth="0.35" opacity={0.9}>
            {[20, 40, 60, 80].map((g) => (
              <React.Fragment key={g}>
                <line x1={g} y1={0} x2={g} y2={100} />
                <line x1={0} y1={g} x2={100} y2={g} />
              </React.Fragment>
            ))}
            <path d="M10,22 Q35,12 62,25 T90,20 L92,76 Q64,86 35,74 T12,78 Z" fill={hexAlpha(theme.accent, 0.05)} stroke={theme.border} strokeWidth="0.5" />
          </g>
        )}
        {markers.map((m) => (
          <g key={m.id}>
            <circle cx={m.x} cy={m.y} r={Math.max(1.8, markerSize * 0.22)} fill={m.color} stroke={theme.surface} strokeWidth="0.7" />
            <circle cx={m.x} cy={m.y} r={Math.max(3, markerSize * 0.36)} fill={hexAlpha(m.color, 0.22)} />
            {(showLabels || markers.length <= 8) && (
              <text x={m.x} y={m.y - Math.max(2.5, markerSize * 0.26)} textAnchor="middle" fontSize="3.4" fill={theme.text} fontWeight="600">
                {m.label}: {formatValue(m.val, { decimals, unit: m.unit, showUnit: true })}
              </text>
            )}
          </g>
        ))}
      </svg>
      <div style={{ position: 'absolute', bottom: 4, left: 6, fontSize: 10, color: theme.text_muted }}>Offline coordinate plane · {markers.length} marker(s)</div>
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 27. Interval Gantt

export function GanttWidget({ options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const showDuration = optBool(o, 'show_duration', true);
  const mappings = useMemo(() => optMappings(o), [o.mappings]);
  const fs = fontScale(size, theme);

  const built = useMemo(() => {
    const categories = data.series.map((s) => s.label);
    const segments: Array<{ value: [number, number, number, string]; itemStyle: { color: string } }> = [];
    data.series.forEach((s, laneIdx) => {
      const pts = s.history?.points || [];
      if (!pts.length) return;
      let start = pts[0].t;
      let curVal = pts[0].v;
      for (let i = 1; i < pts.length; i++) {
        const p = pts[i];
        if (String(p.v) !== String(curVal) || p.t - pts[i - 1].t > 120_000) {
          const map = mapValue(curVal, mappings as Mapping[]);
          const col = map?.color || (typeof curVal === 'boolean' ? (curVal ? theme.good : theme.stale) : isNumber(curVal) ? (curVal > 0 ? theme.accent : theme.stale) : seriesColor(s, laneIdx, theme));
          segments.push({ value: [laneIdx, start, pts[i - 1].t, map?.label || String(curVal ?? '—')], itemStyle: { color: col } });
          start = p.t;
          curVal = p.v;
        }
      }
      const lastT = pts[pts.length - 1].t;
      const map = mapValue(curVal, mappings as Mapping[]);
      const col = map?.color || (typeof curVal === 'boolean' ? (curVal ? theme.good : theme.stale) : isNumber(curVal) ? (curVal > 0 ? theme.accent : theme.stale) : seriesColor(s, laneIdx, theme));
      segments.push({ value: [laneIdx, start, Math.max(start + 1000, lastT), map?.label || String(curVal ?? '—')], itemStyle: { color: col } });
    });
    return { categories, segments };
  }, [data.series, mappings, theme]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No activity sources" hint={mode === 'edit' ? 'Bind state or boolean series to derive intervals' : null} />;
  if (!built.segments.length) return <BodyMessage theme={theme} text="No state intervals in selected window" />;

  const option: ChartOption = {
    grid: { left: 10, right: 12, top: 14, bottom: 20, containLabel: true },
    tooltip: {
      ...tooltipBase(theme, fs),
      formatter: (p: any) => {
        const [, s, e, lbl] = p.value as [number, number, number, string];
        return `<b>${lbl}</b><br/>${timeFull(s)} → ${timeFull(e)}${showDuration ? `<br/>Duration: ${formatDuration(e - s)}` : ''}`;
      },
    },
    xAxis: timeAxis(theme, fs, timeRange, size.width),
    yAxis: { type: 'category', data: built.categories, ...categoryAxisStyle(theme, fs) },
    series: [
      {
        type: 'custom',
        renderItem: (_params: any, api: any) => {
          const catIdx = api.value(0);
          const startCoord = api.coord([api.value(1), catIdx]);
          const endCoord = api.coord([api.value(2), catIdx]);
          const h = api.size([0, 1])[1] * 0.58;
          return {
            type: 'rect',
            shape: { x: startCoord[0], y: startCoord[1] - h / 2, width: Math.max(3, endCoord[0] - startCoord[0]), height: h, r: 3 },
            style: api.style(),
          };
        },
        encode: { x: [1, 2], y: 0 },
        data: built.segments,
      },
    ],
  };

  return <EChart option={option} width={size.width} height={size.height} theme={theme} ariaLabel="Interval Gantt chart" />;
}

// ------------------------------------------------------------------------------------------ 28. Deviation chart

export function DeviationChartWidget({ options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const devMode = optEnum(o, 'mode', ['absolute', 'percent', 'ratio'] as const, 'absolute');
  const refConst = optNum(o, 'reference_value', 0);
  const tol = optInt(o, 'pair_tolerance_ms', 1000, 0, 600000);
  const yMin = optNumOrNull(o, 'y_min');
  const yMax = optNumOrNull(o, 'y_max');
  const fs = fontScale(size, theme);

  const actS = byRole(data.series, 'actual', 0);
  const refS = byRole(data.series, 'reference', 1);

  const built = useMemo(() => {
    if (!actS || !isNumericSeries(actS)) return null;
    const actPts = numericPoints(actS.history?.points);
    const out: Array<[number, number | null]> = [];
    if (refS && isNumericSeries(refS)) {
      const r = pairByTime(actPts, numericPoints(refS.history?.points), tol);
      for (const pr of r.pairs) {
        const diff = pr.x - pr.y;
        const v = devMode === 'percent' ? (Math.abs(pr.y) > 1e-9 ? (diff / Math.abs(pr.y)) * 100 : null) : devMode === 'ratio' ? (Math.abs(pr.y) > 1e-9 ? pr.x / pr.y : null) : diff;
        out.push([pr.tx, v]);
      }
    } else {
      for (const p of actPts) {
        if (p.v === null) {
          out.push([p.t, null]);
          continue;
        }
        const diff = p.v - refConst;
        const v = devMode === 'percent' ? (Math.abs(refConst) > 1e-9 ? (diff / Math.abs(refConst)) * 100 : null) : devMode === 'ratio' ? (Math.abs(refConst) > 1e-9 ? p.v / refConst : null) : diff;
        out.push([p.t, v]);
      }
    }
    return out.sort((a, b) => a[0] - b[0]);
  }, [actS, refS, devMode, refConst, tol]);

  if (!actS) return <BodyMessage theme={theme} text="Actual source required" hint={mode === 'edit' ? 'Bind actual series (and optional reference)' : null} />;
  if (!built?.length) return <BodyMessage theme={theme} text="No comparable samples in window" />;

  const baseline = devMode === 'ratio' ? 1 : 0;
  const option: ChartOption = {
    grid: { left: 10, right: 12, top: 18, bottom: 20, containLabel: true },
    tooltip: { trigger: 'axis', ...tooltipBase(theme, fs) },
    xAxis: timeAxis(theme, fs, timeRange, size.width),
    yAxis: { type: 'value', min: yMin ?? undefined, max: yMax ?? undefined, scale: true, ...valueAxisStyle(theme, fs) },
    series: [
      {
        name: devMode === 'percent' ? 'Deviation (%)' : devMode === 'ratio' ? 'Ratio' : 'Deviation',
        type: 'line',
        showSymbol: false,
        lineStyle: { color: theme.accent, width: 1.8 },
        areaStyle: { color: hexAlpha(theme.accent, 0.14), origin: 'start' },
        data: built,
        markLine: { silent: true, symbol: 'none', data: [{ yAxis: baseline, lineStyle: { color: theme.text_muted, type: 'dashed' } }] },
      },
    ],
  };

  return <EChart option={option} width={size.width} height={size.height} theme={theme} ariaLabel="Deviation chart" />;
}

// ------------------------------------------------------------------------------------------ 29. Operating envelope

interface EnvRegion {
  label?: string;
  color?: string;
  x1?: number;
  x2?: number;
  y1?: number;
  y2?: number;
}

export function OperatingEnvelopeWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const showPoints = optBool(o, 'show_points', true);
  const showTraj = optBool(o, 'show_trajectory', false);
  const xScale = optEnum(o, 'x_scale', ['linear', 'log'] as const, 'linear');
  const yScale = optEnum(o, 'y_scale', ['linear', 'log'] as const, 'linear');
  const tol = optInt(o, 'pair_tolerance_ms', 1000, 0, 600000);
  const refOpacity = optNum(o, 'reference_opacity', 0.15, 0, 0.5);
  const fs = fontScale(size, theme);

  const sx = byRole(data.series, 'x', 0);
  const sy = byRole(data.series, 'y', 1);

  const built = useMemo(() => {
    if (!sx || !sy || !isNumericSeries(sx) || !isNumericSeries(sy)) return null;
    const r = pairByTime(numericPoints(sx.history?.points), numericPoints(sy.history?.points), tol);
    const pts = r.pairs.filter((pr) => (xScale === 'log' ? pr.x > 0 : true) && (yScale === 'log' ? pr.y > 0 : true));
    const xs = pts.map((p) => p.x);
    const ys = pts.map((p) => p.y);
    const minX = xs.length ? Math.min(...xs) : 0;
    const maxX = xs.length ? Math.max(...xs) : 100;
    const minY = ys.length ? Math.min(...ys) : 0;
    const maxY = ys.length ? Math.max(...ys) : 100;
    const customRegions = Array.isArray(o.regions) && o.regions.length ? (o.regions as EnvRegion[]) : [];
    const safeBox: EnvRegion = customRegions[0] || {
      label: 'Nominal Envelope (IQR)',
      color: theme.good,
      x1: minX + (maxX - minX) * 0.15,
      x2: maxX - (maxX - minX) * 0.15,
      y1: minY + (maxY - minY) * 0.15,
      y2: maxY - (maxY - minY) * 0.15,
    };
    return { pts, safeBox, customRegions: customRegions.length ? customRegions : [safeBox] };
  }, [sx, sy, tol, xScale, yScale, o.regions, theme.good]);

  if (!sx || !sy) return <BodyMessage theme={theme} text="X and Y sources required" hint={mode === 'edit' ? 'Bind X and Y numeric roles' : null} />;
  if (!built?.pts.length) return <BodyMessage theme={theme} text="No paired XY points in window" />;

  const r0 = built.customRegions[0];
  const inBox = built.pts.filter(
    (p) =>
      (r0.x1 === undefined || p.x >= r0.x1) &&
      (r0.x2 === undefined || p.x <= r0.x2) &&
      (r0.y1 === undefined || p.y >= r0.y1) &&
      (r0.y2 === undefined || p.y <= r0.y2),
  ).length;

  const option: ChartOption = {
    grid: { left: 10, right: 16, top: 20, bottom: 22, containLabel: true },
    tooltip: { trigger: 'item', ...tooltipBase(theme, fs) },
    xAxis: { type: xScale === 'log' ? 'log' : 'value', scale: true, name: sx.label, nameLocation: 'middle', nameGap: 20, ...valueAxisStyle(theme, fs) },
    yAxis: { type: yScale === 'log' ? 'log' : 'value', scale: true, name: sy.label, ...valueAxisStyle(theme, fs) },
    series: [
      {
        type: showTraj ? 'line' : 'scatter',
        showSymbol: showPoints,
        symbolSize: 6,
        data: built.pts.map((p) => {
          const inside =
            (r0.x1 === undefined || p.x >= r0.x1) &&
            (r0.x2 === undefined || p.x <= r0.x2) &&
            (r0.y1 === undefined || p.y >= r0.y1) &&
            (r0.y2 === undefined || p.y <= r0.y2);
          return { value: [p.x, p.y], itemStyle: { color: inside ? theme.good : theme.warning } };
        }),
        markArea: {
          silent: true,
          data: built.customRegions
            .filter((rg) => rg.x1 !== undefined && rg.x2 !== undefined && rg.y1 !== undefined && rg.y2 !== undefined)
            .map((rg) => [
              { coord: [rg.x1, rg.y1], name: rg.label || 'Safe Zone', itemStyle: { color: hexAlpha(rg.color || theme.good, refOpacity), borderColor: rg.color || theme.good, borderWidth: 1, borderType: 'dashed' } },
              { coord: [rg.x2, rg.y2] },
            ]),
        },
      },
    ],
  };

  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)} theme={theme} ariaLabel="Operating envelope chart" />
      <Footnote theme={theme} items={[`${inBox}/${built.pts.length} points inside envelope (${Math.round((inBox / built.pts.length) * 100)}%)`]} height={FOOTNOTE_H} />
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 30. SPC control chart

export function SpcWidget({ options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const limitMode = optEnum(o, 'limit_mode', ['supplied', 'baseline_compute'] as const, 'supplied');
  const subgroupSize = optInt(o, 'subgroup_size', 5, 2, 25);
  const clOpt = optNumOrNull(o, 'center_line');
  const uclOpt = optNumOrNull(o, 'ucl');
  const lclOpt = optNumOrNull(o, 'lcl');
  const uslOpt = optNumOrNull(o, 'usl');
  const lslOpt = optNumOrNull(o, 'lsl');
  const decimals = decimalsOf(o);
  const fs = fontScale(size, theme);
  const s = data.series[0];

  const spc = useMemo(() => {
    if (!s || !isNumericSeries(s)) return null;
    return computeSPC(numericPoints(s.history?.points), { usl: uslOpt, lsl: lslOpt, subgroupSize, checkRules: true });
  }, [s, uslOpt, lslOpt, subgroupSize]);

  if (!s) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind one numeric quality characteristic' : null} />;
  if (!isNumericSeries(s)) return <BodyMessage theme={theme} tone="warning" text="Source must be numeric" />;
  if (!spc) return <BodyMessage theme={theme} text="Need at least 5 numeric points for SPC control limits" />;

  const cl = limitMode === 'supplied' && clOpt !== null ? clOpt : spc.mean;
  const ucl = limitMode === 'supplied' && uclOpt !== null ? uclOpt : spc.ucl;
  const lcl = limitMode === 'supplied' && lclOpt !== null ? lclOpt : spc.lcl;

  const violSet = new Set(spc.violations.map((v) => v.index));
  const markLines = [
    { yAxis: cl, lineStyle: { color: theme.good, type: 'solid', width: 1.4 }, label: { formatter: `CL ${formatValue(cl, { decimals })}`, color: theme.good } },
    { yAxis: ucl, lineStyle: { color: theme.bad, type: 'dashed', width: 1.3 }, label: { formatter: `UCL ${formatValue(ucl, { decimals })}`, color: theme.bad } },
    { yAxis: lcl, lineStyle: { color: theme.bad, type: 'dashed', width: 1.3 }, label: { formatter: `LCL ${formatValue(lcl, { decimals })}`, color: theme.bad } },
  ];

  const option: ChartOption = {
    grid: { left: 10, right: 16, top: 20, bottom: 20, containLabel: true },
    tooltip: { trigger: 'axis', ...tooltipBase(theme, fs) },
    xAxis: timeAxis(theme, fs, timeRange, size.width),
    yAxis: { type: 'value', scale: true, ...valueAxisStyle(theme, fs) },
    series: [
      {
        name: s.label,
        type: 'line',
        showSymbol: true,
        symbolSize: (_v: unknown, params: any) => (violSet.has(params.dataIndex) ? 8 : 4),
        lineStyle: { color: theme.accent, width: 1.7 },
        data: spc.points.map((pt, idx) => ({
          value: [pt.ts, pt.value],
          itemStyle: { color: violSet.has(idx) ? theme.bad : theme.accent },
        })),
        markLine: { silent: true, symbol: 'none', data: markLines },
      },
    ],
  };

  const notes = [
    `WE Violations: ${spc.violations.length}`,
    `CL ${formatValue(cl, { decimals })}`,
    `±3σ [${formatValue(lcl, { decimals })}, ${formatValue(ucl, { decimals })}]`,
    ...(spc.cpk !== null ? [`Cpk ${spc.cpk.toFixed(2)}`] : []),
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

  const fft = useMemo(() => {
    if (!s || !isNumericSeries(s)) return null;
    return computeFFT(numericPoints(s.history?.points), { size: fftSize, window: win, logScale: axisScale === 'log' });
  }, [s, fftSize, win, axisScale]);

  if (!s) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind uniform high-rate numeric series' : null} />;
  if (!isNumericSeries(s)) return <BodyMessage theme={theme} tone="warning" text="Source must be numeric" />;
  if (!fft || !fft.uniform || !fft.bins.length) {
    return <BodyMessage theme={theme} tone="warning" text={fft?.reason || 'Uniform cadence history required for FFT'} />;
  }

  const div = freqUnit === 'khz' ? 1000 : 1;
  const option: ChartOption = {
    grid: { left: 10, right: 12, top: 18, bottom: 22, containLabel: true },
    tooltip: { trigger: 'axis', ...tooltipBase(theme, fs) },
    xAxis: { type: 'category', data: fft.bins.map((b) => (b.freqHz / div).toFixed(2)), name: freqUnit.toUpperCase(), ...categoryAxisStyle(theme, fs) },
    yAxis: { type: 'value', name: axisScale === 'log' ? 'dB' : 'Amp', ...valueAxisStyle(theme, fs) },
    series: [
      {
        type: 'bar',
        data: fft.bins.map((b) => Number(b.magnitude.toFixed(4))),
        itemStyle: { color: theme.accent, borderRadius: [2, 2, 0, 0] },
        markPoint: showPeaks && fft.dominantPeaks.length
          ? {
              data: fft.dominantPeaks.map((pk) => ({
                name: 'Peak',
                coord: [(pk.freqHz / div).toFixed(2), Number(pk.magnitude.toFixed(4))],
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
      <Footnote theme={theme} items={[`Fs ≈ ${fft.sampleRateHz.toFixed(2)} Hz`, `Nyquist ${fft.nyquistHz.toFixed(2)} Hz`, `${win} window`]} height={FOOTNOTE_H} />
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
    const pts = numericPoints(s.history?.points);
    const vals = pts.map((p) => p.v).filter((v): v is number => v !== null);
    if (vals.length < minSamples) return { tooFew: true as const, count: vals.length };
    const bins = binHistogram(vals, binCount);
    const spc = computeSPC(pts, { usl: uslOpt, lsl: lslOpt, checkRules: false });
    const mean = spc?.mean ?? vals.reduce((a, b) => a + b, 0) / vals.length;
    const sigma = spc?.sigma || Math.sqrt(vals.reduce((a, v) => a + (v - mean) ** 2, 0) / vals.length) || 1;
    const normCurve = bins.map((b) => Number(normalPDF(b.center, mean, sigma).toFixed(5)));
    return { tooFew: false as const, bins, normCurve, spc, mean, sigma, count: vals.length };
  }, [s, binCount, minSamples, uslOpt, lslOpt]);

  if (!s) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind numeric quality characteristic' : null} />;
  if (!isNumericSeries(s)) return <BodyMessage theme={theme} tone="warning" text="Source must be numeric" />;
  if (!built || built.tooFew) return <BodyMessage theme={theme} text={`Need at least ${minSamples} samples (have ${built?.count ?? 0})`} />;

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
    ...(showIndices && built.spc?.cp !== null && built.spc?.cp !== undefined ? [`Cp=${built.spc.cp.toFixed(2)}`] : []),
    ...(showIndices && built.spc?.cpk !== null && built.spc?.cpk !== undefined ? [`Cpk=${built.spc.cpk.toFixed(2)}`] : []),
  ];

  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)} theme={theme} ariaLabel="Capability distribution chart" />
      <Footnote theme={theme} items={notes} height={FOOTNOTE_H} />
    </div>
  );
}
