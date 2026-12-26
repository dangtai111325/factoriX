export function canWriteStorage(permissions: readonly string[] | undefined): boolean {
  return permissions?.includes('storage.write') === true;
}

export function storageActions<T extends { key: string }>(items: T[], writable: boolean): T[] {
  return writable ? items : items.filter(item => item.key === 'view' || item.key === 'hist');
}
