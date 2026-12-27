/** Shared state and activity lanes. Only raw GOOD samples support a state.
 * Non-GOOD intervals come from the Historian. Isolated observations render
 * as point markers, with no invented hold duration. */
import React, { useMemo } from 'react';
import type { WidgetRendererProps } from '../types';
import { mapValue, valueKey } from '../format';
import { formatDuration, historyNotes, seriesLegendCaptions, timeFull, uniqueNotes } from './data';
import { observedActivity } from './activity';
import { EChart, FONT_FAMILY, esc, timeAxis, tooltipBase, type ChartOption } from './EChart';
import { BodyMessage, clamp, fontScale, FOOTNOTE_H, Footnote, hexAlpha, neutralColor, optBool, optMappings, optEnum, readableOn, seriesColor } from './shared';

interface Seg {
  row: number;
  start: number;
  end: number;
  label: string;
  raw: string;
  color: string;
  kind: 'state' | 'quality';
}

export function StateTimelineWidget({ options: o, data, theme, size, timeRange, mode, gantt = false }: WidgetRendererProps & { gantt?: boolean }) {
  const mappings = useMemo(() => optMappings(o), [o.mappings]);
  const group = gantt && optEnum(o, 'group_by', ['source', 'category'] as const, 'source') === 'category';
  const showValues = gantt || optBool(o, 'show_values', true);
  const showDuration = !gantt || optBool(o, 'show_duration', true);
  const fs = fontScale(size, theme);

  const built = useMemo(() => {
    const segs: Seg[] = [];
    const notes: string[] = [];
    const rows = seriesLegendCaptions(data.series);
    const neutral = neutralColor(theme);
    let isolated = 0, gaps = 0, excluded = 0;
    data.series.forEach((s, row) => {
      const name = rows[row];
      if (s.error) {
        notes.push(`${name}: ${s.error.message}`);
        return;
      }
      notes.push(...historyNotes(s.history, data.series.length > 1 ? name : undefined));
      const result = observedActivity(s.history, timeRange);
      if (result.issue) {
        notes.push(`${name}: ${result.issue}`);
        return;
      }
      gaps += result.gaps;
      excluded += result.excluded;
      for (const interval of result.observations) {
        const { start, end, value } = interval;
        const raw = valueKey(value);
        const mapping = mapValue(value, mappings);
        const color = mapping?.color || (gantt
          ? (typeof value === 'boolean' ? (value ? theme.good : theme.stale)
            : typeof value === 'number' ? (value > 0 ? theme.accent : theme.stale) : seriesColor(s, row, theme))
          : neutral);
        if (start === end) isolated++;
        segs.push({ row, start, end, raw, label: mapping?.label || raw, color, kind: 'state' });
      }
      for (const { start, end, quality } of result.unavailable) {
        const color = quality === 'BAD' ? theme.bad : quality === 'UNCERTAIN' ? theme.warning : theme.stale;
        segs.push({ row, start, end, label: quality || 'Unknown quality', color, raw: '', kind: 'quality' });
      }
    });
    if (excluded) notes.unshift(`Missing or unverified samples excluded · ${excluded}`);
    if (gaps) notes.unshift(`Breaks in sample coverage · ${gaps}`);
    if (isolated) notes.unshift(`Single observations · ${isolated} with unknown duration`);
    if (group) {
      // A separate row per category AND source preserves simultaneous events.
      const key = (seg: Seg) => JSON.stringify([seg.kind, seg.label, seg.row]);
      const names = new Map(segs.map(seg => [key(seg), (seg.kind === 'quality' ? 'Quality ' : '') + seg.label + ' · ' + rows[seg.row]]));
      if (names.size > 40) {
        notes.unshift('Showing sources · narrow the range for up to 40 category rows');
      } else {
        const categories = [...names.entries()].sort((a, b) => a[1].localeCompare(b[1]));
        const lookup = new Map(categories.map(([key], index) => [key, index]));
        for (const seg of segs) seg.row = lookup.get(key(seg))!;
        rows.splice(0, rows.length, ...categories.map(([, label]) => label));
      }
    }
    return { segs, rows, notes: uniqueNotes(notes) };
  }, [data.series, mappings, theme, timeRange.start, timeRange.end, gantt, group]);

  const { segs, rows, notes } = built;
  const W = size.width;
  const H = size.height;
  const showFooter = notes.length > 0 && H >= 110;
  const chartH = Math.max(40, H - (showFooter ? FOOTNOTE_H : 0));
  const labelW = Math.round(clamp(W * 0.24, 56, 150));

  const option = useMemo<ChartOption>(() => {
    const bandH = (chartH - 30) / Math.max(1, rows.length);
    const barFrac = rows.length === 1 ? 0.62 : 0.7;
    const fontPx = Math.round(clamp(Math.min(bandH * barFrac * 0.55, 11.5 * fs), 9, 13));
    return {
      animation: false,
      grid: { left: labelW, right: 10, top: 6, bottom: 24 },
      tooltip: {
        trigger: 'item',
        ...tooltipBase(theme, fs),
        formatter: (p: any) => {
          const sg = segs[p.value?.[3]];
          if (!sg) return '';
          const head = `<div style="font-weight:600;margin-bottom:4px">${esc(rows[sg.row])}</div>`;
          if (sg.kind === 'quality') {
            return `${head}<b>Quality · ${esc(sg.label)}</b><div>${esc(timeFull(sg.start))} → ${esc(timeFull(sg.end))}</div><div>No state inferred in this interval</div>`;
          }
          const raw = sg.raw !== sg.label ? ` <span style="color:${theme.text_muted}">(${esc(sg.raw)})</span>` : '';
          const interval = sg.end === sg.start
            ? esc(timeFull(sg.start)) + (showDuration ? ' · Duration unknown' : '')
            : esc(timeFull(sg.start)) + ' → ' + esc(timeFull(sg.end)) +
              (showDuration ? ' · ' + (sg.end - sg.start < 1000 ? (sg.end - sg.start) + ' ms' : esc(formatDuration(sg.end - sg.start))) : '');
          return (
            `${head}<div style="display:flex;align-items:center;gap:6px"><span style="width:10px;height:10px;border-radius:2px;background:${esc(sg.color)}"></span><b>${esc(sg.label)}</b>${raw}</div>` +
            `<div style="color:${theme.text_muted};margin-top:2px">${interval}</div>`
          );
        },
      },
      xAxis: { ...timeAxis(theme, fs, timeRange, W - labelW), splitLine: { show: true, lineStyle: { color: theme.chart_grid } } },
      yAxis: {
        type: 'category',
        data: rows,
        inverse: true,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: theme.text, fontSize: Math.round(11 * fs), width: labelW - 12, overflow: 'truncate' },
      },
      series: [
        {
          type: 'custom', clip: true,
          encode: { x: [1, 2], y: 0 },
          data: segs.map((s, i) => [s.row, s.start, s.end, i]),
          renderItem: (params: any, api: any) => {
            const sg = segs[api.value(3)];
            if (!sg) return null;
            const a = api.coord([api.value(1), api.value(0)]);
            const b = api.coord([api.value(2), api.value(0)]);
            const h = api.size([0, 1])[1] * barFrac;
            const cs = params.coordSys;
            const x0 = Math.max(a[0], cs.x);
            const x1 = Math.min(b[0], cs.x + cs.width);
            if (x1 - x0 < 0.5 && !(x1 >= x0 && sg.kind === 'state')) return null;
            const w = Math.max(1, x1 - x0);
            if (sg.kind === 'state' && sg.start === sg.end) {
              return {
                type: 'circle', shape: { cx: x0, cy: a[1], r: Math.min(4, Math.max(1.5, h / 2)) },
                style: { fill: sg.color, stroke: theme.surface, lineWidth: 1 },
              };
            }
            const uncertain = sg.kind === 'quality';
            const text = showValues && w > sg.label.length * fontPx * 0.62 + 10 && h >= fontPx + 2 ? sg.label : '';
            return {
              type: 'rect',
              shape: { x: x0, y: a[1] - h / 2, width: w, height: h, r: Math.min(3, w / 2) },
              style: uncertain
                ? { fill: hexAlpha(sg.color, theme.dark ? 0.18 : 0.14), stroke: hexAlpha(sg.color, 0.7), lineWidth: 1, lineDash: [3, 3] }
                : { fill: sg.color, stroke: theme.surface, lineWidth: w > 3 ? 1 : 0 },
              textContent: text ? { style: { text, fill: uncertain ? theme.text_muted : readableOn(sg.color), fontSize: fontPx, fontWeight: 600, fontFamily: FONT_FAMILY } } : undefined,
              textConfig: text ? { position: 'inside' } : undefined,
            };
          },
        },
      ],
    };
  }, [segs, rows, theme, fs, labelW, chartH, showValues, showDuration, timeRange, W]);

  if (!data.series.length) return <BodyMessage theme={theme} text="No series" hint={mode === 'edit' ? 'Bind boolean or enum sources' : null} />;
  if (!segs.length) return <BodyMessage theme={theme} text="No verified state intervals" hint={notes[0] || 'Bind a source with raw GOOD samples'} />;
  return (
    <div style={{ width: W, height: H, position: 'relative', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      <EChart option={option} width={W} height={chartH} theme={theme} ariaLabel={gantt ? 'Interval Gantt chart' : 'State timeline'} />
      {showFooter ? <Footnote theme={theme} items={notes} height={FOOTNOTE_H} /> : null}
    </div>
  );
}
