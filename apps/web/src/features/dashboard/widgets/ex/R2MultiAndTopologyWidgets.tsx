/**
 * R2 Multidimensional, Hierarchy, Topology & Event Audit widgets:
 * - radar
 * - parallel
 * - treemap
 * - node_graph
 * - spatial_heatmap
 * - event_log
 */
import React, { useMemo } from 'react';
import type { Mapping, WidgetRendererProps } from '../../types';
import { formatValue, mapValue, type ValueMode } from '../../format';
import { isNumericSeries, numericPoints, pairByTime, timeFull, uniqueLabels, VALUE_MODES } from '../data';
import { markerReadings, PositionedMarkers } from '../PositionedMarkers';
import { byResource, contributions, radarProfile } from '../contributions';
import { EChart, tooltipBase, type ChartOption } from '../EChart';
import {
  BodyMessage,
  fontScale,
  FOOTNOTE_H,
  Footnote,
  hexAlpha,
  MONO,
  optBool,
  optEnum,
  optInt,
  optMappings,
  optNum,
  seriesColor,
  TABULAR,
} from '../shared';

// ------------------------------------------------------------------------------------------ 18. Radar profile

export function RadarWidget({ options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const norm = optEnum(o, 'normalization', ['range', 'none'] as const, 'range');
  const shape = optEnum(o, 'shape', ['polygon', 'circle'] as const, 'polygon');
  const fillOpacity = optNum(o, 'fill_opacity', 0.15, 0, 0.8);
  const showPoints = optBool(o, 'show_points', true);
  const showAxisLabels = optBool(o, 'show_axis_labels', true);
  const valueMode = optEnum<ValueMode>(o, 'value_mode', VALUE_MODES, 'latest');
  const fs = fontScale(size, theme);

  const { axes, missing, useRanges } = useMemo(
    () => radarProfile(data.series, valueMode, timeRange, norm === 'range'),
    [data.series, valueMode, timeRange, norm],
  );

  if (data.series.length < 3) return <BodyMessage theme={theme} text="At least 3 numeric sources required" hint={mode === 'edit' ? 'Bind 3–20 numeric sources' : null} />;
  if (missing.length) return <BodyMessage theme={theme} text="Incomplete radar profile"
    hint={`Check quality, history or missing data for ${missing.join(', ')}`} />;

  const option: ChartOption = {
    tooltip: { ...tooltipBase(theme, fs) },
    radar: {
      shape,
      indicator: axes.map(({ name, min, max, unit }) => ({ name: unit ? name + ' · ' + unit : name, min, max })),
      axisName: { show: showAxisLabels, color: theme.text_muted, fontSize: 10.5 },
      splitLine: { lineStyle: { color: theme.chart_grid } },
      splitArea: { areaStyle: { color: [hexAlpha(theme.surface_alt, 0.5), 'transparent'] } },
      axisLine: { lineStyle: { color: theme.chart_axis } },
    },
    series: [
      {
        type: 'radar',
        symbol: showPoints ? 'circle' : 'none',
        symbolSize: 5,
        areaStyle: { color: hexAlpha(theme.accent, fillOpacity) },
        lineStyle: { color: theme.accent, width: 2 },
        itemStyle: { color: theme.accent },
        data: [{ value: axes.map(a => a.value), name: 'Profile' }],
      },
    ],
  };

  return <>
    <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)}
      theme={theme} ariaLabel="Radar profile chart" />
    <Footnote theme={theme} height={FOOTNOTE_H} items={[
      useRanges ? 'Each axis spans zero and observed values' : norm === 'range' ? 'Shared scale · per-axis ranges unavailable' : 'Shared scale',
      ...axes.map(a => `${a.name} · ${formatValue(a.value, { unit: a.unit })} · scale ${formatValue(a.min)} to ${formatValue(a.max)}`),
    ]} />
  </>;
}

// ------------------------------------------------------------------------------------------ 19. Parallel coordinates

