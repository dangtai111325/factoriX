/**
 * Dashboard Studio (/dashboards/:dashboardId/edit). Three areas under one toolbar:
 *   left   — Widgets / Data / Variables / Settings
 *   center — the grid canvas (react-grid-layout) at the chosen breakpoint, or a view-mode preview
 *   right  — the inspector of the selected widget
 * The draft is edited locally with undo/redo and saved explicitly (Ctrl+S); a version conflict offers
 * reload or overwrite; publishing validates first and is blocked by errors. Leaving with unsaved changes
 * asks first. The Studio covers the main navigation (it needs the width) and requires ≥ 1024 px.
 */
import { useAuth } from '../../../features/auth';
import { readShelf, updateShelf } from '../../../features/dashboard/symbolLibrary';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useDashboardWrite } from '../../../features/dashboard/useDashboardWrite';
import { Link, Navigate, useLocation, useNavigate, useParams } from 'react-router-dom';
import {
  Archive,
  ArchiveRestore,
  ArrowLeft,
  Copy,
  Download,
  Eye,
  EyeOff,
  FileStack,
  Grid3x3,
  History,
  Layers,
  LayoutGrid,
  ListChecks,
  Monitor,
  MoreHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Pencil,
  Redo2,
  Save,
  Send,
  Settings2,
  Shapes,
  Sparkles,
  Undo2,
  Variable,
  Database,
  ZoomIn,
} from 'lucide-react';
import { Button } from '../../../components/common/Button';
import { ConfirmDialog } from '../../../components/common/ConfirmDialog';
import { MenuButton } from '../../../components/common/MenuButton';
import { ActionToast, useActionToast } from '../../../components/common/ActionToast';
import { useNow } from '../../13_DataModels/ui';
import { EmptyState, ErrorBanner, LoadingBlock } from '../../historian/hsUi';
import { useLeaveGuard } from '../../06_AddDataWizard/useLeaveGuard';
import {
  createTemplate,
  dashboardWriteUnconfirmed,
  downloadJson,
  errorInfo,
  errorLine,
  exportDashboard,
  getDashboard,
  patchDashboard,
  publishDashboard,
  restoreRevision,
  safeFileName,
  unarchiveDashboard,
  validateDashboard,
} from '../../../features/dashboard/api';
import { DashboardCanvas, type CanvasEditProps } from '../../../features/dashboard/components/DashboardCanvas';
import { type CanvasModeEditProps } from '../../../features/dashboard/canvas/CoordinateCanvas';
import { LazyTrendDialog } from '../../../features/dashboard/components/LazyTrendDialog';
import { DataFreshnessIndicator, DashboardStatusChip, LiveIndicator, RefreshSelect, TimeRangePicker, VariableBar } from '../../../features/dashboard/components/controls';
import { MissingBindingsBanner } from '../../../features/dashboard/components/MissingBindingsBanner';
import { WidgetDataDialog, WidgetFullscreenDialog } from '../../../features/dashboard/components/WidgetDialogs';
import {
  applyGridLayout,
  createCanvasCustomSymbolObject,
  createCanvasShapeObject,
  createCanvasSymbolObject,
  createCanvasWidgetObject,
  createWidget,
  documentBytes,
  documentOptionErrors,
  duplicateWidgetIn,
  gridToCanvasDocument,
  newBinding,
  newCanvasObjectId,
  normalizeDocument,
  removeCanvasObjects,
  sourceFromToken,
  sourceKey,
  structuredCloneSafe,
} from '../../../features/dashboard/document';
import { useSymbolTypes, useThemePresets, useWidgetRegistry } from '../../../features/dashboard/registry';
import { DashboardRuntimeProvider, useRuntimeFreshness, useRuntimeStatus } from '../../../features/dashboard/runtime/RuntimeProvider';
import { isUuid } from '../../../features/dashboard/nav';
import { issueSourceLabel, useSourceCatalog } from '../../../features/dashboard/sources';
import { resolveTheme } from '../../../features/dashboard/theme';
import type {
  Breakpoint,
  CanvasObject,
  CustomSymbolDef,
  DashboardDetail,
  DashboardDocument,
  DashboardWidget,
  NavTarget,
  RefreshPolicy,
  SeriesData,
  SourceItem,
  TimeRange,
  ValidationIssue,
  WidgetTypeDef,
} from '../../../features/dashboard/types';
import { DuplicateDialog } from '../DashboardListPage';
import { CanvasObjectInspector } from './CanvasObjectInspector';
import { EmptyInspector, Inspector, type InspectorTab } from './Inspector';
import { useSourceNavigation } from '../../../features/dashboard/components/SourcePicker';
import { FirstWidget } from './StudioPrompts';
import { DataPanel, LayersPanel, SettingsPanel, ShapesPanel, SymbolsPanel, VariablesPanel, WidgetsPanel } from './LeftPanels';
import { ConflictDialog, CustomSymbolDialog, PublishDialog, RevisionsDialog, SaveTemplateDialog, ValidateDialog } from './StudioDialogs';
import { saveSnapshot, useEditorHistory } from './useEditorHistory';

// ------------------------------------------------------------------ page (load + guards)

function useMinWidth(px: number): boolean {
  const query = `(min-width: ${px}px)`;
  const [ok, setOk] = useState(() => (typeof window !== 'undefined' && window.matchMedia ? window.matchMedia(query).matches : true));
  useEffect(() => {
    if (!window.matchMedia) return;
    const mq = window.matchMedia(query);
    const on = () => setOk(mq.matches);
    mq.addEventListener('change', on);
    return () => mq.removeEventListener('change', on);
  }, [query]);
  return ok;
}

export const DashboardStudioPage: React.FC = () => {
  const writable = useDashboardWrite();
  return writable ? <StudioLoader /> : <Navigate to=".." relative="path" replace />;
};

const StudioLoader: React.FC = () => {
  const { dashboardId = '' } = useParams();
  const wide = useMinWidth(1024);
  const [state, setState] = useState<{ kind: 'loading' } | { kind: 'ready'; detail: DashboardDetail; key: number } | { kind: 'error'; error: unknown } | { kind: 'not_found' }>({
    kind: 'loading',
  });
  const [nonce, setNonce] = useState(0);

  const load = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const detail = await getDashboard(dashboardId, signal);
        setState({ kind: 'ready', detail, key: Date.now() });
      } catch (e) {
        if (signal?.aborted) return;
        setState(errorInfo(e).status === 404 ? { kind: 'not_found' } : { kind: 'error', error: e });
      }
    },
    [dashboardId],
  );
  useEffect(() => {
    const ctrl = new AbortController();
    if (!isUuid(dashboardId)) {
      setState({ kind: 'not_found' });
      return () => ctrl.abort();
    }
    setState({ kind: 'loading' });
    void load(ctrl.signal);
    return () => ctrl.abort();
  }, [load, nonce]);

  if (!wide)
    return (
      <EmptyState
        icon={<Monitor className="w-6 h-6" />}
        title="The Studio needs a wider screen"
        action={
          <>
            <Link to={`/dashboards/${dashboardId}`} className="fx-btn fx-btn-secondary">
              Open the published view
            </Link>
            <Link to="/dashboards" className="fx-btn fx-btn-secondary">
              All dashboards
            </Link>
          </>
        }
      >
        Editing a dashboard needs a screen at least 1024 px wide. Viewing works on any screen.
      </EmptyState>
    );
  if (state.kind === 'loading') return <LoadingBlock label="Opening the Studio…" />;
  if (state.kind === 'not_found')
    return (
      <EmptyState icon={<LayoutGrid className="w-6 h-6" />} title="Dashboard not found" action={<Link to="/dashboards" className="fx-btn fx-btn-secondary">All dashboards</Link>}>
        It may have been deleted, or the link is wrong.
      </EmptyState>
    );
  if (state.kind === 'error') return <ErrorBanner error={state.error} subject="the dashboard" onRetry={() => setNonce((n) => n + 1)} />;
  if (state.detail.archived_at) return <ArchivedNotice detail={state.detail} onUnarchived={() => setNonce((n) => n + 1)} />;
  return <StudioEditor key={state.key} initial={state.detail} reloadPage={() => setNonce((n) => n + 1)} />;
};

