import React, { useEffect, useMemo, useRef, useState } from 'react';
import { X, FolderPlus, AlertCircle, CheckCircle2, Plus, Loader2, Link2, Copy } from 'lucide-react';
import { ApiError, api } from '../../api/client';
import { ResourceNode } from '../../types';
import { translateApiError } from '../../utils/apiErrors';
import { slugifyResourceCode } from '../../utils/slugify';
import { allowedChildTypes, buildResourceTree, HierarchyTreeNode, isMirroredResource } from '../../utils/resourceHierarchy';
import { resourceTypeLabel } from '../common/ResourceTypeIcon';
import { useDialogA11y } from './useDialogA11y';
import { ModalPortal } from './ModalPortal';
import { Button } from '../common/Button';
import { useSubmit } from '../../lib/useSubmit';
import { useInstallation } from '../../features/installation';

export interface NewResourceInput {
  name: string;
  code: string;
  type: string;
  parent_id: string | null;
  description: string;
  site_id?: string;
  create_site_timezone?: string;
}

export interface DuplicateCandidate {
  id: string;
  name: string;
  code: string;
  type_key: string;
  type_name?: string;
  parent_id?: string | null;
  parent_name?: string | null;
  path_code?: string;
  same_parent?: boolean;
  signal_count?: number;
  model_count?: number;
  mirrored?: boolean;
  can_link?: boolean;
  can_clone?: boolean;
  edge_label?: string | null;
}

export interface AddResourceModalProps {
  isOpen: boolean;
  onClose: () => void;
  /** Active resources that may act as the parent of the new resource. */
  resources: ResourceNode[];
  /** Parent preselected when the dialog opens; `null` means top level. */
  defaultParentId?: string | null;
  onAddResource: (input: NewResourceInput) => Promise<void>;
  /** Create a secondary REFERENCES edge from the chosen parent to an existing asset. */
  onLinkExisting?: (targetId: string, parentId: string | null) => Promise<void>;
  /** Clone the configuration of an existing asset as a new local resource. */
  onCloneExisting?: (sourceId: string, input: NewResourceInput) => Promise<void>;
}

interface OperationalSite {
  id: string;
  name: string;
  code: string;
  timezone: string;
}

interface ResourceTypeOption {
  key: string;
  name: string;
}

const TOP_LEVEL = '';
const FALLBACK_TYPES: ResourceTypeOption[] = [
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
].map((key) => ({ key, name: resourceTypeLabel(key) }));

const CODE_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/;

/** Generic examples per resource type (never customer data, never industry-specific). */
const EXAMPLES: Record<string, { name: string; code: string }> = {
  enterprise: { name: 'e.g. Operations group', code: 'e.g. ORG-MAIN' },
  site: { name: 'e.g. Main site', code: 'e.g. SITE-MAIN' },
  plant: { name: 'e.g. Production plant', code: 'e.g. PLANT-MAIN' },
  area: { name: 'e.g. Processing area', code: 'e.g. AREA-PROCESS' },
  zone: { name: 'e.g. Work zone', code: 'e.g. ZONE-WORK' },
  line: { name: 'e.g. Assembly line', code: 'e.g. LINE-MAIN' },
  workshop: { name: 'e.g. Service workshop', code: 'e.g. WS-SERVICE' },
  cell: { name: 'e.g. Test cell', code: 'e.g. CELL-TEST' },
  utility_system: { name: 'e.g. Utilities', code: 'e.g. UTIL-MAIN' },
  machine: { name: 'e.g. Main unit', code: 'e.g. UNIT-MAIN' },
  sensor: { name: 'e.g. Temperature sensor', code: 'e.g. SENS-TEMP' },
};

/** Name and code placeholders for a resource type. */
export function resourceExamples(type: string): { name: string; code: string } {
  return EXAMPLES[type.toLowerCase()] || { name: 'e.g. Main unit', code: 'e.g. UNIT-MAIN' };
}

/** Neutral focus style: the brand red is reserved for errors and primary actions. */
export const FIELD_BASE =
  'w-full h-10 px-3 bg-white border rounded-lg text-sm text-slate-800 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 disabled:bg-slate-50 disabled:text-slate-500 disabled:cursor-not-allowed';
export const FIELD_OK = 'border-slate-200 focus:border-[#2A82E7]';
export const FIELD_ERROR = 'border-red-500 focus:border-red-500 focus:ring-red-500/20';

export function resourceNameProblem(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) return 'Enter a name.';
  if (FORBIDDEN_NAME.test(trimmed)) return 'Names cannot contain / # + $ or control characters.';
  return '';
}

