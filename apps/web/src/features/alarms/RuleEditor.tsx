import React, { useEffect, useState } from 'react';
import { SourceInspector } from '../dataSources/SourceInspector';
import { ApiError } from '../../api/client';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { SearchField } from '../../components/common/SearchPicker';
import { listOutputs, type Output } from '../integrations/outputsApi';
import { alarmGet, alarmWrite, alarmUrl, type AlarmKind, type AlarmSource, type Condition, type Page, type Rule, type Severity } from './alarmApi';
import { conditionChoices, ruleInitial, rulePayload, type RuleInput } from './ruleModel';

type Preview = { transitions: { transition: string; at: string }[]; state: string };
const kinds: { value: AlarmKind; label: string }[] = [
  { value: 'signal', label: 'Signal' }, { value: 'model_field', label: 'Model field' },
  { value: 'connection', label: 'Connection' }, { value: 'edge', label: 'Edge' }, { value: 'system', label: 'System' },
];
const severities: Severity[] = ['INFO', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'];

type RuleRevision = { revision: number; spec: RuleInput; actor: string; reason: string | null; occurred_at: string };
function RuleRevisions({ id }: { id: string }) {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<RuleRevision[] | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setError('');
    alarmGet<{ items: RuleRevision[] }>('/rules/' + encodeURIComponent(id) + '/revisions?limit=50', controller.signal)
      .then(data => { if (!controller.signal.aborted) setRows(data.items); })
      .catch(() => { if (!controller.signal.aborted) setError('Revision history could not be loaded.'); });
    return () => controller.abort();
  }, [id, open]);
  return <details className="rounded border border-fx-border p-3" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer font-semibold">Rule revisions</summary>
    {error && <p role="alert">{error}</p>}{!rows && !error && <p role="status">Loading revisions…</p>}
    {rows && !rows.length && <p>No revisions available.</p>}
    <ol className="divide-y divide-fx-border">{rows?.map(row => <li key={row.revision} className="py-2 text-xs">
      <strong>Revision {row.revision}</strong> · {row.occurred_at}
      <p className="break-all text-fx-muted">Actor · {row.actor} · {row.reason || 'No reason recorded'}</p>
      <p>{row.spec.condition} · {row.spec.severity} · {row.spec.enabled ? 'Enabled' : 'Disabled'}</p>
    </li>)}</ol>
  </details>;
}

