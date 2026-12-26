import { SharedSourcePicker } from '../../features/dataSources/SharedSourcePicker';
/**
 * Historian series picker with three independent tabs:
 *
 *   Signals     — the Asset Hierarchy tree (site → … → machine) with the signals of each resource.
 *   Data Models — every Data Model exactly once (`models[]` of `GET /storage/sources?view=models`), expanded
 *                 to its fields, each field showing whether it is `mapped` from a signal or a `formula`
 *                 computed by the model. Models are never bucketed under a machine.
 *   Database    — the physical storage tree of the Center (`GET /historian/sources/database`):
 *                 Database → Supertable → Subtable → Column. A column is the series token
 *                 `subtable:<database>.<subtable>:<column>`.
 *
 * Nothing is cached across mounts: the two server catalogues are fetched on mount and again when
 * `useCatalogSync` reports a resource / signal / Data Model / storage change. Search is per tab and flat.
 */
import React, { useEffect, useMemo, useState } from 'react';
import { ChevronDown, ChevronRight, Database as DatabaseIcon, HardDrive, Layers, RefreshCw, Table2 } from 'lucide-react';
import { useApp } from '../../store/AppContext';
import { buildResourceTree, ResourceTreeNode, resourceTypeGlyph } from '../../components/tree/resourceTree';
import { edgeBranchPresentation, edgeBranchContainerStyle, edgeBranchRowStyle, EdgeBranchBadge, type EdgeBranchPresentation } from '../../components/tree/edgeBranchPresentation';
import { useInstallation } from '../../features/installation';
import { useCatalogSync } from '../../lib/catalogSync';
import type { ModelCatalogEntry } from '../../features/dashboard/types';
import { getHistorianDatabaseSources, getModelSources, type HistorianSourceDatabase } from './historianSources';
import { MAX_SERIES, onlySubtableSources, subtableKeyOfToken, SeriesKind } from './historianModel';
import { SearchInput, Segmented } from './hsUi';

export interface PickItem {
  token: string;
  kind: SeriesKind;
  /** Full label, e.g. "Asset-01 · speed". */
  label: string;
  name: string;
  sub: string;
  unit: string;
  valueType: string;
  resourceId: string | null;
  quality?: string | null;
  freshness?: string | null;
  group?: string;
  recorded?: boolean;
  /** Recorded column: the series it records (`<signal uuid>` or `mod:<model>:<path>`) when the server says. */
  source?: string | null;
  /** Recorded column: the database.subtable it belongs to. */
  physical?: string;
  /** Data Model field: `mapping` = reads a mapped signal, `calculated` = computed by the model. */
  fieldMode?: 'mapping' | 'calculated' | null;
  originLabel?: string | null;
  readOnly?: boolean;
  linkStatus?: string | null;
  latestOnly?: boolean;
}

type PickerTab = 'signal' | 'model' | 'database';

/** Quality dot: quality AND freshness; unknown (grey) when offline or not reported (R1-15). */
export function qualityDot(quality?: string | null, freshness?: string | null): { cls: string; title: string } {
  if (typeof navigator !== 'undefined' && !navigator.onLine) return { cls: 'bg-[#CBD5E1]', title: 'Unknown (browser offline)' };
  const q = (quality || '').toUpperCase();
  const f = (freshness || '').toUpperCase();
  if (q.includes('BAD')) return { cls: 'bg-[#EF4444]', title: 'Bad quality' };
  if (q === 'PAUSED') return { cls: 'bg-[#64748B]', title: 'Paused' };
  if (f === 'STALE' || q === 'STALE') return { cls: 'bg-[#F59E0B]', title: 'Stale — no fresh value' };
  if (f === 'DELAYED') return { cls: 'bg-[#FCD34D]', title: 'Good, delivery delayed' };
  if (q === 'GOOD' && (f === 'FRESH' || !f)) return { cls: 'bg-[#0DBA67]', title: 'Good · fresh' };
  if (q === 'NO_DATA' || f === 'NO_DATA') return { cls: 'bg-[#E2E8F0]', title: 'No data yet' };
  return { cls: 'bg-[#CBD5E1]', title: q ? `Quality ${q}` : 'Unknown' };
}