export function ParallelWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const lineOpacity = optNum(o, 'line_opacity', 0.35, 0.05, 1.0);
  const brush = optBool(o, 'brush', true);
  const maxRows = optInt(o, 'max_rows', 500, 10, 1000);
  const tol = optInt(o, 'pair_tolerance_ms', 1000, 0, 600000);
  const fs = fontScale(size, theme);

  const numSeries = useMemo(() => data.series.filter(isNumericSeries).slice(0, 12), [data.series]);

  const rows = useMemo(() => {
    if (numSeries.length < 3) return [];
    const basePts = numericPoints(numSeries[0].history?.points).filter((p) => p.v !== null);
    const syncedOther = numSeries.slice(1).map((s) => pairByTime(basePts, numericPoints(s.history?.points), tol));
    // Build timestamp -> values aligned with base
    const aligned: number[][] = [];
    for (let i = 0; i < basePts.length && aligned.length < maxRows; i++) {
      const tx = basePts[i].t;
      const vec: number[] = [basePts[i].v!];
      let ok = true;
      for (const r of syncedOther) {
        const hit = r.pairs.find((pr) => pr.tx === tx);
        if (!hit) {
          ok = false;
          break;
        }
        vec.push(hit.y);
      }
      if (ok) aligned.push(vec);
    }
    return aligned;
  }, [numSeries, tol, maxRows]);

  if (numSeries.length < 3) return <BodyMessage theme={theme} text="Need 3–12 numeric sources" hint={mode === 'edit' ? 'Bind 3–12 numeric sources with history' : null} />;
  if (!rows.length) return <BodyMessage theme={theme} text="No timestamp-aligned samples within tolerance" />;

  const option: ChartOption = {
    tooltip: { ...tooltipBase(theme, fs) },
    parallelAxis: numSeries.map((s, idx) => ({ dim: idx, name: s.label, nameTextStyle: { color: theme.text_muted, fontSize: 10.5 }, axisLabel: { color: theme.text_muted, fontSize: 10 } })),
    parallel: {
      left: 36,
      right: 36,
      top: 34,
      bottom: 18,
      parallelAxisDefault: { areaSelectStyle: brush ? { borderWidth: 1, color: hexAlpha(theme.accent, 0.15) } : { width: 0 } },
    },
    series: [{ type: 'parallel', lineStyle: { width: 1.4, opacity: lineOpacity, color: theme.accent }, data: rows }],
  };

  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)} theme={theme} ariaLabel="Parallel coordinates chart" />
      <Footnote theme={theme} items={[`${rows.length} aligned trajectories`, `${numSeries.length} dimensions`]} height={FOOTNOTE_H} />
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 20. Treemap hierarchy

export function TreemapWidget({ options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const weightMode = optEnum(o, 'weight_mode', ['latest', 'sum', 'avg', 'count'] as const, 'latest');
  const sort = optEnum(o, 'sort', ['asc', 'desc', 'configured'] as const, 'desc');
  const showLabels = optBool(o, 'show_labels', true);
  const showBreadcrumb = optBool(o, 'show_breadcrumb', true);
  const zeroPolicy = optEnum(o, 'zero_policy', ['hide', 'list'] as const, 'hide');
  const fs = fontScale(size, theme);

  const layout = optEnum(o, 'layout', ['treemap', 'sunburst'] as const, 'treemap');
  const depth = optInt(o, 'levels', 3, 1, 6);
  const weights = useMemo(
    () => contributions(data.series, weightMode, timeRange, zeroPolicy === 'list'),
    [data.series, weightMode, timeRange, zeroPolicy],
  );
  if (!data.series.length) return <BodyMessage theme={theme} text="No sources" hint={mode === 'edit' ? 'Bind nonnegative numeric weights' : null} />;
  if (weights.error) return <BodyMessage theme={theme} text={weights.error} hint={weights.notes.join(' · ')} />;

  const { entries, total, unit, notes } = weights;
  const treeData = byResource(entries).map(({ label, value, members }) => ({
    name: label, value,
    children: depth === 1 ? undefined : members.map(e => ({
      name: e.label, value: e.value, itemStyle: { color: seriesColor(e.source, e.index, theme) },
    })),
  }));
  const option: ChartOption = {
    tooltip: { ...tooltipBase(theme, fs) },
    series: [
      {
        type: layout,
        sort: sort === 'configured' ? null : sort,
        ...(layout === 'treemap' ? {
          roam: false,
          breadcrumb: { show: showBreadcrumb },
          nodeClick: showBreadcrumb ? 'zoomToNode' : false,
          upperLabel: { show: showLabels, height: 22, color: theme.text },
          visibleMin: 0,
        } : { nodeClick: 'rootToNode' }),
        label: { show: showLabels, formatter: '{b}' },
        itemStyle: { borderColor: theme.surface, borderWidth: 2, gapWidth: 2 },
        data: treeData,
      },
    ],
  };

  return <>
    <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)}
      theme={theme} ariaLabel={layout === 'sunburst' ? 'Sunburst hierarchy' : 'Treemap hierarchy'} />
    <Footnote theme={theme} height={FOOTNOTE_H} items={[
      ...notes, depth === 1 ? 'By resource' : 'By resource and signal',
      `${entries.length} of ${data.series.length} signals · ${weightMode}`, `Total ${formatValue(total, { unit })}`,
    ]} />
  </>;
}

