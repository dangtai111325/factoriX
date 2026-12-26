import { analysisSections, analysisTitle } from '../../pages/FutureModules/analysisNavigation';
import { alarmTabs } from '../../features/alarms/alarmNavigation';
import { integrationTabsFor } from '../../features/integrations/navigation';
import { reportTabs } from '../../features/reports/reportNavigation';

const ROUTE_BREADCRUMBS: Record<string, { group?: string; title: string }> = {
  '/overview': { title: 'Overview' },
  '/factory/structure': { group: 'Asset Model', title: 'Asset Hierarchy' },
  '/factory/graph': { group: 'Asset Model', title: 'Knowledge Graph' },
  '/assets/structure': { group: 'Asset Model', title: 'Asset Hierarchy' },
  '/assets/graph': { group: 'Asset Model', title: 'Knowledge Graph' },
  '/collector/connections': { group: 'Data Collector', title: 'Connections' },
  '/collector/signals': { group: 'Data Collector', title: 'Signals' },
  '/collector/add-data': { group: 'Data Collector', title: 'Add Data' },
  '/models': { title: 'Data Models' },
  '/dashboards': { title: 'Dashboard' },
  '/historian': { group: 'Historian & Storage', title: 'Storage Management' },
  '/historian/storage': { group: 'Historian & Storage', title: 'Storage Management' },
  '/historian/historian': { group: 'Historian & Storage', title: 'Historian' },
  '/edge/connection': { group: 'Edge', title: 'Center Connection' },
  '/edge/instances': { group: 'Edge', title: 'Edge Instances' },
  '/edge/sync': { group: 'Edge', title: 'Synchronization' },
  '/alarms/history': { group: 'Alarms & Events', title: 'Alarm History' },
  '/alarms': { group: 'Operation', title: 'Alarms & Events' },
  '/analytics': { title: analysisTitle },
  '/reports': { title: 'Reports' },
  '/reports/library': { group: 'Reports', title: 'Report Library' },
  '/reports/generated': { group: 'Reports', title: 'Generated Reports' },
  '/reports/schedules': { group: 'Reports', title: 'Schedules' },
  '/administration/health': { group: 'Administration', title: 'System Health' },
  '/administration/settings': { group: 'Administration', title: 'System Settings' },
  '/administration/users': { group: 'Administration', title: 'Users & Roles' },
  '/administration/audit': { group: 'Administration', title: 'Audit Log' },
  '/administration/software-updates': { group: 'Administration', title: 'Software Updates' },
  '/administration': { group: 'Administration', title: 'Administration' },
};

// Breadcrumbs describe routes even when a user's permissions hide their navigation.
for (const [group, tabs] of [
  [analysisTitle, analysisSections],
  ['Alarms & Events', alarmTabs],
  ['Integrations', integrationTabsFor(['outputs.manage', 'deliveries.read'])],
  ['Reports', reportTabs(['reports.read', 'reports.schedule'])],
] as const) {
  for (const tab of tabs) ROUTE_BREADCRUMBS[tab.path] = { group, title: tab.label };
}
ROUTE_BREADCRUMBS['/integrations'] = { title: 'Integrations' };

export function routeBreadcrumb(path: string): { group?: string; title: string } {
  const matched = ROUTE_BREADCRUMBS[path];
  if (matched) return matched;
  if (path.startsWith('/factory/structure') || path.startsWith('/assets/structure')) return { group: 'Asset Model', title: 'Asset Hierarchy' };
  if (path.startsWith('/factory/graph') || path.startsWith('/assets/graph')) return { group: 'Asset Model', title: 'Knowledge Graph' };
  if (path.startsWith('/factory/') || path.startsWith('/assets/')) return { group: 'Asset Model', title: 'Asset Hierarchy' };
  if (path.startsWith('/edge/instances')) return { group: 'Edge', title: 'Edge Instances' };
  if (path.startsWith('/edge/sync')) return { group: 'Edge', title: 'Synchronization' };
  if (path.startsWith('/edge/connection')) return { group: 'Edge', title: 'Center Connection' };
  if (path.startsWith('/collector/signals')) return { group: 'Data Collector', title: 'Signals' };
  if (path.startsWith('/collector/connections')) return { group: 'Data Collector', title: 'Connections' };
  if (path.startsWith('/models')) return { title: 'Data Models' };
  if (path.startsWith('/dashboards/') && path.endsWith('/edit')) return { group: 'Dashboard', title: 'Studio' };
  if (path.startsWith('/dashboards/')) return { group: 'Dashboard', title: 'View' };
  if (path.startsWith('/historian/storage')) return { group: 'Historian & Storage', title: 'Storage Management' };
  if (path.startsWith('/historian')) return { group: 'Historian & Storage', title: 'Historian' };
  if (path.startsWith('/administration/')) return { group: 'Administration', title: 'Administration' };
  return { title: 'FactoriX' };
}
