import { collectorAccess } from '../../features/collector/collectorAccess';
import { InspectAction } from '../../features/dataSources/InspectAction';
import { traceDom } from '../../lib/browserTrace';
import { clampSignalPage } from './signalPagination';
import { catalogSearch } from '../../lib/catalogSearch';
import { exportSelection, indexResources, matchesSignal, signalCsv, sortSignals, type SortKey } from './signalCatalog';
import React, { useEffect, useState, useMemo } from 'react';
import {
  Search,
  ChevronRight,
  ChevronDown,
  ChevronsDown,
  ChevronsUp,
  Layers,
  Filter,
  Download,
  Plus,
  RefreshCw,
  LayoutGrid,
  Table as TableIcon,
  Check,
  Trash2,
  Square,
  CheckSquare,
  AlertCircle,
  Activity,
  Pencil,
  X,
} from 'lucide-react';
import { useAuth } from '../../features/auth';
import { changeFactory, factoryBranch, factoryCatalog, previousCatalog, rememberCatalog, type CatalogReturn } from './catalogView';
import { useLocation, useSearchParams, useNavigate } from 'react-router-dom';
import { useApp } from '../../store/AppContext';
import { SignalItem, ResourceNode } from '../../types';
import { Button } from '../../components/common/Button';
import { ResourceTypeIcon } from '../../components/common/ResourceTypeIcon';
import { Card } from '../../components/common/Card';
import { StatusBadge } from '../../components/common/StatusBadge';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { TrendChart } from './TrendChart';
import { SignalSparkline } from './SignalSparkline';
import { SignalInspector } from './SignalInspector';
import { SignalEditDialog } from './SignalEditDialog';
import { BulkAddressDialog } from './BulkAddressDialog';
import { BulkPropertiesDialog } from './BulkPropertiesDialog';
import { sortBySourceOrder } from './signalOrder';
import { LoadStateNotice } from '../../components/common/LoadStateNotice';
import { api } from '../../api/client';
import { PROTOCOL_LABEL } from '../../lib/protocols';
import { DELAYED_HINT, delayLabel, formatCurrentSignalValue, formatTimestamp, isDimmedValue, normalizeQuality, timeAgo } from '../../lib/format';
import { historianLinkForSignal } from './historianLink';
import { fetchSignalUsage, fetchSignalsUsage } from '../../lib/impactApi';
import { indeterminateRef, useRangeSelection } from './useRangeSelection';
import { useSubmit } from '../../lib/useSubmit';
import { ActionToast, useActionToast } from '../../components/common/ActionToast';
import { translateApiError } from '../../utils/apiErrors';
import { notifyCatalogChanged } from '../../lib/catalogSync';
import { useInstallation } from '../../features/installation';
import { edgeBranchPresentation, edgeBranchContainerStyle, edgeBranchRowStyle, EdgeBranchBadge, type EdgeBranchPresentation } from '../../components/tree/edgeBranchPresentation';
import { ModelUsageList, useModelUsage } from './ModelUsageList';

interface CatalogTreeNodeProps {
  node: { resource: ResourceNode; children: any[] };
  selectedFilter: string;
  onSelect: (filterKey: string) => void;
  expanded: Record<string, boolean>;
  onToggle: (id: string, e: React.MouseEvent) => void;
  rollupCounts: Map<string, number>;
  directCounts: Map<string, number>;
  edgeBranches: ReadonlyMap<string, EdgeBranchPresentation>;
  depth?: number;
}

