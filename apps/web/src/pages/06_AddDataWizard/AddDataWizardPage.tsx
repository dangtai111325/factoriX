import { countLabel } from '../../lib/countLabel';
import { collectorAccess } from '../../features/collector/collectorAccess';
import { useAuth } from '../../features/auth';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  Braces,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Circle,
  Layers,
  Network,
  Play,
  Plus,
  RefreshCw,
  Search,
  X,
} from 'lucide-react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useApp } from '../../store/AppContext';
import { useInstallation } from '../../features/installation';
import { AcquisitionJob, JobMode, ProtocolType, ResourceNode, SqlParameter, SqlSourceConfig } from '../../types';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { validateTopicFilter } from '../../utils/mqttTopic';
import { api, ApiError } from '../../api/client';
import { BrowseNode, COLLECTOR_STARTING_MESSAGE, CommissionResult, httpReadMethod, runCapture, runConnectionTest, runProtocolBrowse, runQueryPreview, sqlMappingVerified, SqlPreview, useCollectorStarting } from '../../lib/commissioning';
import { formatValue } from '../../lib/format';
import { ConnectionFormModal, SavedConnection } from '../05_Connections/ConnectionFormModal';
import { ModalPortal } from '../../components/modals/ModalPortal';
import { isNewProtocol, PROTOCOL_LABEL, protocolFromApi, storedProtocol, useConnectorTypes } from '../../lib/protocols';
import { ConnectionStatusCell } from '../05_Connections/connectionStatus';
import { fieldSummary } from '../05_Connections/JobFields';
import { TestResultPanel } from '../05_Connections/TestResultPanel';
import { DEFAULT_HTTP_RATE_LIMIT, httpPathsOfConnection, rateBudget } from '../05_Connections/httpRate';
import { ALL_PROTOCOLS, matchesProtocolSearch } from '../05_Connections/protocolCatalog';
import { FieldTable } from './FieldTable';
import { collectionFieldIssue, collectionRequestId, fieldEditorId, verifyCollectionReceipt, type CollectionReceipt, type FieldCell } from './collectionStart';
import { reviewMapping } from './mappingReview';
import { browseNodeLabel, confirmedPath, findBrowsedNodes, objectsPath, rememberFolder, type OpcBookmark, type OpcPath, type VisitedFolder } from './opcBrowse';
import { ConfigureAddressModal } from './address-editors/ConfigureAddressModal';
import { JsonSampleTree } from './JsonSampleTree';
import { SimilarResourcesDialog } from './SimilarResourcesDialog';
import { useLeaveGuard } from './useLeaveGuard';
import { useStepHistory } from '../../lib/useStepHistory';
import { notifyCatalogChanged } from '../../lib/catalogSync';
import { ResourceTreeNode, buildResourceTree, resourceTreeMatches, resourceTypeGlyph } from '../../components/tree/resourceTree';
import { isEnterSubmit } from '../08_SignalsCatalog/enterSubmit';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { formatInterval, pollIntervalMin, validatePollInterval } from '../05_Connections/pollInterval';
import {
  JNode,
  JsonParseError,
  evaluateNode,
  fromValue,
  hasSiblingTimestamp,
  inferDataType,
  nodePreview,
  parseOrderedJson,
  validMappingPath,
} from './jsonTree';
import {
  AddressSettings,
  FieldRow,
  TargetRewrite,
  TimestampMode,
  addressKindFor,
  applyRewrite,
  buildAddress,
  describeAddress,
  signalTypeForStructured,
  emptyRow,
  keyFromRawName,
  nodeIdField,
  parseRegisterMap,
  rewriteProblems,
  rewriteText,
  targetAddress,
  validateRows,
} from './wizardModel';

// Hierarchy tree helpers are shared with the Data Model builder's data picker (components/tree/resourceTree).
type WizardTreeNode = ResourceTreeNode<ResourceNode>;
const buildWizardTree = (items: ResourceNode[]): WizardTreeNode[] => buildResourceTree(items);
const nodeOrDescendantMatches = (node: WizardTreeNode, query: string): boolean => resourceTreeMatches(node, query);
const typeIcon = resourceTypeGlyph;

interface ConnDetail {
  id: string;
  name: string;
  protocol: string;
  site_id: string;
  edge_id: string;
  version: number;
  config_json?: Record<string, unknown>;
  jobs?: AcquisitionJob[];
}

interface SampleView {
  topic: string;
  count: number;
  root: JNode;
  /** True when the Center returned no original text: key order may differ from the payload. */
  reordered: boolean;
}

const JSON_PROTOCOLS: ProtocolType[] = ['mqtt', 'http', 'websocket'];
const DRAFT_KEY = 'fx.addData.draft.v2';

interface Draft {
  pendingStartId?: string;
  step: number;
  targetId: string;
  connectionId: string;
  fields: FieldRow[];
  mqttTopicFilter: string;
  mqttQos: number;
  httpPath: string;
  intervalMs: number;
  modbusUnitId: number;
  rawInherit?: boolean;
  timestampMode: TimestampMode;
  timestampPath: string;
  opcTimestampNodeId: string;
  opcBookmark?: OpcBookmark;
  rewrites: TargetRewrite[];
  jobChoice: string;
  jobName: string;
  jobMode: JobMode | '';
  jobTimeout: string;
  sqlSource: string;
  sqlParameters: string;
  sqlTimestamp: string;
}

/**
 * The wizard has five steps. `?step=N` is 1-based (the URL the history helper writes), so 1..5 is
 * accepted and anything else is ignored.
 */
function stepFromParam(raw: string | null): number | null {
  if (raw == null || raw.trim() === '') return null;
  const n = Number.parseInt(raw, 10);
  if (!Number.isFinite(n) || n < 1 || n > 5) return null;
  return n;
}

function readDraft(): Partial<Draft> | null {
  try {
    const raw = sessionStorage.getItem(DRAFT_KEY);
    return raw ? (JSON.parse(raw) as Partial<Draft>) : null;
  } catch (error) {
    console.warn('Add Data draft could not be read', error);
    return null;
  }
}

export const AddDataWizardPage: React.FC = () => {
  const { capabilities } = useInstallation();
  const { state } = useAuth();
  const access = collectorAccess(state.status === 'authenticated' ? state.user.permissions : null, capabilities);
  const navigate = useNavigate();
  if (!capabilities.can_collect_ot || !access.canConfigure) {
    return <div className="max-w-2xl mx-auto py-12"><Card className="p-6 space-y-3">
      <h1 className="text-[18px] font-bold text-fx-ink">Add Data</h1>
      <p role="alert">{!capabilities.can_collect_ot
        ? 'Direct OT onboarding is available only on Edge installations.'
        : 'Configuration permission is required to add data.'}</p>
      <Button variant="outline" onClick={() => navigate('/overview')}>Back to Overview</Button>
    </Card></div>;
  }
  return <AuthorizedAddDataWizard />;
};

