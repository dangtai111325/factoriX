export type HistoryMode = 'operational' | 'recorded' | 'snapshot';
export type HistorySeries = { point_id: string; mode: HistoryMode; cursor?: string };
export type HistoryBody = { from: string; to: string; series: HistorySeries[]; limit: number };

export function historyModes(modes: string[] | undefined): HistoryMode[] {
  return (['operational', 'recorded', 'snapshot'] as const).filter(mode => modes?.includes(mode));
}

// datetime-local has no zone. Treat the explicitly labelled input as UTC.
export function inputUtc(value: string): string {
  if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d{1,3})?)?$/.test(value)) throw new Error('Enter a valid UTC date and time.');
  const parsed = new Date(value + 'Z');
  if (!Number.isFinite(parsed.getTime()) || parsed.toISOString().slice(0, 16) !== value.slice(0, 16)) {
    throw new Error('Enter a valid UTC date and time.');
  }
  return parsed.toISOString();
}

export function validateHistory(from: string, to: string, seriesText: string, limitText: string): HistoryBody {
  const start = inputUtc(from), end = inputUtc(to);
  if (start >= end) throw new Error('The UTC end must be after the start.');
  if (Date.parse(end) - Date.parse(start) > 31 * 86400_000) throw new Error('Choose a UTC window of at most 31 days.');
  let raw: unknown;
  try { raw = JSON.parse(seriesText); } catch { throw new Error('Series must be a JSON array.'); }
  if (!Array.isArray(raw) || !raw.length || raw.length > 20) throw new Error('Choose 1 to 20 series.');
  const limit = Number(limitText);
  if (!/^\d+$/.test(limitText) || !Number.isInteger(limit) || limit < 1 || limit > 1000 || limit * raw.length > 5000) {
    throw new Error('Limit must be 1–1000, with at most 5000 samples across series.');
  }
  const seen = new Set<string>();
  const series: HistorySeries[] = raw.map((item: unknown) => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) throw new Error('Invalid series.');
    const row = item as Record<string, unknown>;
    if (Object.keys(row).some(k => !['point_id', 'mode', 'cursor'].includes(k)) ||
      typeof row.point_id !== 'string' || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(row.point_id) ||
      (row.mode !== 'operational' && row.mode !== 'recorded' && row.mode !== 'snapshot') ||
      (row.cursor !== undefined && (typeof row.cursor !== 'string' || !row.cursor.length || row.cursor.length > 2048))) {
      throw new Error('Each series needs a canonical point UUID and a supported operational, recorded, or snapshot mode.');
    }
    const key = row.point_id + ':' + row.mode;
    if (seen.has(key)) throw new Error('Duplicate point and mode.');
    seen.add(key);
    return { point_id: row.point_id, mode: row.mode, ...(row.cursor ? { cursor: row.cursor as string } : {}) };
  });
  return { from: start, to: end, series, limit };
}

export function utcInputNow(offsetMs = 0): string {
  return new Date(Date.now() + offsetMs).toISOString().slice(0, 16);
}

export type AggregateMethod = 'min' | 'max' | 'sum' | 'avg' | 'count';
export function validateAggregate(from: string, to: string, seriesText: string, limitText: string, method: string, bucketText: string) {
  const request = validateHistory(from, to, seriesText, limitText);
  if (!['min', 'max', 'sum', 'avg', 'count'].includes(method)) throw new Error('Choose a supported aggregate method.');
  const bucket = Number(bucketText);
  if (!/^\d+$/.test(bucketText) || !Number.isInteger(bucket) || bucket < 1000 || bucket > 86400000) {
    throw new Error('Bucket size must be 1,000–86,400,000 ms.');
  }
  if (request.series.some(series => series.cursor)) throw new Error('Aggregates cannot use cursors.');
  if (Date.parse(request.to) - Date.parse(request.from) > bucket * Math.floor(5000 / request.series.length)) {
    throw new Error('Choose a larger bucket or shorter window, up to 5,000 buckets.');
  }
  return { ...request, method: method as AggregateMethod, bucket_ms: bucket };
}
