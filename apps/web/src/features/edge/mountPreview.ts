import type {
  AttachOrMoveMountRequest,
  EdgeMirrorResource,
  EdgeMountItem,
  MountPreviewRequest,
  MountPreviewResponse,
} from './types';

export interface MountDraft {
  parentId: string;
  /** Exact Edge origin_id of the selected mapped root; empty until an explicit root is selected. */
  rootId: string;
  alias: string;
}

export interface MappedRootOption {
  originId: string;
  centerId: string;
  name: string;
  code: string;
  typeKey: string;
  status: string;
  revision: number;
}

export interface CenterParentCandidate {
  id: string;
  name: string;
  code: string;
  mirrored?: boolean;
  readOnly?: boolean;
  read_only?: boolean;
  owner_kind?: string;
  origin_kind?: string;
  ownerKind?: string;
  originKind?: string;
}

const norm = (value: string | null | undefined) => (value ?? '').trim();

/** Root choices come only from the Edge's actual mapped resources; archived rows are not mountable. */
export function mappedRootOptions(resources: EdgeMirrorResource[] | null | undefined): MappedRootOption[] {
  const out: MappedRootOption[] = [];
  for (const r of resources ?? []) {
    const originId = norm(r?.origin_id);
    const centerId = norm(r?.center_id);
    if (!r || !originId || !centerId || String(r.status ?? '').trim().toUpperCase() === 'ARCHIVED') continue;
    out.push({
      originId,
      centerId,
      name: String(r.name ?? ''),
      code: String(r.code ?? ''),
      typeKey: String(r.type_key ?? ''),
      status: String(r.status ?? ''),
      revision: Number.isFinite(Number(r.revision)) ? Number(r.revision) : 0,
    });
  }
  return out;
}

/** Resolve a saved root ID (canonical origin ID or legacy center ID) to an exact current mapped root. */
export function findMappedRoot(
  savedRootId: string | null | undefined,
  resources: EdgeMirrorResource[] | null | undefined,
): MappedRootOption | undefined {
  const target = norm(savedRootId).toLowerCase();
  if (!target) return undefined;
  const options = mappedRootOptions(resources);
  return (
    options.find((r) => r.originId.toLowerCase() === target) ??
    options.find((r) => r.centerId.toLowerCase() === target)
  );
}

export function savedRootLabel(
  savedRootId: string | null | undefined,
  resources: EdgeMirrorResource[] | null | undefined,
): string {
  const raw = norm(savedRootId);
  if (!raw) return 'Whole Edge catalog';
  const found = findMappedRoot(raw, resources);
  return found ? `${found.name} (${found.code})` : raw;
}

export function draftFromMount(
  mount: EdgeMountItem | null | undefined,
  resources: EdgeMirrorResource[] | null | undefined,
  defaultParentId = '',
): MountDraft {
  if (!mount) return { parentId: norm(defaultParentId), rootId: '', alias: '' };
  return {
    parentId: norm(mount.center_parent_id),
    rootId: findMappedRoot(mount.origin_root_id, resources)?.originId ?? '',
    alias: mount.alias ?? '',
  };
}

/** Center parent choices must be Center-owned; mirrored Edge resources are read-only. */
export function centerParentChoices<T extends CenterParentCandidate>(resources: T[] | null | undefined): T[] {
  return (resources ?? []).filter(
    (r) =>
      Boolean(r && norm(r.id)) &&
      !r.mirrored &&
      !r.readOnly &&
      !r.read_only &&
      r.owner_kind !== 'EDGE_MIRROR' &&
      r.origin_kind !== 'EDGE' &&
      r.ownerKind !== 'EDGE_MIRROR' &&
      r.originKind !== 'EDGE',
  );
}

export function buildPreviewPayload(
  draft: MountDraft,
  resources: EdgeMirrorResource[] | null | undefined,
  catalogRevision: number | null | undefined,
): MountPreviewRequest | null {
  const option = findMappedRoot(draft.rootId, resources);
  if (!option || typeof catalogRevision !== 'number' || !Number.isInteger(catalogRevision) || catalogRevision < 0) {
    return null;
  }
  return { center_parent_id: norm(draft.parentId) || null, origin_root_id: option.originId, expected_catalog_revision: catalogRevision };
}

