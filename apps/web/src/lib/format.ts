import { displayNumber, displayTimestamp } from './displayFormat'
/** Display helpers for live values, qualities and timestamps (no rounding of received values). */
import { serverNowMs } from './liveStream'

/**
 * PAUSED: the signal's connection is paused (server effective_status, R3-CN-02) — neutral, not an error.
 * NO_CONNECTION: client-side only, the browser cannot reach the appliance (R3-OV-01) — status unknown.
 */
export const QUALITY_CODES = ['GOOD', 'UNCERTAIN', 'BAD', 'STALE', 'NO_DATA', 'DISABLED', 'PAUSED', 'NO_CONNECTION'] as const
export type QualityCode = (typeof QUALITY_CODES)[number]

/** Normalise an effective status from the API into one of QUALITY_CODES. */
export function normalizeQuality(value: unknown): QualityCode {
  const raw = String(value ?? '').trim().toUpperCase()
  const code = raw.includes('.') ? raw.slice(raw.lastIndexOf('.') + 1) : raw
  if ((QUALITY_CODES as readonly string[]).includes(code)) return code as QualityCode
  if (code === '' || code === 'UNKNOWN' || code === 'NONE') return 'NO_DATA'
  return 'BAD'
}

const qualityPercent = (ratio: number) => displayNumber(ratio, { style: 'percent', maximumFractionDigits: 2 })

/** Reserve 0% and 100% for exact counts, even in very large fleets. */
export function formatGoodQualityPercent(good: number, active: number): string {
  if (active <= 0 || good < 0 || good > active) return '—'
  const ratio = good / active
  if (good > 0 && ratio < 0.0001) return '<' + qualityPercent(0.0001)
  if (good < active && ratio > 0.9999) return '>' + qualityPercent(0.9999)
  return qualityPercent(ratio)
}

export const QUALITY_LABEL: Record<QualityCode, string> = {
  GOOD: 'Good',
  UNCERTAIN: 'Uncertain',
  BAD: 'Bad',
  STALE: 'Stale',
  NO_DATA: 'No data',
  DISABLED: 'Disabled',
  PAUSED: 'Paused',
  NO_CONNECTION: 'Unknown',
}

/** Tooltip / helper text for the two neutral states that are not data problems. */
export const QUALITY_HINT: Partial<Record<QualityCode, string>> = {
  PAUSED: 'The connection of this signal is paused. Resume it to collect again.',
  NO_CONNECTION: 'The browser cannot reach the appliance. The current value is unavailable.',
  DISABLED: 'This signal is disabled and does not collect.',
}

/** Neutral states: shown gray, never counted as problems. */
export function isNeutralQuality(code: string): boolean {
  return code === 'PAUSED' || code === 'NO_CONNECTION' || code === 'DISABLED'
}

/**
 * Format a received value for display without losing precision:
 * numbers are shown exactly as JavaScript received them (0.080123 stays 0.080123, 88 stays 88),
 * null / undefined become an em dash, strings are shown verbatim, objects as compact JSON.
 */
export function formatValue(value: unknown): string {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return String(value)
    // Avoid exponent notation for ordinary magnitudes while keeping every received digit.
    const text = String(value)
    if (!/e/i.test(text)) return text
    return value.toLocaleString('en-US', { useGrouping: false, maximumSignificantDigits: 17 })
  }
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  if (typeof value === 'string') return value === '' ? '""' : value
  try {
    return JSON.stringify(value)
  } catch {
    return String(value)
  }
}

/**
 * Current value for tables and cards. The last value stays visible when it is late (DELAYED, shown
 * as GOOD + "Delayed N s") or old (STALE: dimmed + Stale badge + age) — the operator must still see
 * the last known value (R1-10). It is hidden only when there is no trustworthy value: BAD, no data,
 * disabled signal.
 */
export function formatCurrentSignalValue(value: unknown, quality: unknown, enabled = true): string {
  const status = normalizeQuality(quality)
  if (enabled && typeof value === 'number' && Number.isFinite(value) &&
      (status === 'GOOD' || status === 'UNCERTAIN' || status === 'STALE' || status === 'PAUSED')) {
    return displayNumber(value, { maximumSignificantDigits: 17 })
  }
  return formatValue(enabled && (status === 'GOOD' || status === 'UNCERTAIN' || status === 'STALE' || status === 'PAUSED') ? value : null)
}

/** The value is shown but is not current: render it dimmed next to its badge. */
export function isDimmedValue(quality: unknown, freshness?: unknown): boolean {
  const status = normalizeQuality(quality)
  return status === 'STALE' || status === 'PAUSED' || String(freshness ?? '').toUpperCase() === 'DELAYED'
}

