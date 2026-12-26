import { type AlarmKind, type Condition, type Rule, type Severity } from './alarmApi';

export type RuleInput = {
  name: string; source_kind: AlarmKind; source_id: string; condition: Condition;
  threshold: number | string | boolean | null; clear_threshold: number | null;
  activation_delay_ms: number; clear_delay_ms: number; severity: Severity; group: string; enabled: boolean;
  quality_policy: 'HOLD_UNKNOWN'; destination_ids: string[]; group_mode: 'ALL' | 'HIGHEST';
};
export function conditionChoices(kind: AlarmKind, dataType?: string): Condition[] {
  if (kind === 'connection') return ['CONNECTION_LOST'];
  if (kind === 'edge') return ['EDGE_OFFLINE'];
  if (kind === 'system') return ['BAD_QUALITY', 'STALE', 'MODEL_INVALID'];
  const type = (dataType || '').toLowerCase();
  const common: Condition[] = ['BAD_QUALITY', 'STALE', ...(kind === 'model_field' ? ['MODEL_INVALID' as const] : [])];
  if (/^(float|double|decimal|int|uint|number|numeric|real)/.test(type)) return ['HIGH', 'HIGH_HIGH', 'LOW', 'LOW_LOW', ...common];
  if (/^(bool|boolean)/.test(type)) return ['BOOLEAN', ...common];
  if (/^(str|string|state|enum|text)/.test(type)) return ['STATE', ...common];
  return common;
}
export function rulePayload(rule: RuleInput): RuleInput {
  if (!rule.name.trim() || !rule.source_id) throw new Error('Choose a source and enter a rule name.');
  for (const delay of [rule.activation_delay_ms, rule.clear_delay_ms]) {
    if (!Number.isInteger(delay) || delay < 0) throw new Error('Delays must be nonnegative whole milliseconds.');
  }
  const high = rule.condition === 'HIGH' || rule.condition === 'HIGH_HIGH';
  const low = rule.condition === 'LOW' || rule.condition === 'LOW_LOW';
  if (high || low) {
    if (typeof rule.threshold !== 'number' || !Number.isFinite(rule.threshold) ||
      typeof rule.clear_threshold !== 'number' || !Number.isFinite(rule.clear_threshold) ||
      (high ? rule.clear_threshold >= rule.threshold : rule.clear_threshold <= rule.threshold)) {
      throw new Error('Enter finite activation and clear thresholds with a valid deadband.');
    }
  } else if (rule.condition === 'BOOLEAN') {
    if (typeof rule.threshold !== 'boolean') throw new Error('Choose a Boolean value.');
  } else if (rule.condition === 'STATE') {
    if (typeof rule.threshold !== 'string' || !rule.threshold.trim()) throw new Error('Enter the exact state.');
  } else if (rule.threshold !== null) throw new Error('This condition does not accept a threshold.');
  return { ...rule, name: rule.name.trim(), group: rule.group.trim(), clear_threshold: high || low ? rule.clear_threshold : null };
}

export function ruleInitial(rule?: Rule): RuleInput {
  return {
    name: rule?.name || '', source_kind: rule?.source_kind || 'signal', source_id: rule?.source_id || '',
    condition: rule?.condition || 'BAD_QUALITY', threshold: rule?.threshold ?? null,
    clear_threshold: typeof rule?.clear_threshold === 'number' ? rule.clear_threshold : null,
    activation_delay_ms: rule?.activation_delay_ms ?? 0, clear_delay_ms: rule?.clear_delay_ms ?? 0,
    severity: rule?.severity || 'MEDIUM', group: rule?.group || '', enabled: rule?.enabled ?? false,
    quality_policy: 'HOLD_UNKNOWN', destination_ids: rule?.destination_ids || [], group_mode: rule?.group_mode || 'ALL',
  };
}