// ------------------------------------------------------------------------------------------ 21. Node topology graph

export function NodeGraphWidget(props: WidgetRendererProps) {
  const { options: o, data, theme, size } = props;
  const layout = optEnum(o, 'layout', ['layered', 'force', 'manual'] as const, 'layered');
  const nodeLabel = optEnum(o, 'node_label', ['name', 'value', 'both'] as const, 'both');
  const showArrows = optBool(o, 'show_arrows', true);
  const zoom = optBool(o, 'zoom', true);
  const fs = fontScale(size, theme);
  if (layout === 'manual') return <PositionedMarkers {...props} kind="node_graph" />;
  if (!data.series.length) return <BodyMessage theme={theme} text="No topology nodes" hint="Bind sources to see resource membership" />;

  const readings = markerReadings(props, 'node_graph');
  const nodes: Array<Record<string, unknown>> = [];
  const links: { source: string; target: string }[] = [];
  const groups = Array.from(new Set(readings.map(r => r.group).filter(Boolean)));
  const names = uniqueLabels(groups.map(g => readings.find(r => r.group === g)?.resource || 'Resource'));
  const columns = Math.ceil(Math.sqrt(readings.length * 1.5));
  const xmax = Math.max(1, columns - 1) * 170;
  names.forEach((name, i) => {
    nodes.push({
      id: 'resource:' + i, name, x: groups.length === 1 ? xmax / 2 : xmax * i / (groups.length - 1), y: 0,
      symbol: 'roundRect', symbolSize: [110, 28],
      itemStyle: { color: theme.surface_alt, borderColor: theme.accent, borderWidth: 1.5 },
      label: { show: true, color: theme.text, fontSize: 11, fontWeight: 600, width: 104, overflow: 'truncate' },
    });
  });
  readings.forEach((r, i) => {
    const id = 'signal:' + i;
    const name = nodeLabel === 'name' ? r.name : nodeLabel === 'value' ? r.text : r.name + '\n' + r.text;
    nodes.push({
      id, name, x: (i % columns) * 170, y: 100 + Math.floor(i / columns) * 100, symbolSize: 28,
      itemStyle: { color: r.color, borderColor: theme.surface, borderWidth: 2 },
      label: { show: true, position: 'bottom', color: theme.text, fontSize: 10.5 },
    });
    if (r.group) links.push({ source: 'resource:' + groups.indexOf(r.group), target: id });
  });
  const option: ChartOption = {
    tooltip: { ...tooltipBase(theme, fs) },
    series: [{
      type: 'graph',
      layout: layout === 'force' ? 'force' : 'none',
      roam: zoom,
      force: layout === 'force' ? { repulsion: 260, edgeLength: 90 } : undefined,
      edgeSymbol: showArrows ? ['none', 'arrow'] : ['none', 'none'],
      edgeSymbolSize: [4, 8],
      data: nodes, links,
      labelLayout: { hideOverlap: true },
      lineStyle: { color: theme.chart_axis, width: 1.5, curveness: 0.12 },
    }],
  };
  return <>
    <EChart option={option} width={size.width} height={Math.max(40, size.height - FOOTNOTE_H)}
      theme={theme} ariaLabel="Resource membership graph" />
    <Footnote theme={theme} height={FOOTNOTE_H} items={[
      'Resource membership · automatic layout', `${readings.length - links.length} unassigned`, ...readings.map(r => r.detail),
    ]} />
  </>;
}

// ------------------------------------------------------------------------------------------ 22. Spatial overlay heatmap

export function SpatialHeatmapWidget(props: WidgetRendererProps) {
  return <PositionedMarkers {...props} kind="spatial_heatmap" />;
}

// ------------------------------------------------------------------------------------------ 23. Event & quality log

interface LogEventRow {
  ts: number;
  source: string;
  event: string;
  severity: 'info' | 'warning' | 'bad';
  detail: string;
}