const ArchivedNotice: React.FC<{ detail: DashboardDetail; onUnarchived: () => void }> = ({ detail, onUnarchived }) => {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <EmptyState
      icon={<Archive className="w-6 h-6" />}
      title={`“${detail.name}” is archived`}
      action={
        <>
          <Button
            variant="primary"
            loading={busy}
            icon={<ArchiveRestore className="w-4 h-4" />}
            onClick={async () => {
              setBusy(true);
              try {
                await unarchiveDashboard(detail.id, detail.version);
                onUnarchived();
              } catch (e) {
                setError(errorLine(e, 'Could not unarchive the dashboard.'));
              } finally {
                setBusy(false);
              }
            }}
          >
            Unarchive and edit
          </Button>
          <Link to="/dashboards" className="fx-btn fx-btn-secondary">
            All dashboards
          </Link>
        </>
      }
    >
      Unarchive this dashboard to edit it. Archived dashboards are permanently deleted after 30 days by default if not restored.
      {error && <span className="block text-red-700 mt-1">{error}</span>}
    </EmptyState>
  );
};

// ------------------------------------------------------------------ editor

type LeftTab = 'widgets' | 'symbols' | 'shapes' | 'layers' | 'data' | 'variables' | 'settings';

interface Meta {
  version: number;
  draft_revision: number;
  published_revision: number | null;
  published_at: string | null;
  has_unpublished_changes: boolean;
}

function metaOf(d: DashboardDetail): Meta {
  return {
    version: d.version,
    draft_revision: d.draft_revision,
    published_revision: d.published_revision,
    published_at: d.published_at,
    has_unpublished_changes: d.has_unpublished_changes,
  };
}

function isTextField(el: Element | null): boolean {
  if (!el) return false;
  const tag = el.tagName;
  if (tag === 'TEXTAREA' || tag === 'SELECT' || (el as HTMLElement).isContentEditable) return true;
  if (tag !== 'INPUT') return false;
  const type = (el as HTMLInputElement).type;
  return !['checkbox', 'radio', 'button', 'range', 'color', 'file'].includes(type);
}

