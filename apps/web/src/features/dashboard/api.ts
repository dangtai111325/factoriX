/**
 * Dashboard Studio API layer: every endpoint of the Dashboard Studio contract (docs/README.md, Part III §5), plus the two
 * read endpoints the runtime uses (`GET /api/v1/data-models/{id}/latest`, `POST /api/v1/historian/query`)
 * and the latest-values fallback (`GET /api/v1/observations/latest`) used only while push is unavailable.
 *
 * Errors are the shared `ApiError` (status, code, message, details) from api/client.ts; `errorInfo()` turns
 * any thrown value into `{code, message, status, issues}` for the UI.
 */
import { api, ApiError } from '../../api/client';
import type {
  DashboardDetail,
  DashboardDocument,
  DashboardExport,
  DashboardImportResult,
  DashboardListResponse,
  DashboardTemplate,
  HistorianQueryRequest,
  HistorianQueryResponseRaw,
  ModelCatalogEntry,
  ModelLatest,
  PublishedDashboard,
  RemoteDashboardDetail,
  RemoteDashboardListResponse,
  ResolveResponse,
  RevisionDetail,
  RevisionSummary,
  SourceCapabilities,
  SourceCatalog,
  SourceItem,
  SourceProvenance,
  SourceRef,
  SourceResource,
  SymbolCatalogResponse,
  ThemePreset,
  ValidationIssue,
  ValidationResult,
  WidgetRegistry,
} from './types';

const BASE = '/api/v1/dashboards';
const enc = encodeURIComponent;

function json(body: unknown): string {
  return JSON.stringify(body);
}

// ------------------------------------------------------------------ errors

export interface ErrorInfo {
  status: number | null;
  code: string;
  message: string;
  /** `details.issues[]` of VALIDATION / PUBLISH_BLOCKED answers. */
  issues: ValidationIssue[];
}

export function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError';
}

export function errorInfo(error: unknown, fallback = 'The request failed.'): ErrorInfo {
  if (error instanceof ApiError) {
    const raw = (error.details?.details as Record<string, unknown> | undefined)?.issues ?? error.details?.issues;
    const issues = Array.isArray(raw) ? (raw as ValidationIssue[]).filter((i) => i && typeof i.message === 'string') : [];
    return { status: error.status, code: error.code || `HTTP_${error.status}`, message: error.message || fallback, issues };
  }
  if (error instanceof Error) return { status: null, code: 'NETWORK', message: error.message || fallback, issues: [] };
  return { status: null, code: 'UNKNOWN', message: fallback, issues: [] };
}

/** A dropped response cannot tell us whether a versioned write committed. */
export function dashboardWriteUnconfirmed(error: unknown): boolean {
  if (error instanceof ApiError) return error.status >= 500 || error.status === 408;
  return error instanceof TypeError || (error instanceof DOMException && error.name === 'AbortError');
}

/** One line for toasts: "message (CODE)". */
export function errorLine(error: unknown, fallback?: string): string {
  const info = errorInfo(error, fallback);
  return info.code && info.code !== 'NETWORK' && info.code !== 'UNKNOWN' ? `${info.message} (${info.code})` : info.message;
}

// ------------------------------------------------------------------ dashboards

export function listDashboards(params: { includeArchived?: boolean; q?: string } = {}, signal?: AbortSignal): Promise<DashboardListResponse> {
  const qs = new URLSearchParams({ include_archived: params.includeArchived ? 'true' : 'false' });
  if (params.q) qs.set('q', params.q);
  return api<DashboardListResponse>(`${BASE}?${qs}`, { signal });
}

export interface CreateDashboardBody {
  name: string;
  description?: string;
  template_id?: string;
  role_map?: Record<string, SourceRef>;
  source_dashboard_id?: string;
}

export function createDashboard(body: CreateDashboardBody): Promise<DashboardDetail & { warnings?: DashboardImportResult['warnings'] }> {
  return api(`${BASE}`, { method: 'POST', body: json(body) });
}