/** "Delayed 34 s" when the server says the value is current at the source but late in the pipeline. */
export function delayLabel(freshness: unknown, lastAcquiredAt?: string | null, lagMs?: number | null): string | null {
  if (String(freshness ?? '').toUpperCase() !== 'DELAYED') return null
  let ms = typeof lagMs === 'number' && Number.isFinite(lagMs) ? lagMs : null
  if (lastAcquiredAt) {
    const ts = Date.parse(lastAcquiredAt)
    if (Number.isFinite(ts)) ms = serverNowMs() - ts
  }
  if (ms === null) return 'Delayed'
  const sec = Math.max(0, Math.round(ms / 1000))
  return sec < 120 ? `Delayed ${sec} s` : `Delayed ${Math.round(sec / 60)} min`
}

/**
 * Stale threshold of a signal as evaluated by the server (FreshnessService: max(2 x interval, 12 s),
 * interval = the signal interval falling back to the acquisition job interval). The browser never derives
 * it from the interval itself (a 30 s poll would get 12 s). Pass the server values in order of preference;
 * the server minimum (12 s) is used only when the server sent none (older server).
 */
export const SERVER_MIN_STALE_AFTER_MS = 12000
export function serverStaleAfterMs(...serverValues: Array<number | null | undefined>): number {
  for (const value of serverValues) {
    if (typeof value === 'number' && Number.isFinite(value) && value > 0) return value
  }
  return SERVER_MIN_STALE_AFTER_MS
}

/**
 * Freshness to render for a value (R2-02). The server verdict is used as-is, except that a FRESH verdict
 * whose own server threshold has run out (age > stale_after_ms, server clock) is no longer shown as
 * fresh: until the next server verdict arrives the value is "Delayed" (the server pushes STALE when the
 * source itself is silent). The browser never decides STALE from its own clock here.
 */
export function displayFreshness(
  serverFreshness: string | null | undefined,
  quality: unknown,
  lastAcquiredAt: string | null | undefined,
  staleAfterMs: number,
): string | undefined {
  const verdict = serverFreshness ? String(serverFreshness).toUpperCase() : undefined
  if (normalizeQuality(quality) !== 'GOOD' || (verdict && verdict !== 'FRESH') || !lastAcquiredAt) return verdict
  const ts = Date.parse(lastAcquiredAt)
  if (!Number.isFinite(ts)) return verdict
  return serverNowMs() - ts > staleAfterMs ? 'DELAYED' : verdict
}

export const DELAYED_HINT =
  'The source is being read normally, but this value reached the appliance late. The last value is shown; it updates when the backlog clears.'

/** Relative time using the server clock (heartbeat offset), so a skewed PC clock does not mislead. */
export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return '—'
  const ts = new Date(iso).getTime()
  if (Number.isNaN(ts)) return '—'
  const diffSec = Math.floor((serverNowMs() - ts) / 1000)
  if (diffSec < 0) return 'just now'
  if (diffSec < 60) return `${diffSec} s ago`
  const diffMin = Math.floor(diffSec / 60)
  if (diffMin < 60) return `${diffMin} min ago`
  const diffHour = Math.floor(diffMin / 60)
  if (diffHour < 24) return `${diffHour} h ago`
  return `${Math.floor(diffHour / 24)} d ago`
}

/** Account-local timestamp with milliseconds, e.g. 2026-11-06 10:41:25.123 */
export function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return String(iso)
  return displayTimestamp(date)
}

/**
 * Byte size in the standard binary units used everywhere in the UI (`B, KiB, MiB, GiB, TiB`), so the same
 * number never appears as `593 GB` on one screen and `5.7 GB` on another.
 * Two decimals below 10, one below 100, none from 100 up; `—` when the server did not report a size.
 */
export function formatBytes(value: number | null | undefined, precision?: number): string {
  const bytes = Number(value)
  if (value === null || value === undefined || !Number.isFinite(bytes) || bytes < 0) return '—'
  if (bytes === 0) return '0 B'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB']
  let size = bytes
  let unit = 0
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024
    unit += 1
  }
  if (unit === 0) return `${Math.round(size)} B`
  if (precision !== undefined) return `${size.toFixed(precision)} ${units[unit]}`
  if (size < 10) return `${size.toFixed(2)} ${units[unit]}`
  if (size < 100) return `${size.toFixed(1)} ${units[unit]}`
  return `${Math.round(size)} ${units[unit]}`
}
