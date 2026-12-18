export type InstallationRole = 'EDGE' | 'CENTER';

export interface InstallationCapabilities {
  can_collect_ot: boolean;
  can_permanent_delete?: boolean;
  can_manage_local_resources: boolean;
  can_pair_as_edge: boolean;
  can_manage_fleet: boolean;
  can_manage_enterprise_resources: boolean;
  can_execute_owned_models: boolean;
  can_manage_local_storage: boolean;
  can_view_mirrors: boolean;
}

export interface InstallationPublicStatus {
  initialized: boolean;
  setup_required: boolean;
}

export interface InstallationProfile extends InstallationPublicStatus {
  installation_id: string;
  role: InstallationRole;
  display_name: string;
  timezone: string;
  advertised_endpoint: string | null;
  tls_fingerprint: string | null;
  schema_version: number;
  release_version?: string | null;
  version: number;
  initialized_at: string;
  updated_at: string;
  capabilities: InstallationCapabilities;
}

export interface InstallationSetupPayload {
  role: InstallationRole;
  display_name: string;
  timezone: string;
  advertised_endpoint?: string | null;
  idempotency_key: string;
  admin: {
    login: string;
    email: string;
    password: string;
    full_name: string;
    locale: 'en' | 'vi';
  };
}

export interface InstallationSettingsPatch {
  expected_version: number;
  display_name?: string;
  timezone?: string;
  advertised_endpoint?: string | null;
}

export interface HealthReadyStatus {
  status: string;
  role?: InstallationRole | null;
  initialized?: boolean;
}
