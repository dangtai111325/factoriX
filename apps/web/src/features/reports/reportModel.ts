import type { Coverage, HistoryEvidence, SourceKind, ReportBlock, ReportSource, Scope, SourceBinding, TemplateDraft, TemplateKind, TimeRange } from './reportTypes';

export const emptyScope = (): Scope => ({ origin_ids: [], factory_ids: [], area_ids: [], line_ids: [], equipment_ids: [], model_ids: [] });
export const blockKinds: ReportBlock['kind'][] = ['header', 'text', 'kpi', 'trend', 'bar', 'table', 'alarm_table', 'footer'];
export const methodOptions: SourceBinding['method'][] = ['min', 'max', 'sample_mean', 'time_mean', 'integral', 'counter_delta', 'batch_sum', 'state_duration', 'alarm_summary', 'metric_summary', 'quality_summary'];
export const templateLabels: Record<TemplateKind, string> = {
  blank: 'Blank', production: 'Production', energy: 'Energy', equipment_downtime: 'Equipment & downtime',
  alarm_event: 'Alarm & event', data_quality_connectivity: 'Data quality & connectivity', integration: 'Integration',
};
type Section = { title: string; kind: ReportBlock['kind']; ratio?: boolean };
export const suggestedSections: Record<TemplateKind, Section[]> = {
  blank: [],
  production: [
    { title: 'Production quantity', kind: 'kpi' }, { title: 'Production rate minimum', kind: 'kpi' },
    { title: 'Production rate maximum', kind: 'kpi' }, { title: 'Production rate time mean', kind: 'kpi' },
    { title: 'Operating state duration', kind: 'kpi' }, { title: 'Target comparison', kind: 'bar' },
  ],
  energy: [
    { title: 'Energy consumption', kind: 'kpi' }, { title: 'Power time mean', kind: 'kpi' },
    { title: 'Power peak', kind: 'kpi' }, { title: 'Energy per production ratio', kind: 'kpi', ratio: true },
    { title: 'Energy trend', kind: 'trend' }, { title: 'Energy by equipment', kind: 'bar' },
  ],
  equipment_downtime: [
    { title: 'Operating state duration', kind: 'kpi' }, { title: 'Downtime trend', kind: 'trend' },
    { title: 'Downtime by equipment', kind: 'bar' },
  ],
  alarm_event: [{ title: 'Alarm summary', kind: 'kpi' }, { title: 'Alarm events', kind: 'alarm_table' }],
  data_quality_connectivity: [
    { title: 'Data quality summary', kind: 'kpi' }, { title: 'Connectivity trend', kind: 'trend' },
  ],
  integration: [{ title: 'Integration summary', kind: 'table' }, { title: 'Integration delivery metrics', kind: 'table' }],
};
export function makeBlock(kind: ReportBlock['kind'], title = ''): ReportBlock {
  const base = { id: crypto.randomUUID(), title };
  switch (kind) {
    case 'header': return { ...base, kind, company: '', logo_id: null };
    case 'text': return { ...base, kind, text: '' };
    case 'kpi': return { ...base, kind, bindings: [], calculation: 'value', decimals: 2 };
    case 'trend': case 'bar': return { ...base, kind, bindings: [], decimals: 2 };
    case 'table': return { ...base, kind, bindings: [], decimals: 2, sort: 'time_desc' };
    case 'alarm_table': return { ...base, kind, severity: [], bindings: [] };
    case 'footer': return { ...base, kind, show_revision: true, show_page: true };
  }
}
export function templateSkeleton(kind: TemplateKind, timezone = 'UTC'): TemplateDraft {
  const sections = suggestedSections[kind].map(section => {
    const block = makeBlock(section.kind, section.title);
    return block.kind === 'kpi' && section.ratio ? { ...block, calculation: 'ratio' as const } : block;
  });
  return { name: '', description: '', template_kind: kind, scope: emptyScope(), timezone, shift_id: null, destination_ids: [],
    blocks: [makeBlock('header'), ...sections, makeBlock('footer')] };
}
export function suggestedMethod(source: ReportSource): SourceBinding['method'] {
  if (source.kind === 'alarm_journal') return 'alarm_summary';
  if (source.kind === 'operational_metric') return 'metric_summary';
  if (/^(bool|boolean|str|string|enum|state)/i.test(source.data_type)) return 'state_duration';
  return 'sample_mean';
}
export function bindSource(source: ReportSource): SourceBinding {
  return { source_id: source.id, kind: source.kind, origin_id: source.origin_id, schema_revision: source.schema_revision,
    mode: source.latest_only ? null : source.history_modes[0] || null, unit: source.unit,
    quality_policy: 'valid_only', method: suggestedMethod(source), interpolation: 'none', max_gap_ms: null,
    reset_policy: 'none', rollover_value: null };
}
export function moveItem<T>(items: T[], from: number, to: number): T[] {
  if (from < 0 || to < 0 || from >= items.length || to >= items.length) return items;
  const copy = [...items]; const [item] = copy.splice(from, 1); copy.splice(to, 0, item); return copy;
}
export function missingEvidence(binding: Partial<Pick<SourceBinding, 'method' | 'reset_policy'>>, evidence: HistoryEvidence[] = []): string | null {
  if (binding.method === 'batch_sum' && !evidence.includes('batch_id')) return 'Batch total requires batch IDs in history.';
  if (binding.reset_policy === 'declared_reset' && !evidence.includes('reset_marker')) return 'Declared reset requires confirmed reset markers in history.';
  return null;
}
export function validateTemplate(draft: TemplateDraft, maxBlocks = 50, maxSources = 100, evidence?: HistoryEvidence[]): string | null {
  if (!draft.name.trim()) return 'Enter a report name.';
  if (!draft.blocks.length || draft.blocks.length > maxBlocks) return 'Check the number of blocks.';
  let total = 0;
  for (const block of draft.blocks) {
    if ('bindings' in block) {
      total += block.bindings.length;
      if (!block.bindings.length) return 'Select sources for every data block.';
      if (block.kind === 'kpi' && block.calculation === 'ratio') {
        if (block.bindings.length % 2) return 'Finish each numerator and denominator pair.';
        if (block.bindings.length > 2 && new Set(block.bindings.map(b => b.source_id)).size !== block.bindings.length)
          return 'Select each source only once for a combined ratio.';
        if (block.bindings.some(b => b.method !== 'integral' && b.method !== 'counter_delta'))
          return 'Ratio inputs must use integral or counter change over the same report window.';
      }
      for (const binding of block.bindings) {
        const missing = missingEvidence(binding, evidence);
        if (missing) return [block.title, missing].filter(Boolean).join(' · ');
        if (block.kind === 'alarm_table' && binding.kind !== 'alarm_journal') return 'Alarm tables require an alarm journal source.';
        if (binding.kind !== 'alarm_journal' && draft.scope.origin_ids.length && !draft.scope.origin_ids.includes(binding.origin_id))
          return 'A mapped source is outside the selected origins. Remove it or adjust the scope.';
        if (!binding.mode && (binding.kind === 'signal' || binding.kind === 'model_field')) return 'Select a source with available history for every data block.';
        if ((binding.method === 'time_mean' || binding.method === 'integral') && binding.interpolation === 'none')
          return 'Choose step or linear interpolation for ' + block.title + ' before previewing or saving.';
        if (binding.max_gap_ms !== null && (!Number.isInteger(binding.max_gap_ms) || binding.max_gap_ms <= 0)) return 'Maximum gap must be positive whole milliseconds.';
        if (binding.reset_policy === 'declared_rollover' && (binding.rollover_value === null || !Number.isFinite(binding.rollover_value) || binding.rollover_value <= 0)) return 'Enter a positive rollover value.';
      }
    }
  }
  if (total > maxSources) return 'Too many source bindings.';
  return null;
}
export function utcRange(from: string, to: string, timezone: string, maxDays: number): TimeRange {
  const start = Date.parse(from + (from.length === 16 ? ':00Z' : 'Z'));
  const end = Date.parse(to + (to.length === 16 ? ':00Z' : 'Z'));
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start || end - start > maxDays * 86400000) {
    throw new Error('Enter a valid UTC range within the allowed window.');
  }
  return { from: new Date(start).toISOString(), to: new Date(end).toISOString(), timezone };
}
export function displayUtc(value: string | null): string {
  return value && Number.isFinite(Date.parse(value)) ? new Date(value).toISOString().replace('T', ' ').replace(/\.\d{3}Z$/, ' UTC') : '—';
}
export function initialRange() {
  const now = new Date();
  return { from: new Date(now.getTime() - 86400000).toISOString().slice(0, 16), to: now.toISOString().slice(0, 16) };
}