export function resourceCodeProblem(value: string): string {
  const trimmed = value.trim();
  if (!trimmed) return 'Enter a code.';
  if (!CODE_PATTERN.test(trimmed)) return 'Start with a letter or digit; use only letters, digits, dot, underscore or hyphen (max 64).';
  return '';
}
const FORBIDDEN_NAME = /[/#+$\x00-\x1F\x7F]/;

function normalizedName(value: string): string {
  return value.trim().replace(/\s+/g, ' ').toLocaleLowerCase();
}

/**
 * R3-HS-02: a sibling (same parent) that already uses this name, case-insensitive. Two lines named
 * alike under one zone cannot be told apart in the tree, the graph or the data models.
 */
export function duplicateSiblingName(
  resources: Array<{ id: string; name: string; parentId?: string }>,
  parentId: string | null | undefined,
  name: string,
  excludeId?: string,
): string {
  const wanted = normalizedName(name);
  if (!wanted) return '';
  const parent = parentId || undefined;
  const clash = resources.find(
    (item) => item.id !== excludeId && (item.parentId || undefined) === parent && normalizedName(item.name) === wanted,
  );
  return clash ? `Another resource here is already named "${clash.name}". Use a different name.` : '';
}

/**
 * Field of a resource create / update error: the server's `field_errors[].path` first, then the
 * error code. Duplicate names (409 DUPLICATE_NAME) belong to Name, duplicate codes to Code.
 */
export function resourceErrorField(caught: unknown): 'name' | 'code' | null {
  if (!(caught instanceof ApiError)) return null;
  const paths = caught.fieldErrors.map((item) => String(item.path || '').split('.').pop());
  if (paths.includes('name')) return 'name';
  if (paths.includes('code')) return 'code';
  const code = caught.code;
  if (code === 'DUPLICATE_NAME' || code === 'NAME_CHARS' || code === 'NAME_LENGTH') return 'name';
  if (code === 'DUPLICATE' || code === 'DUPLICATE_CODE' || code === 'INVALID_CODE') return 'code';
  return null;
}

/** "Add another" choice, remembered for the browser session. */
const ADD_ANOTHER_KEY = 'fx.addResource.addAnother';

function readAddAnother(): boolean {
  try {
    return sessionStorage.getItem(ADD_ANOTHER_KEY) === 'true';
  } catch {
    return false;
  }
}

function writeAddAnother(value: boolean): void {
  try {
    sessionStorage.setItem(ADD_ANOTHER_KEY, String(value));
  } catch {
    // Storage unavailable (private mode): the choice lasts while the dialog is open.
  }
}

function flattenTree(nodes: HierarchyTreeNode[], depth = 0, out: Array<{ resource: ResourceNode; depth: number }> = []) {
  for (const node of nodes) {
    out.push({ resource: node.resource, depth });
    flattenTree(node.children, depth + 1, out);
  }
  return out;
}

export const AddResourceModal: React.FC<AddResourceModalProps> = ({
  isOpen,
  onClose,
  resources,
  defaultParentId = null,
  onAddResource,
  onLinkExisting,
  onCloneExisting,
}) => {
  const dialogRef = useRef<HTMLDivElement>(null);
  const { profile } = useInstallation();
  const timezone = profile?.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const [sites, setSites] = useState<OperationalSite[] | null>(null);
  const [siteLoadError, setSiteLoadError] = useState('');
  const [existingSiteId, setExistingSiteId] = useState('');
  const [createAreaSite, setCreateAreaSite] = useState(false);
  const [parentId, setParentId] = useState<string>(TOP_LEVEL);
  const [name, setName] = useState('');
  const [code, setCode] = useState('');
  const [codeUserEdited, setCodeUserEdited] = useState(false);
  const [type, setType] = useState('');
  const [availableTypes, setAvailableTypes] = useState<ResourceTypeOption[]>(FALLBACK_TYPES);
  // Inline "new resource type": a tenant can model any level or asset without leaving this dialog.
  const [newTypeOpen, setNewTypeOpen] = useState(false);
  const [newTypeName, setNewTypeName] = useState('');
  const [newTypeKey, setNewTypeKey] = useState('');
  const [newTypeKeyEdited, setNewTypeKeyEdited] = useState(false);
  const [newTypeError, setNewTypeError] = useState('');
  const [newTypeBusy, setNewTypeBusy] = useState(false);
  const [description, setDescription] = useState('');
  const [error, setError] = useState('');
  const [nameError, setNameError] = useState('');
  const [codeError, setCodeError] = useState('');
  // Bulk entry: keep the dialog open after a create, with the same parent and type.
  const [addAnother, setAddAnother] = useState<boolean>(readAddAnother);
  const [addedNames, setAddedNames] = useState<string[]>([]);
  const [duplicates, setDuplicates] = useState<DuplicateCandidate[]>([]);
  const [duplicateDismissed, setDuplicateDismissed] = useState(false);
  const [duplicateBusy, setDuplicateBusy] = useState<'link' | 'clone' | null>(null);
  const [duplicateError, setDuplicateError] = useState('');
  const duplicateRequestRef = useRef(0);
  // In-flight guard (R3-DM-04): a double Enter / double click creates the resource once.
  const create = useSubmit((input: NewResourceInput) => onAddResource(input));
  const submitting = create.pending;

  useDialogA11y(isOpen, dialogRef, () => {
    if (!submitting) onClose();
  });

  // Initialise once per opening. Parent data refreshes every few seconds; it must not reset the
  // form, so the effect depends on `isOpen` only and reads the default parent at open time.
  const defaultParentRef = useRef(defaultParentId);
  defaultParentRef.current = defaultParentId;
  useEffect(() => {
    if (!isOpen) return;
    setParentId(defaultParentRef.current || TOP_LEVEL);
    setName('');
    setCode('');
    setCodeUserEdited(false);
    setType('');
    setDescription('');
    setError('');
    setNameError('');
    setCodeError('');
    setAddedNames([]);
    setDuplicates([]);
    setDuplicateDismissed(false);
    setDuplicateBusy(null);
    setDuplicateError('');
    duplicateRequestRef.current += 1;
    setNewTypeOpen(false);
    setNewTypeName('');
    setNewTypeKey('');
    setNewTypeKeyEdited(false);
    setNewTypeError('');
    setNewTypeBusy(false);
    setSites(null);
    setSiteLoadError('');
    setExistingSiteId('');
    setCreateAreaSite(false);
    let active = true;
    api<{ items: OperationalSite[] }>('/api/v1/sites')
      .then((res) => {
        if (active) setSites(res.items);
      })
      .catch((caught) => {
        if (active) setSiteLoadError(translateApiError(caught));
      });
    api<{ items?: Array<{ key: string; name?: string }> }>('/api/v1/resource-types')
      .then((res) => {
        if (!active) return;
        const items = (res?.items || [])
          .filter((item) => item.key)
          .map((item) => ({ key: item.key, name: item.name || resourceTypeLabel(item.key) }));
        if (items.length) setAvailableTypes(items);
      })
      .catch(() => {
        // The built-in list stays in place when the catalog cannot be read.
      });
    return () => {
      active = false;
    };
  }, [isOpen]);

  const localResources = useMemo(() => resources.filter((item) => !isMirroredResource(item)), [resources]);
  const parentOptions = useMemo(() => flattenTree(buildResourceTree(localResources)), [localResources]);
  const parent = parentId ? localResources.find((item) => item.id === parentId) : undefined;
  const areaNeedsSite = type === 'area' && parent?.type === 'enterprise' && !parent.attributes?.siteId;
  const onlySite = sites?.length === 1 ? sites[0].id : '';
  const chosenSiteId = existingSiteId || onlySite;
  const firstArea = areaNeedsSite && sites?.length === 0;
  const siteChoiceReady = !areaNeedsSite || (firstArea ? createAreaSite : Boolean(chosenSiteId && sites?.some((site) => site.id === chosenSiteId)));
  useEffect(() => {
    setCreateAreaSite(false);
    setExistingSiteId('');
  }, [type, parentId]);
  const parentPath = useMemo(() => {
    if (!parent) return '';
    const byId = new Map(localResources.map((item) => [item.id, item]));
    const names: string[] = [];
    const seen = new Set<string>();
    let cursor: ResourceNode | undefined = parent;
    while (cursor && !seen.has(cursor.id)) {
      seen.add(cursor.id);
      names.unshift(cursor.name);
      cursor = cursor.parentId ? byId.get(cursor.parentId) : undefined;
    }
    return names.join(' › ');
  }, [parent, localResources]);

  // Advisory duplicate discovery: identical name/code elsewhere shows the three safe choices
  // (rename, link existing by reference, or clone configuration) without ever auto-merging.
  useEffect(() => {
    if (!isOpen) return;
    const n = name.trim();
    const c = code.trim();
    const requestId = ++duplicateRequestRef.current;
    setDuplicates([]);
    if (n.length < 2 && c.length < 2) return;
    const timer = window.setTimeout(() => {
      const params = new URLSearchParams();
      if (n) params.set('name', n);
      if (c) params.set('code', c);
      if (parent?.id) params.set('parent_id', parent.id);
      api<{ items?: DuplicateCandidate[] }>(`/api/v1/resources/duplicates?${params.toString()}`)
        .then((res) => {
          if (duplicateRequestRef.current !== requestId) return;
          setDuplicates(res?.items || []);
          setDuplicateDismissed(false);
          setDuplicateError('');
        })
        .catch(() => {
          if (duplicateRequestRef.current === requestId) {
            // Advisory lookup failure never blocks creating a resource.
            setDuplicates([]);
          }
        });
    }, 350);
    return () => {
      window.clearTimeout(timer);
      if (duplicateRequestRef.current === requestId) duplicateRequestRef.current++;
    };
  }, [isOpen, name, code, parent?.id]);

  // Any type may be created at any level: the ISA-95 matrix only suggests, the Center validates.
  const { recommended, others } = useMemo(() => {
    const byKey = new Map(availableTypes.map((item) => [item.key.toLowerCase(), item]));
    if (!parent) {
      return { recommended: [] as ResourceTypeOption[], others: availableTypes };
    }
    const allowed = allowedChildTypes(parent.type);
    const rec = allowed.map((key) => byKey.get(key)).filter(Boolean) as ResourceTypeOption[];
    const recKeys = new Set(rec.map((item) => item.key.toLowerCase()));
    const rest = availableTypes.filter((item) => !recKeys.has(item.key.toLowerCase()));
    return { recommended: rec, others: rest };
  }, [availableTypes, parent]);

  // Suggestions are advisory. Opening with a preselected parent must not
  // silently assign a type from the previous parent or fallback catalog.
  useEffect(() => {
    if (isOpen && type && !availableTypes.some((item) => item.key === type)) setType('');
  }, [isOpen, availableTypes, type]);

  // The key of a new type follows its name until the user edits it.
  useEffect(() => {
    if (newTypeKeyEdited) return;
    setNewTypeKey(slugifyResourceCode(newTypeName).toLowerCase().replace(/[.-]+/g, '_'));
  }, [newTypeName, newTypeKeyEdited]);

  const createType = async () => {
    const name = newTypeName.trim();
    const key = newTypeKey.trim().toLowerCase();
    if (newTypeBusy) return;
    if (!name) {
      setNewTypeError('Enter a name for the new type.');
      return;
    }
    if (!/^[a-z][a-z0-9_]{0,47}$/.test(key)) {
      setNewTypeError('The key starts with a letter; use lower-case letters, digits and underscore (max 48).');
      return;
    }
    setNewTypeBusy(true);
    setNewTypeError('');
    try {
      await api('/api/v1/resource-types', {
        method: 'POST',
        body: JSON.stringify({ key, name, category: 'CUSTOM' }),
      });
      const option: ResourceTypeOption = { key, name };
      setAvailableTypes((prev) => (prev.some((item) => item.key === key) ? prev : [...prev, option]));
      setType(key);
      setNewTypeOpen(false);
      setNewTypeName('');
      setNewTypeKey('');
      setNewTypeKeyEdited(false);
    } catch (caught) {
      setNewTypeError(translateApiError(caught));
    } finally {
      setNewTypeBusy(false);
    }
  };

  // The suggested code follows the name. A new suggestion replaces the value, so an error about the
  // previous value is stale (R3-HS-04); it is checked again on submit.
  useEffect(() => {
    if (codeUserEdited) return;
    setCode(slugifyResourceCode(name));
    setCodeError('');
  }, [name, codeUserEdited]);

  if (!isOpen) return null;

  const handleLinkExisting = async (candidate: DuplicateCandidate) => {
    if (!parent) {
      setDuplicateError('Choose a parent location first to link an existing asset.');
      return;
    }
    if (!onLinkExisting) {
      setDuplicateError('Linking an existing asset is not available here.');
      return;
    }
    setDuplicateBusy('link');
    setDuplicateError('');
    try {
      await onLinkExisting(candidate.id, parent.id);
      onClose();
    } catch (caught) {
      setDuplicateError(translateApiError(caught));
    } finally {
      setDuplicateBusy(null);
    }
  };

  const handleCloneExisting = async (candidate: DuplicateCandidate) => {
    if (!onCloneExisting) {
      setDuplicateError('Cloning configuration is not available here.');
      return;
    }
    const trimmedName = name.trim();
    const trimmedCode = code.trim();
    const nameIssue = resourceNameProblem(name) || duplicateSiblingName(localResources, parent?.id, name);
    const codeIssue = resourceCodeProblem(code);
    setNameError(nameIssue);
    setCodeError(codeIssue);
    if (nameIssue || codeIssue) {
      setDuplicateError(nameIssue || codeIssue);
      return;
    }
    setDuplicateBusy('clone');
    setDuplicateError('');
    try {
      await onCloneExisting(candidate.id, {
        name: trimmedName,
        code: trimmedCode,
        type: candidate.type_key || type,
        parent_id: parent ? parent.id : null,
        description: description.trim(),
      });
      onClose();
    } catch (caught) {
      setDuplicateError(translateApiError(caught));
    } finally {
      setDuplicateBusy(null);
    }
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setError('');
    setNameError('');
    setCodeError('');

    const trimmedName = name.trim();
    const trimmedCode = code.trim();
    if (create.isRunning()) return;
    const nameIssue = resourceNameProblem(name) || duplicateSiblingName(localResources, parent?.id, name);
    const codeIssue = resourceCodeProblem(code);
    setNameError(nameIssue);
    setCodeError(codeIssue);
    if (nameIssue || codeIssue) {
      document.getElementById(nameIssue ? 'add-resource-name' : 'add-resource-code')?.focus();
      return;
    }
    if (!type) {
      setError('Choose a resource type.');
      return;
    }

    if (!siteChoiceReady) {
      setError('Choose an operational site or confirm its creation.');
      return;
    }
    try {
      await create.run({
        name: trimmedName,
        code: trimmedCode,
        type,
        parent_id: parent ? parent.id : null,
        description: description.trim(),
        ...(type === 'site' || firstArea ? { create_site_timezone: timezone } : {}),
        ...(areaNeedsSite && !firstArea ? { site_id: chosenSiteId } : {}),
      });
      if (firstArea && addAnother) {
        // Refresh the local site choice for a possible second Area in the same dialog.
        setCreateAreaSite(false);
        setSites(null);
        void api<{ items: OperationalSite[] }>('/api/v1/sites')
          .then((res) => setSites(res.items))
          .catch((caught) => setSiteLoadError(translateApiError(caught)));
      }
      if (!addAnother) {
        onClose();
        return;
      }
      // "Add another": keep parent and type, clear the per-resource fields, back to Name.
      setAddedNames((prev) => [...prev, trimmedName]);
      setName('');
      setCode('');
      setCodeUserEdited(false);
      setDescription('');
      setNameError('');
      setCodeError('');
      setError('');
      window.setTimeout(() => document.getElementById('add-resource-name')?.focus(), 0);
    } catch (caught) {
      // R3-HS-02: the server's duplicate-name / duplicate-code error is shown on its field.
      const field = resourceErrorField(caught);
      if (field === 'code') {
        setCodeError(translateApiError(caught));
        document.getElementById('add-resource-code')?.focus();
      } else if (field === 'name') {
        setNameError(translateApiError(caught));
        document.getElementById('add-resource-name')?.focus();
      } else {
        setError(translateApiError(caught));
      }
    }
  };

  const parentLabel = parent ? parent.name : 'Top level';
  const examples = resourceExamples(type);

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
          aria-labelledby="add-resource-title"
          aria-describedby="add-resource-desc"
          tabIndex={-1}
          className="bg-white rounded-xl shadow-2xl border border-slate-200 w-full max-w-2xl overflow-hidden flex flex-col h-[min(90vh,44rem)] outline-none"
        >
          <div className="px-6 py-4 border-b border-slate-100 flex items-center justify-between bg-slate-50">
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-lg bg-red-50 text-[#EF1B24] flex items-center justify-center">
                <FolderPlus className="w-5 h-5" aria-hidden="true" />
              </div>
              <div>
                <h2 id="add-resource-title" className="text-lg font-bold text-slate-900">
                  Add resource
                </h2>
                <p id="add-resource-desc" className="text-xs text-slate-500">
                  Add a level or asset anywhere in your hierarchy, at any depth.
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

          <form id="add-resource-form" onSubmit={handleSubmit} noValidate className="p-6 space-y-4 overflow-y-auto flex-1 min-h-0 text-sm">
            {addedNames.length > 0 && (
              <div
                role="status"
                className="p-2.5 bg-emerald-50 border border-emerald-200 rounded-lg flex items-center gap-2 text-emerald-800 text-xs"
              >
                <CheckCircle2 className="w-4 h-4 shrink-0" aria-hidden="true" />
                <span className="min-w-0 break-words">
                  Added “{addedNames[addedNames.length - 1]}”
                  {addedNames.length > 1 ? ` (${addedNames.length} added in this dialog)` : ''}. Enter the next one.
                </span>
              </div>
            )}
            {error && (
              <div role="alert" className="p-3 bg-red-50 border border-red-200 rounded-lg flex items-center gap-2 text-red-700 text-xs">
                <AlertCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
                <span>{error}</span>
              </div>
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label htmlFor="add-resource-parent" className="block text-xs font-semibold text-slate-700 mb-1">
                  Parent
                </label>
                <select
                  id="add-resource-parent"
                  value={parentId}
                  onChange={(event) => {
                    setParentId(event.target.value);
                    // Duplicate name / code are checked per parent: errors about the old parent are stale.
                    setNameError('');
                    setCodeError('');
                    setError('');
                  }}
                  className={`${FIELD_BASE} ${FIELD_OK}`}
                >
                  <option value={TOP_LEVEL}>Top level (no parent)</option>
                  {parentOptions.map(({ resource }) => (
                    <option key={resource.id} value={resource.id}>
                      {`${resource.name} (${resourceTypeLabel(resource.type)})`}
                    </option>
                  ))}
                </select>
                {parentPath && (
                  <p className="mt-1 text-[11px] text-slate-500 truncate" title={parentPath}>
                    {parentPath}
                  </p>
                )}
              </div>
              <div>
                <label htmlFor="add-resource-type" className="block text-xs font-semibold text-slate-700 mb-1">
                  Type <span className="text-[#EF1B24]">*</span>
                </label>
                <select
                  id="add-resource-type"
                  value={type}
                  onChange={(event) => setType(event.target.value)}
                  className={`${FIELD_BASE} ${FIELD_OK}`}
                >
                  <option value="" disabled>Select a type…</option>
                  {recommended.length > 0 && (
                    <optgroup label={`Suggested under ${resourceTypeLabel(parent?.type).toLowerCase()}`}>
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
                <button
                  type="button"
                  onClick={() => {
                    setNewTypeOpen((open) => !open);
                    setNewTypeError('');
                  }}
                  className="mt-1 inline-flex items-center gap-1 text-[11px] font-semibold text-[#2A82E7] hover:underline"
                >
                  <Plus className="w-3 h-3" aria-hidden="true" />
                  New resource type
                </button>
                {newTypeOpen && (
                  <div className="mt-2 p-2.5 rounded-lg border border-slate-200 bg-slate-50 space-y-2">
                    <div className="grid grid-cols-2 gap-2">
                      <input
                        type="text"
                        value={newTypeName}
                        onChange={(event) => {
                          setNewTypeName(event.target.value);
                          if (newTypeError) setNewTypeError('');
                        }}
                        maxLength={80}
                        placeholder="e.g. Process unit"
                        aria-label="Name of the new resource type"
                        className="h-8 px-2 bg-white border border-slate-200 rounded-md text-xs text-slate-800 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7]"
                      />
                      <input
                        type="text"
                        value={newTypeKey}
                        onChange={(event) => {
                          setNewTypeKey(event.target.value);
                          setNewTypeKeyEdited(true);
                          if (newTypeError) setNewTypeError('');
                        }}
                        maxLength={48}
                        placeholder="process_unit"
                        aria-label="Key of the new resource type"
                        className="h-8 px-2 bg-white border border-slate-200 rounded-md font-mono text-xs text-slate-800 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7]"
                      />
                    </div>
                    {newTypeError ? (
                      <p role="alert" className="text-[11px] text-red-600">
                        {newTypeError}
                      </p>
                    ) : (
                      <p className="text-[11px] text-slate-500">The key is used in imports and paths; it cannot be changed later.</p>
                    )}
                    <div className="flex items-center justify-end gap-2">
                      <button
                        type="button"
                        onClick={() => setNewTypeOpen(false)}
                        disabled={newTypeBusy}
                        className="px-2 py-1 rounded-md text-[11px] font-semibold text-slate-600 hover:bg-slate-200/70"
                      >
                        Cancel
                      </button>
                      <button
                        type="button"
                        onClick={() => void createType()}
                        disabled={newTypeBusy}
                        className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-[#2A82E7] text-white text-[11px] font-semibold hover:bg-[#1f6fca] disabled:opacity-60"
                      >
                        {newTypeBusy ? <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" /> : <Plus className="w-3 h-3" aria-hidden="true" />}
                        Create type
                      </button>
                    </div>
                  </div>
                )}
                {parent && recommended.length === 0 && !newTypeOpen && (
                  <p className="mt-1 text-[11px] text-slate-500">
                    No type is suggested under a {resourceTypeLabel(parent.type).toLowerCase()}; any type can still be used.
                  </p>
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-start">
              <div>
                <label htmlFor="add-resource-name" className="block text-xs font-semibold text-slate-700 mb-1">
                  Name <span className="text-[#EF1B24]">*</span>
                </label>
                <input
                  id="add-resource-name"
                  type="text"
                  data-autofocus
                  maxLength={200}
                  value={name}
                  aria-invalid={Boolean(nameError)}
                  aria-describedby="add-resource-name-hint"
                  onChange={(event) => {
                    setName(event.target.value);
                    // R3-HS-04: an error is about the previous value; it is checked again on blur or submit.
                    if (nameError) setNameError('');
                    if (error) setError('');
                  }}
                  onBlur={() => {
                    // Validate what was typed; an untouched empty field is only reported on submit.
                    if (name) setNameError(resourceNameProblem(name) || duplicateSiblingName(localResources, parent?.id, name));
                  }}
                  placeholder={examples.name}
                  className={`${FIELD_BASE} ${nameError ? FIELD_ERROR : FIELD_OK}`}
                />
                <div id="add-resource-name-hint" className="mt-1 flex items-start justify-between gap-2 text-[11px]">
                  {nameError ? (
                    <span className="text-red-600 font-medium flex items-center gap-1">
                      <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                      <span>{nameError}</span>
                    </span>
                  ) : (
                    <span className="text-slate-500">Shown in the hierarchy and in data models.</span>
                  )}
                  <span className="text-slate-400 shrink-0 tabular-nums" aria-hidden="true">
                    {name.length}/200
                  </span>
                </div>
              </div>
              <div>
                <label htmlFor="add-resource-code" className="block text-xs font-semibold text-slate-700 mb-1">
                  Code <span className="text-[#EF1B24]">*</span>
                </label>
                <input
                  id="add-resource-code"
                  type="text"
                  maxLength={64}
                  value={code}
                  aria-invalid={Boolean(codeError)}
                  aria-describedby="add-resource-code-hint"
                  onChange={(event) => {
                    setCode(event.target.value);
                    setCodeUserEdited(true);
                    if (codeError) setCodeError('');
                    if (error) setError('');
                  }}
                  onBlur={() => {
                    if (codeUserEdited) setCodeError(resourceCodeProblem(code));
                  }}
                  placeholder={examples.code}
                  className={`${FIELD_BASE} font-mono ${codeError ? FIELD_ERROR : FIELD_OK}`}
                />
                {codeError ? (
                  <p id="add-resource-code-hint" className="mt-1 text-[11px] text-red-600 font-medium flex items-center gap-1">
                    <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                    <span>{codeError}</span>
                  </p>
                ) : (
                  <p id="add-resource-code-hint" className="mt-1 text-[11px] text-slate-500">
                    {codeUserEdited ? 'Identifier used in topics and paths.' : 'Suggested from the name. You can change it.'}
                  </p>
                )}
              </div>
            </div>

            <div>
              <label htmlFor="add-resource-description" className="block text-xs font-semibold text-slate-700 mb-1">
                Description
              </label>
              <textarea
                id="add-resource-description"
                rows={2}
                value={description}
                onChange={(event) => setDescription(event.target.value)}
                placeholder="Optional notes about this resource"
                className="w-full px-3 py-2 bg-white border border-slate-200 rounded-lg text-sm text-slate-800 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7]"
              />
            </div>

            {(type === 'site' || areaNeedsSite) && (
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 space-y-2 text-xs text-slate-700">
                <p className="font-semibold text-slate-800">Operational site</p>
                {type === 'site' ? (
                  <p>A site with this name and code will be created together with the resource. Timezone: {timezone}.</p>
                ) : siteLoadError ? (
                  <p role="alert" className="text-red-700">Operational sites could not be loaded: {siteLoadError}. Close and reopen this dialog to try again.</p>
                ) : sites === null ? (
                  <p role="status">Loading operational sites…</p>
                ) : firstArea ? (
                  <label className="flex gap-2 items-start cursor-pointer">
                    <input type="checkbox" checked={createAreaSite} onChange={(event) => setCreateAreaSite(event.target.checked)} className="mt-0.5" />
                    <span>This installation has no operational sites. Create one using this Area’s name and code (timezone: {timezone}).</span>
                  </label>
                ) : (
                  <label htmlFor="add-resource-operational-site" className="block">
                    Choose where this Area belongs.
                    <select id="add-resource-operational-site" value={chosenSiteId} onChange={(event) => setExistingSiteId(event.target.value)} className={`${FIELD_BASE} ${FIELD_OK} mt-1`}>
                      <option value="">Choose an operational site</option>
                      {sites.map((site) => <option key={site.id} value={site.id}>{site.name} ({site.code})</option>)}
                    </select>
                  </label>
                )}
              </div>
            )}

            {duplicates.length > 0 && !duplicateDismissed && (
              <div className="p-3 bg-amber-50 border border-amber-200 rounded-lg space-y-2.5 text-xs" role="region" aria-label="Possible existing resources">
                <div className="flex items-start gap-2">
                  <AlertCircle className="w-4 h-4 text-amber-600 mt-0.5 shrink-0" aria-hidden="true" />
                  <div>
                    <p className="font-semibold text-amber-900">Possible existing asset found</p>
                    <p className="text-amber-800 mt-0.5">
                      A resource with this name or code already exists. A duplicate name does not mean it is the same device. Choose one of the options below, or keep editing to create a separate resource.
                    </p>
                  </div>
                </div>
                {duplicateError && (
                  <p role="alert" className="text-red-700 bg-red-50 border border-red-200 rounded px-2 py-1">{duplicateError}</p>
                )}
                <ul className="space-y-2">
                  {duplicates.slice(0, 3).map((cand) => (
                    <li key={cand.id} className="bg-white border border-amber-200 rounded-lg p-2.5 space-y-1.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-slate-800">
                          {cand.name}{' '}
                          <span className="font-mono text-[11px] text-slate-500">{cand.code}</span>
                        </span>
                        <span className="text-[10px] text-slate-500">
                          {resourceTypeLabel(cand.type_key)}
                          {cand.mirrored
                            ? ` · Mirrored from ${cand.edge_label || 'Edge'}`
                            : ` · ${cand.signal_count || 0} signals · ${cand.model_count || 0} models`}
                        </span>
                      </div>
                      <p className="text-[11px] text-slate-500 truncate" title={cand.path_code || ''}>
                        {cand.path_code || cand.parent_name || 'Top level'}
                      </p>
                      <div className="flex flex-wrap items-center gap-2 pt-0.5">
                        <button
                          type="button"
                          disabled={Boolean(duplicateBusy) || submitting}
                          onClick={() => {
                            setDuplicateDismissed(true);
                            document.getElementById('add-resource-name')?.focus();
                          }}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-slate-200 bg-white text-slate-700 font-semibold hover:bg-slate-50 disabled:opacity-50"
                        >
                          Rename or change code
                        </button>
                        <button
                          type="button"
                          disabled={Boolean(duplicateBusy) || submitting || !parent || !onLinkExisting || Boolean(cand.mirrored) || Boolean(cand.same_parent)}
                          title={
                            !parent
                              ? 'Choose a parent first to link an existing asset'
                              : cand.mirrored
                                ? 'Mirrored Edge assets are read-only'
                                : cand.same_parent
                                  ? 'This asset is already under the selected parent'
                                  : 'Add a secondary reference from the selected parent to this asset'
                          }
                          onClick={() => void handleLinkExisting(cand)}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-slate-200 bg-white text-[#2A82E7] font-semibold hover:bg-blue-50 disabled:opacity-50"
                        >
                          <Link2 className="w-3 h-3" aria-hidden="true" />
                          {duplicateBusy === 'link' ? 'Linking…' : 'Link existing asset'}
                        </button>
                        <button
                          type="button"
                          disabled={Boolean(duplicateBusy) || submitting || !onCloneExisting || Boolean(cand.mirrored)}
                          title={cand.mirrored ? 'Mirrored Edge assets are read-only' : 'Create a new local resource with this configuration (no signals or bindings)'}
                          onClick={() => void handleCloneExisting(cand)}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-slate-200 bg-white text-slate-700 font-semibold hover:bg-slate-50 disabled:opacity-50"
                        >
                          <Copy className="w-3 h-3" aria-hidden="true" />
                          {duplicateBusy === 'clone' ? 'Cloning…' : 'Clone configuration'}
                        </button>
                      </div>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            <p className="text-xs text-slate-500">
              Codes must be unique among the resources directly under{' '}
              <span className="font-semibold text-slate-700">{parentLabel}</span>.
            </p>

          </form>

          <div className="shrink-0 border-t border-slate-100 bg-white px-6 py-4 flex flex-wrap items-center justify-end gap-3">
              <label
                className="mr-auto flex items-center gap-2 text-xs text-slate-600 cursor-pointer select-none"
                title="Keep this dialog open after creating, with the same parent and type"
              >
                <input
                  type="checkbox"
                  checked={addAnother}
                  onChange={(event) => {
                    setAddAnother(event.target.checked);
                    writeAddAnother(event.target.checked);
                  }}
                  className="rounded border-slate-300 text-[#EF1B24] focus:ring-[#EF1B24]/30"
                />
                Add another
              </label>
              <Button type="button" variant="outline" onClick={onClose} disabled={submitting}>
                {addedNames.length ? 'Done' : 'Cancel'}
              </Button>
              <Button type="submit" form="add-resource-form" variant="primary" disabled={submitting || Boolean(duplicateBusy) || !type || !siteChoiceReady}>
                {submitting ? 'Creating…' : 'Create resource'}
              </Button>
          </div>
        </div>
      </div>
    </ModalPortal>
  );
};
