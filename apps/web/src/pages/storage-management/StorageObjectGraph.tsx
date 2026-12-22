import { formatRetention } from './recordingFormat';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ReactFlow,
  MiniMap,
  Controls,
  ControlButton,
  Background,
  useNodesState,
  useEdgesState,
  Node,
  Edge,
  MarkerType,
  Handle,
  Position,
  ReactFlowInstance,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  Eye,
  EyeOff,
  Loader2,
  Map as MapIcon,
  Maximize,
  RotateCcw,
  Shield,
} from 'lucide-react';
import { Button } from '../../components/common/Button';
import {
  TopologyNode,
  TopologyEdge,
  StorageObjectStatus,
  TDSubtable,
  getTDStorageCatalog,
  isSystemStorageName,
  listSubtables,
} from '../../lib/storagePhysicalApi';
import { EmptyState, SearchInput, selectCls } from '../historian/hsUi';
import { displayLabelOf, StorageStatusBadge, StorageTypeIcon } from './objectViews';
import { layoutGraph } from '../04_KnowledgeGraph/graphLayout';
import { LabeledEdge, relationVerb } from '../04_KnowledgeGraph/LabeledEdge';

/**
 * TDengine Knowledge-Graph Topology (STO-20):
 * - Uses ELK layoutGraph + LabeledEdge from 04_KnowledgeGraph (post-scaled for 260–270px cards).
 * - Subtables are collapsed by default; each supertable lazy-loads children via listSubtables({ limit: 100 })
 *   with cursor pagination (::more) and search auto-expand.
 * - Unified labels: display_name primary bold + monospace physical_name secondary chip.
 */

const FIT_VIEW_OPTIONS = { padding: 0.08, minZoom: 0.75, maxZoom: 1.25, duration: 300 };
const FIT_ALL_OPTIONS = { padding: 0.06, minZoom: 0.1, maxZoom: 1.25, duration: 300 };
const REVEAL_MARGIN = 32;
const FULL_FIT_MIN_ZOOM = 0.6;
const ELK_SCALE_X = 1.4;
const ELK_SCALE_Y = 1.55;
const SUBTABLE_PAGE_LIMIT = 100;

interface LazySubtableState {
  items: TDSubtable[];
  total: number;
  nextCursor: string | null;
  loading: boolean;
  error?: string | null;
}

interface NodeDataProps {
  label: string;
  physicalName: string;
  status: StorageObjectStatus;
  stableCount?: number;
  subtableCount?: number;
  keep?: string;
  columnCount?: number;
  tagCount?: number;
  isSystem?: boolean;
  driftStatus?: string | null;
  selected?: boolean;
  expanded?: boolean;
  loadingChildren?: boolean;
  more?: boolean;
  canLoadMore?: boolean;
  onToggle?: () => void;
  onLoadMore?: () => void;
  [key: string]: unknown;
}

const nodeBox = (selected?: boolean) =>
  `bg-white border rounded-xl shadow-sm cursor-pointer transition-all hover:shadow-md overflow-hidden ${
    selected ? 'border-[#111B37] ring-2 ring-[#111B37]/15' : 'border-[#CBD5E1] hover:border-[#94A3B8]'
  }`;

