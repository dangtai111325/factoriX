import React from 'react';
import type { WidgetRendererProps } from '../types';
import { DashboardLabel } from '../components/DashboardLabel';
import { formatValue, isNumber, mapValue, thresholdColor } from '../format';
import { clusterMarkers, markerSpace, markerValue, placeMarkers, resourceGroup } from '../markers';
import { uniqueLabels, unitOf } from './data';
import {
  BodyMessage, decimalsOf, Footnote, FOOTNOTE_H, optBool, optInt, optMappings, optNumOrNull,
  optThresholds, seriesColor,
} from './shared';

type Kind = 'spatial_heatmap' | 'geomap' | 'node_graph';

export function markerReadings({ options: o, data, theme }: WidgetRendererProps, kind: Kind) {
  const labels = uniqueLabels(data.series.map(s => s.label || 'Signal'));
  const groups = Array.from(new Set(data.series.map(resourceGroup).filter(Boolean)));
  const mappings = optMappings(o), thresholds = optThresholds(o);
  const colorBy = kind === 'geomap' ? o.color_by ?? 'threshold' : o.color_mode ?? 'mapping';
  return data.series.map((s, index) => {
    const raw = markerValue(s);
    const v = kind === 'spatial_heatmap' && !isNumber(raw) ? null : raw;
    const mapped = colorBy === 'mapping' && v !== null ? mapValue(v, mappings) : null;
    const group = resourceGroup(s);
    const base = seriesColor(s, index, theme);
    const color = v === null ? theme.text_muted
      : colorBy === 'group' && group ? theme.palette[groups.indexOf(group) % theme.palette.length]
      : colorBy === 'threshold' || colorBy === 'thresholds' ? thresholdColor(v, thresholds, base)
      : mapped?.color || base;
    const unit = unitOf(s);
    const state = s.latest?.state?.replace(/_/g, ' ') || 'no data';
    const value = v === null ? (s.error ? 'Unavailable' : s.latest?.state === 'good' ? 'No value' : state)
      : formatValue(v, { decimals: decimalsOf(o), unit });
    const text = mapped?.label ? mapped.label + ' · ' + value : value;
    const resource = group ? s.resolved?.resource?.name : '';
    const name = labels[index];
    return { name, group, resource, v, text, color, unit, detail: [resource, name, text].filter(Boolean).join(' · ') };
  });
}

function scaleColor(v: number, min: number, max: number, diverging: boolean) {
  const t = min < max ? Math.min(1, Math.max(0, (v - min) / (max - min))) : 0.5;
  if (!diverging) return `hsl(214, 78%, ${84 - t * 54}%)`;
  return `hsl(${t < 0.5 ? 216 : 0}, 78%, ${88 - Math.abs(t - 0.5) * 90}%)`;
}

