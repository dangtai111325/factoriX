import React from 'react';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import type { ReplicationGapPage, SyncStatusResponse } from '../../features/edge';
import { edgeGapReport, gapCount, gapOrigin } from './syncRequests';

interface Props {
  status: SyncStatusResponse | null;
  page: ReplicationGapPage | null;
  offset: number;
  busy: boolean;
  failed: boolean;
  previous: () => void;
  latest: () => void;
  next: (cursor: string, offset: number) => void;
}

// Preserve subsecond precision and offset, especially for bursts sharing one second.
function timestamp(value: string | null) {
  return value ? value.replace('T', ' ').replace(/(\+00:00|Z)$/, ' UTC') : 'Unknown';
}

export function ReplicationGapTable({ status, page, offset, busy, failed, previous, latest, next }: Props) {
  const after = page?.next_cursor;
  const rows = page?.items ?? [];
  return (
    <Card className="overflow-hidden">
      <div className="px-5 py-3.5 space-y-2 border-b border-[#E3EAF3]">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-[15px] font-bold text-[#111B37]">Replication Gaps</h2>
          <div className="flex flex-wrap items-center gap-2">
            <span role="status" className="text-[12px] text-[#52617B] tabular-nums">
              {page ? gapCount(page, offset) : failed ? 'Gaps unavailable' : 'Loading gaps…'}
            </span>
            {offset > 0 && <Button variant="secondary" size="sm" disabled={busy} onClick={latest}>Latest</Button>}
            {(offset > 0 || after) && (
              <>
                <Button variant="secondary" size="sm" aria-label="Previous gap page"
                  disabled={busy || !offset} onClick={previous}>Previous</Button>
                <Button variant="secondary" size="sm" aria-label="Next gap page"
                  disabled={busy || !after} onClick={() => after && next(after, offset + rows.length)}>Next</Button>
              </>
            )}
          </div>
        </div>
        <p className="text-[12px] text-[#52617B]">
          <strong>Local records{status ? ` · ${status.display_name}` : ''}.</strong>{' '}
          {status?.role === 'CENTER'
            ? 'Gaps recorded on individual Edges are not included. Check Sync Health on each Edge.'
            : 'Each group covers a source, stream and epoch. A group is not a count of lost samples.'}
          {offset > 0 && page?.as_of && <> Showing captures through {timestamp(page.as_of)}.</>}
        </p>
        {status?.role === 'CENTER' && !!status.edges?.length && !failed && (
          <section aria-label="Edge gap reports" className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-700">
            <h3 className="font-semibold">Shared signal history by Edge</h3>
            <p className="mt-1 text-slate-600">Last reported groups for active signals under the current policy. Confirm missing samples in Historian.</p>
            <ul className="mt-1 max-h-52 divide-y divide-slate-200 overflow-auto">
              {status.edges.map((edge) => (
                <li key={edge.id} className="flex flex-wrap items-baseline gap-x-3 gap-y-1 py-1.5">
                  <strong className="min-w-0 break-words">{edge.label}</strong>
                  <span className="tabular-nums">{edgeGapReport(edge)}</span>
                  {edge.last_seen_at && <span className="text-slate-600">Last contact {timestamp(edge.last_seen_at)}</span>}
                </li>
              ))}
            </ul>
          </section>
        )}
        {rows.some((gap) => gap.reason === 'CAPTURE_FAILED') && (
          <p className="text-[12px] text-amber-800">
            Capture failed. Compare the source history and sync policy for the affected window before requesting backfill.
          </p>
        )}
      </div>
      <div key={offset} className="max-h-[32rem] overflow-auto" tabIndex={0} role="region" aria-label="Local replication gap records">
        <table className="w-full text-left text-[12px]">
          <thead className="sticky top-0 bg-[#F8FAFC] border-b border-[#E3EAF3] font-bold uppercase text-fx-muted">
            <tr>
              <th className="px-4 py-2.5">Site / Source</th>
              <th className="px-4 py-2.5">Stream</th>
              <th className="px-4 py-2.5">Window / Seq</th>
              <th className="px-4 py-2.5">Reason</th>
              <th className="px-4 py-2.5">Resolution</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#EEF2F7]">
            {rows.map((g) => (
              <tr key={g.id}>
                <td className="px-4 py-2.5 min-w-48 break-words">
                  <div className="font-semibold">{gapOrigin(status, g.origin_installation_id)}</div>
                  <details>
                    <summary className="cursor-pointer text-[#365E99] break-all">
                      {g.source_label || g.mapped_source_id || 'Unknown source'}
                    </summary>
                    <dl className="mt-1 text-fx-muted break-all">
                      <dt>Origin ID</dt><dd>{g.origin_installation_id}</dd>
                      <dt>Source ID</dt><dd>{g.mapped_source_id || 'Unavailable'}</dd>
                      <dt>Gap ID</dt><dd>{g.id}</dd>
                      <dt>Recorded</dt><dd>{timestamp(g.created_at)}</dd>
                    </dl>
                  </details>
                </td>
                <td className="px-4 py-2.5">
                  <div className="font-mono">{g.stream_kind}</div>
                  <div className="text-fx-muted">Epoch {g.source_epoch}</div>
                </td>
                <td className="px-4 py-2.5 whitespace-nowrap tabular-nums">
                  {(g.from_ts || g.to_ts) && <div>{timestamp(g.from_ts)}</div>}
                  {(g.from_ts || g.to_ts) && g.to_ts !== g.from_ts && <div>to {timestamp(g.to_ts)}</div>}
                  {(g.from_seq != null || g.to_seq != null) && <div>Seq {g.from_seq ?? '?'}–{g.to_seq ?? '?'}</div>}
                  {!g.from_ts && !g.to_ts && g.from_seq == null && g.to_seq == null && 'Unavailable'}
                </td>
                <td className="px-4 py-2.5">{g.reason}</td>
                <td className="px-4 py-2.5">
                  <Badge variant={g.resolution === 'RECOVERED' ? 'good' : g.resolution === 'UNRESOLVED' ? 'warning' : 'error'}>
                    {g.resolution}
                  </Badge>
                </td>
              </tr>
            ))}
            {page && rows.length === 0 && (
              <tr><td colSpan={5} className="px-4 py-6 text-center text-fx-muted">
                {offset ? 'No more groups on this page. Return to the latest records.' : 'No gaps recorded locally.'}
              </td></tr>
            )}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
