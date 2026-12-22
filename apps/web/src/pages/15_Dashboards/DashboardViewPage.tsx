/**
 * View mode (/dashboards/:dashboardId): the published revision, read-only. Variables and the time range
 * are kept in the URL (`?var-<id>=<uuid>&range=1h` or `from`/`to`), validated against the document and
 * the Asset Hierarchy. Kiosk (`?kiosk=1`) shows the canvas alone, optionally in browser full screen.
 * Local editors can open a single panel in the draft. Mirrors and kiosk stay read-only.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { Archive, ArrowLeft, LayoutDashboard, Lock, Maximize, Minimize, Pencil } from 'lucide-react';
import { useDashboardWrite } from '../../features/dashboard/useDashboardWrite';
import { Button } from '../../components/common/Button';
import { ActionToast, useActionToast } from '../../components/common/ActionToast';
import { useNow } from '../13_DataModels/ui';
import { EmptyState, ErrorBanner, LoadingBlock } from '../historian/hsUi';
import { errorInfo, getDashboard, getPublished, getRemoteDashboard } from '../../features/dashboard/api';
import { DashboardCanvas } from '../../features/dashboard/components/DashboardCanvas';
import { PopupTrendDialog } from '../../features/dashboard/components/PopupTrendDialog';
import { DataFreshnessIndicator, LiveIndicator, RefreshSelect, TimeRangePicker, VariableBar } from '../../features/dashboard/components/controls';
import { MissingBindingsBanner } from '../../features/dashboard/components/MissingBindingsBanner';
import { WidgetDataDialog, WidgetFullscreenDialog } from '../../features/dashboard/components/WidgetDialogs';
import { normalizeDocument } from '../../features/dashboard/document';
import { isUuid, navUrl } from '../../features/dashboard/nav';
import { useThemePresets, useWidgetRegistry } from '../../features/dashboard/registry';
import { DashboardRuntimeProvider, useRuntimeFreshness, useRuntimeStatus } from '../../features/dashboard/runtime/RuntimeProvider';
import { useSourceCatalog } from '../../features/dashboard/sources';
import { resolveTheme } from '../../features/dashboard/theme';
import { isRefreshPolicy, rangeFromParams, sameRange, writeRangeParams } from '../../features/dashboard/timeRange';
import type { DashboardDocument, DashboardWidget, NavTarget, PublishedDashboard, RefreshPolicy, RemoteDashboardDetail, SeriesData, SourceItem, SourceResource, TimeRange } from '../../features/dashboard/types';

const PanelEditor = React.lazy(() => import('./studio/PanelEditor'));

type LoadState =
  | { kind: 'loading' }
  | { kind: 'ready'; dash: PublishedDashboard; doc: DashboardDocument }
  | { kind: 'remote'; remote: RemoteDashboardDetail; dash: PublishedDashboard | null; doc: DashboardDocument | null }
  | { kind: 'not_published'; name: string; description: string }
  | { kind: 'archived'; name: string }
  | { kind: 'not_found' }
  | { kind: 'error'; error: unknown };

/** Variable values from the URL, validated (UUID, known resource of the right type when the catalog is loaded). */
function variablesFrom(doc: DashboardDocument, params: URLSearchParams, resources: Map<string, SourceResource> | null): Record<string, string | null> {
  const out: Record<string, string | null> = {};
  for (const v of doc.variables) {
    const raw = params.get(`var-${v.id}`);
    let value: string | null = v.default ?? null;
    if (raw !== null) {
      if (raw === '' || raw === 'none') value = null;
      else if (isUuid(raw)) {
        const r = resources?.get(raw);
        if (!resources || (r && (!v.resource_type || r.type_key === v.resource_type))) value = raw;
      }
    }
    out[v.id] = value;
  }
  return out;
}