export function getDashboard(id: string, signal?: AbortSignal): Promise<DashboardDetail> {
  return api<DashboardDetail>(`${BASE}/${enc(id)}`, { signal });
}

// Guarded writes increment the version exactly once and return the same dashboard.
// Never mark the draft as saved on a missing, stale or unrelated acknowledgement.
async function writeDashboard<T extends { version: number }>(
  id: string,
  action: '' | '/publish' | '/restore' | '/archive' | '/unarchive',
  body: T,
): Promise<DashboardDetail> {
  const detail = await api<DashboardDetail>(`${BASE}/${enc(id)}${action}`, {
    method: action ? 'POST' : 'PATCH',
    body: json(body),
  });
  if (typeof detail?.id !== 'string' || detail.id.toLowerCase() !== id.toLowerCase()
    || detail.version !== body.version + 1 || !Array.isArray(detail.document?.widgets)) {
    throw new TypeError('Dashboard change unconfirmed. Check the current version before retrying.');
  }
  return detail;
}

export function patchDashboard(
  id: string,
  body: { version: number; name?: string; description?: string; document?: DashboardDocument },
): Promise<DashboardDetail> {
  return writeDashboard(id, '', body);
}

export function validateDashboard(id: string, document?: DashboardDocument, signal?: AbortSignal): Promise<ValidationResult> {
  return api<ValidationResult>(`${BASE}/${enc(id)}/validate`, { method: 'POST', body: json(document ? { document } : {}), signal });
}

export function publishDashboard(id: string, body: { version: number; note?: string }): Promise<DashboardDetail> {
  return writeDashboard(id, '/publish', body);
}

export function getPublished(id: string, signal?: AbortSignal): Promise<PublishedDashboard> {
  return api<PublishedDashboard>(`${BASE}/${enc(id)}/published`, { signal });
}

export function listRevisions(id: string, signal?: AbortSignal): Promise<{ items: RevisionSummary[] }> {
  return api<{ items: RevisionSummary[] }>(`${BASE}/${enc(id)}/revisions`, { signal });
}

export function getRevision(id: string, revision: number, signal?: AbortSignal): Promise<RevisionDetail> {
  return api<RevisionDetail>(`${BASE}/${enc(id)}/revisions/${revision}`, { signal });
}

export function restoreRevision(id: string, body: { revision: number; version: number }): Promise<DashboardDetail> {
  return writeDashboard(id, '/restore', { revision: body.revision, version: body.version });
}

export function duplicateDashboard(id: string, name: string): Promise<DashboardDetail> {
  return api<DashboardDetail>(`${BASE}/${enc(id)}/duplicate`, { method: 'POST', body: json({ name }) });
}

export function archiveDashboard(id: string, version: number): Promise<DashboardDetail> {
  return writeDashboard(id, '/archive', { version });
}

export function unarchiveDashboard(id: string, version: number): Promise<DashboardDetail> {
  return writeDashboard(id, '/unarchive', { version });
}

/** Permanently delete a dashboard and all its revisions (`force=true` skips the archived state check). */
export function deleteDashboard(id: string, opts: { force?: boolean } = {}): Promise<void> {
  const qs = opts.force ? '?force=true' : '';
  return api<void>(`${BASE}/${enc(id)}${qs}`, { method: 'DELETE' });
}

export function exportDashboard(id: string): Promise<DashboardExport> {
  return api<DashboardExport>(`${BASE}/${enc(id)}/export`);
}

export function importDashboard(body: { name?: string; payload: unknown }): Promise<DashboardImportResult> {
  return api<DashboardImportResult>(`${BASE}/import`, { method: 'POST', body: json(body) });
}

// ------------------------------------------------------------------ remote (read-only Edge mirrors)

export function listRemoteDashboards(params: { q?: string } = {}, signal?: AbortSignal): Promise<RemoteDashboardListResponse> {
  const qs = params.q ? `?q=${enc(params.q)}` : '';
  return api<RemoteDashboardListResponse>(`${BASE}/remote${qs}`, { signal });
}

