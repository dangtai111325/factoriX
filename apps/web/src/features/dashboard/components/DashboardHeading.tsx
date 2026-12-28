import React from 'react';
import { displayTimestamp, displayTimeZone } from '../../../lib/displayFormat';
import { Lock } from 'lucide-react';
import { DashboardLabel } from './DashboardLabel';
import type { PublishedDashboard, RemoteDashboardDetail } from '../types';

interface Props {
  dash: Pick<PublishedDashboard, 'name' | 'description' | 'revision' | 'published_at'>;
  remote?: Pick<RemoteDashboardDetail, 'origin_label' | 'origin_installation_id' | 'link_status' | 'capability' | 'updated_at'>;
  back: React.ReactNode;
  actions: React.ReactNode;
}

export function DashboardHeading({ dash, remote, back, actions }: Props) {
  const origin = remote?.origin_label || remote?.origin_installation_id || 'Edge';
  const published = new Date(remote ? remote.updated_at || '' : dash.published_at);
  const meta = `Revision ${dash.revision} · ${remote ? 'mirrored' : 'published'} ${Number.isFinite(+published) ? displayTimestamp(published, false) + ' ' + displayTimeZone() : '—'}`;
  const description = (
    <>
      {dash.description && <p className="text-[13px] text-fx-muted mt-1">{dash.description}</p>}
      {remote && (
        <p className="mt-1 text-[12px] text-indigo-900">
          Origin installation {remote.origin_installation_id || '—'} · capability {remote.capability}.
          Make changes and republish at the Edge. Mirrored values are the last synchronized snapshots.
        </p>
      )}
    </>
  );

  return (
    <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2 gap-y-1 lg:items-start">
      <div>{back}</div>
      <div className="flex flex-wrap items-center justify-end gap-1.5 lg:row-span-2">{actions}</div>
      <div className="min-w-0 col-span-2 lg:col-span-1 [overflow-wrap:anywhere]">
        <h1 className="text-[17px] lg:text-[20px] font-bold text-fx-ink leading-tight">{dash.name}</h1>
        {remote && (
          <p className="mt-1 flex items-start gap-1.5 text-[12px] font-semibold text-indigo-900">
            <Lock className="mt-0.5 w-3.5 h-3.5 shrink-0" aria-hidden="true" />
            <span>Read-only Edge mirror · {origin} · Link {remote.link_status || 'UNKNOWN'}</span>
          </p>
        )}
        {(dash.description || remote) && (
          <details className="mt-0.5 lg:hidden">
            <summary className="cursor-pointer py-1 text-[12px] text-fx-muted font-medium">Details · {meta}</summary>
            {description}
          </details>
        )}
        <div className={dash.description || remote ? 'hidden lg:block' : ''}>
          {description}
          <p className="text-[12px] text-fx-muted mt-0.5">{meta}</p>
        </div>
      </div>
    </div>
  );
}

export function DashboardHistoryNotice({ message }: { message: string }) {
  if (!message) return null;
  return (
    <DashboardLabel label="History limited" heading="History details" tooltip={message}
      details={[
        ...message.split('\n'),
        'These counts refer to active history requests. One request may have several limitations. Open chart notes for the individual series.',
      ]}
      className="inline-flex min-h-8 items-center rounded-lg border border-amber-200 bg-amber-50 px-2.5 text-[12px] font-semibold text-amber-900">
      History limited
    </DashboardLabel>
  );
}

/** The latest time seen by this runtime is not a freshness verdict for all sources. */
export function DashboardSampleTime({ at }: { at: number | null }) {
  if (at == null) return null;
  const date = new Date(at);
  if (!Number.isFinite(+date)) return null;
  const iso = date.toISOString();
  return (
    <span className="text-[12px] text-fx-muted tabular-nums">
      Newest seen · <time dateTime={iso}>{displayTimestamp(date, false)} {displayTimeZone()}</time>
    </span>
  );
}
