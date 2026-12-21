import type { QualitySummary } from './signalSummary';

interface FreshnessNotice {
  tone: 'warning' | 'neutral';
  label: string;
  hint: string;
}

export function signalFreshnessNotice(summary: QualitySummary, ready: boolean): FreshnessNotice | null {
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
  ].filter(Boolean);
  if (affected.length > 0) {
    return {
      tone: 'warning',
      label: summary.stale > 0 ? 'Data stale' : summary.delayed > 0 ? 'Data delayed' : 'Waiting for signal data',
      hint: `Active connections are online. Of ${summary.active} active signals: ${affected.join(' · ')}.`,
    };
  }
  return null;
}
