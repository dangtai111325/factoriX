import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildAttachPayload,
  buildPreviewPayload,
  centerParentChoices,
  draftFromMount,
  findMappedRoot,
  mappedRootOptions,
  mountErrorMessage,
  previewMatchesDraft,
  saveErrorState,
  savedRootLabel,
} from '../src/features/edge/mountPreview';
import { attachOrMoveMount, previewFactoryMount } from '../src/features/edge/api';
import type { EdgeMirrorResource, EdgeMountItem, MountPreviewResponse } from '../src/features/edge/types';
import type { ResourceNode } from '../src/types';

const PARENT = '550e8400-e29b-41d4-a716-446655440010';
const MIRRORED_PARENT = '550e8400-e29b-41d4-a716-446655440099';
const ROOT_ORIGIN = '550e8400-e29b-41d4-a716-446655440001';
const ROOT_CENTER = '550e8400-e29b-41d4-a716-446655440011';
const CHILD_ORIGIN = '550e8400-e29b-41d4-a716-446655440002';
const CHILD_CENTER = '550e8400-e29b-41d4-a716-446655440012';
const ARCHIVED_ORIGIN = '550e8400-e29b-41d4-a716-446655440003';
const ARCHIVED_CENTER = '550e8400-e29b-41d4-a716-446655440013';

const resources: EdgeMirrorResource[] = [
  { center_id: ROOT_CENTER, origin_id: ROOT_ORIGIN, mapped_parent_id: null, type_key: 'site', code: 'BASE', name: 'Cơ sở mẫu', status: 'ACTIVE', revision: 4 },
  { center_id: CHILD_CENTER, origin_id: CHILD_ORIGIN, mapped_parent_id: ROOT_CENTER, type_key: 'line', code: 'BASE-L1', name: 'Primary line', status: 'ACTIVE', revision: 2 },
  { center_id: ARCHIVED_CENTER, origin_id: ARCHIVED_ORIGIN, mapped_parent_id: null, type_key: 'line', code: 'BASE-OLD', name: 'Archived line', status: 'ARCHIVED', revision: 1 },
];
const centerResources: ResourceNode[] = [
  { id: PARENT, name: 'Cơ sở mẫu Center', code: 'CEN-BASE', type: 'site', status: 'running' },
  { id: MIRRORED_PARENT, name: 'Mirrored Edge Plant', code: 'MIR-ROOT', type: 'plant', status: 'running', mirrored: true, readOnly: true },
];
const mount = (over: Partial<EdgeMountItem> = {}): EdgeMountItem => ({
  id: 'mount-1',
  fleet_installation_id: 'edge-peer',
  origin_installation_id: 'origin-install-1',
  edge_label: 'Edge Peer',
  link_status: 'ONLINE',
  origin_root_id: ROOT_ORIGIN,
  origin_root_name: 'Cơ sở mẫu',
  center_parent_id: PARENT,
  center_parent_name: 'Cơ sở mẫu Center',
  alias: 'Cơ sở mẫu mirror',
  status: 'ACTIVE',
  version: 4,
  updated_at: '2026-12-18T00:00:00Z',
  ...over,
});
const preview = (over: Partial<MountPreviewResponse> = {}): MountPreviewResponse => ({
  preview: true,
  fleet_installation_id: 'edge-peer',
  origin_installation_id: 'origin-install-1',
  origin_root_id: ROOT_ORIGIN,
  origin_root_center_id: ROOT_CENTER,
  center_parent_id: PARENT,
  catalog_revision: 7,
  scope_revision: 3,
  origin_resource_count: 2,
  projected_resource_count: 2,
  resources: [
    { id: ROOT_CENTER, origin_id: ROOT_ORIGIN, parent_id: PARENT, type_key: 'site', code: 'BASE', name: 'Cơ sở mẫu', status: 'ACTIVE', path_code: 'ENTERPRISE/BASE', is_mount_root: true },
    { id: CHILD_CENTER, origin_id: CHILD_ORIGIN, parent_id: ROOT_CENTER, type_key: 'line', code: 'BASE-L1', name: 'Primary line', status: 'ACTIVE', path_code: 'ENTERPRISE/BASE/BASE-L1' },
  ],
  ...over,
});

test('mapped roots use exact IDs; draft keeps prior mount and default parent only without a mount', () => {
  assert.deepEqual(mappedRootOptions(resources).map((r) => [r.originId, r.centerId]), [[ROOT_ORIGIN, ROOT_CENTER], [CHILD_ORIGIN, CHILD_CENTER]]);
  assert.equal(findMappedRoot(ROOT_CENTER, resources)?.originId, ROOT_ORIGIN);
  assert.equal(findMappedRoot('Cơ sở mẫu', resources), undefined);
  assert.equal(findMappedRoot(ARCHIVED_CENTER, resources), undefined);
  assert.equal(savedRootLabel(null, resources), 'Whole Edge catalog');
  assert.equal(savedRootLabel('unknown-root-id', resources), 'unknown-root-id');
  assert.deepEqual(draftFromMount(null, resources, PARENT), { parentId: PARENT, rootId: '', alias: '' });
  assert.deepEqual(draftFromMount(mount({ center_parent_id: null, origin_root_id: ROOT_CENTER, alias: null }), resources, PARENT), { parentId: '', rootId: ROOT_ORIGIN, alias: '' });
  assert.deepEqual(centerParentChoices(centerResources).map((r) => r.id), [PARENT]);
});

