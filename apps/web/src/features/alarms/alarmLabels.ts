import { QUALITY_LABEL } from '../../lib/format';
import type { AlarmKind, Condition, Severity } from './alarmApi';

export const alarmSourceLabels: Record<AlarmKind, string> = {
  signal: 'Signal', model_field: 'Model field', connection: 'Connection', edge: 'Edge', system: 'System',
};

export const conditionLabels: Record<Condition, string> = {
  HIGH: 'High threshold', HIGH_HIGH: 'High-high threshold', LOW: 'Low threshold', LOW_LOW: 'Low-low threshold',
  BOOLEAN: 'Boolean value', STATE: 'Matching state', BAD_QUALITY: 'Bad or uncertain quality',
  STALE: 'Stale data', CONNECTION_LOST: 'Connection lost', EDGE_OFFLINE: 'Edge offline',
  MODEL_INVALID: 'Invalid model field',
};

export const severityLabels: Record<Severity, string> = {
  INFO: 'Info', LOW: 'Low', MEDIUM: 'Medium', HIGH: 'High', CRITICAL: 'Critical',
};

const states: Record<string, string> = {
  ACTIVE: 'Active', CLEARED: 'Cleared', CLOSED: 'Closed by administrator', NORMAL: 'Normal',
  ACTIVATE_PENDING: 'Pending activation', CLEAR_PENDING: 'Pending clearance',
  UNKNOWN: 'Unknown', ONLINE: 'Online', LOCAL: 'Local', OFFLINE: 'Offline', LAST_KNOWN: 'Last known state',
};

const transitions: Record<string, string> = {
  ACTIVATE: 'Activated', CLEAR: 'Cleared', ACK: 'Acknowledged', ADMIN_CLOSE: 'Closed by administrator',
};

export function alarmStateLabel(state: string) {
  return states[state] || 'Unknown';
}

export function transitionLabel(transition: string) {
  return transitions[transition] || 'Unknown transition';
}

export function qualityLabel(value: unknown) {
  if (typeof value !== 'string') return 'Unknown';
  if (value === 'PARTIAL') return 'Partial';
  return QUALITY_LABEL[value as keyof typeof QUALITY_LABEL] || 'Unknown';
}
