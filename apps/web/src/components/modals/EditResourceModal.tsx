import React, { useEffect, useMemo, useRef, useState } from 'react';
import { X, Edit2, AlertCircle, AlertTriangle, Plus, Trash2, Loader2, RotateCcw } from 'lucide-react';
import { ApiError, api } from '../../api/client';
import { Button } from '../common/Button';
import { translateApiError } from '../../utils/apiErrors';
import { useDialogA11y } from './useDialogA11y';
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
import { ModalPortal } from './ModalPortal';
import { useSubmit } from '../../lib/useSubmit';
import {
  ATTRIBUTE_TYPES,
  AttributeEditorRow,
  AttributeType,
  EffectiveAttributeDto,
  buildAttributesPayload,
  formatAttributeValue,
  inferAttributeType,
  isMirroredResource,
} from '../../utils/resourceHierarchy';

export interface EditResourceModalProps {
  isOpen: boolean;
  onClose: () => void;
  resource: {
    id: string;
    name: string;
    code: string;
    type?: string;
    parentId?: string;
    attributes?: Record<string, unknown>;
  } | null;
  /** Active resources, used to warn about a duplicate name under the same parent (R3-HS-02). */
  resources?: Array<{ id: string; name: string; parentId?: string }>;
  onSuccess?: (updated: { name: string; code: string }) => void | Promise<void>;
}

interface ResourceDetail {
  id: string;
  name: string;
  code: string;
  description?: string | null;
  properties_json?: Record<string, unknown> | null;
  version?: number;
  effective_attributes?: EffectiveAttributeDto[] | null;
  typed_attributes?: Array<Record<string, unknown>> | null;
}

function normalizeAttributeType(raw: unknown): AttributeType {
  const value = String(raw || 'text').toLowerCase();
  if (value === 'number' || value === 'boolean' || value === 'date' || value === 'enum') return value;
  return 'text';
}

function optionsList(optionsText: string): string[] {
  return optionsText
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean);
}

function rowsFromDetail(detail: ResourceDetail): AttributeEditorRow[] {
  if (Array.isArray(detail.effective_attributes)) {
    return detail.effective_attributes
      .slice()
      .sort((a, b) => String(a.key).localeCompare(String(b.key)))
      .map((attr) => {
        const type = normalizeAttributeType(attr.type);
        const hasLocal = Boolean(attr.local);
        const inheritedValueText =
          attr.inherited_value !== undefined && attr.inherited_value !== null ? formatAttributeValue(attr.inherited_value) : '';
        const localValueText =
          hasLocal && attr.value !== undefined && attr.value !== null ? formatAttributeValue(attr.value) : inheritedValueText;
        return {
          key: String(attr.key || ''),
          type,
          valueText: localValueText,
          inherit: attr.inherit !== false,
          unit: attr.unit ? String(attr.unit) : '',
          optionsText: Array.isArray(attr.options) ? attr.options.join(', ') : '',
          hasLocal,
          definedLocally: Boolean(attr.defined_locally),
          resetToInherited: false,
          inheritedValueText,
          inheritedFromName: attr.inherited_from_name || (attr.inherited ? attr.source_resource_name : null) || null,
        };
      });
  }
  // Backward-compatible fallback when the server did not return typed attributes.
  return Object.entries(detail.properties_json || {})
    .filter(([key]) => !key.startsWith('_'))
    .map(([key, value]) => ({
      key,
      type: inferAttributeType(value),
      valueText: formatAttributeValue(value),
      inherit: false,
      unit: '',
      optionsText: '',
      hasLocal: true,
      definedLocally: true,
      resetToInherited: false,
      inheritedValueText: '',
      inheritedFromName: null,
    }));
}

