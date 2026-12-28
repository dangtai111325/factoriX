/**
 * R1 Universal Value, Indicator, Navigation & Collection widgets:
 * - bullet
 * - range_indicator
 * - value_grid
 * - dashboard_list
 * - collection (§18 Dynamic Collection / Composite Repeater)
 */
import React, { useEffect, useMemo, useState } from 'react';
import { ArrowUpRight, LayoutDashboard, Search } from 'lucide-react';
import type { DashboardSummary, Mapping, SeriesData, WidgetRendererProps } from '../../types';
import { formatAge, formatNumber, formatValue, isNumber, mapValue, thresholdColor, type ValueMode } from '../../format';
import { listDashboards } from '../../api';
import { modeValue, VALUE_MODES } from '../data';
import {
  accentOf,
  BodyMessage,
  clamp,
  decimalsOf,
  fontScale,
  hexAlpha,
  isDegraded,
  latestState,
  MONO,
  optBool,
  optColor,
  optEnum,
  optInt,
  optMappings,
  optNum,
  optNumOrNull,
  optStr,
  optThresholds,
  readableOn,
  seriesColor,
  StateDot,
  TABULAR,
  useNow,
} from '../shared';

function byRole(series: SeriesData[], role: string, fallbackIndex: number): SeriesData | undefined {
  return (
    series.find((s) => (s.role ?? s.binding?.role) === role) ??
    (series.every((s) => !(s.role ?? s.binding?.role)) ? series[fallbackIndex] : undefined)
  );
}

interface QualRange {
  from: number | null;
  to: number | null;
  color: string;
  label?: string;
}

function optRanges(o: Record<string, unknown>, key = 'ranges'): QualRange[] {
  const raw = o[key];
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((r): r is QualRange => !!r && typeof r === 'object' && typeof (r as QualRange).color === 'string')
    .map((r) => ({
      from: isNumber(r.from) ? r.from : null,
      to: isNumber(r.to) ? r.to : null,
      color: r.color,
      label: typeof r.label === 'string' ? r.label : '',
    }));
}

// ------------------------------------------------------------------------------------------ 1. Bullet indicator

