import { TextArea as TextAreaControl } from '../../components/common/FormControls';
import { Checkbox as CheckboxControl, TextInput as InputControl, Select as SelectControl } from '../../components/common/FormControls';
import { InlineNotice } from '../../components/common/InlineNotice';
import React, { useState } from 'react';
import { SourceInspector } from '../dataSources/SourceInspector';
import { Button } from '../../components/common/Button';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { Card } from '../../components/common/Card';
import { MultiSelect } from '../../components/common/SelectionControls';
import { SearchField } from '../../components/common/SearchPicker';
import { useApp } from '../../store/AppContext';
import { useInstallation } from '../installation';
import { useReportPage, PageControls, RangeInputs } from './reportUi';
import { ReportPreviewPanel } from './ReportPreviewPanel';
import { ShiftPicker, ShiftRangeInputs } from './ReportShiftRange';
import { previewTemplate, reportError, reportUrl, saveTemplate } from './reportApi';
import { severityLabels } from '../alarms/alarmLabels';
import { blockLabels, interpolationLabels, methodLabels, modeLabels, qualityPolicyLabels, resetPolicyLabels, sourceLabels } from './reportLabels';
import { bindSource, blockKinds, displayUtc, makeBlock, mappingAdvice, methodOptions, missingEvidence, moveItem, templateLabels, templateSkeleton, validateTemplate } from './reportModel';
import type { ReportBlock, ReportInfo, ReportPreview, ReportSource, ReportTemplate, Scope, SourceBinding, SourceKind, TemplateDraft, TemplateKind, TimeRange } from './reportTypes';