export function EventLogWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const pageSize = optInt(o, 'page_size', 25, 10, 200);
  const order = optEnum(o, 'order', ['newest', 'oldest'] as const, 'newest');
  const mappings = useMemo(() => optMappings(o), [o.mappings]);

  const rows = useMemo(() => {
    const out: LogEventRow[] = [];
    for (const s of data.series) {
      const pts = s.history?.points || [];
      let prevQ: string | null = null;
      let prevT: number | null = null;
      for (const p of pts) {
        const q = (p.q || 'UNKNOWN').toUpperCase();
        if (prevQ !== null && q !== prevQ) {
          out.push({
            ts: p.t,
            source: s.label,
            event: `Quality ${prevQ} → ${q}`,
            severity: q === 'BAD' ? 'bad' : q === 'UNCERTAIN' ? 'warning' : 'info',
            detail: `Value: ${formatValue(p.v, { unit: s.unit, showUnit: true })}`,
          });
        }
        if (prevT !== null && p.t - prevT > 300_000) {
          out.push({
            ts: p.t,
            source: s.label,
            event: 'Sampling gap detected',
            severity: 'warning',
            detail: `${Math.round((p.t - prevT) / 1000)}s without samples`,
          });
        }
        const map = mapValue(p.v, mappings as Mapping[]);
        if (map && map.label) {
          out.push({
            ts: p.t,
            source: s.label,
            event: map.label,
            severity: map.color === theme.bad ? 'bad' : map.color === theme.warning ? 'warning' : 'info',
            detail: String(p.v ?? ''),
          });
        }
        prevQ = q;
        prevT = p.t;
      }
      if (s.latest && (s.latest.state === 'bad' || s.latest.state === 'stale')) {
        out.push({
          ts: s.latest.ts ?? Date.now(),
          source: s.label,
          event: `Current state: ${s.latest.state.toUpperCase()}`,
          severity: s.latest.state === 'bad' ? 'bad' : 'warning',
          detail: formatValue(s.latest.value, { unit: s.unit, showUnit: true }),
        });
      }
    }
    out.sort((a, b) => (order === 'newest' ? b.ts - a.ts : a.ts - b.ts));
    return out.slice(0, pageSize);
  }, [data.series, mappings, order, pageSize, theme.bad, theme.warning]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No sources" hint={mode === 'edit' ? 'Bind sources to audit quality & state transitions' : null} />;
  if (!rows.length) return <BodyMessage theme={theme} text="No quality transitions or gaps recorded in window" />;

  return (
    <div style={{ width: size.width, height: size.height, overflow: 'auto' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12, ...TABULAR }}>
        <thead>
          <tr style={{ borderBottom: `1px solid ${theme.border}`, background: theme.surface_alt }}>
            <th style={{ textAlign: 'left', padding: '5px 8px', color: theme.text_muted, fontWeight: 600 }}>Time</th>
            <th style={{ textAlign: 'left', padding: '5px 8px', color: theme.text_muted, fontWeight: 600 }}>Source</th>
            <th style={{ textAlign: 'left', padding: '5px 8px', color: theme.text_muted, fontWeight: 600 }}>Event</th>
            <th style={{ textAlign: 'left', padding: '5px 8px', color: theme.text_muted, fontWeight: 600 }}>Detail</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, idx) => {
            const badgeBg = r.severity === 'bad' ? hexAlpha(theme.bad, 0.14) : r.severity === 'warning' ? hexAlpha(theme.warning, 0.18) : hexAlpha(theme.accent, 0.12);
            const badgeFg = r.severity === 'bad' ? theme.bad : r.severity === 'warning' ? theme.warning : theme.accent;
            return (
              <tr key={idx} style={{ borderBottom: `1px solid ${theme.chart_grid}` }}>
                <td style={{ padding: '5px 8px', color: theme.text_muted, fontFamily: MONO, whiteSpace: 'nowrap' }}>{timeFull(r.ts)}</td>
                <td style={{ padding: '5px 8px', fontWeight: 600, color: theme.text }}>{r.source}</td>
                <td style={{ padding: '5px 8px' }}>
                  <span style={{ padding: '1px 6px', borderRadius: 99, fontSize: 11, fontWeight: 600, background: badgeBg, color: badgeFg }}>{r.event}</span>
                </td>
                <td style={{ padding: '5px 8px', color: theme.text_muted }}>{r.detail}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
