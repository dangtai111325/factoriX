import { Checkbox as CheckboxControl, TextInput as InputControl, Select as SelectControl } from '../../components/common/FormControls';
import React, { useEffect, useState } from 'react';
import { Search, X } from 'lucide-react';
import { Button } from '../../components/common/Button';
import {
  grantIdentity, permissionLabels, searchGrants, type Grant, type GrantOption, type GrantKind, type Scope,
} from './applicationsApi';

function SourceName({ grant, option }: { grant: Grant; option?: GrantOption }) {
  return (
    <span className="min-w-0 flex-1 break-words">
      <span className="block text-[13px] font-semibold text-[#111B37]">
        {option?.label || grant.field_path || grant.source_id}
      </span>
      <span className="block text-xs text-[#526580]">
        {option?.origin_name || grant.origin_id} · {grant.source_kind.replace('_', ' ')}
        {option?.path && ' · ' + option.path}
      </span>
      <span className="block break-all font-mono text-[12px] text-[#526580]">
        {grant.source_id}{grant.field_path && ' / ' + grant.field_path}
      </span>
    </span>
  );
}

export function ApplicationScope({ scope, onChange }: { scope: Scope; onChange: (scope: Scope) => void }) {
  const [kind, setKind] = useState<GrantKind>('signal');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const cursor = cursors[cursors.length - 1];
  const [query, setQuery] = useState('');
  const [retry, setRetry] = useState(0);
  const [results, setResults] = useState<GrantOption[]>([]);
  const [known, setKnown] = useState<Map<string, GrantOption>>(() => new Map());
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading');

  useEffect(() => {
    const controller = new AbortController();
    setStatus('loading');
    const timer = window.setTimeout(async () => {
      try {
        const { items, next_cursor } = await searchGrants(query, controller.signal, kind, cursor || undefined);
        if (controller.signal.aborted) return;
        setResults(items);
        setNextCursor(next_cursor || null);
        setKnown(previous => {
          const next = new Map(previous);
          for (const item of items) next.set(grantIdentity(item.grant), item);
          return next;
        });
        setStatus('ready');
      } catch {
        if (!controller.signal.aborted) setStatus('error');
      }
    }, 250);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [query, retry, kind, cursor]);

  const selected = new Set(scope.grants.map(grantIdentity));
  const choices = new Set(scope.permissions);
  for (const grant of scope.grants) {
    const option = known.get(grantIdentity(grant));
    for (const permission of [...(option?.permissions || []), ...(grant.include_descendants ? option?.subtree_permissions || [] : [])]) choices.add(permission);
  }

  function updateGrants(grants: Grant[]) {
    const options = grants.map(grant => known.get(grantIdentity(grant)));
    const permissions = scope.permissions.filter(permission =>
      options.some((option, index) => !option || option.permissions.includes(permission) || (grants[index].include_descendants && option.subtree_permissions?.includes(permission))));
    onChange({ grants, permissions });
  }

  return (
    <div className="space-y-4">
      <div>
        <label htmlFor="app-source-kind" className="text-[12px] font-semibold">Source type</label>
        <SelectControl id="app-source-kind" className="ml-2" value={kind} onChange={event => {
          setKind(event.target.value as GrantKind); setQuery(''); setResults([]); setCursors([null]); setNextCursor(null); setStatus('loading');
        }}>
          <option value="signal">Signals</option><option value="asset">Assets</option>
          <option value="model">Data models</option><option value="model_field">Model fields</option>
          <option value="dashboard">Dashboards</option><option value="report">Report runs</option>
        </SelectControl>
        <label htmlFor="app-source-filter" className="mt-2 block text-[12px] font-semibold">Sources</label>
        <div className="relative mt-1">
          <Search className="absolute left-3 top-2.5 text-[#657794]" size={16} aria-hidden="true" />
          <InputControl id="app-source-filter" type="search" className="!pl-9" value={query}
            maxLength={256} onChange={event => { setQuery(event.target.value); setCursors([null]); setNextCursor(null); }}
            onKeyDown={event => { if (event.key === 'Enter') event.preventDefault(); }} placeholder="Search by source or path" />
        </div>
        {kind === 'dashboard' && <p className="mt-2 text-xs text-[#526580]">
          Published dashboards require matching signal grants for every direct source. Add those signals or asset descendants before saving.
        </p>}
        {kind === 'report' && <p className="mt-2 text-xs text-[#526580]">
          Select a completed report run. Reading or downloading it also requires current history access to every input
          and access to any scope metadata. Add those grants separately. Review the authored report text before sharing.
          Reports containing alarm journals or operational metrics are unavailable externally.
        </p>}
        <div className="mt-2 max-h-44 overflow-y-auto rounded-control border border-[#E3EAF3] divide-y divide-[#E3EAF3]">
          {status === 'loading' && <p className="p-3" role="status">Finding sources…</p>}
          {status === 'error' && (
            <div className="p-3 flex gap-2 flex-wrap items-center">
              <p className="text-red-700" role="alert">Could not load sources. Your selection is preserved.</p>
              <Button type="button" size="sm" variant="outline" onClick={() => setRetry(value => value + 1)}>Retry</Button>
            </div>
          )}
          {status === 'ready' && !results.length && <p className="p-3">No available sources match this search.</p>}
          {status === 'ready' && results.map(option => {
            const id = grantIdentity(option.grant);
            return (
              <label key={id} className="flex items-start gap-3 p-3 hover:bg-[#F9FAFD] cursor-pointer">
                <CheckboxControl className="mt-1 h-4 w-4" checked={selected.has(id)}
                  disabled={!selected.has(id) && scope.grants.length >= 1000}
                  onChange={event => updateGrants(event.target.checked
                    ? [...scope.grants, { ...option.grant, include_descendants: false }]
                    : scope.grants.filter(grant => grantIdentity(grant) !== id))} />
                <SourceName grant={option.grant} option={option} />
              </label>
            );
          })}
        </div>
        {status === 'ready' && (cursors.length > 1 || nextCursor) && <div className="mt-2 flex items-center gap-2">
          <Button type="button" size="sm" variant="outline" disabled={cursors.length < 2}
            onClick={() => setCursors(old => old.slice(0, -1))}>Previous</Button>
          <span className="text-xs text-[#657794]">Page {cursors.length}</span>
          <Button type="button" size="sm" variant="outline" disabled={!nextCursor}
            onClick={() => { if (nextCursor) setCursors(old => [...old, nextCursor]); }}>Next</Button>
        </div>}
        {status === 'ready' && results.length === 50 && !nextCursor && (
          <p className="text-xs mt-1 text-[#657794]">Refine the search to find additional sources.</p>
        )}
      </div>
      {scope.grants.length >= 1000 && <p role="status">This application has reached the limit of 1,000 sources.</p>}
      {scope.grants.length > 0 && (
        <section className="space-y-2">
          <h4 className="font-semibold" aria-live="polite">Selected sources ({scope.grants.length})</h4>
          {scope.grants.map(grant => {
            const id = grantIdentity(grant);
            const option = known.get(id);
            return (
              <div key={id} className="rounded-control bg-[#F5F8FC] p-3">
                <div className="flex gap-2 items-center">
                  <SourceName grant={grant} option={option} />
                  <Button type="button" variant="ghost" size="sm" aria-label={'Remove ' + (option?.label || grant.source_id) + ' from ' + (option?.origin_name || grant.origin_id)}
                    onClick={() => updateGrants(scope.grants.filter(item => item !== grant))}>
                    <X size={16} aria-hidden="true" />
                  </Button>
                </div>
                {grant.source_kind === 'asset' && (
                  <label className="mt-2 flex gap-2 items-center text-xs">
                    <CheckboxControl className="w-4 h-4" checked={grant.include_descendants}
                      onChange={event => updateGrants(scope.grants.map(item => item === grant
                        ? { ...item, include_descendants: event.target.checked } : item))} />
                    Include current and future descendants and their signals where permitted
                  </label>
                )}
              </div>
            );
          })}
        </section>
      )}
      <fieldset>
        <legend className="font-semibold">Read permissions</legend>
        <p className="mt-1 text-xs text-[#526580]">
          {choices.size ? 'Permissions apply to supported sources. Asset signal and value access requires descendant sharing and separate owner consent.' : 'Choose sources to see available permissions.'}
        </p>
        <div className="mt-2 grid sm:grid-cols-2 gap-2">
          {Array.from(choices).sort().map(permission => (
            <label key={permission} className="flex gap-2 items-center text-[13px] min-h-8 cursor-pointer">
              <CheckboxControl className="w-4 h-4" checked={scope.permissions.includes(permission)}
                onChange={event => onChange({ ...scope, permissions: event.target.checked
                  ? [...scope.permissions, permission] : scope.permissions.filter(item => item !== permission) })} />
              {permissionLabels[permission] || permission}
            </label>
          ))}
        </div>
      </fieldset>
    </div>
  );
}
