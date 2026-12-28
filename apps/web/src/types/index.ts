export type ResourceType =
  | 'enterprise'
  | 'site'
  | 'plant'
  | 'area'
  | 'zone'
  | 'line'
  | 'workshop'
  | 'cell'
  | 'utility_system'
  | 'machine'
  | 'sensor'
  | 'physical_asset';

export interface ResourceNode {
  id: string;
  name: string;
  type: ResourceType;
  code: string;
  status: 'running' | 'idle' | 'warning' | 'offline';
  parentId?: string;
  parent_id?: string;
  pathCode?: string;
  path_code?: string;
  plantId?: string;
  siteId?: string;
  site_id?: string;
  typeKey?: string;
  type_key?: string;
  childrenCount?: number;
  signalsCount?: number;
  description?: string;
  attributes?: Record<string, any>;
  /** Read-only Edge mirror attribution (Center unified catalog). */
  readOnly?: boolean;
  read_only?: boolean;
  mirrored?: boolean;
  ownerKind?: string;
  owner_kind?: string;
  originKind?: string;
  origin_kind?: string;
  originId?: string;
  origin_id?: string;
  originInstallationId?: string;
  origin_installation_id?: string;
  originLabel?: string;
  origin_label?: string;
  edgeLabel?: string;
  edge_label?: string;
  fleetInstallationId?: string;
  fleet_installation_id?: string;
  linkStatus?: string;
  link_status?: string;
  mountId?: string;
  mount_id?: string;
  mountAlias?: string | null;
  mount_alias?: string | null;
  isMountRoot?: boolean;
  is_mount_root?: boolean;
  readonlyReason?: string;
  readonly_reason?: string;
  createdAt?: string;
  updatedAt?: string;
}

export type LegacyProtocol = 'modbus' | 'opcua' | 'mqtt' | 'http' | 'websocket';
export type StructuredProtocol = 'siemens_s7' | 'mitsubishi_mc' | 'ethernet_ip' | 'omron_fins' | 'beckhoff_ads' | 'bacnet_ip' | 'sql_database';
export type ProtocolType = LegacyProtocol | StructuredProtocol;
export type StoredProtocol = Exclude<ProtocolType, 'modbus'> | 'modbus_tcp';

export type JobMode = 'POLL' | 'SUBSCRIBE';
export type SqlParameter = string | number | boolean | null;
export interface SqlSourceConfig {
  kind: 'sql_query';
  mode: 'SNAPSHOT';
  query: string;
  parameters: Record<string, SqlParameter>;
  timestamp_column: string | null;
  max_rows: 1;
  query_timeout_ms: number;
}

export interface AcquisitionJob {
  id: string;
  name: string;
  mode: JobMode;
  interval_ms: number | null;
  timeout_ms: number;
  enabled: boolean;
  version: number;
  field_count: number;
  active_field_count?: number;
  inactive_field_count?: number;
  unbound_field_count?: number;
  source_config_json: Partial<SqlSourceConfig>;
}

export type ConnectionDisplayState = 'connected' | 'idle' | 'degraded' | 'paused' | 'unknown';

/** Effective signal status as computed by the Center (`latest_signal_state` evaluation). */
export type SignalQuality = 'GOOD' | 'UNCERTAIN' | 'BAD' | 'STALE' | 'NO_DATA' | 'DISABLED' | 'PAUSED' | 'NO_CONNECTION';

export type DemoScenario = 'healthy' | 'degraded_modbus' | 'timeout_opcua' | 'auth_fail_mqtt' | 'offline';

export type TestExecutionState = 'NOT_TESTED' | 'IN_PROGRESS' | 'PASS' | 'FAIL' | 'TIMEOUT' | 'AUTH_ERROR';

export interface TestStepResult {
  stage: 'TCP_HANDSHAKE' | 'PROTOCOL_CONNECT' | 'NODE_BROWSE' | 'REGISTER_READ' | 'SUBSCRIBE';
  status: TestExecutionState;
  latencyMs?: number;
  details: string;
  timestamp: string;
  errorCode?: string;
}

export interface PlantScope {
  id: string;
  name: string;
  code: string;
  zone: string;
  status: 'operational' | 'warning' | 'maintenance';
  assetsCount: number;
}

export interface ConnectionItem {
  id: string;
  name: string;
  protocol: ProtocolType;
  endpoint: string;
  /** Display state (see ConnectionDisplayState). */
  status: ConnectionDisplayState | string;
  /** R3-OV-01: the browser cannot reach the appliance; `status` is 'unknown' until it can again. */
  noConnection?: boolean;
  /** Raw lifecycle status from the API: ACTIVE | PAUSED | DRAFT | ARCHIVED. */
  lifecycleStatus?: string;
  /** Server-computed effective health (HEALTHY | DEGRADED | IDLE | PAUSED | UNKNOWN …); falls back to `health`. */
  effectiveHealth?: string;
  version?: number;
  messagesPerMin?: number;
  secretConfigured?: boolean;
  edgeName?: string;
  lastSuccessAt?: string;
  plantId?: string;
  siteId?: string;
  site_id?: string;
  edgeId?: string;
  edge_id?: string;
  readOnly?: boolean;
  mirrored?: boolean;
  ownerKind?: string;
  originKind?: string;
  fleetInstallationId?: string;
  originId?: string;
  originLabel?: string;
  originInstallationId?: string;
  linkStatus?: string;
  health?: string;
  latencyMs: number;
  lastConnected: string;
  signalsCount: number;
  throughputPerSec: number;
  errorRate: number;
  config: Record<string, any>;
  lastError?: string;
  lastErrorTimestamp?: string;
  updatedAt?: string;
  lastTestResult?: {
    overallStatus: TestExecutionState;
    timestamp: string;
    steps: TestStepResult[];
  };
}