export const DashboardViewPage: React.FC = () => {
  const { dashboardId = '' } = useParams();
  const [searchParams] = useSearchParams();
  const remoteFlag = searchParams.get('remote') === '1';
  const writable = useDashboardWrite(remoteFlag, searchParams.get('kiosk') === '1');
  const [state, setState] = useState<LoadState>({ kind: 'loading' });
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    const ctrl = new AbortController();
    if (!isUuid(dashboardId)) {
      // A malformed id (e.g. /dashboards/templates) is simply not a dashboard: no request, no retry banner.
      setState({ kind: 'not_found' });
      return () => ctrl.abort();
    }
    setState({ kind: 'loading' });
    if (remoteFlag) {
      // Read-only Edge mirror: never falls back to a local dashboard copy.
      getRemoteDashboard(dashboardId, ctrl.signal)
        .then((remote) => {
          if (ctrl.signal.aborted) return;
          const remoteDoc = remote.document;
          if (remote.metadata_only || !remoteDoc) {
            setState({ kind: 'remote', remote, dash: null, doc: null });
            return;
          }
          const dash: PublishedDashboard = {
            id: remote.id,
            name: remote.name,
            description: remote.description,
            revision: remote.revision,
            published_at: remote.updated_at || remote.published_at || '',
            archived_at: null,
            document: remoteDoc,
          };
          setState({ kind: 'remote', remote, dash, doc: normalizeDocument(remoteDoc) });
        })
        .catch((e) => {
          if (ctrl.signal.aborted) return;
          if (errorInfo(e).status === 404) setState({ kind: 'not_found' });
          else setState({ kind: 'error', error: e });
        });
      return () => ctrl.abort();
    }
    getPublished(dashboardId, ctrl.signal)
      .then((dash) => {
        if (ctrl.signal.aborted) return;
        // Archived dashboards stop opening for viewers (the archive dialog promises it); the Studio offers unarchive.
        setState(dash.archived_at ? { kind: 'archived', name: dash.name } : { kind: 'ready', dash, doc: normalizeDocument(dash.document) });
      })
      .catch(async (e) => {
        if (ctrl.signal.aborted) return;
        const info = errorInfo(e);
        if (info.code === 'NOT_PUBLISHED' || (info.status === 404 && info.code !== 'NOT_FOUND')) {
          try {
            const d = await getDashboard(dashboardId, ctrl.signal);
            if (ctrl.signal.aborted) return;
            setState({ kind: 'not_published', name: d.name, description: d.description });
            return;
          } catch (e2) {
            if (ctrl.signal.aborted) return;
            if (errorInfo(e2).status === 404) {
              setState({ kind: 'not_found' });
              return;
            }
          }
        }
        if (info.status === 404) setState({ kind: 'not_found' });
        else setState({ kind: 'error', error: e });
      });
    return () => ctrl.abort();
  }, [dashboardId, nonce, remoteFlag]);

  if (state.kind === 'loading') return <LoadingBlock label="Opening the dashboard…" />;
  if (state.kind === 'error')
    return (
      <div className="space-y-4">
        <BackLink />
        <ErrorBanner error={state.error} subject="the dashboard" onRetry={() => setNonce((n) => n + 1)} />
      </div>
    );
  if (state.kind === 'not_found')
    return (
      <div className="space-y-4">
        <BackLink />
        <EmptyState icon={<LayoutDashboard className="w-6 h-6" />} title="Dashboard not found" action={<Link to="/dashboards" className="fx-btn fx-btn-secondary">All dashboards</Link>}>
          It may have been archived or deleted, or the link is wrong.
        </EmptyState>
      </div>
    );
  if (state.kind === 'archived')
    return (
      <div className="space-y-4">
        <BackLink />
        <EmptyState icon={<Archive className="w-6 h-6" />} title={`“${state.name}” is archived`} action={<Link to="/dashboards" className="fx-btn fx-btn-secondary">All dashboards</Link>}>
          Archived dashboards do not open. An editor can unarchive it from the Archived filter of the dashboard list.
        </EmptyState>
      </div>
    );
  if (state.kind === 'not_published')
    return (
      <div className="space-y-4">
        <BackLink />
        <EmptyState
          icon={<LayoutDashboard className="w-6 h-6" />}
          title={`“${state.name}” is not published yet`}
          action={writable && (
            <Link to={`/dashboards/${dashboardId}/edit`} className="fx-btn fx-btn-primary">
              <Pencil className="w-4 h-4" aria-hidden="true" /> Edit in Studio
            </Link>
          )}
        >
          {writable ? 'Open the dashboard in Studio, bind its widgets to data and publish it.' : 'An editor must publish this dashboard before you can view it.'}
        </EmptyState>
      </div>
    );
  if (state.kind === 'remote') {
    if (!state.remote.document || !state.dash || !state.doc) {
      return <RemoteMetadataView remote={state.remote} />;
    }
    return <PublishedView dashboardId={dashboardId} dash={state.dash} doc={state.doc} remote={state.remote} />;
  }
  return <PublishedView dashboardId={dashboardId} dash={state.dash} doc={state.doc} />;
};

