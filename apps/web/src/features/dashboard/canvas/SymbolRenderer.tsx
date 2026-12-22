/**
 * Declarative Industrial Symbol Renderer (§21-§22): renders any SymbolManifest returned by
 * `GET /api/v1/dashboards/symbol-types` using pure inline SVG primitives (zero external URLs),
 * applying live bindings, fill_clip level bars, dynamic property overrides, quality halo, and ports.
 */
import React, { useId, useMemo } from 'react';
import type { CanvasObject, SeriesData, SymbolManifest, ThemeTokens } from '../types';
import { formatValue, isNumber, stateColor } from '../format';
import { evaluatePropertyBindings, prefersReducedMotion } from '../properties';
import { normalizedPort } from './connectionGeometry';
import { hexAlpha, isDegraded } from '../widgets/shared';

export interface SymbolRendererProps {
  manifest: SymbolManifest;
  object: CanvasObject;
  series?: SeriesData[];
  /** Configured inline readouts; `undefined` keeps the legacy single value badge, `[]` shows none. */
  readouts?: SeriesData[];
  theme: ThemeTokens;
  width: number;
  height: number;
  showPorts?: boolean;
  onPortClick?: (portId: string, e: React.SyntheticEvent) => void;
}

export const SymbolRenderer: React.FC<SymbolRendererProps> = ({
  manifest,
  object,
  series = [],
  readouts,
  theme,
  width,
  height,
  showPorts = false,
  onPortClick,
}) => {
  const [vx, vy, vw, vh] = manifest.view_box;

  const dyn = useMemo(
    () => evaluatePropertyBindings(object.property_bindings, series),
    [object.property_bindings, series],
  );

  if (dyn.values['symbol.visible'] === false) return null;

  const style = object.style;
  const variant = style.variant || 'schematic';

  // Primary state/level values if bound directly without property_bindings
  const levelSeries = series.find((s) => s.role === 'level') || series.find((s) => s.value_kind === 'number') || series[0];
  const stateSeries = series.find((s) => s.role === 'state') || series[0];
  const primarySeries = levelSeries || stateSeries;
  const unhealthy = series.find((s) => s.error || isDegraded(s.latest?.state ?? 'no_data'));
  const primaryState = unhealthy
    ? unhealthy.error ? 'bad' : unhealthy.latest?.state ?? 'no_data'
    : primarySeries?.latest?.state ?? 'unknown';
  const degraded = primarySeries ? isDegraded(primaryState) : false;

  const defaultFill =
    style.fill ||
    (variant === 'outline' ? 'transparent' : theme.surface_alt);
  const fill =
    (typeof dyn.values['symbol.fill'] === 'string' ? dyn.values['symbol.fill'] : null) ||
    (stateSeries && !dyn.values['symbol.fill'] && typeof stateSeries.latest?.value === 'boolean'
      ? stateSeries.latest.value
        ? hexAlpha(theme.good, 0.28)
        : hexAlpha(theme.stale, 0.22)
      : defaultFill);
  const stroke =
    (typeof dyn.values['symbol.stroke'] === 'string' ? dyn.values['symbol.stroke'] : null) ||
    style.stroke ||
    (degraded ? stateColor(primaryState, theme) : theme.text);
  const accentColor =
    (typeof dyn.values['symbol.fill'] === 'string' ? dyn.values['symbol.fill'] : null) ||
    theme.accent;
  const opacity = typeof dyn.values['symbol.opacity'] === 'number' ? dyn.values['symbol.opacity'] : style.opacity ?? 1;
  const rotation = typeof dyn.values['symbol.rotation'] === 'number' ? dyn.values['symbol.rotation'] : 0;

  let fillFraction = 0;
  if (typeof dyn.values['symbol.fill_fraction'] === 'number') {
    fillFraction = Math.max(0, Math.min(1, dyn.values['symbol.fill_fraction']));
  } else if (levelSeries && isNumber(levelSeries.latest?.value)) {
    const lo = isNumber(style.min) ? style.min : 0;
    const hi = isNumber(style.max) && style.max > lo ? style.max : 100;
    fillFraction = Math.max(0, Math.min(1, (levelSeries.latest.value - lo) / (hi - lo)));
  }

  const anim = !degraded && !prefersReducedMotion() ? String(dyn.values['symbol.animation'] || 'none') : 'none';
  const animSpeed = typeof dyn.values['symbol.animation_speed'] === 'number' ? dyn.values['symbol.animation_speed'] : 1;
  const animDur = `${(2.4 / Math.max(0.25, animSpeed)).toFixed(2)}s`;

  const displayLabel =
    (typeof dyn.values['frame.title_text'] === 'string' && dyn.values['frame.title_text']) ||
    object.label ||
    manifest.display_name;
  const textColor =
    (typeof dyn.values['frame.text_color'] === 'string' ? dyn.values['frame.text_color'] : null) ||
    style.text_color ||
    theme.text;

  const badgeVal = primarySeries?.latest?.value;
  const configuredReadouts = readouts !== undefined;
  const hasRows = configuredReadouts ? (readouts?.length ?? 0) > 0 : style.show_value && series.length > 0;
  // A legacy symbol keeps its old behaviour: nothing renders on a box too short for the badge.
  const showTag = configuredReadouts
    ? hasRows || (style.show_label && height >= 42)
    : (style.show_label || (style.show_value && series.length > 0)) && height >= 42;

  return (
    <div
      className={anim === 'slow_blink' ? 'fx-w-blink' : undefined}
      style={{
        width,
        height,
        position: 'relative',
        opacity,
        filter: degraded && series.length > 0 ? 'saturate(0.75)' : undefined,
      }}
    >
      <svg
        width="100%"
        height="100%"
        viewBox={`${vx} ${vy} ${vw} ${vh}`}
        preserveAspectRatio="none"
        style={{ overflow: 'visible', display: 'block' }}
        aria-label={displayLabel}
      >
        <g transform={rotation ? `rotate(${rotation} ${vx + vw / 2} ${vy + vh / 2})` : undefined}>
          <SymbolDrawing {...{ manifest, style, fill, stroke, accentColor, variant, anim, animDur, fillFraction }} />
        </g>

        {showPorts &&
          manifest.ports.map((port) => {
            const [x, y] = normalizedPort(manifest, port);
            const px = vx + x * vw;
            const py = vy + y * vh;
            return (
              <circle
                key={port.id}
                cx={px}
                cy={py}
                r={Math.max(3, Math.min(vw, vh) * 0.045)}
                fill={theme.accent}
                stroke={theme.surface}
                strokeWidth={1.5}
                style={{ cursor: 'crosshair' }}
                tabIndex={0}
                role="button"
                aria-label={`Port ${port.id}`}
                onMouseDown={(e) => e.stopPropagation()}
                onKeyDown={(e) => {
                  if (e.key !== 'Enter' && e.key !== ' ') return;
                  e.preventDefault();
                  e.stopPropagation();
                  onPortClick?.(port.id, e);
                }}
                onClick={(e) => {
                  e.stopPropagation();
                  onPortClick?.(port.id, e);
                }}
              >
                <title>Port: {port.id}</title>
              </circle>
            );
          })}
      </svg>

      {degraded && series.length > 0 && (
        <span
          role="img"
          aria-label={`Quality ${primaryState}`}
          title={`Quality ${primaryState}`}
          style={{
            position: 'absolute',
            top: -4,
            right: -4,
            width: 9,
            height: 9,
            borderRadius: '50%',
            background: stateColor(primaryState, theme),
            border: `1.5px solid ${theme.surface}`,
          }}
        />
      )}

      {showTag && (
        <div
          style={{
            position: 'absolute',
            left: '50%',
            top: '100%',
            transform: 'translateX(-50%)',
            marginTop: 2,
            whiteSpace: 'nowrap',
            textAlign: 'center',
            pointerEvents: 'none',
            lineHeight: 1.15,
          }}
        >
          {style.show_label && displayLabel && (
            <div style={{ fontSize: Math.max(9, Math.min(14, style.font_size - 2)), fontWeight: 600, color: textColor }}>
              {displayLabel}
            </div>
          )}
          {!configuredReadouts && style.show_value && series.length > 0 && (
            <div
              style={{
                fontSize: Math.max(9, Math.min(14, style.font_size - 1)),
                fontWeight: 700,
                color: degraded ? theme.text_muted : accentColor,
                fontVariantNumeric: 'tabular-nums',
                background: hexAlpha(theme.surface, 0.85),
                padding: '0 4px',
                borderRadius: 4,
              }}
            >
              {formatValue(badgeVal, { decimals: 1, unit: primarySeries?.unit, showUnit: true })}
            </div>
          )}
          {configuredReadouts &&
            (readouts || []).map((s) => {
              const state = s.latest?.state ?? 'unknown';
              return (
                <div
                  key={s.binding.id}
                  title={`${s.label}: ${formatValue(s.latest?.value, { unit: s.unit, showUnit: true })}`}
                  style={{
                    display: 'flex',
                    alignItems: 'baseline',
                    justifyContent: 'center',
                    gap: 4,
                    fontSize: Math.max(9, Math.min(13, style.font_size - 1.5)),
                    background: hexAlpha(theme.surface, 0.85),
                    padding: '0 4px',
                    borderRadius: 4,
                    lineHeight: 1.2,
                    maxWidth: 200,
                    overflow: 'hidden',
                  }}
                >
                  <span style={{ color: theme.text_muted, overflow: 'hidden', textOverflow: 'ellipsis' }}>{s.label}</span>
                  <span
                    style={{
                      fontWeight: 700,
                      color: state === 'good' ? textColor : stateColor(state, theme),
                      fontVariantNumeric: 'tabular-nums',
                    }}
                  >
                    {formatValue(s.latest?.value, { unit: s.unit, showUnit: true })}
                  </span>
                </div>
              );
            })}
        </div>
      )}
    </div>
  );
};


