/**
 * Pure diagnostics for dashboard bindings (no React, no DOM):
 * old source reference, resolve error attribution (origin / lifecycle / link), and explicit
 * old → new candidate sources when a bound signal/model field is missing or archived.
 *
 * Matching NEVER mutates a binding or publishes anything: the UI only offers candidates that an
 * editor must explicitly approve into the draft.
 */
import { sourceKey } from './document';
import type { ResolvedSource, SourceErrorDiagnostics, SourceItem, SourceRef } from './types';

export interface RebindCandidate {
  token: string;
  source: SourceRef;
  kind: 'signal' | 'model_field';
  label: string;
  key: string;
  fieldPath: string | null;
  resourceId: string | null;
  resourceLabel: string | null;
  unit: string | null;
  valueType: string | null;
  readOnly: boolean;
  originLabel: string | null;
  linkStatus: string | null;
  matchReason: 'same_signal_key_same_resource' | 'same_signal_key' | 'same_field_same_model' | 'same_field_same_resource' | 'same_field_path';
  confidence: 'high' | 'medium' | 'low';
}

export interface BindingDiagnostic {
  /** Runtime key of the source (`sourceKey(source)`). */
  bindingKey: string;
  source: SourceRef;
  status: 'missing' | 'unverified' | 'error';
  code: string;
  message: string;
  sourceKind: SourceRef['kind'];
  sourceId: string;
  sourceLabel: string;
  originKind: string | null;
  originLabel: string | null;
  originInstallationId: string | null;
  linkStatus: string | null;
  effectiveMode: string | null;
  lifecycleStatus: string | null;
  resourceId: string | null;
  candidates: RebindCandidate[];
  hint: string | null;
}

export interface CandidateOptions {
  /** Resource id of the previously resolved source (used to prefer the same machine). */
  resourceId?: string | null;
  /** Signal key of the old source (when the server diagnostic / error carries it). */
  oldKey?: string | null;
  /** Token that currently resolved (never suggested as its own replacement). */
  currentToken?: string | null;
  limit?: number;
}

const MISSING_CODES = new Set([
  'NOT_FOUND',
  'ARCHIVED',
  'KEY_NOT_ON_RESOURCE',
  'FIELD_NOT_FOUND',
  'REPLICA_SIGNAL_UNAVAILABLE',
  'VARIABLE_UNSET',
]);

export function sourceIdOf(s: SourceRef): string {
  switch (s.kind) {
    case 'signal':
      return s.signal_id;
    case 'model_field':
      return `mod:${s.model_id}:${s.field_path}`;
    case 'signal_key':
      return `key:${s.variable}:${s.key}`;
    case 'role':
      return `role:${s.role}`;
    default:
      return '';
  }
}

export function formatSourceRef(s: SourceRef): string {
  switch (s.kind) {
    case 'signal':
      return `Signal ${s.signal_id}`;
    case 'model_field':
      return `Data Model ${s.model_id} · ${s.field_path}`;
    case 'signal_key':
      return `Signal key “${s.key}” on variable “${s.variable}”`;
    case 'role':
      return `Template role “${s.role}”`;
    default:
      return 'Data source';
  }
}

function resourceLabelOf(item: SourceItem): string | null {
  return item.label || null;
}

function candidateFromItem(item: SourceItem, matchReason: RebindCandidate['matchReason'], confidence: RebindCandidate['confidence']): RebindCandidate | null {
  const source: SourceRef | null =
    item.source ??
    (item.kind === 'signal' && item.signal_id
      ? { kind: 'signal', signal_id: item.signal_id }
      : item.kind === 'model_field' && item.model_id && item.field_path
        ? { kind: 'model_field', model_id: item.model_id, field_path: item.field_path }
        : null);
  if (!source) return null;
  return {
    token: item.token,
    source,
    kind: item.kind,
    label: item.kind === 'model_field' ? item.label || `${item.model_name || 'Data Model'} · ${item.field_path || item.key}` : item.key || item.label,
    key: item.key,
    fieldPath: item.field_path ?? null,
    resourceId: item.resource_id ?? null,
    resourceLabel: item.resource_id ? resourceLabelOf(item) : null,
    unit: item.unit ?? null,
    valueType: item.value_type ?? null,
    readOnly: Boolean(item.read_only || item.provenance),
    originLabel: item.origin_label ?? item.provenance?.origin_label ?? null,
    linkStatus: item.link_status ?? item.provenance?.link_status ?? null,
    matchReason,
    confidence,
  };
}

