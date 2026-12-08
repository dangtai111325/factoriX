import { ResourceNode } from '../types'

/**
 * ISA-95 CONTAINS adjacency. Guidance only: it orders the suggested types in the UI. The Center
 * validates what a tenant's own model allows, so nothing here may filter a choice away.
 */
export const CONTAINS_PAIRS: ReadonlyArray<readonly [string, string]> = [
  ['enterprise', 'site'],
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
    .filter((item) => !blocked.has(item.id))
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

/** Natural order by name ("Line 2" before "Line 10"), then by code. */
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
