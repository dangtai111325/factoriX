import { api, ApiError } from '../../api/client';

export interface Grant {
  origin_id: string;
  origin_tenant_id: string | null;
  origin_epoch: number | null;
  source_kind: string;
  source_id: string;
  field_path: string | null;
  field_id: string | null;
  include_descendants: boolean;
}

export interface GrantOption {
  grant: Grant;
  label: string;
  path: string;
  origin_name: string;
  permissions: string[];
  subtree_permissions?: string[];
}

export interface Scope {
  permissions: string[];
  grants: Grant[];
}

export interface ExportConsent {
  signal_id: string;
  label: string;
  path: string;
  enabled: boolean;
  peer_installation_id: string;
  origin_epoch: number;
  policy_revision: number;
}

export type AssetExportConsent = Omit<ExportConsent, 'signal_id'> & { asset_id: string };
export type ExportResult = Omit<ExportConsent, 'label' | 'path'> & { catalog_revision: number | null; center_confirmed?: boolean };
export type AssetExportResult = Omit<AssetExportConsent, 'label' | 'path'> & { catalog_revision: number | null; center_confirmed?: boolean };
export type FieldExportConsent = Omit<ExportConsent, 'signal_id'> & {
  model_field_id: string; model_id: string; field_path: string; schema_revision: number;
};
export type FieldExportResult = { model_field_id: string; enabled: boolean; peer_installation_id: string;
  origin_epoch: number; policy_revision: number; catalog_revision: number | null; center_confirmed?: boolean };

export interface Credential {
  id: string;
  prefix: string;
  issued_at: string;
  expires_at: string;
  revoked_at: string | null;
  last_used_at: string | null;
}

export interface Application {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  scope_revision: number;
  scope: Scope;
  credentials: Credential[];
}

export type Issued = { application: Application; token: string };
export type Draft = { name: string; description: string; scope: Scope; expires_at: string };

const base = '/api/v1/integrations';
const applications = base + '/applications';

export function listApplications(signal: AbortSignal) {
  return api<{ items: Application[] }>(applications, { signal, cache: 'no-store' });
}

export type GrantKind = 'signal' | 'asset' | 'model' | 'model_field' | 'dashboard' | 'report';
export function searchGrants(query: string, signal: AbortSignal, kind: GrantKind = 'signal', cursor?: string) {
  const params = new URLSearchParams({ q: query.trim(), limit: '50' });
  params.set('kind', kind);
  if (cursor) params.set('cursor', cursor);
  return api<{ items: GrantOption[]; next_cursor?: string | null }>(base + '/grants?' + params, { signal, cache: 'no-store' });
}

export function listExternalExports(query: string, signal: AbortSignal, cursor?: string) {
  const params = new URLSearchParams({ q: query.trim(), limit: '50' });
  if (cursor) params.set('cursor', cursor);
  return api<{ items: ExportConsent[]; next_cursor?: string | null }>(base + '/external-exports?' + params, { signal, cache: 'no-store' });
}

export function listAssetExports(query: string, signal: AbortSignal, cursor?: string) {
  const params = new URLSearchParams({ q: query.trim(), limit: '50' });
  if (cursor) params.set('cursor', cursor);
  return api<{ items: AssetExportConsent[]; next_cursor?: string | null }>(base + '/external-exports/assets?' + params, { signal, cache: 'no-store' });
}

export function listFieldExports(query: string, signal: AbortSignal, cursor?: string) {
  const params = new URLSearchParams({ q: query.trim(), limit: '50' });
  if (cursor) params.set('cursor', cursor);
  return api<{ items: FieldExportConsent[]; next_cursor?: string | null }>(base + '/external-exports/model-fields?' + params, { signal, cache: 'no-store' });
}

export async function setFieldExport(consent: FieldExportConsent, enabled: boolean) {
  const { model_field_id, peer_installation_id, origin_epoch, policy_revision, schema_revision } = consent;
  const result = await api<FieldExportResult>(base + '/external-exports/model-fields/' + encodeURIComponent(model_field_id), {
    method: 'PUT', cache: 'no-store',
    body: JSON.stringify({ enabled, expected_peer_installation_id: peer_installation_id, expected_origin_epoch: origin_epoch, expected_policy_revision: policy_revision, expected_schema_revision: schema_revision }),
  });
  if (result.model_field_id !== model_field_id || result.enabled !== enabled || result.peer_installation_id !== peer_installation_id
    || result.origin_epoch !== origin_epoch || result.policy_revision !== policy_revision) {
    throw new Error('The source policy changed. Refresh before trying again.');
  }
  return result;
}

export async function setAssetExport(consent: AssetExportConsent, enabled: boolean) {
  const { asset_id, peer_installation_id, origin_epoch, policy_revision } = consent;
  const result = await api<AssetExportResult>(base + '/external-exports/assets/' + encodeURIComponent(asset_id), {
    method: 'PUT', cache: 'no-store',
    body: JSON.stringify({ enabled, peer_installation_id, origin_epoch, policy_revision }),
  });
  if (result.asset_id !== asset_id || result.enabled !== enabled || result.peer_installation_id !== peer_installation_id
    || result.origin_epoch !== origin_epoch || result.policy_revision !== policy_revision) {
    throw new Error('The source policy changed. Refresh before trying again.');
  }
  return result;
}

