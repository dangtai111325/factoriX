export type LinkStatus =
  | 'UNPAIRED'
  | 'PAIRING'
  | 'ONLINE'
  | 'OFFLINE'
  | 'AUTH_ERROR'
  | 'INCOMPATIBLE'
  | 'REVOKED';

export type SyncState =
  | 'IDLE'
  | 'INITIAL_SYNC'
  | 'CATCHING_UP'
  | 'UP_TO_DATE'
  | 'PAUSED'
  | 'BLOCKED'
  | 'DEGRADED';

export type MountStatus = 'UNBOUND' | 'ACTIVE' | 'SCOPE_CONFLICT' | 'DETACHED';

export interface ExportScope {
  mode: 'ALL' | 'SELECTED';
  resource_ids: string[];
  denied_resource_ids: string[];
  denied_signal_ids: string[];
  denied_field_paths: string[];
}

export interface FleetEdgeItem {
  id: string;
  origin_installation_id: string;
  origin_tenant_id: string;
  label: string;
  peer_endpoint: string;
  tls_fingerprint: string;
  software_version: string;
  protocol_min: number;
  protocol_max: number;
  enrollment_state: string;
  link_status: LinkStatus;
  runtime_health: string;
  sync_state: SyncState;
  desired_paused: boolean;
  desired_policy_revision: number;
  applied_policy_revision: number;
  last_seen_at: string | null;
  last_successful_sync_at: string | null;
  health_summary: Record<string, unknown>;
  version: number;
  mount_status: MountStatus;
  mount_alias: string | null;
  center_parent_id: string | null;
  origin_root_id: string | null;
  catalog_revision: number;
  created_at: string;
  updated_at: string;
  revoked_at: string | null;
}

export interface FleetSummary {
  total: number;
  online: number;
  offline: number;
  catching_up: number;
  revoked: number;
}

export interface FleetEdgeListResponse {
  items: FleetEdgeItem[];
  total: number;
  limit: number;
  offset: number;
  summary: FleetSummary;
}

export interface ProbeStage {
  stage: string;
  ok: boolean;
  detail: string;
}

export interface ProbeEdgeResponse {
  reachable: boolean;
  endpoint: string;
  tls_fingerprint: string;
  peer: {
    installation_id: string;
    role: string;
    display_name: string;
    software_version: string;
    protocol_min: number;
    protocol_max: number;
    pairing_available: boolean;
    tls_fingerprint: string;
  };
  stages: ProbeStage[];
}

export interface PairingCodeResponse {
  request_id: string;
  role: 'EDGE' | 'CENTER';
  direction: string;
  pairing_code: string;
  expires_at: string;
  tls_fingerprint: string;
  advertised_endpoint: string | null;
  export_scope: ExportScope;
}

export interface PairingStatusResponse {
  request_id: string;
  direction: string;
  state: string;
  intended_label: string | null;
  peer_installation_id: string | null;
  peer_endpoint: string | null;
  peer_tls_fingerprint: string | null;
  fleet_installation_id: string | null;
  enrollment_state: string | null;
  link_status: string | null;
  error_code: string | null;
  error_message: string | null;
  expires_at: string;
  completed_at: string | null;
}

export interface SyncStatusResponse {
  role: 'EDGE' | 'CENTER';
  installation_id: string;
  display_name: string;
  tls_fingerprint: string;
  paired?: boolean;
  paused?: boolean;
  link_status?: LinkStatus;
  center?: {
    installation_id: string;
    label: string;
    endpoint: string;
    tls_fingerprint: string;
    last_heartbeat_at: string | null;
  } | null;
  export_scope?: ExportScope;
  export_scope_summary?: Record<string, number | string>;
  summary?: FleetSummary;
  edges?: FleetEdgeItem[];
  active_invite: {
    request_id: string;
    expires_at: string;
    export_scope_summary?: Record<string, number | string>;
  } | null;
}

export interface EdgeMountItem {
  id: string;
  fleet_installation_id: string;
  origin_installation_id: string;
  edge_label: string;
  link_status: LinkStatus;
  origin_root_id: string | null;
  origin_root_name: string | null;
  center_parent_id: string | null;
  center_parent_name: string | null;
  alias: string | null;
  status: MountStatus;
  version: number;
  updated_at: string;
}

export interface MountedResourceNode {
  id: string;
  origin_id: string;
  origin_installation_id: string;
  fleet_installation_id: string;
  edge_label: string;
  link_status: LinkStatus;
  parent_id: string | null;
  type_key: string;
  code: string;
  name: string;
  description: string;
  status: string;
  read_only: true;
  mirrored: true;
}

export interface EdgeMirrorTabsResponse {
  origin_installation_id: string;
  label: string;
  link_status: LinkStatus;
  catalog_revision: number;
  last_catalog_sync_at: string | null;
  resources: Array<{ center_id: string; origin_id: string; mapped_parent_id: string | null; type_key: string; code: string; name: string; status: string; revision: number }>;
  connections: Array<{ center_id: string; origin_id: string; name: string; protocol: string; status: string; health: string; last_success_at: string | null; version: number }>;
  signals: Array<{ center_id: string; origin_id: string; mapped_resource_id: string; key: string; display_name: string; data_type: string; unit: string | null; status: string; history_capable: boolean }>;
  models: Array<{ center_id: string; origin_id: string; mapped_resource_id: string | null; name: string; status: string; schema_version: number; fields_json: Array<{ path: string; data_type: string; unit?: string | null }>; revision: number }>;
  dashboards: Array<{ center_id: string; origin_id: string; name: string; description: string; published_revision: number; updated_at: string }>;
  storage: Array<{ center_id: string; origin_id: string; kind: string; logical_name: string; retention_days: number | null; size_bytes: number | null; recorded_sources_count: number }>;
}