export function previewMatchesDraft(
  preview: MountPreviewResponse | null,
  draft: MountDraft,
  resources: EdgeMirrorResource[] | null | undefined,
): boolean {
  const option = findMappedRoot(draft.rootId, resources);
  if (!preview || preview.preview !== true || !option) return false;
  if (!preview.origin_root_id || preview.origin_root_id.toLowerCase() !== option.originId.toLowerCase()) return false;
  if (!preview.origin_root_center_id || preview.origin_root_center_id.toLowerCase() !== option.centerId.toLowerCase()) return false;
  if (norm(preview.center_parent_id).toLowerCase() !== norm(draft.parentId).toLowerCase()) return false;
  return Number.isInteger(preview.catalog_revision) && preview.catalog_revision >= 0;
}

export function buildAttachPayload(
  preview: MountPreviewResponse | null,
  alias: string,
  expectedVersion?: number | null,
): AttachOrMoveMountRequest | null {
  if (!preview || preview.preview !== true || !norm(preview.origin_root_id)) return null;
  if (!Number.isInteger(preview.catalog_revision) || preview.catalog_revision < 0) return null;
  const version =
    typeof expectedVersion === 'number' && Number.isInteger(expectedVersion) && expectedVersion >= 1 ? expectedVersion : null;
  return {
    center_parent_id: norm(preview.center_parent_id) || null,
    origin_root_id: norm(preview.origin_root_id),
    alias: alias.trim() || null,
    ...(version !== null ? { expected_version: version } : {}),
    expected_catalog_revision: preview.catalog_revision,
    expected_scope_revision: preview.scope_revision,
  };
}

function errorInfo(error: unknown): { status: number | null; code: string; message: string } {
  const obj = typeof error === 'object' && error !== null ? (error as Record<string, unknown>) : null;
  const status = typeof obj?.status === 'number' ? obj.status : null;
  const code = typeof obj?.code === 'string' ? obj.code.trim().toUpperCase() : '';
  const raw =
    error instanceof Error ? error.message : typeof error === 'string' ? error : typeof obj?.message === 'string' ? obj.message : '';
  return { status, code, message: raw.trim() };
}

export function mountErrorMessage(error: unknown, operation: 'preview' | 'save'): string {
  const { code, message } = errorInfo(error);
  switch (code) {
    case 'EXPECTED_REVISION':
      return operation === 'preview'
        ? 'Edge catalog changed since this page snapshot was loaded. Cancel, Refresh Edge, and preview again.'
        : 'Edge catalog changed after preview. Cancel, Refresh Edge, and preview again before saving.';
    case 'VERSION_CONFLICT':
      return 'Edge mount changed concurrently. Refresh the Edge and preview again.';
    case 'SCOPE_CONFLICT':
      return 'The selected mapped root is no longer accessible or is excluded from scope. Refresh the Edge and choose a mapped root.';
    case 'EDGE_REVOKED':
      return 'This Edge is revoked and cannot be mounted.';
    case 'PARENT_NOT_FOUND':
      return 'The selected Center parent was not found or is archived. Refresh the Edge and choose another parent.';
    case 'MIRROR_READ_ONLY':
      return 'Mirrored Edge resources cannot be used as a Center parent. Choose a Center-owned parent.';
    default:
      return message || (operation === 'preview' ? 'Could not preview the mount.' : 'Mount update failed.');
  }
}

export function invalidatesPreview(error: unknown): boolean {
  const { status, code } = errorInfo(error);
  return (
    status === 409 ||
    status === 404 ||
    ['EXPECTED_REVISION', 'VERSION_CONFLICT', 'SCOPE_CONFLICT', 'EDGE_REVOKED', 'PARENT_NOT_FOUND', 'MIRROR_READ_ONLY'].includes(code)
  );
}

/** On failed save keep the draft untouched; clear stale preview on conflict so a new preview is required. */
export function saveErrorState(error: unknown, preview: MountPreviewResponse | null) {
  return { error: mountErrorMessage(error, 'save'), preview: invalidatesPreview(error) ? null : preview };
}