export function getRemoteDashboard(id: string, signal?: AbortSignal): Promise<RemoteDashboardDetail> {
  return api<RemoteDashboardDetail>(`${BASE}/remote/${enc(id)}`, { signal });
}

// ------------------------------------------------------------------ registry, themes, templates

export function getWidgetTypes(signal?: AbortSignal): Promise<WidgetRegistry> {
  return api<WidgetRegistry>(`${BASE}/widget-types`, { signal });
}

export function getSymbolTypes(signal?: AbortSignal): Promise<SymbolCatalogResponse> {
  return api<SymbolCatalogResponse>(`${BASE}/symbol-types`, { signal });
}

export function getThemes(signal?: AbortSignal): Promise<{ items: ThemePreset[] }> {
  return api<{ items: ThemePreset[] }>(`${BASE}/themes`, { signal });
}

export function listTemplates(params: { include_builtin?: boolean } = {}, signal?: AbortSignal): Promise<{ items: DashboardTemplate[] }> {
  const qs = params.include_builtin === false ? '?include_builtin=false' : '';
  return api<{ items: DashboardTemplate[] }>(`${BASE}/templates${qs}`, { signal });
}

export function getTemplate(id: string, signal?: AbortSignal): Promise<DashboardTemplate> {
  return api<DashboardTemplate>(`${BASE}/templates/${enc(id)}`, { signal });
}

export function updateTemplate(
  id: string,
  body: { name?: string; description?: string; category?: string; dashboard_id?: string },
): Promise<DashboardTemplate> {
  return api<DashboardTemplate>(`${BASE}/templates/${enc(id)}`, { method: 'PATCH', body: json(body) });
}

export function createTemplate(body: { dashboard_id: string; name: string; description?: string; category?: string }): Promise<DashboardTemplate> {
  return api<DashboardTemplate>(`${BASE}/templates`, { method: 'POST', body: json(body) });
}

export function deleteTemplate(id: string): Promise<void> {
  return api<void>(`${BASE}/templates/${enc(id)}`, { method: 'DELETE' });
}

// ------------------------------------------------------------------ sources and resolution

type Raw = Record<string, unknown>;
const str = (v: unknown): string => (v === null || v === undefined ? '' : String(v));
const strOrNull = (v: unknown): string | null => (v === null || v === undefined || v === '' ? null : String(v));
const arr = (v: unknown): Raw[] => (Array.isArray(v) ? (v.filter((x) => x && typeof x === 'object') as Raw[]) : []);

function capabilitiesOf(v: unknown): SourceCapabilities | null {
  if (!v || typeof v !== 'object') return null;
  const c = v as Raw;
  return {
    latest: c.latest === true,
    live: c.live === true,
    historical: c.historical === true,
    history_modes: Array.isArray(c.history_modes) ? (c.history_modes as SourceCapabilities['history_modes']) : [],
    fidelity: (str(c.fidelity) || 'unavailable') as SourceCapabilities['fidelity'],
    notes: Array.isArray(c.notes) ? (c.notes as unknown[]).map(str).filter(Boolean) : [],
  };
}

function sourceRefOf(v: unknown): SourceRef | null {
  if (!v || typeof v !== 'object') return null;
  const s = v as Raw;
  if (s.kind === 'signal' && s.signal_id) return { kind: 'signal', signal_id: str(s.signal_id) };
  if (s.kind === 'model_field' && s.model_id && s.field_path) {
    const source = { kind: 'model_field' as const, model_id: str(s.model_id), field_path: str(s.field_path) };
    if (s.point_id == null && s.field_id == null) return source;
    if (typeof s.point_id !== 'string' || typeof s.field_id !== 'string') return null;
    return { ...source, point_id: s.point_id, field_id: s.field_id };
  }
  return null;
}

