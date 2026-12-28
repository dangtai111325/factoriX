import React from 'react';
import { RotateCcw } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import type { QuarantinePage, SyncStatusResponse } from '../../features/edge';
import { queueOrigin } from './syncRequests';

interface Props {
  status: SyncStatusResponse | null;
  page: QuarantinePage | null;
  index: number;
  busy: boolean;
  retrying: string | null;
  failed: boolean;
  latest: () => void;
  previous: () => void;
  next: (cursor: string) => void;
  retry?: (id: string) => void;
}

function timestamp(value: string | undefined) {
  return value ? value.replace('T', ' ').replace(/(\+00:00|Z)$/, ' UTC') : 'Unknown';
}

export function ReplicationQuarantineTable({ status, page, index, busy, retrying, failed, latest, previous, next, retry }: Props) {
  const rows = page?.items ?? [];
  const after = page?.next_cursor;
  const locked = busy || retrying !== null;
  const label = status?.role === 'CENTER' ? 'Received' : 'Updated';
  return (
    <Card className="overflow-hidden">
      <div className="px-5 py-3.5 border-b border-[#E3EAF3] space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-[15px] font-bold text-[#111B37]">Replication quarantine</h2>
          <div className="flex flex-wrap items-center gap-2">
            <span role="status" className="text-[12px] text-[#52617B] tabular-nums">
              {page ? `${rows.length} shown · Page ${index + 1}${failed ? ' · Refresh failed' : ''}` : failed ? 'Quarantine unavailable' : 'Loading quarantine…'}
            </span>
            {index > 0 && <Button variant="secondary" size="sm" disabled={locked} onClick={latest}>Latest</Button>}
            {(index > 0 || after) && (
              <>
                <Button variant="secondary" size="sm" aria-label="Previous quarantine page"
                  disabled={locked || !index} onClick={previous}>Previous</Button>
                <Button variant="secondary" size="sm" aria-label="Next quarantine page"
                  disabled={locked || failed || !after} onClick={() => after && next(after)}>Next</Button>
              </>
            )}
          </div>
        </div>
        <p className="text-[12px] text-[#52617B]">
          Local records{status ? ' · ' + status.display_name : ''}{page?.as_of ? ' · As of ' + timestamp(page.as_of) : ''}
        </p>
      </div>
      <div key={index} className="max-h-[32rem] overflow-auto" tabIndex={0} role="region" aria-label="Local quarantine records">
        <table className="w-full text-left text-[12px]">
          <thead className="sticky top-0 bg-[#F8FAFC] border-b border-[#E3EAF3] font-bold uppercase text-fx-muted">
            <tr>
              <th className="px-4 py-2.5">Origin / {label}</th>
              <th className="px-4 py-2.5">Stream / Seq</th>
              <th className="px-4 py-2.5">Event key</th>
              <th className="px-4 py-2.5">Error</th>
              {retry && <th className="px-4 py-2.5 text-right">Action</th>}
            </tr>
          </thead>
          <tbody className="divide-y divide-[#EEF2F7]">
            {rows.map((q) => (
              <tr key={q.id}>
                <td className="px-4 py-2.5 min-w-48">
                  <div className="font-semibold break-all">{queueOrigin(status, q.origin_installation_id)}</div>
                  <time dateTime={q.updated_at} className="text-fx-muted">{timestamp(q.updated_at)}</time>
                </td>
                <td className="px-4 py-2.5">
                  <div className="font-mono">{q.stream_kind}</div>
                  <div className="text-fx-muted">Seq {q.seq} · Epoch {q.source_epoch ?? '—'}</div>
                </td>
                <td className="px-4 py-2.5 max-w-72 break-all">
                  <details>
                    <summary className="cursor-pointer text-[#365E99] font-mono">{q.event_key || q.id}</summary>
                    <dl className="mt-1 text-fx-muted">
                      <dt>Generation</dt><dd>{q.stream_generation || 'Unavailable'}</dd>
                      <dt>Origin ID</dt><dd>{q.origin_installation_id || (status?.role === 'EDGE' ? status.installation_id : null) || 'Unavailable'}</dd>
                      <dt>Record ID</dt><dd>{q.id}</dd>
                    </dl>
                  </details>
                </td>
                <td className="px-4 py-2.5 text-red-700 break-words">
                  {q.error_code || 'QUARANTINED'}
                  {q.error_message && <div className="text-fx-muted">{q.error_message}</div>}
                </td>
                {retry && (
                  <td className="px-4 py-2.5 text-right">
                    <Button variant="secondary" size="sm" icon={<RotateCcw className="w-3.5 h-3.5" />}
                      aria-label={`Retry ${q.stream_kind} sequence ${q.seq} at ${queueOrigin(status, q.origin_installation_id)}`}
                      onClick={() => retry(q.id)} loading={retrying === q.id} disabled={locked || failed}>
                      {retrying === q.id ? 'Retrying…' : 'Retry'}
                    </Button>
                  </td>
                )}
              </tr>
            ))}
            {!rows.length && (
              <tr><td colSpan={retry ? 5 : 4} className="px-4 py-6 text-center text-fx-muted">
                {failed ? 'Quarantine unavailable. Refresh to try again.' : !page ? 'Loading quarantine…'
                  : index ? 'No more records on this page. Return to Latest.' : 'Replication quarantine is empty.'}
              </td></tr>
            )}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
