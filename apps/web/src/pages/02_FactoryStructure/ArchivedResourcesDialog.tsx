import React, { useEffect, useState } from 'react';
import { api } from '../../api/client';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { translateApiError } from '../../utils/apiErrors';

interface ArchivedResource {
  id: string;
  name: string;
  code: string;
  path_code: string;
  type_key: string;
  parent_id: string | null;
  archived_at: string;
}

interface Props {
  onClose: () => void;
  onRestored: (row: ArchivedResource, skipped: number) => void;
}

type Page = { items: ArchivedResource[]; next_cursor: string | null };

export function ArchivedResourcesDialog({ onClose, onRestored }: Props) {
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<string[]>([]);
  const [page, setPage] = useState<Page | null>(null);
  const [selected, setSelected] = useState<ArchivedResource | null>(null);
  const [error, setError] = useState<string | null>(null);
  const cursor = cursors[cursors.length - 1] || '';

  useEffect(() => {
    setError(null);
    setPage(null);
    setSelected(null);
    const controller = new AbortController();
    const params = new URLSearchParams({ view: 'archived', limit: '10' });
    if (query.trim()) params.set('q', query.trim());
    if (cursor) params.set('cursor', cursor);
    const timer = window.setTimeout(() => {
      void api<Page>(`/api/v1/resources?${params}`, { signal: controller.signal })
        .then((data) => { if (!controller.signal.aborted) setPage(data); })
        .catch((err) => { if (!controller.signal.aborted) setError(translateApiError(err)); });
    }, query ? 180 : 0);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [cursor, query]);

  const restore = async () => {
    if (!selected) return;
    try {
      const result = await api<{ skipped_signals?: string[] }>(
        `/api/v1/resources/${encodeURIComponent(selected.id)}/restore`, { method: 'POST' },
      );
      onRestored(selected, result.skipped_signals?.length || 0);
    } catch (err) {
      setError(translateApiError(err));
    }
  };

  return (
    <ConfirmDialog
      isOpen wide title="Archived resources" variant="primary"
      message="Only resources owned here can be restored. Previously enabled signals can resume collection. Archived models stay archived."
      onCancel={onClose} onConfirm={restore} confirmDisabled={!selected}
      confirmLabel={selected ? `Restore ${selected.code}` : 'Restore'} busyLabel="Restoring…" error={error}
    >
      <label className="block text-xs font-semibold text-slate-700">
        Search by name or code
        <input className="mt-1 w-full rounded-lg border border-slate-300 p-2 text-sm font-normal"
          type="search" value={query} onChange={(event) => { setQuery(event.target.value); setCursors([]); }} />
      </label>
      <fieldset className="mt-3 max-h-[40vh] overflow-y-auto divide-y divide-slate-100 rounded-lg border border-slate-200">
        <legend className="sr-only">Choose one resource to restore</legend>
        {!page && !error && <p role="status" className="p-3">Loading archived resources…</p>}
        {page?.items.length === 0 && <p role="status" className="p-3">No archived resources found.</p>}
        {page?.items.map((row) => (
          <label key={row.id} className="flex items-center gap-3 px-3 py-2 cursor-pointer hover:bg-slate-50 focus-within:bg-slate-50">
            <input type="radio" name="restore-resource" checked={selected?.id === row.id}
              onChange={() => { setSelected(row); setError(null); }} />
            <span className="min-w-0 flex-1 break-words text-sm font-medium">
              {row.name} · {row.type_key}
              <span className="block text-xs font-normal text-slate-600">{row.path_code || row.code}</span>
            </span>
            <time className="text-xs text-slate-600" dateTime={row.archived_at}>{new Date(row.archived_at).toLocaleString()}</time>
          </label>
        ))}
      </fieldset>
      <div className="my-2 flex items-center justify-between text-xs">
        <button type="button" disabled={!page || !cursor} className="p-2 font-semibold disabled:opacity-40"
          onClick={() => setCursors(cursors.slice(0, -1))}>Previous</button>
        <span>Page {cursors.length + 1}</span>
        <button type="button" disabled={!page?.next_cursor} className="p-2 font-semibold disabled:opacity-40"
          onClick={() => page?.next_cursor && setCursors([...cursors, page.next_cursor])}>Next</button>
      </div>
      {selected && !selected.parent_id && (
        <p className="text-sm text-amber-900">This resource will return at the top level. Promoted children stay at their current location. Use Move to place them again.</p>
      )}
    </ConfirmDialog>
  );
}
