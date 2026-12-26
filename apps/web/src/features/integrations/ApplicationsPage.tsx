import React, { useEffect, useState } from 'react';
import { ChevronDown, KeyRound, Plus, RefreshCw } from 'lucide-react';
import { Badge } from '../../components/common/Badge';
import { Button, IconButton } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { useConnectivity } from '../../lib/connectivity';
import { serverNowMs } from '../../lib/serverClock';
import { useAuth } from '../auth';
import { useInstallation } from '../installation';
import { ModelResultConsent } from './ModelResultConsent';
import { useIntegrationManagement } from './useIntegrationManagement';
import { ModelPublications } from './ModelPublications';
import { EdgeExportConsent } from './EdgeExportConsent';
import { canAccessIntegrations } from './navigation';
import { ApplicationDialog, type EditAction } from './ApplicationDialog';
import {
  applicationError, listApplications, permissionLabels, revokeKey, setEnabled,
  type Application, type Credential,
} from './applicationsApi';

type Confirmation = { app: Application; key?: Credential };

function timestamp(value: string | null) {
  return value ? new Date(value).toISOString().slice(0, 19).replace('T', ' ') + ' UTC' : 'Never';
}

function ApplicationCard({ app, edit, confirm }: {
  app: Application;
  edit: (action: EditAction) => void;
  confirm: (action: Confirmation) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [now, setNow] = useState(serverNowMs);
  useEffect(() => {
    if (!expanded) return;
    setNow(serverNowMs());
    const timer = window.setInterval(() => setNow(serverNowMs()), 1000);
    return () => window.clearInterval(timer);
  }, [expanded]);

  return (
    <Card className="p-0">
      <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
        <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}
          className="flex min-w-0 flex-1 gap-3 items-center text-left rounded-control focus-visible:outline-2 focus-visible:outline-[#2A82E7]">
          <ChevronDown className={expanded ? 'shrink-0 rotate-180' : 'shrink-0'} size={16} aria-hidden="true" />
          <span className="min-w-0 break-words">
            <span className="flex items-center gap-2 flex-wrap">
              <span className="font-bold text-[14px] text-[#111B37] min-w-0">{app.name}</span>
              <Badge variant={app.enabled ? 'good' : 'neutral'}>{app.enabled ? 'Enabled' : 'Disabled'}</Badge>
            </span>
            <span className="block text-xs text-[#657794] mt-1">
              {app.scope.grants.length} sources · {app.scope.permissions.length} permissions · {app.credentials.length} keys
            </span>
          </span>
        </button>
        <div className="flex gap-2 flex-wrap">
          <Button variant="outline" size="sm" onClick={() => edit({ type: 'scope', app })}>Edit access</Button>
          <Button variant="outline" size="sm" onClick={() => confirm({ app })}>{app.enabled ? 'Disable' : 'Enable'}</Button>
        </div>
      </div>
      {expanded && (
        <div className="border-t border-[#E3EAF3] px-5 py-4 space-y-4 text-[13px] text-[#334568]">
          <p className="break-all text-xs text-[#526580]">Application ID {app.id} · Scope revision {app.scope_revision}</p>
          {app.description && <p className="whitespace-pre-wrap break-words">{app.description}</p>}
          <div className="space-y-1">
            <h4 className="font-semibold">Read permissions</h4>
            <p>{app.scope.permissions.map(item => permissionLabels[item] || item).join(' · ')}</p>
          </div>
          <div className="space-y-1">
            <h4 className="font-semibold">Sources</h4>
            <ul className="space-y-1 text-xs text-[#657794]">
              {app.scope.grants.map((grant, index) => (
                <li className="break-words" key={index}>
                  {grant.source_kind.replace('_', ' ')} · {grant.source_id}
                  {grant.field_path && ' / ' + grant.field_path} · Origin {grant.origin_id}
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
              const active = app.enabled && !expired && !key.revoked_at;
              return (
                <li key={key.id} className="rounded-control border border-[#E3EAF3] p-3 space-y-2">
                  <div className="flex gap-2 flex-wrap items-center">
                    <code className="break-all text-xs">{key.prefix}</code>
                    <Badge variant={active ? 'good' : 'neutral'}>
                      {key.revoked_at ? 'Revoked' : expired ? 'Expired' : app.enabled ? 'Active' : 'Disabled'}
                    </Badge>
                  </div>
                  <dl className="grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-3">
                    <div><dt className="text-[#657794]">Issued</dt><dd>{timestamp(key.issued_at)}</dd></div>
                    <div><dt className="text-[#657794]">Expires</dt><dd>{timestamp(key.expires_at)}</dd></div>
                    <div><dt className="text-[#657794]">Last used</dt><dd>{timestamp(key.last_used_at)}</dd></div>
                    {key.revoked_at && <div><dt className="text-[#657794]">Revoked</dt><dd>{timestamp(key.revoked_at)}</dd></div>}
                  </dl>
                  {active && (
                    <div className="flex gap-2 flex-wrap">
                      <Button size="sm" variant="outline" aria-label={'Rotate ' + key.prefix}
                        onClick={() => edit({ type: 'rotate', app, key })}>Rotate</Button>
                      <Button size="sm" variant="danger" aria-label={'Revoke ' + key.prefix}
                        onClick={() => confirm({ app, key })}>Revoke</Button>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </Card>
  );
}

function ApplicationsList() {
  const { lost } = useConnectivity();
  const { profile } = useInstallation();
  const { capabilities } = useIntegrationManagement();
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

  const unavailable = busy || lost || Boolean(error);
  return (
    <section className="space-y-4">
      <header className="flex items-center justify-between gap-3 flex-wrap">
        <h2 className="text-[18px] font-bold text-[#111B37]">Applications</h2>
        <div className="flex gap-2">
          <IconButton label="Refresh applications" disabled={busy} onClick={() => setReload(value => value + 1)}>
            <RefreshCw size={16} aria-hidden="true" />
          </IconButton>
          <Button className="!rounded-control" disabled={unavailable || !apps}
            icon={<Plus size={16} aria-hidden="true" />} onClick={() => setAction({ type: 'create' })}>
            New application
          </Button>
        </div>
      </header>
      <ModelPublications />
      {profile?.role === 'EDGE' && capabilities.includes('model_result.manage') && <ModelResultConsent />}
      {profile?.role === 'EDGE' && <EdgeExportConsent key={profile.installation_id} profile={profile} />}
      {error && <p role="alert" className="text-[13px] text-red-700">{error}</p>}
      {!error && lost && <p role="alert" className="text-[13px] text-red-700">Connection lost. Refresh to check current access.</p>}
      {busy && <p role="status" className="text-[13px] text-[#657794]">Loading applications…</p>}
      {!unavailable && apps?.length === 0 && (
        <Card><p className="text-[13px] text-[#657794]">Create an application to give an external client read access to selected sources.</p></Card>
      )}
      {!lost && !error && (
        <fieldset aria-busy={busy} disabled={busy} className="space-y-4 min-w-0">
          {apps?.map(app => (
            <ApplicationCard key={app.id} app={app} edit={setAction} confirm={item => {
              setConfirmationError('');
              setConfirmation(item);
            }} />
          ))}
        </fieldset>
      )}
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
