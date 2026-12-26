import { catalogSearch } from '../../lib/catalogSearch';
import { edgeBranchPresentation } from '../../components/tree/edgeBranchPresentation';
import { useInstallation } from '../../features/installation';
import { PROTOCOL_LABEL, protocolFromApi } from '../../lib/protocols';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ReactFlow,
  MiniMap,
  Controls,
  ControlButton,
  Background,
  useNodesState,
  useEdgesState,
  MarkerType,
  Node,
  Edge,
  ReactFlowInstance,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Activity, Cable, ChevronLeft, ChevronRight, Crosshair, History, ListTree, Loader2, Map as MapIcon, Maximize, RotateCcw, Search, X } from 'lucide-react';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { useApp } from '../../store/AppContext';
import { useAuth } from '../../features/auth';
import { Button } from '../../components/common/Button';
import { api } from '../../api/client';
import { ResourceNode, SignalItem } from '../../types';
import { resourceTypeLabel } from '../../components/common/ResourceTypeIcon';
import { formatCurrentSignalValue, normalizeQuality, QUALITY_HINT, QUALITY_LABEL } from '../../lib/format';
import { qualityLine, summarizeQualities, useValuesReady } from '../01_Overview/signalSummary';
import { translateApiError } from '../../utils/apiErrors';
import { assetView, signalOwner } from './assetView';
import { ancestorPath } from '../../utils/resourceHierarchy';
import { LoadStateNotice } from '../../components/common/LoadStateNotice';
import { useCatalogSync } from '../../lib/catalogSync';
import { assetViewport, graphMatchView } from './graphMatchView';
import { layoutGraph } from './graphLayout';
import { LabeledEdge, relationVerb } from './LabeledEdge';
import {
  ResourceNodeComponent,
  SignalNodeComponent,
  ConnectionNodeComponent,
  EdgeInfraNodeComponent,
  ModelNodeComponent,
  TelemetryGroupNodeComponent,
} from './CustomNodes';

/**
 * Frame the whole graph: the first paint shows every node with padding, never a clipped edge, even at
 * 1280×800 where a wide hierarchy used to lose its right-hand (data) nodes.
 */
const FIT_ALL_OPTIONS = { padding: 0.14, minZoom: 0.01, maxZoom: 1, duration: 300 };
/** Space kept between revealed nodes and the canvas edge, in screen pixels. */
const REVEAL_MARGIN = 32;
/** Search highlight: matching nodes stand out, the rest fades. */
const SEARCH_MATCH_CLASS = 'outline outline-2 outline-offset-2 outline-[#2A82E7] rounded-lg';
const SEARCH_DIM_CLASS = 'opacity-30';

const nodeTypes = {
  resource: ResourceNodeComponent,
  telemetryGroup: TelemetryGroupNodeComponent,
  signal: SignalNodeComponent,
  connection: ConnectionNodeComponent,
  edgeNode: EdgeInfraNodeComponent,
  model: ModelNodeComponent,
};

const edgeTypes = {
  labeled: LabeledEdge,
};

/** Relations between resources that the structure view does not already draw. */
const CROSS_RELATIONS = new Set(['FEEDS', 'CONNECTED_TO', 'INSTALLED_AT', 'MONITORED_BY', 'PART_OF']);

interface NeighborNode {
  id: string;
  kind?: string;
  label?: string;
  name?: string;
  protocol?: string;
  health?: string;
  status?: string;
  archived_at?: string | null;
  read_only?: boolean;
  mirrored?: boolean;
  owner_kind?: string;
  origin_kind?: string;
  origin_installation_id?: string | null;
  origin_label?: string | null;
  link_status?: string | null;
  fleet_installation_id?: string | null;
  mount_id?: string | null;
  mount_alias?: string | null;
  is_mount_root?: boolean;
}

interface NeighborEdge {
  from: string;
  to: string;
  relation_code: string;
}

interface Expansion {
  nodes: Node[];
  edges: Edge[];
  connections: number;
  models: number;
}

type MirrorAttribution = {
  readOnly?: boolean;
  mirrored?: boolean;
  ownerKind?: string;
  originKind?: string;
  originInstallationId?: string;
  originLabel?: string;
  linkStatus?: string;
  fleetInstallationId?: string;
};

type SelectedEntity =
  | { kind: 'resource'; id: string }
  | { kind: 'telemetryGroup'; resourceId: string }
  | ({ kind: 'connection'; id: string; name: string; protocol: string; health: string } & MirrorAttribution)
  | ({ kind: 'model'; id: string; name: string; status: string } & MirrorAttribution);

type GraphPlace = { focus: string; origin: string; reveal: string; opened: ReadonlySet<string>;
  selection: SelectedEntity | null; viewport?: {x:number;y:number;zoom:number};
  positions: Map<string,{x:number;y:number}> };
const returnPlaces = new Map<string, {place: GraphPlace; query: string}>();

function protocolLabel(value: string): string {
  const key = value.toLowerCase();
  if (key.includes('modbus')) return 'Modbus TCP';
  if (key.includes('opc')) return 'OPC UA';
  if (key.includes('mqtt')) return 'MQTT';
  if (key.includes('websocket') || key === 'ws') return 'WebSocket';
  if (key.includes('http')) return 'HTTP';
  return value ? (protocolFromApi(value) !== 'http' ? PROTOCOL_LABEL[protocolFromApi(value)] : value.toUpperCase()) : '—';
}

function labeledEdge(id: string, source: string, target: string, relation: string, sourceLabel: string, targetLabel: string, color: string): Edge {
  return {
    id,
    source,
    target,
    type: 'labeled',
    // R4-KG-01: screen readers read names, not "Edge from <uuid> to <uuid>".
    ariaLabel: `${sourceLabel || 'Item'} ${relationVerb(relation)} ${targetLabel || 'item'}`,
    markerEnd: { type: MarkerType.ArrowClosed, color },
    data: { relation_code: relation, sourceLabel, targetLabel },
  };
}

function mirrorData(source: NeighborNode | undefined): MirrorAttribution {
  if (!source) return {};
  const mirrored = Boolean(source.mirrored ?? source.read_only);
  if (!mirrored && !source.origin_installation_id && !source.origin_label) return {};
  return {
    readOnly: Boolean(source.read_only || mirrored),
    mirrored,
    ownerKind: String(source.owner_kind || 'EDGE_MIRROR'),
    originKind: String(source.origin_kind || 'EDGE'),
    originInstallationId: source.origin_installation_id ? String(source.origin_installation_id) : undefined,
    originLabel: source.origin_label ? String(source.origin_label) : undefined,
    linkStatus: source.link_status ? String(source.link_status) : undefined,
    fleetInstallationId: source.fleet_installation_id ? String(source.fleet_installation_id) : undefined,
  };
}

