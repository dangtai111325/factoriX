import type { BackfillJobItem, ReplicationGapPage, SyncStatusResponse } from '../../features/edge';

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

export function backfillResult(job: Pick<BackfillJobItem, 'known_count' | 'produced_count'>) {
  if (job.produced_count > 0) return { queued: true, label: 'Scan complete', hint: '' };
  if (job.known_count === 0) {
    return { queued: false, label: 'No source rows found', hint: 'Check the time range and how long the Edge keeps readings.' };
  }
  return { queued: false, label: 'No rows queued', hint: 'Check the selected sources and the history mode.' };
}

export function canCancelBackfill(status: string): boolean {
  return status === 'QUEUED' || status === 'RUNNING' || status === 'PAUSED';
}

export function cancelResult(status: string): string {
  return status === 'CANCELED' ? 'Backfill job canceled.' : `Backfill job was not canceled. Current status: ${status}.`;
}

/** One foreground or polling read per tab. Never cancel or retry a write. */
export function createSyncReader(timeoutMs = 15_000) {
  let current: AbortController | null = null;
  return {
    cancel() { current?.abort(); },
    async read<T>(request: (signal: AbortSignal) => Promise<T>): Promise<T> {
      current?.abort();
      const controller = new AbortController();
      current = controller;
      const { signal } = controller;
      let expired = false;
      const timer = setTimeout(() => {
        expired = true;
        controller.abort();
      }, timeoutMs);
      try {
        const result = await request(signal);
        signal.throwIfAborted();
        return result;
      } catch (error) {
        // A failed parallel GET should not leave its sibling running.
        controller.abort();
        if (expired) throw new Error('Synchronization details took too long to load. Check the connection and retry.');
        throw error;
      } finally {
        clearTimeout(timer);
        if (current === controller) current = null;
      }
    },
  };
}

export function canRunSync(status: SyncStatusResponse | null, loading: boolean, busy: boolean, readFailure: string | null) {
  return !!status && !loading && !busy && !readFailure;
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

/** Counts are an optional heartbeat extension for currently shared signal history. */
export function edgeGapReport(edge: NonNullable<SyncStatusResponse['edges']>[number]): string {
  if (edge.enrollment_state === 'REVOKED') return 'Access revoked';
  if (edge.link_status !== 'ONLINE') return 'No current report';
  if (edge.desired_paused || edge.health_summary?.effective_paused) return 'Sync paused';
  const axes = edge.health_summary?.axes as Record<string, unknown> | undefined;
  const sync = axes?.sync_health as Record<string, unknown> | undefined;
  const gaps = sync?.signal_history_gaps as Record<string, unknown> | undefined;
  if (!gaps) return 'No report for this scope';
  const { revision, total, unresolved } = gaps;
  if (revision !== edge.desired_policy_revision || revision !== edge.applied_policy_revision) {
    return 'Waiting for current policy';
  }
  if (typeof revision !== 'number' || !Number.isSafeInteger(revision) || revision < 1 ||
      typeof total !== 'number' || !Number.isSafeInteger(total) || total < 0 || total > 1000 ||
      typeof unresolved !== 'number' || !Number.isSafeInteger(unresolved) || unresolved < 0 || unresolved > total) {
    return 'Report unavailable';
  }
  return `${unresolved} unresolved of ${total} ${total === 1 ? 'group' : 'groups'}`;
}