/** Explicit local XY plane. Keep unplaced signals available without inventing coordinates. */
export function PositionedMarkers({ kind, ...props }: WidgetRendererProps & { kind: Kind }) {
  const { data, theme, size, options: o } = props;
  const spatial = kind === 'spatial_heatmap', geo = kind === 'geomap';
  const manual = kind === 'node_graph';
  const readings = markerReadings(props, kind);
  if (!readings.length) return <BodyMessage theme={theme} text="No markers bound" hint="Add sources, then set X and Y for each source" />;

  const space = markerSpace(kind, o)!;
  const symbol = spatial ? optInt(o, 'point_size', 14, 2, 40) : optInt(o, 'marker_size', 12, 4, 40);
  const margin = Math.max(13, Math.ceil(symbol / 2) + 1);
  const height = Math.max(1, size.height - FOOTNOTE_H);
  const width = Math.max(1, size.width - 2 * margin), innerHeight = Math.max(1, height - 2 * margin);
  const fit = geo && optBool(o, 'fit_bounds', true);
  const { placed, unplaced } = placeMarkers(data.series, space, width, innerHeight, fit);
  const clusters = clusterMarkers(placed, geo && o.marker_style === 'cluster' ? Math.max(24, symbol) : 0);
  const unitLabel = space === 'pixels' ? 'px' : '%';
  const notes = [
    placed.length ? `Local X/Y (${unitLabel})${fit ? ' · fitted' : ''}` : 'Unplaced · set X/Y in Data sources',
    unplaced.length && placed.length ? `${unplaced.length} unplaced` : '',
    spatial && o.interpolation === 'idw' ? 'Interpolation unavailable · measured markers only' : '',
  ];
  const values = placed.map(p => readings[p.index].v).filter(isNumber);
  const units = new Set(placed.map(p => readings[p.index]).filter(r => isNumber(r.v)).map(r => r.unit));
  const low = optNumOrNull(o, 'color_min') ?? Math.min(...values);
  const high = optNumOrNull(o, 'color_max') ?? Math.max(...values);
  const comparable = units.size === 1 && low <= high;
  if (spatial && values.length) {
    notes.push(comparable ? `Scale ${formatValue(low)} to ${formatValue(high)} ${[...units][0] || ''}`
      : units.size > 1 ? 'Color scale off · mixed units' : 'Color scale off · check min and max');
  }
  const details = readings.map((r, i) => {
    const p = data.series[i].binding.position;
    const reason = unplaced.find(u => u.index === i)?.reason;
    const coordinates = p ? `X ${p.x}, Y ${p.y} ${p.space === 'pixels' ? 'px' : '%'}` : '';
    return [r.detail, coordinates, reason].filter(Boolean).join(' · ');
  });
  const showLabels = optBool(o, 'show_labels', !geo);
  const grid = geo && o.base_map === 'blank' ? 'none' :
    `linear-gradient(to right, ${theme.chart_grid} 1px, transparent 1px),linear-gradient(to bottom, ${theme.chart_grid} 1px, transparent 1px)`;
  return <>
    <div style={{ height, color: theme.text, backgroundColor: theme.surface_alt, borderRadius: 8,
      position: 'relative', overflow: placed.length ? 'hidden' : 'auto' }}>
      {!placed.length ? <div className="p-2">
        <p className="text-[11px] font-semibold mb-2">Unplaced signals · set X and Y in Data sources</p>
        {readings.map((r, i) => (
          <DashboardLabel key={i} label={details[i]} heading="Unplaced signal"
            className="flex w-full items-center gap-1.5 py-1 text-left text-[11px]">
            <span className="h-2 w-2 shrink-0 rounded-full" style={{ background: spatial ? theme.text_muted : r.color }} />
            <span className="truncate">{details[i]}</span>
          </DashboardLabel>
        ))}
      </div> : (
        <div style={{ position: 'absolute', top: margin, left: margin, width, height: innerHeight,
          backgroundImage: grid, backgroundSize: '20% 20%' }}>
          {clusters.map(group => {
            const { index, x, y } = group[0];
            const r = readings[index], many = group.length > 1;
            const color = many ? theme.text
              : spatial && comparable && isNumber(r.v) ? scaleColor(r.v, low, high, o.color_scale === 'diverging')
              : spatial ? theme.text_muted : r.color;
            const caption = many ? group.length + ' markers'
              : manual && o.node_label === 'value' ? r.text
              : manual && o.node_label === 'name' ? r.name : r.name + ' · ' + r.text;
            const label = many ? caption : details[index];
            const target = Math.max(24, symbol);
            return (
              <DashboardLabel key={index} heading={many ? 'Nearby markers' : 'Local marker'} label={label}
                details={many ? group.map(p => details[p.index]) : undefined}
                className="absolute inline-flex items-center justify-center rounded focus-visible:ring-2 focus-visible:z-10"
                style={{ left: x, top: y, width: target, height: target, transform: 'translate(-50%, -50%)' }}>
                <span aria-hidden="true" style={{ width: many ? target : symbol, height: many ? target : symbol,
                  background: color, color: theme.surface, borderRadius: spatial && o.render_mode === 'cells' ? 3 : '50%',
                  boxShadow: `0 0 0 1px ${theme.surface}`, fontSize: 11, lineHeight: (many ? target : symbol) + 'px', textAlign: 'center' }}>
                  {many ? group.length : r.v === null ? '×' : ''}
                </span>
                {showLabels && !many && <span className="pointer-events-none absolute truncate rounded px-1 text-[11px]"
                  style={{ maxWidth: Math.max(50, width / 2), background: theme.surface,
                    ...(x < width / 4 ? { left: 0 } : x > width * 0.75 ? { right: 0 } : {}),
                    ...(y < 24 ? { top: '100%' } : { bottom: '100%' }) }}>{caption}</span>}
              </DashboardLabel>
            );
          })}
        </div>
      )}
    </div>
    <Footnote theme={theme} height={FOOTNOTE_H} items={[
      ...notes, ...unplaced.map(u => details[u.index]), ...placed.map(p => details[p.index]),
    ]} />
  </>;
}
