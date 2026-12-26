import { PickerResults, SearchField } from '../../components/common/SearchPicker';
import React, { useEffect, useId, useMemo, useState } from 'react';
import { Button } from '../../components/common/Button';
import type { ExportScope } from '../../features/edge';
import { loadSharingCatalog, sharingPage, type DenyKey, type SharingCatalog, type SharingOption } from './sharingScopeCatalog';

type CatalogState = { status: 'loading' } | { status: 'error' } | { status: 'ready'; catalog: SharingCatalog };

export function useSharingCatalog(enabled: boolean) {
  const [state, setState] = useState<CatalogState>({ status: 'loading' });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!enabled) return;
    let active = true;
    const controller = new AbortController();
    setState({ status: 'loading' });
    void loadSharingCatalog(controller.signal).then(
      (catalog) => { if (active) setState({ status: 'ready', catalog }); },
      () => { controller.abort(); if (active) setState({ status: 'error' }); },
    );
    return () => { active = false; controller.abort(); };
  }, [enabled, attempt]);
  return {
    state,
    reload: () => { setState({ status: 'loading' }); setAttempt((value) => value + 1); },
  };
}

function DenyList({ options, selectedIds, label, singular, disabled, onToggle }: {
  options: SharingOption[];
  selectedIds: string[];
  label: 'Resources' | 'Signals';
  singular: 'resource' | 'signal';
  disabled?: boolean;
  onToggle: (id: string) => void;
}) {
  const searchId = useId();
  const [query, setQuery] = useState('');
  const [deniedOnly, setDeniedOnly] = useState(false);
  const [page, setPage] = useState(0);
  const selected = useMemo(() => new Set(selectedIds), [selectedIds]);
  const unseen = selected.size - options.filter((item) => selected.has(item.id)).length;
  const view = useMemo(() => sharingPage(options, query, selected, deniedOnly, page), [options, query, selected, deniedOnly, page]);

  return (
    <fieldset className="border border-[#E3EAF3] rounded-xl p-3 space-y-2" disabled={disabled}>
      <legend className="font-semibold text-[12px] text-[#334568] px-1">{label}</legend>
      <p className="text-[12px] text-[#657794]">
        {selected.size} denied · {options.length} local {label.toLowerCase()}
        {unseen > 0 ? ` · ${unseen} unavailable (rules retained)` : ''}
      </p>
      <label htmlFor={searchId} className="block text-[12px] font-semibold text-[#334568]">Search {label.toLowerCase()}</label>
      <SearchField id={searchId} label={'Search ' + label.toLowerCase()} placeholder="Name, key, code, path or ID"
        value={query} onChange={value => { setQuery(value); setPage(0); }} />
      <label className="flex items-center gap-2 text-[12px] text-[#334568] cursor-pointer">
        <input type="checkbox" checked={deniedOnly} onChange={(e) => { setDeniedOnly(e.target.checked); setPage(0); }} />
        Show denied only
      </label>
      <div className="text-[12px] text-fx-muted" aria-live="polite">
        Showing {view.first}–{view.last} of {view.matched} matching {label.toLowerCase()} ({options.length} total)
      </div>
      <PickerResults rows={view.rows} rowKey={option => option.id} page={view.pageIndex} pageCount={view.pageCount}
        onPage={setPage} name={singular} empty={options.length ? 'No matching entries.' : 'No local ' + label.toLowerCase() + ' available.'}
        render={option => <label className="flex items-start gap-2.5 px-3 py-2 hover:bg-[#F8FAFC] cursor-pointer">
          <input type="checkbox" className="mt-1 shrink-0" checked={selected.has(option.id)} onChange={() => onToggle(option.id)} />
          <span className="min-w-0">
            <span className="block text-[12px] font-medium text-[#111B37] break-words">Deny: {option.label}</span>
            <span className="block text-[12px] text-fx-muted break-all">{option.pathCode ? option.pathCode + ' · ' : ''}ID: {option.id}</span>
          </span>
        </label>} />
    </fieldset>
  );
}

export function SharingScopePicker({ state, reload, scope, disabled, onToggle }: {
  state: CatalogState;
  reload: () => void;
  scope: ExportScope;
  disabled?: boolean;
  onToggle: (key: DenyKey, id: string) => void;
}) {
  const [activeTab, setActiveTab] = useState<'resources' | 'signals'>('resources');
  if (state.status === 'loading') {
    return <p role="status" className="text-[12px] text-[#657794]">Loading local resources and signals…</p>;
  }
  if (state.status === 'error') {
    return (
      <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 flex flex-wrap items-center justify-between gap-3 text-[12px] text-red-700">
        Could not load all local resources and signals. Existing rules remain selected.
        <Button type="button" variant="secondary" size="sm" onClick={reload}>Retry</Button>
      </div>
    );
  }
  return (
    <div className="space-y-2">
      <p className="text-[12px] text-[#657794]">
        Sharing mode: {scope.mode === 'ALL' ? 'All resources' : 'Selected resources'} · Check entries to deny.
      </p>
      <div className="flex flex-wrap gap-2" aria-label="Exclusion types" role="group">
        <Button type="button" variant={activeTab === 'resources' ? 'primary' : 'secondary'} size="sm"
          aria-pressed={activeTab === 'resources'} onClick={() => setActiveTab('resources')}>
          Resources {state.catalog.resources.length} · {scope.denied_resource_ids.length} denied
        </Button>
        <Button type="button" variant={activeTab === 'signals' ? 'primary' : 'secondary'} size="sm"
          aria-pressed={activeTab === 'signals'} onClick={() => setActiveTab('signals')}>
          Signals {state.catalog.signals.length} · {scope.denied_signal_ids.length} denied
        </Button>
      </div>
      <div hidden={activeTab !== 'resources'}>
        <DenyList options={state.catalog.resources} selectedIds={scope.denied_resource_ids}
          label="Resources" singular="resource" disabled={disabled} onToggle={(id) => onToggle('denied_resource_ids', id)} />
      </div>
      <div hidden={activeTab !== 'signals'}>
        <DenyList options={state.catalog.signals} selectedIds={scope.denied_signal_ids}
          label="Signals" singular="signal" disabled={disabled} onToggle={(id) => onToggle('denied_signal_ids', id)} />
      </div>
    </div>
  );
}