const StudioEditor: React.FC<{ initial: DashboardDetail; reloadPage: () => void }> = ({ initial, reloadPage }) => {
  const navigate = useNavigate();
  const dashboardId = initial.id;
  const { defs, limits, registry, error: regError, reload: reloadRegistry } = useWidgetRegistry();
  const { catalog: symbolCatalog } = useSymbolTypes();
  const { state: auth } = useAuth();
  const shelfKey = auth.status === 'authenticated' ? 'fx.symbols.v1.' + auth.user.admin_id : '';
  const [shelf, setShelf] = useState(() => ({ key: shelfKey, items: readShelf(shelfKey) }));
  const changeShelf = useCallback((id: string, action: 'toggle' | 'use') => {
    if (!shelfKey) return;
    const items = updateShelf(shelf.key === shelfKey ? shelf.items : readShelf(shelfKey), id, action);
    setShelf({ key: shelfKey, items });
    try {
      localStorage.setItem(shelfKey, JSON.stringify(items));
    } catch {
      // Keep session preferences available when the browser disables persistence.
    }
  }, [shelfKey, shelf]);
  const { presets } = useThemePresets();
  const catalog = useSourceCatalog(true);
  const history = useEditorHistory({ name: initial.name, description: initial.description || '', document: normalizeDocument(initial.document) });
  const { present, dirty } = history;
  const doc = present.document;
  const isEmpty = doc.widgets.length === 0 && (doc.objects?.length ?? 0) === 0;
  const isCanvas = doc.settings.layout_mode === 'canvas';
  const [selectedObjectId, setSelectedObjectId] = useState<string | null>(null);
  const [popupTrend, setPopupTrend] = useState<{ series: SeriesData[]; title?: string } | null>(null);
  const openPopupTrend = useCallback((series: SeriesData[], title?: string) => setPopupTrend({ series, title }), []);
  const [meta, setMeta] = useState<Meta>(() => metaOf(initial));
  const [upgradeNotes, setUpgradeNotes] = useState<string[]>(() => (Array.isArray(initial.upgrade_notes) ? initial.upgrade_notes : []));
  const { toast, show, dismiss } = useActionToast();
  const location = useLocation();
  useEffect(() => {
    const w = (location.state as { createdWarnings?: string[] } | null)?.createdWarnings;
    if (!w?.length) return;
    show({ message: `Created “${initial.name}”. ${w.length} item${w.length === 1 ? '' : 's'} need attention: ${w[0]}${w.length > 1 ? ' Use Validate to see all.' : ''}`, tone: 'info', durationMs: 12000 });
    window.history.replaceState({ ...window.history.state, usr: null }, '');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const sourceNavigation = useSourceNavigation();
  const [leftTab, setLeftTab] = useState<LeftTab>('widgets');
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>('general');
  const bp: Breakpoint = 'lg';
  const [zoom, setZoom] = useState<'fit' | '100'>('fit');
  const [showGrid, setShowGrid] = useState(true);
  const [preview, setPreview] = useState(false);
  const [panels, setPanels] = useState<{ left: boolean; right: boolean }>(() => {
    try {
      const raw = localStorage.getItem('fx.dashboard.studio.panels');
      if (raw) return { left: true, right: true, ...(JSON.parse(raw) as object) };
    } catch {
      /* UI preference only */
    }
    return { left: true, right: true };
  });
  useEffect(() => {
    try {
      localStorage.setItem('fx.dashboard.studio.panels', JSON.stringify(panels));
    } catch {
      /* not remembered */
    }
  }, [panels]);

  // Runtime inputs of the Studio canvas / preview (session only, never saved).
  const [runVars, setRunVars] = useState<Record<string, string | null>>(() => Object.fromEntries(doc.variables.map((v) => [v.id, v.default ?? null])));
  useEffect(() => {
    setRunVars((prev) => {
      const next: Record<string, string | null> = {};
      for (const v of doc.variables) next[v.id] = v.id in prev ? prev[v.id] : v.default ?? null;
      return next;
    });
  }, [doc.variables]);
  const [runRange, setRunRange] = useState<TimeRange | null>(null);
  const [runRefresh, setRunRefresh] = useState<RefreshPolicy | null>(null);
  const effectiveRange = runRange || doc.settings.time_range;
  const runtimeDoc = useMemo<DashboardDocument>(() => (runRefresh && runRefresh !== doc.settings.refresh ? { ...doc, settings: { ...doc.settings, refresh: runRefresh } } : doc), [doc, runRefresh]);
  const theme = useMemo(() => resolveTheme(doc.settings.theme, presets), [doc.settings.theme, presets]);

  const selected = selectedId ? doc.widgets.find((w) => w.id === selectedId) || null : null;
  const selectedDef = selected ? defs.get(selected.type) : undefined;
  const selectedObject = selectedObjectId ? (doc.objects || []).find((o) => o.id === selectedObjectId) || null : null;
  useEffect(() => {
    if (selectedId && !doc.widgets.some((w) => w.id === selectedId)) setSelectedId(null);
  }, [doc.widgets, selectedId]);
  useEffect(() => {
    if (selectedObjectId && !(doc.objects || []).some((o) => o.id === selectedObjectId)) setSelectedObjectId(null);
  }, [doc.objects, selectedObjectId]);

  // ---------------------------------------------------------------- mutations

  const updateDoc = useCallback((fn: (d: DashboardDocument) => DashboardDocument, coalesce?: string) => history.apply((s) => ({ document: fn(s.document) }), coalesce), [history]);
  const approveBindingCandidate = useCallback(
    (oldSource: import('../../../features/dashboard/types').SourceRef, newSource: import('../../../features/dashboard/types').SourceRef) => {
      const oldKey = sourceKey(oldSource);
      updateDoc(
        (d) => ({
          ...d,
          widgets: d.widgets.map((w) => ({
            ...w,
            bindings: (w.bindings || []).map((b) => (sourceKey(b.source) === oldKey ? { ...b, source: newSource } : b)),
          })),
          objects: (d.objects || []).map((o) => ({
            ...o,
            bindings: (o.bindings || []).map((b) => (sourceKey(b.source) === oldKey ? { ...b, source: newSource } : b)),
          })),
        }),
        `rebind:${oldKey}`,
      );
      show({ message: 'Replaced the missing source in the draft. The published revision is unchanged until you Publish.', tone: 'success' });
    },
    [updateDoc, show],
  );
  const updateWidget = useCallback(
    (id: string, fn: (w: DashboardWidget) => DashboardWidget, coalesce?: string) =>
      updateDoc((d) => ({ ...d, widgets: d.widgets.map((w) => (w.id === id ? fn(w) : w)) }), coalesce),
    [updateDoc],
  );
  const maxWidgets = limits.max_widgets || 40;
  const atCap = doc.widgets.length >= maxWidgets;

  const addWidget = useCallback(
    (def: WidgetTypeDef, at?: { bp: Breakpoint; x: number; y: number; canvasXY?: { x: number; y: number } }) => {
      if (doc.widgets.length >= maxWidgets) {
        show({ message: `A dashboard holds at most ${maxWidgets} widgets.`, tone: 'error' });
        return;
      }
      const w = createWidget(def, doc, defs, at);
      if (isCanvas) {
        const wObj = createCanvasWidgetObject(doc, w, at?.canvasXY);
        updateDoc((d) => ({ ...d, widgets: [...d.widgets, w], objects: [...(d.objects || []), wObj] }));
        setSelectedObjectId(wObj.id);
        setSelectedId(w.id);
      } else {
        updateDoc((d) => ({ ...d, widgets: [...d.widgets, w] }));
        setSelectedId(w.id);
      }
      setInspectorTab(def.data.max_bindings > 0 ? 'data' : 'general');
      if (def.data.max_bindings > 0) {
        setLeftTab('data');
        setPanels({ left: true, right: true });
      } else setPanels((p) => ({ ...p, right: true }));
    },
    [doc, defs, maxWidgets, isCanvas, updateDoc, show],
  );

  const deleteWidget = useCallback(
    (id: string) => {
      const w = doc.widgets.find((x) => x.id === id);
      if (!w) return;
      updateDoc((d) => ({
        ...d,
        widgets: d.widgets.filter((x) => x.id !== id),
        ...(d.objects ? { objects: d.objects.filter((o) => o.widget_id !== id) } : {}),
      }));
      setSelectedId(null);
      show({ message: `Deleted “${w.title || defs.get(w.type)?.label || 'widget'}”.`, action: { label: 'Undo', run: () => history.undo() } });
    },
    [doc.widgets, updateDoc, show, defs, history],
  );

  const duplicateWidget = useCallback(
    (id: string) => {
      const w = doc.widgets.find((x) => x.id === id);
      if (!w) return;
      if (doc.widgets.length >= maxWidgets) {
        show({ message: `A dashboard holds at most ${maxWidgets} widgets.`, tone: 'error' });
        return;
      }
      const copy = duplicateWidgetIn(doc, w, defs);
      updateDoc((d) => ({ ...d, widgets: [...d.widgets, copy] }));
      setSelectedId(copy.id);
    },
    [doc, defs, maxWidgets, updateDoc, show],
  );

  const addBinding = useCallback(
    (item: SourceItem, role?: string) => {
      const src = item.source ?? sourceFromToken(item.token, item.kind);
      if (!src) return;
      const maxBindings = limits.max_bindings_per_document ?? 400;
      const widgetTotal = doc.widgets.reduce((a, w) => a + w.bindings.length, 0);
      const objectTotal = (doc.objects || []).reduce((a, o) => a + o.bindings.length, 0);
      const eligibleObject =
        !!selectedObject &&
        (selectedObject.kind === 'symbol' ||
          selectedObject.kind === 'connector' ||
          (selectedObject.kind === 'image' && !!selectedObject.custom_symbol_id));
      if (!selected && eligibleObject && selectedObject) {
        if (widgetTotal + objectTotal >= maxBindings) {
          show({ message: `A dashboard holds at most ${maxBindings} data sources in total.`, tone: 'error' });
          return;
        }
        if (selectedObject.bindings.length >= 20) {
          show({ message: 'A canvas object takes at most 20 data sources.', tone: 'error' });
          return;
        }
        const fakeW = { bindings: selectedObject.bindings } as DashboardWidget;
        const b = newBinding(fakeW, src, role);
        if (!b.label && item.label) b.label = item.label.slice(0, 120);
        updateDoc((d) => ({
          ...d,
          objects: (d.objects || []).map((o) => (o.id === selectedObject.id ? { ...o, bindings: [...o.bindings, b] } : o)),
        }));
        setPanels((p) => ({ ...p, right: true }));
        return;
      }
      if (!selected || !selectedDef) return;
      if (widgetTotal + objectTotal >= maxBindings) {
        show({ message: `A dashboard holds at most ${maxBindings} data sources in total.`, tone: 'error' });
        return;
      }
      if (selected.bindings.length >= selectedDef.data.max_bindings) {
        show({ message: `This widget takes at most ${selectedDef.data.max_bindings} source${selectedDef.data.max_bindings === 1 ? '' : 's'}.`, tone: 'error' });
        return;
      }
      const wb = newBinding(selected, src, role);
      updateWidget(selected.id, (w) => ({ ...w, bindings: [...w.bindings, wb] }));
      setInspectorTab('data');
      setPanels((p) => ({ ...p, right: true }));
    },
    [selected, selectedDef, selectedObject, updateWidget, updateDoc, show, doc.widgets, doc.objects, limits.max_bindings_per_document],
  );

  // Keep multi-add atomic so Undo removes the entire batch, with no partial changes at limits.
  const batch = useMemo(() => {
    if (!selected || !selectedDef || selectedDef.data.roles?.length || selectedDef.data.max_bindings < 2) return;
    const total = [...doc.widgets, ...(doc.objects || [])].reduce((sum, owner) => sum + owner.bindings.length, 0);
    const remaining = Math.max(0, Math.min(
      selectedDef.data.max_bindings - selected.bindings.length,
      (limits.max_bindings_per_document ?? 400) - total,
    ));
    return {
      remaining,
      add: (items: SourceItem[]) => {
        if (!items.length || items.length > remaining) return;
        updateWidget(selected.id, (widget) => {
          const next = { ...widget, bindings: [...widget.bindings] };
          for (const item of items) {
            if (!item.source) return widget;
            next.bindings.push(newBinding(next, item.source));
          }
          return next;
        });
        setInspectorTab('data');
        setPanels((p) => ({ ...p, right: true }));
      },
    };
  }, [selected, selectedDef, doc.widgets, doc.objects, limits.max_bindings_per_document, updateWidget]);

  const chooseData = useCallback((id: string) => {
    setSelectedId(id);
    setInspectorTab('data');
    setLeftTab('data');
    setPanels({ left: true, right: true });
    setPreview(false);
  }, []);

  // ---------------------------------------------------------------- save / validate / publish

  const savingRef = useRef(false);
  const validationRequest = useRef<AbortController | null>(null);
  useEffect(() => () => validationRequest.current?.abort(), [dashboardId]);
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [validation, setValidation] = useState<{ open: boolean; loading: boolean; error: string | null; issues: ValidationIssue[] }>({ open: false, loading: false, error: null, issues: [] });
  const nameError = !present.name.trim() ? 'The dashboard needs a name.' : null;
  const optionErrors = useMemo(() => documentOptionErrors(doc), [doc]);
  const bytes = useMemo(() => documentBytes(doc), [doc]);
  const byteLimit = isCanvas
    ? limits.max_v2_document_bytes ?? 2_000_000
    : limits.max_document_bytes || 1_500_000;
  // The registry is the capability signal: without it the server cannot store custom symbols at all.
  const customSymbolCap = limits.max_custom_symbols ?? 0;
  const tooBig = bytes > byteLimit;

  const saveNow = useCallback(
    async (opts: { quiet?: boolean; versionOverride?: number } = {}): Promise<DashboardDetail | null> => {
      if (savingRef.current) return null;
      if (nameError) {
        show({ message: nameError, tone: 'error' });
        return null;
      }
      if (optionErrors.length > 0) {
        show({ message: optionErrors[0], tone: 'error' });
        return null;
      }
      if (tooBig) {
        show({ message: `The dashboard is larger than ${(byteLimit / 1e6).toFixed(1)} MB (images count). Remove an image or widgets.`, tone: 'error' });
        return null;
      }
      savingRef.current = true;
      setSaving(true);
      try {
        const res = await saveSnapshot(history, (snap) => patchDashboard(dashboardId, {
          version: opts.versionOverride ?? meta.version,
          name: snap.name.trim(),
          description: snap.description,
          document: snap.document,
        }));
        setMeta(metaOf(res));
        if (!opts.quiet) show({ message: 'Draft saved.', tone: 'success', durationMs: 2500 });
        return res;
      } catch (e) {
        const info = errorInfo(e);
        if (info.status === 409 && info.code === 'RESOURCE_VERSION_CONFLICT') {
          setPublishOpen(false);
          setConflict(true);
        } else if (info.status === 422 && info.issues.length) {
          validationRequest.current?.abort();
          setValidation({ open: true, loading: false, error: null, issues: info.issues });
          show({ message: 'The draft was not saved: fix the issues listed.', tone: 'error' });
        } else if (dashboardWriteUnconfirmed(e)) {
          show({ message: 'Save unconfirmed. Keep your edits here and check the draft in another tab before retrying.', tone: 'error' });
        } else show({ message: errorLine(e, 'The draft could not be saved.'), tone: 'error' });
        return null;
      } finally {
        savingRef.current = false;
        setSaving(false);
      }
    },
    [history, dashboardId, meta.version, nameError, optionErrors, tooBig, byteLimit, show],
  );

  const runValidate = useCallback(async (): Promise<ValidationIssue[] | null> => {
    validationRequest.current?.abort();
    const request = new AbortController();
    validationRequest.current = request;
    setValidation((v) => ({ ...v, loading: true, error: null, issues: [] }));
    try {
      const res = await validateDashboard(dashboardId, history.present.document, request.signal);
      if (request.signal.aborted) return null;
      setValidation((v) => ({ ...v, loading: false, issues: res.issues || [] }));
      return res.issues || [];
    } catch (e) {
      if (request.signal.aborted) return null;
      const info = errorInfo(e);
      const issues = info.issues;
      setValidation((v) => ({ ...v, loading: false, error: issues.length ? null : errorLine(e, 'Validation failed.'), issues }));
      return issues.length ? issues : null;
    } finally {
      if (validationRequest.current === request) validationRequest.current = null;
    }
  }, [dashboardId, history.present.document]);

  const [publishOpen, setPublishOpen] = useState(false);
  const openPublish = () => {
    if (optionErrors.length > 0) {
      show({ message: optionErrors[0], tone: 'error' });
      return;
    }
    setPublishOpen(true);
    void runValidate();
  };

  const publish = async (note: string) => {
    let version = meta.version;
    if (history.dirty) {
      const saved = await saveNow({ quiet: true });
      if (!saved) throw new Error('Draft save was not confirmed. Publishing did not start.');
      version = saved.version;
    }
    try {
      const res = await publishDashboard(dashboardId, { version, note: note || undefined });
      setMeta(metaOf(res));
      setPublishOpen(false);
      show({ message: `Published revision ${res.published_revision ?? ''}.`, tone: 'success', action: { label: 'Open view', run: () => navigate(`/dashboards/${dashboardId}`) } });
    } catch (e) {
      const info = errorInfo(e);
      if (info.issues.length) setValidation((v) => ({ ...v, issues: info.issues }));
      if (info.status === 409 && info.code === 'RESOURCE_VERSION_CONFLICT') {
        setPublishOpen(false);
        setConflict(true);
      }
      if (dashboardWriteUnconfirmed(e)) {
        throw new Error('Publish unconfirmed. Check revision history in another tab before retrying.');
      }
      throw e;
    }
  };

  const inspectorRef = useRef<HTMLElement>(null);
  const [focusIssue, setFocusIssue] = useState<ValidationIssue | null>(null);
  useEffect(() => {
    if (!focusIssue?.binding_id) return;
    // After the dialog releases focus, reveal the exact source in the selected inspector.
    const frame = requestAnimationFrame(() => {
      const rows = inspectorRef.current?.querySelectorAll<HTMLElement>('[data-studio-binding]');
      const target = Array.from(rows || []).find((row) => row.dataset.studioBinding === focusIssue.binding_id);
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: 'nearest' });
      setFocusIssue(null);
    });
    return () => cancelAnimationFrame(frame);
  }, [focusIssue]);

  const pickIssue = (i: ValidationIssue) => {
    if (!i.widget_id) return;
    const widget = doc.widgets.find((w) => w.id === i.widget_id);
    const object = (doc.objects || []).find((o) => widget ? o.widget_id === widget.id : o.id === i.widget_id);
    if (!widget && !object) return;
    setSelectedId(widget?.id ?? null);
    setSelectedObjectId(object?.id ?? null);
    setFocusIssue(i.binding_id ? { ...i } : null);
    setInspectorTab(i.binding_id || /BIND|SOURCE|ROLE|RESOLVE|REF/i.test(i.code) ? 'data' : 'general');
    setPanels((p) => ({ ...p, right: true }));
    setPreview(false);
    setValidation((v) => ({ ...v, open: false }));
    setPublishOpen(false);
  };
  const widgetTitle = useCallback((id: string, bindingId?: string) => {
    const widget = doc.widgets.find((w) => w.id === id);
    const object = (doc.objects || []).find((o) => o.id === id);
    const owner = widget || object;
    if (!owner) return null;
    const title = widget ? widget.title || defs.get(widget.type)?.label || widget.type : object?.label || object?.kind || id;
    return { title, source: bindingId ? issueSourceLabel(owner.bindings, bindingId, catalog) : null };
  }, [doc.widgets, doc.objects, defs, catalog]);

  // ---------------------------------------------------------------- more actions

  const [revisionsOpen, setRevisionsOpen] = useState(false);
  const [templateOpen, setTemplateOpen] = useState(false);
  const [dupOpen, setDupOpen] = useState(false);
  const doExport = async () => {
    try {
      const data = await exportDashboard(dashboardId);
      downloadJson(data, `${safeFileName(present.name)}.dashboard.json`);
      show({ message: dirty ? 'Exported the last saved draft (unsaved changes are not included).' : 'Exported.', tone: 'success' });
    } catch (e) {
      show({ message: errorLine(e, 'Could not export the dashboard.'), tone: 'error' });
    }
  };

  // ---------------------------------------------------------------- leave guard + keyboard

  const guard = useLeaveGuard(dirty);
  const hasToastAction = !!toast?.action;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (document.querySelector('[aria-modal="true"]')) return;
      const mod = e.ctrlKey || e.metaKey;
      const key = e.key.toLowerCase();
      const typing = isTextField(document.activeElement);
      if (mod && key === 's') {
        e.preventDefault();
        void saveNow();
        return;
      }
      if (mod && (key === 'z' || key === 'y') && !typing) {
        // A visible "Undo" toast runs its own action on Ctrl+Z.
        if (key === 'z' && !e.shiftKey && hasToastAction) return;
        e.preventDefault();
        if (key === 'y' || e.shiftKey) history.redo();
        else history.undo();
        return;
      }
      if (typing || preview) return;
      if ((e.key === 'Delete' || e.key === 'Backspace') && selectedId) {
        e.preventDefault();
        deleteWidget(selectedId);
      } else if (e.key === 'Escape' && selectedId) {
        setSelectedId(null);
      }
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [saveNow, history, selectedId, deleteWidget, preview, hasToastAction]);

  // The Studio covers the main navigation; the top bar stays above it.
  useEffect(() => {
    document.documentElement.classList.add('fx-studio-open');
    return () => document.documentElement.classList.remove('fx-studio-open');
  }, []);

  const onNavigate = useCallback(
    (_t: NavTarget) => {
      if (!preview) show({ message: 'Links are not followed while editing. Use Preview, or open the published view.' });
      else show({ message: 'Links open in the published view; this is a preview.' });
    },
    [preview, show],
  );

  const editProps = useMemo<CanvasEditProps>(
    () => ({
      breakpoint: bp,
      zoom,
      selectedId,
      onSelect: setSelectedId,
      onLayoutCommit: (b, items) => updateDoc((d) => applyGridLayout(d, b, items, defs)),
      onDropType: (type, b, x, y) => {
        const def = defs.get(type);
        if (def) addWidget(def, { bp: b, x, y });
      },
      onDuplicate: duplicateWidget,
      onDelete: deleteWidget,
      onChooseData: chooseData,
      showGrid,
    }),
    [bp, zoom, selectedId, updateDoc, defs, addWidget, duplicateWidget, deleteWidget, chooseData, showGrid],
  );

  const [customDialogOpen, setCustomDialogOpen] = useState(false);

  const canHostData = useCallback(
    (o: CanvasObject | null) =>
      !!o && (o.kind === 'symbol' || o.kind === 'connector' || (o.kind === 'image' && !!o.custom_symbol_id)),
    [],
  );
  const dataHostObject = selectedObject && canHostData(selectedObject) ? selectedObject : null;

  const addCustomSymbolObject = useCallback(
    (def: CustomSymbolDef) => {
      if (customSymbolCap < 1) return;
      if ((doc.objects || []).length >= (limits.max_canvas_objects ?? 0)) return;
      const obj = createCanvasCustomSymbolObject(doc, def);
      updateDoc((d) => ({ ...d, objects: [...(d.objects || []), obj] }));
      setSelectedObjectId(obj.id);
      setSelectedId(null);
      setPanels((p) => ({ ...p, right: true }));
    },
    [doc, updateDoc, customSymbolCap, limits.max_canvas_objects],
  );

  const importCustomSymbolDef = useCallback(
    (def: CustomSymbolDef): string | null => {
      const existing = doc.custom_symbols || [];
      if (customSymbolCap < 1) return 'This server does not accept custom symbols.';
      if (existing.length >= customSymbolCap) {
        return 'This dashboard already holds the maximum number of custom symbols.';
      }
      if (documentBytes({ ...doc, custom_symbols: [...existing, def] }) > byteLimit) {
        return `Adding this symbol would exceed the ${(byteLimit / 1e6).toFixed(1)} MB dashboard limit.`;
      }
      updateDoc((d) => ({ ...d, custom_symbols: [...(d.custom_symbols || []), def] }));
      return null;
    },
    [doc, byteLimit, customSymbolCap, updateDoc],
  );

  const canvasEditProps = useMemo<CanvasModeEditProps>(
    () => ({
      selectedObjectId,
      onSelectObject: (oid) => {
        setSelectedObjectId(oid);
        if (oid) {
          const obj = (doc.objects || []).find((o) => o.id === oid);
          if (obj?.kind === 'widget' && obj.widget_id) setSelectedId(obj.widget_id);
          else setSelectedId(null);
        }
      },
      onChangeDocument: (next, coalesce) => updateDoc(() => next, coalesce),
      maxObjects: limits.max_canvas_objects,
      pidFeatures: customSymbolCap > 0,
      onDropSymbol: (id) => changeShelf(id, 'use'),
      onDropWidgetType: (type, x, y) => {
        const def = defs.get(type);
        if (def) addWidget(def, { bp: 'lg', x: 0, y: 0, canvasXY: { x, y } });
      },
    }),
    [selectedObjectId, doc.objects, updateDoc, defs, addWidget, limits.max_canvas_objects, customSymbolCap, changeShelf],
  );

  const hiddenHere = doc.widgets.filter((w) => w.hidden[bp]);
  const defList = useMemo(() => registry?.widget_types || [], [registry]);

  if (regError && !defs.size) return <ErrorBanner error={regError} subject="the widget library" onRetry={reloadRegistry} />;

  return (
    <DashboardRuntimeProvider
      document={runtimeDoc}
      timeRange={effectiveRange}
      variables={runVars}
      defs={defs}
      limits={limits}
      theme={theme}
      resources={catalog.resourcesById}
      mode={preview ? 'view' : 'edit'}
      onPopupTrend={openPopupTrend}
    >
      <div className="fixed left-0 right-0 bottom-0 z-[41] flex flex-col bg-[#EEF2F7]" style={{ top: 'calc(var(--fx-topbar-height) + var(--fx-banner-height, 0px))' }}>
        {/* ---------------------------------------------------------- toolbar */}
        <div className="h-12 shrink-0 bg-white border-b border-[#E3EAF3] flex items-center gap-2 px-2.5 min-w-0" role="toolbar" aria-label="Studio">
          <Button variant="ghost" size="sm" icon={<ArrowLeft className="w-4 h-4" />} onClick={() => navigate('/dashboards')} title="All dashboards" aria-label="All dashboards">
            <span className="hidden xl:inline">Dashboards</span>
          </Button>
          <div className="min-w-0 flex items-center gap-2">
            <label htmlFor="studio-name" className="sr-only">
              Dashboard name
            </label>
            <input
              id="studio-name"
              value={present.name}
              maxLength={160}
              onChange={(e) => {
                const name = e.target.value;
                history.apply(() => ({ name }), 'name');
              }}
              className={`h-8 min-w-[120px] w-[clamp(120px,14vw,300px)] px-2 rounded-md text-[14px] font-bold text-[#111B37] border hover:border-[#D4DFEC] focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100 ${nameError ? 'border-red-400' : 'border-transparent'}`}
              aria-invalid={!!nameError}
              title={nameError || 'Rename'}
            />
            <span className="hidden xl:inline-flex">
              <DashboardStatusChip nowrap published_revision={meta.published_revision} has_unpublished_changes={meta.has_unpublished_changes || dirty} />
            </span>
            <span className={`text-[11px] whitespace-nowrap ${dirty ? 'text-amber-700 font-semibold' : 'text-[#94A3B8]'}`} aria-live="polite">
              {saving ? 'Saving…' : dirty ? (
                <>
                  Unsaved<span className="hidden xl:inline"> changes</span>
                </>
              ) : (
                'Saved'
              )}
            </span>
          </div>
          <div className="mx-auto flex items-center gap-1 shrink-0">
            <ToolIcon label="Undo (Ctrl+Z)" onClick={history.undo} disabled={!history.canUndo || preview}>
              <Undo2 className="w-4 h-4" />
            </ToolIcon>
            <ToolIcon label="Redo (Ctrl+Shift+Z)" onClick={history.redo} disabled={!history.canRedo || preview}>
              <Redo2 className="w-4 h-4" />
            </ToolIcon>
            <span className="w-px h-6 bg-[#E3EAF3] mx-1" aria-hidden="true" />
            <span className="hidden lg:inline-flex items-center px-2 py-1 rounded-md text-[11px] font-semibold bg-slate-100 text-[#475569] border border-slate-200">
              {isCanvas ? `Process Canvas (${doc.settings.canvas?.width ?? 1920}×${doc.settings.canvas?.height ?? 1080})` : '12-column grid'}
            </span>
            <ToolIcon label={zoom === 'fit' ? 'Zoom: fit (click for 100%)' : 'Zoom: 100% (click to fit)'} onClick={() => setZoom(zoom === 'fit' ? '100' : 'fit')} pressed={zoom === '100'} disabled={preview}>
              <ZoomIn className="w-4 h-4" />
            </ToolIcon>
            <ToolIcon label={showGrid ? 'Hide grid' : 'Show grid'} onClick={() => setShowGrid(!showGrid)} pressed={showGrid} disabled={preview}>
              <Grid3x3 className="w-4 h-4" />
            </ToolIcon>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <Button size="sm" variant={preview ? 'secondary' : 'outline'} icon={preview ? <Pencil className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />} onClick={() => setPreview(!preview)} aria-pressed={preview}>
              <span className="hidden xl:inline">{preview ? 'Back to editing' : 'Preview'}</span>
            </Button>
            <Button
              size="sm"
              variant="outline"
              icon={<FileStack className="w-3.5 h-3.5" />}
              onClick={() => setTemplateOpen(true)}
              disabled={isEmpty}
              title={isEmpty ? 'Add a widget or a canvas object first' : 'Save this layout as a reusable template'}
            >
              <span className="hidden xl:inline">Save as template</span>
            </Button>
            <Button
              size="sm"
              variant="outline"
              icon={<ListChecks className="w-3.5 h-3.5" />}
              onClick={() => {
                setValidation((v) => ({ ...v, open: true }));
                void runValidate();
              }}
              title="Validate the draft"
            >
              <span className="hidden xl:inline">Validate</span>
            </Button>
            <Button
              size="sm"
              variant="outline"
              icon={<Save className="w-3.5 h-3.5" />}
              onClick={() => void saveNow()}
              loading={saving}
              disabled={!dirty || !!nameError || optionErrors.length > 0}
              title={optionErrors[0] || 'Save the draft (Ctrl+S)'}
            >
              Save
            </Button>
            <Button
              size="sm"
              variant="primary"
              icon={<Send className="w-3.5 h-3.5" />}
              onClick={openPublish}
              disabled={!!nameError || optionErrors.length > 0}
              title={optionErrors[0] || 'Publish a new revision'}
            >
              Publish
            </Button>
            <MenuButton
              label="More"
              size="sm"
              icon={<MoreHorizontal className="w-4 h-4" />}
              ariaLabel="More actions"
              items={[
                { key: 'rev', label: 'Revisions…', icon: <History className="w-3.5 h-3.5" />, onSelect: () => setRevisionsOpen(true) },
                { key: 'view', label: 'Open published view', icon: <Eye className="w-3.5 h-3.5" />, onSelect: () => navigate(`/dashboards/${dashboardId}`), disabled: !meta.published_revision },
                { key: 'export', label: 'Export JSON', icon: <Download className="w-3.5 h-3.5" />, onSelect: () => void doExport() },
                { key: 'dup', label: 'Duplicate…', icon: <Copy className="w-3.5 h-3.5" />, onSelect: () => setDupOpen(true) },
              ]}
            />
          </div>
        </div>

        {/* ---------------------------------------------------------- body */}
        <div className="flex-1 min-h-0 flex">
          {!preview && (
            <aside className={`shrink-0 bg-white border-r border-[#E3EAF3] flex ${panels.left ? 'w-[300px] xl:w-[320px]' : 'w-11'} transition-[width] duration-150`} aria-label="Studio tools">
              <div className="w-11 shrink-0 border-r border-[#F1F5F9] flex flex-col items-center gap-1 py-2" role="tablist" aria-orientation="vertical" aria-label="Panels">
                {(
                  [
                    ['widgets', 'Widgets', LayoutGrid],
                    ...(isCanvas
                      ? ([
                          ['symbols', 'Symbols', Sparkles],
                          ['shapes', 'Shapes', Shapes],
                          ['layers', 'Layers', Layers],
                        ] as const)
                      : []),
                    ['data', 'Data', Database],
                    ['variables', 'Variables', Variable],
                    ['settings', 'Settings', Settings2],
                  ] as const
                ).map(([id, label, Icon]) => {
                  const on = panels.left && leftTab === id;
                  return (
                    <button
                      key={id}
                      type="button"
                      role="tab"
                      aria-selected={on}
                      title={label}
                      aria-label={label}
                      onClick={() => {
                        if (on) setPanels((p) => ({ ...p, left: false }));
                        else {
                          setLeftTab(id);
                          setPanels((p) => ({ ...p, left: true }));
                        }
                      }}
                      className={`w-9 h-9 rounded-lg flex flex-col items-center justify-center text-[9px] font-semibold gap-0.5 ${on ? 'bg-[#FEF2F2] text-[#EF1B24]' : 'text-[#657794] hover:bg-[#F1F5FA] hover:text-[#111B37]'}`}
                    >
                      <Icon className="w-4 h-4" aria-hidden="true" />
                    </button>
                  );
                })}
                <div className="mt-auto">
                  <ToolIcon label={panels.left ? 'Collapse panel' : 'Expand panel'} onClick={() => setPanels((p) => ({ ...p, left: !p.left }))}>
                    {panels.left ? <PanelLeftClose className="w-4 h-4" /> : <PanelLeftOpen className="w-4 h-4" />}
                  </ToolIcon>
                </div>
              </div>
              {panels.left && (
                <div className="flex-1 min-w-0 flex flex-col min-h-0">
                  <div className="h-9 shrink-0 px-3 flex items-center border-b border-[#E3EAF3] text-[12px] font-bold text-[#111B37] capitalize">
                    {leftTab === 'settings' ? 'Dashboard settings' : leftTab}
                  </div>
                  <div className="flex-1 min-h-0 flex flex-col">
                    {leftTab === 'widgets' && <WidgetsPanel defs={defList} disabled={atCap} limit={maxWidgets} onAdd={(d) => addWidget(d)} />}
                    {leftTab === 'symbols' && (
                      <SymbolsPanel
                        shelf={shelf.key === shelfKey ? shelf.items : readShelf(shelfKey)}
                        onFavorite={(id) => changeShelf(id, 'toggle')}
                        customSymbols={doc.custom_symbols || []}
                        customLimitReached={customSymbolCap > 0 && (doc.custom_symbols || []).length >= customSymbolCap}
                        onImportClick={customSymbolCap > 0 ? () => setCustomDialogOpen(true) : undefined}
                        onAddCustomSymbol={addCustomSymbolObject}
                        onAddSymbol={(sym) => {
                          changeShelf(sym.id, 'use');
                          const obj = createCanvasSymbolObject(doc, sym, undefined, customSymbolCap > 0);
                          updateDoc((d) => ({ ...d, objects: [...(d.objects || []), obj] }));
                          setSelectedObjectId(obj.id);
                          setSelectedId(null);
                          setPanels((p) => ({ ...p, right: true }));
                        }}
                      />
                    )}
                    {leftTab === 'shapes' && (
                      <ShapesPanel
                        onAddShape={(kind) => {
                          const obj = createCanvasShapeObject(doc, kind);
                          updateDoc((d) => ({ ...d, objects: [...(d.objects || []), obj] }));
                          setSelectedObjectId(obj.id);
                          setSelectedId(null);
                          setPanels((p) => ({ ...p, right: true }));
                        }}
                      />
                    )}
                    {leftTab === 'layers' && (
                      <LayersPanel
                        objects={doc.objects || []}
                        selectedId={selectedObjectId}
                        onSelect={(oid) => {
                          setSelectedObjectId(oid);
                          const obj = (doc.objects || []).find((o) => o.id === oid);
                          setSelectedId(obj?.kind === 'widget' ? obj.widget_id ?? null : null);
                        }}
                        onToggleHidden={(oid) =>
                          updateDoc((d) => ({ ...d, objects: (d.objects || []).map((o) => (o.id === oid ? { ...o, hidden: !o.hidden } : o)) }))
                        }
                        onToggleLock={(oid) =>
                          updateDoc((d) => ({ ...d, objects: (d.objects || []).map((o) => (o.id === oid ? { ...o, locked: !o.locked } : o)) }))
                        }
                      />
                    )}
                    {leftTab === 'data' && (
                      <DataPanel
                        navigation={sourceNavigation}
                        batch={batch}
                        document={doc}
                        selected={
                          selected ||
                          (dataHostObject
                            ? ({
                                id: dataHostObject.id,
                                type: 'symbol',
                                version: 1,
                                title: dataHostObject.label,
                                layout: { lg: { x: 0, y: 0, w: 3, h: 3 }, md: null, sm: null },
                                hidden: { lg: false, md: false, sm: false },
                                time: { mode: 'dashboard' },
                                bindings: dataHostObject.bindings,
                                options: {},
                              } as DashboardWidget)
                            : null)
                        }
                        selectedDef={
                          selectedDef ||
                          (dataHostObject
                            ? ({
                                type: 'symbol',
                                version: 1,
                                label: dataHostObject.label,
                                category: 'industrial',
                                description: 'Canvas symbol',
                                icon: 'factory',
                                default_size: { w: 2, h: 2 },
                                min_size: { w: 1, h: 1 },
                                data: { min_bindings: 0, max_bindings: 20, value_kinds: ['any'], history: 'none', roles: null },
                                options: [],
                              } as WidgetTypeDef)
                            : undefined)
                        }
                        onAdd={addBinding}
                      />
                    )}
                    {leftTab === 'variables' && (
                      <VariablesPanel doc={doc} catalog={catalog} max={limits.max_variables ?? 10} onChange={(variables) => updateDoc((d) => ({ ...d, variables }))} />
                    )}
                    {leftTab === 'settings' && (
                      <SettingsPanel
                        settings={doc.settings}
                        presets={presets}
                        description={present.description}
                        onDescription={(description) => history.apply(() => ({ description }), 'description')}
                        onChange={(settings, coalesce) => updateDoc((d) => ({ ...d, settings }), coalesce)}
                        onConvertToCanvas={() => {
                          updateDoc((d) => gridToCanvasDocument(d, defs));
                          show({ message: 'Upgraded draft to Process Canvas (Schema v2).', tone: 'success' });
                        }}
                      />
                    )}
                  </div>
                </div>
              )}
            </aside>
          )}

          <main className="flex-1 min-w-0 flex flex-col min-h-0" aria-label={preview ? 'Preview' : 'Canvas'}>
            <CanvasHeader
              preview={preview}
              doc={doc}
              hidden={hiddenHere}
              defs={defs}
              onShow={(id) => updateWidget(id, (w) => ({ ...w, hidden: { lg: false, md: false, sm: false } }))}
              runVars={runVars}
              setRunVar={(id, value) => setRunVars((p) => ({ ...p, [id]: value }))}
              range={effectiveRange}
              setRange={setRunRange}
              refresh={runRefresh || doc.settings.refresh}
              setRefresh={setRunRefresh}
              resources={catalog.catalog?.resources || []}
              catalogItems={catalog.catalog?.items || []}
              onApproveSelected={approveBindingCandidate}
              atCap={atCap}
              maxWidgets={maxWidgets}
              tooBig={tooBig}
            />
            {upgradeNotes.length > 0 && (
              <div className="mx-3 mt-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[12px] text-amber-900 flex items-start gap-2" role="status">
                <span className="flex-1">
                  <strong>This draft was upgraded from an older dashboard format.</strong> Check the widgets below, then save.
                  <ul className="list-disc pl-4 mt-0.5">
                    {upgradeNotes.slice(0, 5).map((n, i) => (
                      <li key={i}>{n}</li>
                    ))}
                    {upgradeNotes.length > 5 && <li>+{upgradeNotes.length - 5} more</li>}
                  </ul>
                </span>
                <button type="button" className="text-[11px] font-semibold underline" onClick={() => setUpgradeNotes([])}>
                  Dismiss
                </button>
              </div>
            )}
            <div className="flex-1 min-h-0 overflow-auto p-3">
              {preview ? (
                <PreviewCanvas doc={runtimeDoc} onNavigate={onNavigate} />
              ) : (
                <DashboardCanvas
                  document={doc}
                  mode="edit"
                  edit={editProps}
                  canvasEdit={canvasEditProps}
                  onNavigate={onNavigate}
                  empty={!doc.widgets.length && !atCap ? <FirstWidget defs={defs} add={addWidget} /> :
                    <div className="text-center max-w-sm rounded-xl border-2 border-dashed px-6 py-8" style={{ borderColor: 'var(--dash-border)', color: 'var(--dash-text-muted)' }}>
                      <LayoutGrid className="w-7 h-7 mx-auto mb-2" aria-hidden="true" />
                      <p className="text-[14px] font-semibold" style={{ color: 'var(--dash-text)' }}>
                        Every widget is hidden
                      </p>
                      <p className="text-[12px] mt-1">
                        Show one from the toolbar above or in the Inspector.
                      </p>
                    </div>
                  }
                />
              )}
            </div>
          </main>

          {!preview && (
            <aside ref={inspectorRef} className={`shrink-0 bg-white border-l border-[#E3EAF3] flex flex-col min-h-0 ${panels.right ? 'w-[320px] xl:w-[340px]' : 'w-11'}`} aria-label="Inspector">
              <div className={`h-9 shrink-0 flex items-center border-b border-[#E3EAF3] ${panels.right ? 'px-2 justify-between' : 'justify-center'}`}>
                {panels.right && <span className="text-[12px] font-bold text-[#111B37] px-1">Inspector</span>}
                <ToolIcon label={panels.right ? 'Collapse inspector' : 'Expand inspector'} onClick={() => setPanels((p) => ({ ...p, right: !p.right }))}>
                  {panels.right ? <PanelRightClose className="w-4 h-4" /> : <PanelRightOpen className="w-4 h-4" />}
                </ToolIcon>
              </div>
              {panels.right && (
                <div className="flex-1 min-h-0">
                  {selected ? (
                    <Inspector
                      key={selected.id}
                      widget={selected}
                      def={selectedDef}
                      doc={doc}
                      defs={defs}
                      bp={bp}
                      tab={inspectorTab}
                      focusBindingId={focusIssue?.binding_id}
                      setTab={setInspectorTab}
                      update={(fn, coalesce) => updateWidget(selected.id, fn, coalesce)}
                      catalog={catalog}
                      theme={theme}
                      dashboardId={dashboardId}
                      onAddSource={() => {
                        setLeftTab('data');
                        setPanels((p) => ({ ...p, left: true }));
                      }}
                      onDuplicate={() => duplicateWidget(selected.id)}
                      onDelete={() => deleteWidget(selected.id)}
                    />
                  ) : selectedObject && selectedObject.kind !== 'widget' ? (
                    <CanvasObjectInspector
                      key={selectedObject.id}
                      object={selectedObject}
                      doc={doc}
                      symbolManifest={
                        selectedObject.symbol_ref
                          ? symbolCatalog?.symbol_types.find((s) => s.id === selectedObject.symbol_ref?.id)
                          : undefined
                      }
                      propertySpecs={registry?.property_specs}
                      pidFeatures={customSymbolCap > 0}
                      catalogItems={catalog.catalog?.items || []}
                      onChangeSource={(bindingId, source) => {
                        updateDoc(
                          (d) => ({
                            ...d,
                            objects: (d.objects || []).map((o) =>
                              o.id === selectedObject.id
                                ? { ...o, bindings: (o.bindings || []).map((b) => (b.id === bindingId ? { ...b, source } : b)) }
                                : o,
                            ),
                          }),
                          `obj-src:${bindingId}`,
                        );
                        show({ message: 'Replaced the object source in the draft. The published revision is unchanged until you Publish.', tone: 'success' });
                      }}
                      onChangeObject={(patch, coalesce) =>
                        updateDoc(
                          (d) => ({ ...d, objects: (d.objects || []).map((o) => (o.id === selectedObject.id ? patch(o) : o)) }),
                          coalesce,
                        )
                      }
                      onAddSource={() => {
                        setLeftTab('data');
                        setPanels((p) => ({ ...p, left: true }));
                      }}
                      onDuplicate={() => {
                        const copy = structuredCloneSafe(selectedObject);
                        copy.id = newCanvasObjectId(doc, copy.kind === 'symbol' ? 'sym' : 'obj');
                        copy.geometry = { ...copy.geometry, x: copy.geometry.x + 24, y: copy.geometry.y + 24 };
                        updateDoc((d) => ({ ...d, objects: [...(d.objects || []), copy] }));
                        setSelectedObjectId(copy.id);
                      }}
                      onDelete={() => {
                        updateDoc((d) => removeCanvasObjects(d, [selectedObject.id]));
                        setSelectedObjectId(null);
                      }}
                    />
                  ) : (
                    <EmptyInspector doc={doc} limit={maxWidgets} />
                  )}
                </div>
              )}
            </aside>
          )}
        </div>
      </div>

      {/* ------------------------------------------------------------ dialogs */}
      <ValidateDialog
        doc={doc}
        open={validation.open}
        loading={validation.loading}
        error={validation.error}
        issues={validation.issues}
        widgetTitle={widgetTitle}
        onPick={pickIssue}
        onClose={() => setValidation((v) => ({ ...v, open: false }))}
        onRerun={() => void runValidate()}
      />
      <PublishDialog
        doc={doc}
        open={publishOpen}
        dirty={dirty}
        checking={validation.loading}
        checkError={validation.error}
        issues={validation.issues}
        isEmpty={isEmpty}
        nextRevision={(meta.published_revision || 0) + 1}
        widgetTitle={widgetTitle}
        onPick={pickIssue}
        onClose={() => setPublishOpen(false)}
        onPublish={publish}
      />
      <ConflictDialog
        open={conflict}
        onClose={() => setConflict(false)}
        onReload={async () => {
          guard.allowNext();
          setConflict(false);
          reloadPage();
        }}
        onOverwrite={async () => {
          try {
            const latest = await getDashboard(dashboardId);
            const res = await saveNow({ versionOverride: latest.version });
            if (res) setConflict(false);
          } catch (e) {
            show({ message: errorLine(e, 'Could not read the latest version.'), tone: 'error' });
          }
        }}
      />
      <RevisionsDialog
        open={revisionsOpen}
        dashboardId={dashboardId}
        publishedRevision={meta.published_revision}
        defs={defs}
        limits={limits}
        presets={presets}
        resources={catalog.resourcesById}
        onClose={() => setRevisionsOpen(false)}
        onRestore={async (revision) => {
          const res = await restoreRevision(dashboardId, { revision, version: meta.version });
          setMeta(metaOf(res));
          history.reset({ name: res.name, description: res.description || '', document: normalizeDocument(res.document) });
          setSelectedId(null);
          show({ message: `Revision ${revision} restored to the draft.`, tone: 'success' });
        }}
      />
      <SaveTemplateDialog
        open={templateOpen}
        defaultName={present.name}
        dirty={dirty}
        onClose={() => setTemplateOpen(false)}
        onSave={async (name, description, category) => {
          if (history.dirty) {
            const saved = await saveNow({ quiet: true });
            if (!saved) throw new Error('Save the draft first.');
          }
          await createTemplate({ dashboard_id: dashboardId, name, description: description || undefined, category: category || undefined });
          setTemplateOpen(false);
          show({ message: `Template “${name}” saved. It appears under “Your templates” in New dashboard.`, tone: 'success' });
        }}
      />
      <CustomSymbolDialog open={customDialogOpen} onClose={() => setCustomDialogOpen(false)} onImport={importCustomSymbolDef} />
      <DuplicateDialog
        source={dupOpen ? { id: dashboardId, name: present.name } : null}
        onClose={() => setDupOpen(false)}
        onDone={(id, name) => {
          setDupOpen(false);
          show({
            message: dirty ? `Created “${name}” from the last saved draft.` : `Created “${name}”.`,
            tone: 'success',
            action: { label: 'Edit copy', run: () => navigate(`/dashboards/${id}/edit`) },
          });
        }}
      />
      <ConfirmDialog
        isOpen={!!guard.pending}
        title="Leave without saving?"
        message="Your changes to this dashboard are not saved. Leave anyway and lose them, or stay and save."
        confirmLabel="Leave without saving"
        cancelLabel="Stay"
        variant="danger"
        onCancel={guard.cancel}
        onConfirm={guard.proceed}
      />
      <LazyTrendDialog open={!!popupTrend} series={popupTrend?.series || []} title={popupTrend?.title} onClose={() => setPopupTrend(null)} />
      <ActionToast toast={toast} onDismiss={dismiss} />
    </DashboardRuntimeProvider>
  );
};

