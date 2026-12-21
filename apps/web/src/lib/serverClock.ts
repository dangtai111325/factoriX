/** server_time - Date.now(), from heartbeats and pongs. */
let serverOffsetMs = 0

export function noteServerTime(value: unknown): void {
  if (typeof value !== 'string') return
  const ms = Date.parse(value)
  if (Number.isFinite(ms)) serverOffsetMs = ms - Date.now()
}

/** Server clock minus browser clock (ms), learned from heartbeats/pongs. 0 until known. */
export function getServerOffsetMs(): number {
  return serverOffsetMs
}

/** Server "now" in epoch ms (browser clock corrected by the heartbeat offset). */
export function serverNowMs(): number {
  return Date.now() + serverOffsetMs
}
