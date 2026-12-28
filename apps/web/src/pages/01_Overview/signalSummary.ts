/**
 * Signal quality summaries shared by Overview, Hierarchy and the Knowledge Graph.
 *
 * - Paused (connection paused) and disabled signals are counted apart: they are not problems and
 *   are excluded from "x of y good" (R3-CN-02).
 * - NO_CONNECTION (browser cannot reach the appliance) makes the whole summary "unknown" (R3-OV-01).
 * - `useValuesReady` keeps pages from printing "0 of N good" before the first latest values arrived
 *   (R3-KG-01).
 */
import { useEffect, useRef, useState } from 'react';
import { normalizeQuality } from '../../lib/format';
import { useApp, type LoadState } from '../../store/AppContext';

export interface QualitySummary {
  total: number;
  good: number;
  uncertain: number;
  bad: number;
  stale: number;
  nodata: number;
  paused: number;
  disabled: number;
  noConnection: number;
  /** GOOD signals whose value is late in the pipeline (server freshness DELAYED, R2-02). */
  delayed: number;
  /** IDs without a completed read or push are outside the assessed count. */
  pending: number;
  late: number;
  failed: number;
  /** Active signals whose verdict (even a verified NO_DATA) was read. */
  active: number;
}

export function summarizeQualities(signals: Array<{ quality?: unknown; freshness?: unknown; reasonCode?: string }>): QualitySummary {
  const s: QualitySummary = {
    total: signals.length,
    good: 0,
    uncertain: 0,
    bad: 0,
    stale: 0,
    nodata: 0,
    paused: 0,
    disabled: 0,
    noConnection: 0,
    delayed: 0,
    pending: 0,
    late: 0,
    failed: 0,
    active: 0,
  };
  for (const signal of signals) {
    if (signal.reasonCode === 'LATEST_READ_PENDING') { s.pending++; continue; }
    if (signal.reasonCode === 'LATEST_READ_TIMEOUT') { s.late++; continue; }
    if (signal.reasonCode === 'LATEST_READ_FAILED') { s.failed++; continue; }
    const q = normalizeQuality(signal.quality);
    if (q === 'GOOD') {
      s.good++;
      if (String(signal.freshness ?? '').toUpperCase() === 'DELAYED') s.delayed++;
    }
    else if (q === 'UNCERTAIN') s.uncertain++;
    else if (q === 'BAD') s.bad++;
    else if (q === 'STALE') s.stale++;
    else if (q === 'PAUSED') s.paused++;
    else if (q === 'DISABLED') s.disabled++;
    else if (q === 'NO_CONNECTION') s.noConnection++;
    else s.nodata++;
  }
  s.active = s.total - s.paused - s.disabled - s.pending - s.late - s.failed - s.noConnection;
  return s;
}

/** Last-resort settle time when the first latest read never finishes (it has its own request timeout). */
const SETTLE_MS = 30000;

/**
 * True once latest values can be trusted for counts: the shared load is ready and the first latest
 * read finished (or there are no signals). Before that pages show a neutral "Loading…" — never
 * "0 of N good" (R2-18: pushed snapshots arrive in chunks, a partial set is not a verdict).
 * Once true it stays true, so a later refresh never flips counts back to "Loading…".
 */
export function useValuesReady(loadState: LoadState, signals: ReadonlyArray<unknown>): boolean {
  const { latestValuesLoaded } = useApp();
  const readyRef = useRef(false);
  const [settled, setSettled] = useState(false);

  useEffect(() => {
    if (loadState !== 'ready' || settled) return;
    const timer = window.setTimeout(() => setSettled(true), SETTLE_MS);
    return () => window.clearTimeout(timer);
  }, [loadState, settled]);

  if (!readyRef.current && loadState === 'ready' && (latestValuesLoaded || signals.length === 0 || settled)) readyRef.current = true;
  return readyRef.current;
}

export type SummaryTone = 'good' | 'warning' | 'neutral' | 'loading' | 'unknown';

/** One-line text for a signal set, e.g. "52 of 56 signals good · 4 paused". */
export function qualityLine(summary: QualitySummary, ready: boolean): { text: string; tone: SummaryTone } {
  if (summary.total === 0) return { text: 'No signals bound yet', tone: 'neutral' };
  if (!ready) return { text: 'Loading signal values…', tone: 'loading' };
  if (summary.noConnection > 0) return { text: 'Signal status unknown (no connection to appliance)', tone: 'unknown' };
  const incomplete = summary.pending + summary.late + summary.failed > 0;
  const extras = [
    summary.failed ? `${summary.failed} unread` : '',
    summary.late ? `${summary.late} overdue` : '',
    summary.pending ? `${summary.pending} pending` : '',
    summary.delayed ? `${summary.delayed} delayed` : '',
    summary.paused ? `${summary.paused} paused` : '',
    summary.disabled ? `${summary.disabled} disabled` : '',
  ].filter(Boolean);
  const suffix = extras.length ? ` · ${extras.join(' · ')}` : '';
  if (summary.active === 0) {
    return { text: `${summary.total} ${summary.total === 1 ? 'signal' : 'signals'}${suffix}`, tone: incomplete ? 'warning' : 'neutral' };
  }
  const text = `${summary.good} of ${summary.active} ${incomplete ? 'checked ' : ''}${summary.active === 1 ? 'signal' : 'signals'} good${suffix}`;
  return { text, tone: !incomplete && summary.good === summary.active && summary.delayed === 0 ? 'good' : 'warning' };
}
