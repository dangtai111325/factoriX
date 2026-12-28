import { displayTimeZone, displayTimestamp } from '../../lib/displayFormat';
import { CatalogLayoutToggle, useCatalogLayout } from '../../components/common/CatalogLayout';
/**
 * Dashboards (/dashboards): the tenant's dashboards as cards with search, status filter and sort, and a
 * Templates tab for the layouts saved from a dashboard.
 *
 * A new dashboard always starts blank (grid or Process Canvas) or from one of the user's saved templates;
 * the modal shows those alone. Per-card actions are Open / Edit / Duplicate / Export / Save as template /
 * Delete — Delete is permanent (`DELETE /dashboards/{id}?force=true`) behind the typed-name confirmation.
 * A template can be created from (with role mapping), renamed, updated from another dashboard, or deleted.
 */
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { dashboardActions } from '../../features/dashboard/access';
import { useDashboardWrite } from '../../features/dashboard/useDashboardWrite';
import { portableDashboard } from '../../features/dashboard/portableDashboard';
import { useNavigate } from 'react-router-dom';
import { useInstallation } from '../../features/installation/InstallationContext';
import { Copy, Download, EllipsisVertical, Eye, FileStack, LayoutDashboard, Lock, Palette, Pencil, Plus, RefreshCw, Trash2, Upload } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { ActionToast, useActionToast } from '../../components/common/ActionToast';
import { Tabs } from '../../components/common/Tabs';
import { Dialog, IconMenu, Skeleton, timeAgo, useNow } from '../13_DataModels/ui';
import { ErrorBanner, FilterBar, PageHeader, SearchInput, selectCls } from '../historian/hsUi';
import {
  createTemplate,
  deleteDashboard,
  deleteTemplate,
  downloadJson,
  duplicateDashboard,
  errorInfo,
  errorLine,
  exportDashboard,
  getSourceCatalog,
  listDashboards,
  listRemoteDashboards,
  listTemplates,
  safeFileName,
  updateTemplate,
} from '../../features/dashboard/api';
import { DashboardStatusChip } from '../../features/dashboard/components/controls';
import { THEME_PRESET_LABEL } from '../../features/dashboard/theme';
import { notifyCatalogChanged } from '../../lib/catalogSync';
import type { DashboardSummary, DashboardTemplate, RemoteDashboardItem, ThemePresetId } from '../../features/dashboard/types';
import { NewDashboardDialog } from './NewDashboardDialog';
import { ImportDashboardDialog } from './ImportDashboardDialog';
import { SaveTemplateDialog } from './studio/StudioDialogs';

type StatusFilter = 'all' | 'draft' | 'published' | 'changes';
type SortKey = 'updated' | 'name';
type ViewTab = 'dashboards' | 'remote' | 'templates';

const LAYOUT_LABEL: Record<string, string> = { grid: 'Grid', canvas: 'Canvas' };

