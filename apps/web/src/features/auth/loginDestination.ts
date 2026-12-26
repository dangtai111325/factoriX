// Only restore a local route saved by RequireAuth. The guest guard owns navigation.
export function loginDestination(from: unknown): string {
  const fallback = '/overview'
  if (typeof from !== 'string' || !from.startsWith('/') || /[\\\u0000-\u001f\u007f]/.test(from)) return fallback
  const path = from.split(/[?#]/, 1)[0]
  if (path.startsWith('//') || /(?:^|\/)(?:\.|%2e){1,2}(?:\/|$)/i.test(path)) return fallback
  if (/^\/(?:login|register|forgot-password|reset-password|setup)(?:\/|$)/i.test(path)) return fallback
  return from
}

export const AUDIT_HOME = '/administration/audit'

// Audit-only sessions must not mount the operational catalog, stream or search.
// Administrators also read audit events, but retain the normal console.
export function auditOnly(permissions: readonly string[] | undefined) {
  return permissions?.includes('audit.read') === true && !permissions.includes('metadata.read')
}

export function sessionDestination(permissions: readonly string[] | undefined, from?: unknown) {
  const requested = loginDestination(from)
  if (!auditOnly(permissions)) return requested
  return requested.split(/[?#]/, 1)[0] === AUDIT_HOME ? requested : AUDIT_HOME
}