export const EditResourceModal: React.FC<EditResourceModalProps> = ({ isOpen, onClose, resource, resources = [], onSuccess }) => {
  const dialogRef = useRef<HTMLDivElement>(null);
  const [loading, setLoading] = useState(false);
  const [detail, setDetail] = useState<ResourceDetail | null>(null);
  const [name, setName] = useState('');
  const [code, setCode] = useState('');
  const [description, setDescription] = useState('');
  const [attributes, setAttributes] = useState<AttributeEditorRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [nameError, setNameError] = useState<string | null>(null);
  const [codeError, setCodeError] = useState<string | null>(null);
  const localResources = useMemo(() => resources.filter((item) => !isMirroredResource(item)), [resources]);
  // In-flight guard (R3-DM-04): one PATCH per Save, however often it is clicked.
  const save = useSubmit((id: string, body: Record<string, unknown>) =>
    api(`/api/v1/resources/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(body) }),
  );
  const submitting = save.pending;

  useDialogA11y(isOpen && Boolean(resource), dialogRef, () => {
    if (!submitting) onClose();
  });

  // Initialise once per opening (and per resource). The parent refreshes its data every few
  // seconds and passes a new object each time; that must never overwrite what the user typed.
  const resourceId = resource?.id || '';
  useEffect(() => {
    if (!isOpen || !resource) return;

    setDetail(null);
    setName(resource.name || '');
    setCode(resource.code || '');
    setDescription('');
    setAttributes([]);
    setError(null);
    setNameError(null);
    setCodeError(null);
    setLoading(true);

    let active = true;
    // The list endpoint omits description and properties; read the full record so saving keeps them.
    api<ResourceDetail>(`/api/v1/resources/${encodeURIComponent(resource.id)}`)
      .then((row) => {
        if (!active) return;
        setDetail(row);
        window.setTimeout(() => document.getElementById('edit-resource-name')?.focus(), 0);
        setName(row.name || '');
        setCode(row.code || '');
        setDescription(row.description || '');
        setAttributes(rowsFromDetail(row));
      })
      .catch((caught) => {
        if (active) setError(`Could not load the resource details: ${translateApiError(caught)}`);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
    // `resource` is intentionally read only when the dialog opens (see comment above).
  }, [isOpen, resourceId]);

  if (!isOpen || !resource) return null;

  // R2-21: nothing is editable until the saved record is loaded; the loaded values would otherwise
  // overwrite what was typed meanwhile (same family as R1-22).
  const locked = loading || !detail;

  const originalCode = detail?.code ?? resource.code ?? '';
  const isCodeChanged = code.trim().toLowerCase() !== originalCode.toLowerCase();

  const nameDuplicate = (value: string) =>
    resource ? duplicateSiblingName(localResources, resource.parentId, value, resource.id) : '';

  const updateAttribute = (index: number, patch: Partial<AttributeEditorRow>) => {
    setAttributes((prev) => prev.map((item, i) => (i === index ? { ...item, ...patch } : item)));
    if (error) setError(null);
  };

  const resetAttributeToInherited = (index: number) => {
    setAttributes((prev) =>
      prev.map((item, i) =>
        i === index
          ? {
              ...item,
              valueText: item.inheritedValueText,
              hasLocal: false,
              resetToInherited: true,
            }
          : item,
      ),
    );
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (save.isRunning()) return;
    setError(null);
    setNameError(null);
    setCodeError(null);
    if (!detail) {
      setError('The resource details are still loading.');
      return;
    }

    const trimmedName = name.trim();
    const trimmedCode = code.trim();
    const nameIssue = resourceNameProblem(name) || nameDuplicate(name);
    const codeIssue = resourceCodeProblem(code);
    setNameError(nameIssue || null);
    setCodeError(codeIssue || null);
    if (nameIssue || codeIssue) {
      document.getElementById(nameIssue ? 'edit-resource-name' : 'edit-resource-code')?.focus();
      return;
    }

    const unfinished = attributes.find(
      (row) =>
        !row.key.trim() &&
        (row.hasLocal || row.definedLocally || row.resetToInherited || row.valueText.trim() !== '' || row.unit.trim() !== ''),
    );
    if (unfinished) {
      setError('Every attribute needs a name.');
      return;
    }
    const built = buildAttributesPayload(attributes);
    if (!built.ok) {
      setError(built.error);
      return;
    }

    // R1-20: save to the record this dialog loaded, never to another resource the caller might pass
    // after a selection change.
    if (detail.id && detail.id !== resource.id) {
      setError('The selected resource changed while this dialog was open. Close it and open Edit again.');
      return;
    }
    try {
      await save.run(detail.id || resource.id, {
        version: Number(detail.version || resource.attributes?.version || 1),
        name: trimmedName,
        code: trimmedCode,
        description: description.trim(),
        attributes: built.attributes,
      });
    } catch (caught) {
      const errCode = caught instanceof ApiError ? caught.code : '';
      const field = resourceErrorField(caught);
      if (errCode === 'RESOURCE_VERSION_CONFLICT') {
        setError('Someone else changed this resource after you opened it. Close this dialog and open it again to edit the latest version.');
      } else if (field === 'code') {
        setCodeError(translateApiError(caught));
        document.getElementById('edit-resource-code')?.focus();
      } else if (field === 'name') {
        // R3-HS-02: the server's duplicate-name error is shown on the Name field.
        setNameError(translateApiError(caught));
        document.getElementById('edit-resource-name')?.focus();
      } else {
        setError(translateApiError(caught));
      }
      return;
    }
    try {
      await onSuccess?.({ name: trimmedName, code: trimmedCode });
    } finally {
      onClose();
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
          aria-labelledby="edit-resource-title"
          tabIndex={-1}
          className="bg-white rounded-xl shadow-2xl border border-slate-200 w-full max-w-2xl overflow-hidden flex flex-col max-h-[90vh] outline-none"
        >
          <div className="px-6 py-4 border-b border-slate-100 flex items-center justify-between gap-3 bg-slate-50">
            <div className="flex items-center gap-3 min-w-0">
              <div className="w-10 h-10 rounded-lg bg-red-50 text-[#EF1B24] flex items-center justify-center shrink-0">
                <Edit2 className="w-5 h-5" aria-hidden="true" />
              </div>
              <div className="min-w-0">
                <h2 id="edit-resource-title" className="text-lg font-bold text-slate-900 truncate" title={resource.name}>
                  Edit {resource.name}
                </h2>
                <p className="text-xs text-slate-500 font-mono truncate">Code: {originalCode}</p>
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

            {loading && (
              <div role="status" className="p-2.5 bg-slate-50 border border-slate-200 rounded-lg flex items-center gap-2 text-slate-600 text-xs">
                <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" aria-hidden="true" />
                <span>Loading the saved details… The fields can be edited once they are loaded.</span>
              </div>
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-start">
              <div>
                <label htmlFor="edit-resource-name" className="block text-xs font-semibold text-slate-700 mb-1">
                  Name <span className="text-[#EF1B24]">*</span>
                </label>
                <input
                  id="edit-resource-name"
                  type="text"
                  data-autofocus
                  maxLength={200}
                  value={name}
                  disabled={locked}
                  aria-invalid={Boolean(nameError)}
                  aria-describedby="edit-resource-name-hint"
                  onChange={(event) => {
                    setName(event.target.value);
                    // R3-HS-04: an error is about the previous value; it is checked again on blur or submit.
                    if (nameError) setNameError(null);
                  }}
                  onBlur={() => setNameError(resourceNameProblem(name) || nameDuplicate(name) || null)}
                  placeholder={resourceExamples(resource.type || '').name}
                  className={`${FIELD_BASE} ${nameError ? FIELD_ERROR : FIELD_OK}`}
                />
                <div id="edit-resource-name-hint" className="mt-1 flex items-start justify-between gap-2 text-[11px]">
                  {nameError ? (
                    <span className="text-red-600 font-medium flex items-center gap-1">
                      <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                      <span>{nameError}</span>
                    </span>
                  ) : (
                    <span />
                  )}
                  <span className="text-slate-400 shrink-0 tabular-nums" aria-hidden="true">
                    {name.length}/200
                  </span>
                </div>
              </div>
              <div>
                <label htmlFor="edit-resource-code" className="block text-xs font-semibold text-slate-700 mb-1">
                  Code <span className="text-[#EF1B24]">*</span>
                </label>
                <input
                  id="edit-resource-code"
                  type="text"
                  maxLength={64}
                  value={code}
                  disabled={locked}
                  aria-invalid={Boolean(codeError)}
                  aria-describedby={codeError ? 'edit-resource-code-error' : undefined}
                  onChange={(event) => {
                    setCode(event.target.value);
                    if (codeError) setCodeError(null);
                  }}
                  onBlur={() => setCodeError(resourceCodeProblem(code) || null)}
                  placeholder={resourceExamples(resource.type || '').code}
                  className={`${FIELD_BASE} font-mono ${codeError ? FIELD_ERROR : FIELD_OK}`}
                />
                {codeError && (
                  <p id="edit-resource-code-error" className="mt-1 text-[11px] text-red-600 font-medium flex items-center gap-1">
                    <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                    <span>{codeError}</span>
                  </p>
                )}
              </div>
            </div>

            {isCodeChanged && (
              <div className="p-3 bg-amber-50 border border-amber-200 rounded-lg flex items-start gap-2.5 text-amber-800 text-xs">
                <AlertTriangle className="w-4 h-4 shrink-0 text-amber-600 mt-0.5" aria-hidden="true" />
                <span>Changing the code changes the topic and path of this resource and of everything under it.</span>
              </div>
            )}

            <div>
              <label htmlFor="edit-resource-description" className="block text-xs font-semibold text-slate-700 mb-1">
                Description
              </label>
              <textarea
                id="edit-resource-description"
                rows={2}
                value={description}
                disabled={locked}
                onChange={(event) => setDescription(event.target.value)}
                placeholder={loading ? 'Loading…' : 'Optional notes about this resource'}
                className="w-full px-3 py-2 bg-white border border-slate-200 rounded-lg text-sm text-slate-800 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7] disabled:bg-slate-50"
              />
            </div>

            <div>
              <div className="flex items-center justify-between mb-1">
                <div>
                  <span className="text-xs font-semibold text-slate-700">Attributes</span>
                  <p className="text-[11px] text-slate-500 mt-0.5">
                    Typed values keep numbers and Booleans. Inherit passes a value down the primary hierarchy unless a child overrides it.
                  </p>
                </div>
                <button
                  type="button"
                  disabled={locked}
                  onClick={() =>
                    setAttributes((prev) => [
                      ...prev,
                      {
                        key: '',
                        type: 'text',
                        valueText: '',
                        inherit: true,
                        unit: '',
                        optionsText: '',
                        hasLocal: true,
                        definedLocally: true,
                        resetToInherited: false,
                        inheritedValueText: '',
                        inheritedFromName: null,
                      },
                    ])
                  }
                  className="inline-flex items-center gap-1 text-xs text-[#EF1B24] font-medium hover:underline disabled:opacity-50 shrink-0"
                >
                  <Plus className="w-3.5 h-3.5" aria-hidden="true" />
                  Add attribute
                </button>
              </div>
              {loading ? (
                <p className="text-xs text-slate-400">Loading attributes…</p>
              ) : attributes.length === 0 ? (
                <p className="text-xs text-slate-400">No attributes yet.</p>
              ) : (
                <div className="space-y-2">
                  {attributes.map((row, idx) => {
                    const hasInheritedSource = Boolean(row.inheritedFromName);
                    const inheritedOnly = !row.hasLocal && !row.definedLocally;
                    const booleanValue = row.valueText === 'true' ? 'true' : row.valueText === 'false' ? 'false' : '';
                    const enumOptions = optionsList(row.optionsText);
                    const enumValue = row.valueText && enumOptions.includes(row.valueText) ? row.valueText : '';
                    return (
                      <div key={idx} className="rounded-lg border border-slate-200 bg-slate-50/50 p-2.5 space-y-2">
                        <div className="grid grid-cols-1 sm:grid-cols-12 gap-2 items-start">
                          <div className="sm:col-span-3">
                            <label htmlFor={`edit-attr-key-${idx}`} className="block text-[11px] font-semibold text-slate-600 mb-0.5">
                              Name
                            </label>
                            <input
                              id={`edit-attr-key-${idx}`}
                              type="text"
                              maxLength={64}
                              disabled={locked || inheritedOnly}
                              aria-label={`Attribute ${idx + 1} name`}
                              placeholder="Name"
                              value={row.key}
                              onChange={(event) => updateAttribute(idx, { key: event.target.value })}
                              className="w-full h-8 px-2 border border-slate-200 rounded-md text-xs font-mono bg-white focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7] disabled:bg-slate-100"
                            />
                          </div>
                          <div className="sm:col-span-2">
                            <label htmlFor={`edit-attr-type-${idx}`} className="block text-[11px] font-semibold text-slate-600 mb-0.5">
                              Type
                            </label>
                            <select
                              id={`edit-attr-type-${idx}`}
                              disabled={locked || inheritedOnly}
                              aria-label={`Attribute ${idx + 1} type`}
                              value={row.type}
                              onChange={(event) =>
                                updateAttribute(idx, {
                                  type: event.target.value as AttributeType,
                                  valueText: '',
                                  hasLocal: true,
                                  resetToInherited: false,
                                })
                              }
                              className="w-full h-8 px-2 border border-slate-200 rounded-md text-xs bg-white focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7] disabled:bg-slate-100"
                            >
                              {ATTRIBUTE_TYPES.map((item) => (
                                <option key={item.value} value={item.value}>
                                  {item.label}
                                </option>
                              ))}
                            </select>
                          </div>
                          <div className="sm:col-span-3">
                            <label htmlFor={`edit-attr-value-${idx}`} className="block text-[11px] font-semibold text-slate-600 mb-0.5">
                              Value {hasInheritedSource && !row.hasLocal && !row.resetToInherited ? '(inherited)' : ''}
                            </label>
                            {row.type === 'boolean' ? (
                              <select
                                id={`edit-attr-value-${idx}`}
                                disabled={locked}
                                aria-label={`Attribute ${idx + 1} value`}
                                value={booleanValue}
                                onChange={(event) =>
                                  updateAttribute(idx, {
                                    valueText: event.target.value,
                                    hasLocal: true,
                                    resetToInherited: false,
                                  })
                                }
                                className="w-full h-8 px-2 border border-slate-200 rounded-md text-xs bg-white focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7] disabled:bg-slate-100"
                              >
                                {booleanValue === '' && (
                                  <option value="">
                                    {hasInheritedSource ? `Inherited (${row.inheritedValueText || 'unset'})` : 'Not set'}
                                  </option>
                                )}
                                <option value="true">true</option>
                                <option value="false">false</option>
                              </select>
                            ) : row.type === 'enum' ? (
                              <select
                                id={`edit-attr-value-${idx}`}
                                disabled={locked}
                                aria-label={`Attribute ${idx + 1} value`}
                                value={enumValue}
                                onChange={(event) =>
                                  updateAttribute(idx, {
                                    valueText: event.target.value,
                                    hasLocal: true,
                                    resetToInherited: false,
                                  })
                                }
                                className="w-full h-8 px-2 border border-slate-200 rounded-md text-xs bg-white focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7] disabled:bg-slate-100"
                              >
                                {enumValue === '' && (
                                  <option value="">
                                    {hasInheritedSource ? `Inherited (${row.inheritedValueText || 'unset'})` : 'Not set'}
                                  </option>
                                )}
                                {enumOptions.map((option) => (
                                  <option key={option} value={option}>
                                    {option}
                                  </option>
                                ))}
                              </select>
                            ) : (
                              <input
                                id={`edit-attr-value-${idx}`}
                                type={row.type === 'number' ? 'number' : row.type === 'date' ? 'date' : 'text'}
                                step={row.type === 'number' ? 'any' : undefined}
                                disabled={locked}
                                aria-label={`Attribute ${idx + 1} value`}
                                placeholder={hasInheritedSource ? `Inherited: ${row.inheritedValueText || 'unset'}` : 'Value'}
                                value={row.valueText}
                                onChange={(event) =>
                                  updateAttribute(idx, {
                                    valueText: event.target.value,
                                    hasLocal: true,
                                    resetToInherited: false,
                                  })
                                }
                                className="w-full h-8 px-2 border border-slate-200 rounded-md text-xs bg-white focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7] disabled:bg-slate-100"
                              />
                            )}
                          </div>
                          <div className="sm:col-span-1">
                            <label htmlFor={`edit-attr-unit-${idx}`} className="block text-[11px] font-semibold text-slate-600 mb-0.5">
                              Unit
                            </label>
                            <input
                              id={`edit-attr-unit-${idx}`}
                              type="text"
                              maxLength={32}
                              disabled={locked || inheritedOnly}
                              aria-label={`Attribute ${idx + 1} unit`}
                              placeholder="—"
                              value={row.unit}
                              onChange={(event) => updateAttribute(idx, { unit: event.target.value })}
                              className="w-full h-8 px-2 border border-slate-200 rounded-md text-xs bg-white focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7] disabled:bg-slate-100"
                            />
                          </div>
                          <div className="sm:col-span-3 flex items-center justify-end gap-1.5 pt-4">
                            <label className="inline-flex items-center gap-1 text-[11px] text-slate-600 cursor-pointer select-none">
                              <input
                                type="checkbox"
                                checked={row.inherit}
                                disabled={locked || inheritedOnly}
                                onChange={(event) => updateAttribute(idx, { inherit: event.target.checked })}
                                className="rounded border-slate-300 text-[#EF1B24] focus:ring-[#EF1B24]/30"
                              />
                              Inherit
                            </label>
                            {hasInheritedSource && row.hasLocal && (
                              <button
                                type="button"
                                disabled={locked}
                                onClick={() => resetAttributeToInherited(idx)}
                                title={`Use inherited value from ${row.inheritedFromName}`}
                                className="inline-flex items-center gap-0.5 text-[11px] font-semibold text-[#2A82E7] hover:underline disabled:opacity-50 px-1"
                              >
                                <RotateCcw className="w-3 h-3" aria-hidden="true" />
                                Reset
                              </button>
                            )}
                            <button
                              type="button"
                              disabled={locked || inheritedOnly}
                              onClick={() => setAttributes((prev) => prev.filter((_, i) => i !== idx))}
                              className="p-1 text-slate-400 hover:text-red-500 rounded disabled:opacity-30"
                              aria-label={`Remove attribute ${row.key || idx + 1}`}
                              title={inheritedOnly ? 'Inherited attributes are edited at their source' : 'Remove attribute'}
                            >
                              <Trash2 className="w-4 h-4" />
                            </button>
                          </div>
                        </div>
                        {row.type === 'enum' && (
                          <div>
                            <label htmlFor={`edit-attr-options-${idx}`} className="block text-[11px] font-semibold text-slate-600 mb-0.5">
                              Options (comma-separated)
                            </label>
                            <input
                              id={`edit-attr-options-${idx}`}
                              type="text"
                              disabled={locked || inheritedOnly}
                              aria-label={`Attribute ${idx + 1} enum options`}
                              placeholder="e.g. grinding, milling"
                              value={row.optionsText}
                              onChange={(event) => updateAttribute(idx, { optionsText: event.target.value })}
                              className="w-full h-8 px-2 border border-slate-200 rounded-md text-xs bg-white focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7] disabled:bg-slate-100"
                            />
                          </div>
                        )}
                        {hasInheritedSource && (
                          <p className="text-[11px] text-slate-500">
                            {row.hasLocal
                              ? `Overrides inherited value from ${row.inheritedFromName}: ${row.inheritedValueText || 'unset'}.`
                              : `Inherited from ${row.inheritedFromName}: ${row.inheritedValueText || 'unset'}.`}
                          </p>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            <div className="pt-4 border-t border-slate-100 flex items-center justify-end gap-3">
              <Button type="button" variant="secondary" onClick={onClose} disabled={submitting}>
                Cancel
              </Button>
              <Button variant="primary" type="submit" disabled={submitting || loading || !detail}>
                {submitting ? 'Saving…' : 'Save changes'}
              </Button>
            </div>
          </form>
        </div>
      </div>
    </ModalPortal>
  );
};
