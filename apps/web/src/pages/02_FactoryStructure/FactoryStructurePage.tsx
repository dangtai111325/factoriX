import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Plus,
  ChevronsDown,
  ChevronsUp,
  Search,
  ChevronRight,
  ChevronDown,
  Activity,
  ArrowRightLeft,
  Edit2,
  Archive,
  Trash2,
  Share2,
  UploadCloud,
  MoreHorizontal,
  RefreshCw,
  X,
  Link2,
  Copy,
  Layers,
} from 'lucide-react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { Badge, BadgeVariant } from '../../components/common/Badge';
import { MenuButton } from '../../components/common/MenuButton';
import { ResourceTypeIcon, resourceTypeLabel } from '../../components/common/ResourceTypeIcon';
import { useApp } from '../../store/AppContext';
import { LoadStateNotice } from '../../components/common/LoadStateNotice';
import { useAuth } from '../../features/auth';
import { useInstallation } from '../../features/installation';
import { structureAccess } from './structureAccess';
import {
  getMountedFactoryTree,
  listFleetEdges,
  type FleetEdgeItem,
  type MountedResourceNode,
} from '../../features/edge';
import { EdgeMountPreview } from '../../features/edge/EdgeMountPreview';
import { ModalPortal } from '../../components/modals/ModalPortal';
import { ApiError, api } from '../../api/client';
import { ResourceNode, SignalItem } from '../../types';
import { AddResourceModal, NewResourceInput } from '../../components/modals/AddResourceModal';
import { EditResourceModal } from '../../components/modals/EditResourceModal';
import { MoveResourceModal } from '../../components/modals/MoveResourceModal';
import { ImportTopicsModal } from '../../components/modals/ImportTopicsModal';
import { ArchivedResourcesDialog } from './ArchivedResourcesDialog';
import { ArchiveResourceModal } from '../../components/modals/ArchiveResourceModal';
import {
  CloneResourceModal,
  InsertResourceModal,
  ReferenceResourceModal,
} from '../../components/modals/ResourceHierarchyModals';
import { translateApiError } from '../../utils/apiErrors';
import { AuditRow, describeAudit } from '../../utils/auditText';
import { formatTimestamp, formatCurrentSignalValue, normalizeQuality, QUALITY_HINT, QUALITY_LABEL, timeAgo } from '../../lib/format';
import { ActionToast, ToastSpec, useActionToast } from '../../components/common/ActionToast';
import { ImpactModel, archiveResourceWithModels } from '../../lib/impactApi';
import { useConnectivity } from '../../lib/connectivity';
import { notifyModelChanged } from '../../components/shell/modelSync';
import { notifyCatalogChanged, useCatalogSync } from '../../lib/catalogSync';
import { edgeBranchPresentation, edgeBranchContainerStyle, edgeBranchRowStyle, EdgeBranchBadge, mountedResourceType, type EdgeBranchPresentation } from '../../components/tree/edgeBranchPresentation';
import {
  allowedChildTypes,
  ancestorPath,
  buildResourceTree,
  confirmedMove,
  undoResourceMove,
  childrenOf,
  filterResourcesWithAncestors,
  hasChildren,
  HierarchyTreeNode,
  incomingReferences,
  isMirroredResource,
  outgoingReferences,
  referencePathsFor,
  resolveHierarchySelection,
  ResourceRelationEdge,
  uniqueResourcesById,
} from '../../utils/resourceHierarchy';

/**
 * Summary of the data bound directly to a resource, from the live signal qualities.
 * Paused (connection paused) and disabled signals are neutral: they are not problems (R3-CN-02).
 * While the appliance cannot be reached the status is unknown, not "no good data" (R3-OV-01).
 */
function dataStatus(signals: SignalItem[], scope = ''): { label: string; variant: BadgeVariant } {
  const total = signals.length;
  if (total === 0) return { label: 'No data bound', variant: 'neutral' };
  const qualities = signals.map((s) => normalizeQuality(s.quality));
  const noun = (total === 1 ? 'signal' : 'signals') + scope;
  if (qualities.some((q) => q === 'NO_CONNECTION')) {
    return { label: `Unknown · no connection to appliance · ${total} ${noun}`, variant: 'neutral' };
  }
  const paused = qualities.filter((q) => q === 'PAUSED').length;
  const disabled = qualities.filter((q) => q === 'DISABLED').length;
  const active = total - paused - disabled;
  const good = qualities.filter((q) => q === 'GOOD').length;
  const reporting = signals.filter((s, i) => Boolean(s.lastUpdated) && qualities[i] !== 'PAUSED' && qualities[i] !== 'DISABLED').length;
  const inactive = [paused ? `${paused} paused` : '', disabled ? `${disabled} disabled` : ''].filter(Boolean).join(', ');
  const suffix = inactive ? ` · ${inactive}` : '';
  if (active === 0) return { label: paused ? `Paused · ${total} ${noun}` : `Disabled · ${total} ${noun}`, variant: 'neutral' };
  const activeNoun = (active === 1 ? 'signal' : 'signals') + scope;
  if (good === active) return { label: `Receiving data · ${active} ${activeNoun}${suffix}`, variant: 'good' };
  if (good > 0) return { label: `${good} of ${active} ${activeNoun} good${suffix}`, variant: 'warning' };
  if (reporting === 0) return { label: `Waiting for data · ${active} ${activeNoun}${suffix}`, variant: 'neutral' };
  return { label: `No good data · ${active} ${activeNoun}${suffix}`, variant: 'error' };
}

/**
 * Status of a child card (R4-HS-02): its own signals, or, when it has none (a line or zone), the
 * signals of everything below it, e.g. "Receiving data · 56 signals in 1 machine".
 */
function aggregateStatus(
  resourceId: string,
  signalsByResource: Map<string, SignalItem[]>,
  childrenByParent: Map<string, ResourceNode[]>,
): { label: string; variant: BadgeVariant; count: number } {
  const own = signalsByResource.get(resourceId) || [];
  if (own.length > 0) return { ...dataStatus(own), count: own.length };
  const below: SignalItem[] = [];
  const holders: ResourceNode[] = [];
  const seen = new Set<string>([resourceId]);
  const queue = [...(childrenByParent.get(resourceId) || [])];
  while (queue.length) {
    const node = queue.shift() as ResourceNode;
    if (seen.has(node.id)) continue;
    seen.add(node.id);
    const bound = signalsByResource.get(node.id) || [];
    if (bound.length) {
      below.push(...bound);
      holders.push(node);
    }
    queue.push(...(childrenByParent.get(node.id) || []));
  }
  if (!below.length) return { ...dataStatus([]), count: 0 };
  const types = new Set(holders.map((h) => String(h.type || '')));
  const typeName = types.size === 1 ? resourceTypeLabel(holders[0].type).toLowerCase() : 'sub-unit';
  const where = ` in ${holders.length} ${holders.length === 1 ? typeName : `${typeName}s`}`;
  return { ...dataStatus(below, where), count: below.length };
}

/** Quality chip colours: neutral gray for states that are not data problems. */
function qualityChipClass(quality: ReturnType<typeof normalizeQuality>): string {
  if (quality === 'GOOD') return 'bg-emerald-50 text-emerald-700';
  if (quality === 'UNCERTAIN') return 'bg-amber-50 text-amber-700';
  if (quality === 'NO_DATA' || quality === 'DISABLED' || quality === 'PAUSED' || quality === 'NO_CONNECTION') {
    return 'bg-slate-100 text-slate-600';
  }
  if (quality === 'STALE') return 'bg-slate-100 text-slate-700';
  return 'bg-red-50 text-red-700';
}

/** Fill missing childrenCount / signalsCount from the loaded lists. */
function enrichResourceCounts(resources: ResourceNode[], signals: Array<{ resourceId: string }>): ResourceNode[] {
  const childCounts = new Map<string, number>();
  const signalCounts = new Map<string, number>();
  for (const resource of resources) {
    if (!resource.parentId) continue;
    childCounts.set(resource.parentId, (childCounts.get(resource.parentId) || 0) + 1);
  }
  for (const signal of signals) {
    if (!signal.resourceId) continue;
    signalCounts.set(signal.resourceId, (signalCounts.get(signal.resourceId) || 0) + 1);
  }
  return resources.map((resource) => ({
    ...resource,
    childrenCount: resource.childrenCount ?? childCounts.get(resource.id) ?? 0,
    signalsCount: resource.signalsCount ?? signalCounts.get(resource.id) ?? 0,
  }));
}

interface ResourceDetail {
  description?: string | null;
  properties_json?: Record<string, unknown> | null;
}

interface TreeRowProps {
  node: HierarchyTreeNode;
  depth: number;
  selectedId: string;
  expandedNodes: Record<string, boolean>;
  edgeBranches: ReadonlyMap<string, EdgeBranchPresentation>;
  onToggle: (id: string) => void;
  onSelect: (id: string) => void;
  onSelectData: (id: string) => void;
  onKeyNavigate: (event: React.KeyboardEvent, node: HierarchyTreeNode) => void;
}

