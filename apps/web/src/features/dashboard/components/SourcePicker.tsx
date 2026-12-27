import { SharedSourcePicker } from '../../dataSources/SharedSourcePicker';
import { InspectAction } from '../../dataSources/InspectAction';
/**
 * Source picker of the Studio and the template role mapping: Data Collector signals from the Asset Model
 * tree and independent Data Models (`models[]` of `GET /dashboards/sources`, each listed once with its own
 * fields) — with search, value-kind filter, live value + quality/freshness preview and the backend
 * capability badge ("Recorded history", "Recent snapshots only", "No history").
 *
 * Data Models are never grouped under a resource here: a model belongs to the tenant, not to a machine.
 */
import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, ChevronRight, Database, Layers, RefreshCw } from 'lucide-react';
import { buildResourceTree, resourceTypeGlyph, type ResourceTreeNode } from '../../../components/tree/resourceTree';
import { edgeBranchPresentation, edgeBranchContainerStyle, edgeBranchRowStyle, visibleEdgeBranch, EdgeBranchBadge, type EdgeBranchPresentation } from '../../../components/tree/edgeBranchPresentation';
import { useInstallation } from '../../installation';
import { useApp } from '../../../store/AppContext';
import { Dialog } from '../../../pages/13_DataModels/ui';
import { subscribeSignals, useStreamStatus, type LatestMsg } from '../../../lib/liveStream';
import { batchCandidates, dashboardSelection, matchesSource, normalizeSearch, sourcePath, type Usage } from '../sourceSearch';
import { qualityDot } from '../../../pages/historian/SeriesPicker';
import { SearchInput, Segmented } from '../../../pages/historian/hsUi';
import { getModelLatest } from '../api';
import { edgeDisplayName, formatAge, formatValue } from '../format';
import { capabilityBadge, kindAccepted, preferredKind, useSourceCatalog, valueKindOf, type ValueKindFilter } from '../sources';
import { extractField } from '../runtime/modelPath';
import type { ModelCatalogEntry, SourceItem, SourceResource } from '../types';

type Tab = 'signal' | 'model';

const BADGE_CLS: Record<string, string> = {
  good: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  info: 'bg-blue-50 text-blue-800 border-blue-200',
  warning: 'bg-amber-50 text-amber-900 border-amber-200',
  neutral: 'bg-slate-100 text-slate-600 border-slate-200',
};

/**
 * Value kind of a catalog item; an `auto` Data Model field (kind unknown) takes the kind of its live value,
 * so the Numeric / Text filters do not hide every such field (a server older than this rule says unknown).
 */
function itemKind(i: SourceItem): ReturnType<typeof valueKindOf> {
  const k = valueKindOf(i.value_type, i.value_kind);
  if (k !== 'unknown' || !i.has_last_value) return k;
  const v = i.last_value;
  return typeof v === 'number' ? 'number' : typeof v === 'boolean' ? 'boolean' : typeof v === 'string' ? 'string' : k;
}
const itemKind_ = itemKind;

export const CapabilityChip: React.FC<{ item: Pick<SourceItem, 'capabilities'> | null; className?: string }> = ({ item, className = '' }) => {
  const b = capabilityBadge(item?.capabilities);
  return (
    <span title={b.title} className={`inline-flex items-center rounded-full border px-1.5 py-[1px] text-[10px] font-semibold whitespace-nowrap ${BADGE_CLS[b.tone]} ${className}`}>
      {b.label}
    </span>
  );
};

/** `mapped` = the field reads one mapped signal, `formula` = the model computes it. */
const FieldModeBadge: React.FC<{ mode: 'mapping' | 'calculated' | null | undefined }> = ({ mode }) => {
  if (!mode) return null;
  const calculated = mode === 'calculated';
  return (
    <span
      title={calculated ? 'Calculated by the Data Model itself' : 'Mapped from a signal'}
      className={`inline-flex items-center rounded-full border px-1.5 py-[1px] text-[9px] font-bold uppercase tracking-wide whitespace-nowrap ${
        calculated ? 'bg-violet-50 text-violet-800 border-violet-200' : 'bg-sky-50 text-sky-800 border-sky-200'
      }`}
    >
      {calculated ? 'formula' : 'mapped'}
    </span>
  );
};

