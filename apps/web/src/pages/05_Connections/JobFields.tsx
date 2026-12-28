import React, { useEffect, useState } from 'react';
import { api } from '../../api/client';
import type { AcquisitionJob } from '../../types';

const statusNames = {
  ACTIVE: 'Active binding',
  INACTIVE: 'Inactive binding',
  UNBOUND: 'Never bound',
};
type BindingState = keyof typeof statusNames;
type FieldFilter = 'ALL' | BindingState;
interface FieldPage {
  items: Array<{ id: string; binding_state: BindingState; label: string; address_kind: string; native_datatype: string }>;
  offset: number;
  limit: number;
  has_more: boolean;
}

export function fieldSummary(job: Pick<AcquisitionJob, 'field_count' | 'active_field_count'>): string {
  if (job.active_field_count == null) return job.field_count + ' configured fields';
  return job.active_field_count + ' fields with active bindings / ' + job.field_count + ' configured';
}

/** Load 50 addresses only after the user asks for a job's binding details. */
export function JobFields({ job, connectionId }: { job: AcquisitionJob; connectionId: string }) {
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState<FieldFilter>('ALL');
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<FieldPage | null>(null);
  const [failed, setFailed] = useState(false);
  const [revision, setRevision] = useState(0);
  const query = new URLSearchParams({ field_job_id: job.id, binding_state: filter, offset: String(offset) });
  const url = '/api/v1/connections/' + encodeURIComponent(connectionId) + '/jobs?' + query;
  useEffect(() => {
    if (!open) return;
    let current = true;
    setPage(null);
    setFailed(false);
    api<{ fields?: FieldPage }>(url).then(({ fields }) => {
      if (!current) return;
      if (fields) setPage(fields);
      else setFailed(true);
    }).catch(() => { if (current) setFailed(true); });
    return () => { current = false; };
  }, [url, open, revision, job.version, job.field_count, job.active_field_count]);

  return (
    <div className="space-y-1 text-[11px] text-slate-700">
      <div>{fieldSummary(job)}</div>
      {job.active_field_count != null && job.field_count > 0 && (
        <>
          <button className="text-blue-700 underline font-semibold" type="button" aria-expanded={open}
            aria-label={(open ? 'Hide' : 'Inspect') + ' field bindings for ' + job.name}
            onClick={() => setOpen(!open)}>
            {open ? 'Hide field bindings' : 'Inspect field bindings'}
          </button>
          {open && (
            <div className="space-y-2 pt-1">
              <label className="block">
                Binding status
                <select className="ml-1 p-1 border border-slate-300 rounded" value={filter}
                  onChange={(e) => { setFilter(e.target.value as FieldFilter); setOffset(0); }}>
                  <option value="ALL">All ({job.field_count})</option>
                  <option value="ACTIVE">Active ({job.active_field_count})</option>
                  <option value="INACTIVE">Inactive ({job.inactive_field_count})</option>
                  <option value="UNBOUND">Never bound ({job.unbound_field_count})</option>
                </select>
              </label>
              <p>Active means linked to an active signal by an enabled binding. Inactive includes ended or disabled bindings and archived signals. A paused job or connection stops reads.</p>
              {failed ? (
                <p role="alert">Could not load field bindings. <button className="underline" type="button" onClick={() => setRevision(revision + 1)}>Retry</button></p>
              ) : !page ? <p role="status">Loading fields…</p> : (
                <>
                  <ul className="divide-y max-h-64 overflow-auto">
                    {page.items.map((field) => (
                      <li className="py-1" key={field.id}>
                        <code className="break-all">{field.label || field.address_kind + ' · ' + field.id}</code>
                        <span className="block text-slate-600">{statusNames[field.binding_state]} · {field.native_datatype}</span>
                      </li>
                    ))}
                  </ul>
                  <div className="flex items-center justify-between">
                    <button type="button" className="text-blue-700 disabled:text-slate-400" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - page.limit))}>Previous</button>
                    <span role="status">{page.items.length ? 'Fields ' + (page.offset + 1) + '–' + (page.offset + page.items.length) : 'No matching fields'}</span>
                    <button type="button" className="text-blue-700 disabled:text-slate-400" disabled={!page.has_more} onClick={() => setOffset(offset + page.limit)}>Next</button>
                  </div>
                </>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
