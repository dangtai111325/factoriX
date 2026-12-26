import { InlineNotice } from '../../components/common/InlineNotice';
import { Checkbox as CheckboxControl, TextInput as InputControl } from '../../components/common/FormControls';
import React, { useEffect, useState } from 'react';
import { ChevronDown, Search } from 'lucide-react';
import { ApiError } from '../../api/client';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { useConnectivity } from '../../lib/connectivity';
import type { InstallationProfile } from '../installation';
import { makeSignalExportBatch, MAX_SIGNAL_EXPORTS, setSignalExportBatch, listExternalExports, setExternalExport, listAssetExports, setAssetExport, listFieldExports, setFieldExport, type FieldExportConsent, type ExportConsent, type AssetExportConsent } from './applicationsApi';

function exportError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 409) return 'The Center connection or sharing policy changed. Refresh to review the current settings.';
    if (error.status === 403) return 'This account cannot change external sharing.';
    if (error.status === 422 || error.status === 404) return 'This signal is no longer eligible. Refresh to check the sharing policy.';
  }
  return 'Could not verify the export permission. Refresh before trying again.';
}

type Consent = ExportConsent | AssetExportConsent | FieldExportConsent;
function consentId(item: Consent) { return 'model_field_id' in item ? item.model_field_id : 'asset_id' in item ? item.asset_id : item.signal_id; }

