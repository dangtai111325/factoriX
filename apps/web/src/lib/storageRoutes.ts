/** Accept a decoded storage ID from the API or the router, never a pathname. */
export function storageObjectPath(objectId: string): string {
  return `/historian/storage/object/${encodeURIComponent(objectId)}`;
}

export function legacyCatalogTarget(id: string | undefined, { search, hash }: Pick<Location, 'search' | 'hash'>) {
  return { pathname: id ? storageObjectPath(id) : '/historian/storage', search, hash };
}