export const DashboardListPage: React.FC = () => {
  const navigate = useNavigate();
  const writable = useDashboardWrite();
  const { profile, capabilities } = useInstallation();
  const canViewRemote = profile?.role === 'CENTER' && capabilities.can_view_mirrors;
  const [items, setItems] = useState<DashboardSummary[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [q, setQ] = useState('');
  const [status, setStatus] = useState<StatusFilter>('all');
  const catalogView = useCatalogLayout('dashboards', 'grid');
  const [sort, setSort] = useState<SortKey>('updated');
  const [view, setView] = useState<ViewTab>('dashboards');
  const [remoteItems, setRemoteItems] = useState<RemoteDashboardItem[]>([]);
  const [remoteLoaded, setRemoteLoaded] = useState(false);
  const [remoteLoading, setRemoteLoading] = useState(false);
  const [remoteError, setRemoteError] = useState<unknown>(null);
  const [remoteUnsupported, setRemoteUnsupported] = useState(false);
  const [newOpen, setNewOpen] = useState(false);
  const [newTemplateId, setNewTemplateId] = useState<string | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [dup, setDup] = useState<DashboardSummary | null>(null);
  const [tplFor, setTplFor] = useState<DashboardSummary | null>(null);
  const [toDelete, setToDelete] = useState<DashboardSummary | null>(null);
  const [deleteTyped, setDeleteTyped] = useState('');
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const { toast, show, dismiss } = useActionToast();
  const now = useNow(30000);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await listDashboards();
      setItems(res.items || []);
      setError(null);
      setLoaded(true);
    } catch (e) {
      setError(e);
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const loadRemote = useCallback(async () => {
    setRemoteLoading(true);
    try {
      const res = await listRemoteDashboards();
      setRemoteItems(res.items || []);
      setRemoteError(null);
      setRemoteUnsupported(false);
      setRemoteLoaded(true);
    } catch (e) {
      const info = errorInfo(e);
      if (info.status === 404 || info.status === 405) setRemoteUnsupported(true);
      else setRemoteError(e);
    } finally {
      setRemoteLoading(false);
    }
  }, []);
  useEffect(() => {
    // Remote (Edge mirror) list is optional: an older server answers 404/405 and the tab stays honest.
    if (canViewRemote) void loadRemote();
    else setView(previous => previous === 'remote' ? 'dashboards' : previous);
  }, [canViewRemote, loadRemote]);

  const needle = q.trim().toLowerCase();
  const filtered = useMemo(() => {
    const out = items.filter((d) => {
      if (status === 'draft' && d.published_revision) return false;
      if (status === 'published' && !d.published_revision) return false;
      if (status === 'changes' && !(d.published_revision && d.has_unpublished_changes)) return false;
      return !needle || d.name.toLowerCase().includes(needle) || (d.description || '').toLowerCase().includes(needle);
    });
    out.sort((a, b) =>
      sort === 'name' ? a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' }) : Date.parse(b.updated_at) - Date.parse(a.updated_at),
    );
    return out;
  }, [items, status, needle, sort]);
  const filtersActive = Boolean(needle) || status !== 'all';

  const doExport = async (d: DashboardSummary, portable = false) => {
    try {
      const data = await exportDashboard(d.id);
      const payload = portable ? portableDashboard(data, await getSourceCatalog()) : data;
      downloadJson(payload, `${safeFileName(d.name)}.${portable ? 'roles' : 'dashboard'}.json`);
      show({ message: `Exported “${d.name}”.`, tone: 'success' });
    } catch (e) {
      show({ message: errorLine(e, 'Could not export the dashboard.'), tone: 'error' });
    }
  };

  const openNew = (templateId: string | null = null) => {
    setNewTemplateId(templateId);
    setNewOpen(true);
  };

  return (
    <div className="space-y-4">
      <PageHeader
        title="Dashboards"
        actions={writable && !(view === 'dashboards' && loaded && !items.length && !filtersActive && !error) && (
          <>
            <Button variant="outline" icon={<Upload className="w-4 h-4" />} onClick={() => setImportOpen(true)}>
              Import
            </Button>
            <Button variant="primary" size="lg" icon={<Plus className="w-4 h-4" />} onClick={() => openNew()}>
              New dashboard
            </Button>
          </>
        )}
      />

      <Tabs
        activeTab={view}
        onChange={(id) => setView(id as ViewTab)}
        tabs={[
          { id: 'dashboards', label: 'Dashboards', count: items.length },
          ...(canViewRemote ? [{ id: 'remote', label: 'Remote (Edge)', count: remoteLoaded ? remoteItems.length : undefined }] : []),
          { id: 'templates', label: 'Templates' },
        ]}
      />

      {error ? <ErrorBanner error={error} subject="the dashboards" onRetry={() => void load()} /> : null}

      {view === 'dashboards' ? (
        <>
          {(items.length > 0 || filtersActive) && (
            <FilterBar>
              <SearchInput value={q} onChange={setQ} placeholder="Search by name or description" ariaLabel="Search dashboards" className="flex-1 min-w-[220px]" />
              <select value={status} onChange={(e) => setStatus(e.target.value as StatusFilter)} className={selectCls} aria-label="Filter by status">
                <option value="all">All dashboards</option>
                <option value="draft">Draft (never published)</option>
                <option value="published">Published</option>
                <option value="changes">Unpublished changes</option>
              </select>
              <select value={sort} onChange={(e) => setSort(e.target.value as SortKey)} className={selectCls} aria-label="Sort">
                <option value="updated">Last updated</option>
                <option value="name">Name</option>
              </select>
              {filtersActive && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setQ('');
                    setStatus('all');
                  }}
                >
                  Clear
                </Button>
              )}
              <span className="ml-auto text-[12px] text-fx-muted" aria-live="polite">
                {`${filtersActive ? `${filtered.length} of ${items.length}` : items.length} dashboard${items.length === 1 ? '' : 's'}`}
              </span>
              <CatalogLayoutToggle label="Dashboard view" {...catalogView} />
              <button type="button" onClick={() => void load()} disabled={loading} aria-label="Reload" title="Reload" className="p-1.5 rounded text-slate-500 hover:bg-slate-100 disabled:opacity-50">
                <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
              </button>
            </FilterBar>
          )}

          {!loaded && loading ? (
            <div className="grid grid-cols-1 lg:grid-cols-2 2xl:grid-cols-3 gap-4" aria-busy="true" aria-label="Loading dashboards">
              {Array.from({ length: 6 }).map((_, i) => (
                <div key={i} className="bg-white border border-[#E2E8F0] rounded-xl p-4 space-y-3">
                  <Skeleton className="h-4 w-1/2" />
                  <Skeleton className="h-3 w-2/3" />
                  <Skeleton className="h-16 w-full" />
                </div>
              ))}
            </div>
          ) : error && !items.length ? null : loaded && items.length === 0 && !filtersActive ? (
            writable ? (
              <ListEmptyState onCreate={() => openNew()} onImport={() => setImportOpen(true)} />
            ) : (
              <div className="rounded-xl border border-[#CBD5E1] bg-white p-5 text-[13px] text-slate-600">No dashboards available. Ask a dashboard editor to publish one for your team.</div>
            )
          ) : loaded && filtered.length === 0 ? (
            <div className="bg-white border border-dashed border-[#CBD5E1] rounded-xl p-5 text-[13px] text-slate-600">No dashboards match these filters. Change your search or clear the filters.</div>
          ) : (
            <div role="list" aria-label="Dashboards" className={catalogView.layout === 'grid'
              ? 'grid grid-cols-1 lg:grid-cols-2 2xl:grid-cols-3 gap-4'
              : 'divide-y divide-slate-100 rounded-xl border border-fx-border bg-white'}>
              {filtered.map((d) => (
                <DashboardCard
                  compact={catalogView.layout === 'list'}
                  key={d.id}
                  d={d}
                  now={now}
                  onOpen={() => navigate(`/dashboards/${d.id}`)}
                  onEdit={() => navigate(`/dashboards/${d.id}/edit`)}
                  onDuplicate={() => setDup(d)}
                  onExport={() => void doExport(d)}
                  onExportRoles={() => void doExport(d, true)}
                  onSaveTemplate={() => setTplFor(d)}
                  onDelete={() => {
                    setDeleteError(null);
                    setDeleteTyped('');
                    setToDelete(d);
                  }}
                />
              ))}
            </div>
          )}
        </>
      ) : view === 'remote' && canViewRemote ? (
        <RemoteDashboardsPanel
          items={remoteItems}
          loading={remoteLoading}
          loaded={remoteLoaded}
          error={remoteError}
          unsupported={remoteUnsupported}
          now={now}
          onReload={() => void loadRemote()}
          onOpen={(id) => navigate(`/dashboards/${id}?remote=1`)}
        />
      ) : (
        <TemplatesPanel
          writable={writable}
          dashboards={items}
          onCreateFrom={(id) => openNew(id)}
          onChanged={() => notifyCatalogChanged('dashboards')}
          onShowToast={(message, tone) => show({ message, tone })}
        />
      )}

      <NewDashboardDialog
        open={writable && newOpen}
        initialTemplateId={newTemplateId}
        onClose={() => {
          setNewOpen(false);
          setNewTemplateId(null);
        }}
        onCreated={(d, warnings) => {
          setNewOpen(false);
          setNewTemplateId(null);
          // The list unmounts on navigation: the Studio shows the creation notes.
          navigate(`/dashboards/${d.id}/edit`, { state: warnings.length ? { createdWarnings: warnings } : undefined });
        }}
      />
      <ImportDashboardDialog
        open={writable && importOpen}
        onClose={() => setImportOpen(false)}
        onImported={(d) => {
          setItems((prev) => [{ ...emptySummary(), ...pickSummary(d) } as DashboardSummary, ...prev.filter((x) => x.id !== d.id)]);
          void load();
        }}
        onOpen={(id) => navigate(`/dashboards/${id}/edit`)}
      />
      <DuplicateDialog
        source={writable ? dup : null}
        onClose={() => setDup(null)}
        onDone={(id, name) => {
          setDup(null);
          void load();
          show({ message: `Created “${name}”.`, tone: 'success', action: { label: 'Edit', run: () => navigate(`/dashboards/${id}/edit`) } });
        }}
      />
      <SaveTemplateDialog
        open={writable && !!tplFor}
        defaultName={tplFor ? `${tplFor.name} template` : ''}
        dirty={false}
        onClose={() => setTplFor(null)}
        onSave={async (name, description, category) => {
          if (!tplFor) return;
          await createTemplate({ dashboard_id: tplFor.id, name, description: description || undefined, category: category || undefined });
          show({ message: `Template “${name}” saved. It appears in Templates and in New dashboard.`, tone: 'success' });
          notifyCatalogChanged('dashboards');
          setTplFor(null);
          setView('templates');
        }}
      />
      <ConfirmDialog
        isOpen={writable && !!toDelete}
        title={`Delete “${toDelete?.name ?? ''}” permanently?`}
        message="The dashboard, its draft and every published revision are deleted. This cannot be undone. Links to it from other dashboards stop working."
        confirmLabel="Delete permanently"
        busyLabel="Deleting…"
        variant="danger"
        confirmDisabled={!toDelete || deleteTyped.trim() !== toDelete.name.trim()}
        error={deleteError}
        onCancel={() => setToDelete(null)}
        onConfirm={async () => {
          if (!toDelete || deleteTyped.trim() !== toDelete.name.trim()) return;
          try {
            await deleteDashboard(toDelete.id, { force: true });
            const { id, name } = toDelete;
            setItems((prev) => prev.filter((x) => x.id !== id));
            setToDelete(null);
            notifyCatalogChanged('dashboards');
            show({ message: `Deleted “${name}” permanently.`, tone: 'success' });
          } catch (e) {
            setDeleteError(errorLine(e, 'Could not delete the dashboard.'));
          }
        }}
      >
        <label htmlFor="dash-delete-name" className="block text-[12px] font-semibold text-[#334568] mb-1">
          Type the dashboard name to confirm
        </label>
        <input
          id="dash-delete-name"
          className="fx-input"
          value={deleteTyped}
          autoComplete="off"
          spellCheck={false}
          placeholder={toDelete?.name}
          onChange={(e) => setDeleteTyped(e.target.value)}
        />
      </ConfirmDialog>
      <ActionToast toast={toast} onDismiss={dismiss} />
    </div>
  );
};

