import React, { useEffect, useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { notifyCatalogChanged } from '../../lib/catalogSync';
import { Button } from '../../components/common/Button';
import { ModalPortal } from '../../components/modals/ModalPortal';
import type { ResourceNode } from '../../types';
import { attachOrMoveMount, getFleetEdgeMirrors, listMounts, previewFactoryMount } from './api';
import type { EdgeMirrorResource, EdgeMountItem, MountPreviewResponse } from './types';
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
  type MountDraft,
} from './mountPreview';

export interface EdgeMountPreviewProps {
  edgeId: string;
  centerResources: ResourceNode[];
  onClose: () => void;
  onSaved?: () => void | Promise<void>;
  /** Render inside an existing dialog (no portal/panel) instead of opening a modal. */
  inline?: boolean;
  title?: string;
  cancelLabel?: string;
  submitLabel?: string;
  defaultParentId?: string;
}

export const EdgeMountPreview: React.FC<EdgeMountPreviewProps> = ({
  edgeId, centerResources, onClose, onSaved, inline = false,
  title = 'Attach or Move Edge Mount', cancelLabel = 'Cancel', submitLabel = 'Save mount', defaultParentId = '',
}) => {
  const [resources, setResources] = useState<EdgeMirrorResource[]>([]);
  const [catalogRevision, setCatalogRevision] = useState<number | null>(null);
  const [existingMount, setExistingMount] = useState<EdgeMountItem | null>(null);
  const [draft, setDraft] = useState<MountDraft>({ parentId: '', rootId: '', alias: '' });
  const [preview, setPreview] = useState<MountPreviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const previewSeq = useRef(0);

  useEffect(() => {
    let cancelled = false;
    previewSeq.current += 1;
    setLoading(true); setLoadError(null); setError(null); setPreview(null);
    setPreviewing(false); setSaving(false);
    Promise.all([getFleetEdgeMirrors(edgeId), listMounts()])
      .then(([mirrors, mounts]) => {
        if (cancelled) return;
        const nextResources = mirrors.resources ?? [];
        const mount = mounts.items.find((item) => item.fleet_installation_id.toLowerCase() === edgeId.toLowerCase()) ?? null;
        setResources(nextResources);
        setCatalogRevision(mirrors.catalog_revision);
        setExistingMount(mount);
        setDraft(draftFromMount(mount, nextResources, defaultParentId));
      })
      .catch((err: unknown) => {
        if (!cancelled) setLoadError(err instanceof Error ? err.message : 'Could not load mapped resources and mount state.');
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [edgeId, defaultParentId, reloadKey]);

  const roots = mappedRootOptions(resources);
  const selectedRoot = findMappedRoot(draft.rootId, resources);
  const parents = centerParentChoices(centerResources);
  const savedRootMissing = !!existingMount?.origin_root_id && !findMappedRoot(existingMount.origin_root_id, resources);
  const savedParent = existingMount?.center_parent_id ? centerResources.find((r) => r.id === existingMount.center_parent_id) : undefined;
  const savedParentText = existingMount?.center_parent_id
    ? (savedParent ? `${savedParent.name} (${savedParent.code})` : existingMount.center_parent_id)
    : 'Virtual enterprise root';
  const canPreview = !loading && !previewing && !saving && buildPreviewPayload(draft, resources, catalogRevision) !== null;
  const canSave = !loading && !previewing && !saving &&
    previewMatchesDraft(preview, draft, resources) &&
    buildAttachPayload(preview, draft.alias, existingMount?.version ?? null) !== null;
  const previewReady = Boolean(preview && previewMatchesDraft(preview, draft, resources));

  const editTarget = (patch: Partial<Pick<MountDraft, 'parentId' | 'rootId'>>) => {
    previewSeq.current += 1;
    setDraft((prev) => ({ ...prev, ...patch }));
    setPreview(null); setPreviewing(false); setError(null);
  };

  const handlePreview = async () => {
    const payload = buildPreviewPayload(draft, resources, catalogRevision);
    if (!payload) { setError('Select an exact mapped Edge root before previewing.'); return; }
    const seq = ++previewSeq.current;
    setPreview(null); setPreviewing(true); setError(null);
    try {
      const result = await previewFactoryMount(edgeId, payload);
      if (seq !== previewSeq.current) return;
      if (!previewMatchesDraft(result, draft, resources)) {
        setError('Preview response did not match the selected mapped root or parent. Refresh the Edge and try again.');
        return;
      }
      setPreview(result);
    } catch (err) {
      if (seq === previewSeq.current) setError(mountErrorMessage(err, 'preview'));
    } finally {
      if (seq === previewSeq.current) setPreviewing(false);
    }
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!previewMatchesDraft(preview, draft, resources)) {
      setError(preview
        ? 'Preview does not match the selected parent and root. Run Preview again before saving.'
        : 'Preview the current parent and mapped root before saving.');
      return;
    }
    const payload = buildAttachPayload(preview, draft.alias, existingMount?.version ?? null);
    if (!payload) {
      setError('Preview is missing an exact mapped root or catalog revision. Run Preview again.');
      return;
    }
    setSaving(true); setError(null);
    try {
      await attachOrMoveMount(edgeId, payload);
    } catch (err) {
      const next = saveErrorState(err, preview);
      setPreview(next.preview); setError(next.error); setSaving(false);
      return;
    }
    setSaving(false);
    notifyCatalogChanged('resources', 'signals');
    onClose();
    try { await onSaved?.(); } catch { /* caller owns refresh errors */ }
  };

  const handleCancel = () => {
    previewSeq.current += 1;
    onClose();
  };

  const cancelButton = (
    <Button variant="secondary" type="button" onClick={handleCancel} disabled={saving}>{cancelLabel}</Button>
  );

  const body = loading ? (
    <div className="flex items-center justify-between gap-2 text-[12px] text-[#657794]">
      <span className="inline-flex items-center gap-2"><Loader2 className="w-3.5 h-3.5 animate-spin" /> Loading mapped resources and saved mount…</span>
      {cancelButton}
    </div>
  ) : loadError ? (
    <div className="space-y-3">
      <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12px] text-red-700">{loadError}</div>
      <div className="flex justify-end gap-2">
        {cancelButton}
        <Button variant="secondary" type="button" onClick={() => setReloadKey((n) => n + 1)}>Retry</Button>
      </div>
    </div>
  ) : (
    <form onSubmit={(e) => void handleSave(e)} className="space-y-3">
      {existingMount && (
        <p className="text-[12px] text-[#657794]">
          Saved mount: <span className="text-[#334568]">{savedParentText}</span> ·{' '}
          <span className="text-[#334568]">{savedRootLabel(existingMount.origin_root_id, resources)}</span>
          {existingMount.alias ? <> · alias <span className="text-[#334568]">“{existingMount.alias}”</span></> : null}
        </p>
      )}
      <div>
        <label className="block text-[12px] font-semibold text-[#334568] mb-1">Center Parent Resource</label>
        <select value={draft.parentId} onChange={(e) => editTarget({ parentId: e.target.value })} className="fx-input w-full" disabled={saving}>
          <option value="">Virtual enterprise root</option>
          {draft.parentId && !parents.some((r) => r.id === draft.parentId) && <option value={draft.parentId}>{draft.parentId}</option>}
          {parents.map((r) => <option key={r.id} value={r.id}>{r.name} ({r.code})</option>)}
        </select>
      </div>
      <div>
        <label className="block text-[12px] font-semibold text-[#334568] mb-1">Mapped Edge Root</label>
        <select value={draft.rootId} onChange={(e) => editTarget({ rootId: e.target.value })} className="fx-input w-full" disabled={saving || roots.length === 0} required>
          <option value="">{roots.length ? 'Select an exact mapped Edge root…' : 'No mapped root available'}</option>
          {roots.map((r) => <option key={r.originId} value={r.originId}>{r.name} ({r.code}) · {r.typeKey || 'resource'}</option>)}
        </select>
        {selectedRoot ? (
          <p className="mt-1 text-[11px] font-mono text-[#657794] break-all">
            Origin ID: {selectedRoot.originId} · Mapped Center ID: {selectedRoot.centerId}
          </p>
        ) : (
          <p className="mt-1 text-[12px] text-[#657794]">Select one mapped resource from this Edge.</p>
        )}
        <p className="mt-0.5 text-[11px] text-[#657794]">
          Snapshot catalog revision: <span className="font-mono tabular-nums">{catalogRevision ?? '—'}</span>
        </p>
        {savedRootMissing && (
          <p className="mt-1 text-[12px] text-[#92400e] break-all">
            Saved root <span className="font-mono">{existingMount?.origin_root_id}</span> is not in the current mapped resources.
            Select an exact mapped root to preview a change.
          </p>
        )}
      </div>
      <div>
        <label className="block text-[12px] font-semibold text-[#334568] mb-1">Mount Alias (optional)</label>
        <input value={draft.alias} onChange={(e) => setDraft((prev) => ({ ...prev, alias: e.target.value }))} className="fx-input w-full" maxLength={100} disabled={saving} />
      </div>

      {error && <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12px] text-red-700">{error}</div>}

      {preview && previewReady && (
        <div role="region" aria-label="Mount projection preview" className="rounded-lg border border-[#E3EAF3] p-3 space-y-2" aria-live="polite">
          <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
            <span className="font-semibold text-[#111B37]">Projection preview</span>
            <span className="font-mono text-[#657794] tabular-nums">Catalog rev {preview.catalog_revision} · Scope rev {preview.scope_revision}</span>
          </div>
          <p className="text-[12px] text-[#334568]">
            <span className="font-semibold tabular-nums">{preview.projected_resource_count}</span> of{' '}
            <span className="tabular-nums">{preview.origin_resource_count}</span> accessible mapped resources would be mounted under this parent and root.
          </p>
          {preview.resources.length > 0 ? (
            <div className="max-h-48 overflow-y-auto rounded-md border border-[#EEF2F7]">
              <table className="w-full text-left text-[12px]">
                <thead className="bg-[#F8FAFC] text-[#657794] border-b border-[#E3EAF3]">
                  <tr><th className="px-2.5 py-1.5 font-medium">Name</th><th className="px-2.5 py-1.5 font-medium">Code</th><th className="px-2.5 py-1.5 font-medium">Path</th></tr>
                </thead>
                <tbody className="divide-y divide-[#EEF2F7]">
                  {preview.resources.map((r) => (
                    <tr key={r.id}>
                      <td className="px-2.5 py-1.5 font-medium text-[#111B37]">{r.name}{r.is_mount_root ? ' (root)' : ''}</td>
                      <td className="px-2.5 py-1.5 font-mono text-[#334568]">{r.code}</td>
                      <td className="px-2.5 py-1.5 font-mono text-[11px] text-[#657794] break-all">{r.path_code || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="rounded-md border border-dashed border-[#D4DFEC] px-3 py-2 text-[12px] text-[#657794]">No mapped resources would be mounted for this root and parent.</p>
          )}
        </div>
      )}

      <p className="text-[12px] text-[#657794]">
        {previewing
          ? 'Previewing the current parent and mapped root…'
          : previewReady
            ? 'Preview matches the selected parent and root. Save sends this snapshot catalog revision.'
            : 'Run Preview for the selected parent and mapped root before saving.'}
      </p>
      <div className="flex justify-end gap-2 pt-1">
        {cancelButton}
        <Button variant="secondary" type="button" onClick={() => void handlePreview()} disabled={!canPreview}
          icon={previewing ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : undefined}>
          {previewing ? 'Previewing…' : preview ? 'Refresh preview' : 'Preview mount'}
        </Button>
        <Button variant="primary" type="submit" disabled={!canSave}>{saving ? 'Saving…' : submitLabel}</Button>
      </div>
    </form>
  );

  if (inline) return <div className="space-y-3">{body}</div>;
  return (
    <ModalPortal>
      <div className="fixed inset-0 z-50 bg-[#0B2545]/40 backdrop-blur-[1px] flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-labelledby="edge-mount-preview-title">
        <div className="bg-white rounded-2xl border border-[#E3EAF3] p-6 w-full max-w-lg shadow-xl space-y-4 max-h-[90vh] overflow-y-auto">
          <h2 id="edge-mount-preview-title" className="text-[17px] font-bold text-[#111B37]">{title}</h2>
          {body}
        </div>
      </div>
    </ModalPortal>
  );
};