const AuthorizedAddDataWizard: React.FC = () => {
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const { resources, connections, edges, signals, refresh } = useApp();
  const { capabilities } = useInstallation();

  const queryResourceId = searchParams.get('resourceId');
  const queryConnectionId = searchParams.get('connectionId');

  // The step comes from the URL first (?step=N, 1-based): a reload or a deep link on ?step=2 opens on
  // Step 2. It used to start at 1 and rely on a later effect, which left Step 1 highlighted.
  const [currentStep, setCurrentStep] = useState(() => stepFromParam(searchParams.get('step')) ?? 1);
  const urlStep = stepFromParam(searchParams.get('step'));

  // Step 1
  const [selectedTargetId, setSelectedTargetId] = useState('');
  const [targetSearch, setTargetSearch] = useState('');
  const [expandedTargetNodes, setExpandedTargetNodes] = useState<Record<string, boolean>>({});

  // Step 2
  const [connectionSearch, setConnectionSearch] = useState('');
  const [sourceProtocolFilter, setSourceProtocolFilter] = useState('all');
  const [selectedConnectionId, setSelectedConnectionId] = useState('');
  const [connDetail, setConnDetail] = useState<ConnDetail | null>(null);
  const [connDetailError, setConnDetailError] = useState<string | null>(null);
  const [isConnFormOpen, setIsConnFormOpen] = useState(false);
  const [newConnCreated, setNewConnCreated] = useState<SavedConnection | null>(null);

  const [jobChoice, setJobChoice] = useState('');
  const [jobName, setJobName] = useState('');
  const [jobMode, setJobMode] = useState<JobMode | ''>('');
  const [jobTimeout, setJobTimeout] = useState('3000');
  const [sqlSource, setSqlSource] = useState('');
  const [sqlParameters, setSqlParameters] = useState('{}');
  const [sqlTimestamp, setSqlTimestamp] = useState('');
  const [paramName, setParamName] = useState('');
  const [sqlPreview, setSqlPreview] = useState<{ key: string; data: SqlPreview } | null>(null);
  const [testedSqlKey, setTestedSqlKey] = useState<string | null>(null);
  const testSequence = useRef(0);
  const [sqlPreviewBusy, setSqlPreviewBusy] = useState(false);
  const [sqlPreviewError, setSqlPreviewError] = useState('');
  const connectorTypes = useConnectorTypes(capabilities.can_collect_ot);

  // Step 3
  const [mqttTopicFilter, setMqttTopicFilter] = useState('');
  const [mqttQos, setMqttQos] = useState(1);
  const [httpPath, setHttpPath] = useState('');
  const [postAction, setPostAction] = useState<'capture' | 'test' | 'start' | null>(null);
  const [intervalMs, setIntervalMs] = useState(1000);
  const [modbusUnitId, setModbusUnitId] = useState(1);
  const [addressError, setAddressError] = useState<string | null>(null);
  const [discovering, setDiscovering] = useState(false);
  const [discovered, setDiscovered] = useState<string[] | null>(null);
  const [discoverError, setDiscoverError] = useState<string | null>(null);

  // Step 4
  const [fields, setFields] = useState<FieldRow[]>([]);
  const [editingAddressId, setEditingAddressId] = useState<string | null>(null);
  const [timestampMode, setTimestampMode] = useState<TimestampMode>('sibling');
  const [timestampPath, setTimestampPath] = useState('');
  const [opcTimestampNodeId, setOpcTimestampNodeId] = useState('');
  const [capturing, setCapturing] = useState(false);
  const [captureError, setCaptureError] = useState<string | null>(null);
  const [captureWarning, setCaptureWarning] = useState<string | null>(null);
  const [discoverWarning, setDiscoverWarning] = useState<string | null>(null);
  const [samples, setSamples] = useState<SampleView[]>([]);
  const [sampleIndex, setSampleIndex] = useState(0);
  const [pasteOpen, setPasteOpen] = useState(false);
  const [pasteText, setPasteText] = useState('');
  const [pasteError, setPasteError] = useState<string | null>(null);
  const [mapText, setMapText] = useState('');
  const [mapMessage, setMapMessage] = useState<string | null>(null);
  const [nodeText, setNodeText] = useState('');
  const [nodeMessage, setNodeMessage] = useState<string | null>(null);
  const [browseStack, setBrowseStack] = useState<OpcPath>([]);
  const [opcBookmark, setOpcBookmark] = useState<OpcBookmark>();
  const [visitedFolders, setVisitedFolders] = useState<VisitedFolder[]>([]);
  const [browseSearch, setBrowseSearch] = useState('');
  const browseSequence = useRef(0);
  const browseMatches = useMemo(() => findBrowsedNodes(visitedFolders, browseSearch), [visitedFolders, browseSearch]);
  const previousFolder = confirmedPath(opcBookmark, selectedConnectionId, connDetail?.version);
  const [browseNodes, setBrowseNodes] = useState<BrowseNode[] | null>(null);
  const [browsing, setBrowsing] = useState(false);
  const [browseError, setBrowseError] = useState<string | null>(null);
  const [rowsError, setRowsError] = useState<string | null>(null);

  // Step 4/5: tests
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<CommissionResult | null>(null);
  const [liveValues, setLiveValues] = useState<Record<string, string>>({});
  const [acceptedAliases, setAcceptedAliases] = useState<string | null>(null);
  const [acceptedUnitless, setAcceptedUnitless] = useState<string | null>(null);
  const [acceptUntested, setAcceptUntested] = useState(false);

  // Step 5
  const [rewrites, setRewrites] = useState<TargetRewrite[]>([]);
  const [rawInherit, setRawInherit] = useState(true);
  const [similarOpen, setSimilarOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [pendingStartId, setPendingStartId] = useState<string>();
  const [receiptMessage, setReceiptMessage] = useState<string>();
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitField, setSubmitField] = useState<{ id: string; key: string; cell: FieldCell }>();
  const pendingEditor = useRef<string>();
  const editField = (rowId: string, cell: FieldCell) => {
    pendingEditor.current = fieldEditorId(rowId, cell);
    setCurrentStep(4);
  };
  useEffect(() => {
    // useStepHistory may go back to the previous browser entry and restore its scroll position.
    if (currentStep !== 4 || urlStep !== 4 || !pendingEditor.current) return;
    const editor = document.getElementById(pendingEditor.current);
    pendingEditor.current = undefined;
    editor?.focus({ preventScroll: true });
    editor?.scrollIntoView({ block: 'center', inline: 'center' });
  }, [currentStep, urlStep]);
  const [confirmCancelOpen, setConfirmCancelOpen] = useState(false);
  const [cancelError, setCancelError] = useState<string | null>(null);

  /** Connection whose interval / unit id come from the restored draft instead of the server. */
  const draftConnectionRef = useRef<string | null>(null);
  /** QoS chosen by the user in this wizard; otherwise it follows the connection's default QoS. */
  const qosTouchedRef = useRef(false);
  const [connectionQos, setConnectionQos] = useState<number | null>(null);
  const collectorStarting = useCollectorStarting();
  /** Value read from the OPC UA source-time node by the last test (R2-AD-05). */
  const [sourceTimeValue, setSourceTimeValue] = useState<string | null>(null);

  // Restore draft, then apply deep-link parameters. R3-AD-02: a draft started from a deep link
  // (?resourceId= / ?connectionId=, e.g. "Add data" on a filtered Signals page) is restored too when
  // the link still points at the same target / connection — F5 keeps the URL, so it used to drop it.
  const restoredDraftRef = useRef(false);
  /** The draft / deep link has been applied: a ?step in the URL can be judged against the restored state. */
  const [draftApplied, setDraftApplied] = useState(false);
  useEffect(() => {
    const draft = readDraft();
    const matchesQuery =
      Boolean(draft) &&
      (!queryResourceId || draft?.targetId === queryResourceId) &&
      (!queryConnectionId || draft?.connectionId === queryConnectionId);
    restoredDraftRef.current = false;
    if (draft && matchesQuery) {
      restoredDraftRef.current = true;
      if (draft.pendingStartId) setPendingStartId(draft.pendingStartId);
      draftConnectionRef.current = draft.connectionId || null;
      if (draft.targetId) setSelectedTargetId(draft.targetId);
      if (draft.connectionId) setSelectedConnectionId(draft.connectionId);
      if (Array.isArray(draft.fields)) setFields(draft.fields);
      if (draft.mqttTopicFilter) setMqttTopicFilter(draft.mqttTopicFilter);
      if (typeof draft.mqttQos === 'number') setMqttQos(draft.mqttQos);
      if (draft.httpPath) setHttpPath(draft.httpPath);
      if (typeof draft.intervalMs === 'number') setIntervalMs(draft.intervalMs);
      if (typeof draft.modbusUnitId === 'number') setModbusUnitId(draft.modbusUnitId);
      if (typeof draft.rawInherit === 'boolean') setRawInherit(draft.rawInherit);
      if (draft.timestampMode) setTimestampMode(draft.timestampMode);
      if (draft.timestampPath) setTimestampPath(draft.timestampPath);
      if (draft.opcTimestampNodeId) setOpcTimestampNodeId(draft.opcTimestampNodeId);
      if (draft.opcBookmark) setOpcBookmark(draft.opcBookmark);
      if (Array.isArray(draft.rewrites)) setRewrites(draft.rewrites);
      setJobChoice(draft.jobChoice || '');
      setJobName(draft.jobName || '');
      setJobMode(draft.jobMode || '');
      setJobTimeout(draft.jobTimeout || '3000');
      setSqlSource(draft.sqlSource || '');
      setSqlParameters(draft.sqlParameters || '{}');
      setSqlTimestamp(draft.sqlTimestamp || '');
      // An explicit ?step in the URL is the user's place; the remembered draft step only fills in
      // when the URL does not say.
      if (urlStep) setCurrentStep(urlStep);
      else if (draft.step) setCurrentStep(draft.step);
    }
    if (queryResourceId) setSelectedTargetId(queryResourceId);
    if (queryConnectionId) {
      setSelectedConnectionId(queryConnectionId);
      if (!restoredDraftRef.current && !urlStep) setCurrentStep(queryResourceId ? 2 : 1);
    }
    setDraftApplied(true);
  }, [queryResourceId, queryConnectionId, urlStep]);

  useEffect(() => {
    if (!selectedTargetId && !selectedConnectionId && fields.length === 0) return;
    const draft: Draft = {
      pendingStartId,
      step: currentStep,
      targetId: selectedTargetId,
      connectionId: selectedConnectionId,
      fields,
      mqttTopicFilter,
      mqttQos,
      httpPath,
      intervalMs,
      modbusUnitId,
      rawInherit,
      timestampMode,
      timestampPath,
      opcTimestampNodeId,
      opcBookmark,
      rewrites, jobChoice, jobName, jobMode, jobTimeout, sqlSource, sqlParameters, sqlTimestamp,
    };
    try {
      sessionStorage.setItem(DRAFT_KEY, JSON.stringify(draft));
    } catch (error) {
      console.warn('Add Data draft could not be saved', error);
    }
  }, [pendingStartId, currentStep, selectedTargetId, selectedConnectionId, fields, mqttTopicFilter, mqttQos, httpPath, intervalMs, modbusUnitId, rawInherit, timestampMode, timestampPath, opcTimestampNodeId, opcBookmark, rewrites, jobChoice, jobName, jobMode, jobTimeout, sqlSource, sqlParameters, sqlTimestamp]);

  const clearDraft = () => {
    try {
      sessionStorage.removeItem(DRAFT_KEY);
    } catch (error) {
      console.warn('Add Data draft could not be cleared', error);
    }
  };

  const wizardTree = useMemo(() => buildWizardTree(resources), [resources]);
  const targetResource = useMemo(() => resources.find((r) => r.id === selectedTargetId), [resources, selectedTargetId]);
  const targetSiteId = targetResource?.attributes?.siteId || '';

  const targetPathString = useMemo(() => {
    if (!targetResource) return '';
    const parts: string[] = [targetResource.name || targetResource.code];
    let cursor: ResourceNode | undefined = targetResource;
    while (cursor?.parentId) {
      const parent = resources.find((r) => r.id === cursor?.parentId);
      if (!parent) break;
      parts.unshift(parent.name || parent.code);
      cursor = parent;
    }
    return parts.join(' / ');
  }, [targetResource, resources]);

  const siteConnections = useMemo(
    () => (targetSiteId ? connections.filter((c) => !c.siteId || c.siteId === targetSiteId) : connections),
    [connections, targetSiteId],
  );
  const visibleConnections = siteConnections.filter((connection) => {
    const query = connectionSearch.trim().toLowerCase();
    return (sourceProtocolFilter === 'all' || sourceProtocolFilter === connection.protocol)
      && (!query || `${connection.name} ${connection.endpoint}`.toLowerCase().includes(query) || matchesProtocolSearch(connection.protocol, query));
  });

  const selectedConnection = connections.find((c) => c.id === selectedConnectionId);
  const protocol: ProtocolType = connDetail ? protocolFromApi(connDetail.protocol) : selectedConnection?.protocol || 'mqtt';
  const isJson = JSON_PROTOCOLS.includes(protocol);
  const structured = isNewProtocol(protocol);
  const editingAddress = fields.find((row) => row.id === editingAddressId);
  const connectorType = connectorTypes.find((item) => item.protocol === storedProtocol(protocol));
  const effectiveMode = jobMode || connectorType?.default_job_mode || (protocol === 'mqtt' || protocol === 'websocket' ? 'SUBSCRIBE' : 'POLL');
  const isPolling = effectiveMode === 'POLL' || protocol === 'websocket';
  const job = connDetail?.jobs?.find((item) => item.id === jobChoice);
  const jobReady = Boolean(connDetail?.id === selectedConnectionId && (job || jobChoice === 'new'));

  // Load the connection detail (config, job interval, edge) whenever the selection changes.
  useEffect(() => {
    if (!selectedConnectionId) {
      setConnDetail(null);
      return;
    }
    let cancelled = false;
    setConnDetailError(null);
    api<ConnDetail>(`/api/v1/connections/${encodeURIComponent(selectedConnectionId)}`)
      .then((detail) => {
        if (cancelled) return;
        setConnDetail(detail);
        const cfg = detail.config_json || {};
        const proto = protocolFromApi(detail.protocol);
        const fallback = proto === 'http' ? 5000 : 1000;
        // R2-AD-04: the field QoS defaults to the connection's QoS unless the user picked another one.
        const cfgQos = Number(cfg.qos);
        const defaultQos = cfgQos === 0 || cfgQos === 1 || cfgQos === 2 ? cfgQos : 1;
        if (proto === 'mqtt') {
          setConnectionQos(defaultQos);
          if (!qosTouchedRef.current) setMqttQos(defaultQos);
        } else {
          setConnectionQos(null);
        }
        if (draftConnectionRef.current === detail.id) {
          // Keep the values restored from the draft once.
          draftConnectionRef.current = null;
          return;
        }
        setIntervalMs(fallback);
        if (proto === 'modbus') setModbusUnitId(Number(cfg.unit_id ?? 1));
      })
      .catch((error) => {
        if (!cancelled) setConnDetailError(error instanceof Error ? error.message : 'Could not load the connection.');
      });
    return () => {
      cancelled = true;
    };
  }, [selectedConnectionId]);

  const invalidateTest = useCallback(() => {
    testSequence.current += 1;
    setTesting(false);
    setTestedSqlKey(null);
    setTestResult(null);
    setLiveValues({});
    setSourceTimeValue(null);
    setSubmitField(undefined);
    if (!pendingStartId) setSubmitError(null);
    setAcceptUntested(false);
  }, [pendingStartId]);

  const chooseJob = (id: string, detail = connDetail) => {
    const next = detail?.jobs?.find((item) => item.id === id);
    const proto = detail ? protocolFromApi(detail.protocol) : protocol;
    const spec = connectorTypes.find((item) => item.protocol === storedProtocol(proto));
    setJobChoice(id);
    setJobName(next?.name || '');
    setJobMode(next?.mode || spec?.default_job_mode || '');
    setIntervalMs(next?.interval_ms ?? spec?.default_interval_ms ?? (proto === 'http' || proto === 'sql_database' ? 5000 : 1000));
    setJobTimeout(String(next?.timeout_ms ?? 3000));
    setSqlSource(next?.source_config_json?.query || '');
    setSqlParameters(JSON.stringify(next?.source_config_json?.parameters ?? {}, null, 2));
    setSqlTimestamp(next?.source_config_json?.timestamp_column || '');
    setSqlPreview(null);
    setSqlPreviewError('');
    invalidateTest();
  };

  useEffect(() => {
    if (!connDetail || newConnCreated?.id !== connDetail.id || jobChoice) return;
    const initial = newConnCreated.jobId || connDetail.jobs?.[0]?.id;
    if (initial) chooseJob(initial, connDetail);
  }, [connDetail, newConnCreated, jobChoice]);

  const selectConnection = (id: string, nextProtocol: ProtocolType) => {
    if (id === selectedConnectionId) return;
    if (nextProtocol !== protocol) {
      setFields([]);
      setRewrites([]);
    }
    setConnDetail(null);
    setSelectedConnectionId(id);
    setMqttTopicFilter('');
    setHttpPath('');
    invalidateTest();
    setSamples([]);
    setCaptureWarning(null);
    setDiscoverWarning(null);
    setDiscovered(null);
    chooseJob('', null);
  };

  const httpMethod = protocol === 'http' ? httpReadMethod(connDetail?.config_json?.method) : 'GET';
  const readOnlyPost = httpMethod === 'POST';
  const settings: AddressSettings = useMemo(
    () => ({ protocol, httpMethod, mqttQos, timestampMode, timestampPath, opcTimestampNodeId, modbusUnitId }),
    [protocol, httpMethod, mqttQos, timestampMode, timestampPath, opcTimestampNodeId, modbusUnitId],
  );

  // ---------------------------------------------------------------- Step 3 helpers
  const connectionSignals = useMemo(() => signals.filter((s) => s.sourceConnectionId === selectedConnectionId), [signals, selectedConnectionId]);

  // Only show real addresses. Replacing a machine code cannot infer its zone or line.
  const addressSuggestions = useMemo(() => {
    if (!targetResource) return [];
    const field = protocol === 'mqtt' ? 'topic' : 'path';
    const addresses = new Set<string>();
    for (const signal of connectionSignals) {
      if (signal.resourceId !== targetResource.id) continue;
      const value = (signal.addressJson as Record<string, unknown> | undefined)?.[field];
      if (typeof value === 'string' && value.trim()) addresses.add(value);
    }
    if (protocol === 'mqtt') {
      const topics = connDetail?.config_json?.topics;
      if (Array.isArray(topics)) {
        for (const topic of topics) {
          if (typeof topic === 'string' && topic.trim()) addresses.add(topic);
        }
      }
    }
    return [...addresses].slice(0, 12);
  }, [connectionSignals, connDetail, protocol, targetResource]);

  const handleDiscoverTopics = async () => {
    if (!selectedConnectionId) return;
    const filter = mqttTopicFilter && !validateTopicFilter(mqttTopicFilter) ? mqttTopicFilter : '#';
    setDiscovering(true);
    setDiscoverWarning(null);
    setDiscoverError(null);
    const result = await runCapture(selectedConnectionId, { topics: [filter], topic_filter: filter, duration_seconds: 5, max_messages: 200 });
    setDiscovering(false);
    if (!result.passed) {
      setDiscoverError(result.message || 'Capture failed.');
      return;
    }
    const topics = Array.from(new Set(result.captured.map((s) => s.topic).filter(Boolean))).sort();
    setDiscovered(topics);
    setDiscoverWarning(result.captureWarning ?? null);
    if (!topics.length && !result.captureWarning) setDiscoverError(`No message on "${filter}" within 5 s.`);
  };

  const sqlParams = useMemo<Record<string, SqlParameter>>(() => {
    try { return JSON.parse(sqlParameters); } catch { return {}; }
  }, [sqlParameters]);
  const sqlConfig: SqlSourceConfig | null = sqlSource.trim() ? {
    kind: 'sql_query', mode: 'SNAPSHOT', query: sqlSource.trim(), parameters: sqlParams,
    timestamp_column: sqlTimestamp || null, max_rows: 1, query_timeout_ms: Number(jobTimeout),
  } : null;
  const sqlKey = JSON.stringify([selectedConnectionId, connDetail?.version, jobChoice, job?.version, sqlSource, sqlParameters, jobTimeout]);
  const sqlMappingKey = protocol === 'sql_database' ? JSON.stringify([
    sqlKey, sqlTimestamp, fields.map((row) => [row.key, row.dataType, buildAddress(row, settings)]),
  ]) : '';
  const preview = sqlPreview?.key === sqlKey ? sqlPreview.data : null;
  const validTimeout = Number.isInteger(Number(jobTimeout)) && Number(jobTimeout) >= 200 && Number(jobTimeout) <= 30000;
  const previewQuery = async () => {
    if (!sqlConfig || !validTimeout) return;
    invalidateTest();
    setSqlPreviewBusy(true);
    setSqlPreview(null);
    setSqlPreviewError('');
    try {
      const result = await runQueryPreview(selectedConnectionId, sqlConfig);
      if (!result.passed || !result.preview) setSqlPreviewError(result.message || 'No preview returned.');
      else setSqlPreview({ key: sqlKey, data: result.preview });
    } finally { setSqlPreviewBusy(false); }
  };
  const changeParam = (name: string, value: SqlParameter) => {
    setSqlParameters(JSON.stringify({ ...sqlParams, [name]: value }));
    invalidateTest();
  };
  const addParam = () => {
    const name = paramName.trim();
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(name) || Object.prototype.hasOwnProperty.call(sqlParams, name)) return;
    changeParam(name, '');
    setParamName('');
  };
  const addStructuredAddresses = (addresses: Record<string, unknown>[]) => {
    setFields((previous) => {
      const seen = new Set(previous.map((row) => row.structuredAddress && describeAddress(row, protocol)));
      const keys = new Set(previous.map((row) => row.key));
      const additions = addresses.flatMap((address) => {
        const row = emptyRow(protocol, { structuredAddress: address, dataType: signalTypeForStructured(address.native_type) });
        const summary = describeAddress(row, protocol);
        if (!summary || seen.has(summary)) return [];
        seen.add(summary);
        const base = keyFromRawName(String(address.column ?? address.symbol ?? address.tag_path ?? summary)) || 'field';
        let key = base;
        for (let n = 2; keys.has(key); n += 1) key = `${base.slice(0, 55)}_${n}`;
        keys.add(key);
        return [{ ...row, key, displayName: String(address.column ?? summary) }];
      });
      return [...previous, ...additions];
    });
    invalidateTest();
  };
  const mapSqlColumns = () => {
    if (!preview) return;
    addStructuredAddresses(preview.columns.filter((column) => column.name !== sqlTimestamp && /^[A-Za-z_][A-Za-z0-9_]{0,127}$/.test(column.name)).map(({ name, type }) => ({
      column: name,
      native_type: /bool|^bit$/i.test(type) ? 'bool' : /int/i.test(type) ? 'int64' : /float|real|double|decimal|numeric/i.test(type) ? 'float64' : 'string',
    })));
  };
  const step3Valid = (requirePreview = true): string | null => {
    if (!jobReady || !jobName.trim()) return 'Choose a Job and enter its name.';
    if (!validTimeout) return 'Job timeout must be a whole number from 200 to 30 000 ms.';
    if (protocol === 'sql_database') {
      if (!sqlConfig) return 'Enter a read-only Snapshot query.';
      if (requirePreview && !preview) return 'Run Query Preview for the current query and parameters.';
      if (preview && (preview.rows.length > 1 || preview.truncated)) return 'A Snapshot query must return at most one row.';
      if (preview && sqlTimestamp && !preview.columns.some((column) => column.name === sqlTimestamp)) return 'Choose a timestamp column returned by the query.';
    }
    if (protocol === 'mqtt') return validateTopicFilter(mqttTopicFilter);
    if (protocol === 'http' && !httpPath.trim().startsWith('/')) return 'Enter the request path, starting with /.';
    if (isPolling && intervalError) return intervalError;
    if (protocol === 'modbus' && (!Number.isInteger(modbusUnitId) || modbusUnitId < 0 || modbusUnitId > 247)) return 'Unit ID must be 0–247.';
    return null;
  };

  // R3-AD-01: the interval belongs to the connection job, so it is validated inline and the change
  // is spelled out for every machine read through that connection.
  const intervalError = isPolling
    ? validatePollInterval(protocol, intervalMs) || (connectorType && intervalMs < connectorType.min_interval_ms ? `Enter ${connectorType.min_interval_ms} ms or more.` : null)
    : null;
  const currentJobInterval = job?.interval_ms != null ? Number(job.interval_ms) : null;
  const intervalChanges = isPolling && currentJobInterval !== null && !intervalError && currentJobInterval !== intervalMs;

  // ---------------------------------------------------------------- Step 4: JSON protocols
  const activeSample = samples[sampleIndex];
  const selectedPaths = useMemo(() => {
    const set = new Set<string>();
    fields.forEach((f) => {
      if (protocol === 'mqtt' && activeSample && f.topic !== activeSample.topic) return;
      if (f.jsonpath) set.add(f.jsonpath);
    });
    return set;
  }, [fields, protocol, activeSample]);

  const handleCapture = async (approved = false) => {
    if (!selectedConnectionId) return;
    if (readOnlyPost && !approved) { setPostAction('capture'); return; }
    setCapturing(true);
    setCaptureWarning(null);
    setCaptureError(null);
    const request =
      protocol === 'mqtt'
        ? { topics: [mqttTopicFilter], topic_filter: mqttTopicFilter, duration_seconds: 10, max_messages: 100 }
        : protocol === 'http'
          ? { topics: [httpPath], topic_filter: httpPath, duration_seconds: 5, max_messages: 1, approved_post_version: readOnlyPost && approved ? connDetail?.version : undefined }
          : { duration_seconds: 5, max_messages: 20 };
    const result = await runCapture(selectedConnectionId, request);
    setCapturing(false);
    if (!result.passed) {
      setCaptureError(result.message || 'Capture failed.');
      return;
    }
    const views: SampleView[] = [];
    setCaptureWarning(result.captureWarning ?? null);
    result.captured.forEach((sample) => {
      if (sample.truncated) return;
      let root: JNode | null = null;
      let reordered = true;
      if (sample.raw) {
        try {
          root = parseOrderedJson(sample.raw);
          reordered = false;
        } catch (error) {
          console.warn('Captured payload text is not valid JSON', error);
        }
      }
      if (!root) root = fromValue(sample.payload);
      views.push({
        topic: sample.topic || (protocol === 'http' ? httpPath : protocol === 'mqtt' ? mqttTopicFilter : ''),
        count: sample.count,
        root,
        reordered,
      });
    });
    setSamples(views);
    setSampleIndex(0);
    if (!views.length && !result.captureWarning) setCaptureError(protocol === 'mqtt' ? `No message on "${mqttTopicFilter}" within 10 s.` : 'The source returned no payload.');
  };

  const handleApplyPaste = () => {
    setPasteError(null);
    try {
      const root = parseOrderedJson(pasteText.trim());
      const topic = protocol === 'mqtt' ? (/[#+]/.test(mqttTopicFilter) ? '' : mqttTopicFilter) : protocol === 'http' ? httpPath : '';
      setSamples((prev) => [...prev, { topic, count: 1, root, reordered: false }]);
      setSampleIndex(samples.length);
      setPasteOpen(false);
      setPasteText('');
    } catch (error) {
      setPasteError(error instanceof JsonParseError || error instanceof Error ? error.message : 'Invalid JSON.');
    }
  };

  const rowFromLeaf = (path: string, key: string, node: JNode, sample: SampleView): FieldRow => {
    const inferred = inferDataType(node);
    const rawKey = keyFromRawName(key);
    return emptyRow(protocol, {
      key: rawKey,
      displayName: rawKey,
      jsonpath: path,
      topic: protocol === 'mqtt' ? sample.topic : undefined,
      path: protocol === 'http' ? httpPath : undefined,
      dataType: inferred.dataType,
      nullable: node.kind === 'null' || node.kind === 'string',
      sample: nodePreview(node),
      sampleWarning: inferred.warning,
    });
  };

  const sameAddress = (row: FieldRow, path: string, sample: SampleView) =>
    row.jsonpath === path && (protocol !== 'mqtt' || row.topic === sample.topic);

  const handlePickLeaf = (path: string, key: string, node: JNode) => {
    if (!activeSample) return;
    invalidateTest();
    setFields((prev) => {
      if (prev.some((row) => sameAddress(row, path, activeSample))) return prev.filter((row) => !sameAddress(row, path, activeSample));
      return [...prev, rowFromLeaf(path, key, node, activeSample)];
    });
  };

  const handlePickObject = (leaves: Array<{ path: string; key: string; node: JNode }>) => {
    if (!activeSample) return;
    invalidateTest();
    setFields((prev) => {
      const next = [...prev];
      leaves.forEach((leaf) => {
        if (!next.some((row) => sameAddress(row, leaf.path, activeSample))) next.push(rowFromLeaf(leaf.path, leaf.key, leaf.node, activeSample));
      });
      return next;
    });
  };

  /** Unmap captured leaves of the active sample (tree "Clear" / "Clear all"). */
  const handleClearPaths = (paths: string[]) => {
    if (!activeSample || !paths.length) return;
    const drop = new Set(paths);
    invalidateTest();
    setFields((prev) => prev.filter((row) => !(row.jsonpath && drop.has(row.jsonpath) && (protocol !== 'mqtt' || row.topic === activeSample.topic))));
  };

  const [clearFieldsOpen, setClearFieldsOpen] = useState(false);

  /** Step 3 "Next" (also on Enter in a step 3 field). */
  const goToStep4 = () => {
    if (!connDetail || (isPolling && intervalError)) return;
    const error = step3Valid();
    setAddressError(error);
    if (!error) setCurrentStep(4);
  };

  const siblingTsInfo = useMemo(() => {
    if (!isJson || !fields.length) return null;
    const withTs = fields.filter((row) => samples.some((s) => (protocol !== 'mqtt' || s.topic === row.topic) && row.jsonpath && hasSiblingTimestamp(s.root, row.jsonpath)));
    return `The captured sample includes a sibling source_timestamp for ${withTs.length} of ${countLabel(fields.length, 'field')}.`;
  }, [fields, isJson, protocol, samples]);

  // ---------------------------------------------------------------- Step 4: OPC UA / Modbus
  const handleAddNodeIds = () => {
    const lines = nodeText.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    const added: FieldRow[] = [];
    let tsNode = '';
    lines.forEach((nodeId) => {
      const field = nodeIdField(nodeId);
      if (field === 'source_timestamp') {
        tsNode = nodeId;
        return;
      }
      if (fields.some((row) => row.nodeId === nodeId) || added.some((row) => row.nodeId === nodeId)) return;
      const key = keyFromRawName(field);
      added.push(emptyRow('opcua', { key, displayName: key, nodeId, dataType: 'float64' }));
    });
    if (tsNode) setOpcTimestampNodeId(tsNode);
    setFields((prev) => [...prev, ...added]);
    setNodeText('');
    invalidateTest();
    setNodeMessage(
      `Added ${countLabel(added.length, 'node')}.${tsNode ? ` ${tsNode} is used as the source timestamp of every field.` : ''}`,
    );
  };

  useEffect(() => {
    browseSequence.current += 1;
    setBrowsing(false);
    setBrowseStack([]);
    setBrowseNodes(null);
    setVisitedFolders([]);
    setBrowseError(null);
    setBrowseSearch('');
  }, [selectedConnectionId, connDetail?.version]);

  const browse = async (path: OpcPath) => {
    if (!path.length || !selectedConnectionId || connDetail?.id !== selectedConnectionId) return;
    const request = ++browseSequence.current;
    const { nodeId } = path[path.length - 1];
    setBrowsing(true);
    setBrowseError(null);
    const result = await runCapture(selectedConnectionId, { browse_node: nodeId, duration_seconds: 5, max_messages: 1 });
    if (request !== browseSequence.current) return;
    setBrowsing(false);
    if (!result.passed) {
      setBrowseError(result.message || 'Browse failed. Check the connection or paste a known NodeId.');
      return;
    }
    if (!result.browse.length) {
      setBrowseError(result.captureWarning || 'The collector returned no child nodes. Return to a parent folder or paste a known NodeId.');
    }
    setBrowseNodes(result.browse);
    setBrowseStack(path);
    setBrowseSearch('');
    setVisitedFolders((previous) => rememberFolder(previous, { path, nodes: result.browse }));
    setOpcBookmark({ connection: selectedConnectionId, version: connDetail.version, path });
  };

  const handleAddRegisterMap = () => {
    const parsed = parseRegisterMap(mapText);
    const added = parsed.rows.map((partial) => emptyRow('modbus', partial));
    setFields((prev) => [...prev, ...added]);
    setMapMessage(`Added ${countLabel(added.length, 'field')}.${parsed.errors.length ? ` ${parsed.errors.join(' ')}` : ''}`);
    if (added.length) setMapText('');
    invalidateTest();
  };

  // ---------------------------------------------------------------- Validation and tests
  const existingKeys = useCallback(
    (resourceId: string) => new Set(signals.filter((s) => s.resourceId === resourceId).map((s) => s.key || '')),
    [signals],
  );

  const validateCurrentRows = (): boolean => {
    if (protocol === 'sql_database') {
      if (!preview) { setRowsError('Run Query Preview before testing or saving SQL fields.'); return false; }
      const aliases = new Set(preview.columns.map((column) => column.name));
      const unknown = fields.find((row) => !aliases.has(String(row.structuredAddress?.column ?? '')));
      if (unknown) { setRowsError(`Field ${unknown.key || '(unnamed)'} must use an exact column alias from Query Preview.`); return false; }
    }
    const result = validateRows(fields, protocol, existingKeys(selectedTargetId));
    setFields(result.rows);
    if (result.hasError) setRowsError('Fix the highlighted rows.');
    else if (!result.rows.length) setRowsError('Add at least one field.');
    else setRowsError(null);
    if (protocol === 'opcua' && opcTimestampNodeId.trim() && !/^(ns=\d+;|nsu=[^;]+;)?[isgb]=.+$/.test(opcTimestampNodeId.trim())) {
      setRowsError('The timestamp node ID is not a valid node ID.');
      return false;
    }
    if (isJson && timestampMode === 'custom' && !validMappingPath(timestampPath)) {
      setRowsError('Enter a complete timestamp JSONPath, for example $.source_timestamp.');
      return false;
    }
    return !result.hasError && result.rows.length > 0;
  };

  const handleRunTest = async (approved = false) => {
    if (!selectedConnectionId || !validateCurrentRows()) return;
    if (readOnlyPost && !approved) { setPostAction('test'); return; }
    const sequence = ++testSequence.current;
    setTestedSqlKey(null);
    setTesting(true);
    setTestResult(null);
    setLiveValues({});
    setSourceTimeValue(null);
    // OPC UA: also read the source-time node so the operator sees the group timestamp it returns.
    const tsNode = protocol === 'opcua' ? opcTimestampNodeId.trim() : '';
    const usedKeys = new Set(fields.map((row) => row.key.trim()));
    const tsKey = tsNode ? ['source_timestamp', 'source_time_node', '_source_time_node'].find((k) => !usedKeys.has(k)) || '' : '';
    const testFields = fields.map((row) => ({ key: row.key.trim(), name: row.displayName || row.key, data_type: row.dataType, address: buildAddress(row, settings) }));
    if (tsKey) testFields.push({ key: tsKey, name: 'Source time', data_type: 'string', address: { node_id: tsNode, nullable: true } });
    const result = await runConnectionTest(selectedConnectionId, {
      mode: 'FULL',
      fields: testFields,
      approvedPostVersion: readOnlyPost && approved ? connDetail?.version : undefined,
      sourceConfig: protocol === 'sql_database' ? sqlConfig || undefined : undefined,
    });
    if (sequence !== testSequence.current) return;
    if (protocol === 'sql_database') setTestedSqlKey(sqlMappingKey);
    setTesting(false);
    setTestResult(result);
    const samplesObj = result.samples && typeof result.samples === 'object' && !Array.isArray(result.samples) ? (result.samples as Record<string, unknown>) : {};
    const responseDoc = samplesObj.response !== undefined ? fromValue(samplesObj.response) : null;
    const values: Record<string, string> = {};
    fields.forEach((row) => {
      const key = row.key.trim();
      let value: unknown;
      let found = false;
      if (key in samplesObj && key !== 'meta') {
        value = samplesObj[key];
        found = true;
      } else if (row.nodeId && row.nodeId in samplesObj) {
        value = samplesObj[row.nodeId];
        found = true;
      } else if (responseDoc && row.jsonpath) {
        const node = evaluateNode(responseDoc, row.jsonpath);
        if (node) {
          value = nodePreview(node);
          found = true;
        }
      }
      if (found) values[row.id] = typeof value === 'string' && responseDoc ? value : formatValue(value);
    });
    setLiveValues(values);
    if (tsKey) {
      const raw = tsKey in samplesObj ? samplesObj[tsKey] : tsNode in samplesObj ? samplesObj[tsNode] : undefined;
      setSourceTimeValue(raw === undefined || raw === null ? 'not returned' : formatValue(raw));
    }
  };

  // ---------------------------------------------------------------- Similar machines
  const similarCandidates = useMemo(() => {
    if (!targetResource || structured) return [];
    return resources
      .filter((r) => r.id !== targetResource.id && r.type === targetResource.type && (r.attributes?.siteId || '') === targetSiteId)
      .sort((a, b) => (a.code || '').localeCompare(b.code || ''));
  }, [resources, targetResource, targetSiteId, structured]);

  const rewriteRows = useMemo(
    () =>
      rewrites.map((rw) => ({
        rw,
        rows: fields.map((row) => applyRewrite(protocol, row, rw)),
        // Full address_json per source row: every address string (incl. source time node / path) rewritten.
        addresses: fields.map((row) => targetAddress(row, settings, rw)),
        problems: rewriteProblems(protocol, fields, rw, { settings, sourceCode: targetResource?.code || '' }),
      })),
    [rewrites, fields, protocol, settings, targetResource?.code],
  );

  const mappingReview = useMemo(() => reviewMapping(selectedConnectionId, settings, [
    { target: targetResource?.name || targetResource?.code || 'Target', rows: fields, addresses: fields.map((row) => buildAddress(row, settings)) },
    ...rewriteRows.map(({ rw, rows, addresses }) => ({ target: rw.resourceName, rows, addresses })),
  ], connectionSignals), [selectedConnectionId, settings, fields, targetResource, rewriteRows, connectionSignals]);
  const aliasesReviewed = !mappingReview.aliases.length || acceptedAliases === mappingReview.aliasKey;
  const unitsReviewed = !mappingReview.missingUnits.length || acceptedUnitless === mappingReview.unitKey;
  const mappingNotes = (mappingReview.aliases.length || mappingReview.missingUnits.length) ? (
    <section aria-label="Mapping checks" className="rounded-lg p-3 border border-amber-200 bg-amber-50 text-xs text-amber-950 space-y-2">
      <h4 className="font-semibold">Check units and source addresses</h4>
      <p>A successful read verifies the value only. Review these choices before starting collection.</p>
      {!!mappingReview.missingUnits.length && (
        <div>
          <p>{countLabel(mappingReview.missingUnits.length, 'numeric field')} without a unit. Enter the missing units in Map fields or confirm that no units apply.</p>
          <div className="flex flex-wrap gap-x-3 font-mono max-h-20 overflow-y-auto break-all">
            {mappingReview.missingUnits.map(row => currentStep === 5 ? (
              <button key={row.id} type="button" disabled={submitting || testing} className="underline py-1"
                aria-label={`Edit unit for ${row.key}`} onClick={() => editField(row.id, 'unit')}>{row.key}</button>
            ) : <span key={row.id}>{row.key || '(unnamed field)'}</span>)}
          </div>
          {currentStep === 5 && (
            <label className="flex gap-2 items-start py-1">
              <input type="checkbox" disabled={submitting} checked={unitsReviewed} onChange={(e) => setAcceptedUnitless(e.target.checked ? mappingReview.unitKey : null)} />
              Keep the listed fields without a unit
            </label>
          )}
        </div>
      )}
      {!!mappingReview.aliases.length && (
        <div>
          <p>{countLabel(mappingReview.aliases.length, 'shared source address', 'shared source addresses')}. Remove duplicate fields or confirm that the aliases are intentional.</p>
          <ul className="max-h-32 overflow-y-auto list-disc pl-4 break-all">
            {mappingReview.aliases.map(({ id, labels }) => <li key={id}>{labels.join(' · ')}</li>)}
          </ul>
          {currentStep === 5 && (
            <label className="flex gap-2 items-start py-1">
              <input type="checkbox" disabled={submitting} checked={aliasesReviewed} onChange={(e) => setAcceptedAliases(e.target.checked ? mappingReview.aliasKey : null)} />
              Keep these aliases intentionally
            </label>
          )}
        </div>
      )}
      {currentStep === 5 && <button type="button" className="font-semibold underline" disabled={submitting} onClick={() => setCurrentStep(4)}>Edit units or addresses in Map fields</button>}
    </section>
  ) : null;

  // ---------------------------------------------------------------- Start collecting
  /** In-flight guard (R3-DM-04): a double click on Start collecting creates the signals once. */
  const startRunningRef = useRef(false);
  const showSavedSignals = async (receipt: CollectionReceipt) => {
    await refresh().catch((error) => console.warn('Refresh after Start collecting failed', error));
    notifyCatalogChanged('connections', 'signals');
    clearDraft();
    leaveGuard.allowNext();
    navigate(`/collector/signals?resourceId=${encodeURIComponent(receipt.resource_id)}`);
  };

  const checkSave = async () => {
    if (!pendingStartId || startRunningRef.current) return;
    startRunningRef.current = true;
    setSubmitting(true);
    try {
      const receipt = await api<CollectionReceipt>(`/api/v1/jobs/start-collection/${encodeURIComponent(pendingStartId)}`);
      verifyCollectionReceipt(receipt, pendingStartId);
      await showSavedSignals(receipt);
    } catch (error) {
      setReceiptMessage(error instanceof ApiError && error.code === 'NO_RECEIPT'
        ? 'No committed save found yet. Check again or retry the same draft using Start collecting.'
        : 'Could not verify this save. Check the connection to the platform and try again.');
    } finally {
      setSubmitting(false);
      startRunningRef.current = false;
    }
  };

  const handleStartCollecting = async (approved = false) => {
    if (startRunningRef.current || !aliasesReviewed || !unitsReviewed) return;
    if (readOnlyPost && !approved) { setPostAction('start'); return; }
    startRunningRef.current = true;
    try {
      await startCollecting();
    } finally {
      startRunningRef.current = false;
    }
  };

  const startCollecting = async () => {
    if (!selectedTargetId || !connDetail || !jobReady || !validateCurrentRows()) return;
    setSubmitField(undefined);
    if (protocol === 'sql_database' && !sqlMappingVerified(testResult, testedSqlKey, sqlMappingKey)) {
      setSubmitError('Run the live SQL mapping test again after editing fields or the timestamp.');
      return;
    }
    const setupError = step3Valid();
    if (setupError) { setSubmitError(setupError); return; }
    setSubmitError(null);
    setReceiptMessage(undefined);
    const targets: Array<{ resourceId: string; name: string; rows: FieldRow[]; addresses: Array<Record<string, unknown>> }> = [
      {
        resourceId: selectedTargetId,
        name: targetResource?.name || targetResource?.code || 'Target',
        rows: fields,
        addresses: fields.map((row) => buildAddress(row, settings)),
      },
      ...rewriteRows.map(({ rw, rows, addresses }) => ({ resourceId: rw.resourceId, name: rw.resourceName, rows, addresses })),
    ];
    // Validate every target before creating anything.
    for (const { rw, problems } of rewriteRows) {
      if (problems.length) {
        setSubmitError(`${rw.resourceName}: ${problems.join(' ')}`);
        return;
      }
    }
    for (const target of targets.slice(1)) {
      const check = validateRows(target.rows, protocol, existingKeys(target.resourceId));
      const bad = check.rows.find((row) => row.error);
      if (bad) {
        setSubmitError(`${target.name}: ${bad.key} — ${bad.error}`);
        return;
      }
    }
    setSubmitting(true);
    try {
      const requestId = collectionRequestId(pendingStartId);
      setPendingStartId(requestId);
      const receipt = await api<CollectionReceipt>('/api/v1/jobs/start-collection', {
        method: 'POST',
        body: JSON.stringify({
          request_id: requestId,
          connection_id: connDetail.id,
          connection_version: connDetail.version,
          approved_post_version: readOnlyPost ? connDetail.version : undefined,
          job_id: job?.id,
          job_version: job?.version,
          name: jobName.trim(),
          mode: effectiveMode,
          interval_ms: isPolling ? intervalMs : null,
          timeout_ms: Number(jobTimeout),
          source_config_json: protocol === 'sql_database' ? sqlConfig : undefined,
          targets: targets.map((target) => ({
            resource_id: target.resourceId,
            atomic: true,
            items: target.rows.map((row, index) => ({
              key: row.key.trim(),
              name: (row.displayName || row.key).trim(),
              data_type: row.dataType,
              unit: row.unit.trim() || undefined,
              expected_interval_ms: isPolling ? intervalMs : 1000,
              raw_inherit: rawInherit,
              source_field: { address_kind: addressKindFor(protocol), address: target.addresses[index] },
            })),
          })),
        }),
      });
      verifyCollectionReceipt(receipt, requestId, targets.map((target) => target.rows.length));
      await showSavedSignals(receipt);
    } catch (error) {
      if (error instanceof ApiError && error.status >= 400 && error.status < 500 && error.code !== 'COLLECTION_ALREADY_COMMITTED') {
        setPendingStartId(undefined);
        const issue = collectionFieldIssue(error.fieldErrors, targets);
        setSubmitField(issue?.editor);
        setSubmitError([error.message, issue?.message, 'This group was not applied. Correct the draft and retry.'].filter(Boolean).join(' '));
      } else {
        setSubmitError('The save is unconfirmed. Check the previous save before making changes.');
      }
    } finally {
      setSubmitting(false);
    }
  };

  // ---------------------------------------------------------------- Steps in the browser history (R1-28 / B-07)
  // Back / Forward move between steps; a ?step (reload, deep link, Forward) is shown only when the earlier steps
  // pass the checks their "Next" buttons make, otherwise the wizard starts at step 1. Steps are 1-based here.
  const reachableStep = (target: number): number => {
    // `target` is a 0-based step index (0 "Target" … 4 "Review"), the scale useStepHistory uses.
    if (target <= 0) return 0;
    if (!selectedTargetId) return 0;
    if (target < 2) return 1;
    if (!selectedConnectionId || !jobReady) return 1;
    if (target < 3 || step3Valid(false) !== null) return 2;
    if (target === 3) return 3;
    if (fields.length === 0 || validateRows(fields, protocol, existingKeys(selectedTargetId)).hasError) return 2;
    return Math.min(target, 4);
  };
  const stepHistory = useStepHistory(currentStep - 1, (step) => setCurrentStep(step + 1), {
    // The restored draft's connection is loaded before its steps are judged.
    ready: draftApplied && (!selectedConnectionId || Boolean(connDetail) || Boolean(connDetailError)),
    reachable: reachableStep,
    onRefused: (step) => {
      if (step === 2) setAddressError(step3Valid());
      else if (step === 3) validateCurrentRows();
    },
  });

  // ---------------------------------------------------------------- Cancel / leave (R3-AD-02)
  const hasUnsavedSettings = !submitting && (currentStep >= 3 || fields.length > 0 || rewrites.length > 0 || Boolean(newConnCreated));
  const leaveGuard = useLeaveGuard(hasUnsavedSettings);

  const handleCancel = () => {
    if (newConnCreated) {
      setConfirmCancelOpen(true);
      return;
    }
    // With unsaved settings, navigate(-n) is held by the leave guard and its dialog asks first. The wizard's own
    // step entries are skipped: Cancel returns to the page the wizard was opened from.
    if (!hasUnsavedSettings) clearDraft();
    navigate(-(stepHistory.depth + 1));
  };

  const confirmLeave = () => {
    clearDraft();
    leaveGuard.proceed();
  };

  const handleDiscardNewConn = async (keep: boolean) => {
    setCancelError(null);
    if (!keep && newConnCreated) {
      try {
        await api(`/api/v1/connections/${encodeURIComponent(newConnCreated.id)}/pause`, { method: 'POST' });
        await api(`/api/v1/connections/${encodeURIComponent(newConnCreated.id)}`, { method: 'DELETE' });
        await refresh().catch((refreshError) => console.warn('Refresh after archiving the new connection failed', refreshError));
      } catch (error) {
        setCancelError(`The connection could not be archived: ${error instanceof Error ? error.message : 'request failed'}. Archive it from Connections.`);
        return;
      }
    }
    clearDraft();
    setConfirmCancelOpen(false);
    leaveGuard.allowNext();
    navigate(-(stepHistory.depth + 1));
  };

  // R2-AD-01: entering Review runs the live test automatically (Modbus / OPC keep the result of their
  // "Test read" in step 4 unless the fields changed since).
  const autoTestedRef = useRef(false);
  useEffect(() => {
    if (currentStep !== 5) {
      autoTestedRef.current = false;
      return;
    }
    if (readOnlyPost || autoTestedRef.current || testing || testResult || !fields.length || !connDetail || (protocol === 'sql_database' && !preview)) return;
    autoTestedRef.current = true;
    void handleRunTest();
    // handleRunTest reads the current state; re-running it on every field edit is not wanted.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentStep, connDetail, preview]);

  const testPassed = protocol === 'sql_database'
    ? sqlMappingVerified(testResult, testedSqlKey, sqlMappingKey)
    : Boolean(testResult?.passed);
  const canStart = jobReady && aliasesReviewed && unitsReviewed && fields.length > 0 && (testPassed || (protocol !== 'sql_database' && !readOnlyPost && acceptUntested)) && !submitting && step3Valid() === null;

  // ---------------------------------------------------------------- Render
  const stepTitle = ['Choose target resource', 'Select data source', 'Source address', 'Map fields', 'Review & start'][currentStep - 1];
  const labelCls = 'block text-[11px] font-semibold text-[#657794] uppercase mb-1';
  const inputCls = 'w-full px-3 py-2 border border-slate-300 rounded text-[12px] focus:outline-none focus:border-blue-500';
  // R2-CN-04: the rate limit covers the whole connection: every distinct path already bound on it plus
  // the paths this wizard adds (target + similar machines), each requested once per interval.
  const rateLimit = Number(connDetail?.config_json?.rate_limit_per_min ?? DEFAULT_HTTP_RATE_LIMIT) || DEFAULT_HTTP_RATE_LIMIT;
  const httpBudget = (() => {
    if (protocol !== 'http' || !selectedConnectionId || intervalMs <= 0) return null;
    const paths = httpPathsOfConnection(signals, selectedConnectionId);
    const existing = paths.size;
    const newPath = httpPath.trim();
    if (newPath) {
      paths.add(newPath);
      rewrites.forEach((rw) => paths.add(rewriteText(newPath, 'http', rw)));
    }
    return { ...rateBudget(paths.size, intervalMs, rateLimit), existing };
  })();

  return (
    <div className="max-w-6xl mx-auto space-y-6 pb-12">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-slate-200">
        <div className="min-w-0">
          <div className="text-[12px] font-semibold text-blue-600 flex items-center gap-1.5 flex-wrap">
            <span>Add Data</span>
            {targetPathString && (
              <>
                <ChevronRight className="w-3 h-3 text-slate-400" />
                <span className="text-[#111B37] font-mono break-all">{targetPathString}</span>
              </>
            )}
            {selectedConnection && (
              <>
                <ChevronRight className="w-3 h-3 text-slate-400" />
                <span className="text-[#111B37]">{selectedConnection.name} · {PROTOCOL_LABEL[protocol]}</span>
              </>
            )}
          </div>
          <h1 className="text-[20px] font-bold text-[#111B37] mt-0.5">
            {currentStep}. {stepTitle}
          </h1>
        </div>
        <Button variant="outline" size="sm" onClick={handleCancel} disabled={submitting}>
          Cancel
        </Button>
      </div>

      {pendingStartId && !submitting && (
        <div role="status" className="space-y-1 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
          <p>{receiptMessage || 'The previous save has no confirmed response. Check it before editing this draft. A confirmed save opens Signals.'}</p>
          <button type="button" onClick={() => void checkSave()} className="font-semibold underline">Check previous save</button>
        </div>
      )}
      <ol className="grid grid-cols-5 gap-1 sm:gap-2" aria-label="Wizard steps">
        {['Target', 'Source', 'Address', 'Fields', 'Review'].map((title, index) => {
          const num = index + 1;
          return (
            <li
              key={title}
              aria-current={currentStep === num ? 'step' : undefined}
              className={`p-1.5 sm:p-2.5 rounded-lg border text-center transition min-w-0 ${
                currentStep === num
                  ? 'bg-blue-50 border-blue-400 text-blue-700 font-bold'
                  : currentStep > num
                    ? 'bg-emerald-50 border-emerald-300 text-emerald-800 font-semibold'
                    : 'bg-white border-slate-200 text-slate-400 font-medium'
              }`}
            >
              <div className="text-[10px] sm:text-[11px] uppercase tracking-wider">
                <span className="hidden sm:inline">Step </span>{num}
              </div>
              <div className="text-[11px] sm:text-[13px] truncate">{title}</div>
            </li>
          );
        })}
      </ol>

      {/* STEP 1 */}
      {currentStep === 1 && (
        <Card className="p-5 border border-[#CBD5E1] bg-white space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
            <div>
              <h3 className="text-[14px] font-bold text-[#111B37]">Select the resource that owns the data</h3>
              <p className="text-[12px] text-[#657794]">Signals can be bound to any level of your model (a site, an area, an asset…).</p>
            </div>
            <div className="flex items-center gap-1.5">
              <button type="button" onClick={() => setExpandedTargetNodes(Object.fromEntries(resources.map((r) => [r.id, true])))} className="px-2 py-1 text-[11px] font-semibold text-[#134074] hover:bg-[#F1F5F9] rounded-lg">
                Expand all
              </button>
              <span className="text-slate-300">|</span>
              <button type="button" onClick={() => setExpandedTargetNodes(Object.fromEntries(resources.map((r) => [r.id, false])))} className="px-2 py-1 text-[11px] font-semibold text-[#64748B] hover:bg-[#F1F5F9] rounded-lg">
                Collapse all
              </button>
            </div>
          </div>
          <div className="relative">
            <Search className="w-4 h-4 text-slate-400 absolute left-3 top-2.5" />
            <input type="text" aria-label="Search resources" placeholder="Search resources by name or code…" value={targetSearch} onChange={(e) => setTargetSearch(e.target.value)} className="w-full pl-9 pr-3 py-2 border border-slate-300 rounded text-[13px] focus:outline-none focus:border-blue-500" />
          </div>
          <div role="tree" aria-label="Target resource" className="border border-slate-200 rounded-xl max-h-96 overflow-y-auto p-2 bg-[#F8FAFC]">
            {wizardTree.length === 0 ? (
              <div className="text-center py-8 text-slate-400 text-xs font-medium">No resources yet. Build your asset hierarchy first.</div>
            ) : (
              (() => {
                const renderNode = (node: WizardTreeNode, depth: number): React.ReactNode => {
                  if (!nodeOrDescendantMatches(node, targetSearch)) return null;
                  const hasChildren = node.children.length > 0;
                  const expanded = targetSearch.trim() ? true : expandedTargetNodes[node.resource.id] ?? true;
                  const selected = selectedTargetId === node.resource.id;
                  return (
                    <React.Fragment key={node.resource.id}>
                      <div
                        role="treeitem"
                        aria-label={`${node.resource.name || node.resource.code} (${node.resource.type}${node.resource.code ? `, ${node.resource.code}` : ''})`}
                        aria-level={depth + 1}
                        aria-selected={selected}
                        aria-expanded={hasChildren ? expanded : undefined}
                        tabIndex={0}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault();
                            setSelectedTargetId(node.resource.id);
                            invalidateTest();
                          }
                        }}
                        onClick={() => {
                          setSelectedTargetId(node.resource.id);
                          invalidateTest();
                        }}
                        style={{ paddingLeft: depth * 18 + 8 }}
                        className={`py-2 pr-3 flex items-center justify-between cursor-pointer rounded-lg transition mb-0.5 ${selected ? 'bg-white border-2 border-blue-600 shadow-sm text-blue-900 font-bold' : 'hover:bg-white text-[#111B37]'}`}
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          {hasChildren ? (
                            <button
                              type="button"
                              aria-label={expanded ? 'Collapse' : 'Expand'}
                              onClick={(e) => {
                                e.stopPropagation();
                                setExpandedTargetNodes((prev) => ({ ...prev, [node.resource.id]: !expanded }));
                              }}
                              className="p-1 rounded hover:bg-slate-200 text-slate-500"
                            >
                              {expanded ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                            </button>
                          ) : (
                            <span className="w-5" />
                          )}
                          {typeIcon(node.resource.type)}
                          <span className="text-[13px] font-semibold truncate" title={node.resource.name}>{node.resource.name || node.resource.code}</span>
                          <span className="text-[10px] uppercase font-bold px-1.5 py-0.5 bg-slate-100 text-slate-600 rounded">{node.resource.type}</span>
                          <span className="text-[11px] text-[#657794] font-mono">{node.resource.code}</span>
                        </div>
                        {selected ? <CheckCircle2 className="w-5 h-5 text-blue-600 shrink-0" /> : <Circle className="w-5 h-5 text-slate-300 shrink-0" />}
                      </div>
                      {hasChildren && expanded && <div role="group">{node.children.map((child) => renderNode(child, depth + 1))}</div>}
                    </React.Fragment>
                  );
                };
                return wizardTree.map((root) => renderNode(root, 0));
              })()
            )}
          </div>
          <div className="flex justify-end pt-3 border-t border-slate-100">
            <Button variant="primary" size="sm" disabled={!selectedTargetId} onClick={() => setCurrentStep(selectedConnectionId && jobReady ? 3 : 2)}>
              Next: {selectedConnectionId && jobReady ? 'Source address' : 'Select source'} <ArrowRight className="w-3.5 h-3.5 ml-1" />
            </Button>
          </div>
        </Card>
      )}

      {/* STEP 2 */}
      {currentStep === 2 && (
        <Card className="p-5 border border-[#CBD5E1] bg-white space-y-4">
          <div className="flex items-center justify-between">
            <div>
              <h3 className="text-[14px] font-bold text-[#111B37]">Select the data connection</h3>
              <p className="text-[12px] text-[#657794]">Connections of the same site as {targetResource?.name || 'the target'}.</p>
            </div>
            <Button size="sm" variant="outline" onClick={() => setIsConnFormOpen(true)}>
              <Plus className="w-3.5 h-3.5 mr-1" /> New connection
            </Button>
          </div>
          {siteConnections.length > 0 && <div className="flex flex-col gap-2 sm:flex-row">
            <input type="search" aria-label="Search connections in wizard" placeholder="Search connections…" value={connectionSearch} onChange={(event) => setConnectionSearch(event.target.value)} className={inputCls} />
            <select aria-label="Filter source by protocol" value={sourceProtocolFilter} onChange={(event) => setSourceProtocolFilter(event.target.value)} className={`${inputCls} sm:w-auto`}>
              <option value="all">All protocols</option>
              {ALL_PROTOCOLS.map((protocol) => <option key={protocol} value={protocol}>{PROTOCOL_LABEL[protocol]}</option>)}
            </select>
          </div>}
          {siteConnections.length === 0 ? (
            <div className="p-8 text-center text-[#657794] border border-dashed border-slate-300 rounded-lg text-[12px]">
              No connection exists for this site yet. Click "New connection".
            </div>
          ) : (
            <div role="radiogroup" aria-label="Connections" className="max-h-72 overflow-y-auto divide-y divide-slate-100 border border-slate-200 rounded-lg">
              {!visibleConnections.length && <p role="status" className="p-4 text-center text-xs text-slate-600">No connections match these filters.</p>}
              {visibleConnections.map((c) => (
                <div
                  key={c.id}
                  role="radio"
                  aria-checked={selectedConnectionId === c.id}
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      selectConnection(c.id, c.protocol);
                    }
                  }}
                  onClick={() => selectConnection(c.id, c.protocol)}
                  className={`p-3 flex items-center justify-between cursor-pointer transition ${selectedConnectionId === c.id ? 'bg-blue-50/70 border-l-4 border-blue-600' : 'hover:bg-slate-50'}`}
                >
                  <div className="min-w-0">
                    <div className="text-[13px] font-semibold text-[#111B37] flex items-center gap-2">
                      <span>{c.name}</span>
                      <span className="text-[10px] font-bold px-1.5 bg-slate-100 text-slate-700 rounded">{PROTOCOL_LABEL[c.protocol]}</span>
                    </div>
                    <div className="text-[11px] text-[#657794] font-mono mt-0.5 truncate">{c.endpoint || '—'}</div>
                  </div>
                  <ConnectionStatusCell conn={c} compact />
                </div>
              ))}
            </div>
          )}
          {connDetail?.id === selectedConnectionId && (
            <div className="space-y-2 border-t border-slate-200 pt-3">
              <h4 className="text-sm font-semibold text-[#111B37]">Acquisition Job</h4>
              <div role="radiogroup" aria-label="Acquisition Jobs" className="max-h-56 space-y-1.5 overflow-y-auto">
                {(connDetail?.jobs || []).map((item) => <label key={item.id} className={`flex cursor-pointer flex-wrap items-center gap-2 rounded-lg border px-3 py-2 text-xs ${jobChoice === item.id ? 'border-blue-400 bg-blue-50' : 'border-slate-200 hover:bg-slate-50'}`}>
                  <input type="radio" name="wiz-job" checked={jobChoice === item.id} onChange={() => chooseJob(item.id)} />
                  <span className="font-semibold text-[#111B37]">{item.name}</span>
                  <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-slate-700">{item.mode}</span>
                  <span className="text-slate-600">{item.interval_ms == null ? '—' : `${item.interval_ms} ms`} · {fieldSummary(item)}</span>
                  <span className={`ml-auto rounded px-1.5 py-0.5 ${item.enabled ? 'bg-emerald-100 text-emerald-900' : 'bg-slate-100 text-slate-700'}`}>{item.enabled ? 'Enabled' : 'Paused'}</span>
                </label>)}
                <label className={`flex cursor-pointer items-center gap-2 rounded-lg border border-dashed px-3 py-2 text-xs font-semibold text-[#134074] ${jobChoice === 'new' ? 'border-blue-400 bg-blue-50' : 'border-slate-300 hover:bg-slate-50'}`}>
                  <input type="radio" name="wiz-job" checked={jobChoice === 'new'} onChange={() => chooseJob('new')} />
                  <Plus className="h-3.5 w-3.5" aria-hidden="true" /> Create a new Job
                </label>
              </div>
            </div>
          )}
          {connDetailError && <p role="alert" className="text-[12px] text-red-600">{connDetailError}</p>}
          <div className="flex justify-between pt-3 border-t border-slate-100">
            <Button variant="outline" size="sm" onClick={() => setCurrentStep(1)}>
              <ArrowLeft className="w-3.5 h-3.5 mr-1" /> Back
            </Button>
            <Button variant="primary" size="sm" disabled={!jobReady} onClick={() => setCurrentStep(3)}>
              Next: Source address <ArrowRight className="w-3.5 h-3.5 ml-1" />
            </Button>
          </div>
        </Card>
      )}

      {/* STEP 3 */}
      {currentStep === 3 && (
        <div
          onKeyDown={(event) => {
            // Enter in a step 3 field = "Next: Map fields".
            if (!isEnterSubmit(event)) return;
            event.preventDefault();
            goToStep4();
          }}
        >
        <Card className="p-5 border border-[#CBD5E1] bg-white space-y-4">
          <div>
            <h3 className="text-[14px] font-bold text-[#111B37]">{PROTOCOL_LABEL[protocol]} address for {targetResource?.name || 'the target'}</h3>
            <p className="text-[12px] text-[#657794]">
              {protocol === 'mqtt' && 'Topic filter used to capture sample messages. MQTT is push-based: messages are processed as they arrive.'}
              {protocol === 'http' && 'Request path on the connection base URL. The configured authentication is sent with every request.'}
              {protocol === 'websocket' && 'The collector keeps one connection to the stream URL; fields are picked from the frames in the next step.'}
              {protocol === 'opcua' && 'Nodes are read in one batch per cycle. Node IDs are entered or browsed in the next step.'}
              {protocol === 'modbus' && 'Unit ID / device address and the poll interval. Registers are defined in the next step.'}
            </p>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-[12px]">
            <label className={labelCls}>Job name<input className={inputCls} value={jobName} maxLength={160} onChange={(e) => setJobName(e.target.value)} /></label>
            <label className={labelCls}>Mode
              <select className={inputCls} value={effectiveMode} onChange={(e) => { setJobMode(e.target.value as JobMode); invalidateTest(); }}>
                {(connectorType?.capabilities.can_poll || effectiveMode === 'POLL') && <option value="POLL">Poll</option>}
                {(connectorType?.capabilities.can_subscribe || effectiveMode === 'SUBSCRIBE') && <option value="SUBSCRIBE">Subscribe</option>}
              </select>
            </label>
            <label className={labelCls}>Timeout (ms)<input className={inputCls} type="number" min={200} max={30000} value={jobTimeout} onChange={(e) => { setJobTimeout(e.target.value); invalidateTest(); }} /></label>
          </div>

          {protocol === 'sql_database' && (
            <div className="space-y-3 rounded-xl border border-slate-200 p-3 text-[12px]">
              <div className="font-semibold text-[#111B37]">SQL Snapshot · one row per poll</div>
              <label className={labelCls}>Read-only query<textarea className={`${inputCls} font-mono`} rows={5} maxLength={16384} placeholder="SELECT temperature FROM telemetry WHERE machine_id = :machine_id" value={sqlSource} onChange={(e) => { setSqlSource(e.target.value); invalidateTest(); }} /></label>
              <div className="space-y-2">
                <p className="font-semibold">Named parameters <span className="font-normal text-[#657794]">Use :name in the query.</span></p>
                {Object.entries(sqlParams).map(([name, value]) => {
                  const type = value === null ? 'null' : typeof value;
                  return <div key={name} className="flex flex-wrap items-center gap-2">
                    <code className="w-32 truncate">:{name}</code>
                    <select aria-label={`${name} parameter type`} className="rounded border border-slate-300 px-2 py-1" value={type} onChange={(e) => changeParam(name, e.target.value === 'number' ? 0 : e.target.value === 'boolean' ? false : e.target.value === 'null' ? null : '')}>
                      <option value="string">Text</option><option value="number">Number</option><option value="boolean">Boolean</option><option value="null">NULL</option>
                    </select>
                    {type === 'boolean' ? <select aria-label={`${name} value`} className="rounded border border-slate-300 px-2 py-1" value={String(value)} onChange={(e) => changeParam(name, e.target.value === 'true')}><option>false</option><option>true</option></select>
                      : type !== 'null' && <input aria-label={`${name} value`} className="min-w-28 rounded border border-slate-300 px-2 py-1" type={type === 'number' ? 'number' : 'text'} step="any" value={String(value)} onChange={(e) => changeParam(name, type === 'number' ? Number(e.target.value) : e.target.value)} />}
                    <Button variant="outline" size="sm" onClick={() => { const next = { ...sqlParams }; delete next[name]; setSqlParameters(JSON.stringify(next)); invalidateTest(); }}>Remove</Button>
                  </div>;
                })}
                <div className="flex items-center gap-2"><input aria-label="Parameter name" className="rounded border border-slate-300 px-2 py-1" placeholder="machine_id" value={paramName} onChange={(e) => setParamName(e.target.value)} /><Button size="sm" variant="outline" disabled={!/^[A-Za-z_][A-Za-z0-9_]*$/.test(paramName.trim()) || Object.prototype.hasOwnProperty.call(sqlParams, paramName.trim()) || Object.keys(sqlParams).length >= 64} onClick={addParam}>Add parameter</Button></div>
              </div>
              {connectorType?.capabilities.can_query_preview && <Button size="sm" variant="outline" disabled={!sqlConfig || !validTimeout || sqlPreviewBusy} onClick={() => void previewQuery()}>{sqlPreviewBusy ? 'Running on collector…' : 'Run Query Preview'}</Button>}
              <p className="text-[#657794]">Preview shows available columns. In Review, the collector reads a fresh row and checks each field type, nullable setting and timestamp before collection starts.</p>
              {sqlPreviewError && <p role="alert" className="text-red-700">{sqlPreviewError}</p>}
              {preview && <>
                <p role="status" className={preview.rows.length > 1 || preview.truncated ? 'text-red-700' : 'text-[#657794]'}>{countLabel(preview.rows.length, 'row')}{preview.truncated ? ' (preview capped)' : ''}. {preview.rows.length > 1 || preview.truncated ? 'Snapshot requires at most one row.' : preview.rows.length ? 'The result fits a single snapshot.' : 'No observation will be emitted for an empty result.'}</p>
                <div className="max-h-64 overflow-auto rounded-lg border border-slate-200">
                  <table className="w-full text-left"><thead className="bg-slate-50"><tr>{preview.columns.map((column) => <th key={column.name} className="px-2 py-1">{column.name} <span className="font-mono font-normal text-[#657794]">{column.type}</span></th>)}</tr></thead>
                    <tbody>{preview.rows.map((row, i) => <tr key={i}>{preview.columns.map((column) => <td key={column.name} className="max-w-64 truncate border-t border-slate-100 px-2 py-1 font-mono">{String(row[column.name] ?? 'NULL')}</td>)}</tr>)}</tbody>
                  </table>
                </div>
                <label className={labelCls}>Timestamp column<select className={inputCls} value={sqlTimestamp} onChange={(e) => { setSqlTimestamp(e.target.value); invalidateTest(); }}><option value="">Collector time</option>{preview.columns.map((column) => <option key={column.name} value={column.name}>{column.name}</option>)}</select></label>
                <Button size="sm" variant="outline" disabled={preview.truncated || preview.rows.length > 1} onClick={mapSqlColumns}>Map preview columns to Fields</Button>
              </>}
            </div>
          )}

          {protocol === 'mqtt' && (
            <div className="space-y-3 text-[12px]">
              <div>
                <div className="flex items-center justify-between mb-1">
                  <label className={labelCls} htmlFor="wiz-topic">Topic filter*</label>
                  <div className="flex items-center gap-3">
                    <button type="button" onClick={() => { setMqttTopicFilter('#'); setAddressError(null); invalidateTest(); }} className="text-blue-600 hover:underline text-[11px] font-semibold">
                      Use the broker root (#)
                    </button>
                    <button type="button" disabled={discovering} onClick={() => void handleDiscoverTopics()} className="text-blue-600 hover:underline text-[11px] font-semibold disabled:opacity-50">
                      {discovering ? 'Listening 5 s…' : 'Discover topics'}
                    </button>
                  </div>
                </div>
                <input
                  id="wiz-topic"
                  type="text"
                  value={mqttTopicFilter}
                  onChange={(e) => {
                    setMqttTopicFilter(e.target.value.trim());
                    setAddressError(validateTopicFilter(e.target.value.trim()));
                    invalidateTest();
                  }}
                  placeholder="e.g. site/area/asset/telemetry or site/+/telemetry"
                  className={`${inputCls} font-mono ${addressError ? 'border-red-400' : ''}`}
                />
                {addressError && <p className="text-[11px] text-red-600 mt-1">{addressError}</p>}
              </div>
              {addressSuggestions.length > 0 && (
                <div>
                  <span className={labelCls}>Existing addresses</span>
                  <div className="flex flex-wrap gap-1.5">
                    {addressSuggestions.map((t) => (
                      <button key={t} type="button" onClick={() => { setMqttTopicFilter(t); setAddressError(null); invalidateTest(); }} className={`px-2 py-0.5 rounded border font-mono text-[11px] ${mqttTopicFilter === t ? 'border-blue-500 bg-blue-50' : 'border-slate-200 hover:border-blue-400'}`}>
                        {t}
                      </button>
                    ))}
                  </div>
                </div>
              )}
              {discoverWarning && <p role="status" className="text-[11px] text-amber-800 break-all">{discoverWarning}</p>}
              {discoverError && <p className="text-[11px] text-red-600">{discoverError}</p>}
              {discovered && discovered.length > 0 && (
                <div>
                  <span className={labelCls}>Topics seen on the broker ({discovered.length})</span>
                  <div className="max-h-48 overflow-y-auto border border-slate-200 rounded-lg divide-y divide-slate-100">
                    {discovered.map((t) => (
                      <button key={t} type="button" onClick={() => { setMqttTopicFilter(t); setAddressError(null); invalidateTest(); }} className={`w-full text-left px-2 py-1 font-mono text-[11px] ${mqttTopicFilter === t ? 'bg-blue-50 font-bold' : 'hover:bg-slate-50'} ${targetResource && t.includes(targetResource.code) ? 'text-blue-800' : 'text-[#111B37]'}`}>
                        {t}
                      </button>
                    ))}
                  </div>
                </div>
              )}
              <div className="max-w-xs">
                <label className={labelCls} htmlFor="wiz-qos">QoS</label>
                <select id="wiz-qos" value={mqttQos} onChange={(e) => { qosTouchedRef.current = true; setMqttQos(Number(e.target.value)); invalidateTest(); }} className={`${inputCls} bg-white`}>
                  <option value={0}>0 – at most once</option>
                  <option value={1}>1 – at least once</option>
                  <option value={2}>2 – exactly once</option>
                </select>
                {connectionQos !== null && (
                  <p className="text-[10px] text-[#657794] mt-1">
                    {mqttQos === connectionQos ? `Default QoS of the connection (${connectionQos}).` : `The connection default is ${connectionQos}; these fields use ${mqttQos}.`}
                  </p>
                )}
              </div>
            </div>
          )}

          {protocol === 'http' && (
            <div className="space-y-3 text-[12px]">
              <div>
                <label className={labelCls} htmlFor="wiz-path">{httpMethod} request path*</label>
                <div className="flex items-center gap-1">
                  <span className="font-mono text-[11px] text-[#657794] truncate max-w-[260px]">{String(connDetail?.config_json?.base_url || '')}</span>
                  <input id="wiz-path" value={httpPath} onChange={(e) => { setHttpPath(e.target.value.trim()); invalidateTest(); }} placeholder="/api/v1/…" className={`${inputCls} font-mono`} />
                </div>
              </div>
              {addressSuggestions.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {addressSuggestions.map((p) => (
                    <button key={p} type="button" onClick={() => { setHttpPath(p); invalidateTest(); }} className={`px-2 py-0.5 rounded border font-mono text-[11px] ${httpPath === p ? 'border-blue-500 bg-blue-50' : 'border-slate-200 hover:border-blue-400'}`}>
                      {p}
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {protocol === 'modbus' && (
            <div className="max-w-xs text-[12px]">
              <label className={labelCls} htmlFor="wiz-unit">Unit ID / device address*</label>
              <input id="wiz-unit" type="number" min={0} max={247} value={modbusUnitId} onChange={(e) => { setModbusUnitId(Number(e.target.value)); invalidateTest(); }} className={`${inputCls} font-mono`} />
              <p className="text-[10px] text-[#657794] mt-1">Written into every field (overrides the connection default {String(connDetail?.config_json?.unit_id ?? '—')}).</p>
            </div>
          )}

          {isPolling && (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-[12px]">
              <div>
                <label className={labelCls} htmlFor="wiz-interval">{protocol === 'websocket' ? 'Emit interval (ms)' : 'Poll interval (ms)'}</label>
                <input
                  id="wiz-interval"
                  type="number"
                  min={pollIntervalMin(protocol)}
                  max={86400000}
                  step={100}
                  value={Number.isFinite(intervalMs) ? intervalMs : ''}
                  onChange={(e) => {
                    setIntervalMs(e.target.value === '' ? Number.NaN : Number(e.target.value));
                    invalidateTest();
                  }}
                  aria-invalid={Boolean(intervalError)}
                  aria-describedby="wiz-interval-help"
                  className={`${inputCls} font-mono ${intervalError ? 'border-red-400 focus:border-red-500' : ''}`}
                />
                {intervalError && (
                  <p role="alert" className="text-[11px] text-red-600 mt-1">{intervalError}</p>
                )}
                <p id="wiz-interval-help" className="text-[10px] text-[#657794] mt-1">
                  Interval for this Job only. Current: {currentJobInterval !== null ? `${currentJobInterval} ms` : 'not set yet'}.
                  {' '}Allowed {connectorType?.min_interval_ms ?? pollIntervalMin(protocol)}–86 400 000 ms.
                </p>
                {intervalChanges && (
                  <p role="status" className="text-[11px] text-amber-900 bg-amber-50 border border-amber-200 rounded-md px-2 py-1 mt-1.5">
                    Start collecting changes only {job?.name || 'this Job'} from {formatInterval(currentJobInterval as number)} to {formatInterval(intervalMs)}.
                  </p>
                )}
              </div>
              {httpBudget && <HttpBudgetNote budget={httpBudget} />}
            </div>
          )}

          <div className="flex justify-between pt-3 border-t border-slate-100">
            <Button variant="outline" size="sm" onClick={() => setCurrentStep(2)}>
              <ArrowLeft className="w-3.5 h-3.5 mr-1" /> Back
            </Button>
            <Button
              variant="primary"
              size="sm"
              disabled={!connDetail || Boolean(isPolling && intervalError)}
              onClick={goToStep4}
            >
              Next: Map fields <ArrowRight className="w-3.5 h-3.5 ml-1" />
            </Button>
          </div>
          {addressError && protocol !== 'mqtt' && <p className="text-[11px] text-red-600">{addressError}</p>}
        </Card>
        </div>
      )}

      {/* STEP 4 */}
      {currentStep === 4 && (
        <Card className="p-5 border border-[#CBD5E1] bg-white space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div>
              <h3 className="text-[14px] font-bold text-[#111B37]">Map fields to signals</h3>
              <p className="text-[12px] text-[#657794]">The signal key is the raw source field name; data models refer to it. Display names are free text.</p>
            </div>
            <div className="flex items-center gap-2">
              {isJson && (
                <>
                  <Button size="sm" variant="outline" onClick={() => { setPasteError(null); setPasteOpen(true); }}>
                    <Braces className="w-3.5 h-3.5 mr-1" /> Paste sample JSON
                  </Button>
                  <Button size="sm" variant="primary" onClick={() => void handleCapture()} disabled={capturing}>
                    {capturing ? <RefreshCw className="w-3.5 h-3.5 mr-1 animate-spin" /> : <Play className="w-3.5 h-3.5 mr-1" />}
                    {capturing ? 'Capturing…' : protocol === 'mqtt' ? 'Capture sample (10 s)' : protocol === 'http' ? 'Fetch sample' : 'Capture frames (5 s)'}
                  </Button>
                </>
              )}
              {(protocol === 'opcua' || protocol === 'modbus') && (
                <Button size="sm" variant="outline" onClick={() => void handleRunTest()} disabled={testing || fields.length === 0}>
                  <Play className={`w-3.5 h-3.5 mr-1 ${testing ? 'animate-spin' : ''}`} /> {testing ? 'Reading…' : 'Test read'}
                </Button>
              )}
            </div>
          </div>

          {collectorStarting && (capturing || browsing || testing) && (
            <p role="status" className="text-[12px] text-[#134074] bg-[#EEF5FF] border border-[#D2E3FA] rounded-lg px-3 py-2">{COLLECTOR_STARTING_MESSAGE}</p>
          )}
          {captureWarning && <p role="status" className="text-[12px] text-amber-800 break-all">{captureWarning}</p>}
          {captureError && <p role="alert" className="text-[12px] text-red-600">{captureError}</p>}

          {isJson && samples.length > 0 && (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-4 p-3 bg-slate-50 border border-slate-200 rounded-xl">
              <div className="space-y-1.5">
                <span className="text-[11px] font-bold uppercase text-[#657794] block">{protocol === 'mqtt' ? 'Captured topics' : 'Samples'}</span>
                {samples.map((s, index) => (
                  <button
                    key={`${s.topic}-${index}`}
                    type="button"
                    onClick={() => setSampleIndex(index)}
                    title={s.topic}
                    className={`w-full text-left p-2 rounded text-[11px] font-mono flex items-center justify-between gap-2 ${sampleIndex === index ? 'bg-blue-600 text-white font-bold' : 'bg-white hover:bg-slate-200 text-slate-800 border border-slate-200'}`}
                  >
                    <span className="truncate">{s.topic || '(pasted sample)'}</span>
                    <span className="text-[10px] opacity-80 shrink-0">{s.count} msg</span>
                  </button>
                ))}
              </div>
              <div className="md:col-span-2 space-y-1.5">
                {activeSample?.reordered && (
                  <p className="text-[10px] text-amber-700">The collector returned a parsed payload only; fields may not be in source order and whole numbers may hide decimals.</p>
                )}
                {protocol === 'mqtt' && activeSample && !activeSample.topic && (
                  <p className="text-[10px] text-amber-700">Pasted sample: enter the exact topic in each row.</p>
                )}
                {activeSample && (
                  <JsonSampleTree
                    root={activeSample.root}
                    selectedPaths={selectedPaths}
                    onPickLeaf={handlePickLeaf}
                    onPickObject={handlePickObject}
                    onClearPaths={handleClearPaths}
                  />
                )}
              </div>
            </div>
          )}

          {isJson && (
            <div className="p-3 border border-slate-200 rounded-lg text-[12px] space-y-2">
              <div className="flex flex-wrap items-center gap-3">
                <label className="font-semibold text-[#111B37]" htmlFor="wiz-ts-mode">Source time</label>
                <select id="wiz-ts-mode" value={timestampMode} onChange={(e) => { setTimestampMode(e.target.value as TimestampMode); invalidateTest(); }} className="px-2 py-1 border border-slate-300 rounded text-[12px] bg-white">
                  <option value="sibling">Sibling source_timestamp (default)</option>
                  <option value="custom">Custom JSONPath</option>
                  <option value="none">None (use read time only)</option>
                </select>
                {timestampMode === 'custom' && (
                  <input aria-label="Timestamp JSONPath" value={timestampPath} onChange={(e) => { setTimestampPath(e.target.value); invalidateTest(); }} placeholder="$.meta.updated_at" className="px-2 py-1 border border-slate-300 rounded text-[12px] font-mono w-full sm:w-auto sm:min-w-[240px]" />
                )}
              </div>
              <p className="text-[11px] text-[#657794]">
                The source time is shown as "Last change"; the read time is always the clock for history.{' '}
                {timestampMode === 'sibling' && siblingTsInfo}
              </p>
            </div>
          )}

          {protocol === 'opcua' && (
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              <div className="space-y-2 text-[12px]">
                <label className={labelCls} htmlFor="wiz-nodes">Node IDs (one per line)</label>
                <textarea id="wiz-nodes" rows={6} value={nodeText} onChange={(e) => setNodeText(e.target.value)} placeholder={'ns=2;s=Device.Group.field_1\nns=2;s=Device.Group.field_2'} className="w-full p-2 font-mono text-[11px] border border-slate-300 rounded" />
                <div className="flex items-center gap-2">
                  <Button size="sm" variant="outline" onClick={handleAddNodeIds} disabled={!nodeText.trim()}>
                    Add nodes
                  </Button>
                  {nodeMessage && <span className="text-[11px] text-[#657794]">{nodeMessage}</span>}
                </div>
                <div className="pt-2">
                  <label className={labelCls} htmlFor="wiz-ts-node">Source time</label>
                  <input id="wiz-ts-node" value={opcTimestampNodeId} onChange={(e) => { setOpcTimestampNodeId(e.target.value.trim()); invalidateTest(); }} placeholder="Empty = DataValue.SourceTimestamp of each node" className={`${inputCls} font-mono`} />
                  <p className="text-[10px] text-[#657794] mt-1">Optional node holding the group timestamp; read in the same batch.</p>
                </div>
              </div>
              <div className="space-y-2 text-[12px]">
                <div className="flex items-center justify-between">
                  <span className={labelCls}>Browse the server</span>
                  <Button size="sm" variant="outline" disabled={browsing} onClick={() => void browse(objectsPath)}>
                    {browsing ? 'Browsing…' : 'Browse Objects'}
                  </Button>
                </div>
                {!browseStack.length && previousFolder && (
                  <button type="button" disabled={browsing} className="text-blue-700 underline break-all" onClick={() => void browse(previousFolder)}>
                    Reopen last folder · {previousFolder.map(({ label }) => label).join(' / ')}
                  </button>
                )}
                {visitedFolders.length > 0 && (
                  <div className="space-y-1">
                    <label className={labelCls} htmlFor="wiz-browse-id">Find NodeId or name in browsed folders</label>
                    <input id="wiz-browse-id" type="search" value={browseSearch} onChange={(e) => setBrowseSearch(e.target.value)}
                      placeholder="ns=2;s=… or machine name" className={inputCls} aria-describedby="wiz-browse-scope" />
                    <p id="wiz-browse-scope" className="text-[11px] text-slate-600">Searches the last 40 folders visited here. Open a folder to include its children.</p>
                    {browseSearch.trim() && (
                      <>
                        <p role="status">{countLabel(browseMatches.length, 'match', 'matches')} in visited folders{browseMatches.length > 50 ? '. Showing the first 50. Refine your search.' : '.'}</p>
                        <ul className="max-h-44 overflow-y-auto">
                          {browseMatches.slice(0, 50).map(({ node, path }, index) => (
                            <li key={index}>
                              <button type="button" className="w-full text-left text-blue-700 hover:underline break-all py-1"
                                disabled={browsing} onClick={() => void browse(node.has_children
                                  ? [...path, { nodeId: node.node_id, label: node.display_name || node.browse_name || node.node_id }]
                                  : path)}>
                                {node.has_children ? 'Open' : 'Show folder for'} {browseNodeLabel(node)}
                                <span className="block text-[11px] text-slate-600">{path.map(({ label }) => label).join(' / ')}</span>
                              </button>
                            </li>
                          ))}
                        </ul>
                      </>
                    )}
                  </div>
                )}
                {browseStack.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1 text-[11px]">
                    {browseStack.map((crumb, index) => (
                      <button key={`${crumb.nodeId}-${index}`} type="button" aria-label={`Browse ${crumb.label} (${crumb.nodeId})`} disabled={browsing} onClick={() => void browse(browseStack.slice(0, index + 1))} className="text-blue-600 hover:underline font-mono">
                        {crumb.label} /
                      </button>
                    ))}
                  </div>
                )}
                {browseError && <p role="alert" className="text-[11px] text-red-600">{browseError}</p>}
                {browseNodes && browseNodes.some((node) => node.node_class.toLowerCase().includes('variable')) && (() => {
                  const variables = browseNodes.filter((node) => node.node_class.toLowerCase().includes('variable'));
                  const pending = variables.filter((node) => !fields.some((row) => row.nodeId === node.node_id) && node.node_id !== opcTimestampNodeId);
                  const addedHere = variables.filter((node) => fields.some((row) => row.nodeId === node.node_id));
                  const folder = browseStack[browseStack.length - 1]?.label || 'this folder';
                  return (
                    <div role="toolbar" aria-label={`Variables in ${folder}`} className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                      <span className="text-[#657794]" aria-live="polite">
                        <span className="font-semibold text-[#111B37]">{addedHere.length}</span> of {countLabel(variables.length, 'variable')} selected in {folder}
                      </span>
                      <span className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={addedHere.length === 0}
                        onClick={() => {
                          const drop = new Set(addedHere.map((node) => node.node_id));
                          setFields((prev) => prev.filter((row) => !(row.nodeId && drop.has(row.nodeId))));
                          invalidateTest();
                        }}
                        aria-label={`Clear ${countLabel(addedHere.length, 'selected variable')} in ${folder}`}
                        className="font-semibold text-slate-600 hover:underline disabled:text-slate-400 disabled:no-underline"
                      >
                        Clear all
                      </button>
                      <button
                        type="button"
                        disabled={pending.length === 0}
                        onClick={() => {
                          const added: FieldRow[] = [];
                          let tsNode = '';
                          pending.forEach((node) => {
                            const field = nodeIdField(node.node_id) || node.browse_name;
                            // A variable named source_timestamp is the group timestamp, not a signal.
                            if (field === 'source_timestamp' && !opcTimestampNodeId.trim()) {
                              tsNode = node.node_id;
                              return;
                            }
                            const key = keyFromRawName(field);
                            added.push(emptyRow('opcua', { key, displayName: node.display_name || key, nodeId: node.node_id }));
                          });
                          if (tsNode) setOpcTimestampNodeId(tsNode);
                          setFields((prev) => [...prev, ...added]);
                          setNodeMessage(`Added ${countLabel(added.length, 'node')}.${tsNode ? ` ${tsNode} is used as the source time of every field.` : ''}`);
                          invalidateTest();
                        }}
                        className="font-semibold text-emerald-700 hover:underline disabled:text-slate-400 disabled:no-underline"
                      >
                        {pending.length === 0 ? 'All added' : `Add all variables (${pending.length})`}
                      </button>
                      </span>
                    </div>
                  );
                })()}
                {browseNodes && browseNodes.length > 0 && (
                  <div className="max-h-64 overflow-y-auto border border-slate-200 rounded-lg divide-y divide-slate-100">
                    {browseNodes.map((node) => {
                      const added = fields.some((row) => row.nodeId === node.node_id);
                      return (
                        <div key={node.node_id} className="flex items-center justify-between gap-2 px-2 py-1">
                          <div className="min-w-0">
                            <div className="text-[11px] font-semibold text-[#111B37] truncate">{node.display_name || node.browse_name}</div>
                            <div className="text-[10px] font-mono text-[#657794] truncate">{node.node_id} · {node.node_class}</div>
                          </div>
                          <div className="flex items-center gap-1 shrink-0">
                            {node.has_children && (
                              <button type="button" disabled={browsing} aria-label={`Open ${browseNodeLabel(node)}`} onClick={() => void browse([...browseStack, { nodeId: node.node_id, label: node.display_name || node.browse_name || node.node_id }])} className="text-[11px] text-blue-600 hover:underline">
                                Open
                              </button>
                            )}
                            {node.node_class.toLowerCase().includes('variable') && (
                              <button
                                type="button"
                                aria-pressed={added}
                                aria-label={`${added ? 'Remove' : 'Add'} variable ${browseNodeLabel(node)}`}
                                onClick={() => {
                                  // Toggle, like the JSON tree: a second click removes the field again.
                                  if (added) setFields((prev) => prev.filter((row) => row.nodeId !== node.node_id));
                                  else {
                                    const key = keyFromRawName(nodeIdField(node.node_id) || node.browse_name);
                                    setFields((prev) => [...prev, emptyRow('opcua', { key, displayName: node.display_name || key, nodeId: node.node_id })]);
                                  }
                                  invalidateTest();
                                }}
                                className={`text-[11px] hover:underline ${added ? 'text-slate-600' : 'text-emerald-700'}`}
                              >
                                {added ? 'Remove' : 'Add'}
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
          )}

          {protocol === 'modbus' && (
            <div className="space-y-2 text-[12px]">
              <label className={labelCls} htmlFor="wiz-map">Paste a register map (one field per line: name, type, offset[, count][, unit])</label>
              <textarea
                id="wiz-map"
                rows={5}
                value={mapText}
                onChange={(e) => setMapText(e.target.value)}
                placeholder={'field_a, uint16, 100\nfield_b, float32, 102-103, rpm\nlabel, ascii, 104-111\nsource_timestamp, uint64, 112-115'}
                className="w-full p-2 font-mono text-[11px] border border-slate-300 rounded"
              />
              <div className="flex items-center gap-2">
                <Button size="sm" variant="outline" onClick={handleAddRegisterMap} disabled={!mapText.trim()}>
                  Add fields from map
                </Button>
                {mapMessage && <span className="text-[11px] text-[#657794]">{mapMessage}</span>}
              </div>
              <p className="text-[10px] text-[#657794]">
                Offsets are 0-based PDU addresses (FC03 holding register 0 = 40001). Types: bool, uint16, int16, uint32, int32, uint64, int64, float32, float64, ascii.
                Mark the uint64 epoch-ms field as "Source ts" to use it as the source time of the other fields of this unit.
              </p>
            </div>
          )}

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[12px] font-bold text-[#111B37]">Fields ({fields.length})</span>
              <span className="flex items-center gap-2">
              {fields.length > 1 && (
                <Button size="sm" variant="ghost" className="text-[11px] h-7" onClick={() => setClearFieldsOpen(true)}>
                  Remove all
                </Button>
              )}
              <Button
                size="sm"
                variant="outline"
                className="text-[11px] h-7"
                onClick={() => {
                  setFields((prev) => [
                    ...prev,
                    emptyRow(protocol, {
                      topic: protocol === 'mqtt' ? activeSample?.topic || (/[#+]/.test(mqttTopicFilter) ? '' : mqttTopicFilter) : undefined,
                      path: protocol === 'http' ? httpPath : undefined,
                      jsonpath: isJson ? '' : undefined,
                    }),
                  ]);
                  invalidateTest();
                }}
              >
                <Plus className="w-3.5 h-3.5 mr-1" /> Add field
              </Button>
              </span>
            </div>
            {fields.length === 0 ? (
              <div className="p-8 text-center text-[#657794] border border-dashed border-slate-300 rounded-lg text-[12px]">
                {isJson ? 'Capture a sample and click fields in the tree, or add fields manually.' : protocol === 'opcua' ? 'Paste or browse node IDs.' : structured ? 'Add a field, then configure its source address.' : 'Paste a register map or add fields manually.'}
              </div>
            ) : (
              <FieldTable
                protocol={protocol}
                rows={fields}
                liveValues={liveValues}
                onConfigureAddress={structured ? (row) => setEditingAddressId(row.id) : undefined}
                onChange={(rows) => {
                  setFields(rows);
                  invalidateTest();
                }}
              />
            )}
            {structured && editingAddress && (
              <ConfigureAddressModal
                key={editingAddress.id}
                open protocol={protocol} address={editingAddress.structuredAddress ?? {}}
                config={{ ...connDetail?.config_json, capabilities: connectorType?.capabilities }}
                sqlColumns={preview?.columns}
                browse={connectorType?.capabilities.can_browse ? (prefix) => runProtocolBrowse(selectedConnectionId, prefix) : undefined}
                onClose={() => setEditingAddressId(null)}
                onPickMany={(addresses) => {
                  if (!editingAddress.key && !editingAddress.structuredAddress) setFields((previous) => previous.filter((row) => row.id !== editingAddress.id));
                  addStructuredAddresses(addresses);
                }}
                onSave={(address) => {
                  setFields((previous) => previous.map((row) => row.id === editingAddress.id ? {
                    ...row, structuredAddress: address, dataType: signalTypeForStructured(address.native_type), error: undefined,
                  } : row));
                  setEditingAddressId(null);
                  invalidateTest();
                }}
              />
            )}
            {rowsError && <p role="alert" className="text-[12px] text-red-600">{rowsError}</p>}
          </div>

          {mappingNotes}
          {(structured || protocol === 'opcua' || protocol === 'modbus') && (testing || testResult) && (
            <TestResultPanel running={testing} result={testResult} successLabel="Values read by the collector are shown in the table" />
          )}
          {protocol === 'opcua' && sourceTimeValue !== null && (
            <p className="text-[12px] text-[#334568]">
              Source time node <span className="font-mono text-[11px]">{opcTimestampNodeId}</span>:{' '}
              <span className={`font-mono text-[11px] ${sourceTimeValue === 'not returned' ? 'text-slate-400' : 'text-emerald-700 font-semibold'}`}>{sourceTimeValue}</span>
            </p>
          )}

          <div className="flex justify-between pt-3 border-t border-slate-100">
            <Button variant="outline" size="sm" onClick={() => setCurrentStep(3)}>
              <ArrowLeft className="w-3.5 h-3.5 mr-1" /> Back
            </Button>
            <Button variant="primary" size="sm" disabled={fields.length === 0} onClick={() => { if (validateCurrentRows()) setCurrentStep(5); }}>
              Next: Review <ArrowRight className="w-3.5 h-3.5 ml-1" />
            </Button>
          </div>
        </Card>
      )}

      {pasteOpen && (
        <ModalPortal>
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <div role="dialog" aria-modal="true" aria-labelledby="wiz-paste-title" className="bg-white rounded-2xl border border-slate-300 shadow-2xl max-w-lg w-full max-h-[90vh] overflow-y-auto p-5 space-y-4">
            <div className="flex items-center justify-between pb-2 border-b border-slate-100">
              <h3 id="wiz-paste-title" className="text-sm font-bold text-[#111B37] flex items-center gap-2">
                <Braces className="w-4 h-4 text-blue-600" /> Paste a sample payload
              </h3>
              <button type="button" aria-label="Close" onClick={() => setPasteOpen(false)} className="text-slate-400 hover:text-slate-700">
                <X className="w-4 h-4" />
              </button>
            </div>
            <p className="text-xs text-[#657794]">Field order and number formatting are kept as pasted. Values are only used to suggest types.</p>
            <textarea rows={10} value={pasteText} onChange={(e) => setPasteText(e.target.value)} className="w-full p-3 font-mono text-xs border border-slate-300 rounded-xl" aria-label="Sample JSON" />
            {pasteError && <p className="text-xs text-red-600 font-semibold">{pasteError}</p>}
            <div className="flex justify-end gap-2 pt-2 border-t border-slate-100">
              <Button variant="outline" size="sm" onClick={() => setPasteOpen(false)}>
                Cancel
              </Button>
              <Button variant="primary" size="sm" onClick={handleApplyPaste} disabled={!pasteText.trim()}>
                Show fields
              </Button>
            </div>
          </div>
        </div>
        </ModalPortal>
      )}

      {/* STEP 5 */}
      {currentStep === 5 && (
        <Card className="p-5 border border-[#CBD5E1] bg-white space-y-4">
          <div>
            <h3 className="text-[14px] font-bold text-[#111B37]">Review and start collecting</h3>
            <p className="text-[12px] text-[#657794]">The collector reads the real source to verify the mapping.</p>
          </div>

          {protocol === 'sql_database' && !preview && (
            <p role="status" className="text-[12px] text-amber-800">Query results are not stored with drafts. Return to Job settings to run Query Preview before starting.</p>
          )}

          <dl className="p-4 bg-slate-50 border border-slate-200 rounded-xl text-[12px] divide-y divide-slate-200">
            {[
              ['Target', targetPathString],
              ['Connection', `${selectedConnection?.name || connDetail?.name || '—'} (${PROTOCOL_LABEL[protocol]})`],
              ['Endpoint', selectedConnection?.endpoint || '—'],
              ['Job', `${jobName} · ${effectiveMode} · will be enabled`],
              ...(protocol === 'mqtt' ? [['Topic filter', mqttTopicFilter]] : []),
              ...(protocol === 'http' ? [['Path', httpPath]] : []),
              ...(protocol === 'modbus' ? [['Unit ID', String(modbusUnitId)]] : []),
              ...(isPolling
                ? [[
                    protocol === 'websocket' ? 'Emit interval (selected Job)' : 'Poll interval (selected Job)',
                    intervalChanges ? `${intervalMs} ms (changes from ${currentJobInterval} ms)` : `${intervalMs} ms`,
                  ]]
                : []),
              ['Fields', `${fields.length}${rewrites.length ? ` (+ ${rewrites.length * fields.length} on ${countLabel(rewrites.length, 'similar resource')})` : ''}`],
              ['Raw history', rawInherit ? 'Inherit installation Raw policy' : 'Off — no new Raw history'],
            ].map(([label, value]) => (
              <div key={label} className="flex justify-between gap-3 py-1.5">
                <dt className="text-[#657794]">{label}</dt>
                <dd className="font-medium text-[#111B37] font-mono text-right break-all">{value}</dd>
              </div>
            ))}
          </dl>

          <div className="space-y-1.5">
            <label className="flex items-start gap-2 text-[12px] text-[#334568] cursor-pointer">
              <input
                type="checkbox"
                checked={rawInherit}
                onChange={(e) => setRawInherit(e.target.checked)}
                className="mt-0.5"
              />
              <span>
                <span className="font-semibold">Inherit Raw operational history</span>
                <span className="block text-[10px] text-slate-500">
                  Default on: new signals follow the installation Raw policy. When off, new Raw operational history stops for these signals;
                  Live values, data models and Managed recording continue, and existing history is not removed.
                </span>
              </span>
            </label>
            {!rawInherit && (
              <p className="text-[11px] text-amber-800">
                Raw Historian/Dashboard views and replication history may show gaps from creation for these signals.
              </p>
            )}
          </div>

          {!structured && <div className="space-y-2">
            <div className="flex items-center justify-between">
              <h4 className="text-[13px] font-bold text-[#111B37]">Similar resources</h4>
              <Button size="sm" variant="outline" disabled={!targetResource || similarCandidates.length === 0} onClick={() => setSimilarOpen(true)}>
                {rewrites.length ? 'Edit resources…' : 'Apply to similar resources…'}
              </Button>
            </div>
            {similarCandidates.length === 0 && <p className="text-[11px] text-[#657794]">No other {targetResource?.type} in this model.</p>}
            {httpBudget && (httpBudget.over || rewrites.length > 0) && <HttpBudgetNote budget={httpBudget} />}
            {rewrites.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {rewriteRows.map(({ rw, problems }) => (
                  <span key={rw.resourceId} className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border text-[11px] ${problems.length ? 'border-red-300 bg-red-50 text-red-800' : 'border-slate-200 bg-white'}`}>
                    {rw.resourceName}
                    <button type="button" aria-label={`Remove ${rw.resourceName}`} onClick={() => setRewrites((prev) => prev.filter((r) => r.resourceId !== rw.resourceId))} className="text-slate-400 hover:text-red-600">
                      <X className="w-3 h-3" />
                    </button>
                  </span>
                ))}
              </div>
            )}
          </div>}

          <div className="space-y-3 pt-2">
            <div className="flex items-center justify-between">
              <h4 className="text-[13px] font-bold text-[#111B37]">Live verification on {targetResource?.name}</h4>
              <Button size="sm" variant="outline" onClick={() => void handleRunTest()} disabled={testing}>
                <Play className={`w-3.5 h-3.5 mr-1 ${testing ? 'animate-spin' : ''}`} />
                {testing ? 'Running test…' : 'Run test'}
              </Button>
            </div>
            <TestResultPanel running={testing} runningLabel="The collector is reading the source…" result={testResult} successLabel={protocol === 'sql_database' ? 'SQL Snapshot row and mapped field conversions passed' : 'All fields were read from the source'} />
            {fields.length > 0 && (
              <div className="border border-slate-200 rounded-lg overflow-x-auto">
                <table className="w-full min-w-[480px] text-left text-[11px]">
                  <thead>
                    <tr className="bg-slate-50 border-b border-slate-200 text-[#657794] font-semibold">
                      <th className="py-2 px-3">Key</th>
                      <th className="py-2 px-3">Address</th>
                      <th className="py-2 px-3">Data type</th>
                      <th className="py-2 px-3">Unit</th>
                      <th className="py-2 px-3">Value read</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 font-mono">
                    {fields.map((row) => (
                      <tr key={row.id}>
                        <td className="py-1.5 px-3 font-semibold text-[#111B37]">{row.key}</td>
                        <td className="py-1.5 px-3 text-[#657794] break-all">{buildAddressSummary(row, protocol, httpMethod)}</td>
                        <td className="py-1.5 px-3">{row.dataType}</td>
                        <td className="py-1.5 px-3 break-all">{row.unit.trim() || '—'}</td>
                        <td className="py-1.5 px-3 break-all text-slate-600">
                          {testing ? 'Reading…' : !testResult ? 'Not tested' : liveValues[row.id] !== undefined
                            ? <span className="text-emerald-700">{liveValues[row.id]}</span>
                            : <span className="inline-flex flex-wrap items-center gap-2">
                                Not returned
                                <button type="button" disabled={submitting} className="font-sans font-semibold text-blue-700 underline"
                                  aria-label={`Check address for ${row.key}`} onClick={() => editField(row.id, 'address')}>
                                  Check address
                                </button>
                              </span>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {protocol !== 'sql_database' && !readOnlyPost && testResult && !testPassed && (
              <label className="flex items-start gap-2 text-[11px] text-amber-900 bg-amber-50 border border-amber-200 rounded-lg p-2">
                <input type="checkbox" checked={acceptUntested} onChange={(e) => setAcceptUntested(e.target.checked)} className="mt-0.5" />
                <span>Start collecting anyway. Signals will show Bad or No data until the source can be read; check the error above first.</span>
              </label>
            )}
          </div>

          {mappingNotes}
          <p className="text-[12px] text-slate-600">The job settings and all fields for {countLabel(1 + rewriteRows.length, 'resource')} are saved together. If a resource fails validation, the previous job stays unchanged.</p>
          {submitError && <div role="alert" className="text-[12px] text-red-700">
            <p>{submitError}</p>
            {submitField && fields.some(row => row.id === submitField.id && row.key === submitField.key) && (
              <button type="button" disabled={submitting || testing} className="py-1 font-semibold underline"
                onClick={() => editField(submitField.id, submitField.cell)}>Edit {submitField.key} in Map fields</button>
            )}
          </div>}
          <div className="flex flex-wrap justify-between gap-2 pt-3 border-t border-slate-100">
            <Button variant="outline" size="sm" onClick={() => setCurrentStep(4)}>
              <ArrowLeft className="w-3.5 h-3.5 mr-1" /> Back to fields
            </Button>
            <div className="flex flex-wrap items-center justify-end gap-3">
              {!canStart && !submitting && (
                <span id="wiz-start-hint" className="text-[11px] text-[#657794] text-right">
                  {isPolling && intervalError
                    ? `Fix the interval in step 3: ${intervalError}`
                    : testing
                    ? 'Waiting for the test result…'
                    : !aliasesReviewed || !unitsReviewed
                      ? 'Review the highlighted units and shared addresses.'
                    : !testResult
                      ? 'Run the test first.'
                      : readOnlyPost ? 'Verify all POST paths are read-only and rerun the test.'
                      : protocol === 'sql_database' ? 'Fix the SQL query or field mapping before starting.' : 'The test failed: fix the fields, or tick "Start collecting anyway".'}
                </span>
              )}
              <Button
                variant="primary"
                size="sm"
                disabled={!canStart}
                aria-describedby={!canStart && !submitting ? 'wiz-start-hint' : undefined}
                onClick={() => void handleStartCollecting()}
              >
                {submitting ? 'Starting collection…' : 'Start collecting'}
              </Button>
            </div>
          </div>
        </Card>
      )}

      {targetResource && (
        <SimilarResourcesDialog
          isOpen={similarOpen}
          protocol={protocol}
          source={targetResource}
          candidates={similarCandidates}
          rows={fields}
          settings={settings}
          sourceUnitId={modbusUnitId}
          initial={rewrites}
          onCancel={() => setSimilarOpen(false)}
          onConfirm={(next) => {
            setRewrites(next);
            setSimilarOpen(false);
          }}
        />
      )}

      <ConnectionFormModal
        isOpen={isConnFormOpen}
        onClose={() => setIsConnFormOpen(false)}
        edges={edges}
        defaultSiteId={targetSiteId || undefined}
        onSuccess={(saved) => {
          void refresh();
          if (saved) {
            if (saved.protocol !== protocol) {
              setFields([]);
              setRewrites([]);
            }
            setNewConnCreated(saved);
            selectConnection(saved.id, saved.protocol);
            setSamples([]);
            setDiscovered(null);
            invalidateTest();
          }
        }}
      />

      <ConfirmDialog
        isOpen={Boolean(postAction)}
        title="Are all POST paths read-only?"
        message={postAction === 'start'
          ? 'The collector will repeat these POST requests with the configured body at each interval. Confirm that every path, including paths on similar resources, only reads data.'
          : 'Confirm that all paths below read data with the configured body and cannot issue commands or change device settings. This approval applies to one request per path.'}
        confirmText={postAction === 'start' ? 'Confirm read-only collection' : 'Confirm read-only POST'}
        variant="warning"
        onConfirm={() => {
          setPostAction(null);
          if (postAction === 'capture') return handleCapture(true);
          if (postAction === 'test') return handleRunTest(true);
          if (postAction === 'start') return handleStartCollecting(true);
        }}
        onCancel={() => setPostAction(null)}
      >
        <ul className="max-h-48 overflow-auto text-xs font-mono">
          {[...new Set(postAction === 'capture' ? [httpPath] : [
            ...fields.map((f) => f.path || '/'),
            ...(postAction === 'start' ? rewriteRows.flatMap(({ addresses }) => addresses.map((a) => String(a.path || '/'))) : []),
          ])].map((path, index) => <li className="break-all" key={index}>POST {String(connDetail?.config_json?.base_url || '')}{path.split(/[?#]/)[0]}</li>)}
        </ul>
      </ConfirmDialog>

      <ConfirmDialog
        isOpen={clearFieldsOpen}
        title={fields.length === 1 ? 'Remove this field?' : `Remove all ${fields.length} fields?`}
        message="This clears the mapping but keeps the captured samples. You can select fields again."
        confirmText={fields.length === 1 ? 'Remove field' : 'Remove all'}
        variant="warning"
        onConfirm={() => {
          setFields([]);
          invalidateTest();
          setClearFieldsOpen(false);
        }}
        onCancel={() => setClearFieldsOpen(false)}
      />

      <ConfirmDialog
        isOpen={Boolean(leaveGuard.pending)}
        title="Leave Add Data?"
        message={(() => {
          const parts = [
            targetResource ? targetResource.name || targetResource.code : '',
            selectedConnection?.name || '',
            fields.length ? countLabel(fields.length, 'mapped field') : '',
          ].filter(Boolean);
          return `The settings of this wizard are not saved yet${parts.length ? ` (${parts.join(', ')})` : ''}. If you leave, they are discarded and nothing is collected.`;
        })()}
        confirmText="Leave and discard"
        cancelText="Stay"
        variant="warning"
        onConfirm={confirmLeave}
        onCancel={leaveGuard.cancel}
      />

      {confirmCancelOpen && (
        <ModalPortal>
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center p-4 z-50">
          <div role="dialog" aria-modal="true" aria-labelledby="wiz-cancel-title" className="w-full max-w-sm max-h-[90vh] overflow-y-auto p-5 bg-white border border-slate-300 shadow-xl rounded-xl space-y-4">
            <h3 id="wiz-cancel-title" className="text-[14px] font-bold text-[#111B37]">Keep the new connection "{newConnCreated?.name}"?</h3>
            <p className="text-[12px] text-[#657794]">You created it in step 2. Keep it in Connections or archive it.</p>
            {cancelError && <p role="alert" className="text-[12px] text-red-600">{cancelError}</p>}
            <div className="flex justify-end gap-2 pt-2 border-t border-slate-100">
              <Button variant="outline" size="sm" onClick={() => void handleDiscardNewConn(false)}>
                Archive connection
              </Button>
              <Button variant="primary" size="sm" onClick={() => void handleDiscardNewConn(true)}>
                Keep connection
              </Button>
            </div>
          </div>
        </div>
        </ModalPortal>
      )}
    </div>
  );
};

/** Request budget of the whole HTTP connection after this wizard (R2-CN-04). */
const HttpBudgetNote: React.FC<{ budget: ReturnType<typeof rateBudget> & { existing: number } }> = ({ budget }) => (
  <div
    role={budget.over ? 'alert' : undefined}
    className={`p-2.5 rounded-lg border text-[11px] self-start ${budget.over ? 'bg-amber-50 border-amber-200 text-amber-900' : 'bg-slate-50 border-slate-200 text-[#657794]'}`}
  >
    {budget.existing > 0 && (
      <span className="block font-semibold mb-0.5">
        This connection already uses {countLabel(budget.existing, 'path')}. This wizard adds {countLabel(Math.max(budget.paths - budget.existing, 0), 'path')}.
      </span>
    )}
    {budget.message}
  </div>
);

function buildAddressSummary(row: FieldRow, protocol: ProtocolType, httpMethod: 'GET' | 'POST'): string {
  if (isNewProtocol(protocol)) return describeAddress(row, protocol);
  switch (protocol) {
    case 'mqtt':
      return `${row.topic} ${row.jsonpath}`;
    case 'http':
      return `${httpMethod} ${row.path} ${row.jsonpath}`;
    case 'websocket':
      return row.jsonpath || '';
    case 'opcua':
      return row.nodeId || '';
    default:
      return `${row.registerArea || 'holding'} ${row.offset} ${row.nativeType}`;
  }
}
