import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useLeaveGuard } from '../../06_AddDataWizard/useLeaveGuard';
import { Dialog } from '../../13_DataModels/ui';
import { dashboardWriteUnconfirmed, errorInfo, getDashboard, patchDashboard } from '../../../features/dashboard/api';
import { useSourceNavigation } from '../../../features/dashboard/components/SourcePicker';
import { WidgetCell } from '../../../features/dashboard/components/WidgetCell';
import { newBinding, normalizeDocument, optionIssues } from '../../../features/dashboard/document';
import { editablePanel, panelDocument } from '../../../features/dashboard/panel';
import { useRuntime } from '../../../features/dashboard/runtime/RuntimeProvider';
import { useSourceCatalog } from '../../../features/dashboard/sources';
import { themeStyle } from '../../../features/dashboard/theme';
import type { DashboardDetail, DashboardWidget, SourceItem } from '../../../features/dashboard/types';
import { Inspector, type InspectorTab } from './Inspector';
import { DataPanel } from './LeftPanels';

interface Props {
  dashboardId: string;
  published: DashboardWidget;
  onClose: () => void;
  onSaved: () => void;
}

export default function PanelEditor({ dashboardId, published, onClose, onSaved }: Props) {
  const { defs, limits, theme } = useRuntime();
  const navigation = useSourceNavigation();
  const catalog = useSourceCatalog();
  const [draft, setDraft] = useState<DashboardDetail | null>(null);
  const [edited, setEdited] = useState<DashboardWidget | null>(null);
  const [tab, setTab] = useState<InspectorTab>('general');
  const [sources, setSources] = useState(false);
  const savingRef = useRef(false);
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useState('');
  const [discard, setDiscard] = useState(false);

  useEffect(() => {
    const ctrl = new AbortController();
    getDashboard(dashboardId, ctrl.signal).then((detail) => {
      if (ctrl.signal.aborted) return;
      if (detail.archived_at || !editablePanel(detail.document, published)) {
        setError('This panel is no longer available in the current draft. Review the dashboard in Studio.');
      } else setDraft(detail);
    }).catch((e) => {
      if (!ctrl.signal.aborted) setError(errorInfo(e).message);
    });
    return () => ctrl.abort();
  }, [dashboardId, published]);

  const doc = useMemo(() => draft && normalizeDocument(draft.document), [draft]);
  const initial = doc && editablePanel(doc, published);
  const panel = edited ?? initial;
  const def = panel ? defs.get(panel.type) : undefined;
  const dirty = !!edited && JSON.stringify(edited) !== JSON.stringify(initial);
  const guard = useLeaveGuard(dirty);
  const confirming = discard || !!guard.pending;
  const invalid = panel && optionIssues(panel).some((issue) => issue.severity === 'error');
  const close = () => {
    if (saving) return;
    if (confirming) {
      guard.cancel();
      setDiscard(false);
    } else if (dirty) setDiscard(true);
    else onClose();
  };

  const save = async () => {
    if (!draft || !edited || !dirty || savingRef.current || conflict || invalid) return;
    savingRef.current = true;
    setSaving(true);
    setError('');
    try {
      await patchDashboard(dashboardId, { version: draft.version, document: panelDocument(draft.document, edited) });
      guard.allowNext();
      onSaved();
    } catch (e) {
      const info = errorInfo(e);
      if (info.status === 409) {
        setConflict(true);
        setError('The draft changed while you were editing. Close and reopen this panel to review the latest draft. Nothing was overwritten.');
      } else if (dashboardWriteUnconfirmed(e)) {
        setError('Save unconfirmed. Keep this panel open and check the draft in another tab before retrying.');
      } else setError(info.issues[0]?.message || info.message);
      savingRef.current = false;
      setSaving(false);
    }
  };

  const total = doc && initial ? [...doc.widgets, ...(doc.objects || [])]
    .reduce((count, item) => count + item.bindings.length, 0) - initial.bindings.length : 0;
  const remaining = Math.max(0, Math.min(def?.data.max_bindings ?? 0,
    (limits.max_bindings_per_document ?? 400) - total) - (panel?.bindings.length ?? 0));
  const add = (items: SourceItem[], role?: string) => {
    if (!panel || !items.length) return;
    if (items.length > remaining) {
      setError('The panel or dashboard source limit has been reached.');
      return;
    }
    setError('');
    const next = { ...panel, bindings: [...panel.bindings] };
    for (const item of items) {
      if (!item.source) return;
      next.bindings.push(newBinding(next, item.source, role));
    }
    setEdited(next);
    setSources(false);
  };

  return (
    <Dialog open width="xl" title="Edit panel" busy={saving} onClose={close}
      subtitle={draft?.has_unpublished_changes
        ? 'Editing the latest draft, which already has unpublished changes. Saving keeps those changes.'
        : 'Save this panel to the draft. Review and publish in Studio when ready.'}
      footer={confirming ? <>
        <span className="mr-auto text-sm" role="alert">Discard your unsaved panel changes?</span>
        <button type="button" className="fx-btn fx-btn-secondary" onClick={close}>Keep editing</button>
        <button type="button" className="fx-btn bg-red-700 text-white hover:bg-red-800" onClick={() => guard.pending ? guard.proceed() : onClose()}>Discard changes</button>
      </> : <>
        <button type="button" disabled={saving} className="fx-btn fx-btn-secondary" onClick={close}>Cancel</button>
        <button type="button" disabled={!dirty || !!invalid || saving || conflict} className="fx-btn fx-btn-primary disabled:opacity-50 disabled:cursor-not-allowed" onClick={save}>
          {saving ? 'Saving…' : 'Save draft'}
        </button>
      </>}>
      {error && <p className="mb-2 text-sm text-red-700" role="alert">{error}</p>}
      {!draft && !error && <p role="status">Loading draft…</p>}
      {draft && panel && doc && (
        <fieldset disabled={saving || confirming} className="grid gap-4 md:grid-cols-[minmax(0,1fr)_360px] min-w-0">
          <section className="min-w-0 h-[42vh] md:h-[58vh] flex flex-col rounded-xl overflow-hidden border border-slate-200">
            <div className="flex items-center justify-between px-3 py-2 bg-slate-50 text-xs font-semibold text-slate-700">
              {sources ? 'Data sources' : 'Panel preview'}
              {sources && <button type="button" className="text-blue-700" onClick={() => setSources(false)}>Back to preview</button>}
            </div>
            {sources ? (
              <DataPanel navigation={navigation} document={doc} selected={panel} selectedDef={def}
                batch={def && def.data.max_bindings > 1 ? { remaining, add } : undefined}
                onAdd={(item, role) => add([item], role)} />
            ) : (
              <div className="min-h-0 flex-1 p-3" style={themeStyle(theme)}>
                <WidgetCell widget={panel} mode="edit" onNavigate={() => undefined} />
              </div>
            )}
          </section>
          <section className="min-w-0 h-[58vh] rounded-xl border border-slate-200">
            <Inspector panelOnly widget={panel} def={def} doc={doc} defs={defs} bp="lg" tab={tab}
              setTab={(next) => { setTab(next); setSources(false); }} update={(fn) => setEdited(fn(panel))}
              catalog={catalog} theme={theme} dashboardId={dashboardId} onAddSource={() => setSources(true)} />
          </section>
        </fieldset>
      )}
    </Dialog>
  );
}
