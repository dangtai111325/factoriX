import { ResourceNode } from '../types'

/**
 * ISA-95 CONTAINS adjacency. Guidance only: it orders the suggested types in the UI. The Center
 * validates what a tenant's own model allows, so nothing here may filter a choice away.
 */
export const CONTAINS_PAIRS: ReadonlyArray<readonly [string, string]> = [
  ['enterprise', 'site'],
  ['enterprise', 'area'],
  ['area', 'plant'],
  ['site', 'plant'],
  ['site', 'area'],
  ['area', 'zone'],
  ['area', 'line'],
  ['area', 'cell'],
  ['area', 'workshop'],
  ['area', 'machine'],
  ['area', 'utility_system'],
  ['plant', 'zone'],
  ['plant', 'line'],
  ['plant', 'workshop'],
  ['plant', 'machine'],
  ['plant', 'utility_system'],
  ['zone', 'line'],
  ['zone', 'cell'],
  ['zone', 'machine'],
  ['zone', 'workshop'],
  ['line', 'machine'],
  ['line', 'cell'],
  ['line', 'sensor'],
  ['workshop', 'machine'],
  ['workshop', 'cell'],
  ['cell', 'machine'],
  ['cell', 'sensor'],
  ['utility_system', 'sensor'],
  ['utility_system', 'machine'],
]

/** Only a completed impact for this resource can name where children will move. */
export function promotionDestination(
  resourceId: string,
  impact: { resource_id: string; parent_id?: string | null; parent_name?: string | null } | null,
): string | null {
  if (!impact || impact.resource_id !== resourceId) return null
  if (impact.parent_id === null) return 'the top level'
  if (impact.parent_id) return impact.parent_name || 'its parent'
  return null
}

/** Keep a surviving selection even when a previously selected resource disappears. */
export function resolveHierarchySelection(
  resources: ResourceNode[],
  selectedId: string,
  lastShown?: ResourceNode,
): ResourceNode | undefined {
  const active = new Map(resources.map((resource) => [resource.id, resource]))
  return active.get(selectedId)
    || (lastShown && (active.get(lastShown.id) || (lastShown.parentId ? active.get(lastShown.parentId) : undefined)))
    || resources[0]
}

export const REFERENCE_RELATION = 'REFERENCES'

export interface HierarchyTreeNode {
  resource: ResourceNode
  children: HierarchyTreeNode[]
}

/** Child types allowed under a parent type (Add Resource). */
export function allowedChildTypes(parentType: string): string[] {
  const key = parentType.toLowerCase()
  return CONTAINS_PAIRS.filter(([parent]) => parent === key).map(([, child]) => child)
}

/** Parent types that are commonly used for the given child type (a hint, never a rule). */
export function allowedParentTypes(childType: string): string[] {
  const key = childType.toLowerCase()
  return CONTAINS_PAIRS.filter(([, child]) => child === key).map(([parent]) => parent)
}

/** True when parentType commonly contains childType per ISA-95 adjacency. A hint, never a gate. */
export function isValidParentFor(childType: string, parentType: string): boolean {
  const child = childType.toLowerCase()
  const parent = parentType.toLowerCase()
  return CONTAINS_PAIRS.some(([p, c]) => p === parent && c === child)
}

/** True when `candidateId` sits anywhere below `ancestorId` (or is the ancestor itself). */
export function isWithinSubtree(
  all: ResourceNode[],
  ancestorId: string,
  candidateId: string,
): boolean {
  const byId = new Map(all.map((item) => [item.id, item]))
  const seen = new Set<string>()
  let cursor: ResourceNode | undefined = byId.get(candidateId)
  while (cursor && !seen.has(cursor.id)) {
    if (cursor.id === ancestorId) return true
    seen.add(cursor.id)
    cursor = cursor.parentId ? byId.get(cursor.parentId) : undefined
  }
  return false
}

/**
 * Parents a resource may be moved under: every resource except itself and its own descendants
 * (a cycle). Type compatibility is a hint in the UI; the Center decides what is valid.
 */
