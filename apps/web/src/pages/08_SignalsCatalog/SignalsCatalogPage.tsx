import React, { useEffect, useState, useMemo, useCallback } from 'react';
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
  BarChart2,
  Pencil,
  X,
} from 'lucide-react';
import { useSearchParams, useNavigate } from 'react-router-dom';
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
              : 'bg-slate-100 text-slate-500'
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
  const { signals, resources, connections, refresh, loadState, currentPlant, availablePlants, setCurrentPlant } = useApp();
  const { capabilities, profile } = useInstallation();
  const edgeBranches = useMemo(() => edgeBranchPresentation(resources, profile?.role === 'CENTER'), [resources, profile?.role]);
  const isReadOnlyCenter = !capabilities.can_collect_ot;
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
  const [searchTerm, setSearchTerm] = useState('');
  const [typeFilter, setTypeFilter] = useState<'all' | 'number' | 'integer' | 'boolean' | 'text'>('all');
  const [qualityFilter, setQualityFilter] = useState<'all' | 'good' | 'uncertain' | 'bad' | 'stale' | 'paused' | 'no_data' | 'disabled'>('all');
  const [selectedFilter, setSelectedFilter] = useState<string>('all');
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
    () => (isReadOnlyCenter ? [] : signals.filter((s) => !s.readOnly).map((s) => s.id)),
    [signals, isReadOnlyCenter],
  );
  const [trendSignals, setTrendSignals] = useState<SignalItem[]>([]);
  // R1-39: sortable table columns (null = source order, the default).
  const [sortKey, setSortKey] = useState<SortKey | null>(null);
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('asc');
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

  // Subtree resolver for hierarchy filtering
  const getResourceSubtree = useCallback(
    (rootId: string) => {
      const resSet = new Set<string>([rootId]);
      const queue = [rootId];
      while (queue.length > 0) {
        const parentId = queue.shift()!;
        for (const r of resources) {
          if (r.parentId === parentId && !resSet.has(r.id)) {
            resSet.add(r.id);
            queue.push(r.id);
          }
        }
      }
      return resSet;
    },
    [resources]
  );

  // Counts: Direct signals and Rollup subtree signals
  const { directCounts, rollupCounts } = useMemo(() => {
    const direct = new Map<string, number>();
    signals.forEach((s) => {
      if (s.resourceId) direct.set(s.resourceId, (direct.get(s.resourceId) || 0) + 1);
    });

    const rollup = new Map<string, number>();
    resources.forEach((r) => {
      let count = 0;
      const sub = getResourceSubtree(r.id);
      sub.forEach((id) => {
        count += direct.get(id) || 0;
      });
      rollup.set(r.id, count);
    });

    return { directCounts: direct, rollupCounts: rollup };
  }, [resources, signals, getResourceSubtree]);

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
    return orderedSignals.filter((s) => {
      // 1. Hierarchy Tree Filter
      if (selectedFilter !== 'all') {
        if (selectedFilter.startsWith('data:')) {
          const targetResId = selectedFilter.replace('data:', '');
          if (s.resourceId !== targetResId) return false;
        } else {
          const subtree = getResourceSubtree(selectedFilter);
          if (!subtree.has(s.resourceId)) return false;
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

      // 4. Search Query (matches key, displayName, or tag)
      if (searchTerm.trim()) {
        const q = searchTerm.toLowerCase();
        const matchesKey = (s.key || '').toLowerCase().includes(q);
        const matchesTag = (s.tag || '').toLowerCase().includes(q);
        const matchesDisplay = (s.displayName || s.name || '').toLowerCase().includes(q);
        if (!matchesKey && !matchesTag && !matchesDisplay) return false;
      }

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
    getResourceSubtree,
  ]);

  const sortedSignals = useMemo(() => {
    if (!sortKey) return filteredSignals;
    const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
    const resName = new Map(resources.map((r) => [r.id, r.name || r.code || '']));
    const keyOf = (sig: SignalItem): string | number => {
      switch (sortKey) {
        case 'signal':
          return sig.key || sig.tag || sig.name || '';
        case 'resource':
          return resName.get(sig.resourceId) || sig.resourcePath || '';
        case 'value':
          return typeof sig.value === 'number' ? sig.value : String(sig.value ?? '');
        case 'quality':
          return QUALITY_ORDER.indexOf(normalizeQuality(sig.quality));
        case 'read':
          return Date.parse(sig.lastAcquiredAt || sig.receivedTime || sig.lastUpdated || '') || 0;
        case 'change':
          return Date.parse(sig.lastValueChangedAt || sig.sourceTime || '') || 0;
        default:
          return '';
      }
    };
    const factor = sortDir === 'asc' ? 1 : -1;
    return [...filteredSignals].sort((a, b) => {
      const ka = keyOf(a);
      const kb = keyOf(b);
      const cmp = typeof ka === 'number' && typeof kb === 'number' ? ka - kb : collator.compare(String(ka), String(kb));
      return cmp * factor;
    });
  }, [filteredSignals, sortKey, sortDir, resources]);

  // Bound rendering in both views. Filtering, export and trend selection still see the full catalog.
  const [fleetPage, setFleetPage] = useState(0);
  const fleetPageSize = 100;
  const fleetPages = Math.max(1, Math.ceil(sortedSignals.length / fleetPageSize));
  const fleetCurrentPage = Math.min(fleetPage, fleetPages - 1);
  useEffect(() => setFleetPage(0), [searchTerm, typeFilter, qualityFilter, selectedFilter, resourceFilter, connectionFilter, sortKey, sortDir, viewMode, currentPlant]);
  const pageStart = fleetCurrentPage * fleetPageSize;
  const displayedSignals = useMemo(
    () => sortedSignals.slice(pageStart, pageStart + fleetPageSize),
    [sortedSignals, pageStart],
  );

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
    () => sortedSignals.filter((s) => !s.readOnly && !isReadOnlyCenter).map((s) => s.id),
    [sortedSignals, isReadOnlyCenter],
  );
  const selectableVisibleIds = useMemo(
    () => displayedSignals.filter((s) => !s.readOnly && !isReadOnlyCenter).map((s) => s.id),
    [displayedSignals, isReadOnlyCenter],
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
    if (isReadOnlyCenter || !target || target.readOnly) return;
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

  const handleExportCsv = () => {
    const listToExport =
      selectedIds.length > 0
        ? filteredSignals.filter((s) => selectedIds.includes(s.id))
        : filteredSignals;
    // Quote every cell; neutralise spreadsheet formulas (=, +, -, @, tab, CR) like the Center CSV export.
    const cell = (value: unknown) => {
      let text = value === null || value === undefined ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value);
      if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`;
      return `"${text.replace(/"/g, '""')}"`;
    };
    const rows = [
      ['signal_key', 'display_name', 'resource', 'value', 'unit', 'quality', 'last_read', 'last_change'],
      ...listToExport.map((s) => {
        const res = resources.find((r) => r.id === s.resourceId);
        return [
          s.key || s.tag || '',
          s.displayName || s.name || '',
          res?.name || s.resourcePath || '',
          s.value,
          s.unit || '',
          normalizeQuality(s.quality),
          s.lastAcquiredAt || s.receivedTime || s.lastUpdated || '',
          s.lastValueChangedAt || s.sourceTime || '',
        ].map(cell);
      }),
    ];
    const blob = new Blob([rows.map((e) => e.join(',')).join('\n')], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.setAttribute('href', url);
    link.setAttribute('download', `signals_${new Date().toISOString().slice(0, 10)}.csv`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  return (
    <div className="space-y-4">
      {/* Top Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-[20px] font-bold text-[#111B37]">Signals</h1>
          <p className="text-[13px] text-[#657794]">
            {loadState !== 'ready' && signals.length === 0
              ? 'Loading…'
              : filteredSignals.length === signals.length
                ? `${signals.length} signal${signals.length === 1 ? '' : 's'}`
                : `${filteredSignals.length} of ${signals.length} signals`}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {profile?.role === 'CENTER' && (
            <select aria-label="Factory scope" value={currentPlant.id} className="rounded-md border border-slate-200 px-3 py-2 text-[12px]" onChange={event => {
              const scope = availablePlants.find(plant => plant.id === event.target.value);
              if (scope) { setCurrentPlant(scope); setSelectedFilter('all'); const params = new URLSearchParams(searchParams); params.delete('resourceId'); params.delete('connectionId'); params.delete('signalId'); setSearchParams(params); }
            }}>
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
                  : 'text-[#657794] hover:text-[#111B37]'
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
                  : 'text-[#657794] hover:text-[#111B37]'
              }`}
            >
              <LayoutGrid className="w-3.5 h-3.5" />
              Live
            </button>
          </div>

          <Button variant="outline" size="sm" icon={<RefreshCw className="w-3.5 h-3.5" />} onClick={() => void refresh()}>
            Refresh
          </Button>

          {!isReadOnlyCenter && (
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
                    : 'text-slate-500 hover:text-slate-800 bg-slate-100'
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
            <div className="flex items-center justify-between px-3 py-1.5 rounded-xl bg-blue-50/80 border border-blue-200 text-xs text-[#0B2545]">
              <div className="flex items-center gap-1.5">
                <span className="font-bold">Filtered by:</span>
                <span className="font-semibold text-blue-900">
                  {selectedFilter.startsWith('data:')
                    ? `Signals bound directly to ${resources.find((r) => r.id === selectedFilter.replace('data:', ''))?.name || ''}`
                    : resources.find((r) => r.id === selectedFilter)?.name || selectedFilter}
                </span>
                <span className="text-[#64748B] font-mono">({filteredSignals.length} signals)</span>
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
            <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
              {/* Search */}
              <div className="relative flex-1 max-w-sm">
                <Search className="w-4 h-4 text-slate-400 absolute left-3 top-2.5" />
                <input
                  type="text"
                  placeholder="Search variable name or key…"
                  value={searchTerm}
                  onChange={(e) => setSearchTerm(e.target.value)}
                  className="w-full pl-9 pr-3 py-1.5 border border-slate-300 rounded text-[12px] focus:outline-none focus:border-blue-500 font-mono"
                />
              </div>

              {/* Resource & Connection Pickers */}
              <div className="flex flex-wrap items-center gap-2">
                <select
                  value={resourceFilter}
                  onChange={(e) => {
                    const next = new URLSearchParams(searchParams);
                    if (e.target.value === 'all') next.delete('resourceId');
                    else next.set('resourceId', e.target.value);
                    setSearchParams(next);
                  }}
                  className="px-2.5 py-1.5 border border-slate-300 rounded text-[12px] bg-white text-[#111B37] focus:outline-none"
                >
                  <option value="all">All Resources</option>
                  {resources.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.name} ({r.type})
                    </option>
                  ))}
                </select>

                <select
                  value={connectionFilter}
                  onChange={(e) => {
                    const next = new URLSearchParams(searchParams);
                    if (e.target.value === 'all') next.delete('connectionId');
                    else next.set('connectionId', e.target.value);
                    setSearchParams(next);
                  }}
                  className="px-2.5 py-1.5 border border-slate-300 rounded text-[12px] bg-white text-[#111B37] focus:outline-none"
                >
                  <option value="all">All Connections</option>
                  {connections.map((c) => <option key={c.id} value={c.id}>{c.name} ({PROTOCOL_LABEL[c.protocol]})</option>)}
                </select>

                <Button variant="outline" size="sm" onClick={handleExportCsv} className="h-8 text-[11px]">
                  <Download className="w-3 h-3 mr-1" />
                  Export CSV
                </Button>
              </div>
            </div>

            {/* Filter Pills: Type & Quality */}
            <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-100 text-[12px]">
              {/* Data Type Pills */}
              <div className="flex flex-wrap items-center gap-1">
                <span className="text-[#657794] mr-1 text-[11px] font-semibold uppercase">Type:</span>
                {(['all', 'number', 'integer', 'boolean', 'text'] as const).map((t) => (
                  <button
                    key={t}
                    onClick={() => setTypeFilter(t)}
                    className={`px-2 py-0.5 rounded text-[11px] font-medium capitalize transition ${
                      typeFilter === t
                        ? 'bg-blue-50 text-blue-700 border border-blue-200 font-bold'
                        : 'text-[#657794] hover:text-[#111B37]'
                    }`}
                  >
                    {t}
                  </button>
                ))}
              </div>

              {/* Quality Pills */}
              <div className="flex flex-wrap items-center gap-1">
                <span className="text-[#657794] mr-1 text-[11px] font-semibold uppercase">Quality:</span>
                {(['all', 'good', 'uncertain', 'bad', 'stale', 'paused', 'no_data', 'disabled'] as const).map((q) => (
                  <button
                    key={q}
                    onClick={() => setQualityFilter(q)}
                    className={`px-2 py-0.5 rounded text-[11px] font-medium capitalize transition ${
                      qualityFilter === q
                        ? 'bg-slate-800 text-white font-bold'
                        : 'text-[#657794] hover:text-[#111B37]'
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
          {!isReadOnlyCenter && selectedIds.length > 0 && (
            <div role="toolbar" aria-label="Selected signals" className="flex flex-wrap items-center gap-2 px-3 py-2 rounded-xl border border-blue-200 bg-blue-50/70 text-[12px] text-[#0B2545]">
              <span className="font-bold">
                {selectedIds.length} selected
                {hiddenSelected > 0 && <span className="font-normal text-[#657794]"> ({hiddenSelected} outside this page)</span>}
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
              {capabilities.can_permanent_delete && <Button variant="danger" size="sm" onClick={() => openBulk('delete')}>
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
                <Card className="p-4 border border-[#CBD5E1] bg-white">
                  <div className="flex items-center justify-between mb-3">
                    <div className="text-[13px] font-bold text-[#111B37] flex items-center gap-2">
                      <BarChart2 className="w-4 h-4 text-blue-600" />
                      <span>Comparative Trend ({trendSignals.length}/4)</span>
                    </div>
                    <div className="flex items-center gap-2">
                      {(['15m', '1h', '6h'] as const).map((tf) => (
                        <button
                          key={tf}
                          onClick={() => setTimeframe(tf)}
                          className={`px-2 py-0.5 text-[11px] rounded transition ${
                            timeframe === tf
                              ? 'bg-slate-800 text-white font-bold'
                              : 'text-slate-600 hover:bg-slate-100'
                          }`}
                        >
                          {tf}
                        </button>
                      ))}
                    </div>
                  </div>
                  <TrendChart
                    selectedSignals={trendSignals}
                    timeframe={timeframe}
                    onTimeframeChange={(tf) => setTimeframe(tf)}
                  />
                </Card>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                {displayedSignals.map((sig) => {
                  const res = resources.find((r) => r.id === sig.resourceId);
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
                      <div className="flex items-start justify-between">
                        <div>
                          {/* Variable Name in font-mono */}
                          <div className="text-[13px] font-bold font-mono text-[#0B2545] truncate max-w-[150px]">
                            {sig.key || sig.tag || sig.name}
                          </div>
                          <div className="text-[11px] text-[#657794] font-mono truncate max-w-[150px]">
                            {res?.name || sig.resourcePath || '—'}
                          </div>
                          {sig.originLabel && (
                            <div className="mt-1 flex flex-wrap items-center gap-1">
                              <span className="inline-block px-1.5 py-0.5 rounded bg-slate-100 text-[10px] font-semibold text-slate-600">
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
                          className={`p-1 rounded text-[11px] font-semibold transition ${
                            isSelectedForTrend
                              ? 'bg-blue-600 text-white'
                              : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                          }`}
                          title="Plot on trend chart"
                        >
                          Trend
                        </button>
                      </div>

                      <div className="mt-2.5">
                        <div
                          className={`text-[22px] font-black font-mono tabular-nums truncate ${isDimmedValue(sig.quality, sig.freshness) ? 'text-slate-400' : 'text-[#0B2545]'}`}
                        >
                          <SignalReading text={formattedVal} unit={sig.unit} />
                        </div>
                        <DelayNote sig={sig} />
                      </div>

                      <div className="mt-2.5 pt-2 border-t border-slate-100 flex items-center justify-between text-[11px]">
                        <StatusBadge status={sig.quality || 'NO_DATA'} />
                        <span
                          className="text-[#657794] font-mono text-[10px] text-right"
                          title={`Last read ${formatTimestamp(sig.lastAcquiredAt || sig.receivedTime || sig.lastUpdated)} · Last change ${formatTimestamp(sig.lastValueChangedAt || sig.sourceTime)}`}
                        >
                          read {timeAgo(sig.lastAcquiredAt || sig.receivedTime || sig.lastUpdated)}
                          {(sig.lastValueChangedAt || sig.sourceTime) ? ` · changed ${timeAgo(sig.lastValueChangedAt || sig.sourceTime)}` : ''}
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
                <div className="p-12 text-center text-[#657794]">
                  <Search className="w-8 h-8 text-slate-300 mx-auto mb-2" />
                  <p className="text-[13px] font-semibold text-[#111B37]">{signals.length ? 'No signals found' : 'No signals yet'}</p>
                  <p className="text-[12px] text-[#657794] mt-1">
                    {signals.length ? 'Try adjusting your hierarchy filter or search term.' : 'Use "Add data" to map source fields of a connection to signals.'}
                  </p>
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[1040px] text-left text-[12px]">
                    <thead className="bg-[#F8FAFC] border-b border-[#CBD5E1] text-[#657794] font-semibold uppercase text-[10px] tracking-wider">
                      <tr>
                        {!isReadOnlyCenter && (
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
                        const res = resources.find((r) => r.id === sig.resourceId);
                        const isChecked = selection.isSelected(sig.id);
                        const selectDisabled = Boolean(sig.readOnly) || isReadOnlyCenter;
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
                            {!isReadOnlyCenter && (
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
                                <div className="text-[10px] text-[#657794] truncate max-w-[160px]">
                                  {sig.displayName}
                                </div>
                              )}
                            </td>
                            <td className="py-2.5 px-3 text-[#657794] font-mono text-[11px] max-w-[220px] truncate" title={res?.name || sig.resourcePath}>
                              {res?.name || sig.resourcePath || '—'}
                            </td>
                            <td
                              className={`py-2.5 px-3 font-mono font-black text-xs tabular-nums ${isDimmedValue(sig.quality, sig.freshness) ? 'text-slate-400' : 'text-[#0B2545]'}`}
                            >
                              <SignalReading text={formattedVal} unit={sig.unit} />
                              <DelayNote sig={sig} />
                            </td>
                            <td className="py-2.5 px-3">
                              {classifyType(sig.data_type || sig.dataType) === 'text' || classifyType(sig.data_type || sig.dataType) === 'boolean' ? (
                                <span className="text-slate-300 text-[11px]">—</span>
                              ) : (
                                <SignalSparkline signalId={sig.id} quality={sig.quality || 'NO_DATA'} />
                              )}
                            </td>
                            <td className="py-2.5 px-3">
                              <StatusBadge status={sig.quality || 'NO_DATA'} />
                            </td>
                            <td
                              className="py-2.5 px-3 text-right text-[#657794] font-mono text-[11px] whitespace-nowrap"
                              title={formatTimestamp(sig.lastAcquiredAt || sig.receivedTime || sig.lastUpdated)}
                            >
                              {timeAgo(sig.lastAcquiredAt || sig.receivedTime || sig.lastUpdated)}
                            </td>
                            <td
                              className="py-2.5 px-3 text-right text-[#657794] font-mono text-[11px] whitespace-nowrap"
                              title={formatTimestamp(sig.lastValueChangedAt || sig.sourceTime)}
                            >
                              {(sig.lastValueChangedAt || sig.sourceTime) ? timeAgo(sig.lastValueChangedAt || sig.sourceTime) : '—'}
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
        onOpenHistorian={(sig) => navigate(historianLinkForSignal(sig.id))}
        onEdit={isReadOnlyCenter || selectedSignal?.readOnly ? undefined : (sig) => setEditTarget(sig)}
        onToggleEnabled={isReadOnlyCenter || selectedSignal?.readOnly ? undefined : handleToggleEnabled}
        togglePending={setEnabled.pending}
        onDelete={
          isReadOnlyCenter || selectedSignal?.readOnly || !capabilities.can_permanent_delete
            ? undefined
            : (sig) => {
                setDialogError(null);
                setImpactSeq((n) => n + 1);
                setDeleteTarget(sig);
              }
        }
      />

      {/* Signal Edit / Reassign Dialog */}
      {editTarget && (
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
        isOpen={bulkPropertiesOpen}
        signals={signals.filter((s) => selectedIds.includes(s.id))}
        onClose={() => setBulkPropertiesOpen(false)}
        onApplied={(updated, unchanged) => {
          void refresh().catch((error) => console.warn('Refresh after the property change failed', error));
          notifyCatalogChanged('signals');
          showToast(`Properties updated on ${updated} signal${updated === 1 ? '' : 's'}${unchanged ? `; ${unchanged} already had these values` : ''}.`);
        }}
      />

      <BulkAddressDialog
        isOpen={bulkAddressOpen}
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
        isOpen={Boolean(disableTarget)}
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
        isOpen={Boolean(deleteTarget)}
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
        isOpen={Boolean(bulkAction)}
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

type SortKey = 'signal' | 'resource' | 'value' | 'quality' | 'read' | 'change';

/** Sort order of the Quality column: problems first when descending. */
const QUALITY_ORDER = ['GOOD', 'UNCERTAIN', 'PAUSED', 'DISABLED', 'NO_DATA', 'STALE', 'BAD', 'NO_CONNECTION'];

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
const SignalReading: React.FC<{ text: string; unit?: string | null }> = ({ text, unit }) => (
  <span title={unit && text !== '—' ? `${text} ${unit}` : text}>
    {text}
    {unit && text !== '—' && <span className="ml-1 text-[0.85em] font-medium">{unit}</span>}
  </span>
);

const DelayNote: React.FC<{ sig: SignalItem }> = ({ sig }) => {
  const label = delayLabel(sig.freshness, sig.lastAcquiredAt || sig.receivedTime, sig.deliveryLagMs);
  if (!label) return null;
  return (
    <div className="text-[10px] font-semibold text-amber-700 font-sans" title={DELAYED_HINT}>
      {label}
    </div>
  );
};
