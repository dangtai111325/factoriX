import type { ReplicationGapPage, SyncStatusResponse } from '../../features/edge';

export type SyncTab = 'policies' | 'progress' | 'backfill' | 'health';

// Only the first list may default to its first item. An empty string after a
// disappearance requires an explicit choice, even when that peer returns.
export function pinOrigin(previous: string | null, edges: SyncStatusResponse['edges']): string | null {
  if (previous === null) return edges?.[0]?.origin_installation_id ?? null;
  return edges?.some((edge) => edge.origin_installation_id === previous) ? previous : '';
}

export function queueOrigin(status: SyncStatusResponse | null, origin?: string): string {
  if (!origin) return status?.role === 'EDGE' ? status.display_name : 'Unknown origin';
  const edge = status?.edges?.find((item) => item.origin_installation_id === origin);
  if (!edge) return origin;
  const prefix = origin.slice(0, 8);
  const ambiguous = status?.edges?.some((other) => other.origin_installation_id !== origin &&
    other.label === edge.label && other.origin_installation_id.startsWith(prefix));
  return `${edge.label} · ${ambiguous ? origin : prefix}`;
}

export function gapOrigin(status: SyncStatusResponse | null, origin: string): string {
  return status?.installation_id === origin ? status.display_name : queueOrigin(status, origin);
}

export function gapCount(page: ReplicationGapPage, offset: number): string {
  const count = page.items.length;
  if (page.total == null) return `${count} shown · total unavailable`;
  const range = count ? `${offset + 1}–${offset + count}` : '0';
  const open = page.unresolved == null ? '' : ` · ${page.unresolved} unresolved`;
  return `${range} of ${page.total} groups${open}`;
}

export function canCancelBackfill(status: string): boolean {
  return status === 'QUEUED' || status === 'RUNNING' || status === 'PAUSED';
}

export function cancelResult(status: string): string {
  return status === 'CANCELED' ? 'Backfill job canceled.' : `Backfill job was not canceled. Current status: ${status}.`;
}

// Avoid scanning the full inbox or outbox for an unrelated tab.
export async function readSyncTab<S, P, B>(tab: SyncTab, status: () => Promise<S>,
  progress: () => Promise<P>, backfills: () => Promise<B>) {
  const [summary, queues, jobs] = await Promise.all([
    status(), tab === 'progress' ? progress() : null, tab === 'backfill' ? backfills() : null,
  ]);
  return { summary, queues, jobs };
}

/** Scope both the preview and the retry key to exactly what will be sent.
 * Local Edge requests omit origin_installation_id, so include the local ID too.
 */
export function backfillQuery(
  installation: string, origin: string, mode: string, fromDate: string, toDate: string,
  selector: Record<string, unknown>,
) {
  const from = new Date(fromDate);
  const to = new Date(toDate);
  if (!Number.isFinite(+from) || !Number.isFinite(+to) || from >= to) return null;
  const payload = {
    origin_installation_id: origin || undefined, history_mode: mode,
    from_ts: from.toISOString(), to_ts: to.toISOString(), selector,
  };
  return { payload, key: JSON.stringify([installation, payload]) };
}

export interface BackfillIntent {
  key: string;
  clientRequestId: string;
}

export function backfillIntent(previous: BackfillIntent | null, key: string): BackfillIntent {
  if (previous?.key === key) return previous;
  // getRandomValues also works on an HTTP demo host without crypto.randomUUID.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return { key, clientRequestId: Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('') };
}

export function currentPreview<T>(preview: { key: string; value: T } | null, key: string | null): T | null {
  return preview && preview.key === key ? preview.value : null;
}