export function possibleParents(all: ResourceNode[], resourceId: string): ResourceNode[] {
  const blocked = descendantIds(all, resourceId)
  return all
    .filter((item) => !blocked.has(item.id) && !isMirroredResource(item))
    .slice()
    .sort(compareResourcesByName)
}

/** Collect id of resource and all descendants (for cycle prevention). */
export function descendantIds(all: ResourceNode[], rootId: string): Set<string> {
  const children = new Map<string, string[]>()
  for (const item of all) {
    if (!item.parentId) continue
    const list = children.get(item.parentId) || []
    list.push(item.id)
    children.set(item.parentId, list)
  }
  const keep = new Set<string>()
  const walk = (id: string) => {
    keep.add(id)
    for (const childId of children.get(id) || []) walk(childId)
  }
  walk(rootId)
  return keep
}

const NATURAL = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })

/** Natural order by name ("Item 2" before "Item 10"), then by code. */
export function compareResourcesByName(a: ResourceNode, b: ResourceNode): number {
  return NATURAL.compare(a.name || '', b.name || '') || NATURAL.compare(a.code || '', b.code || '')
}

export function childrenOf(all: ResourceNode[], parentId: string): ResourceNode[] {
  return all.filter((r) => r.parentId === parentId).sort(compareResourcesByName)
}

export function hasChildren(all: ResourceNode[], resourceId: string): boolean {
  return all.some((r) => r.parentId === resourceId)
}

function sortByName(a: ResourceNode, b: ResourceNode): number {
  return compareResourcesByName(a, b)
}

/** Build a sorted forest from flat resources keyed by parentId. */
export function buildResourceTree(resources: ResourceNode[]): HierarchyTreeNode[] {
  const idSet = new Set(resources.map((r) => r.id))
  const byParent = new Map<string, ResourceNode[]>()

  for (const r of resources) {
    const parentKey =
      r.parentId && idSet.has(r.parentId) ? r.parentId : ''
    const list = byParent.get(parentKey) || []
    list.push(r)
    byParent.set(parentKey, list)
  }

  for (const list of byParent.values()) {
    list.sort(sortByName)
  }

  const build = (parentKey: string): HierarchyTreeNode[] =>
    (byParent.get(parentKey) || []).map((resource) => ({
      resource,
      children: build(resource.id),
    }))

  return build('')
}

/**
 * When filtering, keep matching nodes and all ancestors so context remains visible.
 */
export function filterResourcesWithAncestors(
  resources: ResourceNode[],
  searchTerm: string,
): ResourceNode[] {
  const term = searchTerm.trim().toLowerCase()
  if (!term) return resources

  const byId = new Map(resources.map((r) => [r.id, r]))
  const keep = new Set<string>()

  for (const r of resources) {
    const matches =
      r.name.toLowerCase().includes(term) || r.code.toLowerCase().includes(term)
    if (!matches) continue
    let cursor: ResourceNode | undefined = r
    const seen = new Set<string>()
    while (cursor && !seen.has(cursor.id)) {
      seen.add(cursor.id)
      keep.add(cursor.id)
      cursor = cursor.parentId ? byId.get(cursor.parentId) : undefined
    }
  }

  return resources.filter((r) => keep.has(r.id))
}

/** Ancestor chain from root → node (inclusive), for expand-path. */
export function ancestorPath(resources: ResourceNode[], resourceId: string): string[] {
  const byId = new Map(resources.map((r) => [r.id, r]))
  const path: string[] = []
  const seen = new Set<string>()
  let cursor = byId.get(resourceId)
  while (cursor && !seen.has(cursor.id)) {
    seen.add(cursor.id)
    path.unshift(cursor.id)
    cursor = cursor.parentId ? byId.get(cursor.parentId) : undefined
  }
  return path
}

/** Generate a code preview from a display name (mirrors AppContext codeFrom). */
export function codePreviewFromName(name: string): string {
  const raw = name
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[^A-Za-z0-9._-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 64)
  if (!raw) return ''
  return /^[A-Za-z0-9]/.test(raw) ? raw : `R-${raw}`.slice(0, 64)
}

