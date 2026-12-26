export const integrationTabs = [
  { path: '/integrations/explorer', label: 'API Explorer' },
  { path: '/integrations/applications', label: 'Applications' },
] as const;

export function canAccessIntegrations(role: unknown): boolean {
  return typeof role === 'string' && role.trim().toUpperCase() === 'ADMINISTRATOR';
}

export function integrationTabsFor(capabilities: string[]) {
  return [
    ...integrationTabs,
    ...(capabilities.includes('outputs.manage') ? [{ path: '/integrations/outputs', label: 'Outputs' }] : []),
    ...(capabilities.includes('deliveries.read') ? [{ path: '/integrations/deliveries', label: 'Delivery Monitor' }] : []),
  ];
}

export function integrationRouteCapability(path: string) {
  if (path === '/integrations/outputs') return 'outputs.manage';
  if (path === '/integrations/deliveries') return 'deliveries.read';
  return null;
}