export function sourceSuggestion(source: ReportSource, blockTitle: string): string | null {
  const title = blockTitle.toLowerCase();
  const unit = (source.unit || '').toLowerCase().replace(/\s/g, '');
  if (/alarm|incident/.test(title) && source.kind === 'alarm_journal') return 'Alarm journal matches this section';
  if (/quality|connectivity|integration|delivery/.test(title) && source.kind === 'operational_metric') return 'Operational metric matches this section';
  if (source.kind !== 'signal' && source.kind !== 'model_field') return null;
  if (/quality|connectivity/.test(title)) return 'Source history can show valid and unknown time';
  if (/energy|consumption|power/.test(title) && ['w', 'wh', 'kw', 'kwh', 'mw', 'mwh'].includes(unit)) return 'Energy or power unit matches this section';
  if (/production|target/.test(title) && ['t', 't/h', 'kg', 'kg/h', 'ton', 'ton/h', 'm3/h', 'm³/h'].includes(unit)) return 'Production unit matches this section';
  if (/duration|downtime|operating/.test(title) && /bool|str|state|enum/i.test(source.data_type)) return 'State type matches this section';
  return null;
}

export function scopeIsNarrower(base: Scope, candidate: Scope): boolean {
  return (Object.keys(base) as (keyof Scope)[]).every(key =>
    !base[key].length || (candidate[key].length > 0 && candidate[key].every(id => base[key].includes(id))));
}