function provenanceOf(v: unknown): SourceProvenance | null {
  if (!v || typeof v !== 'object') return null;
  const p = v as Raw;
  return {
    ...p,
    owner_kind: str(p.owner_kind || 'EDGE_MIRROR'),
    origin_installation_id: strOrNull(p.origin_installation_id),
    origin_label: strOrNull(p.origin_label),
    fleet_installation_id: strOrNull(p.fleet_installation_id),
    link_status: strOrNull(p.link_status),
    effective_mode: strOrNull(p.effective_mode),
    fidelity: strOrNull(p.fidelity),
    read_only: p.read_only === undefined ? true : p.read_only === true,
    note: strOrNull(p.note),
  };
}

function signalItem(r: Raw, resourceId: string | null): SourceItem {
  const token = str(r.token || r.signal_id || r.id);
  const prov = provenanceOf(r.provenance);
  return {
    source: sourceRefOf(r.source) ?? (token ? { kind: 'signal', signal_id: token } : null),
    value_kind: strOrNull(r.value_kind),
    kind: 'signal',
    token,
    key: str(r.key),
    label: str(r.label || r.display_name || r.key || token),
    value_type: strOrNull(r.value_type ?? r.data_type),
    unit: strOrNull(r.unit),
    quality: strOrNull(r.quality),
    freshness: strOrNull(r.freshness),
    last_value: r.last_value === undefined ? null : r.last_value,
    has_last_value: r.has_last_value === undefined ? r.last_value !== undefined && r.last_value !== null : r.has_last_value === true,
    last_at: strOrNull(r.last_at),
    resource_id: strOrNull(r.resource_id) ?? resourceId,
    signal_id: str(r.signal_id || token),
    capabilities: capabilitiesOf(r.capabilities),
    provenance: prov,
    read_only: r.read_only === true || Boolean(prov),
    origin_label: strOrNull(r.origin_label ?? prov?.origin_label),
    origin_installation_id: strOrNull(r.origin_installation_id ?? prov?.origin_installation_id),
    link_status: strOrNull(r.link_status ?? prov?.link_status),
  };
}

function fieldItem(r: Raw, resourceId: string | null, model: { id: string; name: string } | null): SourceItem {
  const token = str(r.token);
  // token = mod:<model uuid>:<field path>
  const m = /^mod:([^:]+):(.*)$/.exec(token);
  const modelId = str(r.model_id) || model?.id || (m ? m[1] : '');
  const fieldPath = str(r.field_path) || (m ? m[2] : '');
  const prov = provenanceOf(r.provenance);
  return {
    source: sourceRefOf(r.source) ?? (modelId && fieldPath ? { kind: 'model_field', model_id: modelId, field_path: fieldPath } : null),
    value_kind: strOrNull(r.value_kind),
    kind: 'model_field',
    token,
    key: str(r.key || fieldPath),
    label: str(r.label || `${model?.name ?? ''} · ${fieldPath}`),
    value_type: strOrNull(r.value_type ?? r.data_type),
    unit: strOrNull(r.unit),
    quality: strOrNull(r.quality),
    freshness: strOrNull(r.freshness),
    last_value: r.last_value === undefined ? null : r.last_value,
    has_last_value: r.has_last_value === true || (r.has_last_value === undefined && r.last_value !== undefined && r.last_value !== null),
    last_at: strOrNull(r.last_at),
    resource_id: strOrNull(r.resource_id) ?? resourceId,
    model_id: modelId,
    model_name: str(r.model_name) || model?.name || '',
    field_path: fieldPath,
    capabilities: capabilitiesOf(r.capabilities),
    provenance: prov,
    read_only: r.read_only === true || Boolean(prov),
    origin_label: strOrNull(r.origin_label ?? prov?.origin_label),
    origin_installation_id: strOrNull(r.origin_installation_id ?? prov?.origin_installation_id),
    link_status: strOrNull(r.link_status ?? prov?.link_status),
  };
}

/**
 * `GET /dashboards/sources?q=` → normalised catalog. The response is the Historian picker read model
 * (`items[]` grouped by machine with `signals[]` and `models[].fields[]`), restricted to signals and model
 * fields, each with `capabilities`, plus `resources[]`. A flat `items[]` with `kind` is accepted as well.
 */
