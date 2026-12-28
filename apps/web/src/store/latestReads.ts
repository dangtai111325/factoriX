/** Visibility of a latest-value read is separate from a signal's own quality verdict. */
export type LatestReadReason = 'LATEST_READ_PENDING' | 'LATEST_READ_TIMEOUT' | 'LATEST_READ_FAILED'
type Row = Record<string, unknown>
type Slot = {
  pendingSince: number
  settled: boolean
  busy: boolean
  pushes: number
  pushedAt?: number
  checkedAt?: number
  group: number
  failures: number
  retryAt: number
}

const CHUNK = 100
const MAX_IN_FLIGHT = 4
const CHECK_GROUPS = 4
const RECENT_PUSH_MS = 30_000
const RECHECK_MS = CHECK_GROUPS * RECENT_PUSH_MS
const POLL_FRESH_MS = 2_000

function recent(at: number | undefined, now: number, limit: number) {
  return at !== undefined && now >= at && now - at < limit
}

/** Keep the existing acquired-time/epoch merge in AppContext. This tracks only request coverage.
 * Each re-added ID gets a different slot, so an old response cannot populate a new catalog entry. */
export class LatestReads {
  private slots = new Map<string, Slot>()
  private running = 0
  private nextGroup = 0
  private audit = 0
  private waiters: Array<() => void> = []

  private visible = new Set<string>()

  /** The catalog can reorder the next read, never extend its scope or issue extra requests. */
  prioritize = (ids: string[]) => {
    const visible = new Set(ids)
    this.visible = visible
    return () => { if (this.visible === visible) visible.clear() }
  }

  reconcile(ids: string[]) {
    const next = new Map<string, Slot>()
    const now = Date.now()
    for (const id of ids) {
      next.set(id, this.slots.get(id) ?? {
        pendingSince: now, settled: false, busy: false, pushes: 0, failures: 0, retryAt: 0,
        group: this.nextGroup++ % CHECK_GROUPS,
      })
    }
    this.slots = next
  }

  /** Losing an established socket invalidates its confirmations, not its
   * last known values. The UI shows STALE until REST or a new push confirms.
   * Replace slots so an in-flight reply from before the loss cannot settle them. */
  disconnected() {
    const now = Date.now()
    for (const [id, { group }] of this.slots) {
      this.slots.set(id, {
        pendingSince: now, settled: false, busy: false, pushes: 0, failures: 0, retryAt: 0, group,
      })
    }
  }

  /** A subscription acknowledgement is not evidence that data arrived. */
  recentPush(id: string, now: number, limit: number) {
    return recent(this.slots.get(id)?.pushedAt, now, limit)
  }

  /** Only periodic catalog reloads may omit reads. A normal refresh, stream
   * loss marker, or catalog change still schedules a complete reconciliation.
   * Rotate 1/4 of active push IDs per round, and recheck silent IDs earlier.
   * Non-pushed IDs are already polled every 1.5–2 seconds. */
  periodicIds(ids: string[], pushed: ReadonlySet<string>, now = Date.now()) {
    const group = this.audit++ % CHECK_GROUPS
    return ids.filter(id => {
      const slot = this.slots.get(id)
      if (!slot?.settled) return true
      if (!pushed.has(id)) return !recent(slot.checkedAt, now, POLL_FRESH_MS)
      return slot.group === group || !recent(slot.checkedAt, now, RECHECK_MS)
        || !recent(slot.pushedAt, now, RECENT_PUSH_MS)
    })
  }

  reason(id: string, now = Date.now()): LatestReadReason | undefined {
    const slot = this.slots.get(id)
    if (!slot || slot.settled) return undefined
    if (slot.failures) return 'LATEST_READ_FAILED'
    return now - slot.pendingSince >= 30_000 ? 'LATEST_READ_TIMEOUT' : 'LATEST_READ_PENDING'
  }

  /** Called even for an unchanged push, after the epoch and acquisition guards have accepted it. */
  pushed(id: string) {
    const slot = this.slots.get(id)
    if (!slot) return false
    const changed = !slot.settled
    slot.pushes++
    slot.pushedAt = Date.now()
    slot.settled = true
    slot.retryAt = slot.failures = 0
    return changed
  }

  private async limited(work: () => Promise<void>) {
    if (this.running < MAX_IN_FLIGHT) this.running++
    else await new Promise<void>((resolve) => this.waiters.push(resolve))
    try {
      await work()
    } finally {
      const next = this.waiters.shift()
      if (next) next()
      else this.running--
    }
  }

  async read(
    ids: string[],
    getPage: (chunk: string[]) => Promise<{ items: Row[] }>,
    apply: (id: string, row: Row | undefined, pushDuringRead: boolean) => boolean,
    notify: () => void,
  ) {
    const now = Date.now()
    type Selected = { id: string; slot: Slot; pushes: number }
    const visible: Selected[] = []
    const unread: Selected[] = []
    const verified: Selected[] = []
    for (const id of ids) {
      const slot = this.slots.get(id)
      if (!slot || slot.busy || now < slot.retryAt) continue
      slot.busy = true
      const queue = this.visible.has(id) ? visible : slot.settled ? verified : unread
      queue.push({ id, slot, pushes: slot.pushes })
    }
    const selected = visible.concat(unread, verified)
    const tasks: Promise<void>[] = []
    for (let start = 0; start < selected.length; start += CHUNK) {
      const chunk = selected.slice(start, start + CHUNK)
      tasks.push(this.limited(async () => {
        const active = chunk.filter(({ id, slot }) => slot === this.slots.get(id))
        if (!active.length) return
        let rows: Map<string, Row> | undefined
        try {
          const result = await getPage(active.map(({ id }) => id))
          if (Array.isArray(result?.items)) rows = new Map(result.items.map((row) => [String(row.signal_id), row]))
        } catch {
          // A failed chunk is neither a successful empty page nor a verdict about the instruments.
        }
        let changed = false
        for (const { id, slot, pushes } of active) {
          if (slot !== this.slots.get(id)) continue
          slot.busy = false
          const pushed = pushes !== slot.pushes
          if (rows) {
            slot.checkedAt = Date.now()
            const row = rows.get(id)
            if (!row && pushed) continue
            if (apply(id, row, pushed) || !slot.settled) changed = true
            slot.settled = true
            slot.retryAt = slot.failures = 0
          } else if (!pushed) {
            if (!slot.failures) changed = true
            slot.settled = false
            slot.failures++
            slot.retryAt = Date.now() + Math.min(30_000, 2000 * 2 ** Math.min(slot.failures - 1, 4))
          }
        }
        if (changed) notify()
      }))
    }
    await Promise.all(tasks)
  }
}
