import React, { useEffect, useState } from 'react';
import { ChevronDown, Search } from 'lucide-react';
import { ApiError } from '../../api/client';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { useConnectivity } from '../../lib/connectivity';
import type { InstallationProfile } from '../installation';
import { listExternalExports, setExternalExport, listAssetExports, setAssetExport, type ExportConsent, type AssetExportConsent } from './applicationsApi';

function exportError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 409) return 'The Center connection or sharing policy changed. Refresh to review the current settings.';
    if (error.status === 403) return 'This account cannot change external sharing.';
    if (error.status === 422 || error.status === 404) return 'This signal is no longer eligible. Refresh to check the sharing policy.';
  }
  return 'Could not verify the export permission. Refresh before trying again.';
}

type Consent = ExportConsent | AssetExportConsent;
function consentId(item: Consent) { return 'asset_id' in item ? item.asset_id : item.signal_id; }

function ExportList({ profile, kind }: { profile: InstallationProfile; kind: 'signal' | 'asset' }) {
  const { lost } = useConnectivity();
  const [query, setQuery] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [rows, setRows] = useState<Consent[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<Consent | null>(null);
  const [notice, setNotice] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    const timer = window.setTimeout(async () => {
      try {
        const data = kind === 'asset' ? await listAssetExports(query, controller.signal) : await listExternalExports(query, controller.signal);
        if (!controller.signal.aborted) setRows(data.items);
      } catch (err) {
        if (!controller.signal.aborted) setError(exportError(err));
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }, 250);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query, refresh, kind]);

  async function apply() {
    if (!selected || lost || error) return;
    try {
      const result = 'asset_id' in selected ? await setAssetExport(selected, !selected.enabled) : await setExternalExport(selected, !selected.enabled);
      setRows(items => items.map(item => item === selected ? { ...item, enabled: result.enabled } : item));
      const state = result.enabled ? 'Allowed' : 'Withdrawn';
      setNotice(state + ' on this Edge for ' + selected.label + '. ' +
        (result.catalog_revision === null ? 'No policy change was needed.' : 'Catalog revision ' + result.catalog_revision + ' queued.') +
        ' Check the Center after synchronization.');
      setSelected(null);
    } catch (err) {
      setError(exportError(err));
    }
  }

  const unavailable = loading || lost || Boolean(error);
  return (
    <div className="border-t border-[#E3EAF3] p-5 space-y-3 text-[13px] text-[#334568]">
      <p>Allow the paired Center to grant access to an individual {kind}. Each application needs its own grant. Asset consent excludes children and signals.</p>
      <div className="flex gap-2 flex-wrap items-center">
        <label className="relative flex-1 min-w-[12rem]">
          <Search className="absolute left-3 top-2.5 text-[#657794]" size={16} aria-hidden="true" />
          <input type="search" className="fx-input !pl-9" aria-label={'Search ' + kind + 's for Center export'}
            value={query} maxLength={256} placeholder={'Search by ' + kind + ' or path'}
            onChange={event => { setQuery(event.target.value); setNotice(''); setLoading(true); }} />
        </label>
        <Button variant="outline" disabled={loading} onClick={() => { setRefresh(value => value + 1); setNotice(''); }}>
          Refresh
        </Button>
      </div>
      {loading && <p role="status">Checking export permissions…</p>}
      {notice && <p role="status" className="break-words text-[#24633F]">{notice}</p>}
      {error && <p role="alert" className="text-red-700">{error}</p>}
      {lost && !error && <p role="alert" className="text-red-700">Connection lost. Refresh to review current permissions.</p>}
      {!unavailable && !rows.length && (
        <p>{query.trim() ? 'No matching sources.' : 'No eligible sources. Check the Center connection and sharing scope.'}</p>
      )}
      {!unavailable && rows.length === 50 && <p>Showing the first 50 matches. Refine the search to find other sources.</p>}
      {!unavailable && (
        <ul className="divide-y divide-[#E3EAF3] max-h-96 overflow-auto">
          {rows.map(item => (
            <li key={consentId(item)} className="flex flex-wrap items-center justify-between gap-3 py-3">
              <div className="min-w-0 flex-1 break-words">
                <h4 className="font-semibold text-[#111B37]">{item.label}</h4>
                <p className="text-xs text-[#526580]">{item.path}</p>
                <p className="break-all text-xs text-[#526580]">Center {item.peer_installation_id}</p>
              </div>
              <Badge variant={item.enabled ? 'good' : 'neutral'}>{item.enabled ? 'Allowed' : 'Blocked'}</Badge>
              <Button size="sm" variant={item.enabled ? 'danger' : 'outline'}
                aria-label={(item.enabled ? 'Withdraw export for ' : 'Allow export for ') + item.label + ' · ' + item.path}
                onClick={() => { setSelected(item); setNotice(''); }}>
                {item.enabled ? 'Withdraw' : 'Allow export'}
              </Button>
            </li>
          ))}
        </ul>
      )}
      {selected && (
        <ConfirmDialog isOpen wide title={selected.enabled ? 'Withdraw permission?' : 'Allow export through Center?'}
          message={selected.enabled
            ? 'Center applications will lose access to this resource when the updated policy takes effect. Previously delivered data cannot be recalled.'
            : 'The paired Center may grant applications read access to this ' + kind + '. This permission applies only to the resource below.'}
          confirmLabel={selected.enabled ? 'Withdraw' : 'Allow export'} busyLabel="Saving…"
          confirmDisabled={lost || !!error} error={error || (lost ? 'Connection lost. Refresh before retrying.' : null)}
          onConfirm={apply} onCancel={() => setSelected(null)}>
          <dl className="space-y-2 break-words">
            <div><dt className="font-semibold">Edge</dt><dd>{profile.display_name} · {profile.installation_id}</dd></div>
            <div><dt className="font-semibold">{kind === 'asset' ? 'Asset' : 'Signal'}</dt><dd>{selected.label} · {selected.path}</dd>
              <dd className="break-all">{consentId(selected)}</dd></div>
            <div><dt className="font-semibold">Center</dt><dd className="break-all">{selected.peer_installation_id}</dd></div>
            <div><dt className="font-semibold">Current policy</dt>
              <dd>Epoch {selected.origin_epoch} · Revision {selected.policy_revision}</dd></div>
          </dl>
        </ConfirmDialog>
      )}
    </div>
  );
}

export function EdgeExportConsent({ profile }: { profile: InstallationProfile }) {
  const [opened, setOpened] = useState(false);
  const [kind, setKind] = useState<'signal' | 'asset'>('signal');
  return (
    <Card className="p-0">
      <button type="button" className="w-full flex gap-3 items-center p-5 text-left"
        aria-expanded={opened} onClick={() => setOpened(value => !value)}>
        <ChevronDown className={opened ? 'shrink-0 rotate-180' : 'shrink-0'} size={16} aria-hidden="true" />
        <span className="min-w-0 break-words">
          <span className="block text-[14px] font-bold text-[#111B37]">External sharing through Center</span>
          <span className="block text-xs text-[#526580] mt-1">{profile.display_name} · Edge permissions by resource</span>
        </span>
      </button>
      {opened && <>
        <div className="flex gap-2 px-5 pb-3">
          {(['signal', 'asset'] as const).map(value => <Button key={value} size="sm" variant={kind === value ? 'secondary' : 'outline'}
            aria-pressed={kind === value} onClick={() => setKind(value)}>{value === 'signal' ? 'Signals' : 'Assets'}</Button>)}
        </div>
        <ExportList key={kind} profile={profile} kind={kind} />
      </>}
    </Card>
  );
}