/** Convert a /graph/neighbors response into extra nodes/edges hung off the structure graph. */
function buildExpansion(
  payload: { nodes?: NeighborNode[]; edges?: NeighborEdge[] },
  resourceNames: Map<string, string>,
): Expansion {
  const nodesById = new Map((payload.nodes || []).map((node) => [String(node.id), node]));
  const signalOwner = new Map<string, string>();
  for (const edge of payload.edges || []) {
    if (edge.relation_code === 'HAS_SIGNAL') signalOwner.set(String(edge.to), String(edge.from));
  }
  const nodes = new Map<string, Node>();
  const edges = new Map<string, Edge>();
  let connections = 0;
  let models = 0;

  for (const edge of payload.edges || []) {
    const from = String(edge.from);
    const to = String(edge.to);
    if (edge.relation_code === 'COLLECTED_VIA' || edge.relation_code === 'USED_IN') {
      const owner = signalOwner.get(from);
      const target = nodesById.get(to);
      if (!owner || !target || !resourceNames.has(owner)) continue;
      const isConnection = edge.relation_code === 'COLLECTED_VIA';
      const nodeId = `${isConnection ? 'conn' : 'model'}-${to}`;
      const name = String(target.label || target.name || (isConnection ? 'Connection' : 'Data model'));
      const attribution = mirrorData(target.origin_installation_id || target.origin_label ? target : nodesById.get(from) || target);
      if (!nodes.has(nodeId)) {
        if (isConnection) connections += 1;
        else models += 1;
        nodes.set(nodeId, {
          id: nodeId,
          type: isConnection ? 'connection' : 'model',
          position: { x: 0, y: 0 },
          data: isConnection
            ? {
                kind: 'connection',
                id: to,
                label: name,
                protocol: String(target.protocol || ''),
                protocolLabel: protocolLabel(String(target.protocol || '')),
                health: String(target.health || ''),
                ...attribution,
              }
            : { kind: 'model', id: to, label: name, status: String(target.status || ''), ...attribution },
        });
      }
      const groupId = `telemetry-${owner}`;
      const edgeId = `${groupId}->${nodeId}-${edge.relation_code}`;
      if (!edges.has(edgeId)) {
        edges.set(
          edgeId,
          labeledEdge(
            edgeId,
            groupId,
            nodeId,
            edge.relation_code,
            `${resourceNames.get(owner)} data`,
            name,
            isConnection ? '#2563EB' : '#7C3AED',
          ),
        );
      }
      continue;
    }
    if (CROSS_RELATIONS.has(edge.relation_code) && resourceNames.has(from) && resourceNames.has(to)) {
      const edgeId = `${from}->${to}-${edge.relation_code}`;
      edges.set(
        edgeId,
        labeledEdge(edgeId, from, to, edge.relation_code, resourceNames.get(from) || '', resourceNames.get(to) || '', '#64748B'),
      );
    }
  }
  return { nodes: Array.from(nodes.values()), edges: Array.from(edges.values()), connections, models };
}

/** Counts shown on a "Signals" node of the graph (see TelemetryGroupNodeComponent). */
function groupCounts(list: SignalItem[], valuesReady: boolean) {
  const summary = summarizeQualities(list);
  return {
    signalCount: summary.total,
    goodCount: summary.good,
    activeCount: summary.active,
    pausedCount: summary.paused,
    valuesLoading: !valuesReady,
    statusUnknown: summary.noConnection > 0,
  };
}