/** Scope navigation to one editor. Never retain source objects, readings or permissions. */
export function useSourceNavigation() {
  const [tab, setTab] = useState<Tab>('signal');
  const [expanded, setExpanded] = useState<Set<string> | null>(null);
  const [openModels, setOpenModels] = useState<Set<string>>(new Set());
  const [queries, setQueries] = useState({ signal: '', model: '' });
  const [selection, setSelection] = useState<Record<Tab, string | null>>({ signal: null, model: null });
  const positions = useRef({ signal: 0, model: 0 });
  return { tab, setTab, expanded, setExpanded, openModels, setOpenModels, positions, queries, setQueries, selection, setSelection };
}

export type SourceNavigation = ReturnType<typeof useSourceNavigation>;

export interface SourcePickerProps {
  navigation?: SourceNavigation;
  /** Value kinds the target accepts (registry `value_kinds`); other items are shown but disabled. */
  acceptKinds?: string[];
  selectedToken: string | null;
  onSelect: (item: SourceItem | null) => void;
  /** Double-click / Enter on an item. */
  onPick?: (item: SourceItem) => void;
  /** Actions shown in the preview of the selected item. */
  actions?: (item: SourceItem) => React.ReactNode;
  /** Tokens already used (marked in the list). */
  usedTokens?: Set<string>;
  usage?: Usage;
  batch?: { remaining: number; add: (items: SourceItem[]) => void };
  className?: string;
  compact?: boolean;
}