function ExportList({ profile, kind }: { profile: InstallationProfile; kind: 'signal' | 'asset' | 'model_field' }) {
  const { lost } = useConnectivity();
  const [query, setQuery] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const cursor = cursors[cursors.length - 1];
  const [rows, setRows] = useState<Consent[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<Consent | null>(null);
  const [notice, setNotice] = useState('');
  const [batch, setBatch] = useState<ExportConsent[]>([]);
  const [confirmBatch, setConfirmBatch] = useState<ExportConsent[] | null>(null);
  const targetEnabled = batch.length ? !batch[0].enabled : false;
  const checkedIds = new Set(batch.map(row => row.signal_id));

  function compatible(row: ExportConsent) {
    if (checkedIds.has(row.signal_id)) return true;
    try { makeSignalExportBatch([...batch,row], !row.enabled); return true; }
    catch { return false; }
  }
  function toggle(row: ExportConsent) {
    setNotice('');
    setBatch(previous => {
      if(previous.some(r => r.signal_id===row.signal_id))return previous.filter(r => r.signal_id!==row.signal_id);
      const next=[...previous,row];
      try {makeSignalExportBatch(next,!row.enabled);return next;} catch{return previous;}
    });
  }
  async function applyBatch() {
    if(!confirmBatch?.length || lost || error || loading)return;
    try {
      const result=await setSignalExportBatch(confirmBatch,!confirmBatch[0].enabled);
      const ids=new Set(result.signal_ids);
      setRows(old=>old.map(r=>'signal_id' in r && ids.has(r.signal_id)?{...r,enabled:result.enabled}:r));
      const status=result.enabled?'Allowed on this Edge.':
        result.center_confirmed===true?'Withdrawn; the Center confirmed access is blocked.':'Withdrawn on this Edge; Center acknowledgement is pending.';
      setNotice(ids.size+' signals. '+status+' Catalog revision '+result.catalog_revision+'.');
      setConfirmBatch(null);setBatch([]);setRefresh(n=>n+1);
    } catch(err) {
      setError(exportError(err));
      setConfirmBatch(null);setBatch([]);
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    const timer = window.setTimeout(async () => {
      try {
        const data = kind === 'model_field' ? await listFieldExports(query, controller.signal, cursor || undefined)
          : kind === 'asset' ? await listAssetExports(query, controller.signal, cursor || undefined)
          : await listExternalExports(query, controller.signal, cursor || undefined);
        if (!controller.signal.aborted) { setRows(data.items); setNextCursor(data.next_cursor || null); }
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
  }, [query, refresh, kind, cursor]);

  async function apply() {
    if (!selected || lost || error) return;
    try {
      const result = 'model_field_id' in selected ? await setFieldExport(selected, !selected.enabled)
        : 'asset_id' in selected ? await setAssetExport(selected, !selected.enabled) : await setExternalExport(selected, !selected.enabled);
      setRows(items => items.map(item => item === selected ? { ...item, enabled: result.enabled } : item));
      const state = result.enabled ? 'Allowed' : 'Withdrawn';
      setNotice((!result.enabled && result.center_confirmed === true ? 'Withdrawn. The Center has blocked access.'
        : !result.enabled && result.center_confirmed === false ? 'Withdrawn on this Edge. Center acknowledgement is pending.'
        : state + ' on this Edge for ' + selected.label + '.') + ' ' +
        (result.catalog_revision === null ? 'No policy change was needed.' : 'Catalog revision ' + result.catalog_revision + ' queued.') +
        ' Check the Center after synchronization.');
      setSelected(null);setBatch([]);
    } catch (err) {
      setError(exportError(err));
    }
  }

  const unavailable = loading || lost || Boolean(error);
  return (
    <div className="border-t border-fx-border p-5 space-y-3 text-[13px] text-fx-body">
      <p>Allow the paired Center to grant access to an individual {kind === 'model_field' ? 'published model field' : kind}. Each application needs its own grant. Asset consent excludes children and signals.</p>
      <div className="flex gap-2 flex-wrap items-center">
        <label className="relative flex-1 min-w-[12rem]">
          <Search className="absolute left-3 top-2.5 text-fx-muted" size={16} aria-hidden="true" />
          <InputControl type="search" className="!pl-9" aria-label={'Search ' + kind + 's for Center export'}
            value={query} maxLength={256} placeholder={'Search by ' + (kind === 'model_field' ? 'field' : kind) + ' or path'}
            onChange={event => { setQuery(event.target.value); setCursors([null]); setNextCursor(null); setNotice(''); setLoading(true); }} />
        </label>
        <Button variant="outline" disabled={loading} onClick={() => { setRefresh(value => value + 1); setNotice(''); setBatch([]); }}>
          Refresh
        </Button>
      </div>
      {loading && <p role="status">Checking export permissions…</p>}
      {notice && <p role="status" className="break-words text-[#24633F]">{notice}</p>}
      {error && <InlineNotice>{error}</InlineNotice>}
      {lost && !error && <InlineNotice>Connection lost. Refresh to review current permissions.</InlineNotice>}
      {!unavailable && !rows.length && (
        <p>{query.trim() ? 'No matching sources.' : 'No eligible sources. Check the Center connection and sharing scope.'}</p>
      )}
      {kind==='signal' && <div className="space-y-2 rounded-control border border-fx-border p-3">
        <p>{batch.length} of {MAX_SIGNAL_EXPORTS} signals selected. Select matching current permissions for one Center.</p>
        {batch.length>0 && <><details><summary className="cursor-pointer">Review selected signals</summary>
          <ul className="max-h-40 overflow-y-auto">{batch.map(r=><li key={r.signal_id} className="py-1">
            <a href={'/collector/signals?signalId='+encodeURIComponent(r.signal_id)} className="underline">{r.path} · {r.label}</a>
            <Button type="button" size="sm" variant="ghost" className="ml-2" onClick={()=>toggle(r)}>Remove</Button></li>)}</ul></details>
          <div className="flex flex-wrap gap-2"><Button size="sm" variant={targetEnabled?'outline':'danger'} disabled={unavailable}
            onClick={()=>setConfirmBatch([...batch])}>{targetEnabled?'Allow export':'Withdraw export'} for {batch.length} signals</Button>
            <Button size="sm" variant="outline" onClick={()=>setBatch([])}>Clear selection</Button></div></>}
      </div>}
      {!unavailable && rows.length === 50 && <p>Showing the first 50 matches. Refine the search to find other sources.</p>}
      {!unavailable && (
        <ul className="divide-y divide-fx-border max-h-96 overflow-auto">
          {rows.map(item => (
            <li key={consentId(item)} className="flex flex-wrap items-center justify-between gap-3 py-3">
              {'signal_id' in item && <CheckboxControl checked={checkedIds.has(item.signal_id)} disabled={!compatible(item)}
                aria-label={'Select '+item.label+' · '+item.path} onChange={()=>toggle(item)}/>}
              <div className="min-w-0 flex-1 break-words">
                <h4 className="font-semibold text-fx-ink">{item.label}</h4>
                <p className="text-xs text-fx-muted">{item.path}</p>
                <p className="break-all text-xs text-fx-muted">Center {item.peer_installation_id}</p>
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
      {!unavailable && (cursors.length > 1 || nextCursor) && <div className="flex items-center justify-end gap-2">
        <Button size="sm" variant="outline" disabled={cursors.length < 2} onClick={() => setCursors(old => old.slice(0, -1))}>Previous</Button>
        <span>Page {cursors.length}</span>
        <Button size="sm" variant="outline" disabled={!nextCursor} onClick={() => {
          if (nextCursor) setCursors(old => [...old, nextCursor]);
        }}>Next</Button>
      </div>}
      {confirmBatch && <ConfirmDialog isOpen title={(!confirmBatch[0].enabled?'Allow export':'Withdraw export')+' for '+confirmBatch.length+' signals?'}
        message={confirmBatch[0].enabled?'The Center will block applications from reading the selected signals after it acknowledges the withdrawal.':'The paired Center may grant applications access to these exact signals.'}
        confirmLabel={(confirmBatch[0].enabled?'Withdraw ':'Allow ')+confirmBatch.length+' signals'} busyLabel="Saving…"
        variant={confirmBatch[0].enabled?'danger':'primary'} confirmDisabled={unavailable} onConfirm={applyBatch} onCancel={()=>setConfirmBatch(null)}>
        <p>Edge {profile.display_name} · {profile.installation_id}</p>
        <p>Center <a className="underline break-all" href="/edge/connection">{confirmBatch[0].peer_installation_id}</a></p>
        <p>Origin epoch {confirmBatch[0].origin_epoch} · Policy revision {confirmBatch[0].policy_revision}</p>
        <ul className="max-h-52 overflow-auto divide-y">{confirmBatch.map(row=><li className="py-1" key={row.signal_id}>
          <a className="underline" href={'/collector/signals?signalId='+encodeURIComponent(row.signal_id)}>{row.label} · {row.path}</a>
          <small className="block break-all">{row.signal_id}</small></li>)}</ul>
      </ConfirmDialog>}
      {selected && (
        <ConfirmDialog isOpen wide title={selected.enabled ? 'Withdraw permission?' : 'Allow export through Center?'}
          message={selected.enabled
            ? 'Center applications will lose access to this resource when the updated policy takes effect. Previously delivered data cannot be recalled.'
            : 'The paired Center may grant applications read access to this ' + (kind === 'model_field' ? 'published model field' : kind) + '. This permission applies only to the resource below.'}
          confirmLabel={selected.enabled ? 'Withdraw' : 'Allow export'} busyLabel="Saving…"
          confirmDisabled={lost || !!error} error={error || (lost ? 'Connection lost. Refresh before retrying.' : null)}
          onConfirm={apply} onCancel={() => setSelected(null)}>
          <dl className="space-y-2 break-words">
            <div><dt className="font-semibold">Edge</dt><dd>{profile.display_name} · {profile.installation_id}</dd></div>
            <div><dt className="font-semibold">{kind === 'asset' ? 'Asset' : kind === 'model_field' ? 'Model field' : 'Signal'}</dt><dd>{selected.label} · {selected.path}</dd>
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
  const [kind, setKind] = useState<'signal' | 'asset' | 'model_field'>('signal');
  return (
    <Card className="p-0">
      <button type="button" className="w-full flex gap-3 items-center p-5 text-left"
        aria-expanded={opened} onClick={() => setOpened(value => !value)}>
        <ChevronDown className={opened ? 'shrink-0 rotate-180' : 'shrink-0'} size={16} aria-hidden="true" />
        <span className="min-w-0 break-words">
          <span className="block text-[14px] font-bold text-fx-ink">External sharing through Center</span>
          <span className="block text-xs text-fx-muted mt-1">{profile.display_name} · Edge permissions by resource</span>
        </span>
      </button>
      {opened && <>
        <div className="flex gap-2 px-5 pb-3">
          {(['signal', 'asset', 'model_field'] as const).map(value => <Button key={value} size="sm" variant={kind === value ? 'secondary' : 'outline'}
            aria-pressed={kind === value} onClick={() => setKind(value)}>{value === 'signal' ? 'Signals' : value === 'asset' ? 'Assets' : 'Model fields'}</Button>)}
        </div>
        <ExportList key={kind} profile={profile} kind={kind} />
      </>}
    </Card>
  );
}
