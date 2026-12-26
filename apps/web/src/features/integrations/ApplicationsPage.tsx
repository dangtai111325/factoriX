import { InlineNotice } from '../../components/common/InlineNotice';
import React, { useEffect, useState } from 'react';
import { ChevronDown, KeyRound, Pencil, Plus, Power, RefreshCw, RotateCw, ShieldOff } from 'lucide-react';
import { TableFrame, TablePagination } from '../../components/common/DataTable';
import { StatusBadge } from '../../components/common/StatusBadge';
import { SearchField } from '../../components/common/SearchPicker';
import { RemoteEmptyState, RemoteLoadingState } from '../../components/common/RemoteResourceState';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { useConnectivity } from '../../lib/connectivity';
import { serverNowMs } from '../../lib/serverClock';
import { useAuth } from '../auth';
import { useInstallation } from '../installation';
import { ModelResultConsent } from './ModelResultConsent';
import { useOutletContext } from 'react-router-dom';
import type { IntegrationContext } from './secretSession';
import { ModelPublications } from './ModelPublications';
import { EdgeExportConsent } from './EdgeExportConsent';
import { canAccessIntegrations } from './navigation';
import { activeApplication } from './explorerApi';
import { ApplicationDialog, type EditAction } from './ApplicationDialog';
import {
  applicationError, listApplications, permissionLabels, revokeKey, setEnabled,
  type Application, type Credential,
} from './applicationsApi';

type Confirmation = { app: Application; key?: Credential };

function timestamp(value: string | null) {
  return value ? new Date(value).toISOString().slice(0, 19).replace('T', ' ') + ' UTC' : 'Never';
}

