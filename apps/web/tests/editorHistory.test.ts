import test from 'node:test';
import assert from 'node:assert/strict';
import { applyEdit, splitEdits, undoEdit, redoEdit, type HistoryState } from '../src/pages/15_Dashboards/studio/useEditorHistory';
import type { DashboardDocument } from '../src/features/dashboard/types';

const initial: HistoryState = {
  past: [], future: [], present: { id: 1, name: 'A', description: '', document: {} as DashboardDocument },
};
const nameEdit = (state: HistoryState, name: string, id: number, ms: number) =>
  applyEdit(state, () => ({ name }), id, ms, 'name');

test('Save is a boundary for Undo even before acknowledgement and with a fast subsequent edit', () => {
  const saved = nameEdit(initial, 'AB', 2, 1000);
  const sending = splitEdits(saved);
  const later = nameEdit(sending, 'ABC', 3, 1300);
  assert.equal(undoEdit(later).present.id, 2);
  assert.equal(undoEdit(later).present.name, 'AB');
  assert.equal(redoEdit(undoEdit(later)).present.name, 'ABC');
  // A failed write must leave both changes recoverable. Only markSaved can change the saved id.
  assert.equal(undoEdit(undoEdit(later)).present.id, 1);
});

test('typing still coalesces until the timeout, but not across Undo or Redo', () => {
  const ab = nameEdit(initial, 'AB', 2, 1000);
  const abc = nameEdit(ab, 'ABC', 3, 1300);
  assert.equal(undoEdit(abc).present.name, 'A');
  assert.equal(undoEdit(nameEdit(abc, 'ABCD', 4, 2100)).present.name, 'ABC');
  assert.equal(undoEdit(nameEdit(redoEdit(undoEdit(abc)), 'new', 5, 1400)).present.name, 'ABC');
});