const TreeRow: React.FC<TreeRowProps> = ({
  node,
  depth,
  selectedId,
  expandedNodes,
  edgeBranches,
  onToggle,
  onSelect,
  onSelectData,
  onKeyNavigate,
}) => {
  const { resource, children } = node;
  const isSelected = resource.id === selectedId;
  const branch = edgeBranches.get(resource.id);
  const originDescription = branch ? `, origin Edge: ${branch.label}` : '';
  const signalCount = resource.signalsCount ?? 0;
  const hasDirectData = signalCount > 0;
  const hasKids = children.length > 0 || hasDirectData;
  const isExpanded = expandedNodes[resource.id] ?? true;
  const typeLabel = resourceTypeLabel(resource.type);

  const content = (
    <>
      <div
        role="treeitem"
        aria-label={`${resource.name}, ${typeLabel}${signalCount ? `, ${signalCount} signals` : ''}${originDescription}`}
        title={branch ? `${resource.name} · Origin Edge: ${branch.label}` : undefined}
        aria-level={depth + 1}
        aria-expanded={hasKids ? isExpanded : undefined}
        aria-selected={isSelected}
        tabIndex={isSelected ? 0 : -1}
        style={{ paddingLeft: `${depth * 14 + 8 - (branch ? 3 : 0)}px`, ...edgeBranchRowStyle(branch, isSelected) }}
        className={`group flex items-start justify-between py-1.5 pr-2 rounded-lg text-[13px] transition-colors outline-none focus-visible:ring-2 ${
          branch
            ? `cursor-pointer focus-visible:ring-[#111B37]/70 ${isSelected || branch.isRoot ? 'text-[#111B37] font-semibold' : 'text-[#334568]'}`
            : `focus-visible:ring-[#EF1B24]/40 ${isSelected ? 'bg-[#FFF0F1] text-[#C8151D] font-semibold cursor-pointer' : 'text-[#334568] hover:bg-[#F1F5FA] cursor-pointer'}`
        }`}
        onClick={() => onSelect(resource.id)}
        onKeyDown={(event) => onKeyNavigate(event, node)}
      >
        <div className="flex items-start gap-1.5 min-w-0 flex-1">
          {hasKids ? (
            <button
              type="button"
              tabIndex={-1}
              aria-label={isExpanded ? `Collapse ${resource.name}` : `Expand ${resource.name}`}
              onClick={(e) => {
                e.stopPropagation();
                onToggle(resource.id);
              }}
              className="mt-0.5 p-0.5 text-[#94A3B8] hover:text-[#111B37] flex-shrink-0"
            >
              {isExpanded ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
            </button>
          ) : (
            <span className="w-[18px] flex-shrink-0" />
          )}
          <span className={`mt-0.5 ${isSelected ? 'text-[#111B37]' : 'text-[#64748B]'}`}>
            <ResourceTypeIcon type={resource.type} />
          </span>
          {/* A long name wraps instead of being cut: the tree never shows a clipped resource name. */}
          {branch?.isRoot ? (
            <span className="min-w-0 flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <span className="whitespace-normal break-words leading-snug">{resource.name}</span>
              <EdgeBranchBadge branch={branch} />
            </span>
          ) : (
            <span className="min-w-0 whitespace-normal break-words leading-snug" title={branch ? `${resource.name} · Origin Edge: ${branch.label}` : resource.name}>
              {resource.name}
            </span>
          )}
        </div>
        {signalCount > 0 && (
          <span
            className="text-[11px] font-mono text-[#94A3B8] ml-2 mt-0.5 flex-shrink-0"
            title={`${signalCount} ${signalCount === 1 ? 'signal' : 'signals'}`}
            aria-hidden="true"
          >
            {signalCount}
          </span>
        )}
      </div>
      {isExpanded && (
        <div role="group">
          {hasDirectData && (
            <div
              role="treeitem"
              aria-level={depth + 2}
              aria-selected={false}
              aria-label={`Signals of ${resource.name}, ${signalCount} ${signalCount === 1 ? 'signal' : 'signals'}${originDescription}`}
              tabIndex={-1}
              style={{ paddingLeft: `${(depth + 1) * 14 + 8 - (branch ? 3 : 0)}px`, ...edgeBranchRowStyle(branch) }}
              className="flex items-center justify-between py-1 pr-2 rounded-lg cursor-pointer text-[12px] transition-colors text-emerald-700 hover:bg-emerald-50/70 outline-none focus-visible:ring-2 focus-visible:ring-[#EF1B24]/40"
              title={`Signals of ${resource.name}${originDescription}`}
              onClick={(e) => {
                e.stopPropagation();
                onSelectData(resource.id);
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  onSelectData(resource.id);
                }
              }}
            >
              <div className="flex items-center gap-2 truncate min-w-0 pl-[22px]">
                <Activity className="w-3.5 h-3.5 text-emerald-600 animate-pulse shrink-0" aria-hidden="true" />
                <span className="truncate font-semibold">Signals</span>
              </div>
              <span className="text-[10px] font-mono px-1.5 rounded font-bold bg-emerald-100 text-emerald-800" aria-hidden="true">
                {signalCount}
              </span>
            </div>
          )}
          {children.map((child) => (
            <TreeRow
              key={child.resource.id}
              node={child}
              depth={depth + 1}
              selectedId={selectedId}
              expandedNodes={expandedNodes}
              edgeBranches={edgeBranches}
              onToggle={onToggle}
              onSelect={onSelect}
              onSelectData={onSelectData}
              onKeyNavigate={onKeyNavigate}
            />
          ))}
        </div>
      )}
    </>
  );
  return branch?.isRoot ? (
    <div role="none" style={edgeBranchContainerStyle(branch)}>{content}</div>
  ) : content;
};

export const FactoryStructurePage: React.FC = () => {
  const {
    resources: rawResources,
    signals,
    connections,
    selectedResourceId,
    setSelectedResourceId,
    addResource,
    refresh,
    loadState,
  } = useApp();
  const { state: authState } = useAuth();
  const { capabilities, profile } = useInstallation();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();

  const [searchTerm, setSearchTerm] = useState('');
  const [pageError, setPageError] = useState<string | null>(null);
  const [expandedNodes, setExpandedNodes] = useState<Record<string, boolean>>({});
  const [rightPanelTab, setRightPanelTab] = useState<'children' | 'telemetry'>('children');

  const [isAddModalOpen, setIsAddModalOpen] = useState(searchParams.get('modal') === 'add');
  // R1-20: Edit / Move act on the resource they were opened for, pinned by id at opening. A later
  // change of the selection (refresh, another tab, a fallback) can never retarget an open dialog.
  const [editTargetId, setEditTargetId] = useState<string | null>(null);
  const [moveTargetId, setMoveTargetId] = useState<string | null>(null);
  const moveDeepLinkPending = useRef(searchParams.get('modal') === 'move');
  const [showArchived, setShowArchived] = useState(false);
  const [isImportModalOpen, setIsImportModalOpen] = useState(false);
  const [archiveTarget, setArchiveTarget] = useState<ResourceNode | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ResourceNode | null>(null);
  const [factoryPreview, setFactoryPreview] = useState<{factory_name:string;cells:Array<{resource_id:string;resource_name:string;direct_children:Array<{id:string;name:string}>}>;machine_ids:string[];signal_count:number;binding_count:number;archived_count:number;blockers:Array<{message?:string}>;inventory_digest:string} | null>(null);
  const [factoryPreviewError, setFactoryPreviewError] = useState<string | null>(null);
  const [factoryPreviewName, setFactoryPreviewName] = useState<string | null>(null);
  const factoryPreviewRequest = useRef(0);
  const closeFactoryPreview = () => { factoryPreviewRequest.current++; setFactoryPreviewName(null); setFactoryPreview(null); setFactoryPreviewError(null); };
  const openFactoryPreview = async (resource:ResourceNode) => {
    const request = ++factoryPreviewRequest.current;
    setFactoryPreviewName(resource.name);setFactoryPreview(null);setFactoryPreviewError(null);
    try { const result = await api<NonNullable<typeof factoryPreview>>(`/api/v1/resources/${encodeURIComponent(resource.id)}/factory-restructure-impact`); if (request === factoryPreviewRequest.current) setFactoryPreview(result); }
    catch(error) { if (request === factoryPreviewRequest.current) setFactoryPreviewError(translateApiError(error)); }
  };
  const [deleteImpact, setDeleteImpact] = useState<{ version: number; impact_token: string; can_promote: boolean; parent_name?: string; direct_children: Array<{id: string; name: string}>; blockers: Array<{message: string}>; conflicts: Array<{message: string}>; strict_violations: Array<{message: string}> } | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleteTyped, setDeleteTyped] = useState('');
  const access = structureAccess(authState.status === 'authenticated' ? authState.user.permissions : undefined, capabilities);
  const canDelete = access.canConfigure;
  useEffect(() => {
    setDeleteImpact(null); setDeleteError(null); setDeleteTyped('');
    if (!deleteTarget) return;
    let active = true;
    api<NonNullable<typeof deleteImpact>>(`/api/v1/resources/${encodeURIComponent(deleteTarget.id)}/delete-impact`).then(result => { if (active) setDeleteImpact(result); }).catch(error => { if (active) setDeleteError(translateApiError(error)); });
    return () => { active = false; };
  }, [deleteTarget]);
  const [insertTargetId, setInsertTargetId] = useState<string | null>(null);
  const [insertMode, setInsertMode] = useState<'wrap' | 'under'>('wrap');
  const [referenceAnchorId, setReferenceAnchorId] = useState<string | null>(null);
  const [cloneSourceId, setCloneSourceId] = useState<string | null>(null);
  const [referenceEdges, setReferenceEdges] = useState<ResourceRelationEdge[]>([]);

  // R3-HS-01: shared toast. An Undo toast stays at least 15 s, pauses on hover / focus, and its
  // action is a keyboard-reachable button (also Ctrl+Z).
  // Dismissal is per toast id: an Undo that shows a result toast keeps that toast.
  const { toast, show: showToastSpec, dismiss: dismissToast } = useActionToast();

  const [auditRows, setAuditRows] = useState<AuditRow[]>([]);
  const [auditState, setAuditState] = useState<'idle' | 'loading' | 'error'>('idle');
  const [detail, setDetail] = useState<ResourceDetail | null>(null);
  const [historyTick, setHistoryTick] = useState(0);

  const [mountedNodes, setMountedNodes] = useState<MountedResourceNode[]>([]);
  const [isAttachOpen, setIsAttachOpen] = useState(false);
  const [fleetChoices, setFleetChoices] = useState<FleetEdgeItem[]>([]);
  const [attachEdgeId, setAttachEdgeId] = useState('');
  const [attachDefaultParentId, setAttachDefaultParentId] = useState('');

  const loadCenterMounts = useCallback(async () => {
    if (!capabilities.can_manage_fleet) {
      setMountedNodes([]);
      return;
    }
    try {
      const data = await getMountedFactoryTree();
      setMountedNodes(data.resources || []);
    } catch {
      // Keep cached mounted nodes if transiently unavailable
    }
  }, [capabilities.can_manage_fleet]);

  useEffect(() => {
    void loadCenterMounts();
  }, [loadCenterMounts]);

  const mirroredById = useMemo(() => {
    const map = new Map<string, MountedResourceNode>();
    mountedNodes.forEach((m) => map.set(m.id, m));
    return map;
  }, [mountedNodes]);

  const mirroredAsNodes = useMemo<ResourceNode[]>(() => {
    return mountedNodes.map((m) => {
      return {
        id: m.id,
        name: m.name,
        code: m.code,
        type: mountedResourceType(m.type_key),
        type_key: m.type_key,
        status: m.link_status === 'ONLINE' ? ('running' as const) : ('offline' as const),
        parentId: m.parent_id || undefined,
        description: m.description,
        origin_installation_id: m.origin_installation_id,
        origin_id: m.origin_id,
        edge_label: m.edge_label,
        fleet_installation_id: m.fleet_installation_id,
        link_status: m.link_status,
        read_only: m.read_only,
        mirrored: m.mirrored,
        attributes: { origin_edge: m.edge_label, read_only: 'true' },
      };
    });
  }, [mountedNodes]);

  const resources = useMemo(
    () => enrichResourceCounts(uniqueResourcesById([...rawResources, ...mirroredAsNodes]), signals),
    [rawResources, mirroredAsNodes, signals],
  );

  const loadReferenceEdges = useCallback(async () => {
    try {
      const res = await api<{ items?: ResourceRelationEdge[] }>('/api/v1/resource-relations?relation_code=REFERENCES');
      setReferenceEdges(res?.items || []);
    } catch {
      // Keep the previous list if the relation list is transiently unavailable.
    }
  }, []);
  useEffect(() => {
    void loadReferenceEdges();
  }, [loadReferenceEdges]);

  const showToast = useCallback((next: ToastSpec) => showToastSpec(next), [showToastSpec]);

  const safeRefresh = useCallback(async () => {
    try {
      await refresh();
      await loadCenterMounts();
      await loadReferenceEdges();
    } catch (caught) {
      setPageError(`The model could not be reloaded: ${translateApiError(caught)}`);
    }
  }, [refresh, loadCenterMounts, loadReferenceEdges]);

  // AppContext refreshes the shared resource/signal lists on this same catalog event. Fetch only
  // the supplemental hierarchy data owned by this page.
  useCatalogSync(['resources', 'signals'], () => {
    void loadCenterMounts();
    void loadReferenceEdges();
  });

  // R1-42: after a change, the tree must show it. A slower metadata reload that started before the
  // change can still land after ours with the old list; while the expected state is missing (up to
  // 15 s) the model is reloaded again, at most every 1.5 s.
  const expectRef = useRef<{ check: (list: ResourceNode[]) => boolean; until: number; last: number } | null>(null);
  const expectTimer = useRef<number | null>(null);
  const expectModel = useCallback((check: (list: ResourceNode[]) => boolean) => {
    expectRef.current = { check, until: Date.now() + 15000, last: Date.now() };
  }, []);
  useEffect(() => {
    const expected = expectRef.current;
    if (!expected) return;
    const now = Date.now();
    if (now > expected.until) {
      expectRef.current = null;
      return;
    }
    if (expected.check(rawResources)) return;
    if (expectTimer.current !== null) return;
    const wait = Math.max(0, expected.last + 1500 - now);
    expectTimer.current = window.setTimeout(() => {
      expectTimer.current = null;
      const current = expectRef.current;
      if (!current || Date.now() > current.until) return;
      current.last = Date.now();
      void safeRefresh();
    }, wait);
  }, [rawResources, safeRefresh]);
  useEffect(() => () => {
    if (expectTimer.current !== null) window.clearTimeout(expectTimer.current);
  }, []);

  // The active tree: the model this page edits (archived rows are not part of it).
  const treeSource = resources;
  const edgeBranches = useMemo(
    () => edgeBranchPresentation([...resources, ...mountedNodes], profile?.role === 'CENTER'),
    [resources, mountedNodes, profile?.role],
  );
  const visibleResources = useMemo(() => filterResourcesWithAncestors(treeSource, searchTerm), [treeSource, searchTerm]);
  const tree = useMemo(() => buildResourceTree(visibleResources), [visibleResources]);

  const flatVisibleOrder = useMemo(() => {
    const order: HierarchyTreeNode[] = [];
    const walk = (nodes: HierarchyTreeNode[]) => {
      for (const node of nodes) {
        order.push(node);
        const expanded = expandedNodes[node.resource.id] ?? true;
        if (expanded && node.children.length) walk(node.children);
      }
    };
    walk(tree);
    return order;
  }, [tree, expandedNodes]);

  // R1-20: the selection shown is the selection acted on. When the selected id is not in the active
  // model the page shows a fallback (see resolveHierarchySelection) and commits it to the shared selection,
  // so the panel, the buttons and every dialog name the same resource.
  const lastShownRef = useRef<ResourceNode | undefined>(undefined);
  const selectedResource = resolveHierarchySelection(resources, selectedResourceId, lastShownRef.current);
  if (selectedResource) lastShownRef.current = selectedResource;
  const selectedId = selectedResource?.id || '';
  const selectedMirrorInfo = selectedResource ? mirroredById.get(selectedResource.id) : undefined;
  const selectedIsMirrored = Boolean(selectedMirrorInfo) || isMirroredResource(selectedResource);
  const selectedIncomingReferences = useMemo(
    () => incomingReferences(referenceEdges, selectedId),
    [referenceEdges, selectedId],
  );
  const selectedOutgoingReferences = useMemo(
    () => outgoingReferences(referenceEdges, selectedId),
    [referenceEdges, selectedId],
  );
  const selectedReferencePaths = useMemo(
    () => (selectedId ? referencePathsFor(resources, referenceEdges, selectedId) : []),
    [resources, referenceEdges, selectedId],
  );

  // Apply a deep link (?resourceId=) once per link, not on every data refresh; otherwise commit the
  // fallback so the shared selection names the resource shown.
  const appliedDeepLink = useRef<string | null>(null);
  useEffect(() => {
    const resourceId = searchParams.get('resourceId');
    if (resourceId && appliedDeepLink.current !== resourceId && resources.some((item) => item.id === resourceId)) {
      appliedDeepLink.current = resourceId;
      setSelectedResourceId(resourceId);
      if (moveDeepLinkPending.current) {
        moveDeepLinkPending.current = false;
        setMoveTargetId(resourceId);
      }
      return;
    }
    if (selectedId && selectedId !== selectedResourceId) setSelectedResourceId(selectedId);
    if (moveDeepLinkPending.current && !resourceId && selectedId) {
      moveDeepLinkPending.current = false;
      setMoveTargetId(selectedId);
    }
  }, [resources, searchParams, selectedId, selectedResourceId, setSelectedResourceId]);

  // Keep ancestors of the selected node expanded so it stays visible.
  useEffect(() => {
    if (!selectedId) return;
    const path = ancestorPath(resources, selectedId);
    if (path.length < 2) return;
    setExpandedNodes((prev) => {
      let changed = false;
      const next = { ...prev };
      for (const id of path.slice(0, -1)) {
        if (next[id] !== true) {
          next[id] = true;
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [selectedId, resources]);

  // While filtering, keep ancestors expanded.
  useEffect(() => {
    if (!searchTerm.trim()) return;
    setExpandedNodes((prev) => {
      const next = { ...prev };
      for (const r of visibleResources) {
        if (hasChildren(visibleResources, r.id)) next[r.id] = true;
      }
      return next;
    });
  }, [searchTerm, visibleResources]);

  const toggleExpand = useCallback((id: string) => {
    setExpandedNodes((prev) => ({ ...prev, [id]: !(prev[id] ?? true) }));
  }, []);

  const setAllExpanded = (value: boolean) => {
    const next: Record<string, boolean> = {};
    for (const r of treeSource) next[r.id] = value;
    setExpandedNodes(next);
  };

  const childResources = useMemo(
    () => (selectedResource ? childrenOf(resources, selectedResource.id) : []),
    [resources, selectedResource],
  );
  const selectedSignals = useMemo(
    () => signals.filter((s) => s.resourceId === selectedId),
    [signals, selectedId],
  );
  // Indexes for the child cards' aggregated data status (R4-HS-02).
  const signalsByResource = useMemo(() => {
    const map = new Map<string, SignalItem[]>();
    for (const s of signals) {
      const list = map.get(s.resourceId);
      if (list) list.push(s);
      else map.set(s.resourceId, [s]);
    }
    return map;
  }, [signals]);
  const childrenByParent = useMemo(() => {
    const map = new Map<string, ResourceNode[]>();
    for (const r of resources) {
      if (!r.parentId) continue;
      const list = map.get(r.parentId);
      if (list) list.push(r);
      else map.set(r.parentId, [r]);
    }
    return map;
  }, [resources]);
  const selectedStatus = dataStatus(selectedSignals);

  // Default tab per selected resource: its children when it has any, otherwise its signals.
  // Evaluated when the selection changes only, so a data refresh never switches the user's tab.
  const hasChildResourcesRef = useRef(false);
  hasChildResourcesRef.current = childResources.length > 0;
  const requestedTabRef = useRef<'children' | 'telemetry' | null>(null);
  useEffect(() => {
    const requested = requestedTabRef.current;
    requestedTabRef.current = null;
    setRightPanelTab(requested || (hasChildResourcesRef.current ? 'children' : 'telemetry'));
  }, [selectedId]);

  // "Add resource" adds under the selection; for leaf types (e.g. a machine) it adds a sibling under
  // the nearest ancestor that can hold children.
  const defaultAddParentId = useMemo(() => {
    if (!selectedResource) return null;
    const byId = new Map(resources.map((item) => [item.id, item]));
    let cursor: ResourceNode | undefined = selectedResource;
    const seen = new Set<string>();
    while (cursor && !seen.has(cursor.id)) {
      seen.add(cursor.id);
      if (!isMirroredResource(cursor) && allowedChildTypes(cursor.type).length > 0) return cursor.id;
      cursor = cursor.parentId ? byId.get(cursor.parentId) : undefined;
    }
    return isMirroredResource(selectedResource) ? null : selectedResource.id;
  }, [resources, selectedResource]);
  const defaultAddParentName = resources.find((item) => item.id === defaultAddParentId)?.name || '';

  const breadcrumb = useMemo(() => {
    if (!selectedResource) return [] as ResourceNode[];
    const byId = new Map(resources.map((item) => [item.id, item]));
    return ancestorPath(resources, selectedResource.id)
      .map((id) => byId.get(id))
      .filter(Boolean) as ResourceNode[];
  }, [resources, selectedResource]);

  // Change log and details of the selected resource. Reloaded when the resource changes
  // (version bump), when its signal count changes, or after an action on this page.
  const selectedVersion = selectedResource?.attributes?.version || '';
  const selectedSignalCount = selectedSignals.length;
  useEffect(() => {
    if (!selectedId) {
      setAuditRows([]);
      setDetail(null);
      return;
    }
    const mirror = mirroredById.get(selectedId) || rawResources.find((row) => row.id === selectedId && isMirroredResource(row));
    if (mirror) {
      setAuditRows([]);
      setAuditState('idle');
      setDetail({ description: mirror.description });
      return;
    }
    let active = true;
    setAuditState('loading');
    Promise.all([
      api<{ items?: AuditRow[] }>(`/api/v1/audit-events?entity_id=${encodeURIComponent(selectedId)}&limit=25`),
      api<ResourceDetail>(`/api/v1/resources/${encodeURIComponent(selectedId)}`),
    ])
      .then(([page, row]) => {
        if (!active) return;
        setAuditRows(page.items || []);
        setDetail(row);
        setAuditState('idle');
      })
      .catch((caught) => {
        if (!active) return;
        console.warn('Resource history could not be loaded', caught);
        setAuditState('error');
      });
    return () => {
      active = false;
    };
  }, [selectedId, selectedVersion, selectedSignalCount, historyTick]);

  const nameLookup = useMemo(() => {
    const names = new Map<string, string>();
    for (const item of resources) names.set(item.id, item.name);
    for (const item of connections) names.set(item.id, item.name);
    if (selectedId) names.set(selectedId, 'this resource');
    return names;
  }, [resources, connections, selectedId]);

  const currentActorId = authState.status === 'authenticated' ? authState.user.admin_id : undefined;
  const historyItems = useMemo(
    () =>
      auditRows.map((row) => ({
        row,
        text: describeAudit(row, { names: nameLookup, currentActorId, currentActorName: 'You' }),
      })),
    [auditRows, nameLookup, currentActorId],
  );

  const declaredProperties = Object.entries(detail?.properties_json || {}).filter(([key]) => !key.startsWith('_'));

  // ---- actions ----

  const handleCreateResource = async (input: NewResourceInput) => {
    setPageError(null);
    const created = await addResource({
      name: input.name,
      code: input.code,
      parentId: input.parent_id || undefined,
      type: input.type.toLowerCase() as ResourceNode['type'],
      description: input.description,
    }, { site_id: input.site_id, create_site_timezone: input.create_site_timezone });
    if (input.parent_id) setExpandedNodes((prev) => ({ ...prev, [input.parent_id as string]: true }));
    notifyModelChanged('resource');
    notifyCatalogChanged('resources');
    expectModel((list) => list.some((item) => item.id === created.id));
    if (created.reloadFailed) {
      setPageError(`Added "${input.name}". The scope list could not be updated. Use More → Reload model to refresh it.`);
    }
    showToast({ message: `Added "${input.name}"`, tone: 'info' });
  };

  // Resources the open Edit / Move dialogs act on (pinned by id; data refreshed from the model).
  const editTarget = editTargetId ? resources.find((item) => item.id === editTargetId) || null : null;
  const moveTarget = moveTargetId ? resources.find((item) => item.id === moveTargetId) || null : null;
  const insertTarget = insertTargetId ? resources.find((item) => item.id === insertTargetId) || null : null;
  const referenceAnchor = referenceAnchorId ? resources.find((item) => item.id === referenceAnchorId) || null : null;
  const cloneSource = cloneSourceId ? resources.find((item) => item.id === cloneSourceId) || null : null;

  /** Move through the API directly: a failed reload after a successful move is not a failed move. */
  const moveTo = useCallback(
    async (resource: ResourceNode, parentId: string): Promise<{ success: boolean; error?: string; moved?: ResourceNode }> => {
      if (resource.id === parentId) return { success: false, error: 'A resource cannot contain itself.' };
      setPageError(null);
      let moved: ResourceNode | undefined;
      try {
        const receipt = await api<{ id: string; parent_id: string; version: number }>(`/api/v1/resources/${encodeURIComponent(resource.id)}/move`, {
          method: 'POST',
          body: JSON.stringify({ version: Number(resource.attributes?.version || 1), parent_id: parentId }),
        });
        moved = confirmedMove(resource, parentId, receipt);
      } catch (caught) {
        return { success: false, error: translateApiError(caught) };
      }
      expectModel((list) => list.find((item) => item.id === resource.id)?.parentId === parentId);
      notifyModelChanged('resource');
      notifyCatalogChanged('resources');
      await safeRefresh();
      return { success: true, moved };
    },
    [expectModel, safeRefresh],
  );

  const handleMoveResource = async (targetParentId: string) => {
    // The resource the dialog was opened for, never the current selection (R1-20).
    const moved = moveTarget;
    if (!moved) return { success: false, error: 'The resource to move is no longer in the model. Close this dialog and try again.' };
    const oldParentId = moved.parentId;
    const res = await moveTo(moved, targetParentId);
    if (!res.success) return { success: false, error: res.error || 'Move failed' };
    setExpandedNodes((prev) => ({ ...prev, [targetParentId]: true }));
    const undoTarget = res.moved;
    const newParent = resources.find((item) => item.id === targetParentId);
    showToast({
      message: `Moved "${moved.name}"${newParent ? ` under ${newParent.name}` : ''}`,
      tone: 'info',
      action: oldParentId && undoTarget
        ? {
            label: 'Undo',
            run: async () => {
              const undo = await undoResourceMove(
                undoTarget,
                oldParentId,
                (id) => api<{ id: string; parent_id: string | null; version: number }>(
                  `/api/v1/resources/${encodeURIComponent(id)}`, { cache: 'no-store' },
                ),
                moveTo,
              ).catch((error) => ({ success: false, error: translateApiError(error) }));
              if (undo.success) {
                showToast({ message: `Moved "${moved.name}" back`, tone: 'info' });
              } else {
                expectRef.current = null;
                showToast({ message: `Undo failed: ${undo.error || 'Move failed'}`, tone: 'error' });
                await safeRefresh();
              }
            },
          }
        : undefined,
    });
    return { success: true };
  };

  /** Undo of an archive: put the resource back. A data model archived with it is not restored here. */
  const undoArchive = useCallback(
    async (target: ResourceNode, archivedModels: ImpactModel[]) => {
      try {
        await api(`/api/v1/resources/${encodeURIComponent(target.id)}/restore`, { method: 'POST' });
        expectModel((list) => list.some((item) => item.id === target.id));
        notifyModelChanged('resource');
        notifyCatalogChanged('resources');
        await safeRefresh();
        setHistoryTick((value) => value + 1);
        const kept = archivedModels.length;
        showToast({
          message: kept
            ? `Restored "${target.name}". ${kept === 1 ? 'The data model archived with it stays' : `The ${kept} data models archived with it stay`} archived.`
            : `Restored "${target.name}"`,
          tone: 'info',
        });
      } catch (caught) {
        let message = translateApiError(caught);
        if (caught instanceof ApiError && caught.code === 'ARCHIVED_PARENT') {
          const parent = resources.find((item) => item.id === target.parentId);
          message = parent
            ? `Restore "${parent.name}" first; "${target.name}" is inside it.`
            : `The parent of "${target.name}" is archived. Restore the parent first.`;
        }
        showToast({ message: `Could not restore "${target.name}". ${message}`, tone: 'error' });
      }
    },
    [expectModel, resources, safeRefresh, showToast],
  );

  const confirmArchive = async (options: {
    archiveModels: boolean;
    models: ImpactModel[];
  }): Promise<{ success: boolean; error?: string }> => {
    const target = archiveTarget;
    if (!target) return { success: false, error: 'No resource selected.' };
    const affected = signals.filter((s) => s.resourceId === target.id).length;
    let archivedModels: ImpactModel[] = [];
    try {
      const result = await archiveResourceWithModels(target.id, options.archiveModels, options.models);
      const ids = new Set(result.archivedModelIds);
      archivedModels = options.models.filter((model) => ids.has(model.id));
    } catch (caught) {
      return { success: false, error: translateApiError(caught) };
    }
    // The active model's selection fallback handles removal. Never override a newer selection.
    expectModel((list) => !list.some((item) => item.id === target.id));
    notifyModelChanged('resource');
    notifyCatalogChanged('resources', 'signals');
    setPageError(null);
    const keptModels = options.models.length - archivedModels.length;
    const parts = [
      affected ? `${affected} ${affected === 1 ? 'signal' : 'signals'} stopped` : '',
      archivedModels.length ? `${archivedModels.length} data ${archivedModels.length === 1 ? 'model' : 'models'} archived` : '',
      keptModels > 0 ? `${keptModels} data ${keptModels === 1 ? 'model receives' : 'models receive'} no new values` : '',
    ].filter(Boolean);
    showToast({
      message: `Archived "${target.name}"${parts.length ? ` · ${parts.join(' · ')}` : ''}`,
      tone: 'info',
      action: { label: 'Undo', run: () => undoArchive(target, archivedModels) },
    });
    return { success: true };
  };

  const handlePromoteResource = async (target: ResourceNode): Promise<{ success: boolean; error?: string }> => {
    try {
      await api(`/api/v1/resources/${encodeURIComponent(target.id)}/promote`, {
        method: 'POST',
        body: JSON.stringify({ version: Number(target.attributes?.version || 1), preview: false }),
      });
    } catch (caught) {
      return { success: false, error: translateApiError(caught) };
    }
    expectModel((list) => !list.some((item) => item.id === target.id));
    notifyModelChanged('resource');
    notifyCatalogChanged('resources', 'signals');
    setPageError(null);
    showToast({ message: `Promoted children and removed "${target.name}"`, tone: 'info' });
    return { success: true };
  };

  const handleUnlinkReference = async (edge: ResourceRelationEdge) => {
    if (!selectedId || (edge.from_id !== selectedId && edge.to_id !== selectedId)) return;
    try {
      await api(`/api/v1/resources/${encodeURIComponent(selectedId)}/references/${encodeURIComponent(edge.id)}`, {
        method: 'DELETE',
      });
    } catch (caught) {
      showToast({ message: translateApiError(caught), tone: 'error' });
      return;
    }
    notifyModelChanged('resource');
    notifyCatalogChanged('resources');
    await safeRefresh();
    setHistoryTick((value) => value + 1);
    showToast({ message: 'Reference removed; the shared asset and its history are unchanged', tone: 'info' });
  };

  const handleLinkExisting = async (targetId: string, parentId: string | null) => {
    if (!parentId) throw new Error('Choose a parent location first to link an existing asset.');
    await api(`/api/v1/resources/${encodeURIComponent(parentId)}/references`, {
      method: 'POST',
      body: JSON.stringify({ target_id: targetId }),
    });
    const target = resources.find((item) => item.id === targetId);
    notifyModelChanged('resource');
    notifyCatalogChanged('resources');
    await safeRefresh();
    setHistoryTick((value) => value + 1);
    showToast({ message: `Linked "${target?.name || 'existing asset'}"`, tone: 'info' });
  };

  const handleCloneExisting = async (sourceId: string, input: NewResourceInput) => {
    const source = resources.find((item) => item.id === sourceId);
    if (!source) throw new Error('The source asset is no longer in the model.');
    const created = await api<{ id: string; name?: string; code?: string }>(
      `/api/v1/resources/${encodeURIComponent(sourceId)}/clone`,
      {
        method: 'POST',
        body: JSON.stringify({
          version: Number(source.attributes?.version || 1),
          parent_id: input.parent_id,
          name: input.name,
          code: input.code,
          include_descendants: false,
        }),
      },
    );
    const newId = created?.id;
    if (newId) {
      expectModel((list) => list.some((item) => item.id === newId));
      setSelectedResourceId(newId);
    }
    notifyModelChanged('resource');
    notifyCatalogChanged('resources');
    await safeRefresh();
    setHistoryTick((value) => value + 1);
    showToast({ message: `Cloned configuration as "${created?.name || input.name}"`, tone: 'info' });
  };

  const handleInsertSuccess = async ({ message, selectId }: { message: string; selectId?: string }) => {
    if (selectId) {
      setSelectedResourceId(selectId);
      expectModel((list) => list.some((item) => item.id === selectId));
    }
    notifyModelChanged('resource');
    notifyCatalogChanged('resources');
    await safeRefresh();
    setHistoryTick((value) => value + 1);
    showToast({ message, tone: 'info' });
  };

  const handleReferenceSuccess = async ({ message }: { message: string }) => {
    notifyModelChanged('resource');
    notifyCatalogChanged('resources');
    await safeRefresh();
    setHistoryTick((value) => value + 1);
    showToast({ message, tone: 'info' });
  };

  const handleCloneSuccess = async ({ message, newId }: { message: string; newId?: string }) => {
    if (newId) {
      setSelectedResourceId(newId);
      expectModel((list) => list.some((item) => item.id === newId));
    }
    notifyModelChanged('resource');
    notifyCatalogChanged('resources');
    await safeRefresh();
    setHistoryTick((value) => value + 1);
    showToast({ message, tone: 'info' });
  };

  const handleTreeKeyNavigate = useCallback(
    (event: React.KeyboardEvent, node: HierarchyTreeNode) => {
      const { resource, children } = node;
      const expanded = expandedNodes[resource.id] ?? true;
      const index = flatVisibleOrder.findIndex((n) => n.resource.id === resource.id);
      const focusRow = (id: string) => {
        setSelectedResourceId(id);
        window.requestAnimationFrame(() => {
          document.querySelector<HTMLElement>('[role="treeitem"][aria-selected="true"]')?.focus();
        });
      };

      if (event.key === 'ArrowRight') {
        event.preventDefault();
        if (children.length && !expanded) toggleExpand(resource.id);
        else if (children.length && expanded) focusRow(children[0].resource.id);
        return;
      }
      if (event.key === 'ArrowLeft') {
        event.preventDefault();
        if (children.length && expanded) toggleExpand(resource.id);
        else if (resource.parentId) focusRow(resource.parentId);
        return;
      }
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        const next = flatVisibleOrder[index + 1];
        if (next) focusRow(next.resource.id);
        return;
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault();
        const prev = flatVisibleOrder[index - 1];
        if (prev) focusRow(prev.resource.id);
        return;
      }
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        setSelectedResourceId(resource.id);
        return;
      }
      // Shortcuts (WAI-ARIA tree pattern + actions on the focused resource).
      if (event.key === 'Home' || event.key === 'End') {
        event.preventDefault();
        const target = event.key === 'Home' ? flatVisibleOrder[0] : flatVisibleOrder[flatVisibleOrder.length - 1];
        if (target) focusRow(target.resource.id);
        return;
      }
      if (event.key === '*') {
        // Expand every sibling on this level that has children.
        event.preventDefault();
        const siblings = treeSource.filter((item) => (item.parentId || '') === (resource.parentId || ''));
        setExpandedNodes((prev) => {
          const next = { ...prev };
          for (const item of siblings) if (hasChildren(treeSource, item.id)) next[item.id] = true;
          return next;
        });
        return;
      }
      const add = event.key === 'Insert' || (event.key.toLowerCase() === 'n' && event.altKey);
      if (event.key === 'F2' || event.key === 'Delete' || add) {
        if (!access.canConfigure) return;
        event.preventDefault();
        if (mirroredById.has(resource.id) || isMirroredResource(resource)) {
          showToast({ message: add
            ? 'Choose a local parent before adding a resource. Edge branches are read-only.'
            : 'Mirrored Edge resources are read-only.', tone: 'error' });
          return;
        }
        setSelectedResourceId(resource.id);
        if (add) setIsAddModalOpen(true);
        else if (event.key === 'F2') setEditTargetId(resource.id);
        else setArchiveTarget(resource); // Confirmation is required before archiving.
        return;
      }
      // Type-ahead: a letter or digit moves to the next visible resource whose name starts with it.
      if (event.key.length === 1 && /\S/.test(event.key) && !event.ctrlKey && !event.metaKey && !event.altKey) {
        const char = event.key.toLocaleLowerCase();
        const count = flatVisibleOrder.length;
        for (let step = 1; step <= count; step += 1) {
          const candidate = flatVisibleOrder[(index + step) % count];
          if (candidate.resource.name.trim().toLocaleLowerCase().startsWith(char)) {
            event.preventDefault();
            focusRow(candidate.resource.id);
            return;
          }
        }
      }
    },
    [access.canConfigure, expandedNodes, flatVisibleOrder, mirroredById, setSelectedResourceId, showToast, toggleExpand, treeSource],
  );

  const goToAddData = () => {
    if (selectedResource) navigate(`/collector/add-data?resourceId=${encodeURIComponent(selectedResource.id)}`);
  };

  const toastView = <ActionToast toast={toast} onDismiss={dismissToast} />;

  if (!selectedResource && loadState !== 'ready') {
    // Never show the "empty" onboarding while the model is loading or could not be loaded.
    return (
      <div className="space-y-4">
        <div>
          <h1 className="fx-page-title">Asset Hierarchy</h1>
        </div>
        <Card className="border border-[#E3EAF3]">
          <LoadStateNotice subject="the asset model" />
        </Card>
        {toastView}
      </div>
    );
  }

  const archivedDialog = showArchived && canDelete && (
    <ArchivedResourcesDialog
      onClose={() => setShowArchived(false)}
      onRestored={(row, skipped) => {
        setShowArchived(false);
        expectModel((list) => list.some((item) => item.id === row.id));
        notifyModelChanged('resource');
        notifyCatalogChanged('resources', 'signals');
        void safeRefresh();
        setHistoryTick((value) => value + 1);
        showToast({ message: `Restored “${row.name}”${skipped ? ` · ${skipped} signal keys already in use` : ''}`, tone: 'info' });
      }}
    />
  );

  if (!selectedResource) {
    return (
      <div className="space-y-4">
        <div>
          <h1 className="fx-page-title">Asset Hierarchy</h1>
          <p className="fx-page-subtitle">
            No levels or assets yet. Add a top-level resource, then the levels and assets below it.
          </p>
        </div>
        {pageError && (
          <p role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            {pageError}
          </p>
        )}
        <div className="flex items-center gap-2.5">
          {access.canConfigure && <Button variant="primary" icon={<Plus className="w-4 h-4" />} onClick={() => setIsAddModalOpen(true)}>
            Add resource
          </Button>}
          {canDelete && <Button variant="secondary" icon={<Archive className="w-4 h-4" />} onClick={() => setShowArchived(true)}>
            Archived resources
          </Button>}
          {access.canImport && (
            <Button variant="secondary" icon={<UploadCloud className="w-4 h-4" />} onClick={() => setIsImportModalOpen(true)}>
              Import from MQTT topics
            </Button>
          )}
          {archivedDialog}
        </div>
        <AddResourceModal
          isOpen={access.canConfigure && isAddModalOpen}
          onClose={() => setIsAddModalOpen(false)}
          resources={resources}
          defaultParentId={null}
          onAddResource={handleCreateResource}
          onLinkExisting={handleLinkExisting}
          onCloneExisting={handleCloneExisting}
        />
        <ImportTopicsModal
          isOpen={access.canImport && isImportModalOpen}
          onClose={() => setIsImportModalOpen(false)}
          onSuccess={async (count) => {
            await safeRefresh();
            notifyCatalogChanged('resources', 'signals');
            showToast({ message: `Imported ${count} ${count === 1 ? 'resource' : 'resources'}`, tone: 'info' });
          }}
        />
        {toastView}
      </div>
    );
  }

  const unitSignals = selectedSignals;
  const isTelemetryView = rightPanelTab === 'telemetry';
  const lastUpdate = unitSignals.reduce<string>(
    (latest, s) => (s.lastUpdated && (!latest || s.lastUpdated > latest) ? s.lastUpdated : latest),
    '',
  );

  return (
    <div className="space-y-4 animate-in fade-in duration-200">
      {/* Heading and page toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3">
        <div className="min-w-0">
          <h1 className="fx-page-title">Asset Hierarchy</h1>
        </div>
        <div className="flex items-center gap-2 flex-wrap sm:flex-nowrap w-full sm:w-auto">
          <div className="relative w-full sm:w-56">
            <Search className="w-4 h-4 absolute left-3 top-2.5 text-[#94A3B8]" aria-hidden="true" />
            <input
              type="search"
              aria-label="Filter the hierarchy by name or code"
              placeholder="Filter by name or code"
              value={searchTerm}
              onChange={(e) => setSearchTerm(e.target.value)}
              className="fx-input !pl-9 h-9 text-[13px]"
            />
          </div>
          {access.canConfigure && <Button
            variant="primary"
            icon={<Plus className="w-4 h-4" />}
            onClick={() => setIsAddModalOpen(true)}
            className="whitespace-nowrap"
            title={defaultAddParentName ? `Add a resource under ${defaultAddParentName}` : 'Add a resource'}
          >
            Add resource
          </Button>}
          {access.canAttachEdge && (
            <Button
              variant="secondary"
              icon={<Share2 className="w-4 h-4" />}
              onClick={() => {
                setAttachDefaultParentId(selectedResource && !mirroredById.has(selectedResource.id) ? selectedResource.id : '');
                setIsAttachOpen(true);
                void listFleetEdges({ limit: 200 }).then((res) => {
                  const activeEdges = res.items.filter((x) => x.enrollment_state !== 'REVOKED');
                  setFleetChoices(activeEdges);
                  if (activeEdges.length && !attachEdgeId) setAttachEdgeId(activeEdges[0].id);
                }).catch(() => {});
              }}
              className="whitespace-nowrap"
            >
              Attach Edge
            </Button>
          )}
          <MenuButton
            label="More"
            ariaLabel="More hierarchy actions"
            icon={<MoreHorizontal className="w-4 h-4" />}
            items={[
              ...(canDelete ? [{
                key: 'archived',
                label: 'Archived resources…',
                icon: <Archive className="w-4 h-4" />,
                onSelect: () => setShowArchived(true),
              }] : []),
              ...(access.canImport ? [{
                key: 'import',
                label: 'Import from MQTT topics…',
                icon: <UploadCloud className="w-4 h-4" />,
                onSelect: () => setIsImportModalOpen(true),
              }] : []),
              {
                key: 'refresh',
                label: 'Reload model',
                icon: <RefreshCw className="w-4 h-4" />,
                onSelect: () => {
                  setPageError(null);
                  void safeRefresh();
                  setHistoryTick((value) => value + 1);
                },
              },
            ]}
          />
        </div>
      </div>

      {archivedDialog}
      {pageError && (
        <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700 flex items-start justify-between gap-3">
          <span>{pageError}</span>
          <button type="button" onClick={() => setPageError(null)} aria-label="Dismiss error" className="text-red-500 hover:text-red-700">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      <div className="grid grid-cols-12 gap-3.5">
        {/* Hierarchy tree */}
        <div className="col-span-12 lg:col-span-4 min-w-0">          <Card className="h-[420px] lg:h-[calc(100vh-210px)] lg:min-h-[620px] flex flex-col p-0">
            <div className="px-3 py-2 border-b border-[#E3EAF3] flex items-center justify-between gap-2 bg-[#F9FAFD]">
              <span className="text-[12px] font-bold text-[#111B37] uppercase tracking-wider">Hierarchy</span>
              <div className="flex items-center gap-0.5">
                <button
                  type="button"
                  onClick={() => setAllExpanded(true)}
                  title="Expand all"
                  aria-label="Expand all"
                  className="p-1 rounded text-slate-500 hover:text-slate-900 hover:bg-slate-200/80 transition-colors"
                >
                  <ChevronsDown className="w-3.5 h-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => setAllExpanded(false)}
                  title="Collapse all"
                  aria-label="Collapse all"
                  className="p-1 rounded text-slate-500 hover:text-slate-900 hover:bg-slate-200/80 transition-colors"
                >
                  <ChevronsUp className="w-3.5 h-3.5" />
                </button>
                <span className="text-[11px] font-semibold text-[#657794] ml-1 tabular-nums" title="Resources shown">
                  {visibleResources.length}
                </span>
              </div>
            </div>
            <div
              className="p-2 overflow-auto flex-1 min-h-0"
              role="tree"
              aria-label="Asset hierarchy"
              aria-describedby="hierarchy-tree-keys"
            >
              {tree.length === 0 ? (
                <div className="text-center py-8 text-[#94A3B8] text-[13px]">No resource matches “{searchTerm}”.</div>
              ) : (
                tree.map((node) => (
                  <TreeRow
                    key={node.resource.id}
                    node={node}
                    depth={0}
                    selectedId={selectedId}
                    expandedNodes={expandedNodes}
                    edgeBranches={edgeBranches}
                    onToggle={toggleExpand}
                    onSelect={setSelectedResourceId}
                    onSelectData={(id) => {
                      if (id === selectedId) {
                        setRightPanelTab('telemetry');
                      } else {
                        requestedTabRef.current = 'telemetry';
                        setSelectedResourceId(id);
                      }
                    }}
                    onKeyNavigate={handleTreeKeyNavigate}
                  />
                ))
              )}
            </div>
            <p
              id="hierarchy-tree-keys"
              className="px-3 py-1.5 text-[12px] leading-snug text-fx-muted border-t border-[#E3EAF3] bg-[#F9FAFD]"
              title="Keyboard: arrows move and expand, Home / End jump, * expands the level, a letter jumps to a name, For local resources, F2 edits, Insert adds at the nearest available parent and Delete asks to archive."
            >
              ↑↓←→ · * expand level · {selectedIsMirrored ? 'Read-only Edge branch' : 'F2 edit · Ins add · Del archive'}
            </p>
          </Card>
        </div>

        {/* Contents of the selected resource: sub-units or signals */}
        <div className="col-span-12 lg:col-span-4 min-w-0">
          <Card className="h-[460px] lg:h-[calc(100vh-210px)] lg:min-h-[620px] flex flex-col p-0">
            <div className="px-3 py-2 border-b border-[#E3EAF3] flex items-center justify-between gap-2 bg-[#F9FAFD]">
              <div className="flex items-center gap-1 bg-slate-200/70 p-0.5 rounded-lg" role="tablist" aria-label="Contents">
                <button
                  type="button"
                  role="tab"
                  aria-selected={!isTelemetryView}
                  onClick={() => setRightPanelTab('children')}
                  className={`px-2.5 py-1 text-xs font-bold rounded-md transition ${
                    !isTelemetryView ? 'bg-white text-[#0B2545] shadow-xs' : 'text-[#64748B] hover:text-[#0B2545]'
                  }`}
                >
                  Sub-units ({childResources.length})
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={isTelemetryView}
                  onClick={() => setRightPanelTab('telemetry')}
                  className={`px-2.5 py-1 text-xs font-bold rounded-md transition ${
                    isTelemetryView ? 'bg-white text-[#0B2545] shadow-xs' : 'text-[#64748B] hover:text-[#0B2545]'
                  }`}
                >
                  Signals ({unitSignals.length})
                </button>
              </div>
              {isTelemetryView && unitSignals.length > 0 && (
                <button
                  type="button"
                  onClick={() => navigate(`/collector/signals?resourceId=${encodeURIComponent(selectedResource.id)}`)}
                  className="text-[12px] font-semibold text-[#2A82E7] hover:underline whitespace-nowrap"
                >
                  Open in Signals
                </button>
              )}
            </div>

            <div className="p-3 overflow-y-auto flex-1 min-h-0 space-y-2">
              {isTelemetryView ? (
                unitSignals.length === 0 ? (
                  <div className="text-center py-12 px-4 space-y-1.5">
                    <p className="text-[13px] font-semibold text-[#334568]">No signals bound to {selectedResource.name}</p>
                    <p className="text-[12px] text-[#94A3B8]">Use Add data to connect a source and bind its fields.</p>
                  </div>
                ) : (
                  <>
                    <div className="text-[11px] text-[#657794] px-1 flex items-center justify-between">
                      <span>{selectedStatus.label}</span>
                      <span title={lastUpdate ? formatTimestamp(lastUpdate) : undefined}>
                        {lastUpdate ? `Updated ${timeAgo(lastUpdate)}` : 'No value received yet'}
                      </span>
                    </div>
                    {unitSignals.map((sig) => {
                      const quality = normalizeQuality(sig.quality);
                      const label = sig.displayName || sig.key || sig.name;
                      return (
                        <button
                          key={sig.id}
                          type="button"
                          onClick={() => navigate(`/collector/signals?signalId=${encodeURIComponent(sig.id)}`)}
                          className="w-full text-left p-2.5 rounded-xl border border-[#E3EAF3] bg-white hover:border-[#94A3B8] transition-colors"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-xs font-semibold text-[#0B2545] truncate" title={label}>
                              {label}
                            </span>
                            <span
                              className={`text-[12px] font-semibold px-1.5 py-0.5 rounded shrink-0 ${qualityChipClass(quality)}`}
                              title={QUALITY_HINT[quality]}
                            >
                              {QUALITY_LABEL[quality]}
                            </span>
                          </div>
                          <div className="flex items-baseline justify-between gap-2 mt-1">
                            <span className="text-base font-bold font-mono text-[#0B2545] truncate" title={formatCurrentSignalValue(sig.value, sig.quality)}>
                              {formatCurrentSignalValue(sig.value, sig.quality)}
                              {sig.unit && formatCurrentSignalValue(sig.value, sig.quality) !== '—' && (
                                <span className="text-xs font-normal text-[#657794] ml-1">{sig.unit}</span>
                              )}
                            </span>
                            <span className="text-[12px] text-fx-muted shrink-0" title={sig.lastUpdated ? formatTimestamp(sig.lastUpdated) : undefined}>
                              {sig.lastUpdated ? timeAgo(sig.lastUpdated) : '—'}
                            </span>
                          </div>
                          {sig.key && sig.key !== label && (
                            <div className="text-[12px] font-mono text-fx-muted truncate mt-0.5">{sig.key}</div>
                          )}
                        </button>
                      );
                    })}
                  </>
                )
              ) : childResources.length === 0 ? (
                <div className="text-center py-12 px-4 space-y-1.5">
                  <p className="text-[13px] font-semibold text-[#334568]">Nothing under {selectedResource.name} yet</p>
                  {access.canConfigure && <p className="text-[12px] text-[#94A3B8]">Use Add resource to add a level or asset here.</p>}
                  {access.canConfigure && allowedChildTypes(selectedResource.type).length > 0 && (
                    <Button
                      size="sm"
                      variant="secondary"
                      className="mt-2"
                      icon={<Plus className="w-3.5 h-3.5" />}
                      onClick={() => setIsAddModalOpen(true)}
                    >
                      Add under {selectedResource.name}
                    </Button>
                  )}
                </div>
              ) : (
                childResources.map((child) => {
                  const childStatus = aggregateStatus(child.id, signalsByResource, childrenByParent);
                  const grandChildren = (childrenByParent.get(child.id) || []).length;
                  return (
                    <button
                      key={child.id}
                      type="button"
                      onClick={() => setSelectedResourceId(child.id)}
                      className="w-full text-left p-3 rounded-xl border border-[#E3EAF3] hover:border-[#94A3B8] bg-white transition-colors space-y-1.5"
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="text-[#7A8AA3]">
                          <ResourceTypeIcon type={child.type} />
                        </span>
                        <span className="text-[13px] font-semibold text-[#111B37] truncate" title={child.name}>
                          {child.name}
                        </span>
                      </div>
                      <div className="flex items-center justify-between gap-2 text-[11px] text-[#657794]">
                        <span>
                          {resourceTypeLabel(child.type)}
                          {grandChildren > 0 ? ` · ${grandChildren} ${grandChildren === 1 ? 'sub-unit' : 'sub-units'}` : ''}
                        </span>
                        <Badge variant={childStatus.variant} dot={childStatus.count > 0}>
                          {childStatus.label}
                        </Badge>
                      </div>
                    </button>
                  );
                })
              )}
            </div>
          </Card>
        </div>

        {/* Inspector */}
        <div className="col-span-12 lg:col-span-4 min-w-0 space-y-3.5 lg:h-[calc(100vh-210px)] lg:min-h-[620px] lg:overflow-y-auto lg:pr-1">
          <section className="fx-card p-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0 flex-1 basis-[200px]">
                <div className="flex items-center gap-2 min-w-0">
                  <span className="text-[#7A8AA3]">
                    <ResourceTypeIcon type={selectedResource.type} size={18} />
                  </span>
                  <h2 className="text-[18px] font-extrabold text-[#111B37] break-words min-w-0">{selectedResource.name}</h2>
                </div>
                <div className="text-[12px] text-[#657794] mt-1 flex flex-wrap items-center gap-x-2 gap-y-1">
                  <span>{resourceTypeLabel(selectedResource.type)}</span>
                  <span aria-hidden="true">·</span>
                  <span>
                    Code <span className="font-mono text-[#111B37] font-semibold">{selectedResource.code}</span>
                  </span>
                  <Badge variant={selectedStatus.variant} dot={selectedSignals.length > 0}>
                    {selectedStatus.label}
                  </Badge>
                  {selectedIsMirrored && (
                    <Badge variant="neutral">
                      Read-only Edge
                      {selectedMirrorInfo?.edge_label
                        ? ` · ${selectedMirrorInfo.edge_label}`
                        : selectedResource.edge_label
                          ? ` · ${String(selectedResource.edge_label)}`
                          : ''}
                    </Badge>
                  )}
                </div>
              </div>
              {selectedIsMirrored ? (
                <div className="flex items-center gap-2 shrink-0 flex-wrap">
                  {selectedMirrorInfo?.fleet_installation_id && (
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => navigate(`/edge/instances/${encodeURIComponent(selectedMirrorInfo.fleet_installation_id)}`)}
                    >
                      Open Origin Edge
                    </Button>
                  )}
                </div>
              ) : (
              <div className="flex items-center gap-2 shrink-0 flex-wrap">
                {access.canAddData && <Button size="sm" variant="primary" icon={<Plus className="w-3.5 h-3.5" />} onClick={goToAddData}>
                  Add data
                </Button>}
                {access.canConfigure && <Button size="sm" variant="secondary" icon={<Edit2 className="w-3.5 h-3.5" />} onClick={() => setEditTargetId(selectedResource.id)}>
                  Edit
                </Button>}
                {access.canDelete && <Button size="sm" variant="danger" icon={<Trash2 className="w-3.5 h-3.5" />} onClick={() => setDeleteTarget(selectedResource)}>Delete</Button>}
                {access.canConfigure && <MenuButton
                  size="sm"
                  label="More"
                  ariaLabel={`More actions for ${selectedResource.name}`}
                  icon={<MoreHorizontal className="w-3.5 h-3.5" />}
                  items={[
                    ...((canDelete && authState.status === 'authenticated' && authState.user.role === 'ADMINISTRATOR' && capabilities.can_manage_local_resources && ['site','plant'].includes(selectedResource.type)) ? [{key:'factory-preview',label:'Preview factory restructuring…',icon:<Layers className="w-4 h-4"/>,onSelect:()=>void openFactoryPreview(selectedResource)}] : []),
                    {
                      key: 'insert-parent',
                      label: 'Insert parent above…',
                      icon: <Layers className="w-4 h-4" />,
                      onSelect: () => {
                        setInsertMode('wrap');
                        setInsertTargetId(selectedResource.id);
                      },
                    },
                    ...(childResources.length > 0
                      ? [
                          {
                            key: 'insert-under',
                            label: 'Insert level for children…',
                            icon: <Layers className="w-4 h-4" />,
                            onSelect: () => {
                              setInsertMode('under');
                              setInsertTargetId(selectedResource.id);
                            },
                          },
                        ]
                      : []),
                    {
                      key: 'clone',
                      label: 'Clone configuration…',
                      icon: <Copy className="w-4 h-4" />,
                      onSelect: () => setCloneSourceId(selectedResource.id),
                    },
                    {
                      key: 'reference',
                      label: 'Link existing asset…',
                      icon: <Link2 className="w-4 h-4" />,
                      onSelect: () => setReferenceAnchorId(selectedResource.id),
                    },
                    {
                      key: 'move',
                      label: 'Move…',
                      icon: <ArrowRightLeft className="w-4 h-4" />,
                      onSelect: () => setMoveTargetId(selectedResource.id),
                    },
                    {
                      key: 'archive',
                      label: 'Archive…',
                      icon: <Archive className="w-4 h-4" />,
                      danger: true,
                      onSelect: () => setArchiveTarget(selectedResource),
                    },
                  ]}
                />}
              </div>
              )}
            </div>
          </section>

          <div className="grid grid-cols-1 xl:grid-cols-2 gap-3.5">
            <Card title="Details" className="min-h-[220px]">
              <div className="space-y-3 text-[12px]">
                <div>
                  <span className="text-[#94A3B8] block text-[11px] uppercase font-bold">Description</span>
                  <p className="text-[#111B37] mt-0.5 whitespace-pre-wrap break-words">
                    {detail?.description ? detail.description : <span className="text-[#94A3B8]">No description</span>}
                  </p>
                </div>
                <div className="pt-2 border-t border-[#E3EAF3]">
                  <span className="text-[#94A3B8] block text-[11px] uppercase font-bold mb-1">Properties</span>
                  {declaredProperties.length > 0 ? (
                    declaredProperties.map(([k, v]) => (
                      <div key={k} className="flex justify-between gap-3 py-1 border-b border-[#F1F5FA] last:border-0">
                        <span className="text-[#657794] break-all">{k}</span>
                        <span className="font-semibold text-[#111B37] text-right break-all">
                          {typeof v === 'string' ? v : JSON.stringify(v)}
                        </span>
                      </div>
                    ))
                  ) : (
                    <p className="text-[#94A3B8]">No properties.</p>
                  )}
                </div>
              </div>
            </Card>

            <Card title="Location" className="min-h-[220px]">
              <div className="space-y-3 text-[12px]">
                <div>
                  <span className="text-[#94A3B8] block text-[11px] uppercase font-bold">Path</span>
                  <nav aria-label="Path" className="mt-1 flex flex-wrap items-center gap-1 text-[#111B37]">
                    {breadcrumb.map((item, idx) => (
                      <React.Fragment key={item.id}>
                        {idx > 0 && <ChevronRight className="w-3 h-3 text-[#CBD5E1]" aria-hidden="true" />}
                        {item.id === selectedResource.id ? (
                          <span className="font-semibold break-words">{item.name}</span>
                        ) : (
                          <button
                            type="button"
                            onClick={() => setSelectedResourceId(item.id)}
                            className="hover:underline text-[#334568] break-words text-left"
                          >
                            {item.name}
                          </button>
                        )}
                      </React.Fragment>
                    ))}
                  </nav>
                </div>
                <div className="pt-2 border-t border-[#E3EAF3] grid grid-cols-2 gap-2">
                  <div>
                    <span className="text-[#94A3B8] block text-[11px] uppercase font-bold">Sub-units</span>
                    <span className="text-[18px] font-extrabold text-[#111B37] tabular-nums">{childResources.length}</span>
                  </div>
                  <div>
                    <span className="text-[#94A3B8] block text-[11px] uppercase font-bold">Signals</span>
                    <span className="text-[18px] font-extrabold text-[#111B37] tabular-nums">{selectedSignals.length}</span>
                  </div>
                </div>
                <Button
                  size="sm"
                  variant="secondary"
                  className="w-full"
                  icon={<Share2 className="w-3.5 h-3.5" />}
                  onClick={() => navigate(`/factory/graph?resourceId=${encodeURIComponent(selectedResource.id)}`)}
                >
                  View in Knowledge Graph
                </Button>
              </div>
            </Card>
          </div>

          <Card title="References">
            <div className="space-y-2.5 text-[12px]">
              {selectedIncomingReferences.length === 0 && selectedOutgoingReferences.length === 0 ? (
                <p className="text-[#94A3B8]">
                  No secondary references. A shared asset keeps one ID and one primary hierarchy path.
                </p>
              ) : (
                <>
                  {selectedIncomingReferences.length > 0 && (
                    <div>
                      <span className="text-[#94A3B8] block text-[11px] uppercase font-bold mb-1">Linked from</span>
                      <ul className="divide-y divide-[#F1F5FA]">
                        {selectedIncomingReferences.map((edge) => (
                          <li key={edge.id} className="py-1.5 flex items-center justify-between gap-2">
                            <button
                              type="button"
                              onClick={() => setSelectedResourceId(edge.from_id)}
                              className="text-left min-w-0 hover:underline"
                            >
                              <span className="block truncate font-semibold text-[#111B37]">
                                {edge.from_name || edge.from_id}
                              </span>
                              <span className="block truncate text-[12px] font-mono text-fx-muted" title={edge.from_path || ''}>
                                {edge.from_path || edge.from_code}
                              </span>
                            </button>
                            {access.canConfigure && !selectedIsMirrored && (
                              <button
                                type="button"
                                onClick={() => void handleUnlinkReference(edge)}
                                className="text-[11px] text-[#DB2028] font-semibold hover:underline shrink-0"
                              >
                                Unlink
                              </button>
                            )}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {selectedOutgoingReferences.length > 0 && (
                    <div>
                      <span className="text-[#94A3B8] block text-[11px] uppercase font-bold mb-1">Linked assets</span>
                      <ul className="divide-y divide-[#F1F5FA]">
                        {selectedOutgoingReferences.map((edge) => (
                          <li key={edge.id} className="py-1.5 flex items-center justify-between gap-2">
                            <button
                              type="button"
                              onClick={() => setSelectedResourceId(edge.to_id)}
                              className="text-left min-w-0 hover:underline"
                            >
                              <span className="block truncate font-semibold text-[#111B37]">
                                {edge.to_name || edge.to_id}{' '}
                                <span className="font-mono text-[12px] text-fx-muted">{edge.to_code}</span>
                              </span>
                              <span className="block truncate text-[12px] font-mono text-fx-muted" title={edge.to_path || ''}>
                                {edge.to_path}
                              </span>
                            </button>
                            {access.canConfigure && !selectedIsMirrored && (
                              <button
                                type="button"
                                onClick={() => void handleUnlinkReference(edge)}
                                className="text-[11px] text-[#DB2028] font-semibold hover:underline shrink-0"
                              >
                                Unlink
                              </button>
                            )}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </>
              )}
              {selectedReferencePaths.length > 0 && (
                <div className="pt-2 border-t border-[#E3EAF3] text-[11px] text-[#657794] space-y-0.5">
                  <span className="block text-fx-muted text-[12px] uppercase font-bold">All paths for {selectedResource.name}</span>
                  {selectedReferencePaths.map((item) => (
                    <p key={item.relationId} className="break-all font-mono" title={item.path}>
                      {item.path}
                    </p>
                  ))}
                </div>
              )}
              {access.canConfigure && !selectedIsMirrored && (
                <Button
                  size="sm"
                  variant="secondary"
                  className="w-full"
                  icon={<Link2 className="w-3.5 h-3.5" />}
                  onClick={() => setReferenceAnchorId(selectedResource.id)}
                >
                  Link existing asset
                </Button>
              )}
            </div>
          </Card>

          <Card title="Change history">
            {auditState === 'error' ? (
              <p className="text-[12px] text-[#94A3B8] py-2">
                The change history could not be loaded.{' '}
                <button type="button" className="text-[#2A82E7] hover:underline" onClick={() => setHistoryTick((v) => v + 1)}>
                  Try again
                </button>
              </p>
            ) : historyItems.length === 0 ? (
              <p className="text-[12px] text-[#94A3B8] py-2">{auditState === 'loading' ? 'Loading…' : 'No changes recorded yet.'}</p>
            ) : (
              <ol className="divide-y divide-[#F1F5FA]">
                {historyItems.map(({ row, text: entry }) => (
                  <li key={row.id} className="py-2 flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <p className="text-[12px] text-[#111B37]">
                        <span className="font-semibold">{entry.actor}</span> {entry.action}
                      </p>
                      {entry.detail && <p className="text-[11px] text-[#657794] mt-0.5 break-words">{entry.detail}</p>}
                    </div>
                    <time
                      dateTime={row.occurred_at}
                      title={formatTimestamp(row.occurred_at)}
                      className="text-[11px] text-[#94A3B8] whitespace-nowrap shrink-0"
                    >
                      {timeAgo(row.occurred_at)}
                    </time>
                  </li>
                ))}
              </ol>
            )}
          </Card>
        </div>
      </div>

      <AddResourceModal
        isOpen={access.canConfigure && isAddModalOpen}
        onClose={() => setIsAddModalOpen(false)}
        resources={resources}
        defaultParentId={defaultAddParentId}
        onAddResource={handleCreateResource}
        onLinkExisting={handleLinkExisting}
        onCloneExisting={handleCloneExisting}
      />

      <ImportTopicsModal
        isOpen={access.canImport && isImportModalOpen}
        onClose={() => setIsImportModalOpen(false)}
        onSuccess={async (count) => {
          await safeRefresh();
          notifyCatalogChanged('resources', 'signals');
          showToast({ message: `Imported ${count} ${count === 1 ? 'resource' : 'resources'}`, tone: 'info' });
        }}
      />

      {/* Never expose the previous record for a render while detail is reloading. */}
      <EditResourceModal
        key={editTarget?.id ?? 'closed'}
        isOpen={access.canConfigure && Boolean(editTarget)}
        onClose={() => setEditTargetId(null)}
        resource={editTarget}
        resources={resources}
        onSuccess={async (updated) => {
          const editedId = editTarget?.id;
          if (editedId) {
            expectModel((list) => {
              const item = list.find((row) => row.id === editedId);
              return !item || (item.name === updated.name && item.code === updated.code);
            });
          }
          notifyModelChanged('resource');
          notifyCatalogChanged('resources');
          await safeRefresh();
          setHistoryTick((value) => value + 1);
          showToast({ message: `Saved "${updated.name}"`, tone: 'info' });
        }}
      />

      {access.canConfigure && moveTarget && (
      <MoveResourceModal
        isOpen
        onClose={() => setMoveTargetId(null)}
        selectedResource={moveTarget}
        allResources={resources}
        onMoveResource={handleMoveResource}
      />
      )}

      <ConfirmDialog isOpen={Boolean(factoryPreviewName)} title={`Preview ${factoryPreviewName || ''}`} message="No changes are made by this preview." confirmLabel="Close" variant="primary" error={factoryPreviewError} onConfirm={closeFactoryPreview} onCancel={closeFactoryPreview} wide>
        {!factoryPreview && !factoryPreviewError && <p>Loading…</p>}
        {factoryPreview && <div className="space-y-2 text-[12px]">
          <p>{factoryPreview.cells.length} Cells · {factoryPreview.machine_ids.length} Machines · {factoryPreview.signal_count} signals · {factoryPreview.binding_count} bindings</p>
          {factoryPreview.cells.map(cell=><div key={cell.resource_id}><strong>{cell.resource_name}</strong> → {cell.direct_children.map(child=>child.name).join(', ') || 'No children'}</div>)}
          {factoryPreview.blockers.map((blocker,index)=><p className="text-red-700" key={index}>{blocker.message || 'Unresolved dependency'}</p>)}
          <p>This preview lists the cells in the selected branch and their direct children.</p>
        </div>}
      </ConfirmDialog>
      <ConfirmDialog
        isOpen={access.canDelete && Boolean(deleteTarget)} title={`Delete ${deleteTarget?.name || 'resource'} permanently?`}
        message="Only this resource will be deleted. Its direct children will move to its parent. This cannot be undone."
        confirmLabel="Delete permanently" variant="danger" wide
        error={deleteError}
        confirmDisabled={!deleteImpact?.can_promote || deleteTyped !== deleteTarget?.code}
        onCancel={() => setDeleteTarget(null)}
        onConfirm={async () => {
          if (!deleteTarget || !deleteImpact?.can_promote || deleteTyped !== deleteTarget.code) return;
          try {
            const params = new URLSearchParams({version:String(deleteImpact.version), impact_token:deleteImpact.impact_token});
            await api(`/api/v1/resources/${encodeURIComponent(deleteTarget.id)}?${params}`, {method:'DELETE'});
            expectModel((list) => !list.some((item) => item.id === deleteTarget.id));
            setDeleteTarget(null); notifyModelChanged('resource'); notifyCatalogChanged('resources','signals');
            showToast({message:'Resource deleted',tone:'info'});
          } catch (error) { setDeleteError(translateApiError(error)); setDeleteImpact(null); }
        }}>
        {!deleteImpact && !deleteError && <p>Checking dependencies…</p>}
        {deleteImpact && <div className="space-y-3 text-[12px]">
          <p>{deleteImpact.direct_children.length} children → {deleteImpact.parent_name || 'Top level'}</p>
          <ul className="list-disc pl-5">{deleteImpact.direct_children.map(child => <li key={child.id}>{child.name}</li>)}</ul>
          {[...deleteImpact.blockers,...deleteImpact.conflicts,...deleteImpact.strict_violations].map((item,index) => <p className="text-red-700" key={index}>{item.message}</p>)}
          {deleteImpact.can_promote && <label className="block">Type {deleteTarget?.code} to confirm<input className="block border rounded px-2 py-1 w-full" value={deleteTyped} onChange={event=>setDeleteTyped(event.target.value)}/></label>}
        </div>}
      </ConfirmDialog>

      <ArchiveResourceModal
        isOpen={access.canConfigure && Boolean(archiveTarget)}
        resource={archiveTarget}
        childCount={archiveTarget ? resources.filter((item) => item.parentId === archiveTarget.id).length : 0}
        signalCount={archiveTarget ? signals.filter((s) => s.resourceId === archiveTarget.id).length : 0}
        onClose={() => setArchiveTarget(null)}
        onConfirm={confirmArchive}
        onPromote={archiveTarget ? () => handlePromoteResource(archiveTarget) : undefined}
      />

      {access.canConfigure && insertTarget && (
        <InsertResourceModal
          isOpen
          onClose={() => setInsertTargetId(null)}
          target={insertTarget}
          allResources={resources}
          initialMode={insertMode}
          onSuccess={handleInsertSuccess}
        />
      )}

      {access.canConfigure && referenceAnchor && (
        <ReferenceResourceModal
          isOpen
          onClose={() => setReferenceAnchorId(null)}
          anchor={referenceAnchor}
          allResources={resources}
          onSuccess={handleReferenceSuccess}
        />
      )}

      {access.canConfigure && cloneSource && (
        <CloneResourceModal
          isOpen
          onClose={() => setCloneSourceId(null)}
          source={cloneSource}
          allResources={resources}
          onSuccess={handleCloneSuccess}
        />
      )}

      {access.canAttachEdge && isAttachOpen && (
        <ModalPortal>
          <div className="fixed inset-0 z-50 bg-[#0B2545]/40 backdrop-blur-[1px] flex items-center justify-center p-4" role="dialog" aria-modal="true">
            <div className="bg-white rounded-2xl border border-[#E3EAF3] p-6 w-full max-w-lg shadow-xl space-y-4 max-h-[90vh] overflow-y-auto">
              <h2 className="text-[17px] font-bold text-[#111B37]">Attach Edge Subtree</h2>
              <div>
                <label className="block text-[12px] font-semibold text-[#334568] mb-1">Edge installation</label>
                <select value={attachEdgeId} onChange={(e) => setAttachEdgeId(e.target.value)} className="fx-input w-full" required>
                  {fleetChoices.length === 0 && <option value="">No paired Edge available</option>}
                  {fleetChoices.map((fc) => (
                    <option key={fc.id} value={fc.id}>{fc.label} ({fc.link_status})</option>
                  ))}
                </select>
              </div>
              {attachEdgeId ? (
                <EdgeMountPreview
                  key={attachEdgeId}
                  edgeId={attachEdgeId}
                  centerResources={rawResources}
                  defaultParentId={attachDefaultParentId}
                  inline
                  submitLabel="Attach Edge"
                  onClose={() => setIsAttachOpen(false)}
                  onSaved={() => {
                    showToast({ message: 'Edge attached to the asset hierarchy.', tone: 'info' });
                  }}
                />
              ) : (
                <div className="flex justify-end">
                  <Button variant="secondary" type="button" onClick={() => setIsAttachOpen(false)}>Cancel</Button>
                </div>
              )}
            </div>
          </div>
        </ModalPortal>
      )}

      {toastView}
    </div>
  );
};
