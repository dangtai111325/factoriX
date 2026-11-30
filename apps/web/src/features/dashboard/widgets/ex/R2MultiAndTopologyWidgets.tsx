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
import { formatValue, isNumber, mapValue, thresholdColor, type ValueMode } from '../../format';
import { isNumericSeries, modeValue, numericPoints, pairByTime, timeFull, VALUE_MODES } from '../data';
import { EChart, tooltipBase, type ChartOption } from '../EChart';
import {
  BodyMessage,
  decimalsOf,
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
  optNumOrNull,
  optThresholds,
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

  const items = useMemo(() => {
    return data.series.filter(isNumericSeries).map((s) => {
      const mv = modeValue(s, valueMode, timeRange);
      const pts = numericPoints(s.history?.points).map((p) => p.v).filter((v): v is number => v !== null);
      const val = isNumber(mv.value) ? mv.value : 0;
      const hi = pts.length ? Math.max(...pts, val) : Math.max(100, Math.abs(val) * 1.25);
      return { name: s.label, val, max: norm === 'range' ? Math.max(1e-6, hi) : Math.max(100, val) };
    });
  }, [data.series, valueMode, timeRange, norm]);

  if (items.length < 3) return <BodyMessage theme={theme} text="At least 3 numeric sources required" hint={mode === 'edit' ? 'Bind 3–20 numeric sources' : null} />;

  const option: ChartOption = {
    tooltip: { ...tooltipBase(theme, fs) },
    radar: {
      shape,
      indicator: items.map((it) => ({ name: it.name, max: it.max })),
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
        data: [{ value: items.map((i) => i.val), name: 'Profile' }],
      },
    ],
  };

  return <EChart option={option} width={size.width} height={size.height} theme={theme} ariaLabel="Radar profile chart" />;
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

  const treeData = useMemo(() => {
    const groups = new Map<string, Array<{ name: string; value: number; itemStyle: { color: string } }>>();
    data.series.filter(isNumericSeries).forEach((s, idx) => {
      const mv = modeValue(s, weightMode, timeRange);
      const val = isNumber(mv.value) ? Math.max(0, mv.value) : 0;
      if (val === 0 && zeroPolicy === 'hide') return;
      const grp = s.resolved?.resource?.name || 'Signals';
      const arr = groups.get(grp) || [];
      arr.push({ name: s.label, value: Math.max(0.01, val), itemStyle: { color: seriesColor(s, idx, theme) } });
      groups.set(grp, arr);
    });
    const out = Array.from(groups.entries()).map(([name, children]) => ({
      name,
      children: sort === 'configured' ? children : children.sort((a, b) => (sort === 'asc' ? a.value - b.value : b.value - a.value)),
    }));
    return out;
  }, [data.series, weightMode, timeRange, zeroPolicy, sort, theme]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No sources" hint={mode === 'edit' ? 'Bind nonnegative numeric weights' : null} />;
  if (!treeData.length) return <BodyMessage theme={theme} text="No positive weights" />;

  const option: ChartOption = {
    tooltip: { ...tooltipBase(theme, fs) },
    series: [
      {
        type: 'treemap',
        roam: false,
        breadcrumb: { show: showBreadcrumb },
        label: { show: showLabels, formatter: '{b}' },
        upperLabel: { show: true, height: 22, color: theme.text },
        itemStyle: { borderColor: theme.surface, borderWidth: 2, gapWidth: 2 },
        data: treeData,
      },
    ],
  };

  return <EChart option={option} width={size.width} height={size.height} theme={theme} ariaLabel="Treemap hierarchy" />;
}

// ------------------------------------------------------------------------------------------ 21. Node topology graph

