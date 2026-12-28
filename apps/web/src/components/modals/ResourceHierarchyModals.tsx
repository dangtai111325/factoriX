import React, { useEffect, useMemo, useRef, useState } from 'react';
import { X, AlertCircle, CheckCircle2, Link2, Copy, Layers, Loader2, ArrowRightLeft } from 'lucide-react';
import { ApiError, api } from '../../api/client';
import { ResourceNode } from '../../types';
import { translateApiError } from '../../utils/apiErrors';
import { slugifyResourceCode } from '../../utils/slugify';
import { ModalPortal } from './ModalPortal';
import { Button } from '../common/Button';
import { useDialogA11y } from './useDialogA11y';
import { useSubmit } from '../../lib/useSubmit';
import { countLabel } from '../../lib/countLabel';
import { ResourceTypeIcon, resourceTypeLabel } from '../common/ResourceTypeIcon';
import {
  FIELD_BASE,
  FIELD_ERROR,
  FIELD_OK,
  duplicateSiblingName,
  resourceCodeProblem,
  resourceErrorField,
  resourceExamples,
  resourceNameProblem,
} from './AddResourceModal';
import {
  allowedChildTypes,
  buildResourceTree,
  childrenOf,
  compareResourcesByName,
  HierarchyTreeNode,
  isMirroredResource,
  resourceDisplayPath,
} from '../../utils/resourceHierarchy';

const FALLBACK_TYPES: Array<{ key: string; name: string }> = [
  'enterprise',
  'site',
  'plant',
  'area',
  'zone',
  'line',
  'workshop',
  'cell',
  'utility_system',
  'machine',
  'sensor',
  'physical_asset',
  'functional_position',
].map((key) => ({ key, name: resourceTypeLabel(key) }));

function flattenTree(nodes: HierarchyTreeNode[], depth = 0, out: Array<{ resource: ResourceNode; depth: number }> = []) {
  for (const node of nodes) {
    out.push({ resource: node.resource, depth });
    flattenTree(node.children, depth + 1, out);
  }
  return out;
}

// ------------------------------------------------------------------------------------------------
// Insert resource (create a level and reparent selected resource/subtree atomically)
// ------------------------------------------------------------------------------------------------

interface InsertPreviewResult {
  preview: boolean;
  valid: boolean;
  mode: string;
  placement?: string;
  new_resource: {
    id?: string | null;
    type_key: string;
    code: string;
    name: string;
    path_code: string;
    parent_id?: string | null;
    parent_name?: string | null;
    site_id?: string | null;
    placement?: string;
    version?: number;
  };
  moved: Array<{ id: string; name: string; code?: string; old_path_code: string; new_path_code: string }>;
  unchanged_children?: Array<{ id: string; name: string; code: string }>;
  before?: Array<{ id?: string | null; name: string; path_code: string }>;
  after?: Array<{ id?: string | null; name: string; path_code: string }>;
}

export interface InsertResourceModalProps {
  isOpen: boolean;
  onClose: () => void;
  target: ResourceNode | null;
  allResources: ResourceNode[];
  initialMode?: 'wrap' | 'under';
  onSuccess: (result: { message: string; selectId?: string; newResourceId?: string }) => void | Promise<void>;
}

