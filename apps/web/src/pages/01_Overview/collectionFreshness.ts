import { normalizeQuality } from '../../lib/format';

interface FreshnessSummary {
  active: number;
  stale: number;
  delayed: number;
  nodata: number;
  unknown: number;
  noConnection: number;
}

interface FreshnessNotice {
  tone: 'warning' | 'neutral';
  label: string;
  hint: string;
}

/** Freshness and source quality are independent: e.g. a BAD observation can also be stale. */
export function summarizeSignalFreshness(signals: ReadonlyArray<{ quality?: unknown; freshness?: unknown }>): FreshnessSummary {
  const summary: FreshnessSummary = { active: 0, stale: 0, delayed: 0, nodata: 0, unknown: 0, noConnection: 0 };
  for (const signal of signals) {
    const quality = normalizeQuality(signal.quality);
    const freshness = String(signal.freshness ?? '').toUpperCase();
    if (quality === 'PAUSED' || quality === 'DISABLED') continue;
    summary.active++;
    if (quality === 'NO_CONNECTION') summary.noConnection++;
    else if (freshness === 'STALE' || quality === 'STALE') summary.stale++;
    else if (freshness === 'DELAYED') summary.delayed++;
    else if (freshness === 'NO_DATA' || quality === 'NO_DATA') summary.nodata++;
    else if (freshness !== 'FRESH' && (freshness !== '' || quality !== 'GOOD')) summary.unknown++;
  }
  return summary;
}

export function signalFreshnessNotice(summary: FreshnessSummary, ready: boolean): FreshnessNotice | null {
  if (!ready) return { tone: 'neutral', label: 'Checking signal freshness', hint: 'Waiting for the latest signal values.' };
  if (summary.noConnection > 0) {
    return { tone: 'neutral', label: 'Signal freshness unknown', hint: 'Signal status is unavailable.' };
  }
  if (summary.active === 0) {
    return { tone: 'neutral', label: 'No active signals', hint: 'There are no signals currently expected to collect.' };
  }
  const affected = [
    summary.stale ? `${summary.stale} stale` : '',
    summary.delayed ? `${summary.delayed} delayed` : '',
    summary.nodata ? `${summary.nodata} without data` : '',
    summary.unknown ? `${summary.unknown} unknown` : '',
  ].filter(Boolean);
  if (affected.length > 0) {
    return {
      tone: summary.stale || summary.delayed || summary.nodata ? 'warning' : 'neutral',
      label: summary.stale > 0 ? 'Data stale' : summary.delayed > 0 ? 'Data delayed' : summary.nodata > 0 ? 'Waiting for signal data' : 'Signal freshness unknown',
      hint: `Active connections are online. Of ${summary.active} active signals: ${affected.join(' · ')}.`,
    };
  }
  return null;
}