export function mappingAdvice(source: ReportSource, title: string): { method: SourceBinding['method']; note: string } | null {
  const match = sourceSuggestion(source, title);
  if (!match || source.latest_only) return null;
  const section = title.toLowerCase();
  if (source.kind === 'alarm_journal') return { method: 'alarm_summary', note: 'Count journal transitions in the selected window.' };
  if (source.kind === 'operational_metric') return { method: 'metric_summary', note: 'Use recorded operational metrics. Missing periods remain unknown.' };
  const unit = (source.unit || '').toLowerCase().replace(/\s/g, '');
  if (/quality|connectivity/.test(section))
    return { method: 'quality_summary', note: 'Show valid and unknown time. Confirm the maximum evidence gap.' };
  if (/duration|downtime|operating/.test(section) && /bool|str|state|enum/i.test(source.data_type))
    return { method: 'state_duration', note: 'Confirm that the source represents RUN, STOP and TRIP states.' };
  if (/minimum|\bmin\b/.test(section)) return { method: 'min', note: 'Minimum of valid samples.' };
  if (/maximum|peak|\bmax\b/.test(section)) return { method: 'max', note: 'Maximum of valid samples.' };
  if (/time mean|average/.test(section)) return { method: 'time_mean', note: 'Time-weighted mean over valid intervals.' };
  if (['kw','mw','w','t/h','kg/h','m3/h','m³/h'].includes(unit))
    return { method: 'integral', note: 'Integrate the rate over time. Confirm unit, interpolation and maximum gap.' };
  if (['kwh','mwh','wh','t','kg','ton'].includes(unit))
    return { method: 'counter_delta', note: 'Use counter change only for a cumulative counter. Unexplained decreases are flagged.' };
  return { method: suggestedMethod(source), note: 'Confirm the method and units for this source.' };
}

export function displayedRange(rows: Record<string, unknown>[]) {
  const values = rows.filter(row => row.metric === 'observation' && typeof row.value === 'number' && Number.isFinite(row.value))
    .map(row => row.value as number);
  // Never combine different sources or units into one apparent statistic.
  const identities = new Set(rows.filter(row => row.metric === 'observation').map(row =>
    JSON.stringify([row.source_id, row.origin_id, row.unit])));
  return values.length && identities.size === 1 ? { min: Math.min(...values), max: Math.max(...values), count: values.length } : null;
}

export function timeCoverage(value: number | null) {
  if (value == null || !Number.isFinite(value) || value < 0 || value > 1) return 'Unknown';
  const percent = (100 * value).toFixed(1);
  if (value > 0 && percent === '0.0') return '<0.1%';
  if (value < 1 && percent === '100.0') return '>99.9% and below 100%';
  return percent + '%';
}

export function missingWindow(from?: string, to?: string) {
  if (!from || !to || !(Date.parse(from) < Date.parse(to))) return null;
  return new Date(from).toISOString() + ' to ' + new Date(to).toISOString();
}

export function coverageFields(c: Coverage, kinds: SourceKind[]) {
  if (!c.required_sources) return [];
  const fields = [['Valid sources', c.valid_sources + ' / ' + c.required_sources]];
  const samples = kinds.some(kind => kind === 'signal' || kind === 'model_field');
  const minutes = kinds.includes('operational_metric');
  const journal = kinds.includes('alarm_journal');
  // Only like units can be combined. A journal's incidents are independent of sample cadence.
  if (!journal && samples !== minutes) {
    fields.push([samples ? 'Valid samples' : 'Measured minutes',
      c.valid_samples + ' / ' + (c.expected_samples ?? 'Unknown')]);
  }
  if (samples || minutes || !kinds.length) {
    fields.push(['Time coverage', timeCoverage(c.time_fraction)]);
    fields.push(['Longest gap', c.longest_gap_ms == null ? 'Unknown' : c.longest_gap_ms + ' ms']);
  }
  return fields;
}
