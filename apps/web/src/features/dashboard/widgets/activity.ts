import type { HistoryData, QualityWindow } from '../types';
import { isNumber } from '../format';
import { gapThreshold } from './data';
import { rawHistoryIssue } from './envelope';

type State = boolean | number | string;
interface Observation { start: number; end: number; value: State }
interface Activity {
  observations: Observation[];
  unavailable: QualityWindow[];
  excluded: number;
  gaps: number;
  issue: string | null;
}

function scalar(v: unknown): v is State {
  return typeof v === 'boolean' || typeof v === 'string' || isNumber(v);
}

/** Derive only adjacent, supported intervals. A single instant has no known
 * duration. A fresh latest value cannot fill the tail of an earlier query. */
export function observedActivity(history: HistoryData | null, range: { start: number; end: number }): Activity {
  const result: Activity = { observations: [], unavailable: [], excluded: 0, gaps: 0, issue: rawHistoryIssue(history) };
  if (!history || result.issue) return result;
  const quality = history.qualitySegments ?? [];
  if (quality.some((q, i) => !isNumber(q.start) || !isNumber(q.end) || q.start >= q.end ||
      (i > 0 && q.start < quality[i - 1].end))) {
    result.issue = 'Invalid quality intervals. Review the source history.';
    return result;
  }
  for (const segment of quality) {
    if (segment.quality === 'GOOD') continue;
    const start = Math.max(range.start, segment.start), end = Math.min(range.end, segment.end);
    if (start < end) result.unavailable.push({ ...segment, start, end });
  }

  const points = history.points.filter(p => p.t >= range.start && p.t < range.end);
  if (points.some((p, i) => i > 0 && points[i - 1].t >= p.t)) {
    result.issue = 'Distinct increasing timestamps are required for state changes.';
    return result;
  }
  // A single long silence cannot establish the source cadence on its own.
  const threshold = points.length >= 4 ? gapThreshold(points.map(p => p.t), null) : null;
  let qi = 0;
  let previous: Observation | null = null;
  for (const point of points) {
    while (qi < quality.length && quality[qi].end <= point.t) qi++;
    const at = quality[qi]?.start <= point.t ? quality[qi] : undefined;
    if (point.q?.toUpperCase() !== 'GOOD' || !scalar(point.v) || (at && at.quality !== 'GOOD')) {
      previous = null;
      result.excluded++;
      continue;
    }
    if (previous) {
      const dt = point.t - previous.end;
      const before = quality[qi - 1];
      const verified = (at && at.start <= previous.end) ||
        (before?.quality === 'GOOD' && before.start <= previous.end && before.end >= point.t);
      // A response can be followed by newer live points. Outside the response
      // horizon, accept only a measured cadence, never an earlier stale period.
      const afterHistory = !quality.length || previous.end >= quality[quality.length - 1].end;
      const adjacent = (verified || (afterHistory && threshold !== null)) && (threshold === null || dt <= threshold);
      if (adjacent) {
        previous.end = point.t;
        if (previous.value === point.v) continue;
      } else {
        result.gaps++;
      }
    }
    previous = { start: point.t, end: point.t, value: point.v };
    result.observations.push(previous);
  }
  return result;
}