export function BulletWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const orientation = optEnum(o, 'orientation', ['horizontal', 'vertical'] as const, 'horizontal');
  const minVal = optNum(o, 'min', 0);
  const maxVal = optNum(o, 'max', 100);
  const targetOpt = optNumOrNull(o, 'target_value');
  const ranges = useMemo(() => optRanges(o, 'ranges'), [o.ranges]);
  const showTarget = optBool(o, 'show_target', true);
  const showRangeLabels = optBool(o, 'show_range_labels', true);
  const showAxis = optBool(o, 'show_axis', true);
  const clampVisual = optBool(o, 'clamp_visual', true);
  const actualColor = optColor(o, 'actual_color') ?? accentOf(o, theme);
  const decimals = decimalsOf(o);
  const fs = fontScale(size, theme);

  const actualS = byRole(data.series, 'actual', 0);
  const targetS = byRole(data.series, 'target', 1);
  if (!actualS) return <BodyMessage theme={theme} text="Actual source required" hint={mode === 'edit' ? 'Bind actual role' : null} />;
  if (actualS.error) return <BodyMessage theme={theme} tone="warning" text={actualS.error.message} />;

  const st = latestState(actualS);
  const actualVal = isNumber(actualS.latest?.value) ? actualS.latest!.value : null;
  const targetVal = isNumber(targetS?.latest?.value) ? targetS!.latest!.value : targetOpt;
  const lo = Math.min(minVal, maxVal);
  const hi = Math.max(lo + 1e-9, maxVal);
  const pct = (v: number) => {
    const raw = ((v - lo) / (hi - lo)) * 100;
    return clampVisual ? clamp(raw, 0, 100) : raw;
  };
  const deg = isDegraded(st);

  const defaultBands: QualRange[] = ranges.length
    ? ranges
    : [
        { from: lo, to: lo + (hi - lo) * 0.6, color: hexAlpha(theme.good, 0.22), label: 'Nominal' },
        { from: lo + (hi - lo) * 0.6, to: lo + (hi - lo) * 0.85, color: hexAlpha(theme.warning, 0.25), label: 'Warning' },
        { from: lo + (hi - lo) * 0.85, to: hi, color: hexAlpha(theme.bad, 0.24), label: 'Critical' },
      ];

  const isVert = orientation === 'vertical';

  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', justifyContent: 'center', gap: 6, padding: '2px 4px', overflow: 'hidden' }}>
      <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 8 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
          <StateDot state={st} theme={theme} size={7} />
          <span style={{ fontSize: Math.round(12 * fs), fontWeight: 600, color: theme.text, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {actualS.label}
          </span>
        </div>
        <div style={{ fontSize: Math.round(15 * fs), fontWeight: 700, fontFamily: MONO, color: deg ? theme.text_muted : theme.text, ...TABULAR }}>
          {actualVal === null ? '—' : formatValue(actualVal, { decimals, unit: actualS.unit, showUnit: true })}
          {showTarget && targetVal !== null && (
            <span style={{ fontSize: Math.round(11 * fs), fontWeight: 500, color: theme.text_muted, marginLeft: 8 }}>
              / Target {formatValue(targetVal, { decimals, unit: actualS.unit, showUnit: true })}
            </span>
          )}
        </div>
      </div>

      <div style={{ position: 'relative', height: isVert ? Math.max(40, size.height - 54) : 26, width: '100%', background: theme.surface_alt, borderRadius: 6, border: `1px solid ${theme.border}`, overflow: 'hidden' }}>
        {defaultBands.map((b, i) => {
          const a = pct(b.from ?? lo);
          const c = pct(b.to ?? hi);
          const spanPct = Math.max(0, c - a);
          return (
            <div
              key={i}
              title={b.label ? `${b.label}: ${b.from ?? lo} – ${b.to ?? hi}` : undefined}
              style={
                isVert
                  ? { position: 'absolute', left: 0, right: 0, bottom: `${a}%`, height: `${spanPct}%`, background: b.color }
                  : { position: 'absolute', top: 0, bottom: 0, left: `${a}%`, width: `${spanPct}%`, background: b.color }
              }
            >
              {showRangeLabels && b.label && spanPct >= 14 && (
                <span style={{ position: 'absolute', top: 2, left: 4, fontSize: 9, color: theme.text_muted, opacity: 0.9 }}>{b.label}</span>
              )}
            </div>
          );
        })}

        {actualVal !== null && (
          <div
            style={
              isVert
                ? { position: 'absolute', left: '28%', right: '28%', bottom: 0, height: `${clamp(pct(actualVal), 0, 100)}%`, background: deg ? hexAlpha(actualColor, 0.35) : actualColor, borderRadius: '3px 3px 0 0', transition: 'height 0.25s ease' }
                : { position: 'absolute', top: '28%', bottom: '28%', left: 0, width: `${clamp(pct(actualVal), 0, 100)}%`, background: deg ? hexAlpha(actualColor, 0.35) : actualColor, borderRadius: '0 3px 3px 0', transition: 'width 0.25s ease' }
            }
          />
        )}

        {showTarget && targetVal !== null && (
          <div
            title={`Target: ${targetVal}`}
            style={
              isVert
                ? { position: 'absolute', left: '14%', right: '14%', bottom: `${clamp(pct(targetVal), 0, 100)}%`, height: 3, transform: 'translateY(50%)', background: theme.text, borderRadius: 2 }
                : { position: 'absolute', top: '14%', bottom: '14%', left: `${clamp(pct(targetVal), 0, 100)}%`, width: 3, transform: 'translateX(-50%)', background: theme.text, borderRadius: 2 }
            }
          />
        )}
      </div>

      {showAxis && (
        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10, color: theme.text_muted, ...TABULAR }}>
          <span>{formatValue(lo, { decimals })}</span>
          <span>{formatValue((lo + hi) / 2, { decimals })}</span>
          <span>{formatValue(hi, { decimals })}</span>
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 2. Range & deviation indicator

export function RangeIndicatorWidget({ options: o, data, theme, size, mode }: WidgetRendererProps) {
  const rangeSource = optEnum(o, 'range_source', ['constant', 'bindings'] as const, 'constant');
  const lowOpt = optNum(o, 'low', 0);
  const highOpt = optNum(o, 'high', 100);
  const targetOpt = optNumOrNull(o, 'target');
  const axisMinOpt = optNumOrNull(o, 'axis_min');
  const axisMaxOpt = optNumOrNull(o, 'axis_max');
  const variant = optEnum(o, 'variant', ['band', 'centered_marker', 'compact'] as const, 'band');
  const showDev = optEnum(o, 'show_deviation', ['none', 'absolute', 'percent'] as const, 'absolute');
  const thresholds = useMemo(() => optThresholds(o), [o.thresholds]);
  const decimals = decimalsOf(o);
  const fs = fontScale(size, theme);

  const valS = byRole(data.series, 'value', 0);
  const lowS = byRole(data.series, 'low', 1);
  const highS = byRole(data.series, 'high', 2);
  const tgtS = byRole(data.series, 'target', 3);

  if (!valS) return <BodyMessage theme={theme} text="Value source required" hint={mode === 'edit' ? 'Bind the value role' : null} />;
  if (valS.error) return <BodyMessage theme={theme} tone="warning" text={valS.error.message} />;

  const v = isNumber(valS.latest?.value) ? valS.latest!.value : null;
  const loBound = rangeSource === 'bindings' && isNumber(lowS?.latest?.value) ? lowS!.latest!.value : lowOpt;
  const hiBound = rangeSource === 'bindings' && isNumber(highS?.latest?.value) ? highS!.latest!.value : highOpt;
  const targetVal = rangeSource === 'bindings' && isNumber(tgtS?.latest?.value) ? tgtS!.latest!.value : targetOpt;

  const span = Math.max(1e-6, Math.abs(hiBound - loBound));
  const aMin = axisMinOpt ?? Math.min(loBound, hiBound) - span * 0.25;
  const aMax = axisMaxOpt ?? Math.max(loBound, hiBound) + span * 0.25;
  const pct = (x: number) => clamp(((x - aMin) / Math.max(1e-9, aMax - aMin)) * 100, 0, 100);

  const inBand = v !== null && v >= Math.min(loBound, hiBound) && v <= Math.max(loBound, hiBound);
  const st = latestState(valS);
  const dotColor = v === null || isDegraded(st) ? theme.text_muted : thresholdColor(v, thresholds, inBand ? theme.good : theme.bad);

  const mid = targetVal ?? (loBound + hiBound) / 2;
  const devAbs = v !== null ? v - mid : null;
  const devPct = v !== null && Math.abs(mid) > 1e-9 ? ((v - mid) / Math.abs(mid)) * 100 : null;

  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', justifyContent: 'center', gap: 6, padding: '2px 4px', overflow: 'hidden' }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
          <StateDot state={st} theme={theme} size={7} />
          <span style={{ fontSize: Math.round(12 * fs), fontWeight: 600, color: theme.text, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {valS.label}
          </span>
        </div>
        <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, ...TABULAR }}>
          <span style={{ fontSize: Math.round(16 * fs), fontWeight: 700, fontFamily: MONO, color: dotColor }}>
            {formatValue(v, { decimals, unit: valS.unit, showUnit: true })}
          </span>
          {showDev !== 'none' && devAbs !== null && (
            <span style={{ fontSize: 11, color: theme.text_muted }}>
              {showDev === 'percent' && devPct !== null
                ? `${devPct >= 0 ? '+' : ''}${formatNumber(devPct, 1)}%`
                : `${devAbs >= 0 ? '+' : ''}${formatValue(devAbs, { decimals, unit: valS.unit, showUnit: true })}`}
            </span>
          )}
        </div>
      </div>

      {variant !== 'compact' && (
        <div style={{ position: 'relative', height: 22, width: '100%', background: theme.surface_alt, borderRadius: 6, border: `1px solid ${theme.border}` }}>
          {/* Allowed operating band */}
          <div
            style={{
              position: 'absolute',
              top: 2,
              bottom: 2,
              left: `${pct(Math.min(loBound, hiBound))}%`,
              width: `${Math.max(1, pct(Math.max(loBound, hiBound)) - pct(Math.min(loBound, hiBound)))}%`,
              background: hexAlpha(theme.good, 0.2),
              borderLeft: `1.5px solid ${theme.good}`,
              borderRight: `1.5px solid ${theme.good}`,
              borderRadius: 3,
            }}
          />
          {targetVal !== null && (
            <div style={{ position: 'absolute', top: 0, bottom: 0, left: `${pct(targetVal)}%`, width: 2, background: theme.text, transform: 'translateX(-50%)' }} />
          )}
          {v !== null && (
            <div
              title={`${valS.label}: ${v}`}
              style={{
                position: 'absolute',
                top: '50%',
                left: `${pct(v)}%`,
                width: 12,
                height: 12,
                borderRadius: variant === 'centered_marker' ? 2 : '50%',
                background: dotColor,
                border: `2px solid ${theme.surface}`,
                boxShadow: '0 1px 3px rgba(0,0,0,0.2)',
                transform: 'translate(-50%, -50%)',
              }}
            />
          )}
        </div>
      )}

      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10.5, color: theme.text_muted, ...TABULAR }}>
        <span>Low: {formatValue(loBound, { decimals })}</span>
        <span>{inBand ? 'Within limits' : v === null ? 'No reading' : 'Out of limits'}</span>
        <span>High: {formatValue(hiBound, { decimals })}</span>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 3. Value grid

export function ValueGridWidget({ options: o, data, theme, size, timeRange, mode, onPopupTrend }: WidgetRendererProps) {
  const layout = optEnum(o, 'layout', ['auto', 'rows', 'columns', 'grid'] as const, 'auto');
  const colsOpt = optInt(o, 'columns', 3, 1, 8);
  const variant = optEnum(o, 'variant', ['plain', 'digital', 'compact'] as const, 'plain');
  const showLabels = optBool(o, 'show_labels', true);
  const showUnits = optBool(o, 'show_units', false);
  const valueMode = optEnum<ValueMode>(o, 'value_mode', VALUE_MODES, 'latest');
  const zeroPad = optInt(o, 'zero_pad', 0, 0, 12);
  const mappings = useMemo(() => optMappings(o), [o.mappings]);
  const thresholds = useMemo(() => optThresholds(o), [o.thresholds]);
  const decimals = decimalsOf(o);
  const fs = fontScale(size, theme);

  if (!data.series.length) return <BodyMessage theme={theme} text="No sources" hint={mode === 'edit' ? 'Bind sources in the Data tab' : null} />;

  const cols =
    layout === 'rows'
      ? 1
      : layout === 'columns'
        ? Math.max(1, Math.min(8, data.series.length))
        : layout === 'grid'
          ? colsOpt
          : Math.max(1, Math.min(6, Math.floor(size.width / 140)));

  return (
    <div
      style={{
        width: size.width,
        height: size.height,
        display: 'grid',
        gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))`,
        gap: variant === 'compact' ? 6 : 8,
        overflowY: 'auto',
        alignContent: 'start',
      }}
    >
      {data.series.map((s, idx) => {
        const mv = modeValue(s, valueMode, timeRange);
        const deg = isDegraded(mv.state);
        const m = mapValue(mv.value, mappings as Mapping[]);
        const valColor = m?.color || (isNumber(mv.value) ? thresholdColor(mv.value, thresholds, theme.text) : theme.text);
        let textVal: string;
        if (m?.label) textVal = m.label;
        else if (isNumber(mv.value) && zeroPad > 0 && Number.isInteger(mv.value)) textVal = String(mv.value).padStart(zeroPad, '0');
        else textVal = formatValue(mv.value, { decimals, unit: s.unit, showUnit: showUnits });

        return (
          <button
            key={s.binding.id || idx}
            type="button"
            onClick={() => onPopupTrend?.([s], s.label)}
            title={onPopupTrend ? `Inspect trend for ${s.label}` : s.label}
            style={{
              display: 'flex',
              flexDirection: 'column',
              justifyContent: 'center',
              gap: 2,
              padding: variant === 'compact' ? '6px 8px' : '8px 10px',
              borderRadius: Math.max(6, theme.radius - 4),
              border: `1px solid ${theme.border}`,
              background: theme.surface_alt,
              textAlign: 'left',
              cursor: onPopupTrend ? 'pointer' : 'default',
              minWidth: 0,
            }}
          >
            {showLabels && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 5, minWidth: 0 }}>
                <StateDot state={mv.state} theme={theme} size={6} />
                <span style={{ fontSize: Math.round(11 * fs), color: theme.text_muted, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {s.label}
                </span>
              </div>
            )}
            <div
              style={{
                fontSize: variant === 'digital' ? Math.round(18 * fs) : Math.round(15 * fs),
                fontWeight: 700,
                fontFamily: variant === 'digital' ? MONO : undefined,
                color: deg ? theme.text_muted : valColor,
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
                ...TABULAR,
              }}
            >
              {textVal}
            </div>
          </button>
        );
      })}
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 4. Dashboard list

export function DashboardListWidget({ options: o, theme, size, onNavigate }: WidgetRendererProps) {
  const searchOpt = optStr(o, 'search', '');
  const showArchived = optBool(o, 'show_archived', false);
  const showStatus = optBool(o, 'show_status', true);
  const maxItems = optInt(o, 'max_items', 25, 1, 100);
  const carryVars = optBool(o, 'carry_variables', true);
  const openMode = optEnum(o, 'open_mode', ['current', 'new_tab'] as const, 'current');

  const [items, setItems] = useState<DashboardSummary[] | null>(null);
  const [filter, setFilter] = useState(searchOpt);

  useEffect(() => {
    setFilter(searchOpt);
  }, [searchOpt]);

  useEffect(() => {
    let alive = true;
    listDashboards({ includeArchived: showArchived })
      .then((res) => alive && setItems(res.items || []))
      .catch(() => alive && setItems([]));
    return () => {
      alive = false;
    };
  }, [showArchived]);

  const filtered = useMemo(() => {
    const q = filter.trim().toLowerCase();
    return (items || [])
      .filter((d) => !q || `${d.name} ${d.description}`.toLowerCase().includes(q))
      .slice(0, maxItems);
  }, [items, filter, maxItems]);

  return (
    <div style={{ width: size.width, height: size.height, display: 'flex', flexDirection: 'column', gap: 6, overflow: 'hidden' }}>
      <div style={{ position: 'relative', flex: '0 0 auto' }}>
        <Search className="w-3.5 h-3.5" style={{ position: 'absolute', left: 8, top: '50%', transform: 'translateY(-50%)', color: theme.text_muted }} />
        <input
          type="text"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder="Filter dashboards…"
          aria-label="Filter dashboards"
          style={{
            width: '100%',
            height: 28,
            paddingLeft: 26,
            paddingRight: 8,
            fontSize: 12,
            borderRadius: 6,
            border: `1px solid ${theme.border}`,
            background: theme.surface_alt,
            color: theme.text,
          }}
        />
      </div>
      <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 4 }}>
        {!items ? (
          <div style={{ fontSize: 12, color: theme.text_muted, padding: 8 }}>Loading dashboards…</div>
        ) : !filtered.length ? (
          <BodyMessage theme={theme} text="No matching dashboards" />
        ) : (
          filtered.map((d) => (
            <button
              key={d.id}
              type="button"
              onClick={() => {
                if (openMode === 'new_tab') window.open(`/dashboards/${d.id}`, '_blank', 'noopener');
                else onNavigate({ kind: 'dashboard', dashboard_id: d.id, carry_variables: carryVars });
              }}
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 8,
                padding: '6px 8px',
                borderRadius: 6,
                border: `1px solid ${theme.border}`,
                background: theme.surface_alt,
                color: theme.text,
                textAlign: 'left',
                cursor: 'pointer',
              }}
            >
              <LayoutDashboard className="w-3.5 h-3.5 shrink-0" style={{ color: theme.accent }} />
              <div style={{ minWidth: 0, flex: 1 }}>
                <div style={{ fontSize: 12, fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{d.name}</div>
                {d.description && (
                  <div style={{ fontSize: 10.5, color: theme.text_muted, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{d.description}</div>
                )}
              </div>
              {showStatus && (
                <span
                  style={{
                    fontSize: 10,
                    fontWeight: 600,
                    padding: '1px 6px',
                    borderRadius: 99,
                    background: d.status === 'PUBLISHED' ? hexAlpha(theme.good, 0.15) : hexAlpha(theme.warning, 0.18),
                    color: d.status === 'PUBLISHED' ? theme.good : theme.warning,
                  }}
                >
                  {d.status === 'PUBLISHED' ? 'Live' : 'Draft'}
                </span>
              )}
              <ArrowUpRight className="w-3.5 h-3.5 shrink-0" style={{ color: theme.text_muted }} />
            </button>
          ))
        )}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------------------------------ 5. Dynamic Collection (§18)

export function CollectionWidget({ options: o, data, theme, size, timeRange, mode, onNavigate, onPopupTrend }: WidgetRendererProps) {
  const layout = optEnum(o, 'layout', ['wrap', 'grid', 'list'] as const, 'grid');
  const colsOpt = optInt(o, 'columns', 3, 1, 8);
  const minItemW = optInt(o, 'min_item_width', 220, 120, 800);
  const gap = optInt(o, 'gap', 12, 0, 32);
  const pageSize = optInt(o, 'page_size', 12, 1, 30);
  const showCtx = optBool(o, 'show_context_name', true);
  const valueMode = optEnum<ValueMode>(o, 'value_mode', VALUE_MODES, 'latest');
  const decimals = decimalsOf(o);
  const now = useNow();

  // Group bound series by resolved resource (fallback: each binding as its own item if unassigned)
  const cards = useMemo(() => {
    const groups = new Map<string, { key: string; title: string; subtitle: string; resourceId: string | null; items: SeriesData[] }>();
    data.series.forEach((s, idx) => {
      const r = s.resolved?.resource;
      const gKey = r?.id || `solo:${s.binding.id || idx}`;
      const gTitle = r?.name || s.label;
      const gSub = r?.code || '';
      const existing = groups.get(gKey);
      if (existing) existing.items.push(s);
      else groups.set(gKey, { key: gKey, title: gTitle, subtitle: gSub, resourceId: r?.id ?? null, items: [s] });
    });
    return Array.from(groups.values()).slice(0, pageSize);
  }, [data.series, pageSize]);

  if (!data.series.length) {
    return <BodyMessage theme={theme} text="No collection sources" hint={mode === 'edit' ? 'Bind sources across resources or models to repeat cards' : null} />;
  }

  const gridStyle: React.CSSProperties =
    layout === 'list'
      ? { display: 'flex', flexDirection: 'column', gap }
      : layout === 'wrap'
        ? { display: 'grid', gridTemplateColumns: `repeat(auto-fill, minmax(${minItemW}px, 1fr))`, gap }
        : { display: 'grid', gridTemplateColumns: `repeat(${Math.min(colsOpt, Math.max(1, Math.floor(size.width / Math.min(minItemW, size.width))))}, minmax(0, 1fr))`, gap };

  return (
    <div style={{ width: size.width, height: size.height, overflowY: 'auto', padding: 2 }}>
      <div style={gridStyle}>
        {cards.map((card, cIdx) => {
          const rows = card.items.slice(0, 6).map((series) => ({
            series,
            reading: modeValue(series, valueMode, timeRange),
          }));
          const worst = rows.some(({ reading }) => isDegraded(reading.state));
          const oldest = rows.reduce((t, { reading }) => Math.min(t, reading.ts ?? NaN), Infinity);
          const caption = valueMode !== 'latest'
            ? rows[0]?.reading.modeLabel
            : Number.isFinite(oldest)
              ? (rows.length > 1 ? 'Oldest reading · ' : '') + formatAge(oldest, now)
              : null;
          return (
            <div
              key={card.key}
              style={{
                borderRadius: Math.max(8, theme.radius - 2),
                border: `1px solid ${theme.border}`,
                background: theme.surface_alt,
                padding: '10px 12px',
                display: 'flex',
                flexDirection: 'column',
                gap: 6,
                boxShadow: worst ? `inset 0 2px 0 ${theme.warning}` : `inset 0 2px 0 ${seriesColor(card.items[0], cIdx, theme)}`,
              }}
            >
              {showCtx && (
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontSize: 12.5, fontWeight: 700, color: theme.text, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{card.title}</div>
                    {card.subtitle && <div style={{ fontSize: 10, color: theme.text_muted }}>{card.subtitle}</div>}
                  </div>
                  {card.resourceId && (
                    <button
                      type="button"
                      onClick={() => onNavigate({ kind: 'resource', resource_id: card.resourceId! })}
                      title="Open resource"
                      style={{ fontSize: 10.5, color: theme.accent, background: 'transparent', border: 'none', cursor: 'pointer' }}
                    >
                      Details
                    </button>
                  )}
                </div>
              )}

              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                {rows.map(({ series: s, reading: mv }, sIdx) => {
                  const deg = isDegraded(mv.state);
                  return (
                    <div
                      key={s.binding.id || sIdx}
                      onClick={() => onPopupTrend?.(card.items, card.title)}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: 8,
                        fontSize: 12,
                        cursor: onPopupTrend ? 'pointer' : 'default',
                      }}
                    >
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, minWidth: 0, color: theme.text_muted }}>
                        <StateDot state={mv.state} theme={theme} size={6} />
                        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{s.label}</span>
                      </span>
                      <span style={{ fontWeight: 600, fontFamily: MONO, color: deg ? theme.text_muted : theme.text, ...TABULAR }}>
                        {formatValue(mv.value, { decimals, unit: s.unit, showUnit: true })}
                      </span>
                    </div>
                  );
                })}
              </div>

              {(caption || onPopupTrend) && (
                <div style={{ fontSize: 10, color: theme.text_muted, marginTop: 'auto', display: 'flex', justifyContent: 'space-between' }}>
                  <span>{caption}</span>
                  {onPopupTrend && (
                    <button
                      type="button"
                      onClick={() => onPopupTrend(card.items, card.title)}
                      style={{ fontSize: 10, color: theme.accent, background: 'transparent', border: 'none', cursor: 'pointer', padding: 0 }}
                    >
                      Trend
                    </button>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
