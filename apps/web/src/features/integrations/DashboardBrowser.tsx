import { InlineNotice } from '../../components/common/InlineNotice';
import React, { useEffect, useState } from 'react';
import { ApiError } from '../../api/client';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { SearchField } from '../../components/common/SearchPicker';
import { preview } from './explorerApi';

type Dashboard = { id: string; origin_id: string; name: string; revision: number; published_at: string; view_url: string; requires_login: boolean };
type Source = { point_id: string; origin_id: string };
type Page<T> = { items: T[]; next_cursor?: string | null };

export function dashboardViewPath(value: string) {
  return /^\/dashboards\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value) ? value : null;
}

export function DashboardBrowser({ applicationId, onDenied, onPoint }: {
  applicationId: string; onDenied: () => void; onPoint?: (id: string) => void;
}) {
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [page, setPage] = useState<Page<Dashboard> | null>(null);
  const [selected, setSelected] = useState<Dashboard | null>(null);
  const [sources, setSources] = useState<Page<Source> | null>(null);
  const [error, setError] = useState('');
  const [sourceError, setSourceError] = useState('');
  const [loading, setLoading] = useState(false);
  const [sourceLoading, setSourceLoading] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const cursor = cursors[cursors.length - 1];
  const id = selected?.id;

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setPage(null); setError('');
    const timer = window.setTimeout(() => {
      const params: Record<string, string> = { q: query.trim(), limit: '50' };
      if (cursor) params.cursor = cursor;
      preview<Page<Dashboard>>(applicationId, { method: 'GET', path: '/dashboards', query: params }, controller.signal)
        .then(result => { if (!controller.signal.aborted) setPage(result); })
        .catch(err => {
          if (controller.signal.aborted) return;
          if (err instanceof ApiError && err.status === 409 && cursor) { setCursors([null]); return; }
          if (err instanceof ApiError && [401, 403].includes(err.status)) onDenied();
          else setError(err instanceof Error ? err.message : 'Could not load dashboards.');
        }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 250);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [applicationId, query, cursor, refresh, onDenied]);

  useEffect(() => {
    const controller = new AbortController();
    setSources(null); setSourceError('');
    if (!id) { setSourceLoading(false); return () => controller.abort(); }
    setSourceLoading(true);
    preview<Page<Source>>(applicationId, { method: 'GET', path: '/dashboards/' + encodeURIComponent(id) + '/sources' }, controller.signal)
      .then(result => { if (!controller.signal.aborted) setSources(result); })
      .catch(err => {
        if (controller.signal.aborted) return;
        if (err instanceof ApiError && [401, 403].includes(err.status)) onDenied();
        else setSourceError(err instanceof Error ? err.message : 'Could not load dashboard sources.');
      }).finally(() => { if (!controller.signal.aborted) setSourceLoading(false); });
    return () => controller.abort();
  }, [applicationId, id, refresh, onDenied]);

  const view = selected && dashboardViewPath(selected.view_url);
  return <Card title="Published dashboards" subtitle="Browse dashboards permitted for this application.">
    <SearchField label="Search dashboards" placeholder="Search dashboard name" value={query} onChange={value => {
      setQuery(value); setCursors([null]); setSelected(null);
    }} />
    {loading && <p role="status">Loading dashboards…</p>}
    {error && <InlineNotice>{error}</InlineNotice>}
    {page && <>
      {!page.items.length && <p>No published dashboards match this scope.</p>}
      <ul className="divide-y divide-fx-border">{page.items.map(item => <li key={item.id} className="py-2 text-[13px]">
        <button type="button" className="font-semibold text-fx-primary hover:underline" aria-pressed={selected?.id === item.id}
          onClick={() => { setSelected(item); }}>{item.name}</button>
        <p className="break-all text-xs text-fx-muted">{item.origin_id} · revision {item.revision}</p>
      </li>)}</ul>
      <div className="flex items-center justify-end gap-2">
        <Button size="sm" variant="outline" disabled={cursors.length < 2} onClick={() => setCursors(old => old.slice(0, -1))}>Previous</Button>
        <span>Page {cursors.length}</span>
        <Button size="sm" variant="outline" disabled={!page.next_cursor} onClick={() => {
          if (page.next_cursor) setCursors(old => [...old, page.next_cursor!]);
        }}>Next</Button>
      </div>
    </>}
    {selected && <section className="mt-4 space-y-2 rounded-control bg-fx-app-bg p-3 text-[13px]">
      <h3 className="font-bold">{selected.name} · sources</h3>
      {view && <a href={view} target="_blank" rel="noreferrer" className="text-fx-primary underline">Open dashboard{selected.requires_login ? ' (sign-in required)' : ''}</a>}
      {sourceLoading && <p role="status">Loading sources…</p>}
      {sourceError && <InlineNotice>{sourceError}</InlineNotice>}
      {sources && <>
        {!sources.items.length && <p>No direct signal sources returned.</p>}
        <ul className="divide-y divide-fx-border">{sources.items.map(source => <li key={source.point_id} className="py-2 break-all">
          <p>Point {source.point_id}</p><p className="text-xs text-fx-muted">Origin {source.origin_id}</p>
          {onPoint && <Button size="sm" variant="ghost" onClick={() => onPoint(source.point_id)}>Read latest</Button>}
        </li>)}</ul>

      </>}
    </section>}
    <Button className="mt-3" size="sm" variant="ghost" onClick={() => setRefresh(n => n + 1)}>Refresh dashboards</Button>
  </Card>;
}
