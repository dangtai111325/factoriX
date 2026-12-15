import type { ProtocolType } from '../../../types';

/** Exact stored keys of the seven structured protocol address editors. */
export type AddressProtocol =
  | 'siemens_s7'
  | 'mitsubishi_mc'
  | 'ethernet_ip'
  | 'omron_fins'
  | 'beckhoff_ads'
  | 'bacnet_ip'
  | 'sql_database';

export interface AddressFieldError {
  path: string;
  code: string;
  message: string;
}

export interface AddressValidationResult {
  ok: boolean;
  errors: AddressFieldError[];
  /** Coerced address candidate; keys absent/null are omitted. */
  address: Record<string, unknown>;
  nativeType?: string;
}

export interface QuickParseResult {
  ok: boolean;
  address?: Record<string, unknown>;
  error?: string;
}

/** One item returned by the Edge browse commissioning command (`samples.browse.items`). */
export interface AddressBrowseItem {
  [key: string]: unknown;
}

/** Shape of `GET /api/v1/commissioning/{id}` browse samples, matching `ProtocolBrowse`. */
export interface AddressBrowseResult {
  items: AddressBrowseItem[];
  truncated?: boolean;
}

export type AddressBrowseFn = (prefix: string) => Promise<AddressBrowseResult | AddressBrowseItem[]>;

export interface SqlColumnSpec {
  name: string;
  type: string;
}

export interface AddressCapabilities {
  canBrowse: boolean;
  canQueryPreview: boolean;
  canWrite: false;
}

export interface ConfigureAddressModalProps {
  open: boolean;
  protocol: ProtocolType;
  address: Record<string, unknown>;
  onClose: () => void;
  onSave: (address: Record<string, unknown>) => void;
  config?: Record<string, unknown>;
  browse?: AddressBrowseFn;
  onPickMany?: (addresses: Record<string, unknown>[]) => void;
  sqlColumns?: SqlColumnSpec[];
}

export interface AddressEditorProps {
  value: Record<string, unknown>;
  onChange: (next: Record<string, unknown>) => void;
  config?: Record<string, unknown>;
  browse?: AddressBrowseFn;
  onPickMany?: (addresses: Record<string, unknown>[]) => void;
  sqlColumns?: SqlColumnSpec[];
  errors?: AddressFieldError[];
}