export const SourcePicker: React.FC<SourcePickerProps> = ({ navigation, acceptKinds = [], selectedToken, onSelect, onPick, actions, usedTokens, usage, batch, className = '', compact }) => {
  const { catalog, loading, error, reload, byToken, models } = useSourceCatalog();
  const { profile } = useInstallation();
  const { resources: sharedResources } = useApp();
  const localNavigation = useSourceNavigation();
  const { tab, setTab, expanded, setExpanded, openModels, setOpenModels, positions, queries, setQueries } = navigation ?? localNavigation;
  const query = queries[tab];
  const [sourceBrowser,setSourceBrowser]=useState(false);
  const listRef = useRef<HTMLDivElement>(null);
  // The first accepted kind of the target is the preferred filter (contract §4).
  const acceptKey = acceptKinds.join(',');
  const [kind, setKind] = useState<ValueKindFilter>(() => preferredKind(acceptKinds));
  useEffect(() => {
    setKind(preferredKind(acceptKey ? acceptKey.split(',') : []));
  }, [acceptKey]);
  // Search results have a different layout and must not replace the tree position.
  const ready = Boolean(catalog) && (tab === 'model' || expanded !== null);
  useLayoutEffect(() => {
    const list = listRef.current;
    if (!list || !ready) return;
    list.scrollTop = query ? 0 : positions.current[tab];
  }, [positions, ready, tab, query]);

  const resources = catalog?.resources || [];
  const resourceById = useMemo(() => new Map(resources.map((resource) => [resource.id, resource])), [resources]);
  const edgeBranches = useMemo(
    () => edgeBranchPresentation([...sharedResources, ...resources], profile?.role === 'CENTER'),
    [sharedResources, resources, profile?.role],
  );
  const tree = useMemo(
    () => buildResourceTree(resources.map((r) => ({ id: r.id, parentId: r.parent_id, name: r.name, code: r.code, type: r.type_key, raw: r }))),
    [resources],
  );
  const items = useMemo(
    () => (catalog?.items || []).filter((i) => i.kind === 'signal' && (kind === 'all' || itemKind(i) === kind)),
    [catalog, kind],
  );
  const byResource = useMemo(() => {
    const m = new Map<string, SourceItem[]>();
    for (const it of items) {
      const k = it.resource_id || '__none__';
      const arr = m.get(k);
      if (arr) arr.push(it);
      else m.set(k, [it]);
    }
    m.forEach((arr) => arr.sort((a, b) => a.label.localeCompare(b.label, undefined, { numeric: true })));
    return m;
  }, [items]);
  const counts = useMemo(() => {
    const memo = new Map<string, number>();
    const walk = (n: ResourceTreeNode): number => {
      const c = (byResource.get(n.resource.id)?.length || 0) + n.children.reduce((a, ch) => a + walk(ch), 0);
      memo.set(n.resource.id, c);
      return c;
    };
    tree.forEach(walk);
    return memo;
  }, [tree, byResource]);

  // Reveal the first two levels on large trees, even when signals live only on machines.
  useEffect(() => {
    if (expanded || !tree.length || !catalog) return;
    const open = new Set<string>();
    const sel = selectedToken ? byToken.get(selectedToken) : undefined;
    // Small catalogs open down to the owners of the sources; large ones only the first levels.
    const small = items.length <= 60;
    const walk = (n: ResourceTreeNode, path: string[]) => {
      if (!small && path.length < 2 && n.children.length && counts.get(n.resource.id)) open.add(n.resource.id);
      if (byResource.has(n.resource.id) && small) {
        path.forEach((p) => open.add(p));
        open.add(n.resource.id);
      }
      if (sel && sel.resource_id === n.resource.id) [...path, n.resource.id].forEach((p) => open.add(p));
      n.children.forEach((c) => walk(c, [...path, n.resource.id]));
    };
    tree.forEach((n) => walk(n, []));
    setExpanded(open);
  }, [tree, catalog, byResource, expanded, selectedToken, byToken, items.length, counts, setExpanded]);

  const toggle = (id: string) =>
    setExpanded((prev) => {
      const next = new Set(prev || []);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const candidate = selectedToken ? byToken.get(selectedToken) : undefined;
  const compatible = candidate && !error && kindAccepted(itemKind(candidate), acceptKinds)
    && (kind === 'all' || kind === itemKind(candidate));

  const leaf = (it: SourceItem, depth: number, fieldMode?: 'mapping' | 'calculated' | null, branch?: EdgeBranchPresentation) => {
    const itemKind = itemKind_(it);
    const ok = !error && kindAccepted(itemKind, acceptKinds);
    const on = it.token === selectedToken;
    const dot = qualityDot(it.quality, it.freshness);
    const used = usedTokens?.has(it.token);
    const name = it.kind === 'model_field' ? it.field_path || it.key : it.key || it.label;
    const sub = [it.value_type?.toLowerCase(), it.unit].filter(Boolean).join(' · ');
    const mirror = Boolean(it.read_only || it.provenance);
    const origin = it.origin_label || it.provenance?.origin_label || null;
    const link = it.link_status || it.provenance?.link_status || null;
    const badgeTitle = mirror ? ` · Read-only Edge mirror${origin ? ` from ${origin}` : ''}${link ? ` (link ${link})` : ''}` : '';
    return (
      <button
        key={it.token}
        type="button"
        role="option"
        aria-selected={on}
        aria-disabled={!ok}
        aria-label={branch ? `${name}, origin Edge: ${branch.label}` : undefined}
        title={`${ok ? `${it.label}${sub ? ` · ${sub}` : ''} · ${dot.title}${badgeTitle}` : `Not accepted by this widget (${itemKind} value).`}${branch ? ` · Origin Edge: ${branch.label}` : ''}`}
        onClick={() => ok && onSelect(on ? null : it)}
        onDoubleClick={() => ok && onPick?.(it)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && ok && onPick) {
            e.preventDefault();
            onPick(it);
          }
        }}
        style={{ paddingLeft: 8 + depth * 14 - (branch ? 3 : 0), ...edgeBranchRowStyle(branch, on) }}
        className={`w-full flex items-center gap-2 pr-2 py-1 rounded-md text-left text-[12px] transition-colors ${
          on ? 'bg-[#EEF5FF] text-[#0B2545] font-semibold ring-1 ring-[#BED7F7]' : 'text-[#334568] hover:bg-[#F8FAFC]'
        } ${ok ? '' : 'opacity-45'} ${branch ? 'focus-visible:ring-2 focus-visible:ring-[#111B37]/70' : ''}`}
      >
        <span className={`w-2 h-2 rounded-full shrink-0 ${dot.cls}`} aria-hidden="true" />
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-1.5 min-w-0">
            <span className="block truncate">{name}</span>
            {it.kind === 'model_field' && <FieldModeBadge mode={fieldMode} />}
            {!branch && mirror && (
              <span
                className="inline-flex items-center rounded-full border border-indigo-200 bg-indigo-50 px-1.5 py-[1px] text-[9px] font-bold uppercase tracking-wide text-indigo-800 shrink-0"
                title={badgeTitle.replace(/^ · /, '')}
              >
                Edge{origin ? `: ${origin}` : ''}
              </span>
            )}
            {mirror && link && link !== 'ONLINE' && (
              <span className="inline-flex items-center rounded-full border border-amber-200 bg-amber-50 px-1.5 py-[1px] text-[9px] font-semibold text-amber-900 shrink-0" title={`Origin Edge link is ${link}`}>
                {link}
              </span>
            )}
          </span>
          {sub && <span className="block truncate text-[12px] font-normal text-[#657794]">{sub}</span>}
        </span>
        {used && <span className="text-[9px] font-bold uppercase text-[#2A82E7] shrink-0">in use</span>}
        {it.has_last_value && <span className="text-[12px] tabular-nums text-[#657794] shrink-0 max-w-[70px] truncate">{formatValue(it.last_value, { unit: null })}</span>}
      </button>
    );
  };

  const renderNode = (n: ResourceTreeNode, depth: number): React.ReactNode => {
    const count = counts.get(n.resource.id) || 0;
    if (!count) return null;
    const ownItems = byResource.get(n.resource.id) || [];
    const open = expanded?.has(n.resource.id);
    const resInfo = resourceById.get(n.resource.id);
    const mirrorResource = Boolean(resInfo?.read_only || resInfo?.origin_installation_id);
    const branch = visibleEdgeBranch(
      edgeBranches.get(n.resource.id),
      Boolean(resInfo?.parent_id && resourceById.has(resInfo.parent_id)),
    );
    return (
      <div key={n.resource.id} style={edgeBranchContainerStyle(branch)}>
        <button
          type="button"
          aria-expanded={!!open}
          aria-label={branch ? `${n.resource.name}, origin Edge: ${branch.label}, ${count} signals` : undefined}
          onClick={() => toggle(n.resource.id)}
          style={{ paddingLeft: 4 + depth * 14 - (branch ? 3 : 0), ...edgeBranchRowStyle(branch) }}
          className={`w-full flex items-center gap-1.5 pr-2 py-1.5 rounded-md text-left hover:bg-[#F8FAFC] ${branch ? 'focus-visible:ring-2 focus-visible:ring-[#111B37]/70' : ''}`}
          title={`${n.resource.name} (${n.resource.code})${mirrorResource ? ` · Read-only Edge mirror${resInfo?.origin_label ? ` from ${resInfo.origin_label}` : ''}` : ''}${branch ? ` · Origin Edge: ${branch.label}` : ''}`}
        >
          {open ? <ChevronDown className="w-3.5 h-3.5 text-[#657794] shrink-0" /> : <ChevronRight className="w-3.5 h-3.5 text-[#657794] shrink-0" />}
          {resourceTypeGlyph(n.resource.type)}
          <span className="text-[12px] font-semibold text-[#111B37] truncate flex-1">{n.resource.name}</span>
          {branch?.isRoot && <EdgeBranchBadge branch={branch} />}
          {!branch && mirrorResource && (
            <span className="inline-flex items-center rounded-full border border-indigo-200 bg-indigo-50 px-1.5 py-[1px] text-[9px] font-bold uppercase tracking-wide text-indigo-800 shrink-0">
              Edge{resInfo?.link_status && resInfo.link_status !== 'ONLINE' ? ` · ${resInfo.link_status}` : ''}
            </span>
          )}
          {branch && mirrorResource && resInfo?.link_status && resInfo.link_status !== 'ONLINE' && (
            <span className="text-[9px] font-semibold text-amber-800">{resInfo.link_status}</span>
          )}
          <span className={`text-[10px] font-semibold bg-[#F1F5FA] px-1.5 rounded ${count ? 'text-[#657794]' : 'text-[#94A3B8]'}`}>{count}</span>
        </button>
        {open && (
          <div>
            {ownItems.map((s) => leaf(s, depth + 1, undefined, branch))}
            {n.children.map((c) => renderNode(c, depth + 1))}
          </div>
        )}
      </div>
    );
  };

  // ------------------------------------------------------------------ Data Models (flat, one entry per model)
  const q = normalizeSearch(query.trim());
  const words = q ? q.split(/\s+/).filter(Boolean) : [];

  /** Models whose name/description matches, or that own a matching field; fields filtered by search + kind. */
  const modelList = useMemo(() => {
    const out: { model: ModelCatalogEntry; fields: SourceItem[] }[] = [];
    for (const m of models) {
      const fields: SourceItem[] = [];
      for (const f of m.fields) {
        const item = byToken.get(f.id);
        if (!item) continue;
        if (kind !== 'all' && itemKind(item) !== kind) continue;
        const resource = item.resource_id ? resourceById.get(item.resource_id) : undefined;
        if (words.length && !matchesSource(item, resource, words, usage,
          [m.display_name, m.description, f.label, f.field_path].join(' '))) continue;
        fields.push(item);
      }
      if (!fields.length && (words.length || kind !== 'all')) continue;
      out.push({ model: m, fields });
    }
    return out.sort((a, b) => a.model.display_name.localeCompare(b.model.display_name, undefined, { numeric: true, sensitivity: 'base' }));
  }, [models, byToken, words.join(' '), kind, resourceById, usage]); // eslint-disable-line react-hooks/exhaustive-deps

  const selected = compatible && (tab === 'model'
    ? modelList.some(({ fields }) => fields.some(f => f.token === candidate.token))
    : candidate.kind === 'signal' && (!words.length || matchesSource(candidate,
      candidate.resource_id ? resourceById.get(candidate.resource_id) : undefined, words, usage)))
    ? candidate : null;

  const modeOf = (token: string): 'mapping' | 'calculated' | null => {
    for (const m of models) {
      const f = m.fields.find((x) => x.id === token);
      if (f) return f.field_mode;
    }
    return null;
  };

  const renderModels = () => {
    if (!modelList.length) {
      return (
        <p className="px-3 py-8 text-center text-[12px] text-[#657794] leading-relaxed">
          {words.length ? `No Data Model field matches “${query}”.` : kind === 'all' ? 'No Data Model yet. Create one in Data Models first.' : 'No Data Model field of this value type.'}
        </p>
      );
    }
    return modelList.map(({ model, fields }) => {
      const open = openModels.has(model.id) || fields.some((f) => f.token === selectedToken) || (!!words.length && fields.length <= 8);
      return (
        <div key={model.id} className="mb-0.5">
          <button
            type="button"
            aria-expanded={open}
            onClick={() =>
              setOpenModels((prev) => {
                const n = new Set(prev);
                if (n.has(model.id)) n.delete(model.id);
                else n.add(model.id);
                return n;
              })
            }
            className="w-full flex items-center gap-1.5 px-2 py-1 rounded-md text-left hover:bg-[#F8FAFC]"
            title={model.description || model.display_name}
          >
            {open ? <ChevronDown className="w-3.5 h-3.5 text-[#657794] shrink-0" /> : <ChevronRight className="w-3.5 h-3.5 text-[#657794] shrink-0" />}
            <Layers className="w-3.5 h-3.5 shrink-0 text-[#8858EA]" aria-hidden="true" />
            <span className="min-w-0 flex-1">
              <span className="block text-[12px] font-semibold text-[#111B37] truncate">{model.display_name}</span>
              {model.description && <span className="block text-[10px] text-[#94A3B8] truncate">{model.description}</span>}
            </span>
            {model.state && model.state !== 'ACTIVE' && <span className="text-[9px] font-bold uppercase text-[#94A3B8] shrink-0">{model.state}</span>}
            <span className="text-[10px] font-semibold text-[#657794] bg-[#F1F5FA] px-1.5 rounded shrink-0">{model.fields.length}</span>
          </button>
          {open && <div>{fields.map((f) => leaf(f, 1, modeOf(f.token)))}</div>}
        </div>
      );
    });
  };

  const orphans = byResource.get('__none__') || [];

  return (
    <div className={`flex flex-col min-h-0 ${className}`}>
      <div className="p-2.5 space-y-2 border-b border-[#E3EAF3]">
        <div className="flex items-center justify-between gap-2">
          <Segmented<Tab>
            ariaLabel="Source type"
            size="sm"
            value={tab}
            onChange={setTab}
            options={[
              { id: 'signal', label: 'Data Collector', icon: <Database className="w-3 h-3" /> },
              { id: 'model', label: 'Data Models', icon: <Layers className="w-3 h-3" /> },
            ]}
          />
          <button type="button" onClick={reload} className="p-1 rounded text-[#657794] hover:bg-slate-100" aria-label="Reload sources" title="Reload sources">
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>
        <button type="button" className="text-xs underline disabled:opacity-50" disabled={!catalog || !!error}
          onClick={() => setSourceBrowser(true)}>Browse source catalog</button>
        {sourceBrowser && <Dialog open title="Browse source catalog" width="lg" onClose={() => setSourceBrowser(false)}
          subtitle={batch && batch.remaining > 1
            ? 'One source opens a preview. Multiple sources are added to the panel together.'
            : 'Choose one source to preview its value and availability.'}>
          <SharedSourcePicker max={batch?.remaining || 1} onChoose={chosen => {
            if (error || !catalog) throw new Error('Reload the Dashboard catalog before adding sources.');
            const resolved = dashboardSelection(chosen, byToken, item => kindAccepted(itemKind(item), acceptKinds), usedTokens);
            if (batch && resolved.length > 1) {
              if (resolved.length > batch.remaining) throw new Error('Selection exceeds the available source slots.');
              batch.add(resolved);
            } else {
              const picked = resolved[0];
              const target = picked.kind === 'model_field' ? 'model' : 'signal';
              setTab(target);
              setKind('all');
              setQueries(prev => ({ ...prev, [target]: '' }));
              if (picked.model_id) setOpenModels(prev => new Set([...prev, picked.model_id!]));
              onSelect(picked);
            }
            setSourceBrowser(false);
          }} />
        </Dialog>}
        <SearchInput
          value={query}
          onChange={(value) => setQueries((previous) => ({ ...previous, [tab]: value }))}
          placeholder="Name, path, unit, quality or usage"
          ariaLabel="Search sources"
        />
        <Segmented<ValueKindFilter>
          ariaLabel="Value type"
          size="sm"
          value={kind}
          onChange={setKind}
          options={[
            { id: 'all', label: 'All' },
            { id: 'number', label: 'Numeric' },
            { id: 'boolean', label: 'Boolean' },
            { id: 'string', label: 'Text' },
          ]}
        />
      </div>
      <div
        ref={listRef}
        onScroll={(event) => {
          if (!query && ready) positions.current[tab] = event.currentTarget.scrollTop;
        }}
        className={`flex-1 min-h-0 overflow-y-auto p-1.5 ${compact ? 'max-h-[320px]' : ''}`} role="listbox" aria-label="Sources">
        {error ? (
          <div className="p-3 text-[12px] text-red-700">
            {catalog ? 'Catalog refresh failed. Your draft is intact. Reconnect before choosing more sources.' :
              'Could not load the sources. Check your connection.'}{' '}
            <button type="button" className="underline font-semibold" onClick={reload}>
              Retry
            </button>
          </div>
        ) : !catalog ? (
          <div className="py-10 text-center text-[12px] text-[#657794]">
            <RefreshCw className="w-4 h-4 animate-spin mx-auto mb-2 text-[#94A3B8]" aria-hidden="true" />
            Loading sources…
          </div>
        ) : tab === 'model' ? (
          renderModels()
        ) : words.length ? (
          (() => {
            const hits = items.filter((it) => {
              const res = it.resource_id ? resourceById.get(it.resource_id) : undefined;
              return matchesSource(it, res, words, usage);
            });
            if (!hits.length) return <p className="py-8 text-center text-[12px] text-[#657794]">Nothing matches “{query}”.</p>;
            const groups = new Map<string, SourceItem[]>();
            for (const hit of hits) {
              const id = hit.resource_id || '';
              const group = groups.get(id);
              if (group) group.push(hit);
              else groups.set(id, [hit]);
            }
            return Array.from(groups.entries()).map(([id, list]) => {
              const resource = resourceById.get(id);
              const origin = resource?.origin_label || list[0]?.origin_label;
              const label = [origin, resource?.name || 'Not assigned to a resource'].filter(Boolean).join(' · ');
              const candidates = batch && resource
                ? batchCandidates(list.filter((item) => kindAccepted(itemKind(item), acceptKinds)), usedTokens)
                : [];
              return (
                <div key={id} className="mb-1">
                  <div className="flex items-center justify-between gap-1 px-2 py-1.5">
                    <span className="min-w-0 break-words text-[10px] font-bold uppercase tracking-wider text-[#657794]">{label}</span>
                    {batch && candidates.length > 1 && (
                      <button type="button" disabled={candidates.length > batch.remaining}
                        aria-label={`Add ${candidates.length} matching signals from ${label}`}
                        title={candidates.length > batch.remaining ? 'Narrow the search to fit this widget.' : 'Add all matching unused signals from this asset'}
                        className="shrink-0 rounded border border-blue-200 px-2 py-1 text-[11px] font-semibold text-blue-800 hover:bg-blue-50 disabled:text-slate-500"
                        onClick={() => batch.add(candidates)}>
                        {candidates.length > batch.remaining ? `${batch.remaining} slots left` : `Add ${candidates.length}`}
                      </button>
                    )}
                  </div>
                  {list.map((it) => leaf(it, 0))}
                </div>
              );
            });
          })()
        ) : items.length === 0 ? (
          <p className="px-3 py-8 text-center text-[12px] text-[#657794] leading-relaxed">
            {kind === 'all' ? 'No signals yet. Add data in the Data Collector first.' : 'No signal of this value type.'}
          </p>
        ) : (
          <>
            {tree.map((n) => renderNode(n, 0))}
            {orphans.length > 0 && (
              <div className="mt-1">
                <div className="px-2 pt-1.5 pb-0.5 text-[10px] font-bold uppercase tracking-wider text-[#94A3B8]">Not assigned to a resource</div>
                {orphans.map((s) => leaf(s, 0))}
              </div>
            )}
          </>
        )}
      </div>
      {selected && <SourcePreview key={selected.token} item={selected} resources={resources} actions={actions} usage={usage?.get(selected.token)} />}
    </div>
  );
};

