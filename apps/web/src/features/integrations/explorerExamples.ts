import { isAggregate, isHistoryPost, quoteShell, type Endpoint, publicBase } from './explorerModel';

// Only known contract fields are included. Arbitrary values, identifiers and free text are removed.
const fields = new Set([
  'items', 'next_cursor', 'id', 'origin_id', 'source_type', 'source_id', 'field_id', 'code', 'name',
  'asset_id', 'data_type', 'unit', 'expected_interval_ms', 'schema_revision', 'capabilities',
  'latest', 'history', 'history_modes', 'point_id', 'model_id', 'fields', 'field_path', 'state', 'revision', 'schema', 'evaluation_id', 'evaluated_at', 'coverage', 'field_status', 'assets', 'origins', 'type_key', 'parent_id', 'sample_id', 'epoch', 'version', 'evaluation_id',
  'value', 'quality', 'freshness', 'source_time', 'acquired_at', 'last_change_at', 'committed_at',
  'served_at', 'age_basis', 'age_ms', 'usable', 'reason', 'status', 'role', 'limits', 'write',
  'page_default', 'page_max', 'latest_batch_max', 'series', 'points', 'mode', 'fidelity',
  'timestamp', 'gaps', 'buckets', 'method', 'bucket_ms', 'sample_count', 'good_count',
  'used_count', 'excluded_count', 'ineligible_count', 'from', 'to', 'limit', 'next_cursor',
]);
const enums = new Set(['GOOD', 'BAD', 'UNCERTAIN', 'FRESH', 'STALE', 'UNKNOWN', 'NO_DATA', 'OK',
  'NOT_AVAILABLE', 'EDGE', 'CENTER', 'signal', 'model_field', 'v1', 'acquired_at', 'operational', 'recorded']);

export function safeExample(value: unknown): unknown {
  if (Array.isArray(value)) return value.slice(0, 10).map(safeExample);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).filter(([key]) => fields.has(key)).map(([key, item]) => [
      key, key === 'value' ? (item === null ? null : '[redacted]') : safeExample(item),
    ]));
  }
  if (value === null) return null;
  if (typeof value === 'string' && enums.has(value)) return value;
  if (typeof value === 'boolean') return '[boolean]';
  if (typeof value === 'number') return '[number]';
  return '[redacted]';
}

export function curlExample(endpoint: Pick<Endpoint, 'method' | 'path'>, origin: string) {
  const template = endpoint.path.replace(/\{([^}]+)\}/g, (_, name: string) => 'REPLACE_' + name.toUpperCase());
  const url = origin + publicBase + template;
  const example = endpoint.path === '/points/latest' ? { point_ids: ['REPLACE_POINT_ID'] }
    : isHistoryPost(endpoint.path) ? {
      from: 'REPLACE_FROM_UTC', to: 'REPLACE_TO_UTC', limit: 100,
      series: [{ point_id: 'REPLACE_POINT_ID', mode: 'operational' }],
      ...(isAggregate(endpoint.path) ? { method: 'avg', bucket_ms: 60000 } : {}),
    } : null;
  const body = endpoint.method === 'POST' && example
    ? ' -H "Content-Type: application/json" --data ' + quoteShell(JSON.stringify(example))
    : '';
  return 'curl --fail-with-body -X ' + endpoint.method + ' -H "Authorization: Bearer $FACTORIX_API_KEY"' + body + ' ' + quoteShell(url);
}

export function modelLatestExample(modelId: string, origin: string) {
  if (!/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(modelId)) throw new Error('Invalid model ID');
  return curlExample({ method: 'GET', path: '/models/' + modelId + '/latest' }, origin);
}