// ------------------------------------------------------------------ pieces

const ToolIcon: React.FC<{ label: string; onClick: () => void; disabled?: boolean; pressed?: boolean; children: React.ReactNode }> = ({ label, onClick, disabled, pressed, children }) => (
  <button
    type="button"
    onClick={onClick}
    disabled={disabled}
    aria-label={label}
    title={label}
    aria-pressed={pressed}
    className={`inline-flex items-center justify-center w-8 h-8 rounded-lg text-[#334568] hover:bg-[#F1F5FA] hover:text-[#111B37] disabled:opacity-35 disabled:hover:bg-transparent focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-300 ${pressed ? 'bg-[#EEF5FF] text-[#0B2545]' : ''}`}
  >
    {children}
  </button>
);

const CanvasHeader: React.FC<{
  preview: boolean;
  doc: DashboardDocument;
  hidden: DashboardWidget[];
  defs: Map<string, WidgetTypeDef>;
  onShow: (id: string) => void;
  runVars: Record<string, string | null>;
  setRunVar: (id: string, v: string | null) => void;
  range: TimeRange;
  setRange: (r: TimeRange) => void;
  refresh: RefreshPolicy;
  setRefresh: (r: RefreshPolicy) => void;
  resources: import('../../../features/dashboard/types').SourceResource[];
  catalogItems?: import('../../../features/dashboard/types').SourceItem[];
  onApproveSelected?: (oldSource: import('../../../features/dashboard/types').SourceRef, newSource: import('../../../features/dashboard/types').SourceRef) => void;
  atCap: boolean;
  maxWidgets: number;
  tooBig: boolean;
}> = ({ preview, doc, hidden, defs, onShow, runVars, setRunVar, range, setRange, refresh, setRefresh, resources, catalogItems, onApproveSelected, atCap, maxWidgets, tooBig }) => {
  const status = useRuntimeStatus();
  const freshness = useRuntimeFreshness();
  const now = useNow(5000);
  const hasDataBindings = doc.widgets.some((w) => w.bindings.length > 0) || (doc.objects || []).some((o) => (o.bindings || []).length > 0);
  const denseTimeseries = doc.widgets.filter((w) => w.type === 'timeseries').length > 12;
  return (
    <div className="shrink-0 px-3 pt-2.5 space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        {doc.variables.length > 0 && <VariableBar variables={doc.variables} values={runVars} onChange={setRunVar} resources={resources} />}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {hasDataBindings ? (
            <>
              <TimeRangePicker value={range} onChange={setRange} ariaLabel="Preview time range" />
              <RefreshSelect value={refresh} onChange={setRefresh} onRefreshNow={status.refresh} busy={status.pending > 0} />
              <LiveIndicator stream={status.stream} lastUpdateAt={status.lastUpdateAt} now={now} />
              <DataFreshnessIndicator freshness={freshness} />
            </>
          ) : (
            <span className="inline-flex items-center px-2.5 py-1 rounded-full text-[11px] font-semibold bg-slate-100 text-[#475569] border border-[#D4DFEC]">
              Static content
            </span>
          )}
        </div>
      </div>
      {!preview && (
        <div className="flex flex-wrap items-center gap-2 text-[11px] text-[#657794]">
          <span className="font-semibold text-[#334568]">
            {doc.settings.layout_mode === 'canvas'
              ? `Process Canvas · ${doc.objects?.length ?? 0} objects` : 'Desktop grid · 12 columns'}
          </span>
          {doc.widgets.length > 20 && (
            <span className="text-[#475569]">Chart animations paused (&gt;20 widgets)</span>
          )}
          {denseTimeseries && (
            <span className="text-amber-700 font-medium">&gt;12 Time Series charts may increase browser load</span>
          )}
          {hidden.length > 0 && (
            <span className="inline-flex flex-wrap items-center gap-1">
              <EyeOff className="w-3 h-3" aria-hidden="true" /> Hidden:
              {hidden.map((w) => (
                <button key={w.id} type="button" onClick={() => onShow(w.id)} className="px-1.5 py-0.5 rounded border border-[#D4DFEC] bg-white font-semibold text-[#334568] hover:bg-[#F1F5FA]" title="Show widget on dashboard">
                  {w.title || defs.get(w.type)?.label || w.type}
                </button>
              ))}
            </span>
          )}
          <span className="ml-auto">
            {doc.widgets.length}/{maxWidgets} widgets{atCap ? ' — limit reached' : ''}
          </span>
          {tooBig && <span className="text-red-700 font-semibold">The dashboard is over the size limit (images count).</span>}
        </div>
      )}
      {preview && <p className="text-[11px] text-[#657794]">Preview: as viewers see it (with your unsaved changes). Variable and time choices here are not saved.</p>}
      {status.resolveError && <p className="text-[11px] text-red-700">Data sources could not be resolved: {status.resolveError}</p>}
      <MissingBindingsBanner
        catalogItems={catalogItems || []}
        readOnly={preview}
        onApprove={preview ? undefined : (d, c) => onApproveSelected?.(d.source, c.source)}
        className="mb-1"
      />
    </div>
  );
};

const PreviewCanvas: React.FC<{ doc: DashboardDocument; onNavigate: (t: NavTarget) => void }> = ({ doc, onNavigate }) => {
  const [dataWidget, setDataWidget] = useState<DashboardWidget | null>(null);
  const [fullWidget, setFullWidget] = useState<DashboardWidget | null>(null);
  const viewActions = useMemo(() => ({ onViewData: setDataWidget, onFullscreen: setFullWidget }), []);
  return (
    <div className="rounded-xl overflow-hidden border border-[#E3EAF3]">
      <DashboardCanvas document={doc} mode="view" view={viewActions} onNavigate={onNavigate} empty={<span className="text-[13px]">No widget yet.</span>} />
      <WidgetDataDialog widget={dataWidget} onClose={() => setDataWidget(null)} />
      <WidgetFullscreenDialog widget={fullWidget} onClose={() => setFullWidget(null)} onNavigate={onNavigate} />
    </div>
  );
};