export type Connection = ConnectionItem;

export type SignalDataType = 'analog' | 'boolean' | 'integer' | 'string' | 'calculated';

export type SignalBindingType = StructuredProtocol | 'modbus_register' | 'opcua_node' | 'mqtt_jsonpath' | 'http_json' | 'http_jsonpath' | 'websocket_jsonpath' | 'calculated_ast';

export type EdgeSignalState = Pick<SignalItem,
  'id' | 'quality' | 'freshness' | 'originInstallationId' | 'originLabel' | 'linkStatus' | 'lastAcquiredAt' | 'receivedTime'>;

export interface SignalItem {
  traceEvent?: string;
  id: string;
  name: string;
  key?: string;
  tag: string;
  display_name?: string;
  displayName?: string;
  type?: string;
  enabled?: boolean;
  qualityReason?: string;
  expectedIntervalMs?: number;
  /** Per-signal Raw operational history inherit (default true). Mirrored Edge signals are managed on the origin Edge. */
  rawInherit?: boolean;
  rawPolicyChangedAt?: string;
  description?: string;
  connectionId?: string;
  connection_id?: string;
  topic?: string;
  address?: string;
  sourceConnectionId: string;
  sourceConnectionName: string;
  resourceId: string;
  resource_id?: string;
  resourcePath: string;
  plantId?: string;
  dataType: SignalDataType | string;
  data_type?: string;
  unit?: string;
  currentValue?: number | string | boolean | null;
  value?: number | string | boolean | null;
  /** Effective status code (SignalQuality), always upper case. */
  quality: SignalQuality | string;
  reasonCode?: string;
  /** Last read = acquisition time on the edge (`received_time` / `last_acquired_at`). */
  lastUpdated: string;
  receivedTime?: string;
  /** Last authentic acquisition receipt (stays distinct from value change under ON_CHANGE). */
  lastAcquiredAt?: string;
  /** Last change = timestamp of last value/quality change (falls back to `source_time` for legacy rows). */
  lastValueChangedAt?: string;
  sourceTime?: string;
  /** Center evaluation metadata and independent health dimensions (S08). */
  evaluatedAt?: string;
  staleAfterMs?: number;
  dataEpoch?: number;
  sourceHealth?: string;
  connectionHealth?: string;
  brokerHealth?: string;
  storageHealth?: string;
  /** Server freshness verdict: FRESH | DELAYED | STALE. DELAYED keeps quality GOOD (value late in transit). */
  freshness?: string;
  /** Age of the value when DELAYED (ms). */
  deliveryLagMs?: number;
  version?: number;
  addressKind?: string;
  addressJson?: Record<string, unknown>;
  /** Position of the source field in the request that created it (source order chosen in Add Data). */
  sourceOrdinal?: number;
  /** Position in the Center list (resource code, creation time, source ordinal). */
  listIndex?: number;
  edgeName?: string;
  readOnly?: boolean;
  mirrored?: boolean;
  ownerKind?: string;
  originKind?: string;
  fleetInstallationId?: string;
  originId?: string;
  originLabel?: string;
  originInstallationId?: string;
  linkStatus?: string;
  connectionProtocol?: string;
  sampleIntervalMs: number;
  bindingType?: SignalBindingType;
  bindingAddress?: string;
  history?: number[];
  formula?: string;
  dependencies?: string[];
}

export interface ActivityEvent {
  id: string;
  timestamp: string;
  severity: 'info' | 'warning' | 'error' | 'success';
  source: string;
  eventType: string;
  message: string;
  title?: string;
  description?: string;
  details?: Record<string, any>;
}

export interface LayoutMachineNode {
  id: string;
  resourceId: string;
  name: string;
  code: string;
  x: number;
  y: number;
  width: number;
  height: number;
  status: 'running' | 'idle' | 'warning' | 'offline';
  temperature?: number;
  pressure?: number;
  speed?: number;
  power?: number;
}

/** Data model summary (GET /api/v1/data-models), used for counts and search. */
export interface DataModelSummary {
  id: string;
  name: string;
  description: string;
  state: 'RUNNING' | 'PAUSED';
  /** Names of the resources the model reads from. */
  machines: string[];
  machineIds: string[];
  sampleMs: number;
  fieldCount: number;
  errorCount: number;
}

export interface DiagnosticItem {
  id: string;
  connectionId: string;
  connectionName: string;
  protocol: ProtocolType;
  status: 'healthy' | 'degraded' | 'critical';
  uptimeSeconds: number;
  messagesReceived: number;
  messagesDropped: number;
  lastError?: string;
  lastErrorTimestamp?: string;
}

export interface EdgeItem {
  id: string;
  name: string;
  siteId: string;
  site_id?: string;
  enrollmentStatus: string;
  enrollment_status?: string;
  health: string;
  desiredRevision: number;
  desired_revision?: number;
  activeRevision: number;
  active_revision?: number;
  lastHeartbeat: string;
  last_heartbeat?: string;
  softwareVersion?: string;
  software_version?: string;
}
