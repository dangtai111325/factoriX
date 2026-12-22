import type { SyncStatusResponse } from '../../features/edge';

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
  return edge ? `${edge.label} · ${origin.slice(0, 8)}` : origin;
}

// Avoid scanning the full inbox or outbox for an unrelated tab.
export async function readSyncTab<S, P, B>(tab: SyncTab, status: () => Promise<S>,
  progress: () => Promise<P>, backfills: () => Promise<B>) {
  const [summary, queues, jobs] = await Promise.all([
    status(), tab === 'progress' ? progress() : null, tab === 'backfill' ? backfills() : null,
  ]);
  return { summary, queues, jobs };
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
