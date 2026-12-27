// Each origin can return a large mirror. Waiting for one stalled connection
// must not exhaust the wizard's parallel read slots or discard the draft.
export const STRICT_MIRROR_CONCURRENCY = 3;

export async function readStrictCatalog<T>(
  read: (signal: AbortSignal) => Promise<T>,
  timeoutMs = 15_000,
): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const value = await read(controller.signal);
    controller.signal.throwIfAborted();
    return value;
  } catch (error) {
    if (controller.signal.aborted) throw new Error('Request timed out. Check the Center connection and retry.');
    throw error;
  } finally {
    clearTimeout(timer);
  }
}