const CatalogTreeItem: React.FC<CatalogTreeNodeProps> = ({
  node,
  selectedFilter,
  onSelect,
  expanded,
  onToggle,
  rollupCounts,
  directCounts,
  edgeBranches,
  depth = 0,
}) => {
  const isSelected = selectedFilter === node.resource.id;
  const branch = edgeBranches.get(node.resource.id);
  const originDescription = branch ? `, origin Edge: ${branch.label}` : '';
  const isExpanded = expanded[node.resource.id] !== false; // default open
  const directCount = directCounts.get(node.resource.id) || 0;
  const rollupCount = rollupCounts.get(node.resource.id) || 0;
  const hasDirectData = directCount > 0;
  const hasSubUnits = node.children.length > 0;
  const hasExpandable = hasSubUnits || hasDirectData;

  const dataFilterKey = `data:${node.resource.id}`;
  const isDataSelected = selectedFilter === dataFilterKey;

  return (
    <div className="text-[12px] select-none" role="none" style={edgeBranchContainerStyle(branch)}>
      {/* Asset Structure Row */}
      <div
        role="treeitem"
        aria-level={depth + 1}
        aria-selected={isSelected}
        aria-expanded={hasExpandable ? isExpanded : undefined}
        aria-label={`${node.resource.name || node.resource.code}, ${rollupCount} signal${rollupCount === 1 ? '' : 's'}${originDescription}`}
        tabIndex={0}
        title={`${node.resource.name}${originDescription}`}
        onClick={() => onSelect(node.resource.id)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            onSelect(node.resource.id);
          }
        }}
        style={edgeBranchRowStyle(branch, isSelected)}
        className={`flex items-start justify-between gap-1.5 py-1 px-1.5 rounded-lg cursor-pointer transition ${
          branch
            ? `focus-visible:ring-2 focus-visible:ring-[#111B37]/70 ${isSelected || branch.isRoot ? 'text-[#111B37] font-bold' : 'text-slate-700'}`
            : isSelected
              ? 'bg-[#0B2545] text-white font-bold shadow-xs'
              : 'hover:bg-slate-100 text-slate-700'
        }`}
      >
        <div className="flex items-start gap-1.5 min-w-0 flex-1">
          {hasExpandable ? (
            <button
              type="button"
              tabIndex={-1}
              aria-label={isExpanded ? `Collapse ${node.resource.name}` : `Expand ${node.resource.name}`}
              onClick={(e) => onToggle(node.resource.id, e)}
              className="p-0.5 hover:bg-black/10 rounded shrink-0"
            >
              {isExpanded ? (
                <ChevronDown className="w-3.5 h-3.5" />
              ) : (
                <ChevronRight className="w-3.5 h-3.5" />
              )}
            </button>
          ) : (
            <span className="w-4 shrink-0" />
          )}
          <span className={`mt-0.5 shrink-0 ${isSelected && !branch ? 'text-white' : 'text-slate-600'}`}>
            <ResourceTypeIcon type={node.resource.type} size={14} />
          </span>
          {branch?.isRoot ? (
            <span className="min-w-0 flex-1 flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
              <span className="break-words leading-snug">{node.resource.name}</span>
              <EdgeBranchBadge branch={branch} />
            </span>
          ) : (
            <span className="min-w-0 flex-1 break-words leading-snug">{node.resource.name}</span>
          )}
        </div>
        <span
          className={`mt-0.5 text-[10px] font-mono px-1.5 py-0.2 rounded font-semibold shrink-0 ${
            isSelected && !branch
              ? 'bg-white/20 text-white'
              : 'bg-slate-100 text-fx-muted'
          }`}
          title={`Rollup signals in this subtree: ${rollupCount}`}
        >
          {rollupCount}
        </span>
      </div>

      {/* Expanded Sub-tree: Special Data Nav + Child Units */}
      {hasExpandable && isExpanded && (
        <div role="group" className="pl-2 border-l border-slate-200 ml-1.5 mt-0.5 space-y-0.5">
          {/* Distinct Special Data Nav Child */}
          {hasDirectData && (
            <div
              role="treeitem"
              aria-level={depth + 2}
              aria-selected={isDataSelected}
              aria-label={`Signals of ${node.resource.name} (${directCount})${originDescription}`}
              tabIndex={0}
              title={`Signals bound directly to ${node.resource.name}${originDescription}`}
              onClick={() => onSelect(dataFilterKey)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  onSelect(dataFilterKey);
                }
              }}
              style={edgeBranchRowStyle(branch, isDataSelected)}
              className={`flex items-start justify-between gap-1.5 py-1 px-1.5 rounded-lg cursor-pointer transition ${
                branch
                  ? `focus-visible:ring-2 focus-visible:ring-[#111B37]/70 ${isDataSelected ? 'text-[#111B37] font-bold' : 'text-emerald-800'}`
                  : isDataSelected
                    ? 'bg-emerald-700 text-white font-bold shadow-xs'
                    : 'hover:bg-emerald-50/80 text-emerald-800 bg-emerald-50/40'
              }`}
            >
              <div className="flex items-center gap-1.5 pr-1">
                <Activity className={`w-3.5 h-3.5 shrink-0 ${isDataSelected && !branch ? 'text-white' : 'text-emerald-600 animate-pulse'}`} />
                <span className="truncate font-bold text-[11px]">
                  Signals
                </span>
              </div>
              <span
                className={`text-[10px] font-mono px-1.5 py-0.2 rounded font-extrabold shrink-0 ${
                  isDataSelected && !branch
                    ? 'bg-white/25 text-white'
                    : 'bg-emerald-100 text-emerald-800'
                }`}
                title={`Direct signals: ${directCount}`}
              >
                {directCount}
              </span>
            </div>
          )}

          {/* Child Resource Units */}
          {node.children.map((child: any) => (
            <CatalogTreeItem
              key={child.resource.id}
              node={child}
              selectedFilter={selectedFilter}
              onSelect={onSelect}
              expanded={expanded}
              onToggle={onToggle}
              rollupCounts={rollupCounts}
              directCounts={directCounts}
              edgeBranches={edgeBranches}
              depth={depth + 1}
            />
          ))}
        </div>
      )}
    </div>
  );
};

function classifyType(typeStr: string | undefined): 'number' | 'integer' | 'boolean' | 'text' {
  const t = (typeStr || '').toLowerCase();
  if (t === 'integer' || t === 'int' || t === 'int64' || t === 'uint16' || t === 'int32') return 'integer';
  if (t === 'boolean' || t === 'bool') return 'boolean';
  if (t === 'text' || t === 'string') return 'text';
  return 'number';
}

export const SignalsCatalogPage: React.FC = () => {
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const { signals: allSignals, resources: allResources, connections: allConnections, refresh, loadState, availablePlants, prioritizeLatest } = useApp();
  const { state } = useAuth();
  const location = useLocation();
  const session = state.status === 'authenticated' ? state.user : null;
  const previous = previousCatalog(session, location.key);
  const { capabilities, profile } = useInstallation();
  // Factory selection belongs to this catalog route, never to the installation provider.
  const factoryId = profile?.role === 'CENTER' ? searchParams.get('factoryId') || '' : '';
  const { resources, members } = useMemo(() => factoryBranch(allResources, factoryId), [allResources, factoryId]);
  const { signals, connections } = useMemo(
    () => factoryCatalog(allSignals, allConnections, members), [allSignals, allConnections, members],
  );
  const edgeBranches = useMemo(() => edgeBranchPresentation(resources, profile?.role === 'CENTER'), [resources, profile?.role]);
  const access = collectorAccess(session?.permissions, capabilities);
  const canConfigure = access.canConfigure;
  const [bulkAddressOpen, setBulkAddressOpen] = useState(false);
  const [bulkPropertiesOpen, setBulkPropertiesOpen] = useState(false);

  // R2-SG-02: arriving from Add Data (or any navigation) starts at the top of the page.
  useEffect(() => {
    window.scrollTo({ top: 0 });
  }, []);

  // URL Query Sync
  const viewMode = searchParams.get('view') === 'live' ? 'live' : 'table';
  const resourceFilter = searchParams.get('resourceId') || 'all';
  const connectionFilter = searchParams.get('connectionId') || 'all';
  const initialSignalId = searchParams.get('signalId') || null;

  // Local Filter States
  const [searchTerm, setSearchTerm] = useState(previous?.search ?? '');
  const [typeFilter, setTypeFilter] = useState<CatalogReturn['kind']>(previous?.kind ?? 'all');
  const [qualityFilter, setQualityFilter] = useState<CatalogReturn['quality']>(previous?.quality ?? 'all');
  const [selectedFilter, setSelectedFilter] = useState(previous?.tree ?? 'all');
  const [expandedTreeNodes, setExpandedTreeNodes] = useState<Record<string, boolean>>({});

  // Inspector & Edit Dialog State
  const [selectedSignalId, setSelectedSignalIdState] = useState<string | null>(null);
  // Always derive the inspected signal from the live list so its value keeps updating.
  const selectedSignal = useMemo(
    () => (selectedSignalId ? signals.find((s) => s.id === selectedSignalId) || null : null),
    [selectedSignalId, signals]
  );
  const setSelectedSignal = (sig: SignalItem | null) => setSelectedSignalIdState(sig ? sig.id : null);
  const [editTarget, setEditTarget] = useState<SignalItem | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<SignalItem | null>(null);
  // R3-DM-02: disabling asks for confirmation too; both dialogs list the data models that use the signal.
  const [disableTarget, setDisableTarget] = useState<SignalItem | null>(null);
  const [dialogError, setDialogError] = useState<string | null>(null);
  const impactTarget = deleteTarget || disableTarget;
  // Bumped on every open so the usage is re-read each time a dialog opens.
  const [impactSeq, setImpactSeq] = useState(0);
  const [usage, retryUsage] = useModelUsage(impactTarget ? `${impactTarget.id}:${impactSeq}` : null, () =>
    impactTarget ? fetchSignalUsage(impactTarget.id) : Promise.resolve([]),
  );

  // Bulk Selection
  // Bulk selection with Shift+click ranges over the visible (filtered) order; see below.
  const selectableSignalIds = useMemo(
    () => (!canConfigure ? [] : signals.filter((s) => !s.readOnly).map((s) => s.id)),
    [signals, canConfigure],
  );
  const [trendSignals, setTrendSignals] = useState<SignalItem[]>([]);
  // R1-39: sortable table columns (null = source order, the default).
  const [sortKey, setSortKey] = useState<SortKey | null>(previous?.sortKey ?? null);
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>(previous?.sortDir ?? 'asc');
  const [timeframe, setTimeframe] = useState<'15m' | '1h' | '6h'>('15m');

  // Toast / Feedback (shared toast: pauses on hover / focus, keyboard reachable).
  const { toast, show: showActionToast, dismiss: dismissToast } = useActionToast();
  const showToast = (msg: string, tone: 'info' | 'error' = 'info') => showActionToast({ message: msg, tone });

  // Open initial signal inspector from URL (TC-UI-SG-19)
  useEffect(() => {
    if (initialSignalId) setSelectedSignalIdState(initialSignalId);
  }, [initialSignalId]);

  // View toggle helper
  const setViewMode = (mode: 'table' | 'live') => {
    const nextParams = new URLSearchParams(searchParams);
    if (mode === 'live') nextParams.set('view', 'live');
    else nextParams.delete('view');
    setSearchParams(nextParams);
  };

  const resourceIndex = useMemo(() => indexResources(resources), [resources]);
  const { directCounts, rollupCounts } = useMemo(() => {
    const directCounts = new Map<string, number>();
    const rollupCounts = new Map<string, number>();
    for (const { resourceId } of signals) {
      directCounts.set(resourceId, (directCounts.get(resourceId) ?? 0) + 1);
    }
    for (const [resourceId, count] of directCounts) {
      for (const id of resourceIndex.ancestors.get(resourceId) ?? []) {
        rollupCounts.set(id, (rollupCounts.get(id) ?? 0) + count);
      }
    }
    return { directCounts, rollupCounts };
  }, [signals, resourceIndex]);

  const toggleTreeNodeExpand = (id: string, e: React.MouseEvent) => {
    e.stopPropagation();
    setExpandedTreeNodes((prev) => ({
      ...prev,
      [id]: prev[id] === undefined ? false : !prev[id],
    }));
  };

  const handleExpandAll = () => {
    const next: Record<string, boolean> = {};
    for (const r of resources) {
      next[r.id] = true;
    }
    setExpandedTreeNodes(next);
  };

  const handleCollapseAll = () => {
    const next: Record<string, boolean> = {};
    for (const r of resources) {
      next[r.id] = false;
    }
    setExpandedTreeNodes(next);
  };

  // Filtered Signals, in source order (R2-SG-02).
  const orderedSignals = useMemo(() => sortBySourceOrder(signals, resources), [signals, resources]);
  const filteredSignals = useMemo(() => {
    const match = catalogSearch(searchTerm, resources);
    return orderedSignals.filter((s) => {
      // 1. Hierarchy Tree Filter
      if (selectedFilter !== 'all') {
        if (selectedFilter.startsWith('data:')) {
          const targetResId = selectedFilter.replace('data:', '');
          if (s.resourceId !== targetResId) return false;
        } else {
          if (!resourceIndex.ancestors.get(s.resourceId)?.has(selectedFilter)) return false;
        }
      }

      // 2. Dropdown Resource Filter
      if (resourceFilter !== 'all' && s.resourceId !== resourceFilter) {
        return false;
      }

      // 3. Connection Filter
      if (
        connectionFilter !== 'all' &&
        s.sourceConnectionId !== connectionFilter &&
        s.connectionId !== connectionFilter
      ) {
        return false;
      }

      if (!matchesSignal(s, resourceIndex.byId.get(s.resourceId), match)) return false;

      // 5. Type Filter
      if (typeFilter !== 'all' && classifyType(s.dataType) !== typeFilter) {
        return false;
      }

      // 6. Quality Filter
      if (qualityFilter !== 'all') {
        const q = normalizeQuality(s.quality).toLowerCase();
        if (q !== qualityFilter) return false;
      }

      return true;
    });
  }, [
    orderedSignals,
    selectedFilter,
    resourceFilter,
    connectionFilter,
    searchTerm,
    typeFilter,
    qualityFilter,
    resourceIndex,
    resources,
  ]);

  const sortedSignals = useMemo(() => {
    if (!sortKey) return filteredSignals;
    return sortSignals(filteredSignals, resourceIndex.byId, sortKey, sortDir);
  }, [filteredSignals, sortKey, sortDir, resourceIndex]);

  // Bound rendering in both views. Filtering, export and trend selection still see the full catalog.
  const [fleetPage, setFleetPage] = useState(previous?.page ?? 0);
  const fleetPageSize = 100;
  const fleetPages = Math.max(1, Math.ceil(sortedSignals.length / fleetPageSize));
  const fleetCurrentPage = clampSignalPage(fleetPage, fleetPages);
  // Reset the page on a filter change, not on mount, Back or a live refresh.
  const filterKey = JSON.stringify([searchTerm, typeFilter, qualityFilter, selectedFilter,
    resourceFilter, connectionFilter, sortKey, sortDir, viewMode, factoryId]);
  const previousFilter = React.useRef(filterKey);
  useEffect(() => {
    if (previousFilter.current !== filterKey) setFleetPage(0);
    previousFilter.current = filterKey;
  }, [filterKey]);
  useEffect(() => {
    if (loadState === 'ready') setFleetPage(page => clampSignalPage(page, fleetPages));
  }, [fleetPages, loadState]);
  const pageStart = fleetCurrentPage * fleetPageSize;
  const displayedSignals = useMemo(
    () => sortedSignals.slice(pageStart, pageStart + fleetPageSize),
    [sortedSignals, pageStart],
  );

  // Reorder only future reads. Changing pages must not restart polling or the socket.
  useEffect(() => prioritizeLatest([
    ...(selectedSignal ? [selectedSignal.id] : []),
    ...trendSignals.map(s => s.id),
    ...displayedSignals.map(s => s.id),
  ]), [prioritizeLatest, displayedSignals, selectedSignal, trendSignals]);

  const toggleSort = (key: SortKey) => {
    if (sortKey !== key) {
      setSortKey(key);
      setSortDir('asc');
    } else if (sortDir === 'asc') {
      setSortDir('desc');
    } else {
      setSortKey(null); // third click: back to source order
    }
  };

  // Bulk Selection: Shift+click selects a range in the visible order; the header checkbox selects or
  // clears the current page and leaves other selections alone. Mirrored read-only
  // signals are never selectable (mutations belong to the origin Edge installation).
  const filteredEditableIds = useMemo(
    () => sortedSignals.filter((s) => !s.readOnly && canConfigure).map((s) => s.id),
    [sortedSignals, canConfigure],
  );
  const selectableVisibleIds = useMemo(
    () => displayedSignals.filter((s) => !s.readOnly && canConfigure).map((s) => s.id),
    [displayedSignals, canConfigure],
  );
  const selection = useRangeSelection(selectableVisibleIds, selectableSignalIds);
  const selectedIds = useMemo(() => Array.from(selection.selected), [selection.selected]);
  const visibleSelectionState = selection.stateOf(selectableVisibleIds);
  const hiddenSelected = selectedIds.length - selectableVisibleIds.filter((id) => selection.selected.has(id)).length;
  const setSelectedIds = (next: string[] | ((prev: string[]) => string[])) => {
    const list = typeof next === 'function' ? next(selectedIds) : next;
    selection.clear();
    selection.setMany(list, true);
  };

  const handleToggleSelectAll = () => {
    selection.setMany(selectableVisibleIds, visibleSelectionState !== 'all');
  };

  const handleToggleSelect = (id: string, shift = false) => {
    const target = signals.find((signal) => signal.id === id);
    if (!canConfigure || !target || target.readOnly) return;
    selection.toggle(id, shift);
  };

  // Bulk enable / disable / delete of the selected signals (POST /signals/bulk-action), confirmed with
  // the data models that use them.
  const [bulkAction, setBulkAction] = useState<'enable' | 'disable' | 'delete' | null>(null);
  const [bulkSeq, setBulkSeq] = useState(0);
  const bulkIdsRef = React.useRef<string[]>([]);
  bulkIdsRef.current = selectedIds;
  const [bulkUsage, retryBulkUsage] = useModelUsage(bulkAction && bulkAction !== 'enable' ? `bulk:${bulkSeq}` : null, () =>
    fetchSignalsUsage(bulkIdsRef.current),
  );
  const openBulk = (action: 'enable' | 'disable' | 'delete') => {
    setDialogError(null);
    setBulkSeq((n) => n + 1);
    setBulkAction(action);
  };
  const runBulk = async () => {
    const action = bulkAction;
    if (!action) return;
    const ids = selectedIds.filter((id) => signals.some((signal) => signal.id === id && !signal.readOnly));
    if (!ids.length) {
      setBulkAction(null);
      return;
    }
    try {
      const result = await api<{ affected?: number }>('/api/v1/signals/bulk-action', {
        method: 'POST',
        body: JSON.stringify({ signal_ids: ids, action, versions: Object.fromEntries(signals.filter(signal=>ids.includes(signal.id)).map(signal=>[signal.id,signal.version])) }),
      });
      setBulkAction(null);
      if (action === 'delete') {
        if (selectedSignalId && ids.includes(selectedSignalId)) setSelectedSignal(null);
        setTrendSignals((prev) => prev.filter((s) => !ids.includes(s.id)));
        selection.clear();
      }
      await refresh().catch((error) => console.warn('Refresh after the bulk action failed', error));
      notifyCatalogChanged('signals');
      const n = result?.affected ?? ids.length;
      showToast(`${n} signal${n === 1 ? '' : 's'} ${action === 'enable' ? 'enabled' : action === 'disable' ? 'disabled' : 'deleted'}`);
    } catch (error) {
      setDialogError(`Could not ${action} the selected signals: ${translateApiError(error)}`);
    }
  };

  // Never leave a retired or revoked source selected on an open comparison.
  useEffect(() => {
    if (loadState !== 'ready' || !trendSignals.length) return;
    const current = new Map(signals.map((signal) => [signal.id, signal]));
    const next = trendSignals.flatMap((signal) => {
      const live = current.get(signal.id);
      if (!live) return [];
      return [live.displayName !== signal.displayName || live.key !== signal.key || live.unit !== signal.unit ||
        live.resourcePath !== signal.resourcePath || live.originLabel !== signal.originLabel ? live : signal];
    });
    if (next.length !== trendSignals.length || next.some((item, i) => item !== trendSignals[i])) setTrendSignals(next);
  }, [loadState, signals, trendSignals]);

  // Trend Chart Toggle
  const handleToggleTrend = (sig: SignalItem) => {
    setTrendSignals((prev) => {
      const exists = prev.some((s) => s.id === sig.id);
      if (exists) return prev.filter((s) => s.id !== sig.id);
      if (prev.length >= 4) {
        showToast('Maximum 4 signals can be plotted on trend simultaneously');
        return prev;
      }
      return [...prev, sig];
    });
  };

  /** PATCH enabled; in-flight guarded so a double click sends one request (R3-DM-04). */
  const setEnabled = useSubmit(async (sig: SignalItem, nextEnabled: boolean): Promise<boolean> => {
    try {
      await api(`/api/v1/signals/${encodeURIComponent(sig.id)}`, {
        method: 'PATCH',
        body: JSON.stringify({ version: sig.version ?? 1, enabled: nextEnabled }),
      });
      await refresh().catch((error) => console.warn('Refresh after the signal update failed', error));
      notifyCatalogChanged('signals');
      showToast(`Signal ${sig.key || sig.name} ${nextEnabled ? 'enabled' : 'disabled'}`);
      return true;
    } catch (error) {
      await refresh().catch((refreshError) => console.warn('Refresh after a failed signal update failed', refreshError));
      const message = `Could not ${nextEnabled ? 'enable' : 'disable'} ${sig.key || sig.name}: ${translateApiError(error)}`;
      if (nextEnabled) showToast(message, 'error');
      else setDialogError(message);
      return false;
    }
  });

  const handleToggleEnabled = (sig: SignalItem) => {
    if (sig.enabled === false) {
      void setEnabled.run(sig, true);
      return;
    }
    setDialogError(null);
    setImpactSeq((n) => n + 1);
    setDisableTarget(sig);
  };

  const handleDisable = async () => {
    const sig = disableTarget;
    if (!sig) return;
    const ok = await setEnabled.run(sig, false);
    if (ok) setDisableTarget(null);
  };

  const handleDelete = async () => {
    const sig = deleteTarget;
    if (!sig) return;
    setDialogError(null);
    try {
      await api(`/api/v1/signals/${encodeURIComponent(sig.id)}?version=${sig.version ?? 0}`, { method: 'DELETE' });
      setDeleteTarget(null);
      if (selectedSignalId === sig.id) setSelectedSignal(null);
      setTrendSignals((prev) => prev.filter((s) => s.id !== sig.id));
      setSelectedIds((prev) => prev.filter((id) => id !== sig.id));
      await refresh().catch((error) => console.warn('Refresh after the signal delete failed', error));
      notifyCatalogChanged('signals');
      showToast(`Signal ${sig.key || sig.name} deleted`);
    } catch (error) {
      setDialogError(`Could not delete ${sig.key || sig.name}: ${translateApiError(error)}`);
    }
  };

  const usageModels = usage.status === 'ready' ? usage.models : [];
  const runningUsage = usageModels.filter((m) => m.status === 'RUNNING').length;

  const exportRows = useMemo(
    () => exportSelection(sortedSignals, selection.selected),
    [sortedSignals, selection.selected],
  );
  const handleExportCsv = () => {
    if (!exportRows.length) return;
    const blob = new Blob([signalCsv(exportRows, resourceIndex.byId)], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.setAttribute('href', url);
    link.setAttribute('download', `signals_${new Date().toISOString().slice(0, 10)}.csv`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  if (!access.canRead) return <p role="alert">Signal access is required.</p>;

  const resetSignalFilters = () => {
    setSelectedFilter('all');
    setSearchTerm('');
    setTypeFilter('all');
    setQualityFilter('all');
    const next = new URLSearchParams(searchParams);
    next.delete('connectionId');
    next.delete('resourceId');
    setSearchParams(next);
  };
  const emptySignals = (
    <div role="status" className="px-4 py-8 text-center text-fx-muted sm:py-12">
      <Search aria-hidden="true" className="mx-auto mb-2 h-8 w-8 text-slate-400" />
      <p className="text-[13px] font-semibold text-[#111B37]">
        {signals.length ? 'No signals found' : factoryId ? 'No signals in this factory' : 'No signals yet'}
      </p>
      <p className="mx-auto mt-1 max-w-sm text-[12px] leading-relaxed">
        {signals.length ? 'No signals match the current filters.'
          : factoryId ? 'Choose another factory or view all factories.'
          : canConfigure ? 'Use Add data to map a connection’s source fields to signals.'
          : !capabilities.can_collect_ot ? 'Signals appear when an Edge installation shares its catalog.'
          : 'No signals are available to this account.'}
      </p>
      {signals.length > 0 && <Button variant="outline" size="sm" className="mt-3" onClick={resetSignalFilters}>
        Reset filters
      </Button>}
    </div>
  );

  return (
    <div className="space-y-4">
      {/* Top Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-[20px] font-bold text-[#111B37]">Signals</h1>
          <p className="text-[13px] text-fx-muted">
            {loadState !== 'ready' && signals.length === 0
              ? 'Loading…'
              : filteredSignals.length === signals.length
                ? `${signals.length} signal${signals.length === 1 ? '' : 's'}`
                : `${filteredSignals.length} of ${signals.length} signals`}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {profile?.role === 'CENTER' && (
            <select aria-label="Factory scope" value={factoryId} className="min-w-0 max-w-full rounded-md border border-slate-200 px-3 py-2 text-[12px]" onChange={event => {
              setSelectedFilter('all');
              setSearchParams(changeFactory(searchParams, event.target.value));
            }}>
              {factoryId && !availablePlants.some(plant => plant.id === factoryId) &&
                <option value={factoryId} disabled>Factory unavailable</option>}
              {availablePlants.map(plant => <option key={plant.id || 'all'} value={plant.id}>{plant.name}</option>)}
            </select>
          )}
          {/* View Mode Toggle */}
          <div className="flex items-center bg-slate-100 p-0.5 rounded-lg border border-slate-200">
            <button
              onClick={() => setViewMode('table')}
              className={`flex items-center gap-1.5 px-3 py-1.5 text-[12px] font-semibold rounded-md transition ${
                viewMode === 'table'
                  ? 'bg-white text-[#111B37] shadow-xs'
                  : 'text-fx-muted hover:text-[#111B37]'
              }`}
            >
              <TableIcon className="w-3.5 h-3.5" />
              Table
            </button>
            <button
              onClick={() => setViewMode('live')}
              className={`flex items-center gap-1.5 px-3 py-1.5 text-[12px] font-semibold rounded-md transition ${
                viewMode === 'live'
                  ? 'bg-white text-[#111B37] shadow-xs'
                  : 'text-fx-muted hover:text-[#111B37]'
              }`}
            >
              <LayoutGrid className="w-3.5 h-3.5" />
              Live
            </button>
          </div>

          <Button variant="outline" size="sm" icon={<RefreshCw className="w-3.5 h-3.5" />} onClick={() => void refresh()}>
            Refresh
          </Button>

          {canConfigure && (
            <Button
              variant="primary"
              size="sm"
              onClick={() => {
                // R2-AD-02: open the wizard on the resource the catalog is filtered by.
                const target =
                  resourceFilter !== 'all'
                    ? resourceFilter
                    : selectedFilter !== 'all'
                      ? selectedFilter.replace(/^data:/, '')
                      : '';
                navigate(target ? `/collector/add-data?resourceId=${encodeURIComponent(target)}` : '/collector/add-data');
              }}
            >
              <Plus className="w-3.5 h-3.5 mr-1.5" />
              Add data
            </Button>
          )}
        </div>
      </div>

      {/* 2-Column Layout: Hierarchy Tree Filter on Left, Signals on Right */}
      <div className="flex flex-col lg:flex-row gap-4 items-start">
        {/* Left Column: Hierarchy Tree Filter */}
        <Card className="w-full lg:w-[290px] xl:w-[310px] shrink-0 p-3 border border-[#CBD5E1] bg-white space-y-2.5 lg:sticky lg:top-3 min-w-0">
          <div className="flex flex-wrap items-center justify-between gap-1.5 pb-2 border-b border-slate-100">
            <div className="flex items-center gap-1 text-xs font-bold text-[#0B2545]">
              <Layers className="w-3.5 h-3.5 text-[#134074]" />
              <span>Hierarchy</span>
            </div>
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={handleExpandAll}
                title="Expand All"
                className="px-1.5 py-0.5 rounded text-[10px] font-semibold text-slate-600 hover:text-slate-900 hover:bg-slate-200 transition-colors flex items-center gap-0.5"
              >
                <ChevronsDown className="w-3 h-3" />
                <span>Expand</span>
              </button>
              <button
                type="button"
                onClick={handleCollapseAll}
                title="Collapse All"
                className="px-1.5 py-0.5 rounded text-[10px] font-semibold text-slate-600 hover:text-slate-900 hover:bg-slate-200 transition-colors flex items-center gap-0.5"
              >
                <ChevronsUp className="w-3 h-3" />
                <span>Collapse</span>
              </button>
              <button
                type="button"
                onClick={() => setSelectedFilter('all')}
                className={`text-[11px] font-bold transition px-1.5 py-0.5 rounded ${
                  selectedFilter === 'all'
                    ? 'bg-[#0B2545] text-white'
                    : 'text-fx-muted hover:text-slate-800 bg-slate-100'
                }`}
              >
                {loadState !== 'ready' && signals.length === 0 ? 'All' : `All (${signals.length})`}
              </button>
            </div>
          </div>

          <div role="tree" aria-label="Filter signals by resource" className="max-h-[40vh] lg:max-h-none lg:h-[calc(100vh-260px)] lg:min-h-[550px] overflow-y-auto overflow-x-hidden pr-1">
            <div className="space-y-1">
            {(() => {
              // Build tree roots
              const map = new Map<string, any>();
              resources.forEach((r) => map.set(r.id, { resource: r, children: [] }));
              const roots: any[] = [];
              resources.forEach((r) => {
                const node = map.get(r.id);
                if (r.parentId && map.has(r.parentId)) {
                  map.get(r.parentId).children.push(node);
                } else if (node) {
                  roots.push(node);
                }
              });

              const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
              const sortTree = (nodes: any[]) => {
                nodes.sort((a, b) => collator.compare(a.resource.name || a.resource.code, b.resource.name || b.resource.code));
                nodes.forEach((n) => sortTree(n.children));
              };
              sortTree(roots);
              return roots.map((root) => (
                <CatalogTreeItem
                  key={root.resource.id}
                  node={root}
                  selectedFilter={selectedFilter}
                  onSelect={(filterKey) => setSelectedFilter(filterKey)}
                  expanded={expandedTreeNodes}
                  onToggle={toggleTreeNodeExpand}
                  rollupCounts={rollupCounts}
                  directCounts={directCounts}
                  edgeBranches={edgeBranches}
                />
              ));
            })()}
            </div>
          </div>
        </Card>

        {/* Right Column: Filter Bar & Signals Content */}
        <div className="flex-1 min-w-0 w-full space-y-3">
          {/* Active Hierarchy Filter Banner */}
          {selectedFilter !== 'all' && (
            <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 rounded-xl bg-blue-50/80 border border-blue-200 text-xs text-[#0B2545]">
              <div className="flex min-w-0 flex-wrap items-center gap-1.5 [overflow-wrap:anywhere]">
                <span className="font-bold">Filtered by:</span>
                <span className="font-semibold text-blue-900">
                  {selectedFilter.startsWith('data:')
                    ? `Signals bound directly to ${resources.find((r) => r.id === selectedFilter.replace('data:', ''))?.name || ''}`
                    : resources.find((r) => r.id === selectedFilter)?.name || selectedFilter}
                </span>
                <span className="text-[#64748B] tabular-nums">({filteredSignals.length} signals)</span>
              </div>
              <button
                type="button"
                onClick={() => setSelectedFilter('all')}
                className="text-[11px] font-bold text-blue-700 hover:underline"
              >
                Clear filter (Show all {signals.length})
              </button>
            </div>
          )}

          {/* Filter Bar */}
          <Card className="p-3 border border-[#CBD5E1] bg-white space-y-2.5">
            <div className="flex flex-col flex-wrap justify-between gap-3 lg:flex-row lg:items-center">
              {/* Search */}
              <div className="relative min-w-0 max-w-sm flex-1 lg:basis-48">
                <Search className="w-4 h-4 text-slate-400 absolute left-3 top-2.5" />
                <input
                  type="text"
                  aria-label="Search signals"
                  placeholder="Search signal, asset, Edge or connection…"
                  value={searchTerm}
                  onChange={(e) => setSearchTerm(e.target.value)}
                  className="w-full pl-9 pr-3 py-1.5 border border-slate-300 rounded text-[12px] focus:outline-none focus:border-blue-500"
                />
              </div>

              {/* Resource & Connection Pickers */}
              <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2">
                <select
                  aria-label="Filter by resource"
                  value={resourceFilter}
                  onChange={(e) => {
                    const next = new URLSearchParams(searchParams);
                    if (e.target.value === 'all') next.delete('resourceId');
                    else next.set('resourceId', e.target.value);
                    setSearchParams(next);
                  }}
                  className="min-w-0 max-w-full px-2.5 py-1.5 border border-slate-300 rounded text-[12px] bg-white text-[#111B37] focus-visible:ring-2 focus-visible:ring-blue-500"
                >
                  <option value="all">All Resources</option>
                  {resources.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.originLabel ? r.originLabel + " · " : ""}{r.name} ({r.type})
                    </option>
                  ))}
                </select>

                <select
                  aria-label="Filter by connection"
                  value={connectionFilter}
                  onChange={(e) => {
                    const next = new URLSearchParams(searchParams);
                    if (e.target.value === 'all') next.delete('connectionId');
                    else next.set('connectionId', e.target.value);
                    setSearchParams(next);
                  }}
                  className="min-w-0 max-w-full px-2.5 py-1.5 border border-slate-300 rounded text-[12px] bg-white text-[#111B37] focus-visible:ring-2 focus-visible:ring-blue-500"
                >
                  <option value="all">All Connections</option>
                  {connections.map((c) => <option key={c.id} value={c.id}>{c.originLabel ? c.originLabel + " · " : ""}{c.name} ({PROTOCOL_LABEL[c.protocol]})</option>)}
                </select>

                <Button variant="outline" size="sm" disabled={!exportRows.length}
                  title={selectedIds.length ? 'Export selected signals matching the filters on all pages' : 'Export all results in the current sort order'}
                  onClick={handleExportCsv} className="h-8 text-[11px]">
                  <Download className="w-3 h-3 mr-1" />
                  Export CSV ({exportRows.length})
                </Button>
              </div>
            </div>

            {/* Filter Pills: Type & Quality */}
            <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-100 text-[12px]">
              {/* Data Type Pills */}
              <div className="flex flex-wrap items-center gap-1">
                <span className="text-fx-muted mr-1 text-[11px] font-semibold uppercase">Type:</span>
                {(['all', 'number', 'integer', 'boolean', 'text'] as const).map((t) => (
                  <button
                    key={t}
                    onClick={() => setTypeFilter(t)}
                    className={`px-2 py-0.5 rounded text-[11px] font-medium capitalize transition ${
                      typeFilter === t
                        ? 'bg-blue-50 text-blue-700 border border-blue-200 font-bold'
                        : 'text-fx-muted hover:text-[#111B37]'
                    }`}
                  >
                    {t}
                  </button>
                ))}
              </div>

              {/* Quality Pills */}
              <div className="flex flex-wrap items-center gap-1">
                <span className="text-fx-muted mr-1 text-[11px] font-semibold uppercase">Quality:</span>
                {(['all', 'good', 'uncertain', 'bad', 'stale', 'paused', 'no_data', 'disabled'] as const).map((q) => (
                  <button
                    key={q}
                    onClick={() => setQualityFilter(q)}
                    className={`px-2 py-0.5 rounded text-[11px] font-medium capitalize transition ${
                      qualityFilter === q
                        ? 'bg-slate-800 text-white font-bold'
                        : 'text-fx-muted hover:text-[#111B37]'
                    }`}
                  >
                    {q === 'no_data' ? 'no data' : q}
                  </button>
                ))}
              </div>
            </div>
          </Card>

          {loadState === 'ready' && fleetPages > 1 && (
            <nav aria-label="Signal pages" className="flex flex-wrap items-center justify-between gap-2 px-1 text-xs text-slate-600">
              <span>{pageStart + 1}–{pageStart + displayedSignals.length} of {sortedSignals.length} signals</span>
              <div className="flex items-center gap-2">
                <Button size="sm" variant="outline" disabled={fleetCurrentPage === 0} onClick={() => setFleetPage(fleetCurrentPage - 1)}>Previous</Button>
                <label>
                  Page{' '}
                  <select
                    aria-label="Signal page"
                    className="rounded border border-slate-300 bg-white px-2 py-1"
                    value={fleetCurrentPage}
                    onChange={(event) => setFleetPage(Number(event.target.value))}
                  >
                    {Array.from({ length: fleetPages }, (_, page) => <option key={page} value={page}>{page + 1}</option>)}
                  </select>
                  {' '}of {fleetPages}
                </label>
                <Button size="sm" variant="outline" disabled={fleetCurrentPage + 1 === fleetPages} onClick={() => setFleetPage(fleetCurrentPage + 1)}>Next</Button>
              </div>
            </nav>
          )}

          {/* Bulk actions for the selected signals */}
          {canConfigure && selectedIds.length > 0 && (
            <div role="toolbar" aria-label="Selected signals" className="flex flex-wrap items-center gap-2 px-3 py-2 rounded-xl border border-blue-200 bg-blue-50/70 text-[12px] text-[#0B2545]">
              <span className="font-bold">
                {selectedIds.length} selected
                {hiddenSelected > 0 && <span className="font-normal text-fx-muted"> ({hiddenSelected} outside this page)</span>}
              </span>
              {visibleSelectionState !== 'all' && selectableVisibleIds.length > 0 && (
                <Button variant="ghost" size="sm" onClick={() => selection.setMany(selectableVisibleIds, true)}>
                  Select {selectableVisibleIds.length} on this page
                </Button>
              )}
              {fleetPages > 1 && visibleSelectionState === 'all' && selection.stateOf(filteredEditableIds) !== 'all' && (
                <Button variant="ghost" size="sm" onClick={() => selection.setMany(filteredEditableIds, true)}>
                  Select all {filteredEditableIds.length} matching across pages
                </Button>
              )}
              <Button variant="outline" size="sm" onClick={() => openBulk('enable')}>
                Enable
              </Button>
              <Button variant="outline" size="sm" onClick={() => openBulk('disable')}>
                Disable…
              </Button>
              {access.canDelete && <Button variant="danger" size="sm" onClick={() => openBulk('delete')}>
                <Trash2 className="w-3.5 h-3.5" /> Delete…
              </Button>}
              <Button variant="outline" size="sm" onClick={() => setBulkPropertiesOpen(true)}>
                <Pencil className="w-3.5 h-3.5" /> Edit properties…
              </Button>
              <Button variant="outline" size="sm" onClick={() => setBulkAddressOpen(true)}>
                <Pencil className="w-3.5 h-3.5" /> Edit source address…
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setSelectedIds([])}>
                <X className="w-3.5 h-3.5" /> Clear selection
              </Button>
            </div>
          )}

          {/* VIEW: LIVE CARDS */}
          {viewMode === 'live' && loadState !== 'ready' && (
            <Card className="border border-[#CBD5E1] bg-white">
              <LoadStateNotice subject="the signals" />
            </Card>
          )}
          {viewMode === 'live' && loadState === 'ready' && (
            <div className="space-y-4">
              {trendSignals.length > 0 && (
                <TrendChart
                  key={trendSignals.map((s) => s.id).join(',')}
                  selectedSignals={trendSignals}
                  timeframe={timeframe}
                  onTimeframeChange={setTimeframe}
                  onRemove={handleToggleTrend}
                  onClear={() => setTrendSignals([])}
                />
              )}

              <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,17rem),1fr))] gap-3">
                {filteredSignals.length === 0 && <Card className="col-span-full">{emptySignals}</Card>}
                {displayedSignals.map((sig) => {
                  const res = resourceIndex.byId.get(sig.resourceId);
                  const isSelectedForTrend = trendSignals.some((s) => s.id === sig.id);
                  const formattedVal = formatCurrentSignalValue(sig.value, sig.quality, sig.enabled !== false);

                  return (
                    <div
                      key={sig.id}
                      onClick={() => setSelectedSignal(sig)}
                      className={`p-3.5 rounded-xl border bg-white cursor-pointer transition hover:shadow-sm ${
                        isSelectedForTrend
                          ? 'border-blue-500 ring-2 ring-blue-100'
                          : 'border-[#CBD5E1] hover:border-slate-400'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="truncate font-mono text-[13px] font-bold text-[#0B2545]" title={sig.key || sig.tag || sig.name}>
                            {sig.key || sig.tag || sig.name}
                          </div>
                          <div className="truncate text-[12px] text-fx-muted" title={res?.name || sig.resourcePath || undefined}>
                            {res?.name || sig.resourcePath || '—'}
                          </div>
                          {sig.originLabel && (
                            <div className="mt-1 flex flex-wrap items-center gap-1">
                              <span className="min-w-0 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold text-slate-600 [overflow-wrap:anywhere]">
                                Edge: {sig.originLabel}
                              </span>
                              {sig.linkStatus && (
                                <span
                                  className={`inline-block px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                                    sig.linkStatus === 'ONLINE'
                                      ? 'bg-emerald-50 text-emerald-700'
                                      : sig.linkStatus === 'OFFLINE'
                                        ? 'bg-slate-100 text-slate-600'
                                        : 'bg-amber-50 text-amber-700'
                                  }`}
                                >
                                  {sig.linkStatus}
                                </span>
                              )}
                            </div>
                          )}
                        </div>
                        <button
                          onClick={(e) => {
                            e.stopPropagation();
                            handleToggleTrend(sig);
                          }}
                          className={`shrink-0 p-1 rounded text-[11px] font-semibold transition ${
                            isSelectedForTrend
                              ? 'bg-blue-600 text-white'
                              : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                          }`}
                          aria-pressed={isSelectedForTrend}
                          aria-label={`${isSelectedForTrend ? 'Remove from' : 'Add to'} trend · ${[sig.originLabel, res?.name, sig.key].filter(Boolean).join(' · ')}`}
                          title={isSelectedForTrend ? 'Remove from trend chart' : 'Plot on trend chart'}
                        >
                          Trend
                        </button>
                      </div>

                      <div className="mt-2.5">
                        <div
                          className={`text-[22px] font-bold tabular-nums truncate ${isDimmedValue(sig.quality, sig.freshness) ? 'text-slate-400' : 'text-[#0B2545]'}`}
                        >
                          <SignalReading text={formattedVal} unit={sig.unit} traceEvent={sig.traceEvent} />
                        </div>
                        <DelayNote sig={sig} />
                      </div>

                      <div className="mt-2.5 flex flex-wrap items-center justify-between gap-1 border-t border-slate-100 pt-2 text-[11px]">
                        <StatusBadge status={sig.quality || 'NO_DATA'} />
                        <span
                          className="text-fx-muted tabular-nums text-[12px] text-right"
                          title={`Last read ${formatTimestamp(sig.lastAcquiredAt || sig.receivedTime || sig.lastUpdated)} · Last change ${formatTimestamp(sig.lastValueChangedAt)}`}
                        >
                          read {timeAgo(sig.lastAcquiredAt || sig.receivedTime || sig.lastUpdated)}
                          {sig.lastValueChangedAt ? ` · changed ${timeAgo(sig.lastValueChangedAt)}` : ''}
                        </span>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* VIEW: TABLE */}
          {viewMode === 'table' && (
            <Card className="border border-[#CBD5E1] bg-white overflow-hidden">
              {loadState !== 'ready' ? (
                <LoadStateNotice subject="the signals" />
              ) : filteredSignals.length === 0 ? (
                emptySignals
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[1040px] text-left text-[12px]">
                    <thead className="bg-[#F8FAFC] border-b border-[#CBD5E1] text-fx-muted font-semibold uppercase text-[12px] tracking-wide">
                      <tr>
                        {canConfigure && (
                          <th className="py-2.5 px-3 w-8">
                            <input
                              type="checkbox"
                              ref={indeterminateRef(visibleSelectionState === 'some')}
                              checked={visibleSelectionState === 'all'}
                              disabled={selectableVisibleIds.length === 0}
                              onChange={handleToggleSelectAll}
                              aria-label={`Select all ${selectableVisibleIds.length} shown editable signals`}
                              title="Select editable signals on this page only. Shift+click a row checkbox to select a range."
                              className="rounded border-slate-300 text-blue-600 focus:ring-0 disabled:opacity-40"
                            />
                          </th>
                        )}
                        <SortHeader label="Signal Variable" column="signal" sortKey={sortKey} sortDir={sortDir} onSort={toggleSort} />
                        <SortHeader label="Resource" column="resource" sortKey={sortKey} sortDir={sortDir} onSort={toggleSort} />
                        <SortHeader label="Value" column="value" sortKey={sortKey} sortDir={sortDir} onSort={toggleSort} />
                        <th className="py-2.5 px-3">Trend 15 min</th>
                        <SortHeader label="Quality" column="quality" sortKey={sortKey} sortDir={sortDir} onSort={toggleSort} />
                        <SortHeader label="Last read" column="read" sortKey={sortKey} sortDir={sortDir} onSort={toggleSort} align="right" />
                        <SortHeader label="Last change" column="change" sortKey={sortKey} sortDir={sortDir} onSort={toggleSort} align="right" />
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {displayedSignals.map((sig) => {
                        const res = resourceIndex.byId.get(sig.resourceId);
                        const isChecked = selection.isSelected(sig.id);
                        const selectDisabled = Boolean(sig.readOnly) || !canConfigure;
                        const formattedVal = formatCurrentSignalValue(sig.value, sig.quality, sig.enabled !== false);

                        return (
                          <tr
                            key={sig.id}
                            onClick={(e) => {
                              if (e.shiftKey && !selectDisabled) {
                                e.preventDefault();
                                handleToggleSelect(sig.id, true);
                                return;
                              }
                              setSelectedSignal(sig);
                            }}
                            className={`hover:bg-slate-50 cursor-pointer transition ${
                              isChecked ? 'bg-blue-50/30' : ''
                            }`}
                          >
                            {canConfigure && (
                              <td
                                className="py-2.5 px-3 w-8"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  // A click on the cell padding acts like a click on the checkbox.
                                  if (!selectDisabled && e.target === e.currentTarget) handleToggleSelect(sig.id, e.shiftKey);
                                }}
                              >
                                <input
                                  type="checkbox"
                                  checked={isChecked}
                                  disabled={selectDisabled}
                                  title={selectDisabled ? 'Mirrored Edge signals are read-only on Center' : undefined}
                                  // Toggled in onClick so Shift (range) is known; Space fires a click too.
                                  onChange={() => undefined}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    if (!selectDisabled) handleToggleSelect(sig.id, e.shiftKey);
                                  }}
                                  aria-label={`Select ${sig.key || sig.name}`}
                                  className="rounded border-slate-300 text-blue-600 focus:ring-0 disabled:opacity-40"
                                />
                              </td>
                            )}
                            {/* Strict variable naming: s.key in font-mono */}
                            <td className="py-2.5 px-3">
                              <div className="font-mono font-bold text-xs text-[#0B2545] flex items-center gap-1.5">
                                <span>{sig.key || sig.tag || sig.name}</span>
                                {sig.originLabel && (
                                  <span
                                    className="px-1.5 py-0.5 rounded bg-slate-100 text-[10px] font-sans font-semibold text-slate-600"
                                    title={sig.originInstallationId ? `Origin installation ${sig.originInstallationId}` : undefined}
                                  >
                                    Edge: {sig.originLabel}
                                  </span>
                                )}
                                {sig.mirrored && sig.linkStatus && (
                                  <span
                                    className={`px-1.5 py-0.5 rounded text-[10px] font-sans font-semibold ${
                                      sig.linkStatus === 'ONLINE'
                                        ? 'bg-emerald-50 text-emerald-700'
                                        : sig.linkStatus === 'OFFLINE'
                                          ? 'bg-slate-100 text-slate-600'
                                          : 'bg-amber-50 text-amber-700'
                                    }`}
                                  >
                                    {sig.linkStatus}
                                  </span>
                                )}
                              </div>
                              {sig.displayName && sig.displayName !== (sig.key || sig.tag) && (
                                <div className="text-[12px] text-fx-muted truncate max-w-[160px]" title={sig.displayName}>
                                  {sig.displayName}
                                </div>
                              )}
                            </td>
                            <td className="py-2.5 px-3 text-fx-muted text-[12px] max-w-[220px] truncate" title={res?.name || sig.resourcePath}>
                              {res?.name || sig.resourcePath || '—'}
                            </td>
                            <td
                              className={`py-2.5 px-3 font-bold text-[13px] tabular-nums ${isDimmedValue(sig.quality, sig.freshness) ? 'text-slate-400' : 'text-[#0B2545]'}`}
                            >
                              <SignalReading text={formattedVal} unit={sig.unit} traceEvent={sig.traceEvent} />
                              <DelayNote sig={sig} />
                            </td>
                            <td className="py-2.5 px-3">
                              {classifyType(sig.data_type || sig.dataType) === 'text' || classifyType(sig.data_type || sig.dataType) === 'boolean' ? (
                                <span className="text-fx-muted text-[11px]">—</span>
                              ) : (
                                <SignalSparkline signalId={sig.id} quality={sig.quality || 'NO_DATA'} />
                              )}
                            </td>
                            <td className="py-2.5 px-3">
                              <StatusBadge status={sig.quality || 'NO_DATA'} />
                            </td>
                            <td
                              className="py-2.5 px-3 text-right text-fx-muted tabular-nums text-[12px] whitespace-nowrap"
                              title={formatTimestamp(sig.lastAcquiredAt || sig.receivedTime || sig.lastUpdated)}
                            >
                              {timeAgo(sig.lastAcquiredAt || sig.receivedTime || sig.lastUpdated)}
                            </td>
                            <td
                              className="py-2.5 px-3 text-right text-fx-muted tabular-nums text-[12px] whitespace-nowrap"
                              title={formatTimestamp(sig.lastValueChangedAt)}
                            >
                              {sig.lastValueChangedAt ? timeAgo(sig.lastValueChangedAt) : '—'}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          )}
        </div>
      </div>

      {/* Inspector Drawer */}
      <SignalInspector
        signal={selectedSignal}
        isOpen={Boolean(selectedSignal)}
        resourceName={resources.find((r) => r.id === selectedSignal?.resourceId)?.name}
        connectionName={selectedSignal?.sourceConnectionName || connections.find((c) => c.id === selectedSignal?.sourceConnectionId)?.name}
        edgeName={selectedSignal?.originLabel || selectedSignal?.edgeName}
        onClose={() => setSelectedSignal(null)}
        onOpenHistorian={(sig) => {
          if (session) rememberCatalog(session, {
            key: location.key, search: searchTerm, kind: typeFilter, quality: qualityFilter, tree: selectedFilter,
            sortKey, sortDir, page: fleetCurrentPage,
          });
          navigate(historianLinkForSignal(sig.id));
        }}
        onEdit={!canConfigure || selectedSignal?.readOnly ? undefined : (sig) => setEditTarget(sig)}
        onToggleEnabled={!canConfigure || selectedSignal?.readOnly ? undefined : handleToggleEnabled}
        togglePending={setEnabled.pending}
        onDelete={
          !canConfigure || selectedSignal?.readOnly || !access.canDelete
            ? undefined
            : (sig) => {
                setDialogError(null);
                setImpactSeq((n) => n + 1);
                setDeleteTarget(sig);
              }
        }
      />

      {/* Signal Edit / Reassign Dialog */}
      {canConfigure && editTarget && (
        <SignalEditDialog
          signal={editTarget}
          isOpen={Boolean(editTarget)}
          onClose={() => setEditTarget(null)}
          onSaved={() => {
            setEditTarget(null);
            void refresh();
            notifyCatalogChanged('signals');
          }}
        />
      )}

      <BulkPropertiesDialog
        isOpen={canConfigure && bulkPropertiesOpen}
        signals={signals.filter((s) => selectedIds.includes(s.id))}
        onClose={() => setBulkPropertiesOpen(false)}
        onApplied={(updated, unchanged) => {
          void refresh().catch((error) => console.warn('Refresh after the property change failed', error));
          notifyCatalogChanged('signals');
          showToast(`Properties updated on ${updated} signal${updated === 1 ? '' : 's'}${unchanged ? `; ${unchanged} already had these values` : ''}.`);
        }}
      />

      <BulkAddressDialog
        isOpen={canConfigure && bulkAddressOpen}
        signals={signals.filter((s) => selectedIds.includes(s.id))}
        resources={resources}
        onClose={() => setBulkAddressOpen(false)}
        onApplied={(updated, unchanged) => {
          void refresh().catch((error) => console.warn('Refresh after the address change failed', error));
          notifyCatalogChanged('signals');
          showToast(`Source address updated on ${updated} signal${updated === 1 ? '' : 's'}${unchanged ? `; ${unchanged} unchanged` : ''}. The collector receives the new configuration.`);
        }}
      />

      <ConfirmDialog
        isOpen={canConfigure && Boolean(disableTarget)}
        title={`Disable signal "${disableTarget?.key || disableTarget?.name || ''}"?`}
        message="Collection of this signal stops until you enable it again. Its history stays in storage."
        confirmText="Disable signal"
        busyLabel="Disabling…"
        cancelText="Cancel"
        variant="warning"
        wide
        confirmDisabled={usage.status === 'loading'}
        error={dialogError}
        onConfirm={handleDisable}
        onCancel={() => setDisableTarget(null)}
      >
        {impactTarget && <InspectAction signalId={impactTarget.id}/>}
        <ModelUsageList
          state={usage}
          onRetry={retryUsage}
          onNavigate={() => setDisableTarget(null)}
          heading={(count) =>
            `Used in ${count} data model${count === 1 ? '' : 's'}. ${
              runningUsage
                ? 'Running data models keep sampling, but fields mapped to this signal output null until it is enabled again.'
                : 'This field stops receiving new values and is marked "Signal disabled".'
            }`
          }
        />
      </ConfirmDialog>

      <ConfirmDialog
        isOpen={access.canDelete && Boolean(deleteTarget)}
        title={`Delete signal "${deleteTarget?.key || deleteTarget?.name || ''}"?`}
        message="Permanently deletes the signal only if it has no retained dependencies. Stored history is preserved."
        confirmText="Delete signal"
        busyLabel="Deleting…"
        cancelText="Cancel"
        variant="danger"
        wide
        confirmDisabled={usage.status !== 'ready' || usage.models.length > 0}
        error={dialogError}
        onConfirm={handleDelete}
        onCancel={() => setDeleteTarget(null)}
      >
        {impactTarget && <InspectAction signalId={impactTarget.id}/>}
        <ModelUsageList
          state={usage}
          onRetry={retryUsage}
          onNavigate={() => setDeleteTarget(null)}
          heading={(count) =>
            `Used in ${count} data model${count === 1 ? '' : 's'}. Remove these dependencies before deleting.`
          }
        />
      </ConfirmDialog>

      <ConfirmDialog
        isOpen={canConfigure && Boolean(bulkAction) && (bulkAction !== 'delete' || access.canDelete)}
        title={`${bulkAction === 'enable' ? 'Enable' : bulkAction === 'disable' ? 'Disable' : 'Delete'} ${selectedIds.length} signal${selectedIds.length === 1 ? '' : 's'}?`}
        message={
          bulkAction === 'enable'
            ? 'Collection starts again for the selected signals. The collector receives the new configuration.'
            : bulkAction === 'disable'
              ? 'Collection of the selected signals stops until you enable them again. Their history stays in storage.'
              : 'Permanently deletes the selected signals only if all are free of dependencies. Stored history is preserved.'
        }
        confirmText={bulkAction === 'enable' ? 'Enable signals' : bulkAction === 'disable' ? 'Disable signals' : 'Delete signals'}
        busyLabel={bulkAction === 'enable' ? 'Enabling…' : bulkAction === 'disable' ? 'Disabling…' : 'Deleting…'}
        variant={bulkAction === 'delete' ? 'danger' : bulkAction === 'disable' ? 'warning' : 'primary'}
        wide
        confirmDisabled={bulkAction === 'delete' ? bulkUsage.status !== 'ready' || bulkUsage.models.length > 0 : bulkAction !== 'enable' && bulkUsage.status === 'loading'}
        error={dialogError}
        onConfirm={runBulk}
        onCancel={() => setBulkAction(null)}
      >
        {bulkAction && bulkAction !== 'enable' && (
          <ModelUsageList
            state={bulkUsage}
            onRetry={retryBulkUsage}
            onNavigate={() => setBulkAction(null)}
            heading={(count) =>
              `Used in ${count} data model${count === 1 ? '' : 's'}: ${
                bulkAction === 'delete' ? 'remove these dependencies before deleting.' : 'their fields stop receiving new values ("Signal disabled").'
              }`
            }
          />
        )}
      </ConfirmDialog>

      <ActionToast toast={toast} onDismiss={dismissToast} />
    </div>
  );
};

const SortHeader: React.FC<{
  label: string;
  column: SortKey;
  sortKey: SortKey | null;
  sortDir: 'asc' | 'desc';
  onSort: (key: SortKey) => void;
  align?: 'right';
}> = ({ label, column, sortKey, sortDir, onSort, align }) => {
  const active = sortKey === column;
  return (
    <th
      className={`py-2.5 px-3 ${align === 'right' ? 'text-right' : ''}`}
      aria-sort={active ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none'}
    >
      <button
        type="button"
        onClick={() => onSort(column)}
        className={`inline-flex items-center gap-1 uppercase tracking-wider font-semibold hover:text-[#0B2545] ${active ? 'text-[#0B2545]' : ''}`}
        title={active ? `Sorted ${sortDir === 'asc' ? 'ascending' : 'descending'}; click to change` : `Sort by ${label}`}
      >
        {label}
        <span aria-hidden className="text-[9px]">{active ? (sortDir === 'asc' ? '▲' : '▼') : '↕'}</span>
      </button>
    </th>
  );
};

/** "Delayed 34 s": the value is current at the source but late in the pipeline (kept visible). */
// Keep the full precision provided by the source in both the live grid and table.
const SignalReading: React.FC<{ text: string; unit?: string | null; traceEvent?: string }> = ({ text, unit, traceEvent }) => {
  const ref = React.useRef<HTMLSpanElement>(null);
  React.useLayoutEffect(() => {
    if (!traceEvent || !ref.current) return;
    const rect = ref.current.getBoundingClientRect();
    const visible = document.visibilityState === 'visible' && rect.width > 0 && rect.height > 0 &&
      rect.bottom > 0 && rect.right > 0 && rect.top < window.innerHeight && rect.left < window.innerWidth;
    traceDom(traceEvent, visible);
  }, [traceEvent, text, unit]);
  return <span ref={ref} title={unit && text !== '—' ? `${text} ${unit}` : text}>
    {text}
    {unit && text !== '—' && <span className="ml-1 text-[0.85em] font-medium">{unit}</span>}
  </span>;
};

const DelayNote: React.FC<{ sig: SignalItem }> = ({ sig }) => {
  const label = delayLabel(sig.freshness, sig.lastAcquiredAt || sig.receivedTime, sig.deliveryLagMs);
  if (!label) return null;
  return (
    <div className="text-[12px] font-semibold text-amber-800 font-sans" title={DELAYED_HINT}>
      {label}
    </div>
  );
};