export function RuleEditor({ rule, onSaved, onCancel }: { rule?: Rule; onSaved: () => void; onCancel: () => void }) {
  const [inspectId, setInspectId] = useState<string | null>(null);
  const [draft, setDraft] = useState<RuleInput>(() => ruleInitial(rule));
  const [source, setSource] = useState<AlarmSource | null>(null);
  const [query, setQuery] = useState('');
  const [pages, setPages] = useState<(string | null)[]>([null]);
  const [sources, setSources] = useState<Page<AlarmSource> | null>(null);
  const [sourceError, setSourceError] = useState('');
  const [outputs, setOutputs] = useState<Output[]>([]);
  const [destinationError, setDestinationError] = useState('');
  const [samples, setSamples] = useState('[]');
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [changeReason, setChangeReason] = useState('');
  const [discard, setDiscard] = useState(false);
  const cursor = pages[pages.length - 1];
  const options = source ? conditionChoices(draft.source_kind, source.data_type) :
    rule && draft.source_id === rule.source_id ? [draft.condition] : conditionChoices(draft.source_kind);
  const numeric = ['HIGH', 'HIGH_HIGH', 'LOW', 'LOW_LOW'].includes(draft.condition);
  function update(patch: Partial<RuleInput>) { setDraft(old => ({ ...old, ...patch })); setPreview(null); setError(''); }

  useEffect(() => {
    const controller = new AbortController();
    setSources(null); setSourceError('');
    const timer = window.setTimeout(() => {
      alarmGet<Page<AlarmSource>>(alarmUrl('/sources', { kind: draft.source_kind, q: query.trim(), limit: '50', cursor }), controller.signal)
        .then(data => { if (!controller.signal.aborted) setSources(data); })
        .catch(err => {
          if (controller.signal.aborted) return;
          if (err instanceof ApiError && err.status === 409 && cursor) setPages([null]);
          else setSourceError('Could not load authorized sources.');
        });
    }, 250);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [draft.source_kind, query, cursor]);

  useEffect(() => {
    const controller = new AbortController();
    listOutputs(controller.signal).then(result => {
      if (!controller.signal.aborted) setOutputs(result.items.filter(output =>
        output.trigger === 'alarm' && 'rule_ids' in output.scope && !!rule?.id && output.scope.rule_ids.includes(rule.id) &&
        (output.state === 'ACTIVE' || output.state === 'PAUSED')));
    }).catch(() => { if (!controller.signal.aborted) setDestinationError('Destinations could not be loaded. Existing selections are retained.'); });
    return () => controller.abort();
  }, [rule?.id]);

  function changeCondition(condition: Condition) {
    update({ condition, threshold: condition === 'BOOLEAN' ? true : condition === 'STATE' ? '' : null, clear_threshold: null });
  }
  async function previewRule() {
    setError(''); setPreview(null);
    try {
      const rule = rulePayload(draft);
      const parsed: unknown = JSON.parse(samples);
      if (!Array.isArray(parsed)) throw new Error('Samples must be a JSON array.');
      setBusy(true);
      setPreview(await alarmWrite<Preview>('/preview', { rule, samples: parsed }));
    } catch (err) { setError(err instanceof Error ? err.message : 'Preview failed.'); }
    finally { setBusy(false); }
  }
  async function save() {
    setBusy(true); setError('');
    try {
      const body = rulePayload(draft);
      if (rule) await alarmWrite<Rule>('/rules/' + encodeURIComponent(rule.id), { ...body, expected_revision: rule.revision, change_reason: changeReason.trim() }, 'PUT');
      else await alarmWrite<Rule>('/rules', body);
      setConfirm(false); onSaved();
    } catch (err) {
      setError(err instanceof ApiError && err.status === 409 ? 'The rule changed. Close and reload before editing.' :
        err instanceof Error ? err.message : 'Could not confirm the rule change.');
    } finally { setBusy(false); }
  }
  return <Card title={rule ? 'Edit alarm rule' : 'New alarm rule'} subtitle="Preview uses test samples and does not send real events.">
    <div className="space-y-3 text-[13px] text-fx-body">
      {rule && <RuleRevisions id={rule.id} />}
      <label className="block font-semibold">Rule name
        <input className="fx-input mt-1" maxLength={128} value={draft.name} onChange={e => update({ name: e.target.value })} />
      </label>
      <fieldset className="space-y-2 rounded-card border border-fx-border p-3">
        <legend className="px-1 font-semibold">Source</legend>
        <label className="block">Source type
          <select className="fx-input mt-1" value={draft.source_kind} onChange={e => {
            const kind = e.target.value as AlarmKind;
            setSource(null); setQuery(''); setPages([null]);
            update({ source_kind: kind, source_id: '', condition: conditionChoices(kind)[0], threshold: null, clear_threshold: null });
          }}>{kinds.map(kind => <option key={kind.value} value={kind.value}>{kind.label}</option>)}</select>
        </label>
        <SearchField label="Search alarm sources" placeholder="Name or path" value={query} onChange={value => { setQuery(value); setPages([null]); }} />
        {sourceError && <p role="alert">{sourceError}</p>}
        {!sources && !sourceError && <p role="status">Loading sources…</p>}
        {sources && !sources.items.length && <p>No authorized sources found.</p>}
        <div className="max-h-48 overflow-auto divide-y divide-fx-border">
          {sources?.items.map(item => <button type="button" key={item.id} aria-pressed={draft.source_id === item.id}
            className="block w-full p-2 text-left hover:bg-fx-bg-soft" onClick={() => {
              setSource(item); update({ source_id: item.id, condition: conditionChoices(draft.source_kind, item.data_type)[0], threshold: null, clear_threshold: null });
            }}><strong>{item.label}</strong><span className="block text-xs text-fx-muted">{item.path} · {item.data_type} {item.unit || ''} · {item.origin_id}</span></button>)}
        </div>
        <div className="flex items-center gap-2">
          <Button size="sm" variant="outline" disabled={pages.length < 2} onClick={() => setPages(old => old.slice(0, -1))}>Previous</Button>
          <span>Page {pages.length}</span>
          <Button size="sm" variant="outline" disabled={!sources?.next_cursor} onClick={() => {
            if (sources?.next_cursor) setPages(old => [...old, sources.next_cursor]);
          }}>Next</Button>
        </div>
        {draft.source_id && <p className="break-all">Selected · {source?.label || draft.source_id}</p>}
        {draft.source_id && (draft.source_kind === 'signal' || draft.source_kind === 'model_field') &&
          <Button size="sm" variant="outline" onClick={() => setInspectId(draft.source_id)}>Inspect data</Button>}
        {inspectId && <SourceInspector pointId={inspectId} onClose={() => setInspectId(null)} /> }
      </fieldset>
      <label className="block font-semibold">Condition
        <select className="fx-input mt-1" value={draft.condition} onChange={e => changeCondition(e.target.value as Condition)}>
          {options.map(option => <option key={option}>{option}</option>)}
        </select>
      </label>
      {numeric && <div className="grid gap-3 sm:grid-cols-2">
        <label>Activation threshold {source?.unit ? '(' + source.unit + ')' : ''}
          <input type="number" step="any" className="fx-input mt-1" value={typeof draft.threshold === 'number' ? draft.threshold : ''}
            onChange={e => update({ threshold: e.target.value === '' ? null : Number(e.target.value) })} />
        </label>
        <label>Clear threshold
          <input type="number" step="any" className="fx-input mt-1" value={draft.clear_threshold ?? ''}
            onChange={e => update({ clear_threshold: e.target.value === '' ? null : Number(e.target.value) })} />
        </label>
      </div>}
      {draft.condition === 'BOOLEAN' && <label className="block">Boolean value
        <select className="fx-input mt-1" value={String(draft.threshold)} onChange={e => update({ threshold: e.target.value === 'true' })}>
          <option value="true">True</option><option value="false">False</option>
        </select>
      </label>}
      {draft.condition === 'STATE' && <label className="block">Exact state
        <input className="fx-input mt-1" value={typeof draft.threshold === 'string' ? draft.threshold : ''}
          onChange={e => update({ threshold: e.target.value })} />
      </label>}
      <div className="grid gap-3 sm:grid-cols-2">
        {(['activation_delay_ms', 'clear_delay_ms'] as const).map(field => <label key={field}>
          {field === 'activation_delay_ms' ? 'Activation delay (ms)' : 'Clear delay (ms)'}
          <input type="number" min={0} step={1} className="fx-input mt-1" value={draft[field]}
            onChange={e => update({ [field]: Number(e.target.value) })} />
        </label>)}
        <label>Severity<select className="fx-input mt-1" value={draft.severity} onChange={e => update({ severity: e.target.value as Severity })}>
          {severities.map(value => <option key={value}>{value}</option>)}
        </select></label>
        <label>Group<input className="fx-input mt-1" value={draft.group} onChange={e => update({ group: e.target.value })} /></label>
        <label>Group display<select className="fx-input mt-1" value={draft.group_mode}
          onChange={e => update({ group_mode: e.target.value as RuleInput['group_mode'] })}>
          <option value="ALL">All severities</option><option value="HIGHEST">Highest severity</option>
        </select></label>
        <label className="flex items-center gap-2"><input type="checkbox" checked={draft.enabled}
          onChange={e => update({ enabled: e.target.checked })} /> Enabled</label>
      </div>
      <p>Quality policy · Hold unknown when evidence is missing.</p>
      <fieldset className="space-y-2">
        <legend className="font-semibold">Event destinations</legend>
        {destinationError && <p role="alert">{destinationError}</p>}
        {!destinationError && !outputs.length && <p className="text-xs text-fx-muted">Save the rule first, then create an alarm output scoped to it and return to attach an active or paused destination.</p>}
        {outputs.map(output => <label key={output.id} className="flex items-center gap-2">
          <input type="checkbox" checked={draft.destination_ids.includes(output.id)} onChange={e => update({
            destination_ids: e.target.checked ? [...draft.destination_ids, output.id] : draft.destination_ids.filter(id => id !== output.id),
          })} />{output.name}
        </label>)}
      </fieldset>
      <fieldset className="space-y-2 rounded-card border border-fx-border p-3">
        <legend className="px-1 font-semibold">Preview</legend>
        <p>Enter test samples as JSON with at, value, quality and freshness.</p>
        <textarea className="fx-input min-h-24 py-2 font-mono" value={samples} onChange={e => { setSamples(e.target.value); setPreview(null); }} />
        <Button size="sm" variant="outline" disabled={busy} onClick={() => void previewRule()}>Run preview</Button>
        {preview && <pre className="overflow-auto text-xs">{JSON.stringify(preview, null, 2)}</pre>}
      </fieldset>
      {error && !confirm && <p role="alert" className="text-red-700">{error}</p>}
      <div className="flex flex-wrap gap-2">
        <Button disabled={busy} onClick={() => {
          try { rulePayload(draft); setError(''); setConfirm(true); }
          catch (err) { setError(err instanceof Error ? err.message : 'Invalid rule.'); }
        }}>Review save</Button>
        <Button variant="outline" disabled={busy} onClick={() => setDiscard(true)}>Cancel</Button>
      </div>
    </div>
    {confirm && <ConfirmDialog isOpen title="Save alarm rule?" message="Changing an active rule may close its incidents administratively."
      confirmLabel="Save rule" error={error || null} onConfirm={save} onCancel={() => { setConfirm(false); setError(''); }}>
      <p>{draft.name} · {draft.condition} · {draft.severity}</p>
      {rule && <label className="block mt-2">Change reason<input className="fx-input mt-1" maxLength={500} value={changeReason} onChange={e => setChangeReason(e.target.value)} /></label>}
    </ConfirmDialog>}
    {discard && <ConfirmDialog isOpen title="Discard rule edits?" message="Unsaved changes will be lost."
      confirmLabel="Discard" onConfirm={onCancel} onCancel={() => setDiscard(false)} />}
  </Card>;
}