/**
 * Explicit old → new replacement candidates for a missing/archived binding.
 * - Signal: only active signals with the exact same key (same resource ranked first).
 * - Model field: only active fields with the exact same field path (same model/resource ranked first).
 * Candidates are never applied automatically and never mutate `source`.
 */
export function matchRebindCandidates(source: SourceRef, items: SourceItem[], opts: CandidateOptions = {}): RebindCandidate[] {
  if (source.kind === 'role' || source.kind === 'signal_key') return [];
  const limit = Math.max(1, opts.limit ?? 6);
  const out: RebindCandidate[] = [];
  const seen = new Set<string>();
  const push = (item: SourceItem, reason: RebindCandidate['matchReason'], confidence: RebindCandidate['confidence']) => {
    if (out.length >= limit) return;
    if (!item.token || seen.has(item.token)) return;
    if (opts.currentToken && item.token === opts.currentToken) return;
    const cand = candidateFromItem(item, reason, confidence);
    if (!cand) return;
    seen.add(item.token);
    out.push(cand);
  };
  if (source.kind === 'signal') {
    const key = opts.oldKey || null;
    if (!key) return [];
    const matches = items.filter((i) => i.kind === 'signal' && i.key === key);
    const sameRes = opts.resourceId ? matches.filter((i) => i.resource_id === opts.resourceId) : [];
    sameRes.forEach((i) => push(i, 'same_signal_key_same_resource', 'high'));
    matches.forEach((i) => {
      if (opts.resourceId && i.resource_id === opts.resourceId) return;
      push(i, 'same_signal_key', opts.resourceId ? 'medium' : 'high');
    });
    return out;
  }
  // model_field: match by exact field path; keep same model/resource first.
  const path = source.field_path;
  const matches = items.filter((i) => i.kind === 'model_field' && (i.field_path === path || i.key === path));
  const sameModel = matches.filter((i) => i.model_id === source.model_id);
  const sameModelSameRes = opts.resourceId ? sameModel.filter((i) => i.resource_id === opts.resourceId) : [];
  sameModelSameRes.forEach((i) => push(i, 'same_field_same_model', 'high'));
  sameModel.forEach((i) => {
    if (opts.resourceId && i.resource_id === opts.resourceId) return;
    push(i, 'same_field_same_model', opts.resourceId && i.resource_id !== opts.resourceId ? 'medium' : 'high');
  });
  const others = matches.filter((i) => i.model_id !== source.model_id);
  const othersSameRes = opts.resourceId ? others.filter((i) => i.resource_id === opts.resourceId) : [];
  othersSameRes.forEach((i) => push(i, 'same_field_same_resource', 'medium'));
  others.forEach((i) => {
    if (opts.resourceId && i.resource_id === opts.resourceId) return;
    push(i, 'same_field_path', 'low');
  });
  return out;
}

