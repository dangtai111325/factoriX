/** Browser and Vite errors raised when a requested code-split file cannot be loaded. */
const MODULE_LOAD_FAILURE = /failed to fetch dynamically imported module|error loading dynamically imported module|importing a module script failed|unable to preload css|loading (?:css )?chunk [^\n]* failed|failed to load module script/i;

export class LazyModuleLoadError extends Error {
  constructor() {
    // The original browser message can contain a URL. Keep it out of application logs and UI.
    super('A required application file could not be loaded.');
    this.name = 'LazyModuleLoadError';
  }
}

export function isLazyModuleLoadError(error: unknown): boolean {
  if (error instanceof LazyModuleLoadError) return true;
  if (typeof error === 'string') return MODULE_LOAD_FAILURE.test(error);
  if (error instanceof Error) return error.name === 'ChunkLoadError' || MODULE_LOAD_FAILURE.test(error.message);
  return false;
}

/** A rejected React.lazy loader is cached until a new document is opened. */
export async function loadLazyModule<T>(load: () => Promise<T>): Promise<T> {
  try {
    return await load();
  } catch (error) {
    if (isLazyModuleLoadError(error)) throw new LazyModuleLoadError();
    throw error;
  }
}