const FIELD_MODE_BADGE: Record<'mapping' | 'calculated', { text: string; cls: string; title: string }> = {
  mapping: { text: 'mapped', cls: 'bg-sky-50 text-sky-800 border-sky-200', title: 'Reads a signal mapped in the Data Model' },
  calculated: { text: 'formula', cls: 'bg-violet-50 text-violet-800 border-violet-200', title: 'Computed by the Data Model itself' },
};

const FieldModeChip: React.FC<{ mode: 'mapping' | 'calculated' | null | undefined }> = ({ mode }) => {
  if (!mode) return null;
  const b = FIELD_MODE_BADGE[mode];
  return (
    <span title={b.title} className={`shrink-0 inline-flex items-center rounded-full border px-1.5 py-[0.5px] text-[9px] font-bold uppercase tracking-wide ${b.cls}`}>
      {b.text}
    </span>
  );
};

export const SeriesPicker: React.FC<{
  selected: string[];
  colorOf: (token: string) => string | undefined;
  onToggle: (item: PickItem) => void;
  onClear: () => void;
  /** Registers labels the page can show before the first query answers. */
  onCatalog?: (items: PickItem[]) => void;
  className?: string;
}> = ({ selected, colorOf, onToggle, onClear, onCatalog, className = '' }) => {
  const { resources, signals, loadState, refresh } = useApp();
  const { profile } = useInstallation();
  const edgeBranches = useMemo(() => edgeBranchPresentation(resources, profile?.role === 'CENTER'), [resources, profile?.role]);
  const [advanced,setAdvanced]=useState(false);
  const [query, setQuery] = useState('');
  const [tab, setTab] = useState<PickerTab>(() => onlySubtableSources(selected) ? 'database' : 'signal');
  const [models, setModels] = useState<ModelCatalogEntry[] | null>(null);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [databases, setDatabases] = useState<HistorianSourceDatabase[] | null>(null);
  const [databasesError, setDatabasesError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [expanded, setExpanded] = useState<Set<string> | null>(null);
  const [openModels, setOpenModels] = useState<Set<string>>(new Set());
  const [openNodes, setOpenNodes] = useState<Set<string>>(new Set());

  // Mount + explicit reload + every catalog change (this tab, another tab, another client, an Edge push).
  useCatalogSync(['resources', 'signals', 'data_models', 'storage'], () => setReloadKey((k) => k + 1));

  useEffect(() => {
    let alive = true;
    setModelsError(null);
    setDatabasesError(null);
    getModelSources()
      .then((m) => alive && setModels(m))
      .catch((e) => {
        if (!alive) return;
        setModels([]);
        setModelsError(e?.message || 'Could not load the Data Models');
      });
    getHistorianDatabaseSources({ includeSystem: false })
      .then((d) => alive && setDatabases(d))
      .catch((e) => {
        if (!alive) return;
        setDatabases([]);
        setDatabasesError(e?.message || 'Could not load the storage database tree');
      });
    return () => {
      alive = false;
    };
  }, [reloadKey]);

  const resById = useMemo(() => new Map(resources.map((r) => [r.id, r])), [resources]);

  // ------------------------------------------------------------------ Signals (Asset Hierarchy)
  const signalItems: PickItem[] = useMemo(
    () =>
      signals.map((s) => {
        const rid = s.resourceId || s.resource_id || null;
        const res = rid ? resById.get(rid) : undefined;
        const key = s.key || s.name || s.tag;
        const vt = String(s.data_type || s.dataType || '');
        const extra = s as typeof s & { originLabel?: string | null; origin_label?: string | null; readOnly?: boolean; read_only?: boolean; linkStatus?: string | null; link_status?: string | null; effectiveMode?: string | null };
        const originLabel = extra.originLabel || extra.origin_label || null;
        const readOnly = Boolean(extra.readOnly || extra.read_only || originLabel);
        const linkStatus = extra.linkStatus || extra.link_status || null;
        const origin = originLabel ? `Edge: ${originLabel}${readOnly ? ' (read-only)' : ''}` : '';
        return {
          token: s.id,
          kind: 'signal' as const,
          label: `${res?.code || res?.name || origin || 'Signal'} · ${key}`,
          name: key,
          sub: [vt.toLowerCase(), s.unit, origin].filter(Boolean).join(' · '),
          unit: s.unit || '',
          valueType: vt,
          resourceId: rid,
          quality: String(s.quality || ''),
          freshness: s.freshness || null,
          group: origin || 'Unassigned signals',
          originLabel,
          readOnly,
          linkStatus,
          latestOnly: String(extra.effectiveMode || '').toUpperCase() === 'LATEST',
        };
      }),
    [signals, resById],
  );

  const tree = useMemo(
    () => buildResourceTree(resources.map((r) => ({ id: r.id, parentId: r.parentId || r.parent_id || null, name: r.name, code: r.code, type: String(r.type || '') }))),
    [resources],
  );

  const signalsByResource = useMemo(() => {
    const m = new Map<string, PickItem[]>();
    for (const s of signalItems) if (s.resourceId) m.set(s.resourceId, [...(m.get(s.resourceId) || []), s]);
    m.forEach((list) => list.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true })));
    return m;
  }, [signalItems]);

  const countUnder = useMemo(() => {
    const memo = new Map<string, number>();
    const walk = (n: ResourceTreeNode): number => {
      const c = (signalsByResource.get(n.resource.id)?.length || 0) + n.children.reduce((a, ch) => a + walk(ch), 0);
      memo.set(n.resource.id, c);
      return c;
    };
    tree.forEach(walk);
    return memo;
  }, [tree, signalsByResource]);

  // Default expansion: every node above a node that owns signals, plus the owners of the selection.
  useEffect(() => {
    if (expanded || !tree.length || !signals.length) return;
    const open = new Set<string>();
    const selectedResources = new Set(signalItems.filter((i) => selected.includes(i.token)).map((i) => i.resourceId).filter(Boolean) as string[]);
    const walk = (n: ResourceTreeNode, path: string[]) => {
      if (signalsByResource.has(n.resource.id)) path.forEach((p) => open.add(p));
      if (selectedResources.has(n.resource.id)) {
        open.add(n.resource.id);
        path.forEach((p) => open.add(p));
      }
      n.children.forEach((c) => walk(c, [...path, n.resource.id]));
    };
    tree.forEach((n) => walk(n, []));
    setExpanded(open);
  }, [tree, signals.length, signalsByResource, signalItems, selected, expanded]);

  // ------------------------------------------------------------------ Data Models (flat, one entry each)
  const modelGroups = useMemo(
    () =>
      (models || [])
        .map((m) => ({
          id: m.id,
          name: m.display_name,
          description: m.description || '',
          state: m.state || null,
          fields: m.fields.map((f) => {
            const originLabel = f.origin_label || f.provenance?.origin_label || null;
            const readOnly = Boolean(f.read_only || f.provenance);
            const linkStatus = f.link_status || f.provenance?.link_status || null;
            const latestOnly = String(f.provenance?.effective_mode || '').toUpperCase() === 'LATEST';
            return {
              token: f.id,
              kind: 'model_field' as const,
              label: `${m.display_name} · ${f.field_path}`,
              name: f.field_path || f.label,
              sub: [
                String(f.value_type || '').toLowerCase(),
                f.unit,
                f.field_mode === 'calculated' ? 'formula' : f.field_mode === 'mapping' ? 'mapped' : '',
                readOnly ? `read-only Edge mirror${originLabel ? `: ${originLabel}` : ''}` : '',
                latestOnly ? 'replication LATEST (snapshot only)' : '',
              ]
                .filter(Boolean)
                .join(' · '),
              unit: f.unit || '',
              valueType: String(f.value_type || ''),
              resourceId: null,
              quality: f.quality || null,
              freshness: null,
              group: m.display_name,
              fieldMode: f.field_mode,
              originLabel,
              readOnly,
              linkStatus,
              latestOnly,
            };
          }),
        }))
        .filter((m) => m.fields.length > 0),
    [models],
  );

  // Open the models that hold a selected field, or all of them when the list is short.
  useEffect(() => {
    if (!models) return;
    setOpenModels((prev) => {
      if (prev.size) return prev;
      const open = new Set<string>();
      for (const g of modelGroups) if (g.fields.some((f) => selected.includes(f.token)) || modelGroups.length <= 3) open.add(g.id);
      return open;
    });
  }, [models, modelGroups, selected]);

  // ------------------------------------------------------------------ Database (physical tree)
  const columnItems = useMemo(() => {
    const out: PickItem[] = [];
    for (const db of databases || []) {
      for (const stable of db.stables) {
        for (const sub of stable.subtables) {
          for (const col of sub.columns) {
            out.push({
              token: col.token,
              kind: 'subtable',
              label: `${sub.display_name}.${col.column}`,
              name: col.column,
              sub: [
                db.database,
                stable.stable,
                String(col.value_type || '').toLowerCase(),
                col.unit,
                col.source_label || '',
                col.read_only ? `read-only Edge mirror${col.origin_label ? `: ${col.origin_label}` : ''}` : '',
              ]
                .filter(Boolean)
                .join(' · '),
              unit: col.unit || '',
              valueType: col.value_type || '',
              resourceId: null,
              quality: !sub.recording_status || sub.recording_status === 'ACTIVE' ? 'GOOD' : sub.recording_status,
              freshness: null,
              recorded: true,
              source: null,
              physical: `${db.database}.${sub.subtable}`,
              group: db.display_name,
              originLabel: col.origin_label || null,
              readOnly: Boolean(col.read_only || col.origin_label),
            });
          }
        }
      }
    }
    return out;
  }, [databases]);

  // A physical deep link keeps its original token; expand its actual database/table hierarchy.
  useEffect(() => {
    if (onlySubtableSources(selected)) setTab('database');
  }, [selected]);

  useEffect(() => {
    if (!databases) return;
    const selectedTables = new Set(selected.map((token) => subtableKeyOfToken(token)?.key).filter(Boolean));
    if (!selectedTables.size) return;
    setOpenNodes((prev) => {
      const open = new Set(prev);
      for (const db of databases) {
        for (const stable of db.stables) {
          for (const sub of stable.subtables) {
            const table = `${db.database}.${sub.subtable}`;
            if (!selectedTables.has(table)) continue;
            open.add(`db:${db.database}`);
            open.add(`st:${db.database}.${stable.stable}`);
            open.add(`sub:${table}`);
          }
        }
      }
      return open.size === prev.size ? prev : open;
    });
  }, [databases, selected]);

  // ------------------------------------------------------------------ catalogue for labels
  const allItems = useMemo(() => [...signalItems, ...modelGroups.flatMap((g) => g.fields), ...columnItems], [signalItems, modelGroups, columnItems]);
  useEffect(() => {
    onCatalog?.(allItems);
  }, [allItems]); // eslint-disable-line react-hooks/exhaustive-deps

  // ------------------------------------------------------------------ shared rows
  const leaf = (it: PickItem, depth: number, branch?: EdgeBranchPresentation) => {
    const on = selected.includes(it.token);
    const color = on ? colorOf(it.token) : undefined;
    const dot = qualityDot(it.quality, it.freshness);
    const full = selected.length >= MAX_SERIES && !on;
    return (
      <button
        key={it.token}
        type="button"
        role="checkbox"
        aria-checked={on}
        aria-label={`${it.label}${it.sub ? ` (${it.sub})` : ''}${branch ? `, origin Edge: ${branch.label}` : ''}`}
        title={`${full ? `At most ${MAX_SERIES} series. Remove one first.` : `${it.label}${it.sub ? ` · ${it.sub}` : ''} · ${dot.title}`}${branch ? ` · Origin Edge: ${branch.label}` : ''}`}
        onClick={() => onToggle(it)}
        style={{ paddingLeft: 8 + depth * 14 - (branch ? 3 : 0), ...edgeBranchRowStyle(branch, on) }}
        className={`w-full flex items-center gap-2 pr-2 py-1 rounded-md text-left text-[12px] transition-colors ${
          on ? 'bg-[#F1F5FA] text-[#111B37] font-semibold' : 'text-[#334568] hover:bg-[#F8FAFC]'
        } ${full ? 'opacity-60' : ''} ${branch ? 'focus-visible:ring-2 focus-visible:ring-[#111B37]/70' : ''}`}
      >
        <span
          className={`w-3.5 h-3.5 rounded-[4px] border shrink-0 flex items-center justify-center ${on ? 'border-transparent' : 'border-[#CBD5E1] bg-white'}`}
          style={on ? { background: color } : undefined}
          aria-hidden="true"
        >
          {on && (
            <svg viewBox="0 0 12 12" className="w-2.5 h-2.5">
              <path d="M2.5 6.2l2.3 2.3 4.7-4.9" fill="none" stroke="#fff" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          )}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-1.5 min-w-0">
            <span className="block truncate">{it.name}</span>
            {it.fieldMode && <FieldModeChip mode={it.fieldMode} />}
            {!branch && (it.readOnly || it.originLabel) && (
              <span
                className="shrink-0 inline-flex items-center rounded-full border border-indigo-200 bg-indigo-50 px-1.5 py-[0.5px] text-[9px] font-bold uppercase tracking-wide text-indigo-800"
                title={`Read-only Edge mirror${it.originLabel ? ` from ${it.originLabel}` : ''}${it.linkStatus ? ` · link ${it.linkStatus}` : ''}`}
              >
                Edge{it.originLabel ? `: ${it.originLabel}` : ''}
              </span>
            )}
            {it.latestOnly && (
              <span
                className="shrink-0 inline-flex items-center rounded-full border border-amber-200 bg-amber-50 px-1.5 py-[0.5px] text-[9px] font-bold uppercase tracking-wide text-amber-900"
                title="Edge replication policy LATEST: snapshot only; history is not replicated."
              >
                Latest only
              </span>
            )}
          </span>
          {it.sub && <span className="block truncate text-[10px] font-normal text-[#94A3B8] font-mono">{it.sub}</span>}
        </span>
        <span className={`w-2 h-2 rounded-full shrink-0 ${dot.cls}`} aria-hidden="true" />
      </button>
    );
  };

  const groupHeader = (
    key: string,
    icon: React.ReactNode,
    label: string,
    count: number,
    depth: number,
    onToggleGroup: () => void,
    open: boolean,
    title?: string,
  ) => (
    <button
      key={key}
      type="button"
      aria-expanded={open}
      onClick={onToggleGroup}
      style={{ paddingLeft: 8 + depth * 14 }}
      title={title}
      className="w-full flex items-center gap-1.5 pr-2 py-1 rounded-md text-left text-[11px] font-semibold text-[#657794] hover:bg-[#F8FAFC]"
    >
      {open ? <ChevronDown className="w-3 h-3 shrink-0" /> : <ChevronRight className="w-3 h-3 shrink-0" />}
      {icon}
      <span className="truncate flex-1">{label}</span>
      <span className="text-[10px] font-semibold text-[#94A3B8]">{count}</span>
    </button>
  );

  const toggleSet = (setter: React.Dispatch<React.SetStateAction<Set<string>>>, key: string) =>
    setter((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  // ------------------------------------------------------------------ Signals tree
  const renderSignalNode = (n: ResourceTreeNode, depth: number): React.ReactNode => {
    const count = countUnder.get(n.resource.id) || 0;
    const ownSignals = signalsByResource.get(n.resource.id) || [];
    const open = expanded?.has(n.resource.id);
    const selectedHere = signalItems.filter((i) => i.resourceId === n.resource.id && selected.includes(i.token)).length;
    const branch = edgeBranches.get(n.resource.id);
    return (
      <div key={n.resource.id} style={edgeBranchContainerStyle(branch)}>
        <button
          type="button"
          aria-expanded={open}
          aria-label={branch ? `${n.resource.name}, origin Edge: ${branch.label}, ${count} signals` : undefined}
          onClick={() =>
            setExpanded((prev) => {
              const next = new Set(prev || []);
              if (next.has(n.resource.id)) next.delete(n.resource.id);
              else next.add(n.resource.id);
              return next;
            })
          }
          style={{ paddingLeft: 4 + depth * 14 - (branch ? 3 : 0), ...edgeBranchRowStyle(branch) }}
          className={`w-full flex items-center gap-1.5 pr-2 py-1.5 rounded-md text-left hover:bg-[#F8FAFC] ${branch ? 'focus-visible:ring-2 focus-visible:ring-[#111B37]/70' : ''}`}
          title={`${n.resource.name} (${n.resource.code})${branch ? ` · Origin Edge: ${branch.label}` : ''}`}
        >
          {open ? <ChevronDown className="w-3.5 h-3.5 text-[#657794] shrink-0" /> : <ChevronRight className="w-3.5 h-3.5 text-[#657794] shrink-0" />}
          {resourceTypeGlyph(n.resource.type)}
          <span className="text-[12px] font-semibold text-[#111B37] truncate flex-1">{n.resource.name}</span>
          {branch?.isRoot && <EdgeBranchBadge branch={branch} />}
          {selectedHere > 0 && <span className="text-[10px] font-bold text-[#2A82E7]">{selectedHere}✓</span>}
          <span className={`text-[10px] font-semibold bg-[#F1F5FA] px-1.5 rounded ${count ? 'text-[#657794]' : 'text-[#94A3B8]'}`}>{count}</span>
        </button>
        {open && (
          <div>
            {ownSignals.map((s) => leaf(s, depth + 1, branch))}
            {!ownSignals.length && !n.children.length && (
              <div className="py-1 text-[11px] italic text-[#94A3B8]" style={{ paddingLeft: 26 + depth * 14 }}>
                No signals yet
              </div>
            )}
            {n.children.map((c) => renderSignalNode(c, depth + 1))}
          </div>
        )}
      </div>
    );
  };

  const orphanSignals = signalItems.filter((s) => !s.resourceId || !resById.has(s.resourceId));

  // ------------------------------------------------------------------ Database tree
  const renderDatabaseTree = () =>
    (databases || []).map((db) => {
      const dbKey = `db:${db.database}`;
      const dbOpen = openNodes.has(dbKey);
      const dbCount = db.stables.reduce((a, s) => a + s.subtables.reduce((b, t) => b + t.columns.length, 0), 0);
      return (
        <div key={dbKey}>
          {groupHeader(dbKey, <HardDrive className="w-3 h-3 shrink-0 text-[#134074]" />, db.display_name, dbCount, 0, () => toggleSet(setOpenNodes, dbKey), dbOpen, db.database)}
          {dbOpen &&
            db.stables.map((stable) => {
              const stKey = `st:${db.database}.${stable.stable}`;
              const stOpen = openNodes.has(stKey);
              const stCount = stable.subtables.reduce((a, t) => a + t.columns.length, 0);
              return (
                <div key={stKey}>
                  {groupHeader(stKey, <Table2 className="w-3 h-3 shrink-0 text-[#2A82E7]" />, stable.display_name, stCount, 1, () => toggleSet(setOpenNodes, stKey), stOpen, stable.stable)}
                  {stOpen &&
                    stable.subtables.map((sub) => {
                      const subKey = `sub:${db.database}.${sub.subtable}`;
                      const subOpen = openNodes.has(subKey);
                      const items = columnItems.filter((c) => c.physical === `${db.database}.${sub.subtable}`);
                      return (
                        <div key={subKey}>
                          {groupHeader(
                            subKey,
                            <DatabaseIcon className="w-3 h-3 shrink-0 text-[#0DBA67]" />,
                            sub.display_name,
                            items.length,
                            2,
                            () => toggleSet(setOpenNodes, subKey),
                            subOpen,
                            [sub.subtable, sub.recording_status ? `recording ${sub.recording_status.toLowerCase()}` : ''].filter(Boolean).join(' · '),
                          )}
                          {subOpen && items.map((c) => leaf(c, 3))}
                        </div>
                      );
                    })}
                </div>
              );
            })}
        </div>
      );
    });

  // ------------------------------------------------------------------ search (per tab, flat)
  const q = query.trim().toLowerCase();
  const words = q ? q.split(/\s+/).filter(Boolean) : [];
  const matches = (it: PickItem) => words.every((w) => `${it.label} ${it.sub} ${it.group || ''}`.toLowerCase().includes(w));

  const searchResults = (() => {
    if (!words.length) return null;
    const pool = tab === 'signal' ? signalItems : tab === 'model' ? modelGroups.flatMap((g) => g.fields) : columnItems;
    const hits = pool.filter(matches);
    const groups = new Map<string, PickItem[]>();
    for (const h of hits) {
      const g = tab === 'signal' ? (h.resourceId ? resById.get(h.resourceId)?.name || h.group || 'Unassigned signals' : 'Unassigned signals') : h.group || '';
      groups.set(g, [...(groups.get(g) || []), h]);
    }
    // The Signals tab lists the Asset Hierarchy: a resource that matches but owns no signal yet
    // still appears (muted), so a freshly created asset is never "not found".
    let emptyMatches = 0;
    if (tab === 'signal') {
      for (const r of resources) {
        if (!words.every((w) => `${r.name} ${r.code}`.toLowerCase().includes(w))) continue;
        if (groups.has(r.name)) continue;
        groups.set(r.name, []);
        emptyMatches += 1;
      }
    }
    return { total: hits.length + emptyMatches, groups: Array.from(groups.entries()) };
  })();

  const LIMIT = 300;
  let shown = 0;

  const body = () => {
    if (tab === 'signal' && loadState !== 'ready' && !signals.length) {
      return (
        <div className="py-10 text-center text-[12px] text-[#657794]">
          <RefreshCw className="w-4 h-4 animate-spin mx-auto mb-2 text-[#94A3B8]" />
          Loading the Asset Hierarchy…
        </div>
      );
    }
    if (searchResults) {
      if (searchResults.total === 0) return <p className="py-8 text-center text-[12px] text-[#657794]">Nothing matches “{query}”.</p>;
      return (
        <>
          {searchResults.groups.map(([g, items]) => {
            if (shown >= LIMIT) return null;
            const take = items.slice(0, LIMIT - shown);
            shown += take.length;
            return (
              <div key={g} className="mb-1">
                <div className="px-2 pt-1.5 pb-0.5 text-[10px] font-bold uppercase tracking-wider text-[#94A3B8]">{g}</div>
                {take.length === 0 && <div className="px-2 py-0.5 text-[11px] italic text-[#94A3B8]">No signals yet</div>}
                {take.map((it) => leaf(it, 0))}
              </div>
            );
          })}
          {searchResults.total > LIMIT && <p className="px-2 py-2 text-[11px] text-[#657794]">{searchResults.total - LIMIT} more — refine the search.</p>}
        </>
      );
    }
    if (tab === 'signal') {
      return (
        <>
          {tree.map((n) => renderSignalNode(n, 0))}
          {orphanSignals.length > 0 && (
            <div className="mt-1">
              {groupHeader(
                'orphans-signals',
                <DatabaseIcon className="w-3 h-3 shrink-0 text-[#0DBA67]" />,
                'Signals (no resource)',
                orphanSignals.length,
                0,
                () => toggleSet(setOpenNodes, 'orphans-signals'),
                openNodes.has('orphans-signals'),
              )}
              {openNodes.has('orphans-signals') && orphanSignals.map((s) => leaf(s, 1))}
            </div>
          )}
        </>
      );
    }
    if (tab === 'model') {
      if (modelsError) return <p className="px-3 py-4 text-[12px] text-red-700">{modelsError}</p>;
      if (models === null) return <p className="px-3 py-4 text-[12px] text-[#657794]">Loading the Data Models…</p>;
      if (!modelGroups.length)
        return (
          <p className="px-3 py-6 text-center text-[12px] text-[#657794] leading-relaxed">
            No Data Model with a field yet. Create one in Data Models and its fields appear here.
          </p>
        );
      return modelGroups.map((g) => {
        const open = openModels.has(g.id);
        return (
          <div key={g.id} className="mb-0.5">
            <button
              type="button"
              aria-expanded={open}
              onClick={() => toggleSet(setOpenModels, g.id)}
              className="w-full flex items-center gap-1.5 px-2 py-1 rounded-md text-left hover:bg-[#F8FAFC]"
              title={g.description || g.name}
            >
              {open ? <ChevronDown className="w-3.5 h-3.5 text-[#657794] shrink-0" /> : <ChevronRight className="w-3.5 h-3.5 text-[#657794] shrink-0" />}
              <Layers className="w-3.5 h-3.5 shrink-0 text-[#8858EA]" aria-hidden="true" />
              <span className="min-w-0 flex-1">
                <span className="block text-[12px] font-semibold text-[#111B37] truncate">{g.name}</span>
                {g.description && <span className="block text-[10px] text-[#94A3B8] truncate">{g.description}</span>}
              </span>
              <span className="text-[10px] font-semibold text-[#657794] bg-[#F1F5FA] px-1.5 rounded">{g.fields.length}</span>
            </button>
            {open && <div>{g.fields.map((f) => leaf(f, 1))}</div>}
          </div>
        );
      });
    }
    // Database
    if (databasesError) return <p className="px-3 py-4 text-[12px] text-red-700">{databasesError}</p>;
    if (databases === null) return <p className="px-3 py-4 text-[12px] text-[#657794]">Loading the storage tree…</p>;
    if (!databases.length)
      return (
        <p className="px-3 py-6 text-center text-[12px] text-[#657794] leading-relaxed">
          No storage database yet. Create databases, supertables and subtables in Storage Management; their columns appear here.
        </p>
      );
    return renderDatabaseTree();
  };

  return (
    <div className={`flex flex-col min-h-0 ${className}`}>
      <div className="p-3 space-y-2 border-b border-[#E3EAF3]">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-[13px] font-bold text-[#111B37]">Series</h2>
          <div className="flex items-center gap-2 text-[11px] text-[#657794]">
            <span aria-live="polite">
              {selected.length}/{MAX_SERIES} selected
            </span>
            {selected.length > 0 && (
              <button type="button" onClick={onClear} className="font-semibold text-[#334568] hover:text-[#111B37] underline-offset-2 hover:underline">
                Clear
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                setReloadKey((k) => k + 1);
                void refresh();
              }}
              title="Reload the Data Models and the storage tree"
              aria-label="Reload source list"
              className="p-1 rounded hover:bg-slate-100"
            >
              <RefreshCw className={`w-3 h-3 ${models === null || databases === null ? 'animate-spin' : ''}`} />
            </button>
          </div>
        </div>
        <button className="underline text-xs" onClick={()=>setAdvanced(!advanced)} type="button">Browse source catalog</button>
        {advanced && <SharedSourcePicker historyOnly onChoose={sources=>{
          const source=sources[0], token=source.kind==='signal'?source.point_id:'mod:'+source.model_id+':'+source.field_path;
          if(!selected.includes(token)) onToggle({token,kind:source.kind,label:source.label,name:source.label,sub:source.asset_path.join(' › '),
            unit:source.unit || '',valueType:source.data_type,resourceId:source.resource_id,originLabel:source.origin_label,readOnly:source.replica});
          setAdvanced(false);
        }}/>}
        <SearchInput value={query} onChange={setQuery} placeholder="Search resources, signals, models or tables" ariaLabel="Search series" />
        <Segmented<PickerTab>
          ariaLabel="Source type"
          size="sm"
          value={tab}
          onChange={setTab}
          options={[
            { id: 'signal', label: 'Signals' },
            { id: 'model', label: 'Data Models' },
            { id: 'database', label: 'Database' },
          ]}
        />
      </div>
      <div className="flex-1 min-h-0 overflow-y-auto p-1.5" role="group" aria-label="Historian sources">
        {body()}
      </div>
    </div>
  );
};