export function NodeGraphWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const layout = optEnum(o, 'layout', ['layered', 'force', 'manual'] as const, 'layered');
  const nodeLabel = optEnum(o, 'node_label', ['name', 'value', 'both'] as const, 'both');
  const showArrows = optBool(o, 'show_arrows', true);
  const zoom = optBool(o, 'zoom', true);
  const thresholds = useMemo(() => optThresholds(o), [o.thresholds]);
  const mappings = useMemo(() => optMappings(o), [o.mappings]);
  const decimals = decimalsOf(o);
  const fs = fontScale(size, theme);

  const built = useMemo(() => {
    const nodes: Array<Record<string, unknown>> = [];
    const links: Array<Record<string, unknown>> = [];
    const resources = new Map<string, string>();
    const count = Math.max(1, data.series.length);

    data.series.forEach((s, idx) => {
      const val = s.latest?.value;
      const m = mapValue(val, mappings as Mapping[]);
      const col = m?.color || (isNumber(val) ? thresholdColor(val, thresholds, seriesColor(s, idx, theme)) : seriesColor(s, idx, theme));
      const valStr = isNumber(val) ? formatValue(val, { decimals, unit: s.unit, showUnit: true }) : String(val ?? '—');
      const txt = nodeLabel === 'name' ? s.label : nodeLabel === 'value' ? valStr : `${s.label}\n${valStr}`;
      const nid = s.binding.id || `n${idx}`;

      const colIdx = idx % 3;
      const rowIdx = Math.floor(idx / 3);
      nodes.push({
        id: nid,
        name: txt,
        x: 120 + colIdx * 180,
        y: 80 + rowIdx * 100,
        symbolSize: 36,
        itemStyle: { color: col, borderColor: theme.surface, borderWidth: 2 },
        label: { show: true, position: 'bottom', color: theme.text, fontSize: 10.5 },
      });

      const rid = s.resolved?.resource?.id;
      if (rid && s.resolved?.resource?.name) {
        const resNodeId = `res:${rid}`;
        if (!resources.has(rid)) {
          resources.set(rid, resNodeId);
          nodes.push({
            id: resNodeId,
            name: s.resolved.resource.name,
            x: 120 + (resources.size - 1) * 200,
            y: 20,
            symbol: 'roundRect',
            symbolSize: [110, 28],
            itemStyle: { color: theme.surface_alt, borderColor: theme.accent, borderWidth: 1.5 },
            label: { show: true, color: theme.text, fontSize: 11, fontWeight: 600 },
          });
        }
        links.push({ source: resNodeId, target: nid });
      } else if (idx > 0 && count > 1) {
        links.push({ source: data.series[idx - 1].binding.id || `n${idx - 1}`, target: nid });
      }
    });
    return { nodes, links };
  }, [data.series, mappings, thresholds, theme, decimals, nodeLabel]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No topology nodes" hint={mode === 'edit' ? 'Bind sources to build live resource topology' : null} />;

  const option: ChartOption = {
    tooltip: { ...tooltipBase(theme, fs) },
    series: [
      {
        type: 'graph',
        layout: layout === 'force' ? 'force' : 'none',
        roam: zoom,
        force: layout === 'force' ? { repulsion: 260, edgeLength: 90 } : undefined,
        edgeSymbol: showArrows ? ['none', 'arrow'] : ['none', 'none'],
        edgeSymbolSize: [4, 8],
        data: built.nodes,
        links: built.links,
        lineStyle: { color: theme.chart_axis, width: 1.5, curveness: 0.12 },
      },
    ],
  };

  return <EChart option={option} width={size.width} height={size.height} theme={theme} ariaLabel="Node topology graph" />;
}

// ------------------------------------------------------------------------------------------ 22. Spatial overlay heatmap

export function SpatialHeatmapWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const renderMode = optEnum(o, 'render_mode', ['points', 'cells'] as const, 'points');
  const pointSize = optInt(o, 'point_size', 14, 2, 40);
  const colorScale = optEnum(o, 'color_scale', ['sequential', 'diverging'] as const, 'sequential');
  const colorMin = optNumOrNull(o, 'color_min');
  const colorMax = optNumOrNull(o, 'color_max');
  const showLabels = optBool(o, 'show_labels', true);
  const decimals = decimalsOf(o);
  const fs = fontScale(size, theme);

  const items = useMemo(() => {
    const nums = data.series.filter(isNumericSeries);
    const n = Math.max(1, nums.length);
    const cols = Math.ceil(Math.sqrt(n));
    const rows = Math.ceil(n / cols);
    return nums.map((s, idx) => {
      const c = idx % cols;
      const r = Math.floor(idx / cols);
      const x = ((c + 0.5) / cols) * 100;
      const y = 100 - ((r + 0.5) / rows) * 100;
      const val = isNumber(s.latest?.value) ? s.latest!.value : null;
      return { label: s.label, x, y, val, unit: s.unit || '' };
    });
  }, [data.series]);

  if (!items.length) return <BodyMessage theme={theme} text="No spatial markers" hint={mode === 'edit' ? 'Bind numeric sensor sources' : null} />;

  const vals = items.map((i) => i.val).filter(isNumber);
  const vMin = colorMin ?? (vals.length ? Math.min(...vals) : 0);
  const vMax = colorMax ?? (vals.length ? Math.max(...vals) : 100);

  const option: ChartOption = {
    grid: { left: 16, right: 16, top: 16, bottom: 16 },
    tooltip: {
      trigger: 'item',
      ...tooltipBase(theme, fs),
      formatter: (p: any) => {
        const it = items[p.dataIndex];
        return it ? `<b>${it.label}</b><br/>${formatValue(it.val, { decimals, unit: it.unit, showUnit: true })}` : '';
      },
    },
    xAxis: { type: 'value', min: 0, max: 100, show: false },
    yAxis: { type: 'value', min: 0, max: 100, show: false },
    visualMap: {
      min: vMin,
      max: Math.max(vMin + 1e-6, vMax),
      dimension: 2,
      show: false,
      inRange: { color: colorScale === 'diverging' ? ['#2563EB', '#F8FAFC', '#DC2626'] : [theme.good, theme.warning, theme.bad] },
    },
    series: [
      {
        type: 'scatter',
        symbol: renderMode === 'cells' ? 'roundRect' : 'circle',
        symbolSize: pointSize * 1.4,
        data: items.map((it) => [it.x, it.y, it.val ?? vMin]),
        label: {
          show: showLabels,
          position: 'top',
          color: theme.text,
          fontSize: 10.5,
          formatter: (p: any) => {
            const it = items[p.dataIndex];
            return it ? `${it.label}: ${formatValue(it.val, { decimals })}` : '';
          },
        },
      },
    ],
  };

  return <EChart option={option} width={size.width} height={size.height} theme={theme} ariaLabel="Spatial overlay map" />;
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
