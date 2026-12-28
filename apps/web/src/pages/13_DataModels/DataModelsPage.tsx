import React, { useCallback, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useAuth } from '../../features/auth';
import { modelAccess } from './modelAccess';
import { useInstallation } from '../../features/installation/InstallationContext';
import { ActionToast, useActionToast } from '../../components/common/ActionToast';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { once } from '../../lib/useSubmit';
import { notifyCatalogChanged } from '../../lib/catalogSync';
import { archiveModel, deleteModel, errorText, setRunning, initialModelQuery, matchingModels } from './api';
import { DuplicateDialog, DuplicateToMachinesDialog } from './DuplicateDialogs';
import { useModelList } from './hooks';
import { BulkActions, CardActions, ModelCatalog } from './ModelCatalog';
import { ModelView } from './ModelView';
import type { ModelListItem } from './types';
import { ModelWizard } from './wizard/ModelWizard';

/**
 * Data Models (/models): catalog of cards, model view (?model=<id>) and the create / edit wizard
 * (?edit=new | ?edit=<id>). The URL keeps the open screen so it can be linked and survives reloads.
 */
export const DataModelsPage: React.FC = () => {
  const [params, setParams] = useSearchParams();
  const { capabilities, profile } = useInstallation();
  const { state: auth } = useAuth();
  const access = modelAccess(auth.status === 'authenticated' ? auth.user.permissions : undefined, capabilities);
  const [query, setQuery] = useState(initialModelQuery);
  const list = useModelList(query);
  const [nameIndex, setNameIndex] = useState<ModelListItem[]>([]);
  const { toast, show, dismiss } = useActionToast();
  const [dup, setDup] = useState<ModelListItem | null>(null);
  const [dupMachines, setDupMachines] = useState<ModelListItem[] | null>(null);
  const selectionCache = React.useRef(new Map<string, ModelListItem>());
  const [selection, setSelection] = useState<Set<string>>(new Set());
  const [bulkOp, setBulkOp] = useState<{ kind: 'pause' | 'resume' | 'delete'; models: ModelListItem[] } | null>(null);
  const [bulkError, setBulkError] = useState<string | null>(null);
  const [removal, setRemoval] = useState<{ kind: 'archive' | 'delete'; model: ModelListItem } | null>(null);
  const archiving = removal?.kind === 'archive';
  const [removalError, setRemovalError] = useState<string | null>(null);
  const [busyIds, setBusyIds] = useState<Set<string>>(new Set());
  const [refreshToken, setRefreshToken] = useState(0);

  const editParam = params.get('edit');
  const modelParam = params.get('model');

  // The catalog and detail share a route. A deep row must open at the model header.
  React.useLayoutEffect(() => {
    if (modelParam || editParam) window.scrollTo({ top: 0 });
  }, [modelParam, editParam]);

  React.useEffect(() => {
    if (!access.canConfigure || (!dup && !editParam)) return;
    const ctrl = new AbortController();
    matchingModels(initialModelQuery, ctrl.signal).then(rows => {
      if (!ctrl.signal.aborted) setNameIndex(rows);
    }).catch(() => { if (!ctrl.signal.aborted) setNameIndex([]); });
    return () => ctrl.abort();
  }, [dup, editParam, access.canConfigure]);

  const go = useCallback(
    (next: { model?: string | null; edit?: string | null }) => {
      const p = new URLSearchParams(params);
      p.delete('model');
      p.delete('edit');
      if (next.model) p.set('model', next.model);
      if (next.edit) p.set('edit', next.edit);
      setParams(p);
    },
    [params, setParams],
  );

  const toggleRunning = async (m: ModelListItem) => {
    if (!access.canOperate || busyIds.has(m.id)) return;
    setBusyIds((s) => new Set(s).add(m.id));
    const resume = m.state !== 'RUNNING';
    try {
      // `once` keeps a double click (card menu + header button) to a single request.
      const updated = await once(`dm-run:${m.id}`, () => setRunning(m.id, resume, m.version));
      list.setModels((prev) => prev.map((x) => (x.id === m.id ? { ...x, version: updated?.version ?? x.version + 1, state: resume ? 'RUNNING' : 'PAUSED' } : x)));
      setRefreshToken((n) => n + 1);
      notifyCatalogChanged('data_models');
      show({ message: `${resume ? 'Resumed' : 'Paused'} “${m.name}”.`, tone: 'success' });
    } catch (err) {
      show({ message: errorText(err, `Could not ${resume ? 'resume' : 'pause'} the model.`), tone: 'error' });
    } finally {
      setBusyIds((s) => {
        const n = new Set(s);
        n.delete(m.id);
        return n;
      });
    }
  };

  const actions: CardActions = {
    open: (m) => go({ model: m.id }),
    edit: access.canConfigure ? (m) => go({ edit: m.id }) : undefined,
    duplicate: access.canConfigure ? setDup : undefined,
    duplicateToMachines: access.canConfigure ? (m) => setDupMachines([m]) : undefined,
    toggleRunning: access.canOperate ? (m) => void toggleRunning(m) : undefined,
    archive: access.canArchive ? (model) => {
      setRemovalError(null);
      setRemoval({ kind: 'archive', model });
    } : undefined,
    remove: access.canDelete ? (m) => {
      setRemovalError(null);
      setRemoval({ kind: 'delete', model: m });
    } : undefined,
  };

  const detailId = modelParam || (editParam && editParam !== 'new' ? editParam : null);
  const summary = list.models.find((m) => m.id === detailId) || null;

  // UX#4: bulk Pause / Resume / Delete on the selected cards, after a confirmation with the count.
  const bulk: BulkActions = {
    pause: access.canOperate ? (models) => {
      setBulkError(null);
      setBulkOp({ kind: 'pause', models: models.filter((m) => m.state === 'RUNNING') });
    } : undefined,
    resume: access.canOperate ? (models) => {
      setBulkError(null);
      setBulkOp({ kind: 'resume', models: models.filter((m) => m.state !== 'RUNNING') });
    } : undefined,
    remove: access.canDelete ? (models) => {
      setBulkError(null);
      setBulkOp({ kind: 'delete', models });
    } : undefined,
    duplicateToMachines: access.canConfigure ? (models) => setDupMachines(models) : undefined,
  };

  const runBulk = async () => {
    if (!bulkOp) return;
    const { kind, models } = bulkOp;
    const failed: string[] = [];
    let done = 0;
    await Promise.all(
      models.map(async (m) => {
        try {
          if (kind === 'delete') await once(`dm-del:${m.id}`, () => deleteModel(m.id, m.version));
          else await once(`dm-run:${m.id}`, () => setRunning(m.id, kind === 'resume', m.version));
          done += 1;
        } catch (err) {
          failed.push(`${m.name}: ${errorText(err, 'failed')}`);
        }
      }),
    );
    const ids = new Set(models.map((m) => m.id));
    if (kind === 'delete') list.setModels((prev) => prev.filter((m) => !ids.has(m.id) || failed.some((f) => f.startsWith(`${m.name}:`))));
    else list.setModels((prev) => prev.map((m) => (ids.has(m.id) && !failed.some((f) => f.startsWith(`${m.name}:`)) ? { ...m, state: kind === 'resume' ? 'RUNNING' : 'PAUSED' } : m)));
    void list.reload(true);
    setRefreshToken((n) => n + 1);
    notifyCatalogChanged('data_models');
    const verb = kind === 'delete' ? 'Deleted' : kind === 'pause' ? 'Paused' : 'Resumed';
    if (failed.length) {
      setBulkError(`${verb} ${done} of ${models.length}. Failed: ${failed.slice(0, 3).join('; ')}${failed.length > 3 ? ' …' : ''}`);
      return;
    }
    setBulkOp(null);
    setSelection(new Set());
    show({ message: `${verb} ${done} model${done === 1 ? '' : 's'}.`, tone: 'success' });
  };

  return (
    <div className="space-y-6">
      {editParam && !access.canConfigure && <p role="alert" className="text-sm text-amber-800">You do not have permission to edit models. <button type="button" className="underline" onClick={() => go(editParam === 'new' ? {} : { model: editParam })}>Return to models</button></p>}
      {editParam && access.canConfigure ? (
        <ModelWizard
          key={editParam}
          canOperate={access.canOperate}
          allowReplicaSummary={profile?.role === 'CENTER' && capabilities.can_manage_fleet && capabilities.can_view_mirrors}
          modelId={editParam === 'new' ? null : editParam}
          models={nameIndex.length ? nameIndex : list.models}
          onCancel={() => go(editParam !== 'new' ? { model: editParam } : {})}
          onSaved={(id, message) => {
            void list.reload(true);
            setRefreshToken((n) => n + 1);
            notifyCatalogChanged('data_models');
            show({ message, tone: 'success' });
            go({ model: id });
          }}
        />
      ) : (modelParam || (editParam && editParam !== 'new')) ? (
        <ModelView
          key={modelParam || editParam!}
          modelId={modelParam || editParam!}
          summary={summary}
          refreshToken={refreshToken}
          busy={detailId ? busyIds.has(detailId) : false}
          onBack={() => go({})}
          onEdit={access.canConfigure ? () => go({ edit: modelParam || editParam! }) : undefined}
          onDuplicate={access.canConfigure ? setDup : undefined}
          onDuplicateToMachines={actions.duplicateToMachines}
          onToggleRunning={actions.toggleRunning}
          onArchive={actions.archive}
          onDelete={actions.remove}
        />
      ) : (
        <ModelCatalog
          query={query} setQuery={setQuery} pageInfo={list.pageInfo} selectedCache={selectionCache}
          models={list.models}
          loading={list.loading}
          loaded={list.loaded}
          error={list.error}
          onReload={() => void list.reload()}
          onCreate={access.canConfigure ? () => go({ edit: 'new' }) : undefined}
          actions={actions}
          bulk={bulk}
          busyIds={busyIds}
          selection={selection}
          onSelection={setSelection}
        />
      )}

      <DuplicateDialog
        model={access.canConfigure ? dup : null}
        models={nameIndex.length ? nameIndex : list.models}
        onClose={() => setDup(null)}
        onDone={(id, message) => {
          setDup(null);
          void list.reload(true);
          notifyCatalogChanged('data_models');
          show({ message, tone: 'success' });
          if (id) go({ model: id });
        }}
      />
      <DuplicateToMachinesDialog
        models={access.canConfigure ? dupMachines : null}
        onClose={() => setDupMachines(null)}
        onDone={(ids, message) => {
          setDupMachines(null);
          setSelection(new Set());
          void list.reload(true);
          if (ids.length) notifyCatalogChanged('data_models');
          if (ids.length) show({ message, tone: 'success' });
          if (ids.length) go({});
        }}
      />
      <ConfirmDialog
        isOpen={Boolean(removal) && (archiving ? access.canArchive : access.canDelete)}
        title={`${archiving ? 'Archive' : 'Delete'} “${removal?.model.name || ''}”?`}
        variant={archiving ? 'warning' : 'danger'}
        message={archiving
          ? 'Removes this paused model and its latest state from the active catalog. Archived data may be permanently removed under the installation’s retention policy. You cannot undo this here.'
          : 'Permanently deletes the model if it has no retained dependencies. Signals, resources and stored history are not deleted.'}
        confirmLabel={archiving ? 'Archive model' : 'Delete model'}
        busyLabel={archiving ? 'Archiving…' : 'Deleting…'}
        error={removalError}
        onCancel={() => setRemoval(null)}
        onConfirm={async () => {
          if (!removal) return;
          const { id, name, version } = removal.model;
          setRemovalError(null);
          try {
            await once(`dm-remove:${id}`, () => archiving ? archiveModel(id, version) : deleteModel(id, version));
            setRemoval(null);
            selectionCache.current.delete(id);
            setSelection(prev => { const next = new Set(prev); next.delete(id); return next; });
            list.setModels(prev => prev.filter(m => m.id !== id));
            void list.reload(true);
            notifyCatalogChanged('data_models');
            show({ message: `${archiving ? 'Archived' : 'Deleted'} “${name}”.`, tone: 'success' });
            if (modelParam === id || editParam === id) go({});
          } catch (err) {
            setRemovalError(errorText(err, archiving ? 'Could not archive the model.' : 'Could not delete the model.'));
          }
        }}
      />
      <ConfirmDialog
        isOpen={Boolean(bulkOp) && (bulkOp?.kind === 'delete' ? access.canDelete : access.canOperate)}
        title={
          !bulkOp
            ? ''
            : bulkOp.kind === 'delete'
            ? `Delete ${bulkOp.models.length} data model${bulkOp.models.length === 1 ? '' : 's'}?`
            : bulkOp.kind === 'pause'
            ? `Pause ${bulkOp.models.length} data model${bulkOp.models.length === 1 ? '' : 's'}?`
            : `Resume ${bulkOp.models.length} data model${bulkOp.models.length === 1 ? '' : 's'}?`
        }
        message={
          !bulkOp
            ? ''
            : bulkOp.models.length === 0
            ? `None of the selected models can be ${bulkOp.kind === 'pause' ? 'paused (all are paused already)' : 'resumed (all are running already)'}.`
            : bulkOp.kind === 'delete'
            ? 'Permanently deletes models without retained dependencies. Signals, resources and stored history are preserved.'
            : bulkOp.kind === 'pause'
            ? 'They stop producing bodies until resumed. Their definitions are kept.'
            : 'They start sampling again at their own rate.'
        }
        confirmLabel={bulkOp ? `${bulkOp.kind === 'delete' ? 'Delete' : bulkOp.kind === 'pause' ? 'Pause' : 'Resume'} ${bulkOp.models.length}` : ''}
        busyLabel={bulkOp?.kind === 'delete' ? 'Deleting…' : 'Working…'}
        variant={bulkOp?.kind === 'delete' ? 'danger' : 'primary'}
        confirmDisabled={!bulkOp || bulkOp.models.length === 0}
        error={bulkError}
        onCancel={() => setBulkOp(null)}
        onConfirm={runBulk}
      >
        {bulkOp && bulkOp.models.length > 0 && (
          <ul className="mt-2 max-h-40 overflow-y-auto text-[12px] text-[#334568] list-disc ml-5">
            {bulkOp.models.slice(0, 12).map((m) => (
              <li key={m.id}>{m.name}</li>
            ))}
            {bulkOp.models.length > 12 && <li className="list-none text-[#657794]">… and {bulkOp.models.length - 12} more</li>}
          </ul>
        )}
      </ConfirmDialog>
      <ActionToast toast={toast} onDismiss={dismiss} />
    </div>
  );
};
