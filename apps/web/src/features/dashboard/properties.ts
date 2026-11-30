/**
 * Dynamic Property Engine (§17): pure client-side evaluator for widget & symbol property bindings.
 *
 * Strictly one-way visual overrides (source -> rule/linear_scale/format -> display properties).
 * Rejects any unsafe strings, scripts, URLs, or CSS injection vectors.
 */
import type { PropertyBinding, PropertyRuleWhen, SeriesData, ThemeTokens } from './types';
import { formatValue, isNumber } from './format';

const HEX_COLOR = /^#[0-9A-Fa-f]{6}$/;
const UNSAFE_TEXT = /(<\s*script|javascript\s*:|expression\s*\(|url\s*\(|\bon[a-z]+\s*=)/i;
const ALLOWED_ANIMATIONS = new Set(['none', 'slow_blink', 'rotate', 'flow']);

export function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
}

export function sanitizeHexColor(v: unknown, fallback: string): string {
  return typeof v === 'string' && HEX_COLOR.test(v) ? v.toUpperCase() : fallback;
}

export function sanitizeText(v: unknown, maxLen = 200): string {
  const s = v === null || v === undefined ? '' : String(v);
  if (UNSAFE_TEXT.test(s)) return '';
  return s.slice(0, maxLen);
}

function coerceScalar(v: unknown): number | string | boolean | null {
  if (v === null || v === undefined) return null;
  if (typeof v === 'boolean' || typeof v === 'string') return v;
  if (isNumber(v)) return v;
  return String(v);
}

export function matchRuleWhen(when: PropertyRuleWhen, rawValue: unknown): boolean {
  const v = coerceScalar(rawValue);
  if (v === null) return false;

  switch (when.op) {
    case 'eq':
      return v === when.value || (typeof v === 'number' && typeof when.value === 'number' && Math.abs(v - when.value) < 1e-12);
    case 'ne':
      return v !== when.value;
    case 'lt':
      return isNumber(v) && isNumber(when.value) && v < when.value;
    case 'lte':
      return isNumber(v) && isNumber(when.value) && v <= when.value;
    case 'gt':
      return isNumber(v) && isNumber(when.value) && v > when.value;
    case 'gte':
      return isNumber(v) && isNumber(when.value) && v >= when.value;
    case 'between': {
      if (!isNumber(v) || !isNumber(when.from) || !isNumber(when.to)) return false;
      const inc = when.inclusive !== false;
      return inc ? v >= when.from && v <= when.to : v > when.from && v < when.to;
    }
    case 'in':
      return Array.isArray(when.values) && when.values.some((item) => item === v);
    default:
      return false;
  }
}

export interface EvaluatedProperty {
  value: unknown;
  degraded: boolean;
  markedLastKnown: boolean;
}

export function evaluatePropertyBinding(pb: PropertyBinding, series: SeriesData | undefined | null): EvaluatedProperty {
  const fallback = pb.default;
  if (!pb.enabled) return { value: fallback, degraded: false, markedLastKnown: false };
  if (!series || series.error || !series.latest) {
    return { value: fallback, degraded: true, markedLastKnown: false };
  }

  const st = series.latest.state;
  const isBad = st === 'bad' || st === 'no_data' || st === 'unknown' || st === 'stale';
  const raw = series.latest.value;

  if (isBad || raw === null || raw === undefined) {
    if (pb.bad_quality === 'unknown' || raw === null || raw === undefined) {
      return { value: fallback, degraded: true, markedLastKnown: false };
    }
    // last_known_marked: still evaluate using last known value, but mark degraded
  }

  let result: unknown = fallback;

  if (pb.mode === 'direct') {
    result = raw;
  } else if (pb.mode === 'rules') {
    const matched = (pb.rules || []).find((r) => matchRuleWhen(r.when, raw));
    result = matched ? matched.then : fallback;
  } else if (pb.mode === 'linear_scale') {
    const ls = pb.linear_scale;
    if (ls && isNumber(raw) && ls.input_max > ls.input_min) {
      let ratio = (raw - ls.input_min) / (ls.input_max - ls.input_min);
      if (ls.clamp) ratio = Math.min(1, Math.max(0, ratio));
      result = ls.output_min + ratio * (ls.output_max - ls.output_min);
    }
  } else if (pb.mode === 'format') {
    const tpl = sanitizeText(pb.format || '{value}', 200);
    const valStr = isNumber(raw)
      ? formatValue(raw, { decimals: null, unit: null, showUnit: false })
      : raw === null || raw === undefined
        ? '—'
        : String(raw);
    const unitStr = series.unit || '';
    const labelStr = series.label || '';
    result = sanitizeText(
      tpl.replace(/\{value\}/g, valStr).replace(/\{unit\}/g, unitStr).replace(/\{label\}/g, labelStr),
      200,
    );
  }

  // Target-specific output sanitization
  if (pb.target === 'symbol.animation') {
    result = typeof result === 'string' && ALLOWED_ANIMATIONS.has(result) ? result : 'none';
    if (prefersReducedMotion()) result = 'none';
  } else if (pb.target.endsWith('_color') || pb.target === 'symbol.fill' || pb.target === 'symbol.stroke') {
    result = HEX_COLOR.test(String(result || '')) ? String(result).toUpperCase() : fallback;
  } else if (pb.target === 'symbol.opacity' || pb.target === 'symbol.fill_fraction') {
    result = isNumber(result) ? Math.min(1, Math.max(0, result)) : fallback;
  } else if (pb.target === 'symbol.rotation') {
    result = isNumber(result) ? Math.min(360, Math.max(-360, result)) : fallback;
  } else if (pb.target === 'symbol.animation_speed') {
    result = isNumber(result) ? Math.min(4, Math.max(0.25, result)) : fallback;
  } else if (pb.target === 'symbol.visible' || pb.target === 'chart.series_visible') {
    result = typeof result === 'boolean' ? result : Boolean(result);
  } else if (pb.target.endsWith('_text') || pb.target === 'symbol.icon_state') {
    result = sanitizeText(result, 200);
  }

  return {
    value: result,
    degraded: isBad,
    markedLastKnown: isBad && pb.bad_quality === 'last_known_marked' && raw !== null && raw !== undefined,
  };
}

export interface ResolvedVisualProps {
  values: Record<string, unknown>;
  degraded: boolean;
  markedLastKnown: boolean;
}

export function evaluatePropertyBindings(
  bindings: PropertyBinding[] | undefined,
  seriesList: SeriesData[],
): ResolvedVisualProps {
  if (!bindings?.length) return { values: {}, degraded: false, markedLastKnown: false };
  const byId = new Map<string, SeriesData>();
  for (const s of seriesList) {
    if (s.binding?.id) byId.set(s.binding.id, s);
  }
  const values: Record<string, unknown> = {};
  let degraded = false;
  let markedLastKnown = false;
  for (const pb of bindings) {
    if (!pb.enabled) continue;
    const src = pb.binding_id ? byId.get(pb.binding_id) : seriesList[0];
    const ev = evaluatePropertyBinding(pb, src);
    values[pb.target] = ev.value;
    if (ev.degraded) degraded = true;
    if (ev.markedLastKnown) markedLastKnown = true;
  }
  return { values, degraded, markedLastKnown };
}

export interface FramePropertyOverrides {
  titleText?: string;
  textColor?: string;
  backgroundColor?: string;
  borderColor?: string;
  contentText?: string;
  seriesVisible?: boolean;
  degraded: boolean;
  markedLastKnown: boolean;
}

export function resolveFrameOverrides(
  propertyBindings: PropertyBinding[] | undefined,
  seriesList: SeriesData[],
  _theme?: ThemeTokens,
): FramePropertyOverrides {
  const { values, degraded, markedLastKnown } = evaluatePropertyBindings(propertyBindings, seriesList);
  const out: FramePropertyOverrides = { degraded, markedLastKnown };
  if (typeof values['frame.title_text'] === 'string' && values['frame.title_text']) out.titleText = values['frame.title_text'];
  if (typeof values['frame.text_color'] === 'string' && HEX_COLOR.test(values['frame.text_color'])) out.textColor = values['frame.text_color'];
  if (typeof values['frame.background_color'] === 'string' && HEX_COLOR.test(values['frame.background_color'])) out.backgroundColor = values['frame.background_color'];
  if (typeof values['frame.border_color'] === 'string' && HEX_COLOR.test(values['frame.border_color'])) out.borderColor = values['frame.border_color'];
  if (typeof values['content.text'] === 'string') out.contentText = values['content.text'];
  if (typeof values['chart.series_visible'] === 'boolean') out.seriesVisible = values['chart.series_visible'];
  return out;
}