export function diagnosticFromResolved(source: SourceRef, resolved: ResolvedSource | null, items: SourceItem[] = []): BindingDiagnostic | null {
  if (source.kind === 'role') return null;
  if (resolved?.ok) return null;
  const err: SourceErrorDiagnostics | undefined = resolved?.error;
  const prov = err?.provenance ?? resolved?.provenance ?? null;
  const originKind = err?.origin_kind ?? prov?.owner_kind ?? null;
  const originLabel = err?.origin_label ?? prov?.origin_label ?? null;
  const originInstallationId = err?.origin_installation_id ?? prov?.origin_installation_id ?? null;
  const linkStatus = err?.link_status ?? prov?.link_status ?? null;
  const effectiveMode = err?.effective_mode ?? prov?.effective_mode ?? null;
  const resourceId = err?.resource_id ?? null;
  const oldKey = err?.key ?? resolved?.key ?? null;
  const code = err?.code ?? 'NOT_RESOLVED';
  const status: BindingDiagnostic['status'] = !resolved ? 'unverified' : MISSING_CODES.has(code) ? 'missing' : 'error';
  let hint: string | null = null;
  if (originKind === 'EDGE_MIRROR') {
    const edge = originLabel || originInstallationId || 'an Edge installation';
    hint =
      status === 'missing'
        ? `This source was mirrored from Edge “${edge}”; check the Edge installation/lifecycle or approve a replacement candidate for the draft.`
        : `Source mirrored from Edge “${edge}”${linkStatus ? ` (link ${linkStatus})` : ''}.`;
  } else if (source.kind === 'model_field' && code === 'FIELD_NOT_FOUND') {
    hint = 'The field no longer exists on this Data Model. Pick a replacement field with the same path (if any) or choose another source.';
  } else if (source.kind === 'signal' && status === 'missing') {
    hint = 'The bound signal is missing, archived or no longer shared. Pick a replacement active signal with the same key.';
  }
  const candidates = matchRebindCandidates(source, items, {
    resourceId,
    oldKey,
    currentToken: resolved?.token ?? null,
  });
  return {
    bindingKey: sourceKey(source),
    source,
    status,
    code,
    message: err?.message || (resolved ? 'This data source cannot be used.' : 'This data source has not been resolved yet.'),
    sourceKind: source.kind,
    sourceId: sourceIdOf(source),
    sourceLabel: formatSourceRef(source),
    originKind,
    originLabel,
    originInstallationId,
    linkStatus,
    effectiveMode,
    lifecycleStatus: err?.lifecycle_status ?? null,
    resourceId,
    candidates,
    hint,
  };
}

/** Diagnostics for a list of bindings (deduplicated by source key); only problematic sources are returned. */
export function diagnoseBindings(
  entries: Array<{ source: SourceRef; resolved: ResolvedSource | null }>,
  items: SourceItem[],
): BindingDiagnostic[] {
  const seen = new Set<string>();
  const out: BindingDiagnostic[] = [];
  for (const entry of entries) {
    if (entry.source.kind === 'role') continue;
    const key = sourceKey(entry.source);
    if (seen.has(key)) continue;
    const diag = diagnosticFromResolved(entry.source, entry.resolved, items);
    if (!diag) continue;
    seen.add(key);
    out.push(diag);
  }
  return out;
}

/** Human-readable origin/source/lifecycle detail lines for a resolve error (used in widgets & Studio). */
export function sourceErrorDetail(err: SourceErrorDiagnostics | null | undefined): string[] {
  if (!err) return [];
  const lines: string[] = [];
  if (err.source_kind || err.source_id) {
    lines.push([err.source_kind ? `Source kind: ${err.source_kind}` : '', err.source_id ? `Source ID: ${err.source_id}` : ''].filter(Boolean).join(' · '));
  }
  const originParts: string[] = [];
  if (err.origin_kind) originParts.push(err.origin_kind === 'EDGE_MIRROR' ? 'Edge mirror' : err.origin_kind);
  if (err.origin_label) originParts.push(err.origin_label);
  if (err.origin_installation_id && err.origin_installation_id !== err.origin_label) originParts.push(err.origin_installation_id);
  if (originParts.length) lines.push(`Origin: ${originParts.join(' · ')}`);
  if (err.link_status) lines.push(`Origin link: ${err.link_status}`);
  if (err.effective_mode) lines.push(`Replication mode: ${err.effective_mode}`);
  if (err.lifecycle_status) lines.push(`Lifecycle: ${err.lifecycle_status}`);
  if (err.resource_id) lines.push(`Resource: ${err.resource_id}`);
  return lines;
}

/** One-line diagnostic summary (for widget error bodies and tooltips). */
export function sourceErrorSummary(err: SourceErrorDiagnostics | null | undefined): string {
  const parts: string[] = [];
  if (err?.origin_kind === 'EDGE_MIRROR') parts.push(`Edge ${err.origin_label || err.origin_installation_id || ''}`.trim());
  if (err?.lifecycle_status) parts.push(err.lifecycle_status);
  if (err?.link_status) parts.push(`link ${err.link_status}`);
  return parts.filter(Boolean).join(' · ');
}
