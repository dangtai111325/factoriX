export function canSaveHistoryViews(permissions: readonly string[] | undefined): boolean {
  return permissions?.includes('history.write') === true;
}
