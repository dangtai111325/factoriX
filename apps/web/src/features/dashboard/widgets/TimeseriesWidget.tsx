/**
 * Time series chart body (ECharts).
 *
 * - One series per binding, binding color (fallback theme palette). Numeric points only: non-numeric
 *   values become holes; a binding whose data is boolean/string is skipped with a note (State timeline).
 * - Gaps are never connected: a null is inserted when two points are further apart than 2 × bucket_ms
 *   (bucketed history) or 3 × the median interval (`data.withGaps`), and `connectNulls` is off.
 * - Y axes by unit (`split_axes_by_unit`): first unit left, second right; further units go to the axis
 *   whose value magnitude is nearest and a note says so. Without splitting, mixed units are noted.
 *   `y_min`/`y_max` fix the primary (left) axis.
 * - Variants line/area/step/bar, `smooth` (line/area only), `show_points`, `stack` (per axis), legend
 *   position + values (last / min-max-avg from the points), thresholds as dashed markLines.
 * - `quality_marks`: BAD/UNCERTAIN points get triangle marks. Tooltip: time, value + unit, quality.
 * - `zoom`: inside zoom (Ctrl + wheel, drag to pan; slider when tall enough) + a "Reset zoom" button;
 *   zoom survives live frames (replaceMerge by id).
 * - X axis = props.timeRange. Footer: downsampled/truncated/server notes/axis notes.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import type { ThemeTokens, WidgetRendererProps } from '../types';
import { edgeDisplayName, formatValue, isNumber } from '../format';
import { useOptionalRuntime } from '../runtime/RuntimeProvider';
import { measuredAt, visibleCursor } from '../runtime/trend';
import { formatDuration, historyNotes, isNumericSeries, numericPoints, seriesLegendCaptions, seriesLegendLabels, seriesProvenance, stats, timeFull, timeTick, uniqueNotes, unitOf, withGaps } from './data';
import { bucketBounds, previousPeriod, type Bounds, type Comparison } from './comparison';
import { dotHtml, EChart, esc, timeAxis, tooltipBase, valueAxisStyle, type ChartOption, type EChartsInstance } from './EChart';
import { BodyMessage, clamp, decimalsOf, fontScale, FOOTNOTE_H, Footnote, hexAlpha, optBool, optEnum, optInt, optNum, optNumOrNull, optStr, optThresholds, seriesColor } from './shared';

import type { TimeSyncState } from '../runtime/timeSync';

const REPLACE = ['series', 'yAxis', 'legend', 'dataZoom', 'grid', 'tooltip'];
const IDLE_SYNC_SNAP: TimeSyncState = { hoverTs: null, sourceWidgetId: null, cursorA: null, cursorB: null, playbackTs: null };
const NOOP_SUBSCRIBE = () => () => {};
const GET_IDLE_SYNC_SNAP = () => IDLE_SYNC_SNAP;

interface Prepared {
  id: string;
  name: string;
  caption: string;
  color: string;
  unit: string;
  axis: number;
  data: Array<[number, number | null]>;
  qs: Array<string | null>;
  marks: Array<{ t: number; v: number; q: string }>;
  st: ReturnType<typeof stats>;
  magnitude: number | null;
  previous: Comparison['line'];
  bounds: Bounds[];
}

function magnitudeOf(st: ReturnType<typeof stats>): number | null {
  if (st.max === null || st.min === null) return null;
  const m = Math.max(Math.abs(st.max), Math.abs(st.min));
  return m > 0 ? Math.log10(m) : 0;
}

export function TimeseriesWidget({ widget, options: o, data, theme, size, timeRange, mode }: WidgetRendererProps) {
  const variant = optEnum(o, 'variant', ['line', 'area', 'step', 'bar'] as const, 'line');
  const smooth = optBool(o, 'smooth', false);
  const showPoints = optBool(o, 'show_points', false);
  const stackRequested = optBool(o, 'stack', false);
  const legendPos = optEnum(o, 'legend', ['top', 'bottom', 'right', 'hidden'] as const, 'bottom');
  const legendValues = optEnum(o, 'legend_values', ['none', 'last', 'minmaxavg'] as const, 'none');
  const yMin = optNumOrNull(o, 'y_min');
  const yMax = optNumOrNull(o, 'y_max');
  const split = optBool(o, 'split_axes_by_unit', true);
  const paneMode = optEnum(o, 'pane_mode', ['combined', 'by_unit', 'by_series'] as const, 'combined');
  const lineWidth = optInt(o, 'line_width', 2, 1, 5);
  const areaOpacity = optNum(o, 'area_opacity', 0.2, 0, 1);
  const envelope = optEnum(o, 'envelope', ['off', 'bucket_minmax'] as const, 'off');
  const compareRange = optEnum(o, 'compare_range', ['none', 'previous_equal'] as const, 'none');
  // A stacked ordinate is cumulative. It cannot be compared to one source's
  // own historical sample or min/max interval.
  const stack = stackRequested && compareRange === 'none' && envelope === 'off';
  const playback = optBool(o, 'playback', false);
  const playbackSpeed = optEnum(o, 'playback_speed', ['0.5x', '1x', '2x', '5x', '10x'] as const, '1x');
  const cursorGroup = optStr(o, 'cursor_group', '').trim();
  const thresholds = useMemo(() => optThresholds(o), [o.thresholds]);
  const qualityMarks = optBool(o, 'quality_marks', true);
  const zoom = optBool(o, 'zoom', true);
  const decimals = decimalsOf(o);
  const fs = fontScale(size, theme);

  const runtime = useOptionalRuntime();
  const timeSync = runtime?.timeSync;
  const syncEnabled = cursorGroup.length > 0 && Boolean(timeSync);
  const syncSubscribe = syncEnabled && timeSync ? timeSync.subscribe : NOOP_SUBSCRIBE;
  const syncGetSnapshot = syncEnabled && timeSync ? timeSync.getSnapshot : GET_IDLE_SYNC_SNAP;
  const pinned = useSyncExternalStore(syncSubscribe, syncGetSnapshot);
  const syncSnap = useMemo(() => ({
    ...pinned, cursorA: visibleCursor(pinned.cursorA, timeRange), cursorB: visibleCursor(pinned.cursorB, timeRange),
  }), [pinned, timeRange.start, timeRange.end]);

  const [playing, setPlaying] = useState(false);
  const [playRatio, setPlayRatio] = useState(1);

  useEffect(() => {
    if (!playback || !playing) return;
    const mult = parseFloat(playbackSpeed) || 1;
    const id = window.setInterval(() => {
      setPlayRatio((r) => (r >= 1 ? 0 : Math.min(1, r + 0.02 * mult)));
    }, 120);
    return () => window.clearInterval(id);
  }, [playback, playing, playbackSpeed]);

  const effectiveEnd = playback && playRatio < 1 ? timeRange.start + (timeRange.end - timeRange.start) * Math.max(0.02, playRatio) : timeRange.end;
  const chartRef = useRef<EChartsInstance | null>(null);
  const [zoomed, setZoomed] = useState(false);

  const prepared = useMemo(() => {
    const notes: string[] = [];
    const list: Prepared[] = [];
    const legendNames = seriesLegendLabels(data.series);
    const captions = seriesLegendCaptions(data.series);
    data.series.forEach((s, i) => {
      const legend = legendNames[i] || s.label;
      if (s.error) {
        notes.push(`${legend}: ${s.error.message}`);
        return;
      }
      if (!isNumericSeries(s)) {
        notes.push(`${legend} is not numeric (use a State timeline)`);
        return;
      }
      const prov = seriesProvenance(s);
      if (prov.mirror) {
        const origin = prov.originLabel ? ` of ${edgeDisplayName(prov.originLabel)}` : '';
        const link = prov.linkStatus ? ` · link ${prov.linkStatus}` : '';
        notes.push(`Read-only mirror${origin}${link}`);
      }
      notes.push(...historyNotes(s.history, data.series.length > 1 ? legend : undefined));
      const allPts = numericPoints(s.history?.points);
      const pts = playback && playRatio < 1
        ? allPts.filter(p => p.t <= effectiveEnd && (!p.bucket || (isNumber(p.bucket.lastTs) && p.bucket.lastTs <= effectiveEnd)))
        : allPts;
      const { data: d, qs } = withGaps(pts, s.history?.bucket_ms);
      const marks: Prepared['marks'] = [];
      for (const p of pts) {
        const q = (p.q || '').toUpperCase();
        if (p.v !== null && (q === 'BAD' || q === 'UNCERTAIN')) marks.push({ t: p.t, v: p.v, q });
      }
      const st = stats(pts);
      const comparison = compareRange === 'previous_equal' && st.count > 0
        ? previousPeriod(s.previous, timeRange, effectiveEnd) : null;
      if (comparison?.note) notes.push(`${legend}: ${comparison.note}`);
      const bounds = envelope === 'bucket_minmax' ? bucketBounds(pts, { start: timeRange.start, end: effectiveEnd }) : [];
      if (envelope === 'bucket_minmax' && st.count > 0 && !bounds.length) {
        notes.push(`${legend}: no bucket bounds · use auto resolution over a longer range`);
      }
      list.push({
        previous: comparison?.line ?? null,
        bounds,
        id: s.binding?.id || `s${i}`,
        name: legend,
        caption: captions[i] || legend,
        color: seriesColor(s, i, theme),
        unit: unitOf(s) || '',
        axis: 0,
        data: d,
        qs,
        marks,
        st,
        magnitude: magnitudeOf(st),
      });
    });

    let paneCount = 1;
    let axisUnits: string[][] = [[list[0]?.unit ?? '']];
    if (paneMode === 'by_series' && list.length > 1) {
      paneCount = Math.min(4, list.length);
      list.forEach((p, idx) => {
        p.axis = idx % paneCount;
      });
      axisUnits = Array.from({ length: paneCount }, (_, idx) => [list[idx]?.unit ?? '']);
    } else if (paneMode === 'by_unit') {
      const units = Array.from(new Set(list.map((p) => p.unit)));
      paneCount = Math.max(1, Math.min(4, units.length));
      axisUnits = Array.from({ length: paneCount }, (_, idx) => [units[idx] ?? '']);
      for (const p of list) {
        const ui = units.indexOf(p.unit);
        p.axis = ui >= 0 ? Math.min(paneCount - 1, ui) : 0;
      }
    } else {
      const units = Array.from(new Set(list.map((p) => p.unit)));
      axisUnits = [[units[0] ?? '']];
      if (split && units.length > 1) {
        axisUnits.push([units[1]]);
        const mag = (u: string) => {
          const ms = list.filter((p) => p.unit === u).map((p) => p.magnitude).filter(isNumber);
          return ms.length ? ms.reduce((a, b) => a + b, 0) / ms.length : null;
        };
        const m0 = mag(units[0]);
        const m1 = mag(units[1]);
        for (const u of units.slice(2)) {
          const mu = mag(u);
          const ax = mu === null || m0 === null || m1 === null ? 0 : Math.abs(mu - m0) <= Math.abs(mu - m1) ? 0 : 1;
          axisUnits[ax].push(u);
        }
        for (const p of list) p.axis = axisUnits[1].includes(p.unit) ? 1 : 0;
      } else {
        axisUnits[0] = units;
      }
    }

    const marked = list.reduce((a, p) => a + p.marks.length, 0);
    if (qualityMarks && marked) notes.push(`${marked} BAD/UNCERTAIN point${marked > 1 ? 's' : ''} marked`);
    if (stackRequested && !stack) notes.push('Stacking paused to show individual values');
    if (list.some(p => p.previous)) notes.unshift('Dashed · previous equal period, original time on hover');
    const boundCount = list.reduce((n, p) => n + p.bounds.length, 0);
    if (boundCount > 6000) {
      for (const p of list) p.bounds = [];
      notes.push('Over 6,000 min/max intervals · reduce max points or series to show bounds');
    } else if (boundCount > 0) notes.push('Shaded · bucket min/max over observed times');
    return { list, axisUnits, paneCount, notes: uniqueNotes(notes) };
  }, [data.series, split, paneMode, theme, qualityMarks, envelope, compareRange, playback, playRatio, effectiveEnd, timeRange.start, timeRange.end, stack, stackRequested]);

  const { list, axisUnits, paneCount, notes } = prepared;
  const totalPoints = list.reduce((a, p) => a + p.st.count, 0);
  const W = size.width;
  const H = size.height;
  const hasCursors = syncEnabled && (syncSnap.cursorA !== null || syncSnap.cursorB !== null);
  const toolbarH = (playback && H >= 140 ? 28 : 0) + (hasCursors && H >= 130 ? 24 : 0);
  const comparing = compareRange === 'previous_equal' || envelope === 'bucket_minmax';
  const showFooter = notes.length > 0 && H >= (comparing ? 72 : 120);
  const chartH = Math.max(40, H - (showFooter ? FOOTNOTE_H : 0) - toolbarH);
  const showLegend = legendPos !== 'hidden' && list.length > 0 && H >= 120 && W >= 180;
  const slider = zoom && paneCount === 1 && chartH >= 260;

  const option = useMemo<ChartOption>(() => {
    const span = timeRange.end - timeRange.start;
    const fsAxis = fs;
    const fmt = (v: number | null) => formatValue(v, { decimals, unit: null, showUnit: false });
    const legendText = (p: Prepared) => {
      if (legendValues === 'last') return `${fmt(p.st.last)}`;
      if (legendValues === 'minmaxavg') return `min ${fmt(p.st.min)} · max ${fmt(p.st.max)} · avg ${fmt(p.st.avg)}`;
      return '';
    };
    const byName = new Map(list.map((p) => [p.name, p]));
    const rightLegendW = clamp(W * 0.3, 90, legendValues === 'minmaxavg' ? 240 : 170);
    const legend: ChartOption | undefined = showLegend
      ? {
          id: 'lg',
          type: 'scroll',
          data: list.map((p) => p.name),
          icon: 'roundRect',
          itemWidth: 12,
          itemHeight: 4,
          itemGap: 12,
          pageIconColor: theme.text_muted,
          pageIconInactiveColor: theme.border,
          pageTextStyle: { color: theme.text_muted },
          textStyle: {
            color: theme.text,
            fontSize: Math.round(11 * fsAxis),
            rich: { v: { color: theme.text_muted, fontSize: Math.round(10.5 * fsAxis), padding: [0, 0, 0, 4] } },
            ...(legendPos === 'right' ? { width: rightLegendW - 30, overflow: 'truncate' } : null),
          },
          formatter: (name: string) => {
            const p = byName.get(name);
            const extra = p ? legendText(p) : '';
            const caption = p?.caption || name;
            return extra ? (legendPos === 'right' ? `${caption}\n{v|${extra}}` : `${caption} {v|${extra}}`) : caption;
          },
          tooltip: { show: true },
          ...(legendPos === 'right'
            ? { orient: 'vertical', right: 0, top: 'middle', width: rightLegendW }
            : legendPos === 'top'
              ? { top: 0, left: 'center' }
              : { bottom: slider ? 30 : 0, left: 'center' }),
        }
      : undefined;
    const legendH = showLegend && legendPos !== 'right' ? 22 : 0;

    // Multi-pane grids vs single grid
    const isMultiPane = paneCount > 1;
    const topBase = (legendPos === 'top' ? legendH : 0) + 18 + (thresholds.length ? 8 : 0);
    const botBase = (legendPos === 'bottom' ? legendH : 0) + (slider ? 34 : 6);
    const availH = Math.max(60, chartH - topBase - botBase);
    const paneGap = 14;
    const eachH = isMultiPane ? Math.max(36, Math.floor((availH - paneGap * (paneCount - 1)) / paneCount)) : availH;

    const grids: ChartOption[] = isMultiPane
      ? Array.from({ length: paneCount }, (_, pi) => ({
          id: `g${pi}`,
          left: 8,
          right: showLegend && legendPos === 'right' ? rightLegendW + 10 : 12,
          top: topBase + pi * (eachH + paneGap),
          height: eachH,
          containLabel: true,
        }))
      : [
          {
            id: 'g',
            left: 6,
            right: showLegend && legendPos === 'right' ? rightLegendW + 10 : 10,
            top: topBase,
            bottom: botBase,
            containLabel: true,
          },
        ];

    const xAxes: ChartOption[] = isMultiPane
      ? Array.from({ length: paneCount }, (_, pi) => ({
          id: `x${pi}`,
          gridIndex: pi,
          ...timeAxis(theme, fsAxis, timeRange, W),
          axisLabel: {
            ...timeAxis(theme, fsAxis, timeRange, W).axisLabel,
            show: pi === paneCount - 1,
          },
        }))
      : [{ id: 'x', gridIndex: 0, ...timeAxis(theme, fsAxis, timeRange, W) }];

    const yAxis = axisUnits.map((_units, i) => ({
      id: `y${i}`,
      gridIndex: isMultiPane ? i : 0,
      type: 'value',
      position: isMultiPane ? 'left' : i === 0 ? 'left' : 'right',
      name: isMultiPane && _units[0] ? _units[0] : '',
      nameLocation: 'end',
      nameGap: 6,
      scale: !(variant === 'bar' || variant === 'area' || stack),
      splitNumber: Math.max(2, Math.min(6, Math.floor((eachH - 20) / 36))),
      min: i === 0 && yMin !== null ? yMin : undefined,
      max: i === 0 && yMax !== null ? yMax : undefined,
      ...valueAxisStyle(theme, fsAxis),
      splitLine: { show: isMultiPane || i === 0, lineStyle: { color: theme.chart_grid } },
      axisLabel: {
        color: theme.text_muted,
        fontSize: Math.round(10.5 * fsAxis * 10) / 10,
        hideOverlap: true,
        formatter: (v: number) => formatValue(v, { decimals: decimals ?? undefined, compact: Math.abs(v) >= 10000 }),
      },
    }));

    const syncMarkLines: Array<Record<string, unknown>> = [];
    if (syncEnabled) {
      if (syncSnap.cursorA !== null) syncMarkLines.push({ xAxis: syncSnap.cursorA, lineStyle: { color: '#2563EB', width: 1.5, type: 'dashed' }, label: { formatter: 'A', color: '#2563EB' } });
      if (syncSnap.cursorB !== null) syncMarkLines.push({ xAxis: syncSnap.cursorB, lineStyle: { color: '#DC2626', width: 1.5, type: 'dashed' }, label: { formatter: 'B', color: '#DC2626' } });
      if (syncSnap.hoverTs !== null && syncSnap.sourceWidgetId !== widget.id) {
        syncMarkLines.push({ xAxis: syncSnap.hoverTs, lineStyle: { color: theme.text_muted, width: 1, type: 'dotted' }, label: { show: false } });
      }
    }

    const thresholdSeriesIndex = list.findIndex((p) => p.axis === 0);
    const series: ChartOption[] = list.map((p, i) => {
      const base: ChartOption = {
        id: p.id,
        name: p.name,
        xAxisIndex: isMultiPane ? p.axis : 0,
        yAxisIndex: p.axis,
        data: p.data,
        connectNulls: false,
        color: p.color,
        emphasis: { focus: 'series', lineStyle: { width: Math.min(6, lineWidth + 0.8) } },
        animationDurationUpdate: 0,
      };
      if (variant === 'bar') {
        Object.assign(base, { type: 'bar', barMaxWidth: 14, itemStyle: { borderRadius: [2, 2, 0, 0] }, stack: stack ? `ax${p.axis}` : undefined });
      } else {
        Object.assign(base, {
          type: 'line',
          step: variant === 'step' ? 'end' : false,
          smooth: smooth && (variant === 'line' || variant === 'area') ? 0.35 : false,
          showSymbol: showPoints,
          symbol: 'circle',
          symbolSize: showPoints ? 5 : 4,
          lineStyle: { width: lineWidth },
          stack: stack ? `ax${p.axis}` : undefined,
          areaStyle:
            variant === 'area'
              ? {
                  opacity: 1,
                  color: {
                    type: 'linear',
                    x: 0,
                    y: 0,
                    x2: 0,
                    y2: 1,
                    colorStops: [
                      { offset: 0, color: hexAlpha(p.color, stack ? Math.min(0.65, areaOpacity + 0.2) : Math.max(0.08, areaOpacity)) },
                      { offset: 1, color: hexAlpha(p.color, 0.02) },
                    ],
                  },
                }
              : undefined,
        });
      }
      if (qualityMarks && p.marks.length) {
        base.markPoint = {
          silent: true,
          symbol: 'triangle',
          symbolSize: 7,
          label: { show: false },
          animation: false,
          data: p.marks.slice(-500).map((m) => ({
            coord: [m.t, m.v],
            symbolOffset: [0, -7],
            itemStyle: { color: m.q === 'BAD' ? theme.bad : theme.warning, borderColor: theme.surface, borderWidth: 1 },
          })),
        };
      }
      const mlData: Array<Record<string, unknown>> = [];
      if (i === thresholdSeriesIndex && thresholds.length) {
        for (const t of thresholds) {
          mlData.push({
            yAxis: t.value,
            lineStyle: { color: t.color, type: 'dashed', width: 1.2 },
            label: {
              show: W >= 220,
              position: 'insideStartTop',
              color: t.color,
              fontSize: Math.round(10 * fsAxis),
              formatter: t.label ? `${t.label} ${formatValue(t.value, { decimals })}` : formatValue(t.value, { decimals }),
            },
          });
        }
      }
      if (i === 0 && syncMarkLines.length) mlData.push(...syncMarkLines);
      if (mlData.length) {
        base.markLine = { silent: true, symbol: 'none', animation: false, data: mlData };
      }
      return base;
    });

    const byId = new Map(list.map(p => [p.id, p]));
    const priorById = new Map<string, Prepared>();
    for (const p of list) {
      // Repeat the legend name to hide/show the whole signal in one click.
      const axes = { name: p.name, xAxisIndex: isMultiPane ? p.axis : 0, yAxisIndex: p.axis, color: p.color };
      if (p.previous) {
        const id = JSON.stringify(['previous', p.id]);
        priorById.set(id, p);
        series.push({
          ...axes, id, type: 'line', data: p.previous.data, connectNulls: false,
          showSymbol: showPoints || p.previous.data.filter(pt => pt[1] !== null).length === 1,
          symbol: 'emptyCircle', symbolSize: 5, animation: false,
          step: variant === 'step' ? 'end' : false,
          lineStyle: { type: 'dashed', width: Math.max(1, lineWidth - 0.5), opacity: 0.8 },
        });
      }
      if (p.bounds.length) {
        // Explicit dimensions let both min and max participate in autoscaling.
        series.push({
          ...axes, id: JSON.stringify(['bounds', p.id]), type: 'custom', clip: true, silent: true,
          data: p.bounds, encode: { x: [0, 1], y: [2, 3] }, tooltip: { show: false }, animation: false, z: 1,
          renderItem: (_params: unknown, api: any) => {
            const [x0, y0] = api.coord([api.value(0), api.value(3)]);
            const [x1, y1] = api.coord([api.value(1), api.value(2)]);
            return {
              type: 'rect',
              shape: { x: x0, y: y0, width: Math.max(1, x1 - x0), height: Math.max(1, y1 - y0) },
              style: { fill: hexAlpha(p.color, 0.24) },
            };
          },
        });
      }
    }

    const tooltip: ChartOption = {
      id: 'tt',
      trigger: 'axis',
      ...tooltipBase(theme, fs),
      axisPointer: { type: 'line', lineStyle: { color: theme.chart_axis, type: 'dashed' } },
      formatter: (params: any) => {
        const arr = Array.isArray(params) ? params : [params];
        if (!arr.length) return '';
        const t = arr[0].axisValue as number;
        const rows: string[] = [];
        for (const pr of arr) {
          const prior = priorById.get(pr.seriesId);
          const p = prior ?? byId.get(pr.seriesId);
          if (!p) continue;
          const v = Array.isArray(pr.value) ? pr.value[1] : pr.data?.[1];
          if (v === null || v === undefined) continue;
          const selected = prior?.previous ?? p;
          const pt = selected.data[pr.dataIndex];
          const q = (selected.qs[pr.dataIndex] || '').toUpperCase();
          const qText = q === 'GOOD' ? '' : q ? q.charAt(0) + q.slice(1).toLowerCase() : 'Quality unknown';
          const qColor = q === 'BAD' ? theme.bad : q === 'UNCERTAIN' ? theme.warning : theme.text_muted;
          const at = prior && pt
            ? ` <span style="color:${theme.text_muted}">${esc(timeFull(pt[0] - span))}</span>`
            : pt && Math.abs(pt[0] - t) > 999 ? ` <span style="color:${theme.text_muted}">at ${esc(timeTick(pt[0], 0))}</span>` : '';
          rows.push(
            `<div style="display:flex;align-items:center;gap:8px;line-height:1.6">${dotHtml(p.color)}<span style="flex:1;color:${theme.text_muted};max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${prior ? 'Previous · ' : ''}${esc(p.name)}</span>` +
              `<b style="font-variant-numeric:tabular-nums;color:${theme.text}">${esc(fmt(v))}${p.unit ? ' ' + esc(p.unit) : ''}</b>${qText ? `<span style="color:${qColor};font-size:11px">${esc(qText)}</span>` : ''}${at}</div>`,
          );
        }
        return `<div style="font-weight:600;margin-bottom:4px">${esc(timeFull(t))}</div>${rows.join('') || `<div style="color:${theme.text_muted}">No value</div>`}`;
      },
    };

    const dataZoom: ChartOption[] = zoom
      ? [
          { id: 'dzi', type: 'inside', xAxisIndex: xAxes.map((_, idx) => idx), filterMode: 'none', zoomOnMouseWheel: 'ctrl', moveOnMouseWheel: false, moveOnMouseMove: true },
          ...(slider
            ? [
                {
                  id: 'dzs',
                  type: 'slider',
                  xAxisIndex: 0,
                  filterMode: 'none',
                  height: 18,
                  bottom: 4,
                  borderColor: theme.border,
                  backgroundColor: 'transparent',
                  fillerColor: hexAlpha(theme.text_muted, 0.12),
                  handleStyle: { color: theme.surface, borderColor: theme.chart_axis },
                  moveHandleStyle: { color: theme.chart_axis, opacity: 0.4 },
                  dataBackground: { lineStyle: { color: theme.chart_axis, opacity: 0.5 }, areaStyle: { color: theme.chart_grid, opacity: 0.6 } },
                  selectedDataBackground: { lineStyle: { color: theme.text_muted, opacity: 0.7 }, areaStyle: { color: theme.chart_axis, opacity: 0.35 } },
                  textStyle: { color: theme.text_muted, fontSize: 10 },
                  labelFormatter: (v: number) => timeTick(v, span),
                  brushSelect: false,
                },
              ]
            : []),
        ]
      : [];

    return {
      animation: totalPoints < 3000 && !playback,
      axisPointer: isMultiPane ? { link: [{ xAxisIndex: 'all' }] } : undefined,
      grid: grids,
      legend: legend ?? { show: false },
      tooltip,
      xAxis: xAxes,
      yAxis,
      dataZoom,
      series,
    };
  }, [list, axisUnits, paneCount, theme, fs, decimals, legendValues, legendPos, showLegend, slider, W, variant, smooth, showPoints, stack, yMin, yMax, thresholds, qualityMarks, zoom, timeRange, totalPoints, chartH, lineWidth, areaOpacity, envelope, syncEnabled, syncSnap, widget.id, playback]);

  const onInstance = useCallback((c: EChartsInstance | null) => {
    chartRef.current = c;
  }, []);
  const onEvents = useMemo(
    () => ({
      datazoom: () => {
        const c = chartRef.current;
        const dz = (c?.getOption() as any)?.dataZoom?.[0];
        setZoomed(!!dz && (dz.start > 0.01 || dz.end < 99.99));
      },
      ...(syncEnabled && timeSync
        ? {
            updateAxisPointer: (p: any) => {
              const v = p?.axesInfo?.[0]?.value;
              if (isNumber(v)) timeSync.setHover(v, widget.id);
            },
            click: (p: any) => {
              const v = Array.isArray(p?.value) ? p.value[0] : p?.axisValue;
              if (!isNumber(v)) return;
              if (p?.event?.event?.shiftKey) timeSync.setCursorB(v);
              else timeSync.setCursorA(v);
            },
          }
        : {}),
    }),
    [syncEnabled, timeSync, widget.id],
  );

  if (!data.series.length) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind one or more numeric sources' : null} />;

  const primarySeries = data.series[0];
  const cursorAText = syncSnap.cursorA !== null && primarySeries?.history ? formatValue(measuredAt(primarySeries.history.points, syncSnap.cursorA)) : null;
  const cursorBText = syncSnap.cursorB !== null && primarySeries?.history ? formatValue(measuredAt(primarySeries.history.points, syncSnap.cursorB)) : null;

  return (
    <div style={{ width: W, height: H, position: 'relative', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      {hasCursors && H >= 130 && (
        <div style={{ height: 24, display: 'flex', alignItems: 'center', gap: 10, padding: '0 6px', fontSize: 11, color: theme.text_muted, borderBottom: `1px solid ${theme.border}` }}>
          {syncSnap.cursorA !== null && (
            <span style={{ color: '#2563EB', fontWeight: 600 }}>A: {timeTick(syncSnap.cursorA, timeRange.end - timeRange.start)} ({cursorAText ?? '—'})</span>
          )}
          {syncSnap.cursorB !== null && (
            <span style={{ color: '#DC2626', fontWeight: 600 }}>B: {timeTick(syncSnap.cursorB, timeRange.end - timeRange.start)} ({cursorBText ?? '—'})</span>
          )}
          {syncSnap.cursorA !== null && syncSnap.cursorB !== null && (
            <span>Δt: {formatDuration(Math.abs(syncSnap.cursorB - syncSnap.cursorA))}</span>
          )}
          <button type="button" onClick={() => timeSync?.clearCursors()} style={{ marginLeft: 'auto', fontSize: 10, color: theme.text_muted, cursor: 'pointer', background: 'transparent', border: 'none' }}>
            Clear A/B
          </button>
        </div>
      )}
      {playback && H >= 140 && (
        <div style={{ height: 28, display: 'flex', alignItems: 'center', gap: 8, padding: '0 6px', fontSize: 11, color: theme.text_muted, borderBottom: `1px solid ${theme.border}` }}>
          <button
            type="button"
            onClick={() => setPlaying((p) => !p)}
            style={{ padding: '1px 8px', borderRadius: 4, border: `1px solid ${theme.border}`, background: theme.surface, color: theme.text, cursor: 'pointer', fontSize: 11 }}
          >
            {playing ? 'Pause' : 'Play'}
          </button>
          <input
            type="range"
            min={0.05}
            max={1}
            step={0.01}
            value={playRatio}
            onChange={(e) => setPlayRatio(Number(e.target.value))}
            aria-label="Playback scrubber"
            style={{ flex: 1 }}
          />
          <span style={{ fontVariantNumeric: 'tabular-nums' }}>{timeTick(effectiveEnd, timeRange.end - timeRange.start)} ({playbackSpeed})</span>
        </div>
      )}
      <EChart option={option} width={W} height={chartH} theme={theme} replaceMerge={REPLACE} onInstance={onInstance} onEvents={zoom || syncEnabled ? onEvents : undefined} ariaLabel="Time series chart" />
      {totalPoints === 0 ? <EmptyOverlay theme={theme} text={list.length ? 'No data in the selected time range' : 'No numeric series'} top={22} bottom={chartH - 30} /> : null}
      {zoom && zoomed ? (
        <button
          type="button"
          onClick={() => {
            chartRef.current?.dispatchAction({ type: 'dataZoom', start: 0, end: 100 });
            setZoomed(false);
          }}
          style={{
            position: 'absolute',
            right: 6,
            top: toolbarH,
            fontSize: 11,
            padding: '2px 8px',
            borderRadius: 6,
            border: `1px solid ${theme.border}`,
            background: theme.surface,
            color: theme.text,
            cursor: 'pointer',
          }}
        >
          Reset zoom
        </button>
      ) : null}
      {showFooter ? <Footnote theme={theme} items={notes} height={FOOTNOTE_H} /> : null}
    </div>
  );
}

function EmptyOverlay({ theme, text, top, bottom }: { theme: ThemeTokens; text: string; top: number; bottom: number }) {
  return (
    <div style={{ position: 'absolute', left: 0, right: 0, top, height: Math.max(20, bottom - top), display: 'flex', alignItems: 'center', justifyContent: 'center', pointerEvents: 'none' }}>
      <span style={{ fontSize: 12, color: theme.text_muted, background: hexAlpha(theme.surface, 0.85), padding: '3px 10px', borderRadius: 6 }}>{text}</span>
    </div>
  );
}