// ------------------------------------------------------------------ remote (Edge mirrors) tab

const RemoteDashboardsPanel: React.FC<{
  items: RemoteDashboardItem[];
  loading: boolean;
  loaded: boolean;
  error: unknown;
  unsupported: boolean;
  now: number;
  onReload: () => void;
  onOpen: (id: string) => void;
}> = ({ items, loading, loaded, error, unsupported, now, onReload, onOpen }) => {
  const [q, setQ] = useState('');
  const needle = q.trim().toLowerCase();
  const filtered = useMemo(
    () =>
      items.filter(
        (d) =>
          !needle ||
          `${d.name} ${d.description} ${d.origin_label || ''} ${d.edge_label || ''} ${d.origin_installation_id || ''}`.toLowerCase().includes(needle),
      ),
    [items, needle],
  );
  const byEdge = useMemo(() => {
    const map = new Map<string, RemoteDashboardItem[]>();
    for (const d of filtered) {
      const key = d.origin_label || d.edge_label || d.origin_installation_id || 'Unknown Edge';
      const arr = map.get(key);
      if (arr) arr.push(d);
      else map.set(key, [d]);
    }
    return Array.from(map.entries()).sort((a, b) => a[0].localeCompare(b[0], undefined, { numeric: true, sensitivity: 'base' }));
  }, [filtered]);

  if (unsupported) {
    return (
      <div className="bg-white border border-dashed border-[#CBD5E1] rounded-xl py-12 px-6 text-center text-[13px] text-[#657794]">
        This server does not expose remote Edge dashboards yet. Center dashboards and their published revisions are unaffected.
      </div>
    );
  }
  return (
    <div className="space-y-3">
      <div className="bg-[#F8FAFC] border border-[#E3EAF3] rounded-xl px-3 py-2.5 text-[12px] text-[#334568] flex flex-wrap items-center gap-2">
        <Lock className="w-4 h-4 text-indigo-700" aria-hidden="true" />
        <span className="flex-1 min-w-[220px]">
          Dashboards published on paired Edge installations and mirrored by replication. They are strictly read-only here: Center never edits, rebinds or publishes
          them and does not keep an editable local copy. Entries marked Metadata only have no renderable document mirrored yet.
        </span>
        <Button size="sm" variant="outline" icon={<RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />} onClick={onReload}>
          Reload
        </Button>
      </div>
      {error ? <ErrorBanner error={error} subject="the remote dashboards" onRetry={onReload} /> : null}
      <FilterBar>
        <SearchInput value={q} onChange={setQ} placeholder="Search by name or Edge" ariaLabel="Search remote dashboards" className="flex-1 min-w-[220px]" />
        <span className="ml-auto text-[12px] text-fx-muted" aria-live="polite">
          {`${needle ? `${filtered.length} of ${items.length}` : items.length} remote dashboard${items.length === 1 ? '' : 's'}`}
        </span>
      </FilterBar>
      {!loaded && loading ? (
        <div className="space-y-2" aria-busy="true" aria-label="Loading remote dashboards">
          {Array.from({ length: 3 }).map((_, i) => (
            <Skeleton key={i} className="h-16 w-full" />
          ))}
        </div>
      ) : !filtered.length ? (
        <div className="bg-white border border-dashed border-[#CBD5E1] rounded-xl py-12 px-6 text-center text-[13px] text-[#657794]">
          {items.length ? 'No remote dashboard matches the search.' : 'No mirrored Edge dashboard is available from paired Edge installations.'}
        </div>
      ) : (
        byEdge.map(([edge, list]) => (
          <div key={edge} className="space-y-2">
            <div className="flex flex-wrap items-center gap-1.5 text-[12px] font-bold uppercase tracking-wide text-fx-muted [overflow-wrap:anywhere]">
              <Lock className="w-3 h-3" aria-hidden="true" /> Edge: {edge}
              <span className="font-normal normal-case tracking-normal text-fx-muted">({list.length})</span>
            </div>
            <ul className="space-y-2" aria-label={`Remote dashboards from ${edge}`}>
              {list.map((d) => {
                const link = d.link_status || 'UNKNOWN';
                const linkCls = link === 'ONLINE' ? 'bg-emerald-50 text-emerald-800 border-emerald-200' : 'bg-amber-50 text-amber-900 border-amber-200';
                return (
                  <li key={d.id} className="bg-white border border-[#CBD5E1] rounded-xl p-3 flex flex-wrap items-start gap-3">
                    <span className="w-9 h-9 rounded-lg bg-indigo-50 text-indigo-800 flex items-center justify-center shrink-0" aria-hidden="true">
                      <LayoutDashboard className="w-4 h-4" />
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="text-[13px] font-bold text-[#111B37] truncate">{d.name}</h3>
                        <span className="inline-flex items-center gap-1 rounded-full border border-indigo-200 bg-indigo-50 px-1.5 py-[0.5px] text-[9px] font-bold uppercase tracking-wide text-indigo-800">
                          <Lock className="w-2.5 h-2.5" aria-hidden="true" /> Read-only · r{d.revision}
                        </span>
                        <span className={`inline-flex items-center rounded-full border px-1.5 py-[0.5px] text-[9px] font-bold uppercase tracking-wide ${linkCls}`}>
                          Link {link}
                        </span>
                        {d.metadata_only ? (
                          <span
                            className="inline-flex items-center rounded-full border border-amber-200 bg-amber-50 px-1.5 py-[0.5px] text-[9px] font-bold uppercase tracking-wide text-amber-900"
                            title={d.capability_message || 'Only mirrored metadata is available; no renderable document.'}
                          >
                            Metadata only{d.capability_reason ? ` · ${d.capability_reason}` : ''}
                          </span>
                        ) : (
                          <span className="inline-flex items-center rounded-full border border-sky-200 bg-sky-50 px-1.5 py-[0.5px] text-[9px] font-bold uppercase tracking-wide text-sky-800">
                            Read-only viewer
                          </span>
                        )}
                      </div>
                      {d.description && <p className="text-[12px] text-fx-muted line-clamp-2 mt-0.5">{d.description}</p>}
                      {d.metadata_only && d.capability_message && (
                        <p className="text-[11px] text-amber-900 mt-0.5">{d.capability_message}</p>
                      )}
                      <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[12px] text-fx-muted">
                        <span>Revision r{d.published_revision}</span>
                        <span>Permissions: read-only (no edit/publish/delete/export)</span>
                        <span
                          title={d.updated_at ? displayTimestamp(d.updated_at, false) + ' ' + displayTimeZone() : undefined}
                        >
                          Mirrored {d.updated_at ? timeAgo(d.updated_at, now) : '—'}
                        </span>
                        {d.widget_count != null && d.widget_count > 0 && <span>{`${d.widget_count} widget${d.widget_count === 1 ? '' : 's'}`}</span>}
                        <span title={d.origin_installation_id || undefined}>{d.origin_label || d.edge_label || 'Unknown Edge'}</span>
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                      <Button size="sm" variant="outline" icon={<Eye className="w-3.5 h-3.5" />} onClick={() => onOpen(d.id)}>
                        {d.metadata_only ? 'View metadata' : 'Open read-only'}
                      </Button>
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        ))
      )}
    </div>
  );
};

// ------------------------------------------------------------------ templates tab

const TemplatesPanel: React.FC<{
  writable: boolean;
  dashboards: DashboardSummary[];
  onCreateFrom: (templateId: string) => void;
  onChanged: () => void;
  onShowToast: (message: string, tone?: 'success' | 'error') => void;
}> = ({ writable, dashboards, onCreateFrom, onChanged, onShowToast }) => {
  const [templates, setTemplates] = useState<DashboardTemplate[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [renaming, setRenaming] = useState<DashboardTemplate | null>(null);
  const [renameValue, setRenameValue] = useState('');
  const [renameError, setRenameError] = useState<string | null>(null);
  const [renameBusy, setRenameBusy] = useState(false);
  const [updating, setUpdating] = useState<DashboardTemplate | null>(null);
  const [updateFrom, setUpdateFrom] = useState('');
  const [updateError, setUpdateError] = useState<string | null>(null);
  const [updateBusy, setUpdateBusy] = useState(false);
  const [toDelete, setToDelete] = useState<DashboardTemplate | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await listTemplates({ include_builtin: false });
      setTemplates(res.items || []);
      setError(null);
    } catch (e) {
      setError(e);
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const rename = async () => {
    if (!renaming || !renameValue.trim() || renameBusy) return;
    setRenameBusy(true);
    setRenameError(null);
    try {
      const updated = await updateTemplate(renaming.id, { name: renameValue.trim() });
      setTemplates((prev) => (prev || []).map((t) => (t.id === updated.id ? updated : t)));
      setRenaming(null);
      onChanged();
      onShowToast(`Renamed the template to “${updated.label || renameValue.trim()}”.`, 'success');
    } catch (e) {
      setRenameError(errorLine(e, 'Could not rename the template.'));
    } finally {
      setRenameBusy(false);
    }
  };

  const updateContent = async () => {
    if (!updating || !updateFrom || updateBusy) return;
    setUpdateBusy(true);
    setUpdateError(null);
    try {
      const updated = await updateTemplate(updating.id, { dashboard_id: updateFrom });
      setTemplates((prev) => (prev || []).map((t) => (t.id === updated.id ? updated : t)));
      setUpdating(null);
      onChanged();
      onShowToast('Template content replaced with that dashboard’s layout.', 'success');
    } catch (e) {
      setUpdateError(errorLine(e, 'Could not update the template.'));
    } finally {
      setUpdateBusy(false);
    }
  };

  return (
    <div className="space-y-3">
      <div className="bg-[#F8FAFC] border border-[#E3EAF3] rounded-xl px-3 py-2.5 text-[12px] text-[#334568] flex flex-wrap items-center gap-2">
        <FileStack className="w-4 h-4 text-[#134074]" aria-hidden="true" />
        <span className="flex-1 min-w-[220px]">
          A template keeps a dashboard layout (grid widgets or Process Canvas objects) so a new dashboard can start from it. Data sources become roles that
          are mapped when the dashboard is created.
        </span>
        <Button size="sm" variant="outline" icon={<RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />} onClick={() => void load()}>
          Reload
        </Button>
      </div>

      {error ? <ErrorBanner error={error} subject="the templates" onRetry={() => void load()} /> : null}

      {!templates && loading ? (
        <div className="space-y-2" aria-busy="true" aria-label="Loading templates">
          {Array.from({ length: 3 }).map((_, i) => (
            <Skeleton key={i} className="h-16 w-full" />
          ))}
        </div>
      ) : templates && templates.length === 0 ? (
        <div className="bg-white border border-dashed border-[#CBD5E1] rounded-xl py-12 px-6 text-center text-[13px] text-[#657794]">
          No saved template yet.{writable && <> Open a dashboard and choose <strong>Save as template</strong> in its card menu.</>}
        </div>
      ) : (
        <ul className="space-y-2" aria-label="Saved templates">
          {(templates || []).map((t) => {
            const canvas = t.layout_mode === 'canvas';
            const count = canvas ? t.object_count ?? t.widget_count : t.widget_count;
            return (
              <li key={t.id} className="bg-white border border-[#CBD5E1] rounded-xl p-3 flex flex-wrap items-start gap-3">
                <span className="w-9 h-9 rounded-lg bg-[#EEF5FF] text-[#134074] flex items-center justify-center shrink-0" aria-hidden="true">
                  <FileStack className="w-4 h-4" />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-[13px] font-bold text-[#111B37] truncate">{t.label}</h3>
                    <span
                      className={`inline-flex items-center rounded-full border px-1.5 py-[0.5px] text-[9px] font-bold uppercase tracking-wide ${
                        canvas ? 'bg-violet-50 text-violet-800 border-violet-200' : 'bg-sky-50 text-sky-800 border-sky-200'
                      }`}
                    >
                      {LAYOUT_LABEL[canvas ? 'canvas' : 'grid']}
                    </span>
                    {t.category && <span className="text-[12px] font-semibold uppercase tracking-wide text-fx-muted">{t.category}</span>}
                  </div>
                  {t.description && <p className="text-[12px] text-fx-muted line-clamp-2">{t.description}</p>}
                  <div className="mt-0.5 flex flex-wrap items-center gap-x-3 text-[12px] text-fx-muted">
                    <span>
                      {count} {canvas ? 'object' : 'widget'}
                      {count === 1 ? '' : 's'}
                    </span>
                    <span>
                      {t.roles.length} data role{t.roles.length === 1 ? '' : 's'}
                    </span>
                    {t.variables?.length ? (
                      <span>
                        {t.variables.length} variable{t.variables.length === 1 ? '' : 's'}
                      </span>
                    ) : null}
                  </div>
                </div>
                {writable && (
                  <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                    <Button size="sm" variant="primary" icon={<Plus className="w-3.5 h-3.5" />} onClick={() => onCreateFrom(t.id)}>
                      New dashboard
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      icon={<Pencil className="w-3.5 h-3.5" />}
                      onClick={() => {
                        setRenameError(null);
                        setRenameValue(t.label);
                        setRenaming(t);
                      }}
                    >
                      Rename
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        setUpdateError(null);
                        setUpdateFrom('');
                        setUpdating(t);
                      }}
                      disabled={dashboards.length === 0}
                      title={dashboards.length === 0 ? 'Create a dashboard first' : 'Replace the template content with a dashboard layout'}
                    >
                      Update from dashboard…
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      icon={<Trash2 className="w-3.5 h-3.5" />}
                      onClick={() => {
                        setDeleteError(null);
                        setToDelete(t);
                      }}
                      aria-label={`Delete template ${t.label}`}
                    >
                      Delete
                    </Button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}

      <Dialog
        open={writable && !!renaming}
        onClose={() => setRenaming(null)}
        busy={renameBusy}
        title="Rename template"
        subtitle="Dashboards already created from it are not changed."
        width="sm"
        footer={
          <>
            <Button variant="outline" onClick={() => setRenaming(null)} disabled={renameBusy}>
              Cancel
            </Button>
            <Button variant="primary" onClick={() => void rename()} loading={renameBusy} disabled={!renameValue.trim()}>
              Rename
            </Button>
          </>
        }
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void rename();
          }}
        >
          <label htmlFor="tpl-rename" className="block text-[12px] font-semibold text-[#334568] mb-1">
            Template name
          </label>
          <input id="tpl-rename" className="fx-input" value={renameValue} maxLength={120} onChange={(e) => setRenameValue(e.target.value)} />
          {renameError && (
            <p role="alert" className="mt-2 text-[12px] text-red-700">
              {renameError}
            </p>
          )}
        </form>
      </Dialog>

      <Dialog
        open={writable && !!updating}
        onClose={() => setUpdating(null)}
        busy={updateBusy}
        title={`Update “${updating?.label ?? ''}” from a dashboard`}
        subtitle="The template’s layout, widgets and data roles are replaced with those of the dashboard you pick. Dashboards already created from it are not changed."
        width="sm"
        footer={
          <>
            <Button variant="outline" onClick={() => setUpdating(null)} disabled={updateBusy}>
              Cancel
            </Button>
            <Button variant="primary" onClick={() => void updateContent()} loading={updateBusy} disabled={!updateFrom}>
              Update template
            </Button>
          </>
        }
      >
        <label htmlFor="tpl-update-from" className="block text-[12px] font-semibold text-[#334568] mb-1">
          Dashboard
        </label>
        <select id="tpl-update-from" className="fx-input" value={updateFrom} onChange={(e) => setUpdateFrom(e.target.value)}>
          <option value="">Choose a dashboard…</option>
          {dashboards.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name}
            </option>
          ))}
        </select>
        {updateError && (
          <p role="alert" className="mt-2 text-[12px] text-red-700">
            {updateError}
          </p>
        )}
      </Dialog>

      <ConfirmDialog
        isOpen={writable && !!toDelete}
        title={`Delete template “${toDelete?.label ?? ''}”?`}
        message="Dashboards already created from it are not changed. This cannot be undone."
        confirmLabel="Delete template"
        busyLabel="Deleting…"
        variant="danger"
        error={deleteError}
        onCancel={() => setToDelete(null)}
        onConfirm={async () => {
          if (!toDelete) return;
          try {
            await deleteTemplate(toDelete.id);
            setTemplates((prev) => (prev || []).filter((t) => t.id !== toDelete.id));
            setToDelete(null);
            onChanged();
            onShowToast('Template deleted.', 'success');
          } catch (e) {
            setDeleteError(errorLine(e, 'Could not delete the template.'));
          }
        }}
      />
    </div>
  );
};

// ------------------------------------------------------------------ helpers

function pickSummary(d: Partial<DashboardSummary> & { document?: { widgets?: unknown[]; settings?: { theme?: { preset?: string } } } }): Partial<DashboardSummary> {
  const out: Partial<DashboardSummary> = {};
  const keys: Array<keyof DashboardSummary> = [
    'id',
    'name',
    'description',
    'status',
    'draft_revision',
    'published_revision',
    'published_at',
    'has_unpublished_changes',
    'widget_count',
    'theme_preset',
    'version',
    'updated_at',
    'archived_at',
  ];
  for (const k of keys) if (d[k] !== undefined) (out as Record<string, unknown>)[k] = d[k];
  if (out.widget_count === undefined && Array.isArray(d.document?.widgets)) out.widget_count = d.document!.widgets!.length;
  if (out.theme_preset === undefined && d.document?.settings?.theme?.preset) out.theme_preset = d.document.settings.theme.preset;
  return out;
}

function emptySummary(): DashboardSummary {
  return {
    id: '',
    name: '',
    description: '',
    status: 'DRAFT',
    draft_revision: 1,
    published_revision: null,
    published_at: null,
    has_unpublished_changes: false,
    widget_count: 0,
    theme_preset: 'factorix_light',
    version: 1,
    updated_at: new Date().toISOString(),
    archived_at: null,
  };
}

const DashboardCard: React.FC<{
  compact: boolean;
  d: DashboardSummary;
  now: number;
  onOpen: () => void;
  onEdit: () => void;
  onDuplicate: () => void;
  onExport: () => void;
  onExportRoles: () => void;
  onSaveTemplate: () => void;
  onDelete: () => void;
}> = ({ compact, d, now, onOpen, onEdit, onDuplicate, onExport, onExportRoles, onSaveTemplate, onDelete }) => {
  const writable = useDashboardWrite();
  const openDraft = writable && !d.published_revision;
  const menu = [
    { key: 'open', label: 'Open', icon: <Eye className="w-3.5 h-3.5" />, onSelect: onOpen },
    { key: 'edit', label: 'Edit', icon: <Pencil className="w-3.5 h-3.5" />, onSelect: onEdit },
    { key: 'dup', label: 'Duplicate…', icon: <Copy className="w-3.5 h-3.5" />, onSelect: onDuplicate, separator: true },
    { key: 'export', label: 'Export JSON', icon: <Download className="w-3.5 h-3.5" />, onSelect: onExport },
    { key: 'exportRoles', label: 'Export for another site', icon: <FileStack className="w-3.5 h-3.5" />, onSelect: onExportRoles },
    { key: 'tpl', label: 'Save as template…', icon: <FileStack className="w-3.5 h-3.5" />, onSelect: onSaveTemplate },
    { key: 'delete', label: 'Delete permanently…', icon: <Trash2 className="w-3.5 h-3.5" />, onSelect: onDelete, danger: true, separator: true },
  ];
  const themeLabel = THEME_PRESET_LABEL[d.theme_preset as ThemePresetId] || d.theme_preset || '—';
  const actions = <IconMenu label={`Actions for ${d.name}`} icon={<EllipsisVertical className="w-4 h-4" />} items={dashboardActions(menu, writable)} />;
  const status = <DashboardStatusChip published_revision={d.published_revision} has_unpublished_changes={d.has_unpublished_changes} />;
  if (compact) {
    return (
      <div role="listitem" className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3 text-[12px] text-fx-body hover:bg-fx-surface">
        <button type="button" onClick={openDraft ? onEdit : onOpen} aria-label={`${openDraft ? 'Edit' : 'Open'} ${d.name}`}
          className="flex min-w-0 flex-[1_1_14rem] items-center gap-2 text-left">
          <LayoutDashboard size={16} aria-hidden="true" className="shrink-0 text-fx-muted" />
          <span className="min-w-0">
            <span className="block truncate text-[13px] font-semibold text-fx-ink" title={d.name}>{d.name}</span>
            {d.description && <span className="block truncate text-fx-muted" title={d.description}>{d.description}</span>}
          </span>
        </button>
        <div className="w-40">{status}</div>
        <span className="w-20">{d.widget_count} {d.widget_count === 1 ? 'widget' : 'widgets'}</span>
        <span className="w-36 truncate text-fx-muted" title={displayTimestamp(d.updated_at, false) + ' ' + displayTimeZone()}>Updated {timeAgo(d.updated_at, now)}</span>
        <div className="ml-auto flex items-center gap-2">
          <Button size="sm" variant="outline" onClick={openDraft ? onEdit : onOpen} disabled={!openDraft && !d.published_revision}>
            {openDraft ? 'Edit' : 'Open'}
          </Button>
          {actions}
        </div>
      </div>
    );
  }
  return (
    <div
      role="listitem"
      className="group flex flex-col bg-white border rounded-xl shadow-sm hover:shadow-md transition focus-within:ring-2 focus-within:ring-blue-300 border-[#CBD5E1] hover:border-[#9FB4D1]"
    >
      <div className="flex items-start gap-2 px-4 pt-3.5">
        <span className="mt-0.5 w-8 h-8 rounded-lg bg-[#EEF5FF] text-[#134074] flex items-center justify-center shrink-0" aria-hidden="true">
          <LayoutDashboard className="w-4 h-4" />
        </span>
        <button type="button" onClick={openDraft ? onEdit : onOpen} className="min-w-0 flex-1 text-left outline-none" aria-label={`${openDraft ? 'Edit' : 'Open'} ${d.name}`}>
          <h3 className="text-[14px] font-bold text-[#111B37] truncate group-hover:text-[#134074]" title={d.name}>
            {d.name}
          </h3>
          <p className="text-[12px] text-[#657794] line-clamp-2 min-h-[32px]" title={d.description}>
            {d.description || <span className="text-fx-muted">No description</span>}
          </p>
        </button>
        {actions}
      </div>
      <div className="px-4 mt-2">
        {status}
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 mt-2.5 text-[12px] text-[#334568]">
        <span>
          {d.widget_count > 0 ? `${d.widget_count} widget${d.widget_count === 1 ? '' : 's'}` : null}
        </span>
        <span className="inline-flex items-center gap-1" title="Theme">
          <Palette className="w-3 h-3 text-slate-400" aria-hidden="true" /> {themeLabel}
        </span>
        <span className="text-[#657794]" title={displayTimestamp(d.updated_at, false) + ' ' + displayTimeZone()}>
          Updated {timeAgo(d.updated_at, now)}
        </span>
      </div>
      <div className="mt-auto flex flex-wrap items-center gap-2 px-4 py-3 border-t border-[#F1F5F9]">
        <Button size="sm" variant="outline" icon={<Eye className="w-3.5 h-3.5" />} onClick={onOpen} disabled={!d.published_revision} title={d.published_revision ? undefined : 'Publish the dashboard first'}>
          Open
        </Button>
        {writable && (
          <Button size="sm" variant="outline" icon={<Pencil className="w-3.5 h-3.5" />} onClick={onEdit}>
            Edit
          </Button>
        )}
        {d.published_at && (
          <span className="ml-auto text-[12px] text-fx-muted" title={displayTimestamp(d.published_at, false) + ' ' + displayTimeZone()}>
            Published {timeAgo(d.published_at, now)}
          </span>
        )}
      </div>
    </div>
  );
};

const ListEmptyState: React.FC<{ onCreate: () => void; onImport: () => void }> = ({ onCreate, onImport }) => (
  <div className="rounded-xl border border-[#CBD5E1] bg-white p-4 text-left sm:p-5">
    <div>
      <div className="flex items-center gap-3">
        <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-[#EEF5FF] text-[#134074]">
          <LayoutDashboard className="h-5 w-5" aria-hidden="true" />
        </span>
        <h2 className="text-[18px] font-bold text-[#111B37]">Build your first dashboard</h2>
      </div>
      <p className="mt-3 max-w-prose text-sm text-[#334568]">
        Show signals and model fields as trends, gauges or equipment diagrams. Dashboards only read data from devices.
      </p>
      <ol className="mt-4 grid gap-4 border-t border-slate-100 pt-4 text-[13px] leading-relaxed text-[#334568] lg:grid-cols-3 lg:gap-6">
        <li>
          <strong className="block text-[#111B37] mb-0.5">1. Create</strong>
          Start blank (grid or Process Canvas) or from one of your saved templates.
        </li>
        <li>
          <strong className="block text-[#111B37] mb-0.5">2. Design</strong>
          In the Studio, drag widgets onto the grid or symbols onto the canvas and choose their data from the picker.
        </li>
        <li>
          <strong className="block text-[#111B37] mb-0.5">3. Publish</strong>
          Check the dashboard and publish it for operators. Later edits remain in draft until you publish again.
        </li>
      </ol>
      <div className="mt-5 flex flex-wrap gap-2">
        <Button variant="primary" onClick={onCreate} icon={<Plus className="w-4 h-4" />}>
          New dashboard
        </Button>
        <Button variant="outline" onClick={onImport} icon={<Upload className="w-4 h-4" />}>
          Import JSON
        </Button>
      </div>
    </div>
  </div>
);

export const DuplicateDialog: React.FC<{ source: { id: string; name: string } | null; onClose: () => void; onDone: (id: string, name: string) => void }> = ({ source, onClose, onDone }) => {
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (source) {
      setName(`Copy of ${source.name}`.slice(0, 160));
      setError(null);
    }
  }, [source]);
  const submit = async () => {
    if (!source || !name.trim() || busy) return;
    setBusy(true);
    try {
      const res = await duplicateDashboard(source.id, name.trim());
      onDone(res.id, res.name);
    } catch (e) {
      setError(errorLine(e, 'Could not duplicate the dashboard.'));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog
      open={!!source}
      onClose={onClose}
      busy={busy}
      title="Duplicate dashboard"
      subtitle="The copy is a new draft; it is not published."
      width="sm"
      footer={
        <>
          <Button variant="outline" onClick={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button variant="primary" onClick={() => void submit()} loading={busy} disabled={!name.trim()}>
            Duplicate
          </Button>
        </>
      }
    >
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <label htmlFor="dash-dup-name" className="block text-[12px] font-semibold text-[#334568] mb-1">
          Name
        </label>
        <input id="dash-dup-name" className="fx-input" value={name} maxLength={160} onChange={(e) => setName(e.target.value)} />
        {error && (
          <p role="alert" className="mt-2 text-[12px] text-red-700">
            {error}
          </p>
        )}
      </form>
    </Dialog>
  );
};