export const FORBIDDEN_NAME_CHARS = /[/#+$]/

export function validateResourceName(name: string): string | null {
  const trimmed = name.trim()
  if (!trimmed) return 'Resource name is required.'
  if (FORBIDDEN_NAME_CHARS.test(trimmed)) {
    return 'Resource names cannot contain /, #, +, or $.'
  }
  return null
}

// ------------------------------------------------------------------------------------------------
// Mirrored / read-only resources and deduplicated lists
// ------------------------------------------------------------------------------------------------

/** True when the resource came from an Edge mirror and must be treated as read-only. */
export function isMirroredResource(resource: object | null | undefined): boolean {
  if (!resource) return false
  const row = resource as Record<string, unknown>
  if (row.mirrored === true || row.mirrored === 'true') return true
  if (row.read_only === true || row.read_only === 'true') return true
  if (row.readOnly === true || row.readOnly === 'true') return true
  const attrs = row.attributes
  if (attrs && typeof attrs === 'object') {
    const raw = attrs as Record<string, unknown>
    if (raw.read_only === 'true' || raw.read_only === true || raw.readOnly === 'true' || raw.readOnly === true) {
      return true
    }
  }
  return false
}

/** Remove duplicate rows by id while preserving order (a shared asset counts once). */
export function uniqueResourcesById<T extends { id: string }>(items: T[]): T[] {
  const seen = new Set<string>()
  const out: T[] = []
  for (const item of items) {
    if (!item.id || seen.has(item.id)) continue
    seen.add(item.id)
    out.push(item)
  }
  return out
}

// ------------------------------------------------------------------------------------------------
// Secondary REFERENCES edges (do not affect primary containment, counts or inheritance)
// ------------------------------------------------------------------------------------------------

export interface ResourceRelationEdge {
  id: string
  from_id: string
  to_id: string
  relation_code: string
  valid_from?: string | null
  valid_to?: string | null
  from_name?: string
  from_code?: string
  from_path?: string
  to_name?: string
  to_code?: string
  to_path?: string
  reference_path?: string
}

export function activeReferenceEdges(edges: ResourceRelationEdge[]): ResourceRelationEdge[] {
  return edges.filter((edge) => edge.relation_code === REFERENCE_RELATION && !edge.valid_to)
}

export function outgoingReferences(edges: ResourceRelationEdge[], resourceId: string): ResourceRelationEdge[] {
  return activeReferenceEdges(edges).filter((edge) => edge.from_id === resourceId)
}

export function incomingReferences(edges: ResourceRelationEdge[], resourceId: string): ResourceRelationEdge[] {
  return activeReferenceEdges(edges).filter((edge) => edge.to_id === resourceId)
}

/** Human-readable primary path from root → resource (falls back to code/id). */
export function resourceDisplayPath(resources: ResourceNode[], resourceId: string): string {
  const byId = new Map(resources.map((r) => [r.id, r]))
  const path = ancestorPath(resources, resourceId)
  if (path.length) return path.map((id) => byId.get(id)?.name || id).join(' › ')
  const hit = byId.get(resourceId)
  return hit ? hit.name || hit.code : resourceId
}

export interface ReferencePathItem {
  relationId: string
  anchorId: string
  anchorName: string
  anchorPath: string
  targetId: string
  targetName: string
  path: string
}

/** All secondary paths that point at `targetId` via REFERENCES, never merged into primary counts. */
export function referencePathsFor(
  resources: ResourceNode[],
  edges: ResourceRelationEdge[],
  targetId: string,
): ReferencePathItem[] {
  const byId = new Map(resources.map((r) => [r.id, r]))
  const target = byId.get(targetId)
  const targetName = target?.name || targetId
  return incomingReferences(edges, targetId).map((edge) => {
    const anchor = byId.get(edge.from_id)
    const anchorName = anchor?.name || edge.from_name || edge.from_id
    const anchorPath = edge.from_path || resourceDisplayPath(resources, edge.from_id)
    return {
      relationId: edge.id,
      anchorId: edge.from_id,
      anchorName,
      anchorPath,
      targetId,
      targetName,
      path: `${anchorPath} → ${targetName}`,
    }
  })
}

// ------------------------------------------------------------------------------------------------
// Typed attributes and inheritance helpers (mirrors domain/resources.py invariants)
// ------------------------------------------------------------------------------------------------

export type AttributeType = 'text' | 'number' | 'boolean' | 'date' | 'enum'

export const ATTRIBUTE_TYPES: ReadonlyArray<{ value: AttributeType; label: string }> = [
  { value: 'text', label: 'Text' },
  { value: 'number', label: 'Number' },
  { value: 'boolean', label: 'Boolean' },
  { value: 'date', label: 'Date' },
  { value: 'enum', label: 'Enum' },
]

export interface EffectiveAttributeDto {
  key: string
  type: AttributeType | string
  value?: unknown
  unit?: string | null
  options?: string[] | null
  inherit?: boolean
  defined_locally?: boolean
  local?: boolean
  inherited?: boolean
  overridden?: boolean
  has_value?: boolean
  legacy?: boolean
  source_resource_id?: string | null
  source_resource_name?: string | null
  inherited_value?: unknown
  inherited_from_id?: string | null
  inherited_from_name?: string | null
}

export interface TypedAttributeInput {
  key: string
  type: AttributeType
  value?: unknown
  inherit: boolean
  unit?: string | null
  options?: string[] | null
  reset_to_inherited?: boolean
}

export interface AttributeEditorRow {
  key: string
  type: AttributeType
  valueText: string
  inherit: boolean
  unit: string
  optionsText: string
  hasLocal: boolean
  definedLocally: boolean
  resetToInherited: boolean
  inheritedValueText: string
  inheritedFromName?: string | null
}

export function inferAttributeType(value: unknown): AttributeType {
  if (typeof value === 'boolean') return 'boolean'
  if (typeof value === 'number') return 'number'
  return 'text'
}

export function formatAttributeValue(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  if (typeof value === 'number') return String(value)
  if (typeof value === 'string') return value
  try {
    return JSON.stringify(value)
  } catch {
    return String(value)
  }
}

const DATE_VALUE_RE = /^\d{4}-\d{2}-\d{2}$/

export function parseAttributeInput(
  type: AttributeType,
  rawText: string,
  options?: string[] | null,
): { ok: true; value: unknown | undefined } | { ok: false; error: string } {
  const trimmed = rawText.trim()
  if (!trimmed) return { ok: true, value: undefined }
  if (type === 'text') return { ok: true, value: rawText }
  if (type === 'number') {
    const parsed = Number(trimmed)
    if (!Number.isFinite(parsed)) return { ok: false, error: 'Enter a valid number.' }
    return { ok: true, value: parsed }
  }
  if (type === 'boolean') {
    if (trimmed === 'true' || trimmed === '1') return { ok: true, value: true }
    if (trimmed === 'false' || trimmed === '0') return { ok: true, value: false }
    return { ok: false, error: 'Choose true or false.' }
  }
  if (type === 'date') {
    if (!DATE_VALUE_RE.test(trimmed)) return { ok: false, error: 'Enter a date as YYYY-MM-DD.' }
    const probe = new Date(`${trimmed}T00:00:00Z`)
    if (Number.isNaN(probe.getTime()) || probe.toISOString().slice(0, 10) !== trimmed) {
      return { ok: false, error: 'Enter a valid calendar date.' }
    }
    return { ok: true, value: trimmed }
  }
  const allowed = (options || []).map((item) => item.trim()).filter(Boolean)
  if (!allowed.includes(trimmed)) {
    return { ok: false, error: allowed.length ? `Choose one of: ${allowed.join(', ')}.` : 'Add enum options first.' }
  }
  return { ok: true, value: trimmed }
}

function parseOptionsText(optionsText: string): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const part of optionsText.split(',')) {
    const text = part.trim()
    if (!text || seen.has(text)) continue
    seen.add(text)
    out.push(text)
  }
  return out
}

