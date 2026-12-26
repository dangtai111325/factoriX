import { quoteShell, type Endpoint, publicBase } from './explorerModel';

// Only known contract fields are included. Arbitrary values, identifiers and free text are removed.
const fields = new Set([
  'items', 'next_cursor', 'id', 'origin_id', 'source_type', 'source_id', 'field_id', 'code', 'name',
  'asset_id', 'data_type', 'unit', 'expected_interval_ms', 'schema_revision', 'capabilities',
  'latest', 'history', 'history_modes', 'point_id', 'sample_id', 'epoch', 'version', 'evaluation_id',
  'value', 'quality', 'freshness', 'source_time', 'acquired_at', 'last_change_at', 'committed_at',
  'served_at', 'age_basis', 'age_ms', 'usable', 'reason', 'status', 'role', 'limits', 'write',
  'page_default', 'page_max', 'latest_batch_max', 'series', 'points', 'mode', 'fidelity',
  'timestamp', 'gaps', 'good_count', 'from', 'to', 'limit', 'next_cursor',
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
  const template = endpoint.path.replace(/\{[^}]+\}/g, 'REPLACE_POINT_ID');
  const url = origin + publicBase + template;
  const example = endpoint.path === '/points/latest' ? { point_ids: ['REPLACE_POINT_ID'] }
    : endpoint.path === '/history/query' ? {
      from: 'REPLACE_FROM_UTC', to: 'REPLACE_TO_UTC', limit: 100,
      series: [{ point_id: 'REPLACE_POINT_ID', mode: 'operational' }],
    } : null;
  const body = endpoint.method === 'POST' && example
    ? ' -H "Content-Type: application/json" --data ' + quoteShell(JSON.stringify(example))
    : '';
  return 'curl --fail-with-body -X ' + endpoint.method + ' -H "Authorization: Bearer $FACTORIX_API_KEY"' + body + ' ' + quoteShell(url);
}
