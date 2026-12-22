// Only restore a local route saved by RequireAuth. The guest guard owns navigation.
export function loginDestination(from: unknown): string {
  const fallback = '/overview'
  if (typeof from !== 'string' || !from.startsWith('/') || /[\\\u0000-\u001f\u007f]/.test(from)) return fallback
  const path = from.split(/[?#]/, 1)[0]
  if (path.startsWith('//') || /(?:^|\/)(?:\.|%2e){1,2}(?:\/|$)/i.test(path)) return fallback
  if (/^\/(?:login|register|forgot-password|reset-password|setup)(?:\/|$)/i.test(path)) return fallback
  return from
}
