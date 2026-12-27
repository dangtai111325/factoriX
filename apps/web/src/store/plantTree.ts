import type { ResourceNode } from '../types'

export const SITE_TYPE_KEYS = new Set(['site', 'plant'])

/** Index parent and child edges once per metadata load. Retain the existing
 * scope rule: ancestors, descendants and assets not assigned to any site. */
export function plantTree(all: ResourceNode[]) {
  const byId = new Map(all.map(item => [item.id, item]))
  const children = new Map<string, string[]>()
  for (const { id, parentId } of all) {
    if (!parentId) continue
    const ids = children.get(parentId) || []
    ids.push(id)
    children.set(parentId, ids)
  }
  const sites = new Map<string, ResourceNode | undefined>()
  function nearest(id: string) {
    let cursor = byId.get(id)
    const visited = new Set<string>()
    while (cursor && !sites.has(cursor.id) && !visited.has(cursor.id)) {
      if (SITE_TYPE_KEYS.has(cursor.type)) {
        sites.set(cursor.id, cursor)
        break
      }
      visited.add(cursor.id)
      cursor = cursor.parentId ? byId.get(cursor.parentId) : undefined
    }
    const found = cursor ? sites.get(cursor.id) : undefined
    for (const node of visited) sites.set(node, found)
    return found
  }

  function scope(plantId: string) {
    const keep = new Set<string>()
    const pending = [plantId]
    while (pending.length) {
      const id = pending.pop()!
      if (keep.has(id)) continue
      keep.add(id)
      for (const child of children.get(id) || []) pending.push(child)
    }
    let parent = byId.get(plantId)?.parentId
    while (parent && !keep.has(parent)) {
      keep.add(parent)
      parent = byId.get(parent)?.parentId
    }
    return all.filter(item => keep.has(item.id) || !nearest(item.id))
  }

  /** Fold descendant totals from leaves up. Counts include each site itself.
   * Each remaining component is a parent cycle. Count its members and
   * attached branches once without recursive traversal. */
  function descendantCounts() {
    const counts = new Map<string, number>()
    const pending = new Map<string, number>()
    const leaves: string[] = []
    for (const { id } of all) {
      counts.set(id, 1)
      const n = children.get(id)?.length || 0
      if (n) pending.set(id, n)
      else leaves.push(id)
    }
    while (leaves.length) {
      const id = leaves.pop()!
      const parent = byId.get(id)?.parentId
      if (!parent || !pending.has(parent)) continue
      counts.set(parent, counts.get(parent)! + counts.get(id)!)
      const remaining = pending.get(parent)! - 1
      if (remaining) pending.set(parent, remaining)
      else {
        pending.delete(parent)
        leaves.push(parent)
      }
    }
    for (const start of pending.keys()) {
      const cycle: string[] = []
      let id: string | undefined = start
      let total = 0
      while (id && pending.delete(id)) {
        cycle.push(id)
        total += counts.get(id)!
        id = byId.get(id)?.parentId
      }
      for (const member of cycle) counts.set(member, total)
    }
    return counts
  }
  return { byId, nearest, scope, descendantCounts }
}

export function scopeToPlant(all: ResourceNode[], plantId: string): ResourceNode[] {
  return plantId ? plantTree(all).scope(plantId) : all
}
