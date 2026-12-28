import type { HistoryData, SeriesData } from '../types';
import { isNumber } from '../format';
import { gapThreshold, isNumericSeries, numericPoints, pairByTime, unitOf } from './data';
import { rawHistoryIssue } from './envelope';

export type DeviationMode = 'absolute' | 'percent' | 'ratio';
interface Settings {
  mode: DeviationMode;
  constant: number | null;
  tolerance: number;
  start: number;
  end: number;
}

interface Detail {
  actual: number;
  reference: number;
  referenceTime: number | null;
}

function sampleIssue(source: SeriesData, role: string): string | null {
  if (source.error || !isNumericSeries(source)) return role + ' must resolve to a numeric source.';
  if (!source.history || source.history.status === 'NO_DATA') return role + ' has no history in this interval. Check recording or change the range.';
  const problem = rawHistoryIssue(source.history);
  if (problem) return role + ' · ' + problem;
  const h = source.history;
  if (h.points.some((p, i) => !isNumber(p.t) || (i > 0 && p.t <= h.points[i - 1].t))) {
    return role + ' needs distinct, increasing timestamps.';
  }
  const quality = h.qualitySegments ?? [];
  if (quality.some((seg, i) => !isNumber(seg.start) || !isNumber(seg.end) || seg.end <= seg.start ||
      (i > 0 && seg.start < quality[i - 1].end))) return role + ' has invalid quality intervals.';
  return null;
}

function samples(history: HistoryData, range: Settings) {
  const points = numericPoints(history.points).filter(p => p.t >= range.start && p.t < range.end);
  const breaks = history.qualitySegments?.filter(seg => seg.quality !== 'GOOD') ?? [];
  const cutoff = gapThreshold(points.map(p => p.t), null);
  let next = 0;
  return points.map((p, i) => {
    let gap = i > 0 && cutoff !== null && p.t - points[i - 1].t > cutoff;
    while (next < breaks.length && breaks[next].end <= p.t) {
      if (i > 0 && breaks[next].end > points[i - 1].t) gap = true;
      next++;
    }
    const good = p.q?.toUpperCase() === 'GOOD' && !(next < breaks.length && breaks[next].start <= p.t);
    return { t: p.t, value: good ? p.v : null, gap };
  });
}

function compare(actual: number, reference: number, mode: DeviationMode): number {
  if (mode === 'ratio') return actual / reference;
  const delta = actual - reference;
  if (mode === 'absolute') return delta;
  // Opposite signs near Number.MAX_VALUE can overflow the subtraction even
  // when their relative difference remains finite.
  return (Number.isFinite(delta)
    ? delta / Math.abs(reference)
    : actual / Math.abs(reference) - Math.sign(reference)) * 100;
}

export function deviationTrace(actual: SeriesData, reference: SeriesData | undefined, settings: Settings) {
  const { mode, tolerance, constant } = settings;
  const issue = sampleIssue(actual, 'Actual') || (reference && sampleIssue(reference, 'Reference'));
  if (issue) return { error: issue } as const;
  const unit = unitOf(actual)?.trim() ?? '';
  if (reference && unit !== (unitOf(reference)?.trim() ?? '')) {
    return { error: 'Use matching engineering units. Check scale and offset on both bindings.' } as const;
  }
  if (!reference && !isNumber(constant)) return { error: 'Enter a finite reference value.' } as const;
  if (!reference && constant === 0 && mode !== 'absolute') {
    return { error: 'Use a nonzero reference for percent or ratio, or select a signed difference.' } as const;
  }

  const xs = samples(actual.history!, settings);
  const ys = reference ? samples(reference.history!, settings) : null;
  // Pair timestamps before inspecting quality. A bad or missing value at the
  // exact timestamp must not borrow the nearest healthy observation.
  const indices = (samples: typeof xs) => samples.map((p, i) => ({ t: p.t, v: i, q: null }));
  const paired = new Map<number, number>();
  if (ys) {
    const { pairs } = pairByTime(indices(xs), indices(ys), tolerance);
    for (const pair of pairs) paired.set(pair.x, pair.y);
  }
  const data: Array<[number, number | null]> = [];
  const details: Array<Detail | null> = [];
  let bad = 0, zero = 0, overflow = 0, valid = 0, gaps = 0;
  const hole = (time: number) => { data.push([time, null]); details.push(null); };
  xs.forEach((x, i) => {
    const j = paired.get(i);
    if (ys && j === undefined) return hole(x.t);
    const ref = j === undefined ? null : ys![j];
    const y = ref ? ref.value : constant;
    if (!isNumber(x.value) || !isNumber(y)) {
      bad++;
      return hole(x.t);
    }
    if (y === 0 && mode !== 'absolute') {
      zero++;
      return hole(x.t);
    }
    const value = compare(x.value, y, mode);
    if (!isNumber(value)) {
      overflow++;
      return hole(x.t);
    }
    const interrupted = x.gap || ref?.gap || (j !== undefined && paired.get(i - 1) !== j - 1);
    if (i > 0 && interrupted && details[details.length - 1]) {
      hole((xs[i - 1].t + x.t) / 2);
      gaps++;
    }
    data.push([x.t, value]);
    details.push({ actual: x.value, reference: y, referenceTime: ref?.t ?? null });
    valid++;
  });
  const notes: string[] = [];
  if (bad) notes.push('Unverified or missing pairs · ' + bad);
  if (zero) notes.push('Zero reference · ' + zero + ' undefined');
  if (overflow) notes.push('Outside numeric range · ' + overflow);
  const unpaired = ys ? xs.length + ys.length - 2 * paired.size : 0;
  if (unpaired) notes.push('Unpaired readings · ' + unpaired);
  if (gaps) notes.push('Breaks in sample coverage · ' + gaps);
  if (!valid) return { error: notes.join(' · ') || 'Check the time range and pairing tolerance.' } as const;
  if (!unit) notes.push('Units unavailable · verify source units');
  return { error: null, data, details, notes, valid, unit } as const;
}

/** Plain text rows. Escape each row before inserting into the ECharts HTML tooltip. */
export function deviationReadings(detail: Detail, showInputs: boolean, format: (v: number) => string, time: (t: number) => string) {
  if (!showInputs) return [];
  const when = detail.referenceTime === null ? ' (constant)' : ' · ' + time(detail.referenceTime);
  return ['Actual ' + format(detail.actual), 'Reference ' + format(detail.reference) + when];
}