/** Convert editor rows into the PATCH `attributes` payload, skipping untouched inherited rows. */
export function buildAttributesPayload(
  rows: AttributeEditorRow[],
): { ok: true; attributes: TypedAttributeInput[] } | { ok: false; error: string } {
  const seen = new Set<string>()
  const attributes: TypedAttributeInput[] = []
  for (const row of rows) {
    const key = row.key.trim()
    if (!key) continue
    if (key.startsWith('_')) return { ok: false, error: `Attribute names cannot start with "_" (${key}).` }
    if (key.length > 64) return { ok: false, error: `Attribute name "${key}" is longer than 64 characters.` }
    if (seen.has(key)) return { ok: false, error: `The attribute "${key}" is listed twice.` }
    seen.add(key)
    const options = row.type === 'enum' ? parseOptionsText(row.optionsText) : null
    if (row.type === 'enum' && (!options || options.length === 0)) {
      return { ok: false, error: `Add at least one option for "${key}".` }
    }
    const unit = row.unit.trim() || null
    const inheritedOnly = !row.hasLocal && !row.definedLocally
    const valueUnchanged = row.valueText === row.inheritedValueText
    if (row.resetToInherited) {
      if (inheritedOnly) continue
      attributes.push({
        key,
        type: row.type,
        inherit: row.inherit,
        unit,
        options,
        reset_to_inherited: true,
      })
      continue
    }
    if (!row.hasLocal && !row.resetToInherited && valueUnchanged) {
      if (!row.definedLocally) continue
      attributes.push({
        key,
        type: row.type,
        inherit: row.inherit,
        unit,
        options,
        reset_to_inherited: true,
      })
      continue
    }
    const parsed = parseAttributeInput(row.type, row.valueText, options)
    if (!parsed.ok) return { ok: false, error: `"${key}": ${parsed.error}` }
    if (parsed.value === undefined) {
      if (inheritedOnly) continue
      attributes.push({
        key,
        type: row.type,
        inherit: row.inherit,
        unit,
        options,
        reset_to_inherited: true,
      })
      continue
    }
    if (inheritedOnly && valueUnchanged) {
      continue
    }
    attributes.push({
      key,
      type: row.type,
      inherit: row.inherit,
      unit,
      options,
      value: parsed.value,
    })
  }
  return { ok: true, attributes }
}