/** Remote Edge dashboard whose mirrored document cannot be rendered: honest metadata-only view (no local copy). */
const RemoteMetadataView: React.FC<{ remote: RemoteDashboardDetail }> = ({ remote }) => {
  const origin = remote.origin_label || remote.origin_installation_id || 'Edge installation';
  return (
    <div className="space-y-4">
      <BackLink />
      <div className="flex flex-col lg:flex-row lg:items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 className="text-[20px] font-bold text-[#111B37] leading-tight break-words">{remote.name}</h1>
          {remote.description && <p className="text-[13px] text-[#657794] mt-0.5">{remote.description}</p>}
          <p className="text-[11px] text-[#94A3B8] mt-0.5">
            Edge: {origin} · Revision {remote.revision} · mirrored {remote.updated_at ? new Date(remote.updated_at).toLocaleString() : '—'}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <span className="inline-flex items-center gap-1.5 rounded-full border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-[11px] font-semibold text-indigo-900">
            <Lock className="w-3.5 h-3.5" aria-hidden="true" /> Read-only Edge mirror
          </span>
          <span className="inline-flex items-center rounded-full border border-amber-200 bg-amber-50 px-2.5 py-1 text-[11px] font-semibold text-amber-900">
            Metadata only
          </span>
        </div>
      </div>
      <div role="status" className="rounded-xl border border-amber-200 bg-amber-50/80 p-4 text-[13px] text-amber-950 space-y-1.5">
        <p className="font-semibold">This remote dashboard can be listed, but its layout cannot be rendered here.</p>
        <p>
          {remote.capability_message || 'The mirrored Edge dashboard document is missing or not supported by this Center version.'}
          {remote.capability_reason ? <span className="opacity-70"> ({remote.capability_reason})</span> : null}
        </p>
        <p className="text-[12px] text-amber-900/80">
          Center does not keep an editable local copy of this dashboard and does not pretend it is synchronizing locally. Open or edit it on the Edge installation
          (“{origin}”), publish there, and wait for the mirrored revision to arrive.
        </p>
        <div className="mt-2 grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-1 text-[12px]">
          <div><span className="font-semibold">Origin Edge:</span> {origin}</div>
          <div><span className="font-semibold">Link status:</span> {remote.link_status || 'UNKNOWN'}</div>
          <div><span className="font-semibold">Published revision:</span> r{remote.published_revision}</div>
          <div><span className="font-semibold">Last mirrored update:</span> {remote.updated_at ? new Date(remote.updated_at).toLocaleString() : '—'}</div>
          <div><span className="font-semibold">Source ID:</span> <span className="font-mono text-[11px]">{remote.id}</span></div>
          <div><span className="font-semibold">Origin installation:</span> <span className="font-mono text-[11px]">{remote.origin_installation_id || '—'}</span></div>
          <div><span className="font-semibold">Permissions:</span> {remote.read_only ? 'Read-only (viewer)' : 'Read-only'}</div>
          <div><span className="font-semibold">Capability:</span> {remote.capability}</div>
        </div>
      </div>
      <Link to="/dashboards" className="fx-btn fx-btn-secondary">Back to dashboards</Link>
    </div>
  );
};

const BackLink: React.FC = () => (
  <Link to="/dashboards" className="inline-flex items-center gap-1.5 text-[12px] font-semibold text-[#657794] hover:text-[#111B37]">
    <ArrowLeft className="w-3.5 h-3.5" aria-hidden="true" /> All dashboards
  </Link>
);

const PublishedView: React.FC<{ dashboardId: string; dash: PublishedDashboard; doc: DashboardDocument; remote?: RemoteDashboardDetail }> = ({ dashboardId, dash, doc, remote }) => {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const { defs, limits, error: regError, loading: regLoading, reload: reloadRegistry } = useWidgetRegistry();
  const { presets } = useThemePresets();
  const { catalog, resourcesById, loading: catLoading } = useSourceCatalog(true);
  const theme = useMemo(() => resolveTheme(doc.settings.theme, presets), [doc.settings.theme, presets]);
  const { toast, show, dismiss } = useActionToast();

  const urlRange = rangeFromParams(params);
  const [timeRange, setTimeRange] = useState<TimeRange>(urlRange || doc.settings.time_range);
  const urlRefresh = params.get('refresh');
  const [refresh, setRefresh] = useState<RefreshPolicy>(isRefreshPolicy(urlRefresh) ? urlRefresh : doc.settings.refresh);
  const [variables, setVariables] = useState<Record<string, string | null>>(() => variablesFrom(doc, params, null));
  const kiosk = params.get('kiosk') === '1';

  // Re-validate URL variables once the Asset Hierarchy is known (unknown / wrong-type ids fall back to the default).
  const validatedRef = useRef(false);
  useEffect(() => {
    if (!catalog || validatedRef.current) return;
    validatedRef.current = true;
    setVariables(variablesFrom(doc, params, resourcesById));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [catalog]);

  // URL sync (replace: changing a selector is not a navigation step).
  useEffect(() => {
    const next = new URLSearchParams(params);
    for (const key of Array.from(next.keys())) if (key.startsWith('var-')) next.delete(key);
    for (const v of doc.variables) {
      const value = variables[v.id] ?? null;
      if (value !== (v.default ?? null)) next.set(`var-${v.id}`, value ?? 'none');
    }
    writeRangeParams(next, sameRange(timeRange, doc.settings.time_range) ? null : timeRange);
    if (refresh !== doc.settings.refresh) next.set('refresh', refresh);
    else next.delete('refresh');
    if (next.toString() !== params.toString()) setParams(next, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [variables, timeRange, refresh]);

  const effectiveDoc = useMemo<DashboardDocument>(() => (refresh === doc.settings.refresh ? doc : { ...doc, settings: { ...doc.settings, refresh } }), [doc, refresh]);

  const onNavigate = useCallback(
    (target: NavTarget) => {
      const rangeParams = new URLSearchParams();
      writeRangeParams(rangeParams, timeRange);
      const url = navUrl(target, { variables, range: rangeParams });
      if (url) navigate(url);
      else show({ message: 'This link target is not allowed.', tone: 'error' });
    },
    [navigate, variables, timeRange, show],
  );

  const setKiosk = (on: boolean) => {
    const next = new URLSearchParams(params);
    if (on) next.set('kiosk', '1');
    else next.delete('kiosk');
    setParams(next, { replace: true });
  };

  const [popupTrend, setPopupTrend] = useState<{ series: SeriesData[]; title?: string } | null>(null);
  const openPopupTrend = useCallback((series: SeriesData[], title?: string) => setPopupTrend({ series, title }), []);

  if (regError && !defs.size)
    return (
      <div className="space-y-4">
        <BackLink />
        <ErrorBanner error={regError} subject="the widget library" onRetry={reloadRegistry} />
      </div>
    );
  if (regLoading && !defs.size) return <LoadingBlock label="Opening the dashboard…" />;

  return (
    <DashboardRuntimeProvider
      document={effectiveDoc}
      timeRange={timeRange}
      variables={variables}
      defs={defs}
      limits={limits}
      theme={theme}
      resources={resourcesById}
      mode="view"
      onPopupTrend={openPopupTrend}
    >
      <ViewBody
        dashboardId={dashboardId}
        dash={dash}
        doc={effectiveDoc}
        remote={remote}
        kiosk={kiosk}
        setKiosk={setKiosk}
        timeRange={timeRange}
        setTimeRange={setTimeRange}
        refresh={refresh}
        setRefresh={setRefresh}
        variables={variables}
        setVariable={(id, value) => setVariables((prev) => ({ ...prev, [id]: value }))}
        resources={catalog?.resources || []}
        catalogItems={catalog?.items || []}
        resourcesLoading={catLoading && !catalog}
        onNavigate={onNavigate}
        canvasBg={theme.canvas}
      />
      <PopupTrendDialog open={!!popupTrend} series={popupTrend?.series || []} title={popupTrend?.title} onClose={() => setPopupTrend(null)} />
      <ActionToast toast={toast} onDismiss={dismiss} />
    </DashboardRuntimeProvider>
  );
};

const ViewBody: React.FC<{
  dashboardId: string;
  dash: PublishedDashboard;
  doc: DashboardDocument;
  remote?: RemoteDashboardDetail;
  kiosk: boolean;
  setKiosk: (on: boolean) => void;
  timeRange: TimeRange;
  setTimeRange: (r: TimeRange) => void;
  refresh: RefreshPolicy;
  setRefresh: (r: RefreshPolicy) => void;
  variables: Record<string, string | null>;
  setVariable: (id: string, value: string | null) => void;
  resources: SourceResource[];
  catalogItems: SourceItem[];
  resourcesLoading: boolean;
  onNavigate: (t: NavTarget) => void;
  canvasBg: string;
}> = ({ dashboardId, dash, doc, remote, kiosk, setKiosk, timeRange, setTimeRange, refresh, setRefresh, variables, setVariable, resources, catalogItems, resourcesLoading, onNavigate, canvasBg }) => {
  const status = useRuntimeStatus();
  const freshness = useRuntimeFreshness();
  const now = useNow(5000);
  const [dataWidget, setDataWidget] = useState<DashboardWidget | null>(null);
  const [fullWidget, setFullWidget] = useState<DashboardWidget | null>(null);
  const kioskRef = useRef<HTMLDivElement>(null);
  // Stable identity: a new object per render would re-render every widget cell (WidgetCell is memoized).
  const editable = useDashboardWrite(!!remote, kiosk);
  const [editing, setEditing] = useState<DashboardWidget | null>(null);
  const { toast, show, dismiss } = useActionToast();
  const navigate = useNavigate();
  const viewActions = useMemo(() => ({
    onViewData: setDataWidget,
    onFullscreen: setFullWidget,
    onEditPanel: editable ? setEditing : undefined,
  }), [editable]);

  // Kiosk: Escape leaves (when no dialog is open); leaving browser full screen keeps kiosk on.
  useEffect(() => {
    if (!kiosk) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || document.querySelector('[aria-modal="true"]')) return;
      if (document.fullscreenElement) return; // the browser leaves full screen first
      setKiosk(false);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [kiosk, setKiosk]);

  const [isFull, setIsFull] = useState(false);
  useEffect(() => {
    const on = () => setIsFull(!!document.fullscreenElement);
    document.addEventListener('fullscreenchange', on);
    return () => document.removeEventListener('fullscreenchange', on);
  }, []);
  const toggleBrowserFullscreen = () => {
    if (document.fullscreenElement) void document.exitFullscreen?.();
    else void kioskRef.current?.requestFullscreen?.().catch(() => undefined);
  };

  const published = new Date(dash.published_at);
  const remoteOrigin = remote ? remote.origin_label || remote.origin_installation_id || 'Edge' : null;
  const meta = remote
    ? `Read-only Edge mirror · ${remoteOrigin} · Revision ${dash.revision} · mirrored ${remote.updated_at ? new Date(remote.updated_at).toLocaleString() : '—'}`
    : `Revision ${dash.revision} · published ${Number.isFinite(published.getTime()) ? published.toLocaleString() : '—'}`;
  const hasDataBindings = useMemo(
    () => doc.widgets.some((w) => w.bindings.length > 0) || (doc.objects || []).some((o) => o.bindings.length > 0),
    [doc.widgets, doc.objects],
  );

  const controls = hasDataBindings ? (
    <div className="flex flex-wrap items-center gap-2">
      <TimeRangePicker value={timeRange} onChange={setTimeRange} ariaLabel="Dashboard time range" />
      <RefreshSelect value={refresh} onChange={setRefresh} onRefreshNow={status.refresh} busy={status.pending > 0} />
      <LiveIndicator stream={status.stream} lastUpdateAt={status.lastUpdateAt} now={now} />
      <DataFreshnessIndicator freshness={hasDataBindings ? freshness : null} />
    </div>
  ) : (
    <span className="inline-flex items-center px-2.5 py-1 rounded-full text-[11px] font-semibold bg-slate-100 text-[#475569] border border-[#D4DFEC]">
      Static dashboard
    </span>
  );

  const canvas = (
    <DashboardCanvas
      document={doc}
      mode="view"
      view={viewActions}
      onNavigate={onNavigate}
      empty={
        <div className="text-center text-[13px]" style={{ color: 'var(--dash-text-muted)' }}>
          This revision has no widget visible at this screen width.
        </div>
      }
    />
  );

  const dialogs = (
    <>
      {editing && editable && (
        <React.Suspense fallback={<LoadingBlock label="Loading panel editor…" />}>
          <PanelEditor
            dashboardId={dashboardId}
            published={editing}
            onClose={() => setEditing(null)}
            onSaved={() => {
              setEditing(null);
              show({
                message: 'Panel saved to draft. The published dashboard is unchanged.',
                tone: 'success',
                action: { label: 'Review in Studio', run: () => navigate(`/dashboards/${dashboardId}/edit`) },
              });
            }}
          />
        </React.Suspense>
      )}
      <ActionToast toast={toast} onDismiss={dismiss} />
      <WidgetDataDialog widget={dataWidget} onClose={() => setDataWidget(null)} />
      <WidgetFullscreenDialog widget={fullWidget} onClose={() => setFullWidget(null)} onNavigate={onNavigate} />
    </>
  );

  if (kiosk) {
    return (
      <div ref={kioskRef} className="fixed inset-0 z-[55] overflow-y-auto" style={{ background: canvasBg }} role="region" aria-label={`${dash.name} (kiosk)`}>
        <div className="sticky top-0 z-10 flex flex-wrap items-center gap-2 px-3 py-2 bg-white/90 backdrop-blur border-b border-[#E3EAF3]">
          <h1 className="text-[15px] font-bold text-[#111B37] truncate mr-auto">{dash.name}</h1>
          {doc.variables.length > 0 && <VariableBar variables={doc.variables} values={variables} onChange={setVariable} resources={resources} loading={resourcesLoading} />}
          {controls}
          <Button size="sm" variant="outline" icon={isFull ? <Minimize className="w-3.5 h-3.5" /> : <Maximize className="w-3.5 h-3.5" />} onClick={toggleBrowserFullscreen}>
            {isFull ? 'Exit full screen' : 'Full screen'}
          </Button>
          <Button size="sm" variant="outline" onClick={() => setKiosk(false)} title="Leave kiosk (Esc)">
            Exit kiosk
          </Button>
        </div>
        <div className="p-1">{canvas}</div>
        {dialogs}
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-col lg:flex-row lg:items-start justify-between gap-3">
        <div className="min-w-0">
          <BackLink />
          <h1 className="mt-1 text-[20px] font-bold text-[#111B37] leading-tight break-words">{dash.name}</h1>
          {dash.description && <p className="text-[13px] text-[#657794] mt-0.5">{dash.description}</p>}
          <p className="text-[11px] text-[#94A3B8] mt-0.5 flex flex-wrap items-center gap-1.5">
            {remote && (
              <span className="inline-flex items-center gap-1 rounded-full border border-indigo-200 bg-indigo-50 px-1.5 py-[0.5px] text-[10px] font-semibold text-indigo-900">
                <Lock className="w-3 h-3" aria-hidden="true" /> Read-only Edge mirror
              </span>
            )}
            {meta}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <Button variant="outline" icon={<Maximize className="w-4 h-4" />} onClick={() => setKiosk(true)} title="Show only the dashboard (kiosk)">
            Kiosk
          </Button>
          {remote ? (
            <span
              className="inline-flex items-center gap-1.5 h-9 px-3 rounded-lg border border-indigo-200 bg-indigo-50 text-[12px] font-semibold text-indigo-900"
              title={`Mirrored read-only from Edge “${remoteOrigin}” (link ${remote.link_status || 'UNKNOWN'}). Center does not keep an editable local copy.`}
            >
              <Lock className="w-3.5 h-3.5" aria-hidden="true" /> Read-only remote
            </span>
          ) : editable && (
            <Link to={`/dashboards/${dashboardId}/edit`} className="fx-btn fx-btn-secondary">
              <Pencil className="w-4 h-4" aria-hidden="true" /> Edit
            </Link>
          )}
        </div>
      </div>
      {remote && (
        <div className="rounded-lg border border-indigo-200 bg-indigo-50/70 px-3 py-2 text-[12px] text-indigo-950">
          Mirrored read-only from Edge “{remoteOrigin}” · origin installation{' '}
          <span className="font-mono text-[11px]">{remote.origin_installation_id || '—'}</span> · link {remote.link_status || 'UNKNOWN'} · capability {remote.capability}.
          This is a mirrored published revision, not a local editable dashboard; changes must be made on the Edge and republished. Values shown from mirrored
          sources are the last synchronized snapshots.
        </div>
      )}
      <div className="flex flex-wrap items-center justify-between gap-2 bg-white border border-[#CBD5E1] rounded-xl p-2.5">
        {doc.variables.length > 0 ? (
          <VariableBar variables={doc.variables} values={variables} onChange={setVariable} resources={resources} loading={resourcesLoading} />
        ) : (
          <span className="text-[12px] text-[#657794]">
            {hasDataBindings ? 'Live values update as they arrive; history follows the refresh setting.' : 'Static layout — no live data bindings configured.'}
          </span>
        )}
        {controls}
      </div>
      {status.resolveError && <ErrorBanner error={new Error(status.resolveError)} subject="the data sources" onRetry={status.refresh} />}
      <MissingBindingsBanner catalogItems={catalogItems} readOnly />
      <div className="rounded-xl overflow-hidden border border-[#E3EAF3]" style={{ background: canvasBg }}>
        {canvas}
      </div>
      {dialogs}
    </div>
  );
};