/**
 * `GET /dashboards/sources?q=` → normalised catalog. Signals and model fields come from `items[]` (grouped by
 * resource, with `capabilities`); `models[]` lists every Data Model exactly once, independent of any resource
 * (`{id, display_name, fields:[{id:"mod:<mid>:<path>", …}]}`). A flat `items[]` with `kind` is accepted as well.
 */
export async function getSourceCatalog(q?: string, signal?: AbortSignal): Promise<SourceCatalog> {
  const qs = q ? `?q=${enc(q)}` : '';
  const res = await api<Raw>(`${BASE}/sources${qs}`, { signal });
  const items: SourceItem[] = [];
  const indexByToken = new Map<string, number>();
  const push = (item: SourceItem) => {
    if (!item.token) return;
    const existing = indexByToken.get(item.token);
    if (existing === undefined) {
      indexByToken.set(item.token, items.length);
      items.push(item);
      return;
    }
    // The resource-grouped read model carries the richer provenance/capabilities (e.g. Edge mirrors);
    // merge it onto the lightweight independent-model entry instead of dropping it.
    const prev = items[existing];
    items[existing] = {
      ...prev,
      ...item,
      source: item.source ?? prev.source,
      capabilities: item.capabilities ?? prev.capabilities,
      provenance: item.provenance ?? prev.provenance ?? null,
      read_only: Boolean(item.read_only || prev.read_only || item.provenance || prev.provenance),
      origin_label: item.origin_label ?? prev.origin_label ?? null,
      origin_installation_id: item.origin_installation_id ?? prev.origin_installation_id ?? null,
      link_status: item.link_status ?? prev.link_status ?? null,
      resource_id: item.resource_id ?? prev.resource_id,
      last_value: item.has_last_value ? item.last_value : prev.has_last_value ? prev.last_value : item.last_value,
      has_last_value: item.has_last_value || prev.has_last_value,
      last_at: item.last_at ?? prev.last_at,
      freshness: item.freshness ?? prev.freshness,
      quality: item.quality ?? prev.quality,
      value_kind: item.value_kind && item.value_kind !== 'unknown' ? item.value_kind : (prev.value_kind ?? item.value_kind),
      value_type: item.value_type ?? prev.value_type,
      unit: item.unit ?? prev.unit,
      label: item.label || prev.label,
    };
  };
  // 1) The independent Data Models: one entry per model, whatever resource it belongs to.
  const models: ModelCatalogEntry[] = arr(res?.models).map((m) => ({
    id: str(m.id),
    display_name: str(m.display_name || m.name || m.id),
    description: strOrNull(m.description),
    state: strOrNull(m.state),
    sample_ms: typeof m.sample_ms === 'number' ? m.sample_ms : null,
    fields: arr(m.fields).map((f) => ({
      id: str(f.id),
      label: str(f.label || f.field_path || f.id),
      field_path: str(f.field_path),
      value_type: strOrNull(f.value_type),
      field_mode: f.field_mode === 'calculated' ? 'calculated' : f.field_mode === 'mapping' ? 'mapping' : null,
      unit: strOrNull(f.unit),
      last_value: f.last_value === undefined ? null : f.last_value,
      quality: strOrNull(f.quality),
      state: strOrNull(f.state),
    })),
  })).filter((m) => m.id && m.fields.length > 0) as ModelCatalogEntry[];
  for (const m of models) {
    for (const f of m.fields) {
      const model = { id: m.id, name: m.display_name };
      push(
        fieldItem(
          {
            token: f.id,
            label: f.label,
            value_type: f.value_type,
            unit: f.unit,
            last_value: f.last_value,
            has_last_value: f.last_value !== null && f.last_value !== undefined,
            quality: f.quality,
            field_path: f.field_path,
            model_id: m.id,
            model_name: m.display_name,
          },
          null,
          model,
        ),
      );
    }
  }
  // 2) The resource-grouped read model (signals, plus model fields on an older server).
  for (const g of arr(res?.items)) {
    if (g.kind === 'signal') {
      push(signalItem(g, null));
      continue;
    }
    if (g.kind === 'model_field') {
      push(fieldItem(g, null, null));
      continue;
    }
    const resource = g.resource && typeof g.resource === 'object' ? (g.resource as Raw) : null;
    const rid = resource && resource.id && resource.id !== 'unassigned' ? str(resource.id) : null;
    for (const s of arr(g.signals)) push(signalItem(s, rid));
    for (const m of arr(g.models)) {
      const model = { id: str(m.model_id || m.id), name: str(m.name || m.display_name) };
      for (const f of arr(m.fields)) push(fieldItem(f, rid, model));
    }
    for (const f of arr(g.fields)) push(fieldItem(f, rid, null));
  }
  const resources: SourceResource[] = arr(res?.resources).map((r) => {
    const resource: SourceResource = {
      id: str(r.id),
      name: str(r.name),
      code: str(r.code),
      type_key: str(r.type_key || r.type),
      path: Array.isArray(r.path) ? (r.path as unknown[]).map(str) : strOrNull(r.path),
      parent_id: strOrNull(r.parent_id),
    };
    if (r.read_only === true) resource.read_only = true;
    if (r.origin_installation_id !== undefined && r.origin_installation_id !== null) resource.origin_installation_id = str(r.origin_installation_id);
    if (r.origin_label !== undefined && r.origin_label !== null) resource.origin_label = str(r.origin_label);
    if (r.link_status !== undefined && r.link_status !== null) resource.link_status = str(r.link_status);
    return resource;
  });
  return { items, resources: resources.filter((r) => r.id), models };
}