export const InsertResourceModal: React.FC<InsertResourceModalProps> = ({
  isOpen,
  onClose,
  target,
  allResources,
  initialMode = 'wrap',
  onSuccess,
}) => {
  const dialogRef = useRef<HTMLDivElement>(null);
  const [mode, setMode] = useState<'wrap' | 'under'>('wrap');
  const [name, setName] = useState('');
  const [code, setCode] = useState('');
  const [codeEdited, setCodeEdited] = useState(false);
  const [type, setType] = useState('');
  const [description, setDescription] = useState('');
  const [availableTypes, setAvailableTypes] = useState<Array<{ key: string; name: string }>>(FALLBACK_TYPES);
  const [convertSite, setConvertSite] = useState(false);
  const [selectedChildIds, setSelectedChildIds] = useState<string[]>([]);
  const [preview, setPreview] = useState<InsertPreviewResult | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [error, setError] = useState('');
  const [nameError, setNameError] = useState('');
  const [codeError, setCodeError] = useState('');
  const previewSeqRef = useRef(0);
  const targetId = target?.id || '';

  const localResources = useMemo(() => allResources.filter((item) => !isMirroredResource(item)), [allResources]);
  const directChildren = useMemo(
    () => (target ? childrenOf(localResources, target.id).filter((item) => !isMirroredResource(item)) : []),
    [localResources, target],
  );
  const targetParent = useMemo(
    () => (target?.parentId ? localResources.find((item) => item.id === target.parentId) : undefined),
    [localResources, target],
  );
  const newParent = mode === 'wrap' ? targetParent : target || undefined;
  const siblings = useMemo(() => {
    if (newParent) return childrenOf(localResources, newParent.id);
    return localResources.filter((item) => !item.parentId).slice().sort(compareResourcesByName);
  }, [localResources, newParent]);
  const selectedChildren = useMemo(
    () => directChildren.filter((child) => selectedChildIds.includes(child.id)),
    [directChildren, selectedChildIds],
  );
  const recommendedKeys = useMemo(() => (newParent ? allowedChildTypes(newParent.type) : []), [newParent]);
  const { recommended, others } = useMemo(() => {
    const byKey = new Map(availableTypes.map((item) => [item.key.toLowerCase(), item]));
    const rec = recommendedKeys.map((key) => byKey.get(key)).filter(Boolean) as Array<{ key: string; name: string }>;
    const recKeys = new Set(rec.map((item) => item.key.toLowerCase()));
    return { recommended: rec, others: availableTypes.filter((item) => !recKeys.has(item.key.toLowerCase())) };
  }, [availableTypes, recommendedKeys]);

  const save = useSubmit((resourceId: string, body: Record<string, unknown>) =>
    api<InsertPreviewResult>(`/api/v1/resources/${encodeURIComponent(resourceId)}/insert`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  );
  const submitting = save.pending;

  useDialogA11y(isOpen && Boolean(target), dialogRef, () => {
    if (!submitting) onClose();
  });

  useEffect(() => {
    if (!isOpen || !target) return;
    setConvertSite(false);
    setMode(initialMode === 'under' && directChildren.length > 0 ? 'under' : 'wrap');
    setName('');
    setCode('');
    setCodeEdited(false);
    setType('');
    setDescription('');
    setSelectedChildIds(directChildren.length ? [directChildren[0].id] : []);
    setPreview(null);
    setPreviewError(null);
    setPreviewLoading(false);
    setError('');
    setNameError('');
    setCodeError('');
    previewSeqRef.current += 1;
    let active = true;
    api<{ items?: Array<{ key: string; name?: string }> }>('/api/v1/resource-types')
      .then((res) => {
        if (!active) return;
        const items = (res?.items || [])
          .filter((item) => item.key)
          .map((item) => ({ key: item.key, name: item.name || resourceTypeLabel(item.key) }));
        if (items.length) setAvailableTypes(items);
      })
      .catch(() => {
        // Built-in list remains usable when the catalog cannot be read.
      });
    return () => {
      active = false;
    };
    // Initialize once per opening; parent refreshes must not reset typed values.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, targetId]);

  useEffect(() => {
    if (!isOpen) return;
    const valid = availableTypes.some((item) => item.key === type);
    if (!valid) setType(recommended[0]?.key || others[0]?.key || availableTypes[0]?.key || '');
  }, [isOpen, availableTypes, recommended, others, type]);

  useEffect(() => {
    if (codeEdited) return;
    setCode(slugifyResourceCode(name));
    setCodeError('');
  }, [name, codeEdited]);

  const canConvertSite = mode === 'wrap' && type === 'area'
    && targetParent?.type.toLowerCase() === 'enterprise' && target?.type.toLowerCase() === 'site';
  const convertToPlant = canConvertSite && convertSite;

  const trimmedName = name.trim();
  const trimmedCode = code.trim();
  const nameIssue = resourceNameProblem(name) || duplicateSiblingName(siblings, newParent?.id ?? null, name);
  const codeIssue = resourceCodeProblem(code);
  const needsChildren = mode === 'under' && selectedChildren.length === 0;
  const basicValid =
    !nameIssue && !codeIssue && Boolean(type) && !needsChildren && availableTypes.some((item) => item.key === type);

  // Debounced server preview: shows before/after paths and validates conflicts/adjacency without writing.
  useEffect(() => {
    if (!isOpen || !target || !basicValid) {
      setPreview(null);
      setPreviewError(null);
      setPreviewLoading(false);
      previewSeqRef.current += 1;
      return;
    }
    const seq = ++previewSeqRef.current;
    setPreview(null);
    setPreviewLoading(true);
    const timer = window.setTimeout(() => {
      const body: Record<string, unknown> = {
        preview: true,
        version: Number(target.attributes?.version || 1),
        type_key: type,
        ...(convertToPlant && { child_type_key: 'plant' }),
        code: trimmedCode,
        name: trimmedName,
        description: description.trim(),
        tags: [],
        properties: {},
      };
      if (mode === 'wrap') {
        if (targetParent) body.anchor_version = Number(targetParent.attributes?.version || 1);
      } else {
        body.child_ids = selectedChildren.map((child) => child.id);
        body.child_versions = Object.fromEntries(
          selectedChildren.map((child) => [child.id, Number(child.attributes?.version || 1)]),
        );
      }
      api<InsertPreviewResult>(`/api/v1/resources/${encodeURIComponent(target.id)}/insert`, {
        method: 'POST',
        body: JSON.stringify(body),
      })
        .then((res) => {
          if (previewSeqRef.current !== seq) return;
          setPreview(res);
          setPreviewError(null);
        })
        .catch((caught) => {
          if (previewSeqRef.current !== seq) return;
          setPreview(null);
          setPreviewError(translateApiError(caught));
        })
        .finally(() => {
          if (previewSeqRef.current === seq) setPreviewLoading(false);
        });
    }, 350);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, target?.id, mode, type, convertToPlant, trimmedName, trimmedCode, description, selectedChildIds.join(','), target?.attributes?.version, targetParent?.attributes?.version]);

  if (!isOpen || !target) return null;

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (save.isRunning()) return;
    setError('');
    setNameError(nameIssue);
    setCodeError(codeIssue);
    if (nameIssue || codeIssue) {
      document.getElementById(nameIssue ? 'insert-resource-name' : 'insert-resource-code')?.focus();
      return;
    }
    if (needsChildren) {
      setError('Select at least one direct sub-unit to move under the new level.');
      return;
    }
    if (previewLoading || !preview?.valid || previewError) {
      setError(previewError || 'Wait for the preview to finish before applying.');
      return;
    }
    const body: Record<string, unknown> = {
      preview: false,
      version: Number(target.attributes?.version || 1),
      type_key: type,
      ...(convertToPlant && { child_type_key: 'plant' }),
      code: trimmedCode,
      name: trimmedName,
      description: description.trim(),
      tags: [],
      properties: {},
    };
    if (mode === 'wrap') {
      if (targetParent) body.anchor_version = Number(targetParent.attributes?.version || 1);
    } else {
      body.child_ids = selectedChildren.map((child) => child.id);
      body.child_versions = Object.fromEntries(
        selectedChildren.map((child) => [child.id, Number(child.attributes?.version || 1)]),
      );
    }
    try {
      const result = await save.run(target.id, body);
      if (!result) return;
      const newName = result.new_resource?.name || trimmedName;
      const message =
        mode === 'wrap'
          ? `Inserted "${newName}" above "${target.name}"`
          : `Inserted "${newName}" under "${target.name}"`;
      await onSuccess({
        message,
        selectId: result.new_resource?.id || undefined,
        newResourceId: result.new_resource?.id || undefined,
      });
      onClose();
    } catch (caught) {
      const field = resourceErrorField(caught);
      if (field === 'name') {
        setNameError(translateApiError(caught));
      } else if (field === 'code') {
        setCodeError(translateApiError(caught));
      } else {
        setError(translateApiError(caught));
      }
    }
  };

  const toggleChild = (id: string, checked: boolean) => {
    setSelectedChildIds((prev) => (checked ? [...new Set([...prev, id])] : prev.filter((item) => item !== id)));
  };

  return (
    <ModalPortal>
      <div
        className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 backdrop-blur-sm p-4 animate-fadeIn"
        onMouseDown={(event) => {
          if (event.target === event.currentTarget && !submitting) onClose();
        }}
      >
        <div
          ref={dialogRef}
          role="dialog"
          aria-modal="true"
          aria-labelledby="insert-resource-title"
          tabIndex={-1}
          className="bg-white rounded-xl shadow-2xl border border-slate-200 w-full max-w-2xl overflow-hidden flex flex-col max-h-[90vh] outline-none"
        >
          <div className="px-6 py-4 border-b border-slate-100 flex items-center justify-between bg-slate-50">
            <div className="flex items-center gap-3 min-w-0">
              <div className="w-10 h-10 rounded-lg bg-blue-50 text-[#2A82E7] flex items-center justify-center shrink-0">
                <Layers className="w-5 h-5" aria-hidden="true" />
              </div>
              <div className="min-w-0">
                <h2 id="insert-resource-title" className="text-lg font-bold text-slate-900">
                  Insert resource
                </h2>
                <p className="text-xs text-slate-500 truncate">
                  Target: {target.name} <span className="font-mono">({target.code})</span>
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={onClose}
              disabled={submitting}
              className="p-1.5 rounded-lg text-slate-400 hover:text-slate-600 hover:bg-slate-200 transition-colors"
              aria-label="Close"
            >
              <X className="w-5 h-5" />
            </button>
          </div>

          <form onSubmit={handleSubmit} noValidate className="p-6 space-y-4 overflow-y-auto flex-1 text-sm">
            {error && (
              <div role="alert" className="p-3 bg-red-50 border border-red-200 rounded-lg flex items-center gap-2 text-red-700 text-xs">
                <AlertCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
                <span>{error}</span>
              </div>
            )}

            {directChildren.length > 0 && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2" role="radiogroup" aria-label="Insertion mode">
                <label className={`flex items-start gap-2 p-3 rounded-lg border cursor-pointer ${mode === 'wrap' ? 'border-[#2A82E7] bg-blue-50/40 ring-1 ring-[#2A82E7]' : 'border-slate-200 hover:bg-slate-50'}`}>
                  <input
                    type="radio"
                    name="insert-mode"
                    checked={mode === 'wrap'}
                    onChange={() => setMode('wrap')}
                    className="mt-0.5 text-[#2A82E7]"
                  />
                  <span>
                    <span className="block text-xs font-semibold text-slate-800">Insert a parent above this resource</span>
                    <span className="block text-[11px] text-slate-500 mt-0.5">
                      Creates a new level between {targetParent?.name || 'Top level'} and {target.name}; the subtree follows.
                    </span>
                  </span>
                </label>
                <label className={`flex items-start gap-2 p-3 rounded-lg border cursor-pointer ${mode === 'under' ? 'border-[#2A82E7] bg-blue-50/40 ring-1 ring-[#2A82E7]' : 'border-slate-200 hover:bg-slate-50'}`}>
                  <input
                    type="radio"
                    name="insert-mode"
                    checked={mode === 'under'}
                    onChange={() => { setConvertSite(false); setMode('under'); }}
                    className="mt-0.5 text-[#2A82E7]"
                  />
                  <span>
                    <span className="block text-xs font-semibold text-slate-800">Insert a level under this resource</span>
                    <span className="block text-[11px] text-slate-500 mt-0.5">
                      Creates a new level under {target.name} and moves only the selected sub-units under it.
                    </span>
                  </span>
                </label>
              </div>
            )}

            {mode === 'under' && directChildren.length > 0 && (
              <div className="rounded-lg border border-slate-200 bg-slate-50/60 p-3 space-y-1.5">
                <p className="text-xs font-semibold text-slate-700">Sub-units to move under the new level</p>
                <div className="max-h-36 overflow-y-auto space-y-1">
                  {directChildren.map((child) => (
                    <label key={child.id} className="flex items-center gap-2 text-xs text-slate-700 cursor-pointer py-0.5">
                      <input
                        type="checkbox"
                        checked={selectedChildIds.includes(child.id)}
                        onChange={(event) => toggleChild(child.id, event.target.checked)}
                        className="rounded border-slate-300 text-[#2A82E7]"
                      />
                      <ResourceTypeIcon type={child.type} size={13} className="text-slate-400" />
                      <span className="truncate">{child.name}</span>
                      <span className="font-mono text-[10px] text-slate-400 ml-auto">{child.code}</span>
                    </label>
                  ))}
                </div>
                {needsChildren && <p className="text-[11px] text-red-600">Select at least one sub-unit to move.</p>}
              </div>
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label htmlFor="insert-resource-type" className="block text-xs font-semibold text-slate-700 mb-1">
                  New level type <span className="text-[#EF1B24]">*</span>
                </label>
                <select
                  id="insert-resource-type"
                  value={type}
                  onChange={(event) => { setConvertSite(false); setType(event.target.value); }}
                  className={`${FIELD_BASE} ${FIELD_OK}`}
                >
                  {recommended.length > 0 && (
                    <optgroup label={`Suggested under ${resourceTypeLabel(newParent?.type || '').toLowerCase() || 'parent'}`}>
                      {recommended.map((item) => (
                        <option key={item.key} value={item.key}>
                          {item.name}
                        </option>
                      ))}
                    </optgroup>
                  )}
                  {others.length > 0 && (
                    <optgroup label={recommended.length > 0 ? 'All other types' : 'Types'}>
                      {others.map((item) => (
                        <option key={item.key} value={item.key}>
                          {item.name}
                        </option>
                      ))}
                    </optgroup>
                  )}
                </select>
                {canConvertSite && (
                  <label className="mt-2 flex items-start gap-2 text-xs text-slate-700">
                    <input
                      type="checkbox"
                      checked={convertSite}
                      onChange={(event) => setConvertSite(event.target.checked)}
                    />
                    <span>Change {target.name} from Site to Plant and keep its ID and signal bindings</span>
                  </label>
                )}
                <p className="mt-1 text-[11px] text-slate-500">
                  Parent will be {newParent ? newParent.name : 'Top level'}.
                </p>
              </div>
              <div>
                <label htmlFor="insert-resource-name" className="block text-xs font-semibold text-slate-700 mb-1">
                  Name <span className="text-[#EF1B24]">*</span>
                </label>
                <input
                  id="insert-resource-name"
                  type="text"
                  data-autofocus
                  maxLength={200}
                  value={name}
                  onChange={(event) => {
                    setName(event.target.value);
                    if (nameError) setNameError('');
                    if (error) setError('');
                  }}
                  placeholder={resourceExamples(type).name}
                  className={`${FIELD_BASE} ${nameError ? FIELD_ERROR : FIELD_OK}`}
                />
                {nameError && (
                  <p className="mt-1 text-[11px] text-red-600 font-medium flex items-center gap-1">
                    <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                    <span>{nameError}</span>
                  </p>
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label htmlFor="insert-resource-code" className="block text-xs font-semibold text-slate-700 mb-1">
                  Code <span className="text-[#EF1B24]">*</span>
                </label>
                <input
                  id="insert-resource-code"
                  type="text"
                  maxLength={64}
                  value={code}
                  onChange={(event) => {
                    setCode(event.target.value);
                    setCodeEdited(true);
                    if (codeError) setCodeError('');
                    if (error) setError('');
                  }}
                  placeholder={resourceExamples(type).code}
                  className={`${FIELD_BASE} font-mono ${codeError ? FIELD_ERROR : FIELD_OK}`}
                />
                {codeError && (
                  <p className="mt-1 text-[11px] text-red-600 font-medium flex items-center gap-1">
                    <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                    <span>{codeError}</span>
                  </p>
                )}
              </div>
              <div>
                <label htmlFor="insert-resource-description" className="block text-xs font-semibold text-slate-700 mb-1">
                  Description
                </label>
                <input
                  id="insert-resource-description"
                  type="text"
                  value={description}
                  onChange={(event) => setDescription(event.target.value)}
                  placeholder="Optional notes"
                  className="w-full h-10 px-3 bg-white border border-slate-200 rounded-lg text-sm text-slate-800 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7]"
                />
              </div>
            </div>

            <section aria-live="polite" className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 space-y-2 text-xs">
              <p className="font-semibold text-slate-800">Preview (before → after)</p>
              {!basicValid ? (
                <p className="text-slate-500">Enter a valid name, code and type to preview the change.</p>
              ) : previewLoading ? (
                <p className="text-slate-500 flex items-center gap-2">
                  <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" /> Checking conflicts and paths…
                </p>
              ) : previewError ? (
                <p role="alert" className="text-red-700 flex items-start gap-1.5">
                  <AlertCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" aria-hidden="true" />
                  <span>{previewError}</span>
                </p>
              ) : preview ? (
                <div className="space-y-2">
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    <div>
                      <span className="block text-[11px] font-semibold text-slate-500 uppercase mb-1">Before</span>
                      <ul className="space-y-1 text-slate-700">
                        {(preview.before || preview.moved.map((m) => ({ id: m.id, name: m.name, path_code: m.old_path_code }))).map((item, index) => (
                          <li key={`${item.id || index}-before`} className="font-mono text-[11px] break-all">
                            {item.path_code}
                          </li>
                        ))}
                      </ul>
                    </div>
                    <div>
                      <span className="block text-[11px] font-semibold text-slate-500 uppercase mb-1">After</span>
                      <ul className="space-y-1 text-slate-700">
                        {(preview.after || [
                          { id: null, name: preview.new_resource.name, path_code: preview.new_resource.path_code },
                          ...preview.moved.map((m) => ({ id: m.id, name: m.name, path_code: m.new_path_code })),
                        ]).map((item, index) => (
                          <li key={`${item.id || index}-after`} className="font-mono text-[11px] break-all">
                            {item.path_code}
                          </li>
                        ))}
                      </ul>
                    </div>
                  </div>
                  {preview.moved.length > 0 && (
                    <p className="text-[11px] text-slate-500">
                      IDs, signal bindings and descendants stay attached.
                      {convertToPlant && <strong> {target.name} will change from Site to Plant.</strong>}
                    </p>
                  )}
                  {preview.placement === 'non_standard' && (
                    <p className="text-[11px] text-amber-700 bg-amber-50 border border-amber-200 rounded px-2 py-1">
                      This type is unusual under {newParent?.name || 'the selected parent'}; it is allowed if your model needs it.
                    </p>
                  )}
                  {preview.unchanged_children && preview.unchanged_children.length > 0 && (
                    <p className="text-[11px] text-slate-500">
                      {countLabel(preview.unchanged_children.length, 'unselected sub-unit')} will remain under {target.name}.
                    </p>
                  )}
                </div>
              ) : null}
            </section>

            <div className="pt-2 flex items-center justify-end gap-3">
              <Button type="button" variant="outline" onClick={onClose} disabled={submitting}>
                Cancel
              </Button>
              <Button
                type="submit"
                variant="primary"
                disabled={submitting || previewLoading || !preview?.valid || Boolean(previewError) || !basicValid}
              >
                {submitting ? 'Inserting…' : 'Insert resource'}
              </Button>
            </div>
          </form>
        </div>
      </div>
    </ModalPortal>
  );
};

// ------------------------------------------------------------------------------------------------
// Reference existing asset (secondary REFERENCES relation; no move / no copy)
// ------------------------------------------------------------------------------------------------

export interface ReferenceResourceModalProps {
  isOpen: boolean;
  onClose: () => void;
  anchor: ResourceNode | null;
  allResources: ResourceNode[];
  onSuccess: (result: { message: string }) => void | Promise<void>;
}

export const ReferenceResourceModal: React.FC<ReferenceResourceModalProps> = ({
  isOpen,
  onClose,
  anchor,
  allResources,
  onSuccess,
}) => {
  const dialogRef = useRef<HTMLDivElement>(null);
  const [targetId, setTargetId] = useState('');
  const [filter, setFilter] = useState('');
  const [existingIds, setExistingIds] = useState<Set<string>>(new Set());
  const [error, setError] = useState('');
  const [loadingExisting, setLoadingExisting] = useState(false);
  const save = useSubmit(() =>
    anchor
      ? api(`/api/v1/resources/${encodeURIComponent(anchor.id)}/references`, {
          method: 'POST',
          body: JSON.stringify({ target_id: targetId }),
        })
      : Promise.reject(new Error('No anchor selected.')),
  );
  const submitting = save.pending;
  const anchorId = anchor?.id || '';

  useDialogA11y(isOpen && Boolean(anchor), dialogRef, () => {
    if (!submitting) onClose();
  });

  useEffect(() => {
    if (!isOpen || !anchorId) return;
    setTargetId('');
    setFilter('');
    setError('');
    setExistingIds(new Set());
    setLoadingExisting(true);
    let active = true;
    api<{ items?: Array<{ id: string; from_id?: string; to_id?: string; anchor_id?: string; target_id?: string }> }>(
      `/api/v1/resources/${encodeURIComponent(anchorId)}/references`,
    )
      .then((res) => {
        if (!active) return;
        const ids = new Set<string>();
        for (const item of res?.items || []) {
          ids.add(String(item.target_id || item.to_id || ''));
        }
        setExistingIds(ids);
      })
      .catch(() => {
        if (active) setExistingIds(new Set());
      })
      .finally(() => {
        if (active) setLoadingExisting(false);
      });
    return () => {
      active = false;
    };
  }, [isOpen, anchorId]);

  const candidates = useMemo(() => {
    if (!anchor) return [];
    const needle = filter.trim().toLowerCase();
    return allResources
      .filter((item) => item.id !== anchor.id && !isMirroredResource(item) && !existingIds.has(item.id))
      .filter((item) => {
        if (!needle) return true;
        return (
          item.name.toLowerCase().includes(needle) ||
          item.code.toLowerCase().includes(needle) ||
          resourceDisplayPath(allResources, item.id).toLowerCase().includes(needle)
        );
      })
      .slice()
      .sort(compareResourcesByName);
  }, [allResources, anchor, existingIds, filter]);

  if (!isOpen || !anchor) return null;

  const selectedTarget = allResources.find((item) => item.id === targetId);

  const handleConfirm = async () => {
    if (save.isRunning()) return;
    setError('');
    if (!targetId) {
      setError('Choose an existing asset to link.');
      return;
    }
    try {
      await save.run();
      const message = selectedTarget
        ? `Linked "${selectedTarget.name}" from "${anchor.name}"`
        : `Linked existing asset from "${anchor.name}"`;
      await onSuccess({ message });
      onClose();
    } catch (caught) {
      setError(translateApiError(caught));
    }
  };

  return (
    <ModalPortal>
      <div
        className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 backdrop-blur-sm p-4 animate-fadeIn"
        onMouseDown={(event) => {
          if (event.target === event.currentTarget && !submitting) onClose();
        }}
      >
        <div
          ref={dialogRef}
          role="dialog"
          aria-modal="true"
          aria-labelledby="reference-resource-title"
          tabIndex={-1}
          className="bg-white rounded-xl shadow-2xl border border-slate-200 w-full max-w-lg overflow-hidden flex flex-col max-h-[90vh] outline-none"
        >
          <div className="px-6 py-4 border-b border-slate-100 flex items-center justify-between bg-slate-50">
            <div className="flex items-center gap-3 min-w-0">
              <div className="w-10 h-10 rounded-lg bg-blue-50 text-[#2A82E7] flex items-center justify-center shrink-0">
                <Link2 className="w-5 h-5" aria-hidden="true" />
              </div>
              <div className="min-w-0">
                <h2 id="reference-resource-title" className="text-lg font-bold text-slate-900">
                  Link existing asset
                </h2>
                <p className="text-xs text-slate-500 truncate">
                  From {anchor.name} <span className="font-mono">({anchor.code})</span>
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={onClose}
              disabled={submitting}
              className="p-1.5 rounded-lg text-slate-400 hover:text-slate-600 hover:bg-slate-200 transition-colors"
              aria-label="Close"
            >
              <X className="w-5 h-5" />
            </button>
          </div>

          <div className="p-6 space-y-4 overflow-y-auto text-sm">
            {error && (
              <div role="alert" className="p-3 bg-red-50 border border-red-200 rounded-lg flex items-center gap-2 text-red-700 text-xs">
                <AlertCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
                <span>{error}</span>
              </div>
            )}
            <p className="text-xs text-slate-600">
              A reference adds a secondary <span className="font-mono">REFERENCES</span> link to an existing asset. It does not
              move the asset, copy its data or change its primary parent or inherited attributes; the shared asset keeps one ID.
            </p>
            <div>
              <label htmlFor="reference-filter" className="block text-xs font-semibold text-slate-700 mb-1">
                Find asset
              </label>
              <input
                id="reference-filter"
                type="search"
                value={filter}
                onChange={(event) => setFilter(event.target.value)}
                placeholder="Filter by name, code or path"
                className="w-full h-9 px-3 border border-slate-200 rounded-lg text-xs focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7]"
              />
            </div>
            <div className="max-h-64 overflow-y-auto space-y-1.5 pr-1" role="radiogroup" aria-label="Asset to link">
              {loadingExisting ? (
                <p className="text-xs text-slate-500 py-3 text-center">Loading existing links…</p>
              ) : candidates.length === 0 ? (
                <p className="text-xs text-slate-500 py-3 text-center">No matching local asset is available to link.</p>
              ) : (
                candidates.map((candidate) => (
                  <label
                    key={candidate.id}
                    className={`flex items-start justify-between gap-2 p-2.5 rounded-lg border cursor-pointer transition-all ${
                      targetId === candidate.id
                        ? 'border-[#2A82E7] bg-blue-50/40 ring-1 ring-[#2A82E7]'
                        : 'border-slate-200 hover:bg-slate-50'
                    }`}
                  >
                    <div className="flex items-start gap-2 min-w-0">
                      <input
                        type="radio"
                        name="reference-target"
                        value={candidate.id}
                        checked={targetId === candidate.id}
                        onChange={() => {
                          setTargetId(candidate.id);
                          setError('');
                        }}
                        className="mt-0.5 text-[#2A82E7]"
                      />
                      <ResourceTypeIcon type={candidate.type} size={14} className="text-slate-400 mt-0.5" />
                      <div className="min-w-0">
                        <span className="font-semibold text-xs text-slate-800 block truncate" title={candidate.name}>
                          {candidate.name}
                        </span>
                        <span className="text-[10px] text-slate-500 block truncate" title={resourceDisplayPath(allResources, candidate.id)}>
                          {resourceTypeLabel(candidate.type)} · <span className="font-mono">{candidate.code}</span> ·{' '}
                          {resourceDisplayPath(allResources, candidate.id)}
                        </span>
                      </div>
                    </div>
                  </label>
                ))
              )}
            </div>
            <div className="pt-3 border-t border-slate-100 flex items-center justify-end gap-3">
              <Button type="button" variant="outline" onClick={onClose} disabled={submitting}>
                Cancel
              </Button>
              <Button
                type="button"
                variant="primary"
                onClick={() => void handleConfirm()}
                disabled={submitting || !targetId}
                icon={<CheckCircle2 className="w-4 h-4" aria-hidden="true" />}
              >
                {submitting ? 'Linking…' : 'Link asset'}
              </Button>
            </div>
          </div>
        </div>
      </div>
    </ModalPortal>
  );
};

// ------------------------------------------------------------------------------------------------
// Clone configuration as a new asset (new UUID, no live signals/bindings/history)
// ------------------------------------------------------------------------------------------------

export interface CloneResourcePayload {
  id: string;
  name?: string;
  code?: string;
}

export interface CloneResourceModalProps {
  isOpen: boolean;
  onClose: () => void;
  source: ResourceNode | null;
  allResources: ResourceNode[];
  onSuccess: (result: { message: string; newId?: string }) => void | Promise<void>;
}

export const CloneResourceModal: React.FC<CloneResourceModalProps> = ({
  isOpen,
  onClose,
  source,
  allResources,
  onSuccess,
}) => {
  const dialogRef = useRef<HTMLDivElement>(null);
  const localResources = useMemo(() => allResources.filter((item) => !isMirroredResource(item)), [allResources]);
  const parentOptions = useMemo(() => flattenTree(buildResourceTree(localResources)), [localResources]);
  const sourceChildren = useMemo(
    () => (source ? childrenOf(localResources, source.id).filter((item) => !isMirroredResource(item)) : []),
    [localResources, source],
  );
  const [parentId, setParentId] = useState('');
  const [name, setName] = useState('');
  const [code, setCode] = useState('');
  const [codeEdited, setCodeEdited] = useState(false);
  const [includeDescendants, setIncludeDescendants] = useState(false);
  const [error, setError] = useState('');
  const [nameError, setNameError] = useState('');
  const [codeError, setCodeError] = useState('');
  const save = useSubmit(() =>
    source
      ? api<CloneResourcePayload>(`/api/v1/resources/${encodeURIComponent(source.id)}/clone`, {
          method: 'POST',
          body: JSON.stringify({
            version: Number(source.attributes?.version || 1),
            parent_id: parentId || null,
            name: name.trim(),
            code: code.trim(),
            include_descendants: includeDescendants,
          }),
        })
      : Promise.reject(new Error('No source resource selected.')),
  );
  const submitting = save.pending;
  const sourceId = source?.id || '';

  useDialogA11y(isOpen && Boolean(source), dialogRef, () => {
    if (!submitting) onClose();
  });

  useEffect(() => {
    if (!isOpen || !source) return;
    const defaultParent = source.parentId && localResources.some((item) => item.id === source.parentId) ? source.parentId : '';
    setParentId(defaultParent);
    setName(`${source.name} copy`.slice(0, 200));
    const baseCode = source.code.replace(/-copy\d*$/i, '') || source.code;
    setCode(`${baseCode.slice(0, 59)}-copy`.slice(0, 64));
    setCodeEdited(false);
    setIncludeDescendants(false);
    setError('');
    setNameError('');
    setCodeError('');
    // Initialize once per opening; refreshes must not overwrite typed values.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, sourceId]);

  useEffect(() => {
    if (!isOpen || codeEdited || !source) return;
    const baseCode = source.code.replace(/-copy\d*$/i, '') || source.code;
    setCode(`${baseCode.slice(0, 59)}-copy`.slice(0, 64));
    setCodeError('');
  }, [isOpen, codeEdited, sourceId, source?.code]);

  if (!isOpen || !source) return null;

  const targetParent = parentId ? localResources.find((item) => item.id === parentId) : undefined;
  const siblings = targetParent
    ? childrenOf(localResources, targetParent.id)
    : localResources.filter((item) => !item.parentId).slice().sort(compareResourcesByName);

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (save.isRunning()) return;
    setError('');
    const nameIssue = resourceNameProblem(name) || duplicateSiblingName(siblings, parentId || null, name);
    const codeIssue = resourceCodeProblem(code);
    setNameError(nameIssue);
    setCodeError(codeIssue);
    if (nameIssue || codeIssue) {
      document.getElementById(nameIssue ? 'clone-resource-name' : 'clone-resource-code')?.focus();
      return;
    }
    try {
      const created = await save.run();
      if (!created) return;
      await onSuccess({
        message: `Cloned configuration as "${created.name || name.trim()}"`,
        newId: created.id,
      });
      onClose();
    } catch (caught) {
      const errCode = caught instanceof ApiError ? caught.code : '';
      const field = resourceErrorField(caught);
      if (errCode === 'RESOURCE_VERSION_CONFLICT') {
        setError('The source resource changed elsewhere. Close this dialog and try again.');
      } else if (field === 'name') {
        setNameError(translateApiError(caught));
      } else if (field === 'code') {
        setCodeError(translateApiError(caught));
      } else {
        setError(translateApiError(caught));
      }
    }
  };

  return (
    <ModalPortal>
      <div
        className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 backdrop-blur-sm p-4 animate-fadeIn"
        onMouseDown={(event) => {
          if (event.target === event.currentTarget && !submitting) onClose();
        }}
      >
        <div
          ref={dialogRef}
          role="dialog"
          aria-modal="true"
          aria-labelledby="clone-resource-title"
          tabIndex={-1}
          className="bg-white rounded-xl shadow-2xl border border-slate-200 w-full max-w-xl overflow-hidden flex flex-col max-h-[90vh] outline-none"
        >
          <div className="px-6 py-4 border-b border-slate-100 flex items-center justify-between bg-slate-50">
            <div className="flex items-center gap-3 min-w-0">
              <div className="w-10 h-10 rounded-lg bg-blue-50 text-[#2A82E7] flex items-center justify-center shrink-0">
                <Copy className="w-5 h-5" aria-hidden="true" />
              </div>
              <div className="min-w-0">
                <h2 id="clone-resource-title" className="text-lg font-bold text-slate-900">
                  Clone configuration
                </h2>
                <p className="text-xs text-slate-500 truncate">
                  Source: {source.name} <span className="font-mono">({source.code})</span>
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={onClose}
              disabled={submitting}
              className="p-1.5 rounded-lg text-slate-400 hover:text-slate-600 hover:bg-slate-200 transition-colors"
              aria-label="Close"
            >
              <X className="w-5 h-5" />
            </button>
          </div>

          <form onSubmit={handleSubmit} noValidate className="p-6 space-y-4 overflow-y-auto flex-1 text-sm">
            {error && (
              <div role="alert" className="p-3 bg-red-50 border border-red-200 rounded-lg flex items-center gap-2 text-red-700 text-xs">
                <AlertCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
                <span>{error}</span>
              </div>
            )}
            <p className="text-xs text-slate-600 bg-slate-50 border border-slate-200 rounded-lg p-2.5">
              Creates a new independent resource with a new ID, copying type, description, tags and descriptive attributes.
              Signals, bindings, history, live endpoints and credentials are never copied; sensitive attribute keys are omitted.
            </p>
            <div>
              <label htmlFor="clone-resource-parent" className="block text-xs font-semibold text-slate-700 mb-1">
                Parent
              </label>
              <select
                id="clone-resource-parent"
                value={parentId}
                onChange={(event) => {
                  setParentId(event.target.value);
                  setNameError('');
                  setCodeError('');
                }}
                className={`${FIELD_BASE} ${FIELD_OK}`}
              >
                <option value="">Top level (no parent)</option>
                {parentOptions.map(({ resource, depth }) => (
                  <option key={resource.id} value={resource.id}>
                    {`${'— '.repeat(depth)}${resource.name} (${resourceTypeLabel(resource.type)})`}
                  </option>
                ))}
              </select>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-start">
              <div>
                <label htmlFor="clone-resource-name" className="block text-xs font-semibold text-slate-700 mb-1">
                  New name <span className="text-[#EF1B24]">*</span>
                </label>
                <input
                  id="clone-resource-name"
                  type="text"
                  data-autofocus
                  maxLength={200}
                  value={name}
                  onChange={(event) => {
                    setName(event.target.value);
                    if (nameError) setNameError('');
                    if (error) setError('');
                  }}
                  className={`${FIELD_BASE} ${nameError ? FIELD_ERROR : FIELD_OK}`}
                />
                {nameError && (
                  <p className="mt-1 text-[11px] text-red-600 font-medium flex items-center gap-1">
                    <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                    <span>{nameError}</span>
                  </p>
                )}
              </div>
              <div>
                <label htmlFor="clone-resource-code" className="block text-xs font-semibold text-slate-700 mb-1">
                  New code <span className="text-[#EF1B24]">*</span>
                </label>
                <input
                  id="clone-resource-code"
                  type="text"
                  maxLength={64}
                  value={code}
                  onChange={(event) => {
                    setCode(event.target.value);
                    setCodeEdited(true);
                    if (codeError) setCodeError('');
                    if (error) setError('');
                  }}
                  className={`${FIELD_BASE} font-mono ${codeError ? FIELD_ERROR : FIELD_OK}`}
                />
                {codeError && (
                  <p className="mt-1 text-[11px] text-red-600 font-medium flex items-center gap-1">
                    <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                    <span>{codeError}</span>
                  </p>
                )}
              </div>
            </div>
            <label className="flex items-start gap-2.5 rounded-lg border border-slate-200 p-3 cursor-pointer select-none text-xs">
              <input
                type="checkbox"
                checked={includeDescendants}
                disabled={sourceChildren.length === 0}
                onChange={(event) => setIncludeDescendants(event.target.checked)}
                className="mt-0.5 rounded border-slate-300 text-[#2A82E7] focus:ring-[#2A82E7]/30"
              />
              <span>
                <span className="font-semibold text-slate-800">Copy child structure ({sourceChildren.length})</span>
                <span className="block text-[11px] text-slate-500 mt-0.5">
                  Clones descendant levels and their descriptive configuration (max 200 resources, 10 levels), each with a new ID
                  and without signals, bindings, models or history.
                </span>
              </span>
            </label>
            <div className="pt-3 border-t border-slate-100 flex items-center justify-end gap-3">
              <Button type="button" variant="outline" onClick={onClose} disabled={submitting}>
                Cancel
              </Button>
              <Button type="submit" variant="primary" disabled={submitting || !name.trim() || !code.trim()}>
                {submitting ? 'Cloning…' : 'Clone resource'}
              </Button>
            </div>
          </form>
        </div>
      </div>
    </ModalPortal>
  );
};
