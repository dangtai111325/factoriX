import { SAMPLE_MS_MAX, SAMPLE_MS_MIN } from '../types';

export function validateBasics(name: string, nameTaken: boolean, nameConflict: string | null, sampleMs: number) {
  const trimmed = name.trim();
  let nameError = nameConflict;
  if (!trimmed) nameError = 'Name is required.';
  else if (trimmed.length > 200) nameError = 'At most 200 characters.';
  else if (nameTaken) nameError = 'Another data model already uses this name.';

  let sampleError: string | null = null;
  if (!Number.isFinite(sampleMs) || sampleMs < SAMPLE_MS_MIN) sampleError = `At least ${SAMPLE_MS_MIN} ms (0.2 s).`;
  else if (sampleMs > SAMPLE_MS_MAX) sampleError = 'At most 1 hour (3600 s).';

  return { nameError, sampleError };
}