type ScopeKey = keyof Scope;
const scopeLabels: Record<ScopeKey, string> = { origin_ids: 'Origins', factory_ids: 'Factories / sites', area_ids: 'Areas', line_ids: 'Lines', equipment_ids: 'Equipment', model_ids: 'Data models' };
const scopeTypes: Record<Exclude<ScopeKey, 'origin_ids' | 'model_ids'>, string[]> = {
  factory_ids: ['site', 'plant', 'factory'], area_ids: ['area', 'zone'], line_ids: ['line'], equipment_ids: ['machine', 'equipment', 'physical_asset', 'asset', 'device'],
};
export function ScopeEditor({ scope, onChange }: { scope: Scope; onChange: (scope: Scope) => void }) {
  const { resources, dataModels } = useApp();
  const { profile } = useInstallation();
  const origins = new Map<string, string>();
  if (profile?.installation_id) origins.set(profile.installation_id, 'Local installation');
  resources.forEach(r => {
    const id = r.originInstallationId || r.origin_installation_id || r.originId || r.origin_id;
    if (id && !origins.has(id)) origins.set(id, r.originLabel || r.origin_label || r.edgeLabel || r.edge_label || id);
  });
  const [field, setField] = useState<ScopeKey>('origin_ids');
  const options = field === 'origin_ids' ? Array.from(origins, ([id, name]) => ({ id, name })) :
    field === 'model_ids' ? dataModels.map(m => ({ id: m.id, name: m.name })) :
    resources.filter(r => scopeTypes[field].includes((r.typeKey || r.type_key || r.type).toLowerCase()))
      .map(r => ({ id: r.id, name: [r.name, r.pathCode || r.path_code || r.code].filter(Boolean).join(' · ') }));
  return <fieldset className="space-y-2 rounded-card border border-fx-border p-3">
    <legend className="px-1 font-semibold">Scope</legend>
    <p className="text-xs text-fx-muted">Select catalog entries to restrict the report. An empty category adds no restriction.</p>
    <div className="flex flex-wrap gap-2">{(Object.keys(scopeLabels) as ScopeKey[]).map(key =>
      <Button key={key} size="sm" variant={field === key ? 'primary' : 'outline'} onClick={() => setField(key)}>
        {scopeLabels[key]} ({scope[key].length})
      </Button>)}</div>
    <MultiSelect key={field} label={scopeLabels[field]} options={options.map(o => ({ id: o.id, label: o.name }))}
      value={scope[field]} onChange={value => onChange({ ...scope, [field]: value })} />
  </fieldset>;
}
function SourcePicker({ blockTitle, blockKind, scope, templateKind, onSelect, onClose }: {
  blockTitle: string; blockKind: ReportBlock['kind']; scope: Scope; templateKind: TemplateKind;
  onSelect: (source: ReportSource) => void; onClose: () => void;
}) {
  const initialKind: SourceKind = blockKind === 'alarm_table' || templateKind === 'alarm_event' ? 'alarm_journal' :
    templateKind === 'integration' ? 'operational_metric' : 'signal';
  const [kind, setKind] = useState<SourceKind>(initialKind);
  const [query, setQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const { page, loading, error } = useReportPage<ReportSource>(reportUrl('/sources', { kind, q: query.trim(), origin_id: scope.origin_ids.length === 1 && kind !== 'alarm_journal' ? scope.origin_ids[0] : null, limit: '50', cursor: cursors[cursors.length - 1] }));
  return <fieldset className="space-y-2 rounded-card border border-fx-border p-3">
    <legend className="px-1 font-semibold">Select a source</legend>
    <label className="fx-field-label">Source type<SelectControl className="mt-1" value={kind} onChange={e => { setKind(e.target.value as SourceKind); setCursors([null]); }}>
      {(['signal', 'model_field', 'alarm_journal', 'operational_metric'] as SourceKind[]).map(k => <option key={k} value={k} disabled={blockKind === 'alarm_table' && k !== 'alarm_journal'}>{sourceLabels[k]}</option>)}
    </SelectControl></label>
    <SearchField label="Search report sources" placeholder="Name or path" value={query} onChange={q => { setQuery(q); setCursors([null]); }} />
    {loading && <p role="status">Loading sources…</p>}{error && <InlineNotice>{error}</InlineNotice>}
    {page && !page.items.length && <p className="text-xs">No authorized sources match.</p>}
    <div className="max-h-48 overflow-auto divide-y divide-fx-border">{page?.items.map(source =>
      <button key={source.id} type="button" disabled={source.latest_only || ((source.kind === 'signal' || source.kind === 'model_field') && !source.history_modes.length)}
        className="block w-full p-2 text-left text-xs [overflow-wrap:anywhere] hover:bg-fx-bg-soft disabled:opacity-60" onClick={() => onSelect(source)}>
        <strong>{source.label}</strong><span className="block text-fx-muted">{source.path} · {sourceLabels[source.kind]} · {source.origin_id}</span>
        {(source.kind === 'signal' || source.kind === 'model_field') && <span className="block text-fx-muted">
          {source.data_type} · {source.unit || 'No unit'} · {source.latest_only ? 'Latest only · unavailable for historical reports. Choose a source with history.' : source.history_modes.map(mode => modeLabels[mode]).join(', ') || 'No history mode'}
          {(source.available_from || source.available_to) && ' · ' + displayUtc(source.available_from) + ' – ' + displayUtc(source.available_to)}
        </span>}
        {mappingAdvice(source, blockTitle) && <span className="block text-blue-700">Suggested · {mappingAdvice(source, blockTitle)?.note}</span>}
        {(source.kind === 'signal' || source.kind === 'model_field') && source.expected_interval_ms !== null && <span className="block text-fx-muted">Expected interval · {source.expected_interval_ms} ms</span>}
      </button>)}</div>
    <PageControls cursors={cursors} next={page?.next_cursor} setCursors={setCursors} />
    <Button size="sm" variant="outline" onClick={onClose}>Close source picker</Button>
  </fieldset>;
}
function BindingEditor({ binding, source, evidence, onChange }: {
  binding: SourceBinding; source?: ReportSource; evidence: ReportInfo['history_evidence']; onChange: (binding: SourceBinding) => void;
}) {
  const modes = source ? (source.latest_only ? [] : source.history_modes) : (binding.mode ? [binding.mode] : []);
  const methods: SourceBinding['method'][] = binding.kind === 'alarm_journal' ? ['alarm_summary'] :
    binding.kind === 'operational_metric' ? ['metric_summary'] : methodOptions.filter(m => !['alarm_summary', 'metric_summary'].includes(m));
  const patch = (p: Partial<SourceBinding>) => onChange({ ...binding, ...p });
  return <div className="grid gap-2 sm:grid-cols-2 text-xs">
    <label className="fx-field-label">Method<SelectControl className="mt-1" value={binding.method} onChange={e => patch({ method: e.target.value as SourceBinding['method'], reset_policy: 'none', rollover_value: null })}>
      {Array.from(new Set([...methods, binding.method])).map(m => {
        const unavailable = missingEvidence({ method: m }, evidence);
        return <option key={m} value={m} disabled={!!unavailable}>{methodLabels[m]}{unavailable && ' (no batch IDs)'}</option>;
      })}</SelectControl></label>
    {(binding.kind === 'signal' || binding.kind === 'model_field') && <>
      <label className="fx-field-label">History mode<SelectControl className="mt-1" value={binding.mode || ''} onChange={e => patch({ mode: (e.target.value || null) as SourceBinding['mode'] })}>
        {!modes.length && <option value="">None</option>}{modes.map(m => <option key={m} value={m}>{modeLabels[m]}</option>)}</SelectControl></label>
      <label className="fx-field-label">Quality policy<SelectControl className="mt-1" value={binding.quality_policy} onChange={e => patch({ quality_policy: e.target.value as SourceBinding['quality_policy'] })}>
        <option value="valid_only">{qualityPolicyLabels.valid_only}</option><option value="include_uncertain">{qualityPolicyLabels.include_uncertain}</option></SelectControl></label>
      <label className="fx-field-label">Interpolation<SelectControl className="mt-1" value={binding.interpolation} onChange={e => patch({ interpolation: e.target.value as SourceBinding['interpolation'] })}>
        {(Object.keys(interpolationLabels) as SourceBinding['interpolation'][]).map(m => <option key={m} value={m}>{interpolationLabels[m]}</option>)}</SelectControl></label>
      <label className="fx-field-label">Maximum gap (ms)<InputControl type="number" min={1} className="mt-1" value={binding.max_gap_ms ?? ''} onChange={e => patch({ max_gap_ms: e.target.value ? Number(e.target.value) : null })} /></label>
      {(binding.method === 'counter_delta' || binding.reset_policy !== 'none') && <label className="fx-field-label">Reset policy<SelectControl className="mt-1" value={binding.reset_policy} onChange={e => patch({ reset_policy: e.target.value as SourceBinding['reset_policy'], rollover_value: null })}>
        {(Object.keys(resetPolicyLabels) as SourceBinding['reset_policy'][]).map(m => {
          const unavailable = missingEvidence({ reset_policy: m }, evidence);
          return <option key={m} value={m} disabled={!!unavailable}>{resetPolicyLabels[m]}{unavailable && ' (no reset markers)'}</option>;
        })}</SelectControl></label>}
      {binding.method === 'counter_delta' && binding.reset_policy === 'none' &&
        <p className="text-fx-muted">An unexplained decrease leaves a gap in the total. Use rollover only with a known counter limit.</p>}
      {binding.reset_policy === 'declared_rollover' && <label className="fx-field-label">Rollover value<InputControl type="number" step="any" min={0} className="mt-1"
        value={binding.rollover_value ?? ''} onChange={e => patch({ rollover_value: e.target.value ? Number(e.target.value) : null })} /></label>}
      {missingEvidence(binding, evidence) && <InlineNotice>{missingEvidence(binding, evidence)}</InlineNotice>}
      <p className="text-fx-muted">Unit · {binding.unit || 'None'} · revision {binding.schema_revision ?? '—'}</p>
    </>}
  </div>;
}
function BlockEditor({ block, scope, templateKind, evidence, onChange }: {
  block: ReportBlock; scope: Scope; templateKind: TemplateKind; evidence: ReportInfo['history_evidence']; onChange: (block: ReportBlock) => void;
}) {
  const [inspectId, setInspectId] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
  const [sources, setSources] = useState<Record<string, ReportSource>>({});
  return <div className="space-y-2">
    <label className="fx-field-label block">Block title<InputControl className="mt-1" value={block.title} onChange={e => onChange({ ...block, title: e.target.value })} /></label>
    {block.kind === 'header' && <label className="fx-field-label block">Company<InputControl className="mt-1" value={block.company} onChange={e => onChange({ ...block, company: e.target.value })} /></label>}
    {block.kind === 'text' && <label className="fx-field-label block">Text<TextAreaControl className="mt-1 min-h-24" value={block.text} onChange={e => onChange({ ...block, text: e.target.value })} /></label>}
    {block.kind === 'footer' && <div className="flex gap-3 text-xs">
      <label><CheckboxControl checked={block.show_revision} onChange={e => onChange({ ...block, show_revision: e.target.checked })} /> Revision</label>
      <label><CheckboxControl checked={block.show_page} onChange={e => onChange({ ...block, show_page: e.target.checked })} /> Page number</label>
    </div>}
    {block.kind === 'kpi' && <label className="fx-field-label block">Calculation<SelectControl className="mt-1" value={block.calculation}
      onChange={e => onChange({ ...block, calculation: e.target.value as 'value' | 'ratio' })}><option value="value">Value</option><option value="ratio">Ratio of totals</option></SelectControl></label>}
    {block.kind === 'kpi' && block.calculation === 'ratio' && <p className="text-xs text-fx-muted">
      Add numerator and denominator pairs in order. The report divides the totals over their shared coverage. Use integral or counter change with matching units for each side.
    </p>}
    {'decimals' in block && <label className="fx-field-label block">Decimals<InputControl type="number" min={0} max={8} className="mt-1"
      value={block.decimals} onChange={e => onChange({ ...block, decimals: Math.max(0, Math.min(8, Number(e.target.value))) })} /></label>}
    {block.kind === 'table' && <label className="fx-field-label block">Sort<SelectControl className="mt-1" value={block.sort}
      onChange={e => onChange({ ...block, sort: e.target.value as typeof block.sort })}><option value="time_desc">Newest first</option><option value="time_asc">Oldest first</option></SelectControl></label>}
    {block.kind === 'alarm_table' && <fieldset className="flex flex-wrap gap-2 text-xs"><legend>Severity (empty means all)</legend>
      {(Object.keys(severityLabels) as (keyof typeof severityLabels)[]).map(s => <label key={s}><CheckboxControl checked={block.severity.includes(s)}
        onChange={e => onChange({ ...block, severity: e.target.checked ? [...block.severity, s] : block.severity.filter(x => x !== s) })} /> {severityLabels[s]}</label>)}</fieldset>}
    {'bindings' in block && <>
      {block.bindings.map((binding, i) => <div key={binding.source_id + ':' + i} className="space-y-2 rounded-card border border-fx-border p-2">
        <div className="flex flex-wrap items-center gap-2 text-xs"><strong className="[overflow-wrap:anywhere]">{block.kind === 'kpi' && block.calculation === 'ratio' ? ((i % 2 ? 'Denominator' : 'Numerator') + ' ' + (1 + Math.floor(i / 2))) : i + 1}. {sources[binding.source_id]?.label || binding.source_id}</strong>
          {(binding.kind === 'signal' || binding.kind === 'model_field') && <Button size="sm" variant="outline" onClick={() => setInspectId(binding.source_id)}>Inspect data</Button>}
          <Button size="sm" variant="outline" disabled={!i} onClick={() => onChange({ ...block, bindings: moveItem(block.bindings, i, i - 1) })}>Up</Button>
          <Button size="sm" variant="outline" disabled={i === block.bindings.length - 1} onClick={() => onChange({ ...block, bindings: moveItem(block.bindings, i, i + 1) })}>Down</Button>
          <Button size="sm" variant="ghost" onClick={() => onChange({ ...block, bindings: block.bindings.filter((_, n) => n !== i) })}>Remove</Button></div>
        <BindingEditor binding={binding} evidence={evidence} source={sources[binding.source_id]} onChange={next => onChange({ ...block, bindings: block.bindings.map((b, n) => n === i ? next : b) })} />
      </div>)}
      {picking ? <SourcePicker blockTitle={block.title} blockKind={block.kind} scope={scope} templateKind={templateKind} onClose={() => setPicking(false)} onSelect={source => {
        setSources(old => ({ ...old, [source.id]: source }));
        const binding = bindSource(source);
        const advice = mappingAdvice(source, block.title);
        if (advice) {
          binding.method = advice.method;
          if (advice.method === 'integral' || advice.method === 'time_mean' || advice.method === 'state_duration') binding.interpolation = 'step';
        }
        if (block.kind === 'kpi' && block.calculation === 'ratio') {
          const unit = (source.unit || '').toLowerCase().replace(/\s/g, '');
          if (['kw', 'mw', 't/h', 'kg/h', 'm3/h', 'm³/h'].includes(unit)) {
            binding.method = 'integral'; binding.interpolation = 'step';
          }
        }
        onChange({ ...block, bindings: [...block.bindings, binding] }); setPicking(false);
      }} /> : <Button size="sm" variant="outline" onClick={() => setPicking(true)}>Add source</Button>}
    </>}
    {inspectId && <SourceInspector pointId={inspectId} onClose={() => setInspectId(null)} />}
  </div>;
}
export function ReportBuilder({ existing, info, onSaved, onCancel }: {
  existing?: ReportTemplate; info: ReportInfo; onSaved: (template: ReportTemplate) => void; onCancel: () => void;
}) {
  const [draft, setDraft] = useState<TemplateDraft>(() => existing ? {
    name: existing.name, description: existing.description, template_kind: existing.template_kind, scope: existing.scope,
    timezone: existing.timezone, shift_id: existing.shift_id, destination_ids: existing.destination_ids, blocks: existing.blocks,
  } : templateSkeleton('blank'));
  const initial = React.useRef(JSON.stringify(draft));
  const [discard, setDiscard] = useState(false);
  const [pendingKind, setPendingKind] = useState<TemplateKind | null>(null);
  const [range, setRange] = useState<TimeRange | null>(null);
  const [preview, setPreview] = useState<ReportPreview | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [addKind, setAddKind] = useState<ReportBlock['kind']>('text');
  const [destinations, setDestinations] = useState<{ id: string; name: string; state: 'ACTIVE' | 'PAUSED' }[]>([]);
  const [loadingDestinations, setLoadingDestinations] = useState(!!existing);
  const [destinationError, setDestinationError] = useState('');
  const [rangeMode, setRangeMode] = useState<'utc' | 'shift'>('utc');
  const previewVersion = React.useRef(0);
  React.useEffect(() => {
    if (!existing) return;
    const controller = new AbortController();
    setLoadingDestinations(true);
    setDestinationError('');
    setDestinations([]);
    import('../integrations/outputsApi').then(({ listOutputs }) => listOutputs(controller.signal)).then(data => {
      if (controller.signal.aborted) return;
      setDestinations(data.items.flatMap(o => {
        if (o.trigger !== 'report' || !('report_ids' in o.scope) || !o.scope.report_ids.includes(existing.id)
          || (o.state !== 'ACTIVE' && o.state !== 'PAUSED')) return [];
        return [{ id: o.id, name: o.name, state: o.state }];
      }));
    }).catch(() => {
      if (!controller.signal.aborted) setDestinationError('Output destinations could not be loaded. Existing selections are retained.');
    }).finally(() => {
      if (!controller.signal.aborted) setLoadingDestinations(false);
    });
    return () => controller.abort();
  }, [existing?.id]);
  const dirty = JSON.stringify(draft) !== initial.current;
  React.useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);
  function applyKind(kind: TemplateKind) {
    const skeleton = templateSkeleton(kind, draft.timezone);
    update({ template_kind: kind, blocks: skeleton.blocks });
  }
  function update(patch: Partial<TemplateDraft>) {
    previewVersion.current++;
    if ('shift_id' in patch) { setRangeMode('utc'); setRange(null); }
    if (patch.timezone && rangeMode === 'utc') setRange(old => old ? { ...old, timezone: patch.timezone! } : old);
    setDraft(old => ({ ...old, ...patch })); setPreview(null); setError('');
  }
  function changeRange(next: TimeRange | null) {
    previewVersion.current++; setRange(next); setPreview(null);
  }
  function updateBlock(index: number, block: ReportBlock) { update({ blocks: draft.blocks.map((b, i) => i === index ? block : b) }); }
  async function save() {
    const invalid = validateTemplate(draft, info.limits.max_blocks, info.limits.max_sources, info.history_evidence);
    if (invalid) { setError(invalid); return; }
    setBusy(true); setError('');
    try { onSaved(await saveTemplate(draft, existing)); } catch (err) { setError(reportError(err)); } finally { setBusy(false); }
  }
  async function runPreview() {
    const invalid = validateTemplate(draft, info.limits.max_blocks, info.limits.max_sources, info.history_evidence);
    if (invalid || !range) { setError(invalid || 'Choose a valid UTC range.'); return; }
    const version = ++previewVersion.current;
    setBusy(true); setError(''); setPreview(null);
    try {
      const result = await previewTemplate(draft, range);
      if (version === previewVersion.current) setPreview(result);
    } catch (err) { if (version === previewVersion.current) setError(reportError(err)); } finally { setBusy(false); }
  }
  return <Card title={existing ? 'Edit report template' : 'Report builder'} subtitle="Configure blocks and map each data block to authorized catalog sources.">
    <div className="space-y-4 text-[13px]">
      {!existing && <label className="fx-field-label block">Start from a template
        <SelectControl className="mt-1" value={draft.template_kind} onChange={e => {
          const kind = e.target.value as TemplateKind;
          if (draft.blocks.some(b => 'bindings' in b && b.bindings.length)) setPendingKind(kind);
          else applyKind(kind);
        }}>{info.templates.map(k => <option key={k} value={k}>{templateLabels[k]}</option>)}</SelectControl>
        <span className="text-xs font-normal text-fx-muted">Changing the starting template replaces the current blocks. Suggested sections require your source mappings.</span>
      </label>}
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="fx-field-label">Report name<InputControl className="mt-1" maxLength={128} value={draft.name} onChange={e => update({ name: e.target.value })} /></label>
        <label className="fx-field-label">Timezone (IANA)<InputControl className="mt-1" value={draft.timezone} onChange={e => update({ timezone: e.target.value })} /></label>
        <label className="fx-field-label sm:col-span-2">Description<InputControl className="mt-1" value={draft.description} onChange={e => update({ description: e.target.value })} /></label>
      </div>
      <ShiftPicker value={draft.shift_id} onChange={shift_id => update({ shift_id })} />
      <p className="text-xs text-fx-muted">Changing scope can invalidate fixed source mappings. Preview and save check the current scope.</p>
      <ScopeEditor scope={draft.scope} onChange={scope => update({ scope })} />
      <fieldset className="space-y-2"><legend className="font-semibold">Report blocks</legend>
        {draft.blocks.map((block, i) => <details key={block.id} className="rounded-card border border-fx-border p-3" open={undefined}>
          <summary className="cursor-pointer font-semibold [overflow-wrap:anywhere]">{i + 1}. {block.title && block.title + ' · '}{blockLabels[block.kind]}</summary>
          <div className="mt-2 space-y-2">
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="outline" disabled={!i} onClick={() => update({ blocks: moveItem(draft.blocks, i, i - 1) })}>Up</Button>
              <Button size="sm" variant="outline" disabled={i === draft.blocks.length - 1} onClick={() => update({ blocks: moveItem(draft.blocks, i, i + 1) })}>Down</Button>
              <Button size="sm" variant="outline" disabled={draft.blocks.length >= info.limits.max_blocks} onClick={() => {
                const copy = { ...block, id: crypto.randomUUID() }; const blocks = [...draft.blocks]; blocks.splice(i + 1, 0, copy); update({ blocks });
              }}>Duplicate</Button>
              <Button size="sm" variant="ghost" onClick={() => update({ blocks: draft.blocks.filter((_, n) => n !== i) })}>Remove</Button>
            </div>
            <BlockEditor block={block} evidence={info.history_evidence} scope={draft.scope} templateKind={draft.template_kind} onChange={b => updateBlock(i, b)} />
          </div>
        </details>)}
        <div className="flex flex-wrap items-end gap-2">
          <label className="fx-field-label">Block type<SelectControl className="mt-1" value={addKind} onChange={e => setAddKind(e.target.value as ReportBlock['kind'])}>
            {blockKinds.map(k => <option key={k} value={k}>{blockLabels[k]}</option>)}</SelectControl></label>
          <Button size="sm" variant="outline" disabled={draft.blocks.length >= info.limits.max_blocks} onClick={() => update({ blocks: [...draft.blocks, makeBlock(addKind)] })}>Add block</Button>
        </div>
      </fieldset>
      <fieldset className="space-y-2"><legend className="font-semibold">Report destinations</legend>
        {loadingDestinations && <p role="status" className="text-xs text-fx-muted">Loading report outputs…</p>}
        {destinationError && <InlineNotice>{destinationError}</InlineNotice>}
        {!existing && <p className="text-xs text-fx-muted">Save the template first, then configure a report output and attach it here.</p>}
        {existing && !loadingDestinations && !destinationError && !destinations.length &&
          <p className="text-xs text-fx-muted">No active or paused outputs include this template. In Integrations → Outputs, choose the report trigger and select this template.</p>}
        {destinations.map(o => <label key={o.id} className="flex min-w-0 items-start gap-2">
          <CheckboxControl className="mt-1" checked={draft.destination_ids.includes(o.id)}
            onChange={e => update({ destination_ids: e.target.checked ? [...draft.destination_ids, o.id] : draft.destination_ids.filter(id => id !== o.id) })} />
          <span className="[overflow-wrap:anywhere]">{o.name} {o.state === 'PAUSED' && <span className="text-xs text-fx-muted">· Paused</span>}</span>
        </label>)}
        {!loadingDestinations && draft.destination_ids.filter(id => !destinations.some(o => o.id === id)).map(id =>
          <div key={id} className="flex flex-wrap items-center gap-2 text-xs">
            <span className="text-fx-muted">{destinationError ? 'Saved output' : 'Unavailable output'}</span>
            <span className="break-all font-mono">{id}</span>
            <Button size="sm" variant="ghost" onClick={() => update({ destination_ids: draft.destination_ids.filter(x => x !== id) })}>Remove</Button>
          </div>)}
      </fieldset>
      <fieldset className="space-y-2 rounded-card border border-fx-border p-3"><legend className="px-1 font-semibold">Sample preview</legend>
        {draft.shift_id && <div className="flex gap-2">
          {(['utc', 'shift'] as const).map(mode => <Button key={mode} size="sm" variant={rangeMode === mode ? 'primary' : 'outline'}
            onClick={() => { setRangeMode(mode); changeRange(null); }}>{mode === 'utc' ? 'UTC range' : 'Production shift'}</Button>)}
        </div>}
        {rangeMode === 'shift' && draft.shift_id ?
          <ShiftRangeInputs shiftId={draft.shift_id} onRange={changeRange} /> :
          <RangeInputs maxDays={info.limits.max_window_days} onRange={next => changeRange(next ? { ...next, timezone: draft.timezone } : null)} />}
        {range && <p className="text-xs text-fx-muted">Selected window · {range.from} – {range.to} · {range.timezone}</p>}
        <Button size="sm" variant="outline" disabled={busy || !range} onClick={() => void runPreview()}>Preview</Button>
        {preview && <ReportPreviewPanel preview={preview} blocks={draft.blocks} />}
      </fieldset>
      {error && <InlineNotice>{error}</InlineNotice>}
      <div className="flex gap-2"><Button disabled={busy} onClick={() => void save()}>Save template</Button>
        <Button variant="outline" disabled={busy} onClick={() => dirty ? setDiscard(true) : onCancel()}>Cancel</Button></div>
      {discard && <ConfirmDialog isOpen title="Discard changes?" message="Unsaved report changes will be lost."
        confirmLabel="Discard" onConfirm={onCancel} onCancel={() => setDiscard(false)} />}
      {pendingKind && <ConfirmDialog isOpen title="Replace report blocks?" message="The current block configuration and source mappings will be removed."
        confirmLabel="Replace blocks" onConfirm={() => { applyKind(pendingKind); setPendingKind(null); }} onCancel={() => setPendingKind(null)} />}
    </div>
  </Card>;
}
