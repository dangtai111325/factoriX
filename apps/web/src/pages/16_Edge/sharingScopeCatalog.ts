import type { ExportScope } from '../../features/edge';
import { resourcePaths, signalLabel, sourceMatches, type ResourceRow, type SignalRow, type SourceOption } from './syncCatalog';
import { readPages } from './syncPages';

type LocalFlags = { mirrored?: boolean; read_only?: boolean; owner_kind?: string };
type Resource = ResourceRow & LocalFlags & { path_code?: string };
type Signal = SignalRow & LocalFlags & { path_code?: string; resource_code?: string; resource_name?: string };

export type SharingOption = SourceOption & { pathCode?: string };
export type SharingCatalog = { resources: SharingOption[]; signals: SharingOption[] };
export type DenyKey = 'denied_resource_ids' | 'denied_signal_ids';

export const SHARING_PAGE_SIZE = 12;

function localRows<T extends LocalFlags & { id: string; status?: string }>(rows: T[]): T[] {
  const unique = new Map<string, T>();
  for (const row of rows) {
    if (!row.id || row.mirrored || row.read_only || row.owner_kind === 'EDGE_MIRROR' || row.status === 'ARCHIVED') continue;
    unique.set(row.id, row);
  }
  return [...unique.values()];
}

export function buildSharingCatalog(resourceRows: Resource[], signalRows: Signal[]): SharingCatalog {
  const resources = localRows(resourceRows);
  const paths = resourcePaths(resources);
  const byId = new Map(resources.map((row) => [row.id, row]));
  const signals = localRows(signalRows);
  const ordered = (rows: SharingOption[]) => rows.sort((a, b) => a.label.localeCompare(b.label) || a.id.localeCompare(b.id));
  return {
    resources: ordered(resources.map((row) => ({
      id: row.id, label: paths.get(row.id) || row.name || row.code, pathCode: row.path_code,
    }))),
    signals: ordered(signals.map((row) => {
      // The authorized signal endpoint may include a signal whose resource is absent from the
      // resource list. Use the path information on that signal without inventing an ancestor.
      const fallbackPath = [row.resource_name, row.resource_code].filter(Boolean).join(' · ') || row.path_code;
      const sourcePaths = !paths.has(row.resource_id) && fallbackPath
        ? new Map([[row.resource_id, fallbackPath]]) : paths;
      return {
        id: row.id,
        label: signalLabel(sourcePaths, row),
        pathCode: row.path_code || byId.get(row.resource_id)?.path_code,
      };
    })),
  };
}

export async function loadSharingCatalog(signal?: AbortSignal): Promise<SharingCatalog> {
  const [resources, signals] = await Promise.all([
    readPages<Resource>('/api/v1/resources?view=all&limit=200', signal),
    readPages<Signal>('/api/v1/signals?limit=500', signal),
  ]);
  return buildSharingCatalog(resources, signals);
}

export function sharingPage(
  options: SharingOption[], query: string, selected: ReadonlySet<string>, deniedOnly: boolean, page: number,
) {
  const matches = options.filter((option) => (!deniedOnly || selected.has(option.id))
    && sourceMatches({ ...option, label: [option.label, option.pathCode].filter(Boolean).join(' ') }, query));
  const pageCount = Math.max(1, Math.ceil(matches.length / SHARING_PAGE_SIZE));
  const pageIndex = Math.max(0, Math.min(page, pageCount - 1));
  const start = pageIndex * SHARING_PAGE_SIZE;
  return {
    rows: matches.slice(start, start + SHARING_PAGE_SIZE),
    matched: matches.length,
    first: matches.length ? start + 1 : 0,
    last: Math.min(start + SHARING_PAGE_SIZE, matches.length),
    pageIndex, pageCount,
  };
}

/** Change exactly the chosen deny; all other policy fields and unavailable IDs survive. */
export function toggleDeny(scope: ExportScope, key: DenyKey, id: string): ExportScope {
  const before = scope[key];
  return { ...scope, [key]: before.includes(id) ? before.filter((value) => value !== id) : [...before, id] };
}

