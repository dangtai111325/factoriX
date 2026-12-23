// The API enforces permissions. The console must not invite edits it cannot save.
export function canWriteDashboard(permissions: readonly string[] | undefined, remote = false, kiosk = false): boolean {
  return !remote && !kiosk && !!permissions?.includes('dashboard.write');
}

const readActions = new Set(['open', 'export', 'exportRoles']);

export function dashboardActions<T extends { key: string }>(items: T[], writable: boolean): T[] {
  return writable ? items : items.filter(item => readActions.has(item.key));
}