const DatabaseNode: React.FC<{ data: NodeDataProps }> = ({ data }) => {
  const label = data.label || data.physicalName;
  const differs = Boolean(data.physicalName && data.physicalName !== label);
  return (
    <div className={`w-[260px] ${nodeBox(data.selected)}`}>
      <div className="h-1.5 bg-[#111B37]" />
      <Handle type="source" position={Position.Right} className="!bg-[#94A3B8] !w-2 !h-2" />
      <div className="px-4 py-3">
        <div className="flex items-center gap-2">
          <StorageTypeIcon kind="database" />
          <span className="text-[11px] font-bold tracking-wider text-[#657794] uppercase">Database</span>
          {data.isSystem && (
            <span className="inline-flex items-center gap-1 text-[11px] text-slate-600" title="FactoriX system storage">
              <Shield className="h-3 w-3" /> System
            </span>
          )}
          <div className="ml-auto">
            <StorageStatusBadge status={data.status} />
          </div>
        </div>
        <div className="text-[14px] font-bold text-[#111B37] truncate mt-1.5" title={label}>
          {label}
        </div>
        {differs && (
          <div className="mt-1">
            <span
              className="inline-block max-w-full font-mono text-[11px] px-1.5 py-0.5 rounded bg-[#EEF2F6] text-[#334568] truncate"
              title={data.physicalName}
            >
              {data.physicalName}
            </span>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[11px] text-[#657794] mt-2">
          <span>{data.stableCount ?? 0} supertables</span>
          <span>·</span>
          <span>{data.subtableCount ?? 0} subtables</span>
          {data.keep && (
            <>
              <span>·</span>
              <span className="font-mono text-[#334568]">KEEP {formatRetention(data.keep)}</span>
            </>
          )}
        </div>
      </div>
    </div>
  );
};

const StableNode: React.FC<{ data: NodeDataProps }> = ({ data }) => {
  const label = data.label || data.physicalName;
  const differs = Boolean(data.physicalName && data.physicalName !== label);
  const hasDrift = data.driftStatus === 'SCHEMA_MISMATCH' || data.driftStatus === 'OUT_OF_SYNC' || data.status === 'OUT_OF_SYNC';
  return (
    <div className={`w-[270px] ${nodeBox(data.selected)}`}>
      <div className={`h-1.5 ${data.isSystem ? 'bg-[#64748B]' : 'bg-[#2A82E7]'}`} />
      <Handle type="target" position={Position.Left} className="!bg-[#94A3B8] !w-2 !h-2" />
      <Handle type="source" position={Position.Right} className="!bg-[#94A3B8] !w-2 !h-2" />
      <div className="px-4 py-3">
        <div className="flex items-center gap-1.5">
          <StorageTypeIcon kind="stable" />
          <span className="text-[11px] font-bold tracking-wider text-[#657794] uppercase">Supertable</span>
          <div className="ml-auto flex items-center gap-1">
            {hasDrift && (
              <span
                className="px-1.5 py-0.5 bg-amber-50 text-amber-800 border border-amber-200 text-[10px] font-bold rounded inline-flex items-center gap-0.5"
                title="Schema drift detected"
              >
                <AlertTriangle className="w-2.5 h-2.5" /> Drift
              </span>
            )}
            {data.isSystem && (
              <span
                className="px-1.5 py-0.5 bg-[#F1F5F9] text-[#64748B] text-[10px] font-bold rounded inline-flex items-center gap-0.5"
                title="FactoriX system object (read-only)"
              >
                <Shield className="w-3 h-3" /> System
              </span>
            )}
          </div>
        </div>
        <div className="text-[14px] font-bold text-[#111B37] truncate mt-1.5" title={label}>
          {label}
        </div>
        {differs && (
          <div className="mt-1">
            <span
              className="inline-block max-w-full font-mono text-[11px] px-1.5 py-0.5 rounded bg-[#EEF2F6] text-[#334568] truncate"
              title={data.physicalName}
            >
              {data.physicalName}
            </span>
          </div>
        )}
        <div className="flex items-center justify-between gap-2 text-[12px] text-[#657794] mt-2">
          <span>
            {data.columnCount ?? 0} cols · {data.tagCount ?? 0} tags
          </span>
          {(data.subtableCount ?? 0) > 0 ? (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                data.onToggle?.();
              }}
              aria-expanded={!!data.expanded}
              className="nodrag nopan inline-flex items-center gap-1 h-6 px-2 rounded-md border border-[#D4DFEC] bg-white text-[11px] font-semibold text-[#334568] hover:bg-[#F1F5FA]"
              title={data.expanded ? 'Collapse subtables' : 'Expand subtables'}
            >
              {data.loadingChildren ? (
                <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" />
              ) : data.expanded ? (
                <ChevronDown className="w-3.5 h-3.5" aria-hidden="true" />
              ) : (
                <ChevronRight className="w-3.5 h-3.5" aria-hidden="true" />
              )}
              {data.expanded ? 'Hide' : `+${data.subtableCount}`} subtables
            </button>
          ) : (
            <span className="text-[11px]">0 subtables</span>
          )}
        </div>
      </div>
    </div>
  );
};

const SubtableNode: React.FC<{ data: NodeDataProps }> = ({ data }) => {
  const label = data.label || data.physicalName;
  const differs = Boolean(data.physicalName && data.physicalName !== label);
  if (data.more) {
    return (
      <div
        onClick={(e) => {
          if (data.canLoadMore) {
            e.stopPropagation();
            data.onLoadMore?.();
          }
        }}
        className={`nodrag nopan px-3 py-2 w-[260px] rounded-lg border border-dashed border-[#CBD5E1] bg-white/90 text-[12px] text-[#657794] ${
          data.canLoadMore ? 'cursor-pointer hover:border-[#2A82E7] hover:bg-[#F8FAFC]' : ''
        }`}
      >
        <Handle type="target" position={Position.Left} className="!opacity-0" />
        <div className="font-semibold text-[#334568] flex items-center gap-1.5">
          {data.loadingChildren && <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" />}
          <span>{label}</span>
        </div>
        <div className="text-[11px] mt-0.5">{data.physicalName}</div>
      </div>
    );
  }
  const dotColor =
    data.status === 'ACTIVE'
      ? 'bg-[#0DBA67]'
      : data.status === 'PAUSED'
        ? 'bg-[#F59E0B]'
        : data.status === 'ERROR' || data.status === 'OUT_OF_SYNC'
          ? 'bg-[#EF4444]'
          : 'bg-[#94A3B8]';
  return (
    <div className={`w-[260px] border-l-4 border-l-[#8858EA] ${nodeBox(data.selected)} rounded-lg shadow-xs`}>
      <Handle type="target" position={Position.Left} className="!bg-[#94A3B8] !w-2 !h-2" />
      <div className="px-3 py-2 flex items-center gap-2">
        <StorageTypeIcon kind="subtable" className="w-3.5 h-3.5" />
        <div className="min-w-0 flex-1">
          <div className="text-[12px] font-bold text-[#111B37] truncate" title={label}>
            {label}
          </div>
          {differs && (
            <div className="text-[11px] text-[#657794] font-mono truncate" title={data.physicalName}>
              {data.physicalName}
            </div>
          )}
        </div>
        <span className={`w-2 h-2 rounded-full shrink-0 ${dotColor}`} title={String(data.status)} />
      </div>
    </div>
  );
};

const nodeTypes = { database: DatabaseNode, stable: StableNode, subtable: SubtableNode };
const edgeTypes = { labeled: LabeledEdge };

interface StorageObjectGraphProps {
  nodes: TopologyNode[];
  edges: TopologyEdge[];
  selectedObjectId?: string | null;
  onSelectObject: (objectId: string) => void;
  onRefresh: () => void;
  loading?: boolean;
  onShowObjects?: () => void;
}

function stableRefOf(st: TopologyNode): string {
  if (st.node_id.startsWith('stable:')) return st.node_id.slice('stable:'.length);
  if (st.node_id.startsWith('stable/')) return st.node_id.slice('stable/'.length);
  const db = (st.metadata?.database_name as string) || st.parent_id?.replace(/^(db[:/])/, '') || 'default';
  return `${db}.${st.physical_name}`;
}

function labeledEdge(
  id: string,
  source: string,
  target: string,
  relation: string,
  sourceLabel: string,
  targetLabel: string,
  color: string,
): Edge {
  return {
    id,
    source,
    target,
    type: 'labeled',
    ariaLabel: `${sourceLabel || 'Item'} ${relationVerb(relation)} ${targetLabel || 'item'}`,
    markerEnd: { type: MarkerType.ArrowClosed, color },
    data: { relation_code: relation, sourceLabel, targetLabel },
  };
}

export const StorageObjectGraph: React.FC<StorageObjectGraphProps> = ({
  nodes: inputNodes = [],
  edges: inputEdges = [],
  selectedObjectId,
  onSelectObject,
  loading = false,
  onShowObjects,
}) => {
  const rawNodes = useMemo(() => (Array.isArray(inputNodes) ? inputNodes : []), [inputNodes]);
  const rawEdges = useMemo(() => (Array.isArray(inputEdges) ? inputEdges : []), [inputEdges]);

  const [search, setSearch] = useState('');
  const [showBindings, setShowBindings] = useState(false);
  const [showSystem, setShowSystem] = useState(false);
  const [showMinimap, setShowMinimap] = useState(false);
  const [selectedDb, setSelectedDb] = useState<string>('all');
  // Subtables collapsed by default
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const [lazySubtables, setLazySubtables] = useState<Record<string, LazySubtableState>>({});
  const lazySubtablesRef = useRef(lazySubtables);
  lazySubtablesRef.current = lazySubtables;
  // Remote subtable search hits (ensures page 2+ subtables appear under auto-expanded STables)
  const [remoteSearchHits, setRemoteSearchHits] = useState<Record<string, TopologyNode[]>>({});

  const [nodes, setNodes, onNodesChange] = useNodesState<Node>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const [isLayouting, setIsLayouting] = useState(false);
  const [layoutTrigger, setLayoutTrigger] = useState(0);
  const nodesRef = useRef<Node[]>([]);
  nodesRef.current = nodes;
  const appliedLayoutTrigger = useRef(0);
  const flowRef = useRef<ReactFlowInstance | null>(null);
  const canvasRef = useRef<HTMLDivElement | null>(null);
  const pendingReveal = useRef<string[] | null>(null);

  const allDatabases = useMemo(() => rawNodes.filter((n) => n.object_type === 'database'), [rawNodes]);
  const databases = useMemo(
    () => allDatabases.filter((db) => showSystem || !db.metadata?.is_system),
    [allDatabases, showSystem],
  );
  const stables = useMemo(() => rawNodes.filter((n) => n.object_type === 'stable'), [rawNodes]);
  const snapshotSubtables = useMemo(() => rawNodes.filter((n) => n.object_type === 'subtable'), [rawNodes]);

  // Reset cached lazy subtables when base topology nodes refresh from server
  const rawNodesSig = useMemo(() => rawNodes.map((n) => n.node_id).join('|'), [rawNodes]);
  useEffect(() => {
    setLazySubtables({});
  }, [rawNodesSig]);

  const frameGraph = useCallback(async () => {
    const instance = flowRef.current;
    const canvas = canvasRef.current;
    if (!instance || !canvas) return;
    for (let i = 0; i < 40; i += 1) {
      const pending = instance.getNodes().some((node) => !node.measured?.width || !node.measured?.height);
      if (!pending) break;
      await new Promise((resolve) => window.setTimeout(resolve, 50));
      if (flowRef.current !== instance) return;
    }
    await instance.fitView({ ...FIT_VIEW_OPTIONS, minZoom: FULL_FIT_MIN_ZOOM, duration: 0 });
    if (instance.getViewport().zoom > FULL_FIT_MIN_ZOOM + 0.001) return;
    await instance.fitView(FIT_VIEW_OPTIONS);
    const current = instance.getNodes();
    if (!current.length) return;
    const { zoom, x, y } = instance.getViewport();
    if (zoom > FIT_VIEW_OPTIONS.minZoom + 0.001) return;
    const bounds = instance.getNodesBounds(current);
    const margin = 24;
    const width = canvas.clientWidth;
    const overflowX = bounds.width * zoom + 2 * margin > width;
    const overflowY = bounds.height * zoom + 2 * margin > canvas.clientHeight;
    if (!overflowX && !overflowY) return;
    await instance.setViewport(
      {
        x: overflowX ? margin - bounds.x * zoom : x,
        y: overflowY ? margin - bounds.y * zoom : y,
        zoom,
      },
      { duration: 200 },
    );
  }, []);

  const fitAll = useCallback(async () => {
    const instance = flowRef.current;
    if (!instance) return;
    await instance.fitView(FIT_ALL_OPTIONS);
  }, []);

  const revealNodes = useCallback(async (ids: string[]) => {
    const instance = flowRef.current;
    const canvas = canvasRef.current;
    if (!instance || !canvas || !ids.length) return;
    for (let i = 0; i < 20; i += 1) {
      const pending = instance.getNodes().some((node) => !node.measured?.width || !node.measured?.height);
      if (!pending) break;
      await new Promise((resolve) => window.setTimeout(resolve, 40));
      if (flowRef.current !== instance) return;
    }
    const wanted = new Set(ids);
    const targets = instance.getNodes().filter((node) => wanted.has(node.id));
    if (!targets.length) return;
    const bounds = instance.getNodesBounds(targets);
    const { x, y, zoom } = instance.getViewport();
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    const left = bounds.x * zoom + x;
    const top = bounds.y * zoom + y;
    const right = left + bounds.width * zoom;
    const bottom = top + bounds.height * zoom;
    if (left >= REVEAL_MARGIN && top >= REVEAL_MARGIN && right <= width - REVEAL_MARGIN && bottom <= height - REVEAL_MARGIN) return;
    if (bounds.width * zoom + 2 * REVEAL_MARGIN <= width && bounds.height * zoom + 2 * REVEAL_MARGIN <= height) {
      await instance.setCenter(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2, { zoom, duration: 250 });
      return;
    }
    await instance.fitView({ nodes: targets.map((node) => ({ id: node.id })), padding: 0.1, minZoom: 0.1, maxZoom: zoom, duration: 250 });
  }, []);

  const fetchStableSubtables = useCallback(async (st: TopologyNode, cursor?: string | null) => {
    const ref = stableRefOf(st);
    const prev = lazySubtablesRef.current[ref];
    if (prev?.loading) return;
    setLazySubtables((curr) => ({
      ...curr,
      [ref]: {
        items: curr[ref]?.items || [],
        total: curr[ref]?.total ?? ((st.metadata?.subtable_count as number) || 0),
        nextCursor: curr[ref]?.nextCursor ?? null,
        loading: true,
        error: null,
      },
    }));
    try {
      const res = await listSubtables({
        stable: ref,
        limit: SUBTABLE_PAGE_LIMIT,
        ...(cursor ? { cursor } : {}),
      });
      const fetched = Array.isArray(res?.items) ? res.items : [];
      let mergedIds: string[] = [];
      setLazySubtables((curr) => {
        const existing = cursor ? curr[ref]?.items || [] : [];
        const seen = new Set(existing.map((s) => s.physical_name));
        const combined = [...existing, ...fetched.filter((s) => !seen.has(s.physical_name))];
        mergedIds = combined.map((s) => `subtable:${s.database_name}.${s.physical_name}`);
        return {
          ...curr,
          [ref]: {
            items: combined,
            total: typeof res?.total === 'number' ? res.total : combined.length,
            nextCursor: res?.next_cursor ?? null,
            loading: false,
            error: null,
          },
        };
      });
      pendingReveal.current = [st.node_id, ...mergedIds.slice(0, 12)];
    } catch (err) {
      setLazySubtables((curr) => ({
        ...curr,
        [ref]: {
          items: curr[ref]?.items || [],
          total: curr[ref]?.total ?? ((st.metadata?.subtable_count as number) || 0),
          nextCursor: null,
          loading: false,
          error: err instanceof Error ? err.message : 'Failed to load subtables',
        },
      }));
    }
  }, []);

  const toggleStable = useCallback(
    (st: TopologyNode) => {
      const id = st.node_id;
      if (expanded.has(id)) {
        setExpanded((prev) => {
          const next = new Set(prev);
          next.delete(id);
          return next;
        });
        return;
      }
      setExpanded((prev) => {
        const next = new Set(prev);
        next.add(id);
        return next;
      });
      const ref = stableRefOf(st);
      const cached = lazySubtablesRef.current[ref];
      if (!cached || cached.error) {
        void fetchStableSubtables(st);
      } else {
        const childIds = cached.items.map((s) => `subtable:${s.database_name}.${s.physical_name}`);
        pendingReveal.current = [st.node_id, ...childIds.slice(0, 12)];
      }
    },
    [expanded, fetchStableSubtables],
  );

  const loadMoreSubtables = useCallback(
    (st: TopologyNode) => {
      const ref = stableRefOf(st);
      const cached = lazySubtablesRef.current[ref];
      if (!cached || !cached.nextCursor || cached.loading) return;
      void fetchStableSubtables(st, cached.nextCursor);
    },
    [fetchStableSubtables],
  );

  // Debounced search auto-expand (catalog + subtables) so collapsed or cursor page 2+ subtables are discovered.
  useEffect(() => {
    const q = search.trim();
    if (q.length < 2) {
      setRemoteSearchHits({});
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const catParams = new URLSearchParams({
          search: q,
          object_type: 'subtable',
          page: '1',
          page_size: '50',
        });
        const dbFilter = selectedDb !== 'all' ? selectedDb.replace(/^(db[:/])/, '') : undefined;
        const [catRes, subRes] = await Promise.allSettled([
          getTDStorageCatalog(catParams, controller.signal),
          listSubtables({ ...(dbFilter ? { database: dbFilter } : {}), search: q, limit: 50 }, controller.signal),
        ]);
        if (controller.signal.aborted) return;

        const hitsByStable: Record<string, TopologyNode[]> = {};
        const seenHitIds = new Set<string>();
        const stNodesToExpand: TopologyNode[] = [];
        const revealIds: string[] = [];

        const pushHit = (st: TopologyNode, hit: TopologyNode) => {
          if (seenHitIds.has(hit.node_id)) return;
          seenHitIds.add(hit.node_id);
          const list = hitsByStable[st.node_id] || [];
          list.push(hit);
          hitsByStable[st.node_id] = list;
          if (!stNodesToExpand.some((x) => x.node_id === st.node_id)) stNodesToExpand.push(st);
          revealIds.push(hit.node_id);
        };

        if (subRes.status === 'fulfilled') {
          for (const s of subRes.value.items || []) {
            const stId = `stable:${s.database_name}.${s.stable_name}`;
            const st = stables.find((x) => {
              if (x.node_id === stId) return true;
              const xDb = (x.metadata?.database_name as string) || x.parent_id?.replace(/^(db[:/])/, '') || '';
              return x.physical_name === s.stable_name && xDb === s.database_name;
            });
            if (!st) continue;
            pushHit(st, {
              node_id: `subtable:${s.database_name}.${s.physical_name}`,
              object_type: 'subtable',
              physical_name: s.physical_name,
              display_name: s.display_name || s.physical_name,
              label: s.display_name || s.physical_name,
              status: s.status || 'ACTIVE',
              parent_id: st.node_id,
              metadata: { database_name: s.database_name, stable_name: s.stable_name, physical_name: s.physical_name },
            });
          }
        }

        if (catRes.status === 'fulfilled') {
          for (const row of catRes.value.items || []) {
            const rawRef = row.id.replace(/^(subtable[:/])/, '');
            const dbName = rawRef.includes('.') ? rawRef.split('.')[0] : '';
            if (dbFilter && dbName !== dbFilter) continue;
            const st = stables.find((x) => {
              const xDb = (x.metadata?.database_name as string) || x.parent_id?.replace(/^(db[:/])/, '') || '';
              if (dbName && xDb && xDb !== dbName) return false;
              return x.physical_name === row.parent_name || displayLabelOf(x) === row.parent_name;
            });
            if (!st) continue;
            pushHit(st, {
              node_id: row.id,
              object_type: 'subtable',
              physical_name: row.physical_name,
              display_name: row.display_name || row.physical_name,
              label: row.display_name || row.physical_name,
              status: row.status || 'ACTIVE',
              parent_id: st.node_id,
              metadata: { database_name: dbName, stable_name: st.physical_name, physical_name: row.physical_name },
            });
          }
        }

        setRemoteSearchHits(hitsByStable);
        if (stNodesToExpand.length > 0) {
          setExpanded((prev) => {
            const next = new Set(prev);
            stNodesToExpand.slice(0, 6).forEach((st) => next.add(st.node_id));
            return next;
          });
          stNodesToExpand.slice(0, 6).forEach((st) => {
            const ref = stableRefOf(st);
            if (!lazySubtablesRef.current[ref]) void fetchStableSubtables(st);
          });
          pendingReveal.current = [stNodesToExpand[0].node_id, ...revealIds.slice(0, 8)];
        }
      } catch {
        // ignore aborted or transient search errors
      }
    }, 250);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [search, selectedDb, stables, fetchStableSubtables]);

  // Build structural graph input for ELK
  const { rawRfNodes, rawRfEdges, fingerprint } = useMemo(() => {
    const q = search.trim().toLowerCase();
    const matches = (n: TopologyNode) =>
      !q ||
      n.physical_name.toLowerCase().includes(q) ||
      String(n.display_name || '').toLowerCase().includes(q) ||
      String(n.label || '').toLowerCase().includes(q);

    const dbs = databases.filter((db) => selectedDb === 'all' || db.node_id === selectedDb);

    const snapshotChildrenOf = (st: TopologyNode): TopologyNode[] =>
      snapshotSubtables.filter((sub) => sub.parent_id === st.node_id || (sub.metadata?.stable_name as string) === st.physical_name);

    const childrenOf = (st: TopologyNode): TopologyNode[] => {
      const ref = stableRefOf(st);
      const lazy = lazySubtables[ref];
      const baseKids: TopologyNode[] = lazy && lazy.items.length > 0
        ? lazy.items.map((s) => ({
            node_id: `subtable:${s.database_name}.${s.physical_name}`,
            object_type: 'subtable',
            physical_name: s.physical_name,
            display_name: s.display_name || s.physical_name,
            label: s.display_name || s.physical_name,
            status: s.status || 'ACTIVE',
            parent_id: st.node_id,
            metadata: { database_name: s.database_name, stable_name: s.stable_name, physical_name: s.physical_name },
          }))
        : snapshotChildrenOf(st);
      const hits = remoteSearchHits[st.node_id] || [];
      if (hits.length === 0) return baseKids;
      const seen = new Set(baseKids.map((k) => k.node_id));
      return [...baseKids, ...hits.filter((h) => !seen.has(h.node_id))];
    };

    const builtNodes: Node[] = [];
    const nodeLabels = new Map<string, string>();
    const syntheticParentEdges: Edge[] = [];
    const moreIds: string[] = [];

    dbs.forEach((db) => {
      const allStables = stables.filter((s) => {
        const belongs =
          s.parent_id === db.node_id ||
          (s.metadata?.database_name as string) === db.physical_name ||
          s.node_id.startsWith(`stable:${db.physical_name}.`);
        return belongs;
      });
      const dbStables = allStables.filter((s) => {
        const isSys = Boolean(s.metadata?.is_system) || isSystemStorageName(s.physical_name);
        return showSystem || !isSys;
      });

      const visibleStables = dbStables.filter((st) => {
        if (!q) return true;
        return matches(st) || childrenOf(st).some(matches);
      });
      if (q && !matches(db) && visibleStables.length === 0) return;

      const dbLabel = db.metadata?.is_system ? 'Operational History' : displayLabelOf(db, db.physical_name);
      nodeLabels.set(db.node_id, dbLabel);
      const stableCount = (db.metadata?.stable_count as number | undefined) ?? allStables.length;
      const subtableCount =
        (db.metadata?.subtable_count as number | undefined) ??
        allStables.reduce((acc, st) => acc + ((st.metadata?.subtable_count as number | undefined) ?? snapshotChildrenOf(st).length), 0);
      const keepStr =
        (db.metadata?.keep as string | undefined) ||
        (db.metadata?.keep_days != null ? `${db.metadata.keep_days}d` : undefined);

      builtNodes.push({
        id: db.node_id,
        type: 'database',
        position: { x: 0, y: 0 },
        data: {
          label: dbLabel,
          isSystem: Boolean(db.metadata?.is_system),
          physicalName: db.physical_name,
          status: db.status,
          stableCount,
          subtableCount,
          keep: keepStr,
          selected: db.node_id === selectedObjectId,
        },
      });

      visibleStables.forEach((st) => {
        const ref = stableRefOf(st);
        const lazy = lazySubtables[ref];
        const kids = childrenOf(st);
        const matchingKids = q ? kids.filter(matches) : kids;
        const isSys = Boolean(st.metadata?.is_system) || isSystemStorageName(st.physical_name);
        const isOpen = expanded.has(st.node_id) || (q.length > 0 && matchingKids.length > 0 && !matches(st));
        const total = lazy ? lazy.total : ((st.metadata?.subtable_count as number | undefined) ?? kids.length);
        const stLabel = displayLabelOf(st, st.physical_name);
        nodeLabels.set(st.node_id, stLabel);

        builtNodes.push({
          id: st.node_id,
          type: 'stable',
          position: { x: 0, y: 0 },
          data: {
            label: stLabel,
            physicalName: st.physical_name,
            status: st.status,
            columnCount: (st.metadata?.column_count as number) || 0,
            tagCount: (st.metadata?.tag_count as number) || 0,
            subtableCount: total,
            isSystem: isSys,
            driftStatus: (st.metadata?.drift_status as string | undefined) ?? null,
            expanded: isOpen,
            loadingChildren: Boolean(lazy?.loading),
            selected: st.node_id === selectedObjectId,
            onToggle: () => toggleStable(st),
          },
        });

        if (isOpen) {
          matchingKids.forEach((sub) => {
            const subLabel = displayLabelOf(sub, sub.physical_name);
            nodeLabels.set(sub.node_id, subLabel);
            builtNodes.push({
              id: sub.node_id,
              type: 'subtable',
              position: { x: 0, y: 0 },
              data: {
                label: subLabel,
                physicalName: (sub.metadata?.physical_name as string) || sub.physical_name,
                status: sub.status,
                selected: sub.node_id === selectedObjectId,
              },
            });
            syntheticParentEdges.push(
              labeledEdge(
                `syn:${st.node_id}->${sub.node_id}`,
                st.node_id,
                sub.node_id,
                'INHERITS_SCHEMA',
                stLabel,
                subLabel,
                '#64748B',
              ),
            );
          });

          const loadedCount = lazy ? lazy.items.length : matchingKids.length;
          if (!q && total > loadedCount) {
            const moreId = `${st.node_id}::more`;
            moreIds.push(moreId);
            const canLoadMore = Boolean(lazy?.nextCursor) && !lazy?.loading;
            builtNodes.push({
              id: moreId,
              type: 'subtable',
              position: { x: 0, y: 0 },
              data: {
                label: lazy?.loading
                  ? 'Loading more subtables…'
                  : `+${total - loadedCount} more`,
                physicalName: canLoadMore
                  ? `${loadedCount} of ${total} shown · Click to load next ${Math.min(SUBTABLE_PAGE_LIMIT, total - loadedCount)}`
                  : `${loadedCount} of ${total} shown · see Objects table`,
                status: 'ACTIVE',
                more: true,
                canLoadMore,
                loadingChildren: Boolean(lazy?.loading),
                onLoadMore: () => loadMoreSubtables(st),
              },
            });
            syntheticParentEdges.push(
              labeledEdge(
                `${moreId}-e`,
                st.node_id,
                moreId,
                'CONTAINS',
                stLabel,
                `+${total - loadedCount} more`,
                '#64748B',
              ),
            );
          }
        }
      });
    });

    const present = new Set(builtNodes.map((n) => n.id));
    const edgeMap = new Map<string, Edge>();
    const pairSeen = new Set<string>();

    rawEdges
      .filter(
        (edge) =>
          (showBindings || edge.edge_kind !== 'BINDS_SOURCE') &&
          present.has(edge.source_node_id) &&
          present.has(edge.target_node_id),
      )
      .forEach((edge) => {
        const isData = edge.edge_kind === 'BINDS_SOURCE';
        const srcLabel = nodeLabels.get(edge.source_node_id) || edge.source_node_id;
        const tgtLabel = nodeLabels.get(edge.target_node_id) || edge.target_node_id;
        pairSeen.add(`${edge.source_node_id}->${edge.target_node_id}`);
        edgeMap.set(
          edge.edge_id,
          labeledEdge(
            edge.edge_id,
            edge.source_node_id,
            edge.target_node_id,
            edge.edge_kind,
            srcLabel,
            tgtLabel,
            isData ? '#134074' : '#64748B',
          ),
        );
      });

    // Add INHERITS_SCHEMA edges for lazily loaded subtables not covered by the initial 50-row topology snapshot
    syntheticParentEdges.forEach((e) => {
      if (present.has(e.source) && present.has(e.target) && !pairSeen.has(`${e.source}->${e.target}`)) {
        pairSeen.add(`${e.source}->${e.target}`);
        edgeMap.set(e.id, e);
      }
    });

    const builtEdges = Array.from(edgeMap.values());
    const fp = `${builtNodes.map((n) => n.id).join(',')}#${builtEdges.map((e) => e.id).join(',')}`;
    return { rawRfNodes: builtNodes, rawRfEdges: builtEdges, fingerprint: fp };
  }, [
    databases,
    stables,
    snapshotSubtables,
    rawEdges,
    search,
    selectedDb,
    showSystem,
    showBindings,
    expanded,
    lazySubtables,
    remoteSearchHits,
    selectedObjectId,
    toggleStable,
    loadMoreSubtables,
  ]);

  // Keep latest node/edge data fresh when selection/loading changes without losing dragged positions,
  // and run ELK layout only when the node/edge set changes or Reset layout is clicked.
  const rawRfNodesRef = useRef(rawRfNodes);
  rawRfNodesRef.current = rawRfNodes;
  const rawRfEdgesRef = useRef(rawRfEdges);
  rawRfEdgesRef.current = rawRfEdges;

  useEffect(() => {
    let active = true;
    const latestNodes = rawRfNodesRef.current;
    const latestEdges = rawRfEdgesRef.current;

    void (async () => {
      try {
        if (latestNodes.length === 0) {
          setIsLayouting(false);
          setNodes([]);
          setEdges([]);
          return;
        }
        const resetRequested = appliedLayoutTrigger.current !== layoutTrigger;
        const current = nodesRef.current;
        if (!resetRequested && current.length > 0) {
          const positions = new Map(current.map((n) => [n.id, n.position]));
          if (latestNodes.length === current.length && latestNodes.every((n) => positions.has(n.id))) {
            setNodes(latestNodes.map((n) => ({ ...n, position: positions.get(n.id) || n.position })));
            setEdges(latestEdges);
            const reveal = pendingReveal.current;
            pendingReveal.current = null;
            if (reveal && reveal.length > 0) {
              window.setTimeout(() => {
                if (active) void revealNodes(reveal);
              }, 60);
            }
            return;
          }
        }

        setIsLayouting(true);
        const layouted = await layoutGraph(latestNodes, latestEdges, 'RIGHT');
        if (!active) return;
        const latestById = new Map(rawRfNodesRef.current.map((n) => [n.id, n]));
        const scaledNodes = layouted.nodes.map((n) => ({
          ...n,
          data: latestById.get(n.id)?.data ?? n.data,
          position: {
            x: Math.round(n.position.x * ELK_SCALE_X),
            y: Math.round(n.position.y * ELK_SCALE_Y),
          },
        }));
        appliedLayoutTrigger.current = layoutTrigger;
        setNodes(scaledNodes);
        setEdges(rawRfEdgesRef.current);

        const reveal = pendingReveal.current;
        pendingReveal.current = null;
        window.setTimeout(() => {
          if (!active) return;
          if (reveal && reveal.length > 0) {
            void revealNodes(reveal);
          } else {
            void frameGraph();
          }
        }, 60);
      } catch (err) {
        console.error('Failed to lay out TDengine knowledge graph', err);
      } finally {
        if (active) setIsLayouting(false);
      }
    })();

    return () => {
      active = false;
    };
  }, [fingerprint, layoutTrigger, setNodes, setEdges, frameGraph, revealNodes]);

  // Patch node data (selection ring, loading spinner, labels) in-place without triggering ELK re-layout
  useEffect(() => {
    const byId = new Map(rawRfNodes.map((n) => [n.id, n]));
    setNodes((prev) =>
      prev.map((node) => {
        const next = byId.get(node.id);
        return next ? { ...node, data: next.data } : node;
      }),
    );
    setEdges(rawRfEdges);
  }, [rawRfNodes, rawRfEdges, setNodes, setEdges]);

  const handleNodeClick = useCallback(
    (_: React.MouseEvent, node: Node) => {
      if (node.id.endsWith('::more') || node.data?.more) return;
      onSelectObject(node.id);
    },
    [onSelectObject],
  );

  return (
    <div className="relative w-full h-[540px] sm:h-[640px] bg-[#F8FAFC] border border-[#CBD5E1] rounded-xl overflow-hidden shadow-xs">
      <div className="absolute top-3 left-3 right-3 z-10 flex flex-wrap items-center gap-2 pointer-events-none">
        <div className="flex flex-wrap items-center gap-2 pointer-events-auto min-w-0">
          <SearchInput
            className="w-48 sm:w-56"
            value={search}
            onChange={setSearch}
            placeholder="Search objects"
            ariaLabel="Search the topology"
          />
          {databases.length > 1 && (
            <select
              aria-label="Database"
              value={selectedDb}
              onChange={(e) => setSelectedDb(e.target.value)}
              className={selectCls}
            >
              <option value="all">All databases</option>
              {databases.map((db) => (
                <option key={db.node_id} value={db.node_id}>
                  {displayLabelOf(db, db.physical_name)}
                </option>
              ))}
            </select>
          )}
          <Button
            size="sm"
            variant="outline"
            aria-pressed={showSystem}
            icon={showSystem ? <Eye className="w-3.5 h-3.5" /> : <EyeOff className="w-3.5 h-3.5" />}
            onClick={() => {
              if (showSystem && databases.some((db) => db.node_id === selectedDb && db.metadata?.is_system)) {
                setSelectedDb('all');
              }
              setShowSystem((v) => !v);
            }}
            title="Include the read-only Operational History database and system tables"
          >
            {showSystem ? 'Hide system storage' : 'Show system storage'}
          </Button>
          <Button
            size="sm"
            variant="outline"
            aria-pressed={showBindings}
            icon={showBindings ? <Eye className="w-3.5 h-3.5" /> : <EyeOff className="w-3.5 h-3.5" />}
            onClick={() => setShowBindings((v) => !v)}
            title="Show source lineage edges"
          >
            Lineage
          </Button>
          {expanded.size > 0 && (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setExpanded(new Set());
                pendingReveal.current = null;
              }}
            >
              Collapse all subtables
            </Button>
          )}
        </div>
        <div className="flex items-center gap-1.5 ml-auto pointer-events-auto">
          <Button
            size="sm"
            variant="outline"
            icon={<RotateCcw className="w-3.5 h-3.5" />}
            onClick={() => setLayoutTrigger((v) => v + 1)}
            title="Arrange the graph automatically again"
          >
            Reset layout
          </Button>
        </div>
      </div>

      <div className="hidden sm:flex absolute bottom-3 left-14 z-10 flex-wrap items-center gap-3 px-3 py-1.5 bg-white/95 backdrop-blur-sm border border-[#E2E8F0] rounded-xl shadow-sm text-[11px] font-medium text-[#475569] pointer-events-none">
        <span className="flex items-center gap-1.5">
          <span className="w-2.5 h-2.5 rounded bg-[#111B37]" />
          Database
        </span>
        <span className="flex items-center gap-1.5">
          <span className="w-2.5 h-2.5 rounded bg-[#2A82E7]" />
          Supertable
        </span>
        <span className="flex items-center gap-1.5">
          <span className="w-2.5 h-2.5 rounded bg-[#8858EA]" />
          Subtable
        </span>
        <span className="flex items-center gap-1.5">
          <span className="w-3 h-0.5 bg-[#64748B] inline-block" />
          CONTAINS / INHERITS_SCHEMA
        </span>
        <span className="flex items-center gap-1.5">
          <span className="w-3 border-b border-dashed border-[#134074] inline-block" />
          BINDS_SOURCE
        </span>
        {onShowObjects && (
          <button
            type="button"
            className="pointer-events-auto font-semibold text-[#2A82E7] hover:underline"
            onClick={onShowObjects}
          >
            All objects as a table
          </button>
        )}
      </div>

      {rawRfNodes.length === 0 && !loading && !isLayouting && (
        <div className="absolute inset-0 z-10 flex items-center justify-center p-6 pointer-events-none">
          <EmptyState title={search ? 'Nothing matches the search' : 'No user databases yet'} className="pointer-events-auto max-w-md">
            {search ? 'Try another name or show system storage.' : 'Create a user database for Managed recording, or show system storage to inspect Operational History.'}
          </EmptyState>
        </div>
      )}

      <div ref={canvasRef} className="w-full h-full relative">
        {isLayouting && (
          <div className="absolute inset-0 bg-white/60 backdrop-blur-xs flex items-center justify-center z-10 pointer-events-none">
            <div className="flex items-center gap-2 text-xs font-semibold text-[#0B2545]">
              <Loader2 className="w-4 h-4 animate-spin text-[#134074]" aria-hidden="true" />
              <span>Arranging the graph…</span>
            </div>
          </div>
        )}
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onNodeClick={handleNodeClick}
          onInit={(instance) => {
            flowRef.current = instance;
          }}
          nodesDraggable
          fitView
          fitViewOptions={FIT_VIEW_OPTIONS}
          minZoom={0.15}
          maxZoom={2.5}
          nodesConnectable={false}
          defaultEdgeOptions={{ type: 'labeled', animated: false }}
          proOptions={{ hideAttribution: true }}
        >
          <Background color="#CBD5E1" gap={20} size={1} />
          <Controls
            showInteractive={false}
            showFitView={false}
            className="!bg-white !border !border-[#E2E8F0] !shadow-sm !rounded-xl overflow-hidden"
          >
            <ControlButton onClick={() => void fitAll()} title="Fit the graph" aria-label="Fit the graph">
              <Maximize className="w-3.5 h-3.5" aria-hidden="true" />
            </ControlButton>
            <ControlButton
              onClick={() => setShowMinimap((value) => !value)}
              title={showMinimap ? 'Hide overview map' : 'Show overview map'}
              aria-label={showMinimap ? 'Hide overview map' : 'Show overview map'}
              aria-pressed={showMinimap}
            >
              <MapIcon className="w-3.5 h-3.5" aria-hidden="true" />
            </ControlButton>
          </Controls>
          {showMinimap && (
            <MiniMap
              position="top-right"
              pannable
              zoomable
              ariaLabel="Overview map"
              className="!top-14 !right-3 !border !border-[#E2E8F0] !rounded-xl !overflow-hidden !shadow-sm"
              nodeColor={(n) => (n.type === 'database' ? '#111B37' : n.type === 'stable' ? '#2A82E7' : '#8858EA')}
            />
          )}
        </ReactFlow>
      </div>
    </div>
  );
};