export const KnowledgeGraphPage: React.FC = () => {
  const { resources: catalogResources, signals, setSelectedResourceId, loadState } = useApp();
  const routerNavigate = useNavigate();
  const { key: historyKey } = useLocation();
  const { state: auth } = useAuth();
  const scope = auth.status === 'authenticated' ? JSON.stringify([auth.user.tenant_id, auth.user.admin_id, auth.user.role, historyKey]) : '';
  const prior = scope ? returnPlaces.get(scope) : undefined;
  const [searchParams, setSearchParams] = useSearchParams();
  const pointId = searchParams.get('pointId') || '';
  const targetOwner = signalOwner(catalogResources, signals, pointId);
  const handledPoint = useRef('');
  const [origin,setOrigin] = useState(prior?.place.origin || '');
  const origins = useMemo(()=>new Map(catalogResources.map(r=>[r.originInstallationId || 'local',r.originLabel || 'Local installation'])),[catalogResources]);
  const resources = useMemo(()=>origin?catalogResources.filter(r=>(r.originInstallationId || 'local')===origin):catalogResources,[catalogResources,origin]);
  const focusParam = searchParams.get('resourceId') || '';

  const [nodes, setNodes, onNodesChange] = useNodesState<Node>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);
  const [selected, setSelected] = useState<SelectedEntity | null>(prior?.place.selection || null);
  const [isLoading, setIsLoading] = useState(false);
  const [layoutTrigger, setLayoutTrigger] = useState(0);
  const [expansions, setExpansions] = useState<Record<string, Expansion>>({});
  const expansionsRef = useRef(expansions);
  expansionsRef.current = expansions;
  const neighborRequests = useRef(new Map<string, AbortController>());
  useEffect(() => {
    const requests = neighborRequests.current;
    return () => { for (const request of requests.values()) request.abort(); requests.clear(); };
  }, []);
  const [expanding, setExpanding] = useState<string | null>(null);
  const [expandError, setExpandError] = useState<string | null>(null);
  const [mapPreference, setMapPreference] = useState<boolean>();
  const showMiniMap = mapPreference ?? (nodes.length > 16 && window.innerWidth >= 1024);
  /** Search: filters/highlights resources by name or code (the graph keeps its layout). */
  const [query, setQuery] = useState(prior?.query || '');
  const nodesRef = useRef<Node[]>([]);
  nodesRef.current = nodes;
  const appliedLayoutTrigger = useRef(0);
  const flowRef = useRef<ReactFlowInstance | null>(null);
  const canvasRef = useRef<HTMLDivElement | null>(null);

  /** Fit button: every node inside the canvas (the canvas excludes the details panel). */
  const fitAll = useCallback(async () => {
    const instance = flowRef.current;
    if (!instance) return;
    await instance.fitView(FIT_ALL_OPTIONS);
  }, []);

  /**
   * Bring the given nodes into the visible canvas without changing the zoom when they fit
   * (R4-KG-01: a node selected or added by "Show in graph" ended up under the details panel).
   */
  const revealNodes = useCallback(async (ids: string[]) => {
    const instance = flowRef.current;
    const canvas = canvasRef.current;
    if (!instance || !canvas || !ids.length) return;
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
  const frameSelection = (id: string, extra: string[]) => {
    const flow = flowRef.current;
    if (!flow) return;
    const group = `telemetry-${id}`;
    if (!flow.getNode(group) || extra.length) return revealNodes([id, group, ...extra]);
    const canvas = canvasRef.current;
    const bounds = flow.getNodesBounds([id, group]);
    return flow.fitView(graphMatchView(id, bounds, canvas?.clientWidth ?? 0, canvas?.clientHeight ?? 0));
  };
  /** Nodes to reveal once the next layout is applied (set by "Show in graph"). */
  const pendingReveal = useRef<string | null>(null);

  const { profile } = useInstallation();
  const branches = useMemo(() => edgeBranchPresentation(resources, profile?.role === 'CENTER'), [resources, profile?.role]);
  const resourceById = useMemo(() => new Map(resources.map((item) => [item.id, item])), [resources]);
  const roots = resources.filter(item => !item.parentId || !resourceById.has(item.parentId));
  const focus = focusParam ? resourceById.get(focusParam) : undefined;

  const [opened, setOpened] = useState<ReadonlySet<string>>(() => prior?.place.opened ?? new Set());
  const toggleSignals = (id: string, open: boolean) => {
    if (!open) collapse(id);
    else if (!opened.has(id)) pendingReveal.current = id;
    setOpened(previous => {
      const next = new Set(previous);
      if (open) next.add(id);
      else next.delete(id);
      return next;
    });
    setSelected(current => open ? { kind: 'telemetryGroup', resourceId: id }
      : current?.kind === 'telemetryGroup' && current.resourceId === id ? null : current);
  };
  useEffect(() => {
    if (!pointId) { handledPoint.current = ''; return; }
    if (!targetOwner || handledPoint.current === pointId) return;
    handledPoint.current = pointId;
    setOrigin('');
    setRevealId(targetOwner);
    toggleSignals(targetOwner, true);
  }, [pointId, targetOwner]);

  const [revealId, setRevealId] = useState(prior?.place.reveal || '');
  const [back,setBack] = useState<GraphPlace[]>([]);
  const restore = useRef<GraphPlace | null>(prior?.place || null);
  const capture = (): GraphPlace => ({ focus:focusParam,origin,reveal:revealId,opened,selection:selected,
    viewport:flowRef.current?.getViewport(),positions:new Map(nodesRef.current.map(n=>[n.id,n.position])) });
  const remember = () => setBack(prev => [...prev.slice(-19), capture()]);
  const navigate = (url: string) => {
    if (scope) {
      returnPlaces.delete(scope);
      if (returnPlaces.size >= 8) returnPlaces.delete(returnPlaces.keys().next().value!);
      const place = capture();
      // Preserve structural selections only; privileged metadata is always resolved afresh.
      if (place.selection?.kind !== 'resource' && place.selection?.kind !== 'telemetryGroup') place.selection = null;
      returnPlaces.set(scope,{place,query});
    }
    routerNavigate(url);
  };
  const goBack = () => {
    const loc=back[back.length-1]; if(!loc)return;
    setBack(back.slice(0,-1));restore.current=loc;
    const params=new URLSearchParams(searchParams);if(loc.focus)params.set('resourceId',loc.focus);else params.delete('resourceId');
    setSearchParams(params,{replace:true});setOrigin(loc.origin);setOpened(loc.opened);
    setRevealId(loc.reveal);setSelected(loc.selection);setLayoutTrigger(n=>n+1);
  };
  const viewResources = useMemo(() => assetView(resources, focus?.id, revealId), [resources, focus, revealId]);

  const viewIds = useMemo(() => new Set(viewResources.map((item) => item.id)), [viewResources]);
  const viewSignals = useMemo(() => signals.filter((s) => viewIds.has(s.resourceId)), [signals, viewIds]);

  const signalsByResource = useMemo(() => {
    const map = new Map<string, SignalItem[]>();
    for (const s of viewSignals) {
      const list = map.get(s.resourceId) || [];
      list.push(s);
      map.set(s.resourceId, list);
    }
    return map;
  }, [viewSignals]);

  // R3-KG-01: no "0 of N good" while the first latest values are still loading.
  const valuesReady = useValuesReady(loadState, signals);
  const viewSummary = useMemo(() => summarizeQualities(viewSignals), [viewSignals]);
  const viewLine = viewSignals.length ? qualityLine(viewSummary, valuesReady)
    : { text: 'No signals in visible branches', tone: 'neutral' as const };

  const resourceNames = useMemo(() => new Map(viewResources.map((item) => [item.id, item.name])), [viewResources]);
  const visibleExpansions = useMemo(
    () => Object.entries(expansions).filter(([resourceId]) => viewIds.has(resourceId)),
    [expansions, viewIds],
  );

  // Search: match resources by name or code, outline the matches and fade the rest (layout untouched).
  const normalizedQuery = query.trim().toLowerCase();
  const matches = useMemo(() => {
    if (!normalizedQuery) return [];
    const match = catalogSearch(normalizedQuery, resources);
    return resources.filter(r => {
      const path:string[]=[];const seen=new Set<string>();let cur:ResourceNode|undefined=r;
      while(cur && !seen.has(cur.id)){seen.add(cur.id);path.push(cur.name,cur.code || '');cur=cur.parentId?resourceById.get(cur.parentId):undefined;}
      return match(r.originLabel,[r.id, r.originInstallationId, ...path].filter(Boolean).join(' '));
    });
  }, [normalizedQuery, resources,resourceById]);
  const matchedIds = useMemo(() => new Set(matches.map(r => r.id)), [matches]);
  const [matchId, setMatchId] = useState<string | null>(null);
  const matchIndex = matches.findIndex(r => r.id === matchId);
  const currentMatch = matches[matchIndex];

  // Topology fingerprint: changes only when the structure, signal ownership or expansions change.
  // Live value updates do not alter it, so the canvas does not re-layout on every sample.
  const topologyFingerprint = useMemo(() => {
    const rPart = viewResources
      .map((r) => `${opened.has(r.id)}:${r.id}:${r.parentId}:${r.name}:${r.code}:${r.type}:${r.mirrored ? 'm' : ''}:${r.originInstallationId || ''}:${r.originLabel || ''}:${r.linkStatus || ''}`)
      .sort()
      .join(';');
    const sPart = viewSignals
      .map((s) => `${s.id}:${s.resourceId}:${s.readOnly ? 'r' : ''}:${s.originInstallationId || ''}`)
      .sort()
      .join(';');
    const ePart = visibleExpansions
      .map(([id, exp]) => `${id}:${exp.nodes.map((n) => n.id).join(',')}:${exp.edges.length}`)
      .sort()
      .join(';');
    return `${focus?.id || ''}#${rPart}#${sPart}#${ePart}`;
  }, [viewResources, viewSignals, visibleExpansions, focus, opened]);

  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        if (viewResources.length === 0) {
          setNodes([]);
          setEdges([]);
          return;
        }
        const rawNodes: Node[] = viewResources.map((r) => ({
          id: r.id,
          type: 'resource',
          position: { x: 0, y: 0 },
          data: {
            label: r.name,
            name: r.name,
            code: r.code,
            type: r.type,
            type_key: r.type,
            isCenter: r.id === focus?.id,
            signalCount: signalsByResource.get(r.id)?.length ?? 0,
            signalsOpen: opened.has(r.id),
            onToggleSignals: () => toggleSignals(r.id, !opened.has(r.id)),
            readOnly: Boolean(r.readOnly || r.mirrored),
            mirrored: Boolean(r.mirrored),
            ownerKind: r.ownerKind,
            originKind: r.originKind,
            originInstallationId: r.originInstallationId,
            originLabel: r.originLabel,
            branch: branches.get(r.id),
            onDoubleClick: () => focusOn(r.id),
            linkStatus: r.linkStatus,
            fleetInstallationId: r.fleetInstallationId,
            mountAlias: r.mountAlias,
            isMountRoot: r.isMountRoot,
          },
        }));
        const rawEdges: Edge[] = [];
        for (const r of viewResources) {
          const parent = r.parentId ? resourceById.get(r.parentId) : undefined;
          if (parent && viewIds.has(parent.id)) {
            rawEdges.push(labeledEdge(`${parent.id}->${r.id}-CONTAINS`, parent.id, r.id, 'CONTAINS', parent.name, r.name, '#134074'));
          }
        }
        // Data nodes follow the resource order (Map iteration order is insertion order, not sorted).
        const dataOrder = viewResources.filter((r) => opened.has(r.id) && signalsByResource.has(r.id)).map((r) => r.id);
        dataOrder.forEach((resId) => {
          const list = signalsByResource.get(resId) || [];
          const res = resourceById.get(resId);
          const groupId = `telemetry-${resId}`;
          rawNodes.push({
            id: groupId,
            type: 'telemetryGroup',
            position: { x: 0, y: 0 },
            data: {
              kind: 'telemetryGroup',
              resourceId: resId,
              resourceName: res?.name || '',
              ...groupCounts(list, valuesReady),
            },
          });
          rawEdges.push(labeledEdge(`${resId}->${groupId}-HAS_SIGNAL`, resId, groupId, 'HAS_SIGNAL', res?.name || '', 'Signals', '#10B981'));
        });
        const nodeIds = new Set(rawNodes.map((n) => n.id));
        for (const [, exp] of visibleExpansions) {
          for (const node of exp.nodes) {
            if (!nodeIds.has(node.id)) {
              nodeIds.add(node.id);
              rawNodes.push(node);
            }
          }
        }
        const edgeIds = new Set(rawEdges.map((e) => e.id));
        for (const [, exp] of visibleExpansions) {
          for (const edge of exp.edges) {
            if (!edgeIds.has(edge.id) && nodeIds.has(edge.source) && nodeIds.has(edge.target)) {
              edgeIds.add(edge.id);
              rawEdges.push(edge);
            }
          }
        }

        // Keep the user's arrangement unless new nodes appeared or Reset layout was pressed.
        const resetRequested = appliedLayoutTrigger.current !== layoutTrigger;
        const current = nodesRef.current;
        if (!resetRequested && current.length > 0) {
          const positions = new Map(current.map((n) => [n.id, n.position]));
          if (rawNodes.every((n) => positions.has(n.id))) {
            setNodes(rawNodes.map((n) => ({ ...n, position: positions.get(n.id) || n.position })));
            setEdges(rawEdges);
            const reveal = pendingReveal.current;
            pendingReveal.current = null;
            if (reveal) {
              const extra = expansionsRef.current[reveal]?.nodes.map((node) => node.id) || [];
              window.setTimeout(() => {
                if (active) void frameSelection(reveal, extra);
              }, 60);
            }
            return;
          }
        }

        setIsLoading(true);
        const layouted = await layoutGraph(rawNodes, rawEdges, 'RIGHT');
        if (!active) return;
        appliedLayoutTrigger.current = layoutTrigger;
        const saved=restore.current;restore.current=null;
        const anchors=saved?.positions || (!resetRequested?new Map(current.map(n=>[n.id,n.position])):new Map());
        const occupied=[...anchors.values()];
        const placed=layouted.nodes.map(n=>{
          const pinned=anchors.get(n.id);if(pinned)return {...n,position:pinned};
          const parent = n.type === 'telemetryGroup' ? anchors.get(String(n.data.resourceId)) : undefined;
          const pos = parent ? { x: parent.x + 304, y: parent.y } : { ...n.position };
          while(anchors.size && occupied.some(other=>Math.abs(pos.x-other.x)<235 && Math.abs(pos.y-other.y)<106))pos.y+=110;
          occupied.push(pos);return {...n,position:pos};
        });
        setNodes(placed);
        setEdges(layouted.edges);
        // Wait for this topology to reach React Flow. Its automatic first fit otherwise
        // competes with signal navigation and can shrink a selected node back to a dot.
        const frame = (attempt: number) => {
          if (!active) return;
          const flow = flowRef.current;
          const canvas = canvasRef.current;
          const reveal = pendingReveal.current;
          const anchor = focus?.id ?? roots[0]?.id ?? placed[0]?.id;
          if (!canvas?.clientWidth || !flow?.viewportInitialized || !flow.getNode(anchor)
              || (reveal && opened.has(reveal) && !flow.getNode(`telemetry-${reveal}`))) {
            if (attempt < 60) requestAnimationFrame(() => frame(attempt + 1));
            return;
          }
          pendingReveal.current = null;
          if (saved?.viewport) {
            void flow.setViewport(saved.viewport);
          } else if (reveal) {
            const extra = expansionsRef.current[reveal]?.nodes.map(node => node.id) || [];
            void frameSelection(reveal, extra);
          } else if (resetRequested || !current.length) {
            const bounds = flow.getNodesBounds(placed.map(node => node.id));
            void flow.setViewport(assetViewport(bounds, flow.getNodesBounds([anchor]), canvas.clientWidth, canvas.clientHeight));
          }
        };
        requestAnimationFrame(() => frame(0));
      } catch (err) {
        console.error('Failed to lay out the knowledge graph', err);
      } finally {
        if (active) setIsLoading(false);
      }
    })();
    return () => {
      active = false;
    };
    // The fingerprint captures every structural input; values are patched by the effect below.
  }, [topologyFingerprint, layoutTrigger]);

  // Re-apply the search highlight after any value patch, expansion or layout change.
  useEffect(() => {
    const searching = Boolean(normalizedQuery);
    setNodes((prev) => {
      let changed = false;
      const next = prev.map((node) => {
        if (node.type !== 'resource') return node;
        const wanted = !searching ? '' : matchedIds.has(node.id) ? SEARCH_MATCH_CLASS : SEARCH_DIM_CLASS;
        if ((node.className || '') === wanted) return node;
        changed = true;
        return { ...node, className: wanted };
      });
      return changed ? next : prev;
    });
  }, [normalizedQuery, matchedIds, topologyFingerprint, setNodes]);

  const jumpToMatch = (step: number) => {
    const graph = flowRef.current;
    if (!graph || !matches.length) return;
    const index = matchIndex < 0 ? (step > 0 ? 0 : matches.length - 1) : (matchIndex + step + matches.length) % matches.length;
    const { id } = matches[index];
    setMatchId(id);
    if (!viewIds.has(id)) {
      remember();
      pendingReveal.current = id;
      setRevealId(id);
      setSelected(null);
      return;
    }
    setSelected(null);
    const canvas = canvasRef.current;
    const group = graph.getNode(`telemetry-${id}`);
    const pair = group ? graph.getNodesBounds([id, group.id]) : null;
    void graph.fitView(graphMatchView(id, pair, canvas?.clientWidth ?? 0, canvas?.clientHeight ?? 0));
  };

  // Live quality counts on data nodes, without re-layout.
  const currentGroupCounts = useRef({signalsByResource, valuesReady});
  currentGroupCounts.current = {signalsByResource, valuesReady};
  useEffect(() => {
    const update = () => setNodes(prev => {
      let changed = false;
      const next = prev.map(node => {
        if (node.type !== 'telemetryGroup') return node;
        const state = currentGroupCounts.current;
        const signals = state.signalsByResource.get(String(node.data?.resourceId || '')) || [];
        const counts = groupCounts(signals, state.valuesReady);
        if ((Object.keys(counts) as Array<keyof typeof counts>).every(key => node.data?.[key] === counts[key])) return node;
        changed = true;
        return { ...node, data: { ...node.data, ...counts } };
      });
      return changed ? next : prev;
    });
    const timer=window.setInterval(update,1200);
    return ()=>window.clearInterval(timer);
  },[setNodes]);

  const handleNodeClick = (_: React.MouseEvent, node: Node) => {
    const data = (node.data || {}) as Record<string, unknown>;
    if (node.type === 'resource') setSelected({ kind: 'resource', id: node.id });
    else if (node.type === 'telemetryGroup') setSelected({ kind: 'telemetryGroup', resourceId: String(data.resourceId || '') });
    else if (node.type === 'connection')
      setSelected({
        kind: 'connection',
        id: String(data.id || ''),
        name: String(data.label || ''),
        protocol: String(data.protocolLabel || ''),
        health: String(data.health || ''),
        readOnly: Boolean(data.readOnly || data.mirrored),
        mirrored: Boolean(data.mirrored),
        ownerKind: data.ownerKind ? String(data.ownerKind) : undefined,
        originKind: data.originKind ? String(data.originKind) : undefined,
        originInstallationId: data.originInstallationId ? String(data.originInstallationId) : undefined,
        originLabel: data.originLabel ? String(data.originLabel) : undefined,
        linkStatus: data.linkStatus ? String(data.linkStatus) : undefined,
        fleetInstallationId: data.fleetInstallationId ? String(data.fleetInstallationId) : undefined,
      });
    else if (node.type === 'model')
      setSelected({
        kind: 'model',
        id: String(data.id || ''),
        name: String(data.label || ''),
        status: String(data.status || ''),
        readOnly: Boolean(data.readOnly || data.mirrored),
        mirrored: Boolean(data.mirrored),
        ownerKind: data.ownerKind ? String(data.ownerKind) : undefined,
        originKind: data.originKind ? String(data.originKind) : undefined,
        originInstallationId: data.originInstallationId ? String(data.originInstallationId) : undefined,
        originLabel: data.originLabel ? String(data.originLabel) : undefined,
        linkStatus: data.linkStatus ? String(data.linkStatus) : undefined,
        fleetInstallationId: data.fleetInstallationId ? String(data.fleetInstallationId) : undefined,
      });
  };

  const loadNeighbors = useCallback(async (resourceId: string, reveal: boolean) => {
    neighborRequests.current.get(resourceId)?.abort();
    const controller = new AbortController();
    neighborRequests.current.set(resourceId, controller);
    if (reveal) { setExpanding(resourceId); setExpandError(null); }
    try {
      const payload = await api<{ nodes?: NeighborNode[]; edges?: NeighborEdge[] }>(
        `/api/v1/graph/neighbors?resource_id=${encodeURIComponent(resourceId)}&depth=2&include_data=true`,
        { signal: controller.signal },
      );
      if (controller.signal.aborted) return;
      const live = (payload.nodes || []).filter(node => !node.archived_at);
      const expansion = buildExpansion({ nodes: live, edges: payload.edges }, resourceNames);
      if (reveal) pendingReveal.current = resourceId;
      setExpansions(prev => ({ ...prev, [resourceId]: expansion }));
    } catch (caught) {
      if (controller.signal.aborted) return;
      setExpandError(translateApiError(caught));
      setExpansions(prev => {
        if (!prev[resourceId]) return prev;
        const next = { ...prev }; delete next[resourceId]; return next;
      });
    } finally {
      if (neighborRequests.current.get(resourceId) === controller) {
        neighborRequests.current.delete(resourceId);
        setExpanding(prev => prev === resourceId ? null : prev);
      }
    }
  }, [resourceNames]);

  const expand = (id: string) => {
    if (signalsByResource.has(id) && !opened.has(id)) toggleSignals(id, true);
    return loadNeighbors(id, true);
  };
  useEffect(() => {
    for (const [id, request] of neighborRequests.current) {
      if (!viewIds.has(id)) {
        request.abort();
        neighborRequests.current.delete(id);
        setExpanding(prev => prev === id ? null : prev);
      }
    }
  }, [viewIds]);
  const refreshExpansions = useCallback(async () => {
    await Promise.all(Object.keys(expansionsRef.current)
      .filter(id => viewIds.has(id))
      .map(id => loadNeighbors(id, false)));
  }, [viewIds, loadNeighbors]);

  useCatalogSync(['resources', 'signals', 'data_models', 'edge'], () => {
    void refreshExpansions();
  });

  // Keep the selected node visible when the details panel opens and narrows the canvas (R4-KG-01).
  const selectedNodeId = !selected
    ? null
    : selected.kind === 'resource'
      ? selected.id
      : selected.kind === 'telemetryGroup'
        ? `telemetry-${selected.resourceId}`
        : selected.kind === 'connection'
          ? `conn-${selected.id}`
          : `model-${selected.id}`;
  useEffect(() => {
    if (!selectedNodeId || pendingReveal.current) return;
    // Two frames: the panel is rendered and the canvas has its new width before measuring.
    let frame = window.requestAnimationFrame(() => {
      frame = window.requestAnimationFrame(() => void revealNodes([selectedNodeId]));
    });
    return () => window.cancelAnimationFrame(frame);
  }, [selectedNodeId, revealNodes]);

  // Escape closes the details panel (unless a dialog is open or focus is in a text field).
  useEffect(() => {
    if (!selected) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || document.querySelector('[aria-modal="true"]')) return;
      const el = document.activeElement as HTMLElement | null;
      if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable)) return;
      setSelected(null);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [selected]);

  const collapse = (resourceId: string) => {
    neighborRequests.current.get(resourceId)?.abort();
    neighborRequests.current.delete(resourceId);
    setExpanding(prev => prev === resourceId ? null : prev);
    setExpansions((prev) => {
      const next = { ...prev };
      delete next[resourceId];
      return next;
    });
  };

  const focusOn = (resourceId: string | null) => {
    remember();
    const next = new URLSearchParams(searchParams);
    if (resourceId) next.set('resourceId', resourceId);
    else next.delete('resourceId');
    setRevealId('');
    next.delete('pointId');
    setSearchParams(next);
    setLayoutTrigger((value) => value + 1);
  };

  const openInHierarchy = (resourceId: string) => {
    setSelectedResourceId(resourceId);
    navigate(`/factory/structure?resourceId=${encodeURIComponent(resourceId)}`);
  };

  // ---- header content (all real data) ----
  const focusPath = focus
    ? ancestorPath(resources, focus.id)
        .map((id) => resourceById.get(id))
        .filter(Boolean) as ResourceNode[]
    : [];
  const groupCount = signalsByResource.size;
  const signalTotal = viewSignals.length;

  if (resources.length === 0 && loadState !== 'ready') {
    return (
      <div className="space-y-3">
        <h1 className="fx-page-title">Knowledge Graph</h1>
        <div className="fx-card border border-[#E3EAF3]">
          <LoadStateNotice subject="the asset model" />
        </div>
      </div>
    );
  }

  if (resources.length === 0) {
    return (
      <div className="space-y-3">
        <h1 className="fx-page-title">Knowledge Graph</h1>
        <p className="fx-page-subtitle">
          The graph is drawn from the asset model. Add a top-level resource and the levels below it in Asset
          Hierarchy first.
        </p>
        <Button
          type="button"
          variant="primary"
          icon={<ListTree className="w-4 h-4" aria-hidden="true" />}
          onClick={() => navigate('/factory/structure')}
        >
          Open Asset Hierarchy
        </Button>
      </div>
    );
  }

  const drawerResource =
    selected?.kind === 'resource'
      ? resourceById.get(selected.id)
      : selected?.kind === 'telemetryGroup'
        ? resourceById.get(selected.resourceId)
        : undefined;
  const drawerSignals = drawerResource ? signalsByResource.get(drawerResource.id) ?? [] : [];
  const showSignals = !!drawerResource && opened.has(drawerResource.id);
  const drawerExpansion = drawerResource ? expansions[drawerResource.id] : undefined;
  const drawerPath = drawerResource
    ? (ancestorPath(resources, drawerResource.id)
        .map((id) => resourceById.get(id)?.name)
        .filter(Boolean) as string[]).join(' › ')
    : '';
  // Historian reads signal series: open the resource's first signal, or the explorer itself.
  const historianHref = drawerSignals.length === 1
    ? `/historian/historian?source_id=${encodeURIComponent(drawerSignals[0].id)}&kind=signal&range=1h`
    : '/historian/historian';

  return (
    <div className="space-y-4 animate-in fade-in duration-200 pb-8">
      <div className="flex flex-col lg:flex-row lg:items-end justify-between gap-4">
        <div className="min-w-0">
          <nav aria-label="Graph scope" className="flex flex-wrap items-center gap-1 mb-1 text-xs text-[#64748B]">
            {focus ? (
              <>
                <button type="button" onClick={() => focusOn(null)} className="hover:underline">
                  Whole model
                </button>
                {focusPath.map((item) => (
                  <React.Fragment key={item.id}>
                    <ChevronRight className="w-3 h-3 text-[#CBD5E1]" aria-hidden="true" />
                    {item.id === focus.id ? (
                      <span className="font-semibold text-[#334568]">{item.name}</span>
                    ) : (
                      <button type="button" onClick={() => focusOn(item.id)} className="hover:underline">
                        {item.name}
                      </button>
                    )}
                  </React.Fragment>
                ))}
              </>
            ) : (
              <span>{roots.length === 1 ? roots[0].name : `${roots.length} top-level resources`}</span>
            )}
          </nav>
          <h1 className="fx-page-title">{focus ? `Knowledge Graph: ${focus.name}` : 'Knowledge Graph'}</h1>
            <p className="fx-page-subtitle">
              Visible in tree · {viewResources.length} {viewResources.length === 1 ? 'resource' : 'resources'} · {groupCount}{' '}
              {groupCount === 1 ? 'resource with data' : 'resources with data'} · {signalTotal}{' '}
              {signalTotal === 1 ? 'signal' : 'signals'}
            </p>
            <p className="text-xs text-fx-muted">Select Signals on an asset to see its readings.</p>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <div className="relative">
            <Search className="w-3.5 h-3.5 absolute left-2.5 top-2.5 text-[#94A3B8]" aria-hidden="true" />
            <input
              type="search"
              value={query}
              onChange={(event) => { setQuery(event.target.value); setMatchId(null); }}
              onKeyDown={(event) => {
                if (event.key !== 'Enter' || event.nativeEvent.isComposing) return;
                event.preventDefault();
                jumpToMatch(event.shiftKey ? -1 : 1);
              }}
              aria-label="Find a resource in the graph by name or code"
              placeholder="Find asset or Edge…"
              className="h-8 w-48 pl-8 pr-9 rounded-xl border border-[#CBD5E1] bg-white text-xs font-semibold text-[#0B2545] placeholder:font-normal placeholder:text-[#94A3B8] focus:outline-none focus:ring-2 focus:ring-[#2A82E7]/20 focus:border-[#2A82E7]"
            />
            {normalizedQuery && (
              <span
                aria-live="polite"
                title={`${matchedIds.size} matching resource(s)`}
                className="absolute right-2 top-1.5 px-1 rounded text-[10px] font-bold text-[#475569] bg-[#F1F5F9]"
              >
                {matchIndex < 0 ? matches.length : (matchIndex + 1) + '/' + matches.length}
              </span>
            )}
          </div>
          {normalizedQuery && (
            <div className="flex items-center gap-1 text-xs text-slate-700">
              <button type="button" aria-label="Previous graph match" title="Previous (Shift+Enter)"
                disabled={!matches.length} onClick={() => jumpToMatch(-1)}
                className="rounded border border-slate-300 bg-white p-1.5 hover:bg-slate-100 disabled:opacity-50">
                <ChevronLeft size={16} />
              </button>
              <button type="button" aria-label="Next graph match" title="Next (Enter)"
                disabled={!matches.length} onClick={() => jumpToMatch(1)}
                className="rounded border border-slate-300 bg-white p-1.5 hover:bg-slate-100 disabled:opacity-50">
                <ChevronRight size={16} />
              </button>
              <span aria-live="polite" className="max-w-52 truncate">
                {currentMatch ? [currentMatch.originLabel, currentMatch.name].filter(Boolean).join(' · ')
                  : matches.length ? 'Enter to zoom' : 'No matches'}
              </span>
            </div>
          )}
          <div
            role="status"
            aria-busy={viewLine.tone === 'loading' || undefined}
            className={`flex items-center gap-2 px-3 py-1.5 rounded-xl border text-xs font-semibold ${
              viewLine.tone === 'good'
                ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
                : viewLine.tone === 'warning'
                  ? 'bg-amber-50 border-amber-200 text-amber-800'
                  : 'bg-slate-50 border-slate-200 text-slate-600'
            }`}
          >
            {viewLine.tone === 'loading' ? (
              <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
            ) : (
              <Activity className="w-4 h-4" aria-hidden="true" />
            )}
            <span>{viewLine.text}</span>
          </div>
          {focus && (
            <button
              type="button"
              onClick={() => focusOn(null)}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-[#CBD5E1] bg-white hover:bg-slate-50 text-xs font-semibold text-[#0B2545]"
            >
              Show whole model
            </button>
          )}
          <button
            type="button"
            onClick={() => setLayoutTrigger((prev) => prev + 1)}
            title="Arrange the graph automatically again"
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-[#CBD5E1] bg-white hover:bg-slate-50 text-xs font-semibold text-[#0B2545]"
          >
            <RotateCcw className="w-3.5 h-3.5" aria-hidden="true" />
            <span>Reset layout</span>
          </button>
        </div>
      </div>

      <nav aria-label="Graph navigation" className="flex flex-wrap gap-2">
        <Button type="button" size="sm" variant="secondary" disabled={!back.length} onClick={goBack}>Back</Button>
        <select className="h-8 rounded-control border border-[#D4DFEC] bg-white px-2 text-[12px] text-[#334568]" aria-label="Graph origin" value={origin} onChange={e=>{remember();setOrigin(e.target.value);setRevealId('');setOpened(new Set());setSelected(null);
          setLayoutTrigger(value => value + 1);setSearchParams({}, {replace: true});}}>
          <option value="">All origins</option>{[...origins].map(([id,label])=><option key={id} value={id}>{label}</option>)}</select>
      </nav>
      {pointId && loadState === 'ready' && !targetOwner && (
        <p role="status" className="text-xs text-fx-muted">This signal has no visible asset in the current catalog.</p>
      )}
      {focusParam && !focus && (
        <p role="status" className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
          The requested resource is not in the model (it may have been archived). Showing the whole model.
        </p>
      )}

      <div className="relative h-[560px] md:h-[720px] rounded-2xl border border-[#CBD5E1] bg-[#F8FAFC] shadow-sm overflow-hidden flex">
        <div ref={canvasRef} className="flex-1 h-full relative">
          {isLoading && (
            <div className="absolute inset-0 bg-white/70 backdrop-blur-xs flex items-center justify-center z-10">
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
            onPaneClick={() => setSelected(null)}
            onInit={(instance) => {
              flowRef.current = instance;
            }}
            nodesDraggable
            minZoom={0.01}
            onlyRenderVisibleElements={nodes.length > 250}
            maxZoom={2.5}
            defaultEdgeOptions={{ type: 'labeled' }}
          >
            <Background color="#CBD5E1" gap={20} size={1} />
            <Controls
              showFitView={false}
              className="!bg-white !border !border-[#E2E8F0] !shadow-sm !rounded-xl overflow-hidden"
            >
              <ControlButton onClick={() => void fitAll()} title="Fit the graph" aria-label="Fit the graph">
                <Maximize className="w-3.5 h-3.5" aria-hidden="true" />
              </ControlButton>
              <ControlButton
                onClick={() => setMapPreference(!showMiniMap)}
                title={showMiniMap ? 'Hide overview map' : 'Show overview map'}
                aria-label={showMiniMap ? 'Hide overview map' : 'Show overview map'}
                aria-pressed={showMiniMap}
              >
                <MapIcon className="w-3.5 h-3.5" aria-hidden="true" />
              </ControlButton>
            </Controls>
            {showMiniMap && (
              <MiniMap
                position="top-right"
                pannable
                zoomable
                ariaLabel="Overview map"
                nodeColor={(node) => {
                  if (node.type === 'telemetryGroup') return '#10B981';
                  if (node.type === 'connection') return '#3B82F6';
                  if (node.type === 'model') return '#7C3AED';
                  return '#64748B';
                }}
                className="!border !border-[#E2E8F0] !rounded-xl !overflow-hidden !shadow-sm"
              />
            )}
          </ReactFlow>

          <div className="absolute bottom-3 left-14 bg-white/95 backdrop-blur-sm px-3 py-1.5 rounded-xl border border-[#E2E8F0] shadow-sm flex flex-wrap items-center gap-3 text-[11px] font-medium text-[#475569] pointer-events-none">
            <span className="flex items-center gap-1.5">
              <span className="w-2.5 h-2.5 rounded bg-[#64748B]" />
              Resource (contains)
            </span>
            <span className="flex items-center gap-1.5">
              <span className="w-2.5 h-2.5 rounded bg-[#10B981]" />
              Signals (has data)
            </span>
            {(viewResources.some((r) => r.mirrored) ||
              viewSignals.some((s) => s.mirrored) ||
              visibleExpansions.some(([, exp]) => exp.nodes.some((node) => Boolean(node.data?.mirrored)))) && (
              <span className="flex items-center gap-1.5">
                <span className="w-2.5 h-2.5 rounded bg-slate-200 border border-dashed border-slate-500" />
                Edge mirror (read-only)
              </span>
            )}
            {visibleExpansions.some(([, exp]) => exp.connections + exp.models > 0) && (
              <>
                <span className="flex items-center gap-1.5">
                  <span className="w-2.5 h-2.5 rounded bg-[#3B82F6]" />
                  Connection (collected via)
                </span>
                <span className="flex items-center gap-1.5">
                  <span className="w-2.5 h-2.5 rounded bg-[#7C3AED]" />
                  Data model (used in)
                </span>
              </>
            )}
          </div>
        </div>

        {selected && (
          <aside
            aria-label="Details"
            className="absolute inset-0 w-full md:relative md:inset-auto md:w-96 bg-white border-l border-[#E2E8F0] h-full flex flex-col p-4 shadow-xl z-20 animate-in slide-in-from-right duration-200 overflow-y-auto"
          >
            <div className="flex items-start justify-between gap-2 pb-3 border-b border-[#E2E8F0]">
              <div className="min-w-0">
                <span className="text-[10px] uppercase px-2 py-0.5 rounded bg-[#F1F5F9] text-[#475569] font-semibold">
                  {selected.kind === 'resource' && drawerResource
                    ? resourceTypeLabel(drawerResource.type)
                    : selected.kind === 'telemetryGroup'
                      ? 'Signals'
                      : selected.kind === 'connection'
                        ? 'Connection'
                        : 'Data model'}
                </span>
                <h2 className="text-sm font-bold text-[#0B2545] mt-1 break-words">
                  {selected.kind === 'connection' || selected.kind === 'model'
                    ? selected.name
                    : selected.kind === 'telemetryGroup'
                      ? `Signals of ${drawerResource?.name || ''}`
                      : drawerResource?.name}
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setSelected(null)}
                aria-label="Close details"
                className="p-1 rounded-md text-[#64748B] hover:text-[#0B2545] hover:bg-[#E2E8F0] transition-colors"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {selected.kind === 'connection' && (
              <div className="mt-3 space-y-3 text-xs">
                <div className="p-3 rounded-xl bg-[#F8FAFC] border border-[#E2E8F0] space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="text-[#64748B]">Protocol</span>
                    <span className="font-semibold text-[#0B2545]">{selected.protocol || '—'}</span>
                  </div>
                  <div className="flex items-center justify-between">
                    <span className="text-[#64748B]">Health</span>
                    <span className="font-semibold text-[#0B2545] capitalize">{selected.health.toLowerCase() || '—'}</span>
                  </div>
                </div>
                {selected.mirrored && (
                  <div className="p-3 rounded-xl bg-slate-50 border border-dashed border-slate-300 space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#64748B]">Access</span>
                      <span className="font-semibold text-[#334568]">Read-only Edge mirror</span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#64748B]">Origin Edge</span>
                      <span className="font-semibold text-[#0B2545]">{selected.originLabel || selected.fleetInstallationId || '—'}</span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#64748B]">Link status</span>
                      <span className="font-semibold text-[#0B2545]">{selected.linkStatus || '—'}</span>
                    </div>
                    {selected.originInstallationId && (
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[#64748B]">Origin installation</span>
                        <span className="font-mono text-[10px] text-[#0B2545] break-all text-right">{selected.originInstallationId}</span>
                      </div>
                    )}
                  </div>
                )}
                {selected.mirrored && selected.fleetInstallationId && (
                  <button
                    type="button"
                    onClick={() => navigate(`/edge/instances/${encodeURIComponent(selected.fleetInstallationId || '')}`)}
                    className="w-full h-8 rounded-lg border border-[#CBD5E1] bg-white hover:bg-slate-50 text-xs font-semibold text-[#134074]"
                  >
                    Open Origin Edge
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => navigate('/collector/connections')}
                  className="w-full h-8 rounded-lg border border-[#CBD5E1] bg-white hover:bg-slate-50 text-xs font-semibold text-[#0B2545]"
                >
                  Open Connections
                </button>
              </div>
            )}

            {selected.kind === 'model' && (
              <div className="mt-3 space-y-3 text-xs">
                <div className="p-3 rounded-xl bg-[#F8FAFC] border border-[#E2E8F0] flex items-center justify-between">
                  <span className="text-[#64748B]">Status</span>
                  <span className="font-semibold text-[#0B2545] capitalize">{selected.status.toLowerCase() || '—'}</span>
                </div>
                {selected.mirrored && (
                  <div className="p-3 rounded-xl bg-slate-50 border border-dashed border-slate-300 space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#64748B]">Access</span>
                      <span className="font-semibold text-[#334568]">Read-only Edge mirror</span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#64748B]">Origin Edge</span>
                      <span className="font-semibold text-[#0B2545]">{selected.originLabel || selected.fleetInstallationId || '—'}</span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[#64748B]">Link status</span>
                      <span className="font-semibold text-[#0B2545]">{selected.linkStatus || '—'}</span>
                    </div>
                  </div>
                )}
                {selected.mirrored && selected.fleetInstallationId && (
                  <button
                    type="button"
                    onClick={() => navigate(`/edge/instances/${encodeURIComponent(selected.fleetInstallationId || '')}`)}
                    className="w-full h-8 rounded-lg border border-[#CBD5E1] bg-white hover:bg-slate-50 text-xs font-semibold text-[#134074]"
                  >
                    Open Origin Edge
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => navigate(selected.id ? `/models?model=${encodeURIComponent(selected.id)}` : '/models')}
                  className="w-full h-8 rounded-lg border border-[#CBD5E1] bg-white hover:bg-slate-50 text-xs font-semibold text-[#0B2545]"
                >
                  Open data model
                </button>
              </div>
            )}

            {drawerResource && (selected.kind === 'resource' || selected.kind === 'telemetryGroup') && (
              <div className="mt-3 space-y-3 text-xs">
                {selected.kind === 'resource' && (
                  <div className="p-3 rounded-xl bg-[#F8FAFC] border border-[#E2E8F0] space-y-2">
                    <div className="flex items-center justify-between gap-3">
                      <span className="text-[#64748B]">Code</span>
                      <span className="font-mono font-semibold text-[#0B2545] break-all text-right">{drawerResource.code}</span>
                    </div>
                    {drawerResource.parentId && resourceById.get(drawerResource.parentId) && (
                      <div className="flex items-center justify-between gap-3">
                        <span className="text-[#64748B]">Parent</span>
                        <span className="font-semibold text-[#0B2545] text-right break-words">
                          {resourceById.get(drawerResource.parentId)?.name}
                        </span>
                      </div>
                    )}
                    <div className="flex items-center justify-between gap-3">
                      <span className="text-[#64748B]">Sub-units</span>
                      <span className="font-semibold text-[#0B2545]">
                        {resources.filter((item) => item.parentId === drawerResource.id).length}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-3">
                      <span className="text-[#64748B]">Signals</span>
                      <span className="font-semibold text-[#0B2545]">{drawerSignals.length}</span>
                    </div>
                    <div className="pt-2 border-t border-[#E2E8F0]">
                      <span className="text-[#64748B] block">Path</span>
                      <span className="font-semibold text-[#0B2545] break-words">{drawerPath || '—'}</span>
                    </div>
                    {drawerResource.mirrored && (
                      <div className="pt-2 border-t border-dashed border-slate-300 space-y-2">
                        <div className="flex items-center justify-between gap-3">
                          <span className="text-[#64748B]">Access</span>
                          <span className="font-semibold text-[#334568]">Read-only Edge mirror</span>
                        </div>
                        <div className="flex items-center justify-between gap-3">
                          <span className="text-[#64748B]">Origin Edge</span>
                          <span className="font-semibold text-[#0B2545] text-right break-words">
                            {drawerResource.originLabel || drawerResource.edgeLabel || '—'}
                          </span>
                        </div>
                        <div className="flex items-center justify-between gap-3">
                          <span className="text-[#64748B]">Link status</span>
                          <span className="font-semibold text-[#0B2545]">{drawerResource.linkStatus || '—'}</span>
                        </div>
                        {drawerResource.originInstallationId && (
                          <div className="flex items-center justify-between gap-3">
                            <span className="text-[#64748B]">Origin installation</span>
                            <span className="font-mono text-[10px] text-[#0B2545] break-all text-right">
                              {drawerResource.originInstallationId}
                            </span>
                          </div>
                        )}
                        {drawerResource.mountAlias && (
                          <div className="flex items-center justify-between gap-3">
                            <span className="text-[#64748B]">Mount alias</span>
                            <span className="font-semibold text-[#0B2545] text-right break-words">{drawerResource.mountAlias}</span>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}

                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() => openInHierarchy(drawerResource.id)}
                    className="h-8 rounded-lg border border-[#CBD5E1] bg-white hover:bg-slate-50 text-xs font-semibold text-[#0B2545] inline-flex items-center justify-center gap-1.5"
                  >
                    <ListTree className="w-3.5 h-3.5" aria-hidden="true" />
                    Asset Hierarchy
                  </button>
                  <button
                    type="button"
                    onClick={() => focusOn(drawerResource.id)}
                    disabled={focus?.id === drawerResource.id}
                    className="h-8 rounded-lg border border-[#CBD5E1] bg-white hover:bg-slate-50 text-xs font-semibold text-[#0B2545] inline-flex items-center justify-center gap-1.5 disabled:opacity-50"
                  >
                    <Crosshair className="w-3.5 h-3.5" aria-hidden="true" />
                    Focus here
                  </button>
                  <button
                    type="button"
                    onClick={() => navigate(`/collector/signals?resourceId=${encodeURIComponent(drawerResource.id)}`)}
                    className="h-8 rounded-lg border border-[#CBD5E1] bg-white hover:bg-slate-50 text-xs font-semibold text-[#0B2545] inline-flex items-center justify-center gap-1.5"
                  >
                    <Activity className="w-3.5 h-3.5" aria-hidden="true" />
                    Signals
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      if (drawerSignals.length <= 1) return navigate(historianHref);
                      toggleSignals(drawerResource.id, true);
                      requestAnimationFrame(() => document.getElementById('graph-resource-series')?.focus());
                    }}
                    title={
                      drawerSignals.length > 1
                        ? `Choose a signal from ${drawerResource.name} for the Historian`
                        : 'Open the Historian'
                    }
                    className="h-8 rounded-lg border border-[#CBD5E1] bg-white hover:bg-slate-50 text-xs font-semibold text-[#0B2545] inline-flex items-center justify-center gap-1.5"
                  >
                    <History className="w-3.5 h-3.5" aria-hidden="true" />
                    Historian
                  </button>
                  {drawerResource.mirrored && drawerResource.fleetInstallationId && (
                    <button
                      type="button"
                      onClick={() => navigate(`/edge/instances/${encodeURIComponent(drawerResource.fleetInstallationId || '')}`)}
                      className="col-span-2 h-8 rounded-lg border border-[#CBD5E1] bg-white hover:bg-slate-50 text-xs font-semibold text-[#134074] inline-flex items-center justify-center gap-1.5"
                    >
                      Open Origin Edge
                    </button>
                  )}
                </div>

                <div className="p-3 rounded-xl border border-[#E2E8F0] space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-[#0B2545]">Connections and data models</span>
                    {drawerExpansion ? (
                      <button type="button" onClick={() => collapse(drawerResource.id)} className="text-[#2A82E7] hover:underline">
                        Hide
                      </button>
                    ) : (
                      <button
                        type="button"
                        onClick={() => void expand(drawerResource.id)}
                        disabled={expanding === drawerResource.id}
                        className="inline-flex items-center gap-1 text-[#2A82E7] hover:underline disabled:opacity-60"
                      >
                        {expanding === drawerResource.id ? (
                          <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" />
                        ) : (
                          <Cable className="w-3 h-3" aria-hidden="true" />
                        )}
                        Show in graph
                      </button>
                    )}
                  </div>
                  <p className="text-[11px] text-[#64748B]">
                    {drawerExpansion
                      ? `${drawerExpansion.connections} ${drawerExpansion.connections === 1 ? 'connection' : 'connections'} and ${drawerExpansion.models} ${drawerExpansion.models === 1 ? 'data model' : 'data models'} linked to this resource and the resources around it.`
                      : 'Adds the connections that collect this data and the data models that use it.'}
                  </p>
                  {expandError && expanding === null && !drawerExpansion && (
                    <p role="alert" className="text-[11px] text-red-600">
                      {expandError}
                    </p>
                  )}
                </div>

                {drawerSignals.length > 0 && <div className="space-y-2">
                  <button type="button" className="text-xs font-semibold text-fx-primary hover:underline"
                    aria-expanded={showSignals} onClick={() => toggleSignals(drawerResource.id, !showSignals)}>
                    {showSignals ? 'Hide signals' : 'Show signals'} ({drawerSignals.length})
                  </button>
                  {showSignals && (
                    <div id="graph-resource-series" tabIndex={-1} aria-label="Choose a signal" className="space-y-1.5 max-h-[380px] overflow-y-auto pr-1">
                      {[...drawerSignals].sort((a, b) => Number(b.id === pointId) - Number(a.id === pointId)).map((sig) => {
                        const quality = normalizeQuality(sig.quality);
                        const label = sig.displayName || sig.key || sig.name;
                        return (
                          <div key={sig.id} aria-current={sig.id === pointId || undefined}
                            className={`p-2 rounded-lg border flex items-center justify-between gap-2 ${sig.id === pointId
                              ? 'bg-fx-primary-tint border-fx-primary' : 'bg-[#F8FAFC] border-slate-200'}`}>
                            <div className="min-w-0">
                              <button className="max-w-full font-semibold text-xs text-[#0B2545] truncate hover:underline" title={`Open ${label} in Historian`}
                                onClick={() => navigate(`/historian/historian?source_id=${encodeURIComponent(sig.id)}&kind=signal&range=1h`)}>
                                {label}
                              </button>
                              {sig.key && sig.key !== label && (
                                <div className="text-[10px] text-slate-500 font-mono truncate">{sig.key}</div>
                              )}
                            </div>
                            <div className="text-right shrink-0">
                              <div className="font-mono font-bold text-xs text-[#0B2545]">
                                {formatCurrentSignalValue(sig.value, sig.quality)}
                                {sig.unit && formatCurrentSignalValue(sig.value, sig.quality) !== '—' ? (
                                  <span className="font-sans font-normal text-[10px] text-slate-500 ml-1">{sig.unit}</span>
                                ) : null}
                              </div>
                              <div
                                title={QUALITY_HINT[quality]}
                                className={`text-[10px] font-semibold ${
                                  quality === 'GOOD'
                                    ? 'text-emerald-600'
                                    : quality === 'UNCERTAIN'
                                      ? 'text-amber-600'
                                      : quality === 'NO_DATA' ||
                                          quality === 'DISABLED' ||
                                          quality === 'PAUSED' ||
                                          quality === 'NO_CONNECTION' ||
                                          quality === 'STALE'
                                        ? 'text-slate-500'
                                        : 'text-red-600'
                                }`}
                              >
                                {QUALITY_LABEL[quality]}
                              </div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>}
              </div>
            )}
          </aside>
        )}
      </div>
    </div>
  );
};