export async function setExternalExport(consent: ExportConsent, enabled: boolean) {
  const { signal_id, peer_installation_id, origin_epoch, policy_revision } = consent;
  const result = await api<ExportResult>(base + '/external-exports/' + encodeURIComponent(signal_id), {
    method: 'PUT', cache: 'no-store',
    body: JSON.stringify({ enabled, peer_installation_id, origin_epoch, policy_revision }),
  });
  if (result.signal_id !== signal_id || result.enabled !== enabled || result.peer_installation_id !== peer_installation_id
    || result.origin_epoch !== origin_epoch || result.policy_revision !== policy_revision) {
    throw new Error('The source policy changed. Refresh before trying again.');
  }
  return result;
}

function submit<T>(path: string, body: object, method = 'POST') {
  return api<T>(applications + path, { method, body: JSON.stringify(body), cache: 'no-store' });
}

export function createApplication(draft: Draft) {
  return submit<Issued>('', draft);
}

export function changeScope(app: Application, scope: Scope) {
  return submit<Application>('/' + app.id + '/scope', { scope, scope_revision: app.scope_revision }, 'PUT');
}

export function setEnabled(app: Application, enabled: boolean) {
  return submit<Application>('/' + app.id + '/enabled', { enabled, scope_revision: app.scope_revision }, 'PUT');
}

export function issueKey(app: Application, expires_at: string, replacement?: Credential) {
  const route = replacement ? '/' + replacement.id + '/rotate' : '';
  return submit<Issued>('/' + app.id + '/keys' + route, { expires_at });
}

export function revokeKey(app: Application, key: Credential) {
  return submit<Application>('/' + app.id + '/keys/' + key.id + '/revoke', {});
}

export function applicationError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.code === 'HTTPS_REQUIRED') return 'Open the console over HTTPS or a verified local connection to issue a key.';
    if (error.code === 'INVALID_INTEGRATION_SCOPE') return 'Some sources are unavailable. Search again and remove any unavailable selections.';
    if (error.code === 'INVALID_EXPIRY') return 'Choose a future expiry in UTC.';
    if (error.code === 'INVALID_APPLICATION') return 'Check the application name and description.';
    if (error.status === 403) return 'Your account cannot manage applications.';
    if (error.status === 409) return 'This application or key changed. Close this dialog and refresh.';
    if (error.status === 422) return 'Check the selected sources, permissions and expiry.';
  }
  return 'Could not confirm the operation. Refresh before trying again.';
}

export function grantIdentity(grant: Grant) {
  return JSON.stringify([
    grant.origin_id, grant.origin_tenant_id, grant.origin_epoch, grant.source_kind,
    grant.source_id, grant.field_id, grant.field_path,
  ]);
}

export function expiryUtc(value: string, now = Date.now()) {
  const expiry = new Date(value + 'Z');
  return Number.isFinite(expiry.getTime()) && expiry.getTime() > now ? expiry.toISOString() : null;
}

export const permissionLabels: Record<string, string> = {
  'assets.read': 'Asset details',
  'signals.read': 'Signal details',
  'models.read': 'Published model fields',
  'values.read': 'Latest values',
  'history.read': 'Historical readings',
  'alarms.read': 'Alarms and events',
  'monitoring.read': 'Health and operations',
  'dashboards.read': 'Published dashboards',
  'reports.read': 'Report catalog',
  'reports.download': 'Download reports',
};

export function removesAccess(previous: Scope, next: Scope) {
  return previous.permissions.some(permission => !next.permissions.includes(permission)) ||
    previous.grants.some(grant => !next.grants.some(candidate =>
      grantIdentity(candidate) === grantIdentity(grant) && (!grant.include_descendants || candidate.include_descendants)));
}


export interface SignalExportBatch {
  signal_ids: string[];
  enabled: boolean;
  peer_installation_id: string;
  origin_epoch: number;
  policy_revision: number;
}
export const MAX_SIGNAL_EXPORTS = 100;
export function makeSignalExportBatch(rows: readonly ExportConsent[], enabled: boolean): SignalExportBatch {
  const first = rows[0];
  if (!first) throw new Error('Select at least one signal.');
  const ids = new Set<string>();
  for (const row of rows) {
    if (row.enabled === enabled || row.peer_installation_id !== first.peer_installation_id ||
        row.origin_epoch !== first.origin_epoch || row.policy_revision !== first.policy_revision) {
      throw new Error('Select signals with the same current state, Center, epoch and policy revision.');
    }
    ids.add(row.signal_id);
  }
  if (ids.size > MAX_SIGNAL_EXPORTS) throw new Error('Select at most 100 signals.');
  return {signal_ids:[...ids], enabled, peer_installation_id:first.peer_installation_id,
    origin_epoch:first.origin_epoch, policy_revision:first.policy_revision};
}
export async function setSignalExportBatch(rows: readonly ExportConsent[], enabled: boolean) {
  const body = makeSignalExportBatch(rows, enabled);
  const response = await api<SignalExportBatch & {catalog_revision:number;center_confirmed?:boolean}>(
    base+'/external-exports/signals/batch', {method:'POST',cache:'no-store',body:JSON.stringify(body)});
  const ids = new Set(response.signal_ids);
  if (!Array.isArray(response.signal_ids) || response.signal_ids.length !== body.signal_ids.length ||
      ids.size !== body.signal_ids.length || body.signal_ids.some(id=>!ids.has(id)) ||
      response.enabled !== enabled || response.peer_installation_id !== body.peer_installation_id ||
      response.origin_epoch !== body.origin_epoch || response.policy_revision !== body.policy_revision ||
      !Number.isSafeInteger(response.catalog_revision) || response.catalog_revision<1 ||
      (response.center_confirmed !== undefined && typeof response.center_confirmed !== 'boolean')) {
    throw new Error('Could not confirm the exact batch. Refresh the list before trying again.');
  }
  return response;
}
