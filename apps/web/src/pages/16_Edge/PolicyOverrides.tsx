import React, { useEffect, useState } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { getFleetEdgeMirrors, type PolicyMode, type SyncPolicyRule } from '../../features/edge';
import { translateApiError } from '../../utils/apiErrors';
import { mirrorOptions, sourceMatches, upsertRule, type RuleKind } from './syncCatalog';

type Props = {
  fleetId: string;
  origin: string;
  rules: SyncPolicyRule[];
  setRules: (rules: SyncPolicyRule[]) => void;
  busy: boolean;
  readOnly: boolean;
};

const signalModes = { signal_operational: 'Operational history', signal_recorded: 'Managed history' };
const modelModes = { model_recorded: 'Recorded model fields', model_snapshot: 'Model snapshots' };

export function PolicyOverrides({ fleetId, origin, rules, setRules, busy, readOnly }: Props) {
  const [catalog, setCatalog] = useState<ReturnType<typeof mirrorOptions>>();
  const [error, setError] = useState('');
  const [kind, setKind] = useState<RuleKind>('signal');
  const [mode, setMode] = useState<PolicyMode>('FULL_HISTORY');
  const [history, setHistory] = useState('signal_operational');
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState('');

  useEffect(() => {
    let current = true;
    getFleetEdgeMirrors(fleetId).then((data) => {
      if (current) setCatalog(mirrorOptions(data, origin));
    }).catch((err) => {
      if (current) setError(translateApiError(err));
    });
    return () => { current = false; };
  }, [fleetId, origin]);

  const modes = kind === 'model' ? modelModes : signalModes;
  const results = (catalog?.[kind] || []).filter((item) => sourceMatches(item, query));
  const visible = results.slice(0, 60);
  const source = visible.find((item) => item.id === selected);
  const unsupported = mode === 'FULL_HISTORY' && source?.canHistory === false;
  const existing = rules.some((r) => r.selector_kind === kind && r.selector_id === selected);

  function addRule() {
    if (!source || unsupported || busy) return;
    const history_modes = mode === 'FULL_HISTORY' ? (history === 'both' ? Object.keys(modes) : [history]) : [];
    setRules(upsertRule(rules, { selector_kind: kind, selector_id: source.id, mode, history_modes }));
    setSelected('');
  }

  return (
    <fieldset disabled={busy} className="min-w-0 space-y-3 border-t border-[#E3EAF3] pt-3 text-[13px]">
      <legend className="font-semibold">Source overrides ({rules.length})</legend>
      {readOnly ? null : error ? <p role="alert">{error} Refresh to reload sources.</p> : !catalog ? <p role="status">Loading sources…</p> : (
        <>
          <div className="flex flex-wrap items-end gap-3">
            <label>Source type
              <select className="fx-input block" value={kind} onChange={(e) => {
                const next = e.target.value as RuleKind;
                setKind(next);
                setSelected('');
                setQuery('');
                setHistory(next === 'model' ? 'model_recorded' : 'signal_operational');
              }}>
                <option value="signal">Signal</option>
                <option value="resource">Resource</option>
                <option value="model">Data Model</option>
              </select>
            </label>
            <label className="min-w-0 grow">Search sources
              <input className="fx-input w-full" type="search" placeholder="Path, code, name or source ID" value={query}
                onChange={(e) => { setQuery(e.target.value); setSelected(''); }} />
            </label>
          </div>
          <label className="block">Source on selected Edge
            <select className="fx-input w-full" value={selected} onChange={(e) => setSelected(e.target.value)}>
              <option value="" disabled>{results.length ? 'Choose a source' : 'No matching sources'}</option>
              {visible.map((item) => <option key={item.id} value={item.id}>{item.label} · {item.id.slice(0, 8)}</option>)}
            </select>
          </label>
          <p role="status" className="break-words text-xs text-slate-600">
            {source ? `${source.label} · ${source.id}` : results.length > visible.length
              ? `Showing ${visible.length} of ${results.length}. Refine your search to narrow the list.`
              : `${results.length} matching sources`}
          </p>
          <div className="flex flex-wrap items-end gap-3">
            <label>Override mode
              <select className="fx-input block" value={mode} onChange={(e) => setMode(e.target.value as PolicyMode)}>
                <option value="LOCAL_ONLY">LOCAL_ONLY</option>
                <option value="LATEST">LATEST</option>
                <option value="FULL_HISTORY">FULL_HISTORY</option>
              </select>
            </label>
            {mode === 'FULL_HISTORY' && <label>History representation
              <select className="fx-input block" value={history} onChange={(e) => setHistory(e.target.value)}>
                {Object.entries(modes).map(([id, name]) => <option value={id} key={id}>{name}</option>)}
                <option value="both">Both representations</option>
              </select>
            </label>}
            <Button variant="secondary" size="sm" icon={<Plus className="w-4 h-4" />} disabled={!source || unsupported} onClick={addRule}>
              {existing ? 'Update Rule' : 'Add Rule'}
            </Button>
          </div>
          {unsupported && <p role="alert">History is unavailable for this signal.</p>}
        </>
      )}
      {rules.map((r, i) => {
        const label = r.selector_kind === 'edge' ? r.selector_id : catalog?.[r.selector_kind].find(
          (item) => item.id === r.selector_id && (item.fieldPath || '') === (r.field_path || ''))?.label;
        return (
          <div key={JSON.stringify([r.selector_kind, r.selector_id, r.field_path])} className="flex items-center gap-3 border-t py-2">
            <div className="min-w-0 grow break-words">
              <div title={r.selector_id}>{label || [r.selector_kind, r.selector_id, r.field_path].filter(Boolean).join(' / ')}</div>
              <strong>{r.mode}</strong> {r.history_modes?.join(' · ')}
            </div>
            {!readOnly && (
              <button type="button" className="flex items-center gap-1 text-red-700 hover:underline"
                onClick={() => setRules(rules.filter((_, j) => j !== i))}>
                <Trash2 className="w-4 h-4" /> Remove
              </button>
            )}
          </div>
        );
      })}
    </fieldset>
  );
}