type DrawingProps = {
  manifest: SymbolManifest;
  style: Partial<CanvasObject['style']>;
  fill: string;
  stroke: string;
  accentColor: string;
  variant: string;
  anim?: string;
  animDur?: string;
  fillFraction?: number;
};

export function SymbolDrawing({
  manifest, style, fill, stroke, accentColor, variant, anim, animDur, fillFraction = 0,
}: DrawingProps) {
  const clipId = useId();
  const [, , vw, vh] = manifest.view_box;
  return manifest.primitives.map((p, idx) => {
    if (p.kind === 'fill_clip') {
      const x = p.x ?? 0;
      const y = p.y ?? 0;
      const w = p.w ?? vw;
      const h = p.h ?? vh;
      const rx = p.rx ?? 2;
      const dir = p.direction || style.fill_direction || 'bottom_up';
      const fh = dir === 'left_right' ? h : h * fillFraction;
      const fw = dir === 'left_right' ? w * fillFraction : w;
      const fy = dir === 'left_right' ? y : y + (h - fh);
      return (
        <g key={idx}>
          <defs>
            <clipPath id={`${clipId}-${idx}`}>
              <rect x={x} y={y} width={w} height={h} rx={rx} />
            </clipPath>
          </defs>
          <rect
            x={x}
            y={fy}
            width={fw}
            height={fh}
            fill={hexAlpha(accentColor, 0.55)}
            clipPath={`url(#${clipId}-${idx})`}
          />
        </g>
      );
    }

    const isAccent = p.role === 'accent';
    const isStrokeOnly = ['stroke', 'detail', 'gas', 'meal', 'muted'].includes(p.role || '');
    const ink = variant === 'outline' ? stroke : (
      p.role === 'gas' ? '#0284C7' : p.role === 'meal' ? '#D97706' :
      p.role === 'detail' ? accentColor : p.role === 'frame' || p.role === 'muted' ? hexAlpha(stroke, 0.45) : stroke
    );
    const isRotor = p.role === 'rotor';
    const isFlow = anim === 'flow' && isStrokeOnly;
    const sw = (p.stroke_width ?? style.stroke_width ?? 2) * (variant === 'flat' ? 0.6 : 1);
    const commonProps: React.SVGAttributes<SVGElement> = {
      fill: isStrokeOnly || variant === 'outline' ? 'none' :
        p.role === 'solid_accent' ? accentColor : isAccent ? hexAlpha(accentColor, 0.35) : fill,
      stroke: sw === 0 ? 'none' : ink,
      strokeWidth: sw,
      strokeLinecap: 'round',
      strokeLinejoin: 'round',
      strokeDasharray: p.dash || style.dash || undefined,
      className: isRotor && anim === 'rotate' ? 'fx-sym-rotate' : isFlow ? 'fx-sym-flow' : undefined,
      style: isRotor && anim === 'rotate' ? { animationDuration: animDur } : undefined,
    };

    switch (p.kind) {
      case 'rect':
        return <rect key={idx} x={p.x} y={p.y} width={p.w} height={p.h} rx={p.rx} {...commonProps} />;
      case 'circle':
        return <circle key={idx} cx={p.cx} cy={p.cy} r={p.r} {...commonProps} />;
      case 'ellipse':
        return <ellipse key={idx} cx={p.cx} cy={p.cy} rx={p.rx} ry={p.ry} {...commonProps} />;
      case 'line':
        return <line key={idx} x1={p.x1} y1={p.y1} x2={p.x2} y2={p.y2} {...commonProps} fill="none" />;
      case 'polyline':
        return <polyline key={idx} points={(p.points || []).map((pt) => pt.join(',')).join(' ')} {...commonProps} fill="none" />;
      case 'polygon':
        return <polygon key={idx} points={(p.points || []).map((pt) => pt.join(',')).join(' ')} {...commonProps} />;
      case 'path':
        return <path key={idx} d={p.d} {...commonProps} />;
      default:
        return null;
    }
  });
}