export function resolveSources(
  body: { variables: Record<string, string | null>; sources: SourceRef[] },
  signal?: AbortSignal,
): Promise<ResolveResponse> {
  return api<ResolveResponse>(`${BASE}/resolve`, { method: 'POST', body: json(body), signal });
}

// ------------------------------------------------------------------ live and history (shared endpoints)

export async function getModelLatest(modelId: string, signal?: AbortSignal): Promise<ModelLatest> {
  const r = await api<Raw | null>(`/api/v1/data-models/${enc(modelId)}/latest`, { signal });
  const body = r?.body;
  return {
    body: typeof body === 'string' ? body : body === null || body === undefined ? null : JSON.stringify(body),
    sampled_at: strOrNull(r?.sampled_at),
    errors: arr(r?.errors).map((e) => ({ path: strOrNull(e.path) ?? undefined, code: strOrNull(e.code) ?? undefined, message: strOrNull(e.message) ?? undefined })),
    fields: Array.isArray(r?.fields)
      ? arr(r?.fields).map((f) => ({ path: str(f.path), quality: str(f.quality), reason: strOrNull(f.reason) }))
      : undefined,
  };
}

export function queryHistorian(body: HistorianQueryRequest, signal?: AbortSignal): Promise<HistorianQueryResponseRaw> {
  return api<HistorianQueryResponseRaw>('/api/v1/historian/query', { method: 'POST', body: json(body), signal });
}

/** Latest rows of up to 200 signals (REST fallback while the live stream does not push them). */
export async function getLatestObservations(ids: string[], signal?: AbortSignal): Promise<Raw[]> {
  const out: Raw[] = [];
  for (let i = 0; i < ids.length; i += 200) {
    const chunk = ids.slice(i, i + 200);
    const res = await api<Raw | Raw[]>(`/api/v1/observations/latest?signal_ids=${chunk.map(enc).join(',')}`, { signal });
    out.push(...(Array.isArray(res) ? res : arr((res as Raw)?.items)));
  }
  return out;
}

// ------------------------------------------------------------------ download helper

/** Save a JSON value as a file (export). No server URL is opened. */
export function downloadJson(value: unknown, fileName: string): void {
  const blob = new Blob([JSON.stringify(value, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = fileName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function safeFileName(name: string): string {
  return (name || 'dashboard').replace(/[^A-Za-z0-9._-]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 60) || 'dashboard';
}
