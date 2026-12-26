import { InlineNotice } from '../../components/common/InlineNotice';
import { TextInput as InputControl, Select as SelectControl } from '../../components/common/FormControls';
import React, { useEffect, useState } from 'react';
import { ApiError } from '../../api/client';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { preview } from './explorerApi';

type Asset = { id: string; origin_id: string; source_id: string; code: string; name: string; type_key: string; parent_id: string | null; version: number };
type Origin = { id: string; name: string; role: string };
type Page<T> = { items: T[]; next_cursor?: string | null };

export function AssetBrowser({ applicationId, onSelect, onDenied }: {
  applicationId: string; onSelect: (id: string, label: string) => void; onDenied: () => void;
}) {
  const [origins, setOrigins] = useState<Origin[]>([]);
  const [originError, setOriginError] = useState('');
  const [origin, setOrigin] = useState('');
  const [query, setQuery] = useState('');
  const [parents, setParents] = useState<Asset[]>([]);
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [page, setPage] = useState<Page<Asset> | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const parent = parents[parents.length - 1];
  const cursor = cursors[cursors.length - 1];

  useEffect(() => {
    const controller = new AbortController();
    setOriginError('');
    async function load() {
      const items: Origin[] = [];
      const seen = new Set<string>();
      let next: string | null = null;
      do {
        const query: Record<string, string> = { limit: '100' };
        if (next) query.cursor = next;
        const page: Page<Origin> = await preview(applicationId, { method: 'GET', path: '/origins', query }, controller.signal);
        items.push(...page.items);
        next = page.next_cursor || null;
        if (next && seen.has(next)) throw new Error('Origin pagination did not advance.');
        if (next) seen.add(next);
      } while (next && !controller.signal.aborted);
      if (!controller.signal.aborted) setOrigins(items);
    }
    void load().catch(err => {
      if (controller.signal.aborted) return;
      setOriginError(err instanceof Error ? err.message : 'Could not load origins.');
      if (err instanceof ApiError && [401, 403].includes(err.status)) onDenied();
    });
    return () => controller.abort();
  }, [applicationId, retry, onDenied]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setPage(null); setError('');
    const timer = window.setTimeout(() => {
      const params: Record<string, string> = { limit: '50' };
      if (origin) params.origin_id = origin;
      if (query.trim()) params.q = query.trim();
      if (cursor) params.cursor = cursor;
      const path = parent && !query.trim() ? '/assets/' + encodeURIComponent(parent.id) + '/children' : '/assets';
      if (path !== '/assets') delete params.origin_id;
      preview<Page<Asset>>(applicationId, { method: 'GET', path, query: params }, controller.signal).then(result => {
        if (!controller.signal.aborted) setPage(result);
      }).catch(err => {
        if (controller.signal.aborted) return;
        if (err instanceof ApiError && err.status === 409 && cursor) { setCursors([null]); return; }
        setError(err instanceof Error ? err.message : 'Could not load assets.');
        if (err instanceof ApiError && [401, 403].includes(err.status)) onDenied();
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 250);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [applicationId, origin, query, parent, cursor, retry, onDenied]);

  function navigate(path: Asset[]) { setParents(path); setQuery(''); setCursors([null]); }
  return <Card title="Assets and origins" subtitle="Browse assets available to this application. Search includes visible assets at any level.">
    <div className="grid gap-3 sm:grid-cols-2">
      <label className="fx-field-label">Origin
        <SelectControl className="mt-1 w-full" value={origin} onChange={e => { setOrigin(e.target.value); navigate([]); }}>
          <option value="">All visible origins</option>
          {origins.map(item => <option key={item.id} value={item.id}>{item.name} · {item.role}</option>)}
        </SelectControl>
      </label>
      <label className="fx-field-label">Search assets
        <InputControl className="mt-1 w-full" value={query} maxLength={256} placeholder="Name or code"
          onChange={e => { setQuery(e.target.value); setParents([]); setCursors([null]); }} />
      </label>
    </div>
    {originError && <InlineNotice>Origins: {originError}</InlineNotice>}
    <div className="my-3 flex flex-wrap items-center gap-2 text-[13px]">
      <Button size="sm" variant="outline" onClick={() => navigate([])}>Roots</Button>
      {parents.map((item, index) => <Button key={item.id} size="sm" variant="outline"
        onClick={() => navigate(parents.slice(0, index + 1))}>{item.name}</Button>)}
    </div>
    {loading && <p role="status">Loading assets…</p>}
    {error && <InlineNotice>{error}</InlineNotice>}
    {page && <>
      {!page.items.length && <p>No visible assets match this view.</p>}
      <ul className="divide-y divide-fx-border">
        {page.items.map(item => <li key={item.id} className="flex flex-wrap items-center gap-2 py-2 text-[13px]">
          <div className="min-w-0 flex-1 break-words"><strong>{item.name}</strong>
            <p className="text-xs text-fx-muted">{item.code} · {item.type_key} · {origins.find(o => o.id === item.origin_id)?.name || item.origin_id}</p>
            <p className="break-all text-xs text-fx-muted">{item.id} · version {item.version}</p>
          </div>
          <Button size="sm" variant="outline" onClick={() => navigate([...parents, item])}>Children</Button>
          <Button size="sm" variant="secondary" onClick={() => onSelect(item.id, item.name)}>Filter points</Button>
        </li>)}
      </ul>
      <div className="mt-3 flex items-center justify-end gap-2">
        <Button size="sm" variant="outline" disabled={cursors.length < 2} onClick={() => setCursors(old => old.slice(0, -1))}>Previous</Button>
        <span>Page {cursors.length}</span>
        <Button size="sm" variant="outline" disabled={!page.next_cursor} onClick={() => {
          if (page.next_cursor) setCursors(old => [...old, page.next_cursor!]);
        }}>Next</Button>
      </div>
    </>}
    <Button className="mt-3" size="sm" variant="ghost" onClick={() => setRetry(n => n + 1)}>Refresh</Button>
  </Card>;
}