function ApplicationRow({ app, edit, confirm, now }: {
  app: Application;
  now: number;
  edit: (action: EditAction) => void;
  confirm: (action: Confirmation) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const keys = app.credentials.filter(key => activeApplication({ enabled: app.enabled, credentials: [key] }, now));
  const latest = app.credentials.reduce<string | null>((last, key) =>
    key.last_used_at && (!last || Date.parse(key.last_used_at) > Date.parse(last)) ? key.last_used_at : last, null);
  return <>
    <tr className="hover:bg-slate-50">
      <td className="px-3 py-3">
        <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}
          className="flex items-center gap-2 text-left font-semibold text-fx-ink hover:text-fx-primary">
          <ChevronDown className={expanded ? 'shrink-0 rotate-180' : 'shrink-0'} size={15} aria-hidden="true" />
          <span className="max-w-60 break-words">{app.name}</span>
        </button>
      </td>
      <td className="px-3 py-3">
        <StatusBadge status={!app.enabled ? 'DISABLED' : keys.length ? 'ACTIVE' : 'WARN'}
          label={!app.enabled ? 'Disabled' : keys.length ? 'Ready' : 'Needs a key'} />
      </td>
      <td className="px-3 py-3">{app.scope.grants.length}</td>
      <td className="px-3 py-3">{keys.length} active</td>
      <td className="px-3 py-3 whitespace-nowrap">{timestamp(latest)}</td>
      <td className="px-3 py-3">
        <div className="flex justify-end gap-2">
          <Button variant="outline" size="sm" icon={<Pencil size={14} />} onClick={() => edit({ type: 'scope', app })}>Edit access</Button>
          <Button variant="outline" size="sm" icon={<Power size={14} />} onClick={() => confirm({ app })}>{app.enabled ? 'Disable' : 'Enable'}</Button>
        </div>
      </td>
    </tr>
    {expanded && <tr><td colSpan={6} className="bg-slate-50 p-4">
        <div className="space-y-3">
          <p className="break-all text-xs text-fx-muted">Application ID <code>{app.id}</code> · Scope revision {app.scope_revision}</p>
          {app.description && <p className="whitespace-pre-wrap break-words">{app.description}</p>}
          <div className="space-y-1">
            <h4 className="font-semibold">Read permissions</h4>
            <p>{app.scope.permissions.map(item => permissionLabels[item] || item).join(' · ')}</p>
          </div>
          <div className="space-y-1">
            <h4 className="font-semibold">Sources</h4>
            <ul className="space-y-1 text-xs text-fx-muted">
              {app.scope.grants.map((grant, index) => (
                <li className="break-words" key={index}>
                  {grant.source_kind.replace('_', ' ')} · <code>{grant.source_id}</code>
                  {grant.field_path && ' / ' + grant.field_path} · Origin <code>{grant.origin_id}</code>
                  {grant.include_descendants && ' · Includes future descendants'}
                </li>
              ))}
            </ul>
          </div>
          <div className="flex items-center justify-between gap-2">
            <h4 className="font-semibold">Keys</h4>
            {app.enabled && (
              <Button variant="outline" size="sm" icon={<KeyRound size={14} aria-hidden="true" />}
                onClick={() => edit({ type: 'issue', app })}>Issue key</Button>
            )}
          </div>
          {app.credentials.length === 0 && <p>No keys issued.</p>}
          <ul className="space-y-3">
            {app.credentials.map(key => {
              const expired = Date.parse(key.expires_at) <= now;
              const active = keys.includes(key);
              return (
                <li key={key.id} className="rounded-control border border-fx-border bg-white p-3 space-y-2">
                  <div className="flex gap-2 flex-wrap items-center">
                    <code className="break-all text-xs">{key.prefix}</code>
                    <StatusBadge status={active ? 'ACTIVE' : expired ? 'WARN' : 'DISABLED'}
                      label={key.revoked_at ? 'Revoked' : expired ? 'Expired' : active ? 'Active' : app.enabled ? 'Not yet active' : 'Disabled'} />
                  </div>
                  <dl className="grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-3">
                    <div><dt className="text-fx-muted">Issued</dt><dd>{timestamp(key.issued_at)}</dd></div>
                    <div><dt className="text-fx-muted">Expires</dt><dd>{timestamp(key.expires_at)}</dd></div>
                    <div><dt className="text-fx-muted">Last used</dt><dd>{timestamp(key.last_used_at)}</dd></div>
                    {key.revoked_at && <div><dt className="text-fx-muted">Revoked</dt><dd>{timestamp(key.revoked_at)}</dd></div>}
                  </dl>
                  {active && (
                    <div className="flex gap-2 flex-wrap">
                      <Button size="sm" variant="outline" icon={<RotateCw size={14} />} aria-label={'Rotate ' + key.prefix}
                        onClick={() => edit({ type: 'rotate', app, key })}>Rotate</Button>
                      <Button size="sm" variant="danger" icon={<ShieldOff size={14} />} aria-label={'Revoke ' + key.prefix}
                        onClick={() => confirm({ app, key })}>Revoke</Button>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      </td></tr>}
  </>;
}

function ApplicationsList() {
  const { lost } = useConnectivity();
  const { profile } = useInstallation();
  const { capabilities } = useOutletContext<IntegrationContext>();
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(0);
  const [now, setNow] = useState(serverNowMs);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(serverNowMs()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const [busy, setBusy] = useState(true);
  const [apps, setApps] = useState<Application[] | null>(null);
  const [reload, setReload] = useState(0);
  const [error, setError] = useState('');
  const [action, setAction] = useState<EditAction | null>(null);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const [confirmationError, setConfirmationError] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    setError('');
    setBusy(true);
    listApplications(controller.signal).then(({ items }) => {
      if (!controller.signal.aborted) setApps(items);
    }).catch(err => {
      if (!controller.signal.aborted) setError(applicationError(err));
    }).finally(() => {
      if (!controller.signal.aborted) setBusy(false);
    });
    return () => controller.abort();
  }, [reload]);

  function update(app: Application) {
    setApps(current => current?.some(item => item.id === app.id)
      ? current.map(item => item.id === app.id ? app : item)
      : [app, ...(current || [])]);
  }

  async function applyConfirmation() {
    if (!confirmation) return;
    const { app, key } = confirmation;
    setConfirmationError('');
    try {
      update(key ? await revokeKey(app, key) : await setEnabled(app, !app.enabled));
      setConfirmation(null);
    } catch (err) {
      setConfirmationError(applicationError(err));
    }
  }

  const matches = (apps || []).filter(item => item.name.toLowerCase().includes(query.trim().toLowerCase()));
  const count = Math.ceil(matches.length / 20);
  const index = Math.min(page, Math.max(0, count - 1));
  const unavailable = busy || lost || Boolean(error);
  return (
    <section className="space-y-4">
      <header className="flex items-center justify-between gap-3 flex-wrap">
        <span className="text-fx-muted">Control which sources each client can read.</span>
        <div className="flex gap-2">
          <Button variant="outline" disabled={busy} icon={<RefreshCw size={15} />} onClick={() => setReload(value => value + 1)}>
            Refresh
          </Button>
          <Button className="!rounded-control" disabled={unavailable || !apps}
            icon={<Plus size={16} aria-hidden="true" />} onClick={() => setAction({ type: 'create' })}>
            New application
          </Button>
        </div>
      </header>
      {error && <InlineNotice>{error}</InlineNotice>}
      {!error && lost && <InlineNotice>Connection lost. Refresh to check current access.</InlineNotice>}
      {busy && <Card><RemoteLoadingState subject="applications" /></Card>}
      {!unavailable && apps?.length === 0 && <Card>
        <RemoteEmptyState title="No applications" description="Create an application and issue a key for a client to access selected sources." />
      </Card>}
      {!unavailable && !!apps?.length && <Card>
        <div className="mb-4 flex flex-wrap items-center gap-3">
          <div className="min-w-0 flex-1 sm:max-w-sm">
            <SearchField label="Search applications" placeholder="Search application name" value={query}
              onChange={value => { setQuery(value); setPage(0); }} />
          </div>
          <span className="ml-auto text-[12px] text-fx-muted" aria-live="polite">{matches.length} of {apps.length} applications</span>
        </div>
        {matches.length ? <TableFrame label="Applications" minWidth={820}>
          <thead className="bg-slate-50 text-[12px] uppercase tracking-wide text-fx-muted">
            <tr>{['Application', 'Access', 'Sources', 'Keys', 'Last used', 'Actions'].map(label =>
              <th scope="col" key={label} className={'px-3 py-2 font-bold ' + (label === 'Actions' ? 'text-right' : '')}>{label}</th>)}</tr>
          </thead>
          <tbody className="divide-y divide-fx-border">
            {matches.slice(index * 20, index * 20 + 20).map(app =>
              <ApplicationRow key={app.id} now={now} app={app} edit={setAction} confirm={item => {
                setConfirmationError('');
                setConfirmation(item);
              }} />)}
          </tbody>
        </TableFrame> : <p className="py-8 text-center text-fx-muted">No applications match this search.</p>}
        {count > 1 && <TablePagination page={index} count={count} onPage={setPage} />}
      </Card>}
      {!unavailable && <ModelPublications />}
      {!unavailable && profile?.role === 'EDGE' && capabilities.includes('model_result.manage') && <ModelResultConsent />}
      {!unavailable && profile?.role === 'EDGE' && <EdgeExportConsent key={profile.installation_id} profile={profile} />}
      {action && <ApplicationDialog action={action} close={() => setAction(null)} update={update} />}
      {confirmation && (
        <ConfirmDialog isOpen wide title={confirmation.key ? 'Revoke key?' : confirmation.app.enabled ? 'Disable application?' : 'Enable application?'}
          message={confirmation.key
            ? confirmation.key.prefix + ' will stop working immediately. Other keys are unaffected.'
            : confirmation.app.enabled
              ? 'Disabling ' + confirmation.app.name + ' revokes all its keys. Clients will need new keys after re-enabling.'
              : 'Enable ' + confirmation.app.name + ' to issue new keys. Previously revoked keys stay revoked.'}
          variant={confirmation.app.enabled ? 'danger' : 'primary'}
          confirmLabel={confirmation.key ? 'Revoke' : confirmation.app.enabled ? 'Disable' : 'Enable'}
          error={confirmationError} onCancel={() => setConfirmation(null)} onConfirm={applyConfirmation} />
      )}
    </section>
  );
}

export function ApplicationsPage() {
  const { state } = useAuth();
  if (state.status !== 'authenticated' || !canAccessIntegrations(state.user.role)) {
    return <Card title="Applications"><p>Only administrators can manage application access.</p></Card>;
  }
  return <ApplicationsList key={state.user.admin_id} />;
}
