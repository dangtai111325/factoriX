import { InlineNotice } from '../../components/common/InlineNotice';
import React, { useEffect, useState } from 'react';
import { ApiError } from '../../api/client';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { SearchField } from '../../components/common/SearchPicker';
import { preview } from './explorerApi';

type Model = { id: string; origin_id: string; source_id: string; name: string; revision: number; state: string };
type Field = { point_id: string; field_id: string; field_path: string; data_type: string; unit: string | null; schema_revision: number };
type Page<T> = { items: T[]; next_cursor: string | null };
type Latest = {
  model_id: string; revision: number; evaluation_id: string | null; evaluated_at: string | null;
  status: string; coverage: unknown; data: unknown; field_status: unknown; reason: string | null;
};

export function ModelBrowser({ applicationId, canReadValues, onDenied, onSchema, onPoint }: {
  applicationId: string; canReadValues: boolean; onDenied: () => void; onSchema?: (id: string) => void; onPoint?: (id: string) => void;
}) {
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [page, setPage] = useState<Page<Model> | null>(null);
  const [selected, setSelected] = useState<Model | null>(null);
  const [fieldCursors, setFieldCursors] = useState<(string | null)[]>([null]);
  const [fields, setFields] = useState<Page<Field> | null>(null);
  const [latest, setLatest] = useState<Latest | null>(null);
  const [error, setError] = useState('');
  const [fieldError, setFieldError] = useState('');
  const [latestError, setLatestError] = useState('');
  const [loading, setLoading] = useState(false);
  const [fieldLoading, setFieldLoading] = useState(false);
  const [reading, setReading] = useState(false);
  const [readVersion, setReadVersion] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const cursor = cursors[cursors.length - 1];
  const fieldCursor = fieldCursors[fieldCursors.length - 1];
  const id = selected?.id;
  const handleError = (err: unknown, set: (s: string) => void) => {
    if (err instanceof ApiError && [401, 403].includes(err.status)) onDenied();
    else set(err instanceof Error ? err.message : 'Request failed.');
  };

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setPage(null); setError('');
    const timer = window.setTimeout(() => {
      const params: Record<string, string> = { q: query.trim(), limit: '50' };
      if (cursor) params.cursor = cursor;
      preview<Page<Model>>(applicationId, { method: 'GET', path: '/models', query: params }, controller.signal)
        .then(result => { if (!controller.signal.aborted) setPage(result); })
        .catch(err => {
          if (controller.signal.aborted) return;
          if (err instanceof ApiError && err.status === 409 && cursor) { setCursors([null]); return; }
          handleError(err, setError);
        }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 250);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [applicationId, query, cursor, refresh, onDenied]);

  useEffect(() => {
    const controller = new AbortController();
    setFields(null); setFieldError('');
    if (!id) { setFieldLoading(false); return () => controller.abort(); }
    setFieldLoading(true);
    const params: Record<string, string> = { limit: '50' };
    if (fieldCursor) params.cursor = fieldCursor;
    preview<Page<Field>>(applicationId, { method: 'GET', path: '/models/' + encodeURIComponent(id) + '/fields', query: params }, controller.signal)
      .then(result => { if (!controller.signal.aborted) setFields(result); })
      .catch(err => {
        if (controller.signal.aborted) return;
        if (err instanceof ApiError && err.status === 409 && fieldCursor) { setFieldCursors([null]); return; }
        handleError(err, setFieldError);
      }).finally(() => { if (!controller.signal.aborted) setFieldLoading(false); });
    return () => controller.abort();
  }, [applicationId, id, fieldCursor, refresh, onDenied]);

  useEffect(() => {
    const controller = new AbortController();
    setLatest(null); setLatestError('');
    if (!id || !canReadValues || !readVersion) { setReading(false); return () => controller.abort(); }
    setReading(true);
    preview<Latest>(applicationId, { method: 'GET', path: '/models/' + encodeURIComponent(id) + '/latest' }, controller.signal)
      .then(result => { if (!controller.signal.aborted) setLatest(result); })
      .catch(err => { if (!controller.signal.aborted) handleError(err, setLatestError); })
      .finally(() => { if (!controller.signal.aborted) setReading(false); });
    return () => controller.abort();
  }, [applicationId, id, canReadValues, readVersion, onDenied]);

  function select(model: Model) {
    setSelected(model); setFieldCursors([null]); setReadVersion(0);
  }
  return <Card title="Data Models" subtitle="Browse published models and their immutable field point IDs.">
    <SearchField label="Search models" placeholder="Search model name" value={query}
      onChange={value => { setQuery(value); setCursors([null]); setSelected(null); setFieldCursors([null]); setReadVersion(0); }} />
    {loading && <p role="status" className="mt-2">Loading models…</p>}
    {error && <InlineNotice>{error}</InlineNotice>}
    {page && <>
      {!page.items.length && <p className="mt-2 text-fx-muted">No published models match this scope.</p>}
      <ul className="mt-2 divide-y divide-fx-border">
        {page.items.map(model => <li key={model.id} className="py-2">
          <button type="button" className="text-left text-[13px] font-semibold text-fx-primary hover:underline"
            aria-pressed={selected?.id === model.id} onClick={() => select(model)}>{model.name}</button>
          <p className="break-all text-xs text-fx-muted">{model.origin_id} · revision {model.revision} · {model.state}</p>
        </li>)}
      </ul>
      <div className="flex items-center justify-end gap-2">
        <Button size="sm" variant="outline" disabled={cursors.length < 2} onClick={() => setCursors(old => old.slice(0, -1))}>Previous</Button>
        <span>Page {cursors.length}</span>
        <Button size="sm" variant="outline" disabled={!page.next_cursor} onClick={() => {
          if (page.next_cursor) setCursors(old => [...old, page.next_cursor]);
        }}>Next</Button>
      </div>
    </>}
    {selected && <section className="mt-4 space-y-2 rounded-control bg-fx-app-bg p-3 text-[13px]">
      <h3 className="font-bold">{selected.name} · fields</h3>
      <p className="break-all">Model ID · {selected.id}</p>
      {onSchema && <Button size="sm" variant="outline" onClick={() => onSchema(selected.id)}>Read schema</Button>}
      {fieldLoading && <p role="status">Loading fields…</p>}
      {fieldError && <InlineNotice>{fieldError}</InlineNotice>}
      {fields && <>
        {!fields.items.length && <p>No published fields returned.</p>}
        <ul className="divide-y divide-fx-border">{fields.items.map(field => <li key={field.point_id} className="py-2">
          <strong>{field.field_path}</strong> · {field.data_type} · {field.unit || 'No unit'}
          <p className="break-all text-xs text-fx-muted">Point {field.point_id} · schema revision {field.schema_revision}</p>
          {onPoint && <Button size="sm" variant="ghost" onClick={() => onPoint(field.point_id)}>Read field latest</Button>}
        </li>)}</ul>
        <div className="flex items-center gap-2">
          <Button size="sm" variant="outline" disabled={fieldCursors.length < 2} onClick={() => setFieldCursors(old => old.slice(0, -1))}>Previous fields</Button>
          <span>Page {fieldCursors.length}</span>
          <Button size="sm" variant="outline" disabled={!fields.next_cursor} onClick={() => {
            if (fields.next_cursor) setFieldCursors(old => [...old, fields.next_cursor]);
          }}>Next fields</Button>
        </div>
      </>}
      {canReadValues && <Button size="sm" variant="outline" disabled={reading} onClick={() => setReadVersion(n => n + 1)}>Read latest evaluation</Button>}
      {reading && <p role="status">Reading evaluation…</p>}
      {latestError && <InlineNotice>{latestError}</InlineNotice>}
      {latest && <div className="space-y-2">
        <p>Status · {latest.status} · {latest.evaluated_at || 'No evaluation time'}</p>
        {latest.reason && <p>{latest.reason}</p>}
        {latest.status === 'NO_DATA' && <p>No trustworthy current evaluation is available.</p>}
        <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-all text-xs">{JSON.stringify(latest, null, 2)}</pre>
      </div>}
    </section>}
    <Button className="mt-3" size="sm" variant="ghost" onClick={() => { setRefresh(n => n + 1); setReadVersion(0); }}>Refresh models</Button>
  </Card>;
}
