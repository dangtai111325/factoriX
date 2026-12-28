/**
 * Studio editing state with undo/redo: a stack of immutable snapshots {name, description, document}.
 * Consecutive edits with the same `coalesce` key within 800 ms (typing in a field, nudging a slider)
 * form one undo step. `dirty` compares the current snapshot id with the last saved one, so undoing back
 * to the saved state clears the indicator.
 */
import { useCallback, useMemo, useState } from 'react';
import type { DashboardDocument } from '../../../features/dashboard/types';

export interface EditorSnapshot {
  id: number;
  name: string;
  description: string;
  document: DashboardDocument;
}

const LIMIT = 100;
const COALESCE_MS = 800;

export interface HistoryState {
  past: EditorSnapshot[];
  present: EditorSnapshot;
  future: EditorSnapshot[];
  lastEdit?: { key: string; at: number };
}

type Edit = (s: EditorSnapshot) => Partial<Omit<EditorSnapshot, 'id'>> | null;
let nextId = 1;

export function applyEdit(h: HistoryState, update: Edit, id: number, at: number, coalesce?: string): HistoryState {
  const patch = update(h.present);
  if (!patch) return h;
  const next = { ...h.present, ...patch, id };
  if (next.name === h.present.name && next.description === h.present.description && next.document === h.present.document) return h;
  const merge = coalesce && h.lastEdit?.key === coalesce && at - h.lastEdit.at < COALESCE_MS && h.past.length > 0;
  const past = merge ? h.past : [...h.past, h.present].slice(-LIMIT);
  return { past, present: next, future: [], lastEdit: coalesce ? { key: coalesce, at } : undefined };
}

export function splitEdits(h: HistoryState): HistoryState {
  return h.lastEdit ? { ...h, lastEdit: undefined } : h;
}

export function undoEdit(h: HistoryState): HistoryState {
  return h.past.length ? { past: h.past.slice(0, -1), present: h.past[h.past.length - 1], future: [h.present, ...h.future] } : h;
}

export function redoEdit(h: HistoryState): HistoryState {
  return h.future.length ? { past: [...h.past, h.present], present: h.future[0], future: h.future.slice(1) } : h;
}

export function useEditorHistory(initial: Omit<EditorSnapshot, 'id'>) {
  const [state, setState] = useState<HistoryState>(() => ({ past: [], present: { ...initial, id: nextId++ }, future: [] }));
  const [savedId, setSavedId] = useState<number>(() => state.present.id);
  const apply = useCallback((update: Edit, coalesce?: string) => {
    const id = nextId++;
    const at = Date.now();
    setState((h) => applyEdit(h, update, id, at, coalesce));
  }, []);

  // Split before sending the PATCH. The user may type again before its acknowledgement arrives.
  const beginSave = useCallback(() => setState(splitEdits), []);
  const undo = useCallback(() => setState(undoEdit), []);
  const redo = useCallback(() => setState(redoEdit), []);

  /** Replace everything (after a reload or a restore): no undo across it. */
  const reset = useCallback((snap: Omit<EditorSnapshot, 'id'>) => {
    const present = { ...snap, id: nextId++ };
    setState({ past: [], present, future: [] });
    setSavedId(present.id);
  }, []);

  /** Mark a snapshot as saved (the server accepted it). */
  const markSaved = useCallback((id: number) => setSavedId(id), []);

  return useMemo(
    () => ({
      present: state.present,
      canUndo: state.past.length > 0,
      canRedo: state.future.length > 0,
      dirty: state.present.id !== savedId,
      apply,
      undo,
      redo,
      reset,
      beginSave,
      markSaved,
    }),
    [state, savedId, apply, undo, redo, reset, beginSave, markSaved],
  );
}

/** Keep edits made while the request is in flight, including on a rejected or conflicting write. */
export async function saveSnapshot<T>(
  history: Pick<ReturnType<typeof useEditorHistory>, 'present' | 'beginSave' | 'markSaved'>,
  write: (snapshot: EditorSnapshot) => Promise<T>,
): Promise<T> {
  const snapshot = history.present;
  history.beginSave();
  const saved = await write(snapshot);
  history.markSaved(snapshot.id);
  return saved;
}
