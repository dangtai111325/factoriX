export const publicBase = '/api/integration/v1';
const readablePosts = new Set(['/points/latest', '/history/query']);

export type Parameter = { name: string; in: string; required?: boolean; description?: string; schema?: { type?: string; default?: unknown; enum?: unknown[] }; $ref?: string };
export type Operation = { summary?: string; description?: string; parameters?: Parameter[]; requestBody?: unknown };
export type Schema = { paths: Record<string, Record<string, Operation | Parameter[]>>; components?: { parameters?: Record<string, Parameter> } };
export type Endpoint = { key: string; method: 'GET' | 'POST'; path: string; operation: Operation; parameters: Parameter[] };

export function endpoints(schema: Schema): Endpoint[] {
  const result: Endpoint[] = [];
  for (const [fullPath, item] of Object.entries(schema.paths || {})) {
    const path = fullPath.startsWith(publicBase + '/') ? fullPath.slice(publicBase.length) : fullPath;
    // Accept a schema rooted at the public base or at its relative paths only.
    if (!['/info', '/capabilities', '/origins', '/assets', '/assets/{asset_id}', '/assets/{asset_id}/children', '/assets/{asset_id}/ancestors', '/points', '/search', '/points/{point_id}', '/points/{point_id}/latest', '/points/latest', '/history/query'].includes(path)) continue;
    for (const method of ['GET', 'POST'] as const) {
      const operation = item[method.toLowerCase()] as Operation | undefined;
      if (!operation || (method === 'POST' && !readablePosts.has(path)) ||
          (method === 'GET' && ['/points/latest', '/history/query'].includes(path))) continue;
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
  if (root === 'points' || root === 'history') return 'Data points';
  if (root === 'models') return 'Models';
  if (root === 'dashboards') return 'Dashboards';
  if (root === 'alarms') return 'Alarms';
  if (root === 'reports') return 'Reports';
  return 'System';
}