/** Undo must present the version this move committed, even if a later reload shows a newer edit. */
export function confirmedMove(
  resource: ResourceNode,
  parentId: string,
  receipt?: { id: string; parent_id: string; version: number } | null,
): ResourceNode | undefined {
  if (receipt?.id !== resource.id || receipt.parent_id !== parentId) return undefined
  if (!Number.isSafeInteger(receipt.version) || receipt.version !== Number(resource.attributes?.version || 1) + 1) return undefined
  return { ...resource, parentId, attributes: { ...resource.attributes, version: String(receipt.version) } }
}

/** An undo is conditional on the original move, never a fresh move using someone else's revision. */
export async function undoResourceMove(
  moved: ResourceNode,
  previousParent: string,
  read: (id: string) => Promise<{ id: string; parent_id: string | null; version: number }>,
  move: (node: ResourceNode, parentId: string) => Promise<{ success: boolean; error?: string }>,
): Promise<{ success: boolean; error?: string }> {
  const current = await read(moved.id)
  if (!current || current.id !== moved.id || current.parent_id !== moved.parentId
    || current.version !== Number(moved.attributes?.version)) {
    return { success: false, error: 'The resource changed after the move. Review its current location before moving it again.' }
  }
  // The server checks this same receipt version under the hierarchy lock if an edit races the read.
  return move(moved, previousParent)
}

/** Only an unconfirmed POST belongs in the creation dialog's error state. Reload is a read. */
export async function confirmResourceCreation(
  receipt: { id: string } | null,
  reloadScope?: () => Promise<void>,
): Promise<{ id: string; reloadFailed: boolean }> {
  const id = receipt?.id?.trim()
  if (!id) throw new Error('Creation could not be confirmed. Reload the model before trying again.')
  try {
    await reloadScope?.()
    return { id, reloadFailed: false }
  } catch {
    return { id, reloadFailed: true }
  }
}
