import type { ReportBlock, ReportSource, Scope, SourceBinding, TemplateDraft, TemplateKind, TimeRange } from './reportTypes';

export const emptyScope = (): Scope => ({ origin_ids: [], factory_ids: [], area_ids: [], line_ids: [], equipment_ids: [], model_ids: [] });
export const blockKinds: ReportBlock['kind'][] = ['header', 'text', 'kpi', 'trend', 'bar', 'table', 'alarm_table', 'footer'];
export const methodOptions: SourceBinding['method'][] = ['min', 'max', 'sample_mean', 'time_mean', 'integral', 'counter_delta', 'batch_sum', 'state_duration', 'alarm_summary', 'metric_summary', 'quality_summary'];
export const templateLabels: Record<TemplateKind, string> = {
  blank: 'Blank', production: 'Production', energy: 'Energy', equipment_downtime: 'Equipment & downtime',
  alarm_event: 'Alarm & event', data_quality_connectivity: 'Data quality & connectivity', integration: 'Integration',
};
export const suggestedSections: Record<TemplateKind, string[]> = {
  blank: [], production: ['Production quantity', 'Production trend', 'Target comparison'],
  energy: ['Energy consumption', 'Consumption trend', 'Energy by equipment'],
  equipment_downtime: ['Operating duration', 'Downtime trend', 'Downtime by equipment'],
  alarm_event: ['Alarm summary', 'Alarm events'],
  data_quality_connectivity: ['Data quality summary', 'Connectivity trend'],
  integration: ['Integration summary', 'Delivery events'],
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
  const titles = suggestedSections[kind];
  return { name: '', description: '', template_kind: kind, scope: emptyScope(), timezone, shift_id: null, destination_ids: [],
    blocks: [makeBlock('header'), ...titles.map((title, index) => makeBlock(
      kind === 'alarm_event' ? (index === 0 ? 'kpi' : 'alarm_table') :
      index === 0 ? 'kpi' : index === 1 ? 'trend' : 'bar', title)), makeBlock('footer')] };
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
export function validateTemplate(draft: TemplateDraft, maxBlocks = 50, maxSources = 100): string | null {
  if (!draft.name.trim()) return 'Enter a report name.';
  if (!draft.blocks.length || draft.blocks.length > maxBlocks) return 'Check the number of blocks.';
  let total = 0;
  for (const block of draft.blocks) {
    if ('bindings' in block) {
      total += block.bindings.length;
      if (!block.bindings.length) return 'Select sources for every data block.';
      if (block.kind === 'kpi' && block.calculation === 'ratio') {
        if (block.bindings.length !== 2) return 'A ratio requires exactly two ordered sources.';
        if (block.bindings.some(b => b.method !== 'integral' && b.method !== 'counter_delta'))
          return 'Ratio inputs must use integral or counter_delta over the same report window.';
      }
      for (const binding of block.bindings) {
        if (!binding.mode && (binding.kind === 'signal' || binding.kind === 'model_field')) return 'Select a source with available history for every data block.';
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
  if (/energy|consumption/.test(title) && ['kw', 'kwh', 'mw', 'mwh'].includes(unit)) return 'Energy or power unit matches this section';
  if (/production|target/.test(title) && ['t', 't/h', 'kg', 'kg/h', 'ton', 'ton/h'].includes(unit)) return 'Production unit matches this section';
  if (/duration|downtime|operating/.test(title) && /bool|str|state|enum/i.test(source.data_type)) return 'State type matches this section';
  return null;
}

export function scopeIsNarrower(base: Scope, candidate: Scope): boolean {
  return (Object.keys(base) as (keyof Scope)[]).every(key =>
    !base[key].length || (candidate[key].length > 0 && candidate[key].every(id => base[key].includes(id))));
}
