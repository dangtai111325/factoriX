export const integrationTabs = [
  { path: '/integrations/explorer', label: 'API Explorer' },
  { path: '/integrations/applications', label: 'Applications' },
] as const;

export function canAccessIntegrations(role: unknown): boolean {
  return typeof role === 'string' && role.trim().toUpperCase() === 'ADMINISTRATOR';
}