test('preview request uses exact mapped root and page snapshot revision', () => {
  const draft = draftFromMount(mount(), resources);
  assert.deepEqual(buildPreviewPayload(draft, resources, 7), { center_parent_id: PARENT, origin_root_id: ROOT_ORIGIN, expected_catalog_revision: 7 });
  assert.equal(buildPreviewPayload({ ...draft, rootId: '' }, resources, 7), null);
  assert.equal(buildPreviewPayload(draft, resources, -1), null);
  assert.equal(buildPreviewPayload(draft, resources, null), null);
  assert.equal(previewMatchesDraft(preview(), draft, resources), true);
  assert.equal(previewMatchesDraft(preview({ origin_root_id: CHILD_ORIGIN }), draft, resources), false);
  assert.equal(previewMatchesDraft(preview({ origin_root_center_id: null }), draft, resources), false);
  assert.equal(previewMatchesDraft(preview({ center_parent_id: null }), draft, resources), false);
});

test('attach payload sends preview canonical IDs, snapshot revision, and existing mount expected_version', () => {
  assert.deepEqual(buildAttachPayload(preview(), '  Cơ sở mẫu mirror  ', 4), {
    center_parent_id: PARENT,
    origin_root_id: ROOT_ORIGIN,
    alias: 'Cơ sở mẫu mirror',
    expected_version: 4,
    expected_catalog_revision: 7,
    expected_scope_revision: 3,
  });
  const noVersion = buildAttachPayload(preview(), '   ', null);
  assert.ok(noVersion);
  assert.equal(noVersion.alias, null);
  assert.equal('expected_version' in noVersion, false);
  assert.equal('expected_version' in buildAttachPayload(preview(), 'x', undefined)!, false);
  assert.equal('expected_version' in buildAttachPayload(preview(), 'x', 0)!, false);
  assert.equal(buildAttachPayload(preview({ origin_root_id: null }), 'x', 4), null);
  assert.equal(buildAttachPayload(preview({ catalog_revision: -1 }), 'x', 4), null);
});

test('save errors clear stale preview on conflict and keep the draft untouched on generic failures', () => {
  const current = preview();
  const stale = saveErrorState({ status: 409, code: 'EXPECTED_REVISION' }, current);
  assert.match(stale.error, /changed after preview/i);
  assert.equal(stale.preview, null);
  assert.equal(saveErrorState({ status: 404, code: 'PARENT_NOT_FOUND' }, current).preview, null);
  const generic = saveErrorState(new Error('boom'), current);
  assert.equal(generic.error, 'boom');
  assert.equal(generic.preview, current);
  assert.match(mountErrorMessage({ status: 409, code: 'SCOPE_CONFLICT' }, 'preview'), /mapped root/i);
  assert.match(mountErrorMessage({ status: 409, code: 'EDGE_REVOKED' }, 'save'), /revoked/i);
  assert.match(mountErrorMessage({ status: 403, code: 'MIRROR_READ_ONLY' }, 'preview'), /Center-owned/i);
});

test('API client posts preview and attach with exact snapshot revision and expected_version', async () => {
  const calls: Array<{ url: string; init: RequestInit }> = [];
  const originalFetch = globalThis.fetch;
  const originalDocument = (globalThis as { document?: unknown }).document;
  (globalThis as { document?: unknown }).document = { cookie: '' };
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init: init ?? {} });
    return { status: 200, ok: true, statusText: 'OK', json: async () => ({ preview: true, origin_root_id: ROOT_ORIGIN, catalog_revision: 7, resources: [] }) } as Response;
  }) as typeof fetch;
  try {
    await previewFactoryMount('edge/1', { center_parent_id: PARENT, origin_root_id: ROOT_ORIGIN, expected_catalog_revision: 7 });
    await attachOrMoveMount('edge/1', { center_parent_id: PARENT, origin_root_id: ROOT_ORIGIN, alias: 'moved', expected_version: 4, expected_catalog_revision: 7 });
    assert.equal(calls.length, 2);
    assert.equal(calls[0].url, '/api/v1/fleet/edges/edge%2F1/mount/preview');
    assert.equal(calls[0].init.method, 'POST');
    assert.deepEqual(JSON.parse(String(calls[0].init.body)), { center_parent_id: PARENT, origin_root_id: ROOT_ORIGIN, expected_catalog_revision: 7 });
    assert.equal(calls[1].url, '/api/v1/fleet/edges/edge%2F1/mount');
    assert.deepEqual(JSON.parse(String(calls[1].init.body)), { center_parent_id: PARENT, origin_root_id: ROOT_ORIGIN, alias: 'moved', expected_version: 4, expected_catalog_revision: 7 });
  } finally {
    globalThis.fetch = originalFetch;
    if (originalDocument === undefined) Reflect.deleteProperty(globalThis, 'document');
    else (globalThis as { document?: unknown }).document = originalDocument;
  }
});
