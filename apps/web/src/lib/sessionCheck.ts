// A rejected data request may have started before the current login.
// Only the session endpoint can confirm that this tab should return to sign-in.
const listeners = new Set<() => void>()

export function reportSessionRejection(status: number, code: string) {
  if (status === 401 && (code === 'SESSION_EXPIRED' || code === 'UNAUTHENTICATED')) {
    for (const check of listeners) check()
  }
}

export function watchSession<T extends { user?: unknown }>(
  read: () => Promise<T>,
  onGuest: (platform: T) => void,
) {
  let active = true
  let pending = false
  const check = async () => {
    if (pending) return
    pending = true
    try {
      const platform = await read()
      if (active && platform.user === null) onGuest(platform)
    } catch {
      // A network failure is not evidence of logout. A later rejection can retry.
    } finally {
      pending = false
    }
  }
  listeners.add(check)
  return () => {
    active = false
    listeners.delete(check)
  }
}
