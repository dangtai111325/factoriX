export function reportTabs(capabilities: readonly string[]) {
  if (!capabilities.includes('reports.read')) return [];
  return [
    { path: '/reports/library', label: 'Report Library' },
    { path: '/reports/generated', label: 'Generated Reports' },
    ...(capabilities.includes('reports.schedule') ? [{ path: '/reports/schedules', label: 'Schedules' }] : []),
  ];
}

export function canOpenReportSchedules(capabilities: readonly string[]) {
  return capabilities.includes('reports.read') && capabilities.includes('reports.schedule');
}
