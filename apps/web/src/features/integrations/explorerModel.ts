export const publicBase = '/api/integration/v1';
const aggregatePaths = ['/history/aggregate', '/history/aggregate/details'];
export const isAggregate = (path: string) => aggregatePaths.includes(path);
export const isHistoryPost = (path: string) => path === '/history/query' || isAggregate(path);
const readablePosts = new Set(['/points/latest', '/history/query', ...aggregatePaths]);

export type Parameter = { name: string; in: string; required?: boolean; description?: string; schema?: { type?: string; default?: unknown; enum?: unknown[] }; $ref?: string };
export type Operation = { summary?: string; description?: string; parameters?: Parameter[]; requestBody?: unknown };
export type Schema = { paths: Record<string, Record<string, Operation | Parameter[]>>; components?: { parameters?: Record<string, Parameter> } };
export type Endpoint = { key: string; method: 'GET' | 'POST'; path: string; operation: Operation; parameters: Parameter[] };

export function endpoints(schema: Schema): Endpoint[] {
  const result: Endpoint[] = [];
  for (const [fullPath, item] of Object.entries(schema.paths || {})) {
    const path = fullPath.startsWith(publicBase + '/') ? fullPath.slice(publicBase.length) : fullPath;
    // Accept a schema rooted at the public base or at its relative paths only.
    if (!['/info', '/capabilities', '/openapi.json', '/origins', '/asset-types', '/assets/{asset_id}/relations', '/assets/{asset_id}/points', '/signals', '/signals/{signal_id}', '/points/{point_id}/history', '/points/{point_id}/history/availability', ...aggregatePaths, '/origins', '/assets', '/assets/{asset_id}', '/assets/{asset_id}/children', '/assets/{asset_id}/ancestors', '/models', '/models/{model_id}', '/models/{model_id}/fields', '/models/{model_id}/schema', '/models/{model_id}/latest', '/dashboards', '/dashboards/{dashboard_id}', '/dashboards/{dashboard_id}/sources', '/system/health', '/system/statistics', '/system/storage', '/points', '/search', '/points/{point_id}', '/points/{point_id}/latest', '/points/latest', '/history/query', '/reports', '/reports/{run_id}', '/alarms/active', '/alarms/history'].includes(path)) continue;
    for (const method of ['GET', 'POST'] as const) {
      const operation = item[method.toLowerCase()] as Operation | undefined;
      if (!operation || (method === 'POST' && !readablePosts.has(path)) ||
          (method === 'GET' && readablePosts.has(path))) continue;
      const inherited = Array.isArray(item.parameters) ? item.parameters : [];
      const parameters = [...inherited, ...(operation.parameters || [])].map(param => {
        if (!param.$ref) return param;
        const name = param.$ref.split('/').pop() || '';
        return schema.components?.parameters?.[name] || param;
      }).filter(param => param.name && ['path', 'query'].includes(param.in));
      result.push({ key: method + ' ' + path, method, path, operation, parameters });
    }
  }
  return result.sort((a, b) => a.path.localeCompare(b.path) || a.method.localeCompare(b.method));
}

export function resolvePath(template: string, values: Record<string, string>) {
  return template.replace(/\{([^}]+)\}/g, (_, name: string) => {
    const value = values[name]?.trim();
    if (!value || value === '.' || value === '..' || /[\/\\?#]/.test(value)) throw new Error('Enter a valid ' + name + '.');
    return encodeURIComponent(value);
  });
}

export function quoteShell(value: string) {
  return "'" + value.replace(/'/g, "'\\''") + "'";
}


export function endpointGroup(path: string): string {
  const root = path.split('/')[1];
  if (root === 'assets') return 'Assets';
  if (root === 'points' || root === 'signals' || root === 'history') return 'Data points';
  if (root === 'system') return 'Monitoring';
  if (root === 'origins') return 'Origins';
  if (root === 'models') return 'Models';
  if (root === 'dashboards') return 'Dashboards';
  if (root === 'alarms') return 'Alarms';
  if (root === 'reports') return 'Reports';
  return 'System';
}

export function endpointPermitted(path: string, capabilities: string[]): boolean {
  const has = (permission: string) => capabilities.includes(permission);
  if (path.startsWith('/reports')) return has('reports.read') && !path.endsWith('/download');
  if (path.startsWith('/alarms')) return has('alarms.read');
  if (path.startsWith('/history/') || path.includes('/history')) return has('history.read');
  if (path.startsWith('/models')) return has('models.read') && (!path.endsWith('/latest') || has('values.read'));
  if (path.startsWith('/dashboards')) return has('dashboards.read') && has('signals.read');
  if (path.startsWith('/system/')) return ['assets.read', 'signals.read', 'monitoring.read'].every(has) &&
    (path !== '/system/health' || has('values.read')) && (path !== '/system/storage' || has('history.read'));
  if (path === '/assets/{asset_id}/points') return has('assets.read') && has('signals.read');
  if (path.startsWith('/assets') || path === '/origins' || path === '/asset-types') return has('assets.read');
  if (path.startsWith('/signals') || path === '/search') return has('signals.read');
  if (path.startsWith('/points')) return has(path.endsWith('/latest') ? 'values.read' : 'signals.read');
  return true;
}
