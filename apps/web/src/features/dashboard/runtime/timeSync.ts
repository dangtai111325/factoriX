/**
 * Synchronized dashboard-wide time cursor store (§19):
 * - hoverTs: live hover crosshair across synced timeseries charts
 * - cursorA / cursorB: pinned A/B comparison cursors for Δt and Δv readouts
 * - gap-respecting nearest/linear interpolation helper for synced readout tables
 */
import type { HistoryPoint } from '../types';
import { isNumber } from '../format';

export interface TimeSyncState {
  hoverTs: number | null;
  sourceWidgetId: string | null;
  cursorA: number | null;
  cursorB: number | null;
  playbackTs: number | null;
}

export class TimeSyncStore {
  private state: TimeSyncState = {
    hoverTs: null,
    sourceWidgetId: null,
    cursorA: null,
    cursorB: null,
    playbackTs: null,
  };
  private listeners = new Set<() => void>();

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): TimeSyncState => this.state;

  private update(patch: Partial<TimeSyncState>): void {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((l) => l());
  }

  setHover(ts: number | null, widgetId: string | null): void {
    if (this.state.hoverTs === ts && this.state.sourceWidgetId === widgetId) return;
    this.update({ hoverTs: ts, sourceWidgetId: widgetId });
  }

  setCursorA(ts: number | null): void {
    this.update({ cursorA: ts });
  }

  setCursorB(ts: number | null): void {
    this.update({ cursorB: ts });
  }

  clearCursors(): void {
    this.update({ cursorA: null, cursorB: null });
  }

  setPlayback(ts: number | null): void {
    this.update({ playbackTs: ts });
  }
}

export interface InterpolatedSample {
  value: number | null;
  quality: string | null;
  ts: number | null;
  interpolated: boolean;
}

/**
 * Sample a sorted numeric point array at `targetTs` without ever crossing gaps.
 * Max gap tolerance defaults to 3 * median cadence (or `maxGapMs` if provided).
 */
export function sampleAtTime(points: HistoryPoint[], targetTs: number, maxGapMs?: number): InterpolatedSample {
  if (!points.length || !Number.isFinite(targetTs)) {
    return { value: null, quality: null, ts: null, interpolated: false };
  }
  const numPts: Array<{ t: number; v: number | null; q: string | null }> = [];
  for (const p of points) {
    if (isNumber(p.t)) numPts.push({ t: p.t, v: isNumber(p.v) ? p.v : null, q: p.q ?? null });
  }
  if (!numPts.length) return { value: null, quality: null, ts: null, interpolated: false };

  let gapLimit = maxGapMs ?? 0;
  if (!gapLimit && numPts.length >= 2) {
    const dts: number[] = [];
    for (let i = 1; i < numPts.length; i++) {
      const dt = numPts[i].t - numPts[i - 1].t;
      if (dt > 0) dts.push(dt);
    }
    dts.sort((a, b) => a - b);
    gapLimit = dts.length ? dts[dts.length >> 1] * 3 : 60_000;
  }

  // Binary search first point >= targetTs
  let lo = 0;
  let hi = numPts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (numPts[mid].t < targetTs) lo = mid + 1;
    else hi = mid;
  }

  const pHi = numPts[lo];
  const pLo = lo > 0 ? numPts[lo - 1] : null;

  if (pHi.t === targetTs) return { value: pHi.v, quality: pHi.q, ts: pHi.t, interpolated: false };
  if (!pLo) {
    return Math.abs(pHi.t - targetTs) <= (gapLimit || 60_000)
      ? { value: pHi.v, quality: pHi.q, ts: pHi.t, interpolated: false }
      : { value: null, quality: null, ts: null, interpolated: false };
  }
  if (targetTs > pHi.t) {
    return Math.abs(targetTs - pHi.t) <= (gapLimit || 60_000)
      ? { value: pHi.v, quality: pHi.q, ts: pHi.t, interpolated: false }
      : { value: null, quality: null, ts: null, interpolated: false };
  }

  const dt = pHi.t - pLo.t;
  if (dt <= 0 || (gapLimit > 0 && dt > gapLimit) || pLo.v === null || pHi.v === null) {
    // Pick nearest if close enough, otherwise honor gap (null)
    const dLo = Math.abs(targetTs - pLo.t);
    const dHi = Math.abs(pHi.t - targetTs);
    const nearest = dLo <= dHi ? pLo : pHi;
    if (Math.min(dLo, dHi) <= (gapLimit || 60_000) * 0.5 && nearest.v !== null) {
      return { value: nearest.v, quality: nearest.q, ts: nearest.t, interpolated: false };
    }
    return { value: null, quality: null, ts: null, interpolated: false };
  }

  const ratio = (targetTs - pLo.t) / dt;
  const worstQ = pLo.q === 'BAD' || pHi.q === 'BAD' ? 'BAD' : pLo.q === 'UNCERTAIN' || pHi.q === 'UNCERTAIN' ? 'UNCERTAIN' : pLo.q || pHi.q;
  return {
    value: pLo.v + (pHi.v - pLo.v) * ratio,
    quality: worstQ,
    ts: targetTs,
    interpolated: true,
  };
}

export interface WindowStats {
  count: number;
  min: number | null;
  max: number | null;
  avg: number | null;
  std: number | null;
  delta: number | null;
}

export function rangeStatsBetween(points: HistoryPoint[], tA: number, tB: number): WindowStats {
  const start = Math.min(tA, tB);
  const end = Math.max(tA, tB);
  const vals: number[] = [];
  for (const p of points) {
    if (isNumber(p.t) && p.t >= start && p.t <= end && isNumber(p.v)) vals.push(p.v);
  }
  if (!vals.length) return { count: 0, min: null, max: null, avg: null, std: null, delta: null };
  let sum = 0;
  let min = Infinity;
  let max = -Infinity;
  for (const v of vals) {
    sum += v;
    if (v < min) min = v;
    if (v > max) max = v;
  }
  const avg = sum / vals.length;
  const variance = vals.reduce((acc, v) => acc + (v - avg) ** 2, 0) / vals.length;
  return {
    count: vals.length,
    min,
    max,
    avg,
    std: Math.sqrt(variance),
    delta: vals[vals.length - 1] - vals[0],
  };
}
