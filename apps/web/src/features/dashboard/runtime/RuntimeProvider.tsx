/**
 * React side of the dashboard runtime: one `DashboardRuntimeStore` per provider (= per rendered
 * dashboard), and `useWidgetData(widget)` which turns the store's raw state into the `WidgetData` handed
 * to renderers (scale/offset applied, data states from server verdicts only, history only when needed).
 */
import React, { createContext, useCallback, useContext, useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { useStreamStatus } from '../../../lib/liveStream';
import { useCatalogSync } from '../../../lib/catalogSync';
import { applyTransform, dataState, scaleHistoryPoint } from '../format';
import { operatorNote } from '../widgets/data';
import { mergeOptions, widgetLiveAppend, widgetNeedsHistory } from '../registry';
import { resourcePath, valueKindOf } from '../sources';
import { paletteColor } from '../theme';
import { sourceKey } from '../document';
import type {
  Binding,
  CanvasObject,
  DashboardDocument,
  DashboardWidget,
  HistoryData,
  LatestValue,
  RegistryLimits,
  ResolvedSource,
  SeriesData,
  SourceResource,
  ThemeTokens,
  TimeRange,
  WidgetData,
  WidgetTypeDef,
} from '../types';
import { DashboardRuntimeStore, entryKeyOf, previousHistoryParams, type FreshnessSummary, type HistoryParams, type RawHistory, type RawLatest } from './store';
import { TimeSyncStore } from './timeSync';
import { parseModelToken } from './modelPath';

export interface PopupTrendPayload {
  series: SeriesData[];
  title?: string;
}

export interface RuntimeContextValue {
  store: DashboardRuntimeStore;
  timeSync: TimeSyncStore;
  defs: Map<string, WidgetTypeDef>;
  limits: RegistryLimits;
  theme: ThemeTokens;
  timeRange: TimeRange;
  variables: Record<string, string | null>;
  resources: Map<string, SourceResource>;
  mode: 'view' | 'edit';
  widgetCount: number;
  onPopupTrend?: (series: SeriesData[], title?: string) => void;
}

const RuntimeContext = createContext<RuntimeContextValue | null>(null);

export function useRuntime(): RuntimeContextValue {
  const ctx = useContext(RuntimeContext);
  if (!ctx) throw new Error('useRuntime must be used inside <DashboardRuntimeProvider>');
  return ctx;
}

export function useOptionalRuntime(): RuntimeContextValue | null {
  return useContext(RuntimeContext);
}

export const DashboardRuntimeProvider: React.FC<{
  document: DashboardDocument;
  /** Effective global range (view: URL override or document default). */
  timeRange: TimeRange;
  variables: Record<string, string | null>;
  defs: Map<string, WidgetTypeDef>;
  limits: RegistryLimits;
  theme: ThemeTokens;
  resources: Map<string, SourceResource>;
  mode: 'view' | 'edit';
  onPopupTrend?: (series: SeriesData[], title?: string) => void;
  children: React.ReactNode;
}> = ({ document: doc, timeRange, variables, defs, limits, theme, resources, mode, onPopupTrend, children }) => {
  const [store, setStore] = useState(() => new DashboardRuntimeStore());
  // Treat each catalog grant as a cache boundary. Old requests may still finish,
  // but cannot repopulate the current store after an Edge revokes a binding.
  const resetSources = useCallback(() => setStore(new DashboardRuntimeStore()), []);
  useCatalogSync(['resources', 'signals', 'data_models', 'storage'], resetSources);
  const status = useStreamStatus();
  const previousStatus = React.useRef(status);
  useEffect(() => {
    if (status === 'open' && previousStatus.current !== 'open') resetSources();
    previousStatus.current = status;
  }, [status, resetSources]);
  const [timeSync] = useState(() => new TimeSyncStore());
  useEffect(() => {
    store.start();
    return () => store.stop();
  }, [store]);
  useEffect(() => {
    store.setInputs({ document: doc, variables, refresh: doc.settings.refresh, limits });
  }, [store, doc, variables, limits]);
  const widgetCount = doc.widgets.length;
  const value = useMemo<RuntimeContextValue>(
    () => ({ store, timeSync, defs, limits, theme, timeRange, variables, resources, mode, widgetCount, onPopupTrend }),
    [store, timeSync, defs, limits, theme, timeRange, variables, resources, mode, widgetCount, onPopupTrend],
  );
  return <RuntimeContext.Provider value={value}>{children}</RuntimeContext.Provider>;
};

/** Re-render on every runtime change (inspector panels that read resolution results). */
export function useRuntimeVersion(): number {
  const { store } = useRuntime();
  return useSyncExternalStore(store.subscribe, store.getVersion);
}

/** Header status of the runtime (live connection, last update, pending work). */
export function useRuntimeStatus(): { stream: ReturnType<typeof useStreamStatus>; lastUpdateAt: number | null; pending: number; resolveError: string | null; refresh: () => void } {
  const { store } = useRuntime();
  const stream = useStreamStatus();
  // Snapshot of exactly what the header shows (last update to the second): the page that renders the
  // header (and the whole canvas below it) must not re-render on every pushed value.
  useSyncExternalStore(store.subscribe, () => `${Math.floor((store.lastUpdateAt ?? 0) / 1000)}|${store.pendingRequests()}|${store.resolveError ?? ''}`);
  const refresh = useCallback(() => store.refreshNow(), [store]);
  return { stream, lastUpdateAt: store.lastUpdateAt, pending: store.pendingRequests(), resolveError: store.resolveError, refresh };
}

/** The cached string changes only when a limitation count changes. */
export function useRuntimeHistoryNotice(): string {
  const { store } = useRuntime();
  return useSyncExternalStore(store.subscribe, store.historyNotice);
}

/** Distinct from live stream mode: what data freshness the retained values have right now. */
export function useRuntimeFreshness(): FreshnessSummary {
  const { store } = useRuntime();
  useSyncExternalStore(store.subscribe, () => store.freshnessSignature());
  return store.freshnessSummary();
}

// ------------------------------------------------------------------ widget data

function clampInt(v: unknown, lo: number, hi: number, dflt: number): number {
  const n = typeof v === 'number' && Number.isFinite(v) ? Math.round(v) : dflt;
  return Math.min(hi, Math.max(lo, n));
}

export function historyParamsOf(widget: DashboardWidget, merged: Record<string, unknown>, globalRange: TimeRange, limits: RegistryLimits, liveAppend: boolean): HistoryParams {
  return {
    range: widget.time.mode === 'custom' ? widget.time.range : globalRange,
    mode: merged.history_mode === 'recorded' ? 'recorded' : 'operational',
    // Distribution and process-limit checks need original samples. A bucket
    // average can hide an excursion or create an XY pair that never existed.
    resolution: merged.resolution === 'raw' || ['operating_envelope', 'spc', 'frequency_spectrum', 'capability_distribution', 'wind_rose', 'gantt', 'state_timeline', 'deviation_chart'].includes(widget.type)
      ? 'raw' : 'auto',
    maxPoints: clampInt(merged.max_points, 1, limits.max_points || 5000, limits.default_points || 1500),
    liveAppend,
  };
}

function toLatestValue(raw: RawLatest | null, b: Binding, contactLost = false): LatestValue | null {
  if (!raw) return null;
  const meta = { unit: raw.unit ?? null, provenance: raw.provenance ?? null, readOnly: Boolean(raw.read_only || raw.provenance) };
  if (contactLost && raw.found) {
    // The appliance has not answered for a while: the value is the last known one, never "Good/Fresh".
    return {
      value: applyTransform(raw.value, b.scale, b.offset),
      raw: raw.value,
      ts: raw.ts,
      quality: raw.quality,
      freshness: 'STALE',
      effective_status: 'STALE',
      reason_code: 'NO_CONNECTION',
      state: 'stale',
      ...meta,
    };
  }
  return {
    value: raw.found ? applyTransform(raw.value, b.scale, b.offset) : null,
    raw: raw.found ? raw.value : null,
    ts: raw.ts,
    quality: raw.quality,
    freshness: raw.freshness,
    effective_status: raw.effective_status,
    reason_code: raw.reason_code,
    state: dataState({ quality: raw.quality, freshness: raw.freshness, effective_status: raw.effective_status, hasValue: raw.found }),
    ...meta,
  };
}

function toHistory(raw: RawHistory | null, error: string | null, b: Binding): HistoryData | null {
  if (!raw) {
    if (!error) return null;
    return { status: 'ERROR', points: [], downsampled: false, truncated: false, fidelity: '', notes: [error], bucket_ms: null, next_cursor: null, provenance: null, readOnly: false, coverage: null };
  }
  const transform = b.scale !== 1 || b.offset !== 0;
  return {
    status: raw.status,
    endpointPolicy: raw.endpointPolicy,
    qualitySegments: raw.qualitySegments,
    points: raw.points.map((p) => transform ? scaleHistoryPoint(p, b.scale, b.offset)
      : { t: p.t, v: p.v, q: p.q, bucket: p.bucket, endpointPolicy: p.endpointPolicy }),
    downsampled: raw.downsampled,
    truncated: raw.truncated,
    fidelity: raw.fidelity,
    notes: error ? [...raw.notes, `Last refresh failed: ${error}`] : raw.notes,
    bucket_ms: raw.bucket_ms,
    next_cursor: raw.next_cursor,
    provenance: raw.provenance ?? null,
    readOnly: Boolean(raw.read_only || raw.provenance),
    coverage: raw.coverage ?? null,
  };
}

/** Model field paths may contain commas. Keep the token and its position intact across renders. */
function retainSources(store: DashboardRuntimeStore, key: string): () => void {
  const tokens = new Set((JSON.parse(key) as string[]).filter(Boolean));
  for (const token of tokens) {
    if (parseModelToken(token)) store.retainModel(token);
    else store.retainSignal(token);
  }
  return () => {
    for (const token of tokens) {
      if (parseModelToken(token)) store.releaseModel(token);
      else store.releaseSignal(token);
    }
  };
}

function tokenOf(r: ResolvedSource | null): string | null {
  return r && r.ok && r.token ? r.token : null;
}

/**
 * Data of one widget. History is requested only when the widget needs it (registry `history: required`,
 * a reduction `value_mode`, or a sparkline) and the source can provide it.
 */
/** Visibility gate of a rendered widget: off-screen widgets defer their re-renders until they scroll in. */
export interface VisibilityGate {
  visible: React.MutableRefObject<boolean>;
  onVisible: Set<() => void>;
}

export function useWidgetData(widget: DashboardWidget, gate?: VisibilityGate): WidgetData {
  const { store, defs, limits, theme, timeRange, variables, resources } = useRuntime();
  const def = defs.get(widget.type);
  const merged = useMemo(() => mergeOptions(def, widget.options), [def, widget.options]);
  const needsHistory = widgetNeedsHistory(def, merged);
  const liveAppend = needsHistory && widgetLiveAppend(def, merged);
  const params = useMemo(
    () => historyParamsOf(widget, merged, timeRange, limits, liveAppend),
    [widget, merged, timeRange, limits, liveAppend],
  );

  const previous = useMemo(() => needsHistory ? previousHistoryParams(widget.type, merged, params) : null,
    [needsHistory, widget.type, merged, params]);

  // Subscribe to the store; the snapshot is a version string of exactly the parts this widget reads,
  // so React re-renders the widget only when one of them changed.
  const resolveKeys = useMemo(() => widget.bindings.map((b) => sourceKey(b.source)), [widget.bindings]);
  const keysOf = useCallback(() => {
    const resolvedList = widget.bindings.map((b) => store.getResolved(b.source));
    const tokens = resolvedList.map(tokenOf);
    const historyCapable = resolvedList.map((r) => !!(r?.ok && r.token && r.capabilities?.historical !== false));
    // The first block remains aligned with the bindings. Include the optional
    // second block so a late comparison response wakes only opted-in widgets.
    const block = (p: HistoryParams) => tokens.map((t, i) => (t && historyCapable[i] ? entryKeyOf(t, p) : ''));
    const historyKey = needsHistory ? block(params).concat(previous ? block(previous) : []).join('\u0002') : '';
    return { resolvedList, tokens, tokenKey: JSON.stringify(tokens.map((t) => t ?? '')), historyKey };
  }, [store, widget.bindings, needsHistory, params, previous]);
  const getSignature = useCallback(() => {
    const k = keysOf();
    return store.signature(resolveKeys, k.tokens.filter(Boolean) as string[], k.historyKey ? k.historyKey.split('\u0002').filter(Boolean) : []);
  }, [store, keysOf, resolveKeys]);
  // History widgets (charts, tables over up to 20 × 5000 points) re-render at most once a second, and
  // charts with many series less often (1 s per 5 series, ≤ 4 s): every push (≈20/s for a 20-series chart)
  // used to re-render the chart, and a 40-widget dashboard pinned the main thread at 100 %. Widgets
  // outside the viewport do not re-render until they scroll in. Latest-only widgets follow every frame.
  const minIntervalMs = needsHistory ? 1000 * Math.min(4, Math.max(1, Math.ceil(widget.bindings.length / 5))) : 0;
  const subscribe = useCallback(
    (onChange: () => void) => {
      let timer: number | null = null;
      let last = 0;
      let deferred = false;
      const fire = () => {
        if (gate && !gate.visible.current) {
          deferred = true;
          return;
        }
        last = performance.now();
        onChange();
      };
      const wake = () => {
        if (!deferred) return;
        deferred = false;
        fire();
      };
      gate?.onVisible.add(wake);
      const throttled = () => {
        if (!minIntervalMs) {
          fire();
          return;
        }
        const wait = minIntervalMs - (performance.now() - last);
        if (wait <= 0) fire();
        else if (timer === null) {
          timer = window.setTimeout(() => {
            timer = null;
            fire();
          }, wait);
        }
      };
      const off = store.subscribe(throttled);
      return () => {
        off();
        gate?.onVisible.delete(wake);
        if (timer !== null) window.clearTimeout(timer);
      };
    },
    [store, minIntervalMs, gate],
  );
  const signature = useSyncExternalStore(subscribe, getSignature);
  const { resolvedList, tokens, tokenKey, historyKey } = keysOf();

  // Ref-counted retain/release of live subscriptions and history entries.
  useEffect(() => retainSources(store, tokenKey), [store, tokenKey]);

  useEffect(() => {
    if (!historyKey) return;
    const keys: string[] = [];
    const ts = JSON.parse(tokenKey) as string[];
    const capable = historyKey.split('\u0002');
    const seen = new Set<string>();
    ts.forEach((t, i) => {
      if (!t || !capable[i] || seen.has(t)) return;
      seen.add(t);
      keys.push(store.retainHistory(t, params));
      if (previous) keys.push(store.retainHistory(t, previous));
    });
    return () => keys.forEach((k) => store.releaseHistory(k));
    // params identity is captured by historyKey (it embeds the group key)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [store, historyKey]);

  return useMemo<WidgetData>(() => {
    if (!def) {
      return { status: 'error', error: `Widget type “${widget.type}” is not available on this server.`, series: [], warnings: [], notes: [], resource: null };
    }
    const resource = equipmentResource(widget, merged, variables, resources);
    if (def.data.max_bindings === 0) return { status: 'ready', error: null, series: [], warnings: [], notes: [], resource };
    if (!widget.bindings.length) {
      // A widget that needs no source (equipment: min 0) with a resource shows that resource, not "No data source".
      if (def.data.min_bindings === 0 && resource) return { status: 'ready', error: null, series: [], warnings: [], notes: [], resource };
      return { status: 'unbound', error: null, series: [], warnings: [], notes: [], resource };
    }

    const warnings: string[] = [];
    const notes: string[] = [];
    let waiting = false;
    const series: SeriesData[] = widget.bindings.map((b, i) => {
      const resolved = resolvedList[i];
      const token = tokens[i];
      const label = b.label || resolved?.label || (b.source.kind === 'signal_key' ? b.source.key : 'Data source');
      const base: SeriesData = {
        binding: b,
        role: b.role ?? null,
        resolved,
        error: null,
        label,
        unit: b.unit ?? resolved?.unit ?? null,
        color: b.color || paletteColor(theme, i),
        value_kind: valueKindOf(resolved?.value_type, resolved?.value_kind),
        latest: null,
        history: null,
        provenance: resolved?.provenance ?? null,
        readOnly: Boolean(resolved?.read_only || resolved?.provenance),
      };
      if (!resolved) {
        if (store.resolveStatus === 'error') base.error = { code: 'RESOLVE_FAILED', message: store.resolveError || 'The data sources could not be resolved.' };
        else waiting = true;
        return base;
      }
      if (!resolved.ok || !token) {
        base.error = resolved.error || { code: 'INVALID_REF', message: 'This data source cannot be used.' };
        return base;
      }
      const raw = resolved.kind === 'model_field' || token.startsWith('mod:') ? store.modelLatest(token) : store.getLatestSignal(token);
      base.latest = toLatestValue(raw, b, store.contactLost);
      if (base.latest) {
        base.latest.provenance = base.latest.provenance ?? base.provenance ?? null;
        base.latest.readOnly = Boolean(base.latest.readOnly || base.readOnly);
        base.provenance = base.provenance ?? base.latest.provenance ?? null;
        base.readOnly = Boolean(base.readOnly || base.latest.readOnly);
      }
      if (!raw && !store.isSettled(token)) waiting = true;
      const modelErr = token.startsWith('mod:') ? store.modelError(token) : null;
      if (modelErr) warnings.push(`${label}: ${modelErr}`);
      if (needsHistory) {
        if (resolved.capabilities && resolved.capabilities.historical === false) {
          base.history = {
            status: 'UNAVAILABLE', points: [], downsampled: false, truncated: false, fidelity: resolved.capabilities.fidelity,
            notes: resolved.capabilities.notes.length ? resolved.capabilities.notes : ['This source has no history.'],
            bucket_ms: null, next_cursor: null,
            provenance: resolved.provenance ?? null,
            readOnly: Boolean(resolved.read_only || resolved.provenance),
            coverage: null,
          };
          warnings.push(`${label}: no history is available for this source.`);
          if (resolved.capabilities.fidelity === 'latest_only') {
            notes.push(`${label}: Edge replication policy is LATEST; only the latest mirrored value is available (history is not replicated).`);
          }
        } else {
          const h = store.getHistory(entryKeyOf(token, params));
          // A failed reference refresh cannot justify a new derived deviation.
          const failedInput = widget.type === 'deviation_chart' && h?.error;
          base.history = toHistory(failedInput ? null : h?.data ?? null, h?.error ?? null, b);
          if (previous) {
            const prior = store.getHistory(entryKeyOf(token, previous));
            base.previous = toHistory(prior?.error ? null : prior?.data ?? null, prior?.error ?? null, b);
          }
          if (!h || (!h.data && !h.error)) waiting = true;
          if (h?.error) {
            warnings.push(`${label}: ${h.error}`);
          } else if (h?.data?.status === 'ERROR' || h?.data?.status === 'UNAVAILABLE') {
            warnings.push(`${label}: history is ${h.data.status.toLowerCase()}.`);
          }
          if (h?.data?.fidelity === 'model_snapshots') notes.push(`${label}: recent model snapshots only.`);
          if (h?.data?.downsampled) notes.push(`${label}: downsampled to ${h.data.bucket_ms ? `${Math.round(h.data.bucket_ms / 1000)} s` : 'bucket'} averages.`);
          if (h?.data?.truncated) notes.push(`${label}: the point limit was reached; older points are not shown.`);
          for (const n of h?.data?.notes || []) {
            if (/failed|not configured|unavailable|error/i.test(n)) warnings.push(`${label}: ${n}`);
            else notes.push(`${label}: ${operatorNote(n)}`);
          }
          if (params.mode === 'recorded' && resolved.capabilities && !resolved.capabilities.history_modes.includes('recorded')) {
            warnings.push(`${label}: this source is not recorded; the Recorded history may be empty.`);
          }
        }
      }
      return base;
    });

    const failed = series.filter((s) => s.error);
    if (failed.length === series.length && !waiting) {
      return {
        status: 'error',
        error: failed.length === 1 ? failed[0].error!.message : 'None of the data sources could be resolved.',
        series,
        warnings,
        notes: Array.from(new Set(notes)),
        resource,
      };
    }
    for (const s of failed) warnings.unshift(`${s.label}: ${s.error!.message}`);
    return { status: waiting ? 'loading' : 'ready', error: null, series, warnings: Array.from(new Set(warnings)), notes: Array.from(new Set(notes)), resource };
    // signature captures every store value read above
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [store, signature, def, widget, merged, theme, variables, resources, needsHistory, params, previous]);
}

function equipmentResource(
  widget: DashboardWidget,
  merged: Record<string, unknown>,
  variables: Record<string, string | null>,
  resources: Map<string, SourceResource>,
): WidgetData['resource'] {
  if (!('resource_source' in merged)) return null;
  const id =
    merged.resource_source === 'variable'
      ? typeof merged.variable === 'string'
        ? variables[merged.variable] ?? null
        : null
      : typeof merged.resource_id === 'string'
        ? merged.resource_id
        : null;
  if (!id) return null;
  const r = resources.get(id);
  if (!r) return { id, name: 'Unknown resource', path: [] };
  return { id, name: r.name, code: r.code, path: resourcePath(r, resources) };
}

/** Subscribe a canvas object (`symbol` / `shape` / `connector` / `label`) to live latest values from the shared store. */
export function useCanvasObjectData(obj: CanvasObject): SeriesData[] {
  const { store, theme } = useRuntime();
  const bindings = obj.bindings || [];
  const resolveKeys = useMemo(() => bindings.map((b) => sourceKey(b.source)), [bindings]);

  const keysOf = useCallback(() => {
    const resolvedList = bindings.map((b) => store.getResolved(b.source));
    const tokens = resolvedList.map(tokenOf);
    return { resolvedList, tokens, tokenKey: JSON.stringify(tokens.map((t) => t ?? '')) };
  }, [store, bindings]);

  const getSignature = useCallback(() => {
    const k = keysOf();
    return store.signature(resolveKeys, k.tokens.filter(Boolean) as string[], []);
  }, [store, keysOf, resolveKeys]);

  const signature = useSyncExternalStore(store.subscribe, getSignature);
  const { resolvedList, tokens, tokenKey } = keysOf();

  useEffect(() => retainSources(store, tokenKey), [store, tokenKey]);

  return useMemo<SeriesData[]>(() => {
    if (!bindings.length) return [];
    return bindings.map((b, i) => {
      const resolved = resolvedList[i];
      const token = tokens[i];
      const label = b.label || resolved?.label || (b.source.kind === 'signal_key' ? b.source.key : 'Data source');
      const base: SeriesData = {
        binding: b,
        role: b.role ?? null,
        resolved,
        error: null,
        label,
        unit: b.unit ?? resolved?.unit ?? null,
        color: b.color || paletteColor(theme, i),
        value_kind: valueKindOf(resolved?.value_type, resolved?.value_kind),
        latest: null,
        history: null,
        provenance: resolved?.provenance ?? null,
        readOnly: Boolean(resolved?.read_only || resolved?.provenance),
      };
      if (!resolved) return base;
      if (!resolved.ok || !token) {
        base.error = resolved.error || { code: 'INVALID_REF', message: 'Invalid data source.' };
        return base;
      }
      const raw = resolved.kind === 'model_field' || token.startsWith('mod:') ? store.modelLatest(token) : store.getLatestSignal(token);
      base.latest = toLatestValue(raw, b, store.contactLost);
      if (base.latest) {
        base.latest.provenance = base.latest.provenance ?? base.provenance ?? null;
        base.latest.readOnly = Boolean(base.latest.readOnly || base.readOnly);
        base.provenance = base.provenance ?? base.latest.provenance ?? null;
        base.readOnly = Boolean(base.readOnly || base.latest.readOnly);
      }
      return base;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [store, signature, bindings, theme]);
}
