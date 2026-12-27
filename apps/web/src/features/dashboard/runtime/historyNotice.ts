/** Summarize limitations of retained history requests independently of live
 * subscription health. No note is a claim of complete source coverage. */
type HistoryItem = {
  refs: number;
  error: string | null;
  data: {
    status: string;
    fidelity: string;
    truncated: boolean;
    next_cursor: string | null;
    downsampled: boolean;
  } | null;
};

export function historyNotice(entries: Iterable<HistoryItem>): string {
  let errors = 0, missing = 0, snapshots = 0, partial = 0, reduced = 0, fallback = 0;
  for (const entry of entries) {
    if (entry.refs <= 0) continue;
    const h = entry.data;
    if (entry.error || (h && h.status !== 'OK' && h.status !== 'PARTIAL' && h.status !== 'NO_DATA')) errors++;
    if (!h) continue;
    if (h.status === 'NO_DATA') missing++;
    if (h.status === 'PARTIAL' || h.truncated || h.next_cursor) partial++;
    if (h.fidelity === 'model_snapshots') snapshots++;
    if (h.fidelity === 'postgres_fallback') fallback++;
    if (h.downsampled) reduced++;
  }
  return [
    errors && `Failed or unavailable requests · ${errors}`,
    missing && `No samples in this range · ${missing}`,
    snapshots && `Recent model snapshots only · ${snapshots}`,
    partial && `Partial results or point limits · ${partial}`,
    fallback && `Fallback history · ${fallback}`,
    reduced && `Bucket averages · ${reduced}`,
  ].filter(Boolean).join('\n');
}
