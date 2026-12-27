import type { DuplicateOutcome } from './types';

export interface ApprovedCopy {
  name: string;
  fingerprint: string;
}

/** Every selected target must have one checked result. Never infer IDs from array position. */
export function copyPlan(targets: string[], outcomes: DuplicateOutcome[]): Record<string, ApprovedCopy> {
  const expected = new Set(targets);
  const approved: Record<string, ApprovedCopy> = {};
  for (const item of outcomes) {
    if (!item.targetId || !expected.delete(item.targetId) || !item.createdName || !item.fingerprint ||
        !/^[0-9a-f]{64}$/.test(item.fingerprint)) {
      throw new Error('The server could not verify each target. Reopen the copy dialog and check the target mappings.');
    }
    approved[item.targetId] = { name: item.createdName, fingerprint: item.fingerprint };
  }
  if (expected.size) throw new Error('Some target checks are missing. Review the target list again.');
  return approved;
}

export function confirmCopies(targets: string[], rows: DuplicateOutcome[]) {
  const expected = new Set(targets);
  for (const item of rows) {
    if (!item.targetId || !expected.delete(item.targetId) || (!item.skipped && !item.createdId)) {
      throw new Error('Some copies were not confirmed. Check the catalog before retrying.');
    }
  }
  if (expected.size) throw new Error('Check the catalog for missing copies before retrying.');
}