/** Preview of the selected source: live value + quality/freshness (signals live, model fields from /latest) and capabilities. */
const SourcePreview: React.FC<{ item: SourceItem; resources: SourceResource[]; usage?: string[]; actions?: (item: SourceItem) => React.ReactNode }> = ({ item, resources, actions, usage }) => {
  const [live, setLive] = useState<{ value: unknown; has: boolean; quality: string | null; freshness: string | null; at: number | null } | null>(null);
  const [now, setNow] = useState(Date.now());
  const stream = useStreamStatus();
  const [retry, setRetry] = useState(0);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (stream !== 'open' && item.kind === 'signal') setLive(null);
  }, [stream, item.kind]);
  const mirror = Boolean(item.read_only || item.provenance);
  const origin = item.origin_label || item.provenance?.origin_label || null;
  const link = item.link_status || item.provenance?.link_status || null;
  const effectiveMode = item.provenance?.effective_mode || null;
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), 5000);
    return () => window.clearInterval(t);
  }, []);
  useEffect(() => {
    setLive(null);
    setFailed(false);
    // Mirrored Edge sources are read-only snapshots mirrored by replication; never imply a live push
    // from the Edge — show the last synchronized catalog value and its timestamp until refreshed.
    if (mirror) return;
    let alive = true;
    if (item.kind === 'signal') {
      return subscribeSignals([item.token], (msg: LatestMsg) => {
        const at = Date.parse(String(msg.last_acquired_at || msg.received_time || msg.source_time || ''));
        setLive({ value: msg.value, has: msg.value !== null && msg.value !== undefined, quality: msg.quality ?? null, freshness: msg.freshness ?? null, at: Number.isFinite(at) ? at : null });
      });
    }
    const ctrl = new AbortController();
    if (item.model_id && item.field_path) {
      getModelLatest(item.model_id, ctrl.signal)
        .then((res) => {
          if (!alive) return;
          let body: unknown = null;
          try {
            body = res.body ? JSON.parse(res.body) : null;
          } catch {
            setFailed(true);
            return;
          }
          const f = extractField(body, item.field_path!);
          const fq = res.fields?.find((x) => x.path === item.field_path)?.quality ?? null;
          const at = res.sampled_at ? Date.parse(res.sampled_at) : NaN;
          setLive({ value: f.value, has: f.found, quality: fq ? fq.toUpperCase() : null, freshness: null, at: Number.isFinite(at) ? at : null });
        })
        .catch(() => { if (alive) setFailed(true); });
    }
    return () => {
      alive = false;
      ctrl.abort();
    };
  }, [item, mirror, retry]);

  const res = item.resource_id ? resources.find((r) => r.id === item.resource_id) : undefined;
  const model = item.kind === 'model_field' && !mirror;
  const snapshot = !live && !model;
  const value = live ? live.value : snapshot ? item.last_value : null;
  const has = live ? live.has : snapshot && item.has_last_value;
  const at = live ? live.at : snapshot && item.last_at ? Date.parse(item.last_at) : null;
  const dot = live && !model ? qualityDot(live.quality, live.freshness)
    : { cls: 'bg-slate-400', title: 'Snapshot · ' + (live?.quality ?? item.quality ?? 'unknown quality') };
  const caps = item.capabilities;
  return (
    <div className="border-t border-[#E3EAF3] p-2.5 bg-[#F9FAFD] space-y-1.5" aria-live="polite">
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1">
          <div className="text-[12px] font-bold text-[#111B37] truncate" title={item.label}>
            {item.kind === 'model_field' ? item.field_path : item.key || item.label}
          </div>
          <div className="text-[10px] text-[#657794] truncate">
            {item.kind === 'model_field' ? item.model_name || 'Data model' : res ? res.name : 'Signal'}
            {item.kind === 'model_field' && res ? ` · ${res.name}` : ''}
          </div>
        </div>
        <div className="flex flex-col items-end gap-1 shrink-0">
          <CapabilityChip item={item} />
          <InspectAction signalId={item.signal_id} modelId={item.model_id} path={item.field_path}/>
          {mirror && (
            <span className="inline-flex items-center rounded-full border border-indigo-200 bg-indigo-50 px-1.5 py-[1px] text-[9px] font-bold uppercase tracking-wide text-indigo-800 whitespace-nowrap">
              Read-only{origin ? ` · ${edgeDisplayName(origin)}` : ''}
            </span>
          )}
        </div>
      </div>
      {mirror && (
        <p className="text-[10px] text-indigo-900/80 leading-snug rounded-md border border-indigo-100 bg-indigo-50/60 px-2 py-1">
          Read-only Edge mirror{origin ? ` from “${origin}”` : ''}
          {link ? ` · link ${link}` : ''}
          {effectiveMode ? ` · replication ${effectiveMode}` : ''}. This preview shows the last synchronized value when the catalog loaded.
        </p>
      )}
      {!mirror && !model && snapshot && (
        <p role="status" className="text-[11px] text-amber-800">
          {stream === 'open' ? 'Catalog snapshot · awaiting a live update' : 'Live stream disconnected · last catalog snapshot'}
        </p>
      )}
      {failed ? <p role="alert" className="text-xs text-amber-800">Model preview unavailable.{' '}
        <button type="button" className="font-semibold underline" onClick={() => setRetry(n => n + 1)}>Retry</button>
      </p> : model && !live ? <p role="status" className="text-xs text-slate-600">Loading the latest model sample…</p> : (
      <div className="flex items-center gap-2 text-[12px]">
        <span className={`w-2 h-2 rounded-full shrink-0 ${dot.cls}`} aria-hidden="true" />
        <span className="tabular-nums font-semibold text-[#111B37] truncate">{has ? formatValue(value, { unit: item.unit }) : 'No value yet'}</span>
        <span className="text-[10px] text-[#94A3B8] ml-auto whitespace-nowrap">
          {dot.title}
          {at != null && Number.isFinite(at) ? ` · ${mirror ? 'synced' : 'updated'} ${formatAge(at, now)}` : ''}
        </span>
      </div>)}
      {model && live && <p className="text-[11px] text-slate-600">Model snapshot ·{' '}
        <button type="button" className="underline" onClick={() => setRetry(n => n + 1)}>Refresh</button>
      </p>}
      {caps && caps.notes.length > 0 && <p className="text-[10px] text-[#657794] leading-snug">{caps.notes.join(' ')}</p>}
      {res && <p className="truncate text-[10px] text-[#465977]" title={sourcePath(res)}>{sourcePath(res)}</p>}
      {usage?.length ? (
        <details className="text-[11px] text-[#465977]">
          <summary className="cursor-pointer">Used in this draft ({usage.length})</summary>
          <ul className="max-h-24 overflow-auto">{usage.map((name) => <li key={name}>{name}</li>)}</ul>
        </details>
      ) : null}
      {actions && <div className="flex flex-wrap gap-1.5 pt-0.5">{actions(item)}</div>}
    </div>
  );
};
