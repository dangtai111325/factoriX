/**
 * Catalog sync bus: one signal that a catalog changed, delivered to every consumer in the app.
 *
 * Three transports, one contract:
 *   - in-tab  `EventTarget`      producers and consumers in this tab (BroadcastChannel never echoes locally)
 *   - cross-tab `BroadcastChannel('factorix-catalog-sync')`
 *   - cross-client WebSocket     `catalog_changed` frames from another admin or an Edge catalog push
 *
 * Consumers call `useCatalogSync([...domains], refetch)`; producers call `notifyCatalogChanged(domain)` after a
 * successful mutation. Nothing here caches data: it only tells listeners "your catalog is stale".
 */
import { useEffect, useRef } from 'react';
import { onStreamResync, subscribeCatalog } from './liveStream';

export type CatalogDomain =
  | 'resources'
  | 'connections'
  | 'signals'
  | 'data_models'
  | 'storage'
  | 'dashboards'
  | 'edge';

const CHANNEL_NAME = 'factorix-catalog-sync';

interface CatalogEvent {
  domains: CatalogDomain[];
  at: number;
}

const localBus = new EventTarget();

let channel: BroadcastChannel | null = null;
let wired = false;

function openChannel(): BroadcastChannel | null {
  if (channel) return channel;
  if (typeof BroadcastChannel === 'undefined') return null;
  channel = new BroadcastChannel(CHANNEL_NAME);
  channel.onmessage = (event: MessageEvent<CatalogEvent>) => emitLocal(event.data?.domains ?? [], false);
  return channel;
}

function emitLocal(domains: CatalogDomain[], broadcast: boolean): void {
  if (domains.length === 0) return;
  localBus.dispatchEvent(new CustomEvent<CatalogEvent>('changed', { detail: { domains, at: Date.now() } }));
  if (broadcast) {
    try {
      openChannel()?.postMessage({ domains, at: Date.now() } satisfies CatalogEvent);
    } catch (error) {
      console.warn('catalogSync: broadcast failed', error);
    }
  }
}

function wireServerPush(): void {
  if (wired) return;
  wired = true;
  subscribeCatalog((msg) => {
    const domain = msg.domain as CatalogDomain;
    if (domain) emitLocal([domain], false);
  });
}

/**
 * Announce that a catalog changed. Call this after a mutation succeeded (never before: the listener refetches).
 */
export function notifyCatalogChanged(...domains: CatalogDomain[]): void {
  const unique = Array.from(new Set(domains.filter(Boolean)));
  if (unique.length === 0) return;
  wireServerPush();
  emitLocal(unique, true);
}

/**
 * Subscribe to catalog changes of the given domains. The callback runs for local, cross-tab and server pushes.
 * `refetch` does not need to be stable: the latest one is always used.
 */
export function useCatalogSync(domains: CatalogDomain[], refetch: () => void): void {
  const wanted = domains.join(',');
  const handler = useRef(refetch);
  handler.current = refetch;

  useEffect(() => {
    wireServerPush();
    openChannel();
    const wantedSet = new Set(wanted.split(',').filter(Boolean) as CatalogDomain[]);
    const listener = (event: Event) => {
      const detail = (event as CustomEvent<CatalogEvent>).detail;
      if (!detail || !detail.domains.some((domain) => wantedSet.has(domain))) return;
      handler.current();
    };
    localBus.addEventListener('changed', listener);
    // A catalog subscription has no initial snapshot. A missed domain is
    // unknown, so refresh this consumer once without broadcasting to other tabs.
    const offResync = onStreamResync(() => handler.current());
    return () => {
      offResync();
      localBus.removeEventListener('changed', listener);
    };
  }, [wanted]);
}
