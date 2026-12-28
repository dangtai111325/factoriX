/**
 * Source-address editing of bound signals (R2-SG-03). Pure model + API calls, no React.
 *
 * Endpoints (Center):
 *   PATCH /api/v1/signals/{id}          {version, address_patch: {...}, ...definition fields}
 *   POST  /api/v1/signals/bulk-address  {items: [{signal_id, version, address_patch}]}  (1–1000, all or nothing)
 * In an address_patch a `null` value removes the key (back to the default); node_id, jsonpath, topic and
 * path cannot be removed. `timestamp_path: ""` disables the sibling source_timestamp rule.
 */
import { api, ApiError } from '../../api/client';
import { ProtocolType, SignalItem } from '../../types';
import { isNewProtocol } from '../../lib/protocols';
import { countLabel } from '../../lib/countLabel';

export type AddressFieldKind = 'text' | 'int' | 'select' | 'bool' | 'timestamp_path';

export interface AddressFieldSpec {
  key: string;
  label: string;
  kind: AddressFieldKind;
  /** Free-text fields that can carry a machine code / namespace (offered for find/replace and patterns). */
  textual?: boolean;
  required?: boolean;
  /** Optional key that can be removed (back to the default). */
  removable?: boolean;
  options?: Array<{ value: string; label: string }>;
  placeholder?: string;
  help?: string;
  min?: number;
  max?: number;
}

const NODE_ID = /^(?:(?:ns=\d+|nsu=[^;]+);)?[isgb]=.+$/s;

const COMMON: AddressFieldSpec[] = [
  { key: 'nullable', label: 'Null is Good', kind: 'bool', help: 'A null value from a successful read is Good, not Bad.' },
  { key: 'round_digits', label: 'Round digits', kind: 'int', min: 0, max: 10, removable: true, placeholder: 'No rounding' },
];

const TIMESTAMP_PATH: AddressFieldSpec = {
  key: 'timestamp_path',
  label: 'Source time',
  kind: 'timestamp_path',
  textual: true,
  removable: true,
  placeholder: '$.meta.source_timestamp',
  help: 'Default: the source_timestamp next to the field in the same object.',
};

const native = ['bool', 'int8', 'uint8', 'int16', 'uint16', 'int32', 'uint32', 'int64', 'uint64', 'float32', 'float64', 'string'];
const choice = (key: string, label: string, values: string[], removable = false): AddressFieldSpec => ({
  key, label, kind: 'select', removable, required: !removable,
  options: values.map((value) => ({ value, label: value })),
});
const numberAddress = (key: string, label: string, min: number, max: number, required = false): AddressFieldSpec => ({
  key, label, kind: 'int', min, max, required, removable: !required,
});
const nameAddress = (key: string, label: string, required = true): AddressFieldSpec => ({
  key, label, kind: 'text', required, removable: !required, textual: true,
});
const nativeAddress = choice('native_type', 'Native type', native);
const wordOrder = choice('word_order', 'Word order', ['ABCD', 'CDAB'], true);

export const ADDRESS_FIELDS: Record<ProtocolType, AddressFieldSpec[]> = {
  modbus: [
    { key: 'unit_id', label: 'Unit ID', kind: 'int', min: 0, max: 247, removable: true, placeholder: 'Connection default' },
    {
      key: 'register_area',
      label: 'Register area',
      kind: 'select',
      options: ['holding', 'input', 'coil', 'discrete'].map((v) => ({ value: v, label: v })),
    },
    { key: 'offset', label: 'Offset', kind: 'int', min: 0, max: 65535, help: '0-based PDU address (holding register 0 = 40001).' },
    {
      key: 'native_type',
      label: 'Native type',
      kind: 'select',
      options: ['bool', 'uint16', 'int16', 'uint32', 'int32', 'uint64', 'int64', 'float32', 'float64', 'ascii'].map((v) => ({ value: v, label: v })),
    },
    { key: 'register_count', label: 'Register count', kind: 'int', min: 1, max: 125, removable: true, placeholder: 'From the type' },
    {
      key: 'word_order',
      label: 'Word order',
      kind: 'select',
      options: [
        { value: 'big', label: 'big (high word first)' },
        { value: 'little', label: 'little' },
      ],
    },
    {
      key: 'role',
      label: 'Role',
      kind: 'select',
      removable: true,
      options: [
        { value: '', label: 'Value' },
        { value: 'source_timestamp', label: 'Source timestamp of the unit' },
      ],
    },
    ...COMMON,
  ],
  opcua: [
    { key: 'node_id', label: 'Node ID', kind: 'text', textual: true, required: true, placeholder: 'ns=2;s=Device.Group.field' },
    {
      key: 'timestamp_node_id',
      label: 'Source time node',
      kind: 'text',
      textual: true,
      removable: true,
      placeholder: 'Empty = DataValue.SourceTimestamp of the node',
      help: 'Node holding the group timestamp, read in the same batch.',
    },
    ...COMMON,
  ],
  mqtt: [
    { key: 'topic', label: 'Topic', kind: 'text', textual: true, required: true, placeholder: 'site/area/asset/telemetry' },
    { key: 'jsonpath', label: 'JSONPath', kind: 'text', textual: true, required: true, placeholder: '$.field' },
    TIMESTAMP_PATH,
    {
      key: 'qos',
      label: 'QoS',
      kind: 'select',
      removable: true,
      options: [
        { value: '0', label: '0 – at most once' },
        { value: '1', label: '1 – at least once' },
        { value: '2', label: '2 – exactly once' },
      ],
    },
    ...COMMON,
  ],
  http: [
    {
      key: 'method',
      label: 'Method',
      kind: 'select',
      options: [
        { value: 'GET', label: 'GET' },
        { value: 'POST', label: 'POST' },
      ],
    },
    { key: 'path', label: 'Path', kind: 'text', textual: true, required: true, placeholder: '/api/v1/…' },
    { key: 'jsonpath', label: 'JSONPath', kind: 'text', textual: true, required: true, placeholder: '$.field' },
    TIMESTAMP_PATH,
    ...COMMON,
  ],
  websocket: [
    { key: 'jsonpath', label: 'JSONPath', kind: 'text', textual: true, required: true, placeholder: '$.field' },
    TIMESTAMP_PATH,
    ...COMMON,
  ],
  siemens_s7: [
    choice('area', 'Area', ['DB', 'I', 'Q', 'M', 'T', 'C']), numberAddress('db_number', 'DB number', 1, 65535),
    numberAddress('byte_offset', 'Byte / timer index', 0, 0x1fffff, true), numberAddress('bit_offset', 'Bit offset', 0, 7),
    nativeAddress, numberAddress('string_length', 'String length', 1, 254), choice('byte_order', 'Byte order', ['big', 'little'], true), ...COMMON,
  ],
  mitsubishi_mc: [
    choice('device_code', 'Device code', ['D', 'M', 'X', 'Y', 'W', 'R', 'ZR']),
    numberAddress('device_number', 'Device number (decimal value)', 0, 0xffffff, true), choice('device_radix', 'Display radix', ['decimal', 'hex']),
    numberAddress('bit_offset', 'Bit offset', 0, 15), nativeAddress, numberAddress('string_length', 'String length', 1, 256), wordOrder, ...COMMON,
  ],
  ethernet_ip: [
    {
      key: 'address_mode',
      label: 'Address mode',
      kind: 'select',
      options: [
        { value: 'tag', label: 'Tag path (Logix)' },
        { value: 'cip_object', label: 'CIP object (Generic CIP)' },
      ],
      help: 'Tag path for Logix; Class/Instance/Attribute for Generic CIP.',
    },
    nameAddress('tag_path', 'Tag path', false),
    numberAddress('class_id', 'Class ID', 1, 65535),
    numberAddress('instance_id', 'Instance ID', 0, 65535),
    numberAddress('attribute_id', 'Attribute ID', 1, 65535),
    numberAddress('byte_offset', 'Byte offset', 0, 4096),
    numberAddress('array_index', 'Array index', 0, 0xffffffff),
    numberAddress('bit_offset', 'Bit offset', 0, 63),
    numberAddress('string_length', 'String length', 1, 256),
    choice('native_type', 'Native type', [...native, 'sint', 'usint', 'int', 'uint', 'dint', 'udint', 'lint', 'ulint', 'real', 'lreal']), ...COMMON,
  ],
  omron_fins: [
    choice('memory_area', 'Memory area', ['CIO', 'W', 'H', 'A', 'D', 'EM', 'F']), numberAddress('word_address', 'Word address', 0, 65535, true),
    numberAddress('bit_offset', 'Bit offset', 0, 15), nativeAddress, numberAddress('string_length', 'String length', 1, 256), wordOrder, ...COMMON,
  ],
  beckhoff_ads: [
    choice('address_mode', 'Address mode', ['symbol', 'index_offset']), nameAddress('symbol', 'Symbol', false),
    numberAddress('index_group', 'Index group', 0, 0xffffffff), numberAddress('index_offset', 'Index offset', 0, 0xffffffff),
    nativeAddress, numberAddress('string_length', 'String length', 1, 1024), numberAddress('array_length', 'Array length', 1, 128), ...COMMON,
  ],
  bacnet_ip: [
    choice('object_type', 'Object type', ['analog-input', 'analog-output', 'analog-value', 'binary-input', 'binary-output', 'binary-value', 'multi-state-input', 'multi-state-output', 'multi-state-value', 'accumulator', 'pulse-converter', 'integer-value', 'positive-integer-value', 'large-analog-value', 'characterstring-value', 'device']),
    numberAddress('object_instance', 'Object instance', 0, 4194302, true),
    choice('property', 'Property', ['present-value', 'status-flags', 'reliability', 'out-of-service', 'units', 'object-name', 'description', 'object-list']),
    numberAddress('array_index', 'Array index', 0, 0xffffffff), choice('native_type', 'Native type', native, true), ...COMMON,
  ],
  sql_database: [nameAddress('column', 'Query column alias'), nativeAddress, ...COMMON],
};

export function protocolOfSignal(signal: SignalItem): ProtocolType | null {
  const raw = (signal.connectionProtocol || signal.addressKind || '').toLowerCase();
  if (!raw) return null;
  if (isNewProtocol(raw)) return raw;
  if (raw.includes('modbus')) return 'modbus';
  if (raw.includes('opc')) return 'opcua';
  if (raw.includes('mqtt')) return 'mqtt';
  if (raw.includes('websocket') || raw === 'ws') return 'websocket';
  if (raw.includes('http')) return 'http';
  return null;
}

export function fieldSpec(protocol: ProtocolType, key: string): AddressFieldSpec | undefined {
  return ADDRESS_FIELDS[protocol].find((spec) => spec.key === key);
}

/** Client-side check of one address value (same rules as the Center); null = valid. */
export function validateAddressValue(protocol: ProtocolType, key: string, value: unknown): string | null {
  const spec = fieldSpec(protocol, key);
  if (!spec) return `${key} is not an address field of this protocol.`;
  if (value === null || value === undefined) return spec.required ? `${spec.label} cannot be removed.` : null;
  switch (spec.kind) {
    case 'bool':
      return typeof value === 'boolean' ? null : `${spec.label} must be true or false.`;
    case 'int': {
      const n = typeof value === 'number' ? value : Number(String(value).trim());
      if (String(value).trim() === '' || !Number.isInteger(n)) return `${spec.label} must be a whole number.`;
      if ((spec.min !== undefined && n < spec.min) || (spec.max !== undefined && n > spec.max)) return `${spec.label}: ${spec.min}–${spec.max}.`;
      return null;
    }
    case 'select':
      return spec.options?.some((o) => o.value === String(value)) ? null : `Choose a ${spec.label.toLowerCase()}.`;
    case 'timestamp_path': {
      const text = String(value).trim();
      if (text === '') return null;
      return text.startsWith('$') ? null : 'The source time JSONPath starts with $.';
    }
    default: {
      const text = String(value).trim();
      if (!text) return spec.required ? `Enter the ${spec.label.toLowerCase()}.` : null;
      if (text.length > 1024) return `${spec.label} is too long.`;
      if (key === 'node_id' || key === 'timestamp_node_id') {
        return NODE_ID.test(text) ? null : 'Node ID format: ns=<index>;s=<identifier> (or i=, g=, b=).';
      }
      if (key === 'jsonpath') return text.startsWith('$') ? null : 'JSONPath starts with $ (e.g. $.status).';
      if (key === 'path') return text.startsWith('/') && !text.includes('://') && !text.startsWith('//') ? null : 'Path starts with / and is relative to the base URL.';
      if (key === 'topic') {
        if (/[#+]/.test(text)) return 'Use the exact topic, not a filter with + or #.';
        if (text.startsWith('$')) return 'Topics starting with $ are reserved by the broker.';
        return null;
      }
      return null;
    }
  }
}

/** Normalise a form value to what address_json stores (numbers for int / numeric selects). */
export function normaliseValue(protocol: ProtocolType, key: string, value: unknown): unknown {
  const spec = fieldSpec(protocol, key);
  if (!spec || value === null || value === undefined) return value;
  if (spec.kind === 'int') return String(value).trim() === '' ? null : Number(String(value).trim());
  if (key === 'qos') return String(value) === '' ? null : Number(value);
  if (key === 'role' && value === '') return null;
  if (spec.kind === 'text') {
    const text = String(value).trim();
    return text === '' && spec.removable ? null : text;
  }
  if (spec.kind === 'timestamp_path') return String(value).trim();
  return value;
}

/** Keys whose value differs between the stored address and the edited one (null = remove the key). */
export function addressPatch(current: Record<string, unknown>, edited: Record<string, unknown>): Record<string, unknown> {
  const patch: Record<string, unknown> = {};
  const keys = new Set([...Object.keys(current), ...Object.keys(edited)]);
  keys.forEach((key) => {
    if (!(key in edited)) return;
    const before = key in current ? current[key] : undefined;
    const after = edited[key];
    if (after === null || after === undefined) {
      if (before !== undefined && before !== null) patch[key] = null;
      return;
    }
    if (JSON.stringify(before) !== JSON.stringify(after)) patch[key] = after;
  });
  return patch;
}

// ---------------------------------------------------------------------------------------------
// Bulk rules: set a field from a per-signal pattern, or find/replace text in address fields.
// Placeholders: {resource} = code of the signal's resource ({machine} is an accepted alias of it),
// {resource_name} = its name, {ns} = namespace index of the signal's own node_id, {key} = signal key.
// ---------------------------------------------------------------------------------------------

export type BulkRule =
  | { mode: 'set'; field: string; pattern: string; remove: boolean }
  | { mode: 'replace'; field: string; find: string; replace: string };

export interface PlaceholderContext {
  /** Code of the signal's resource ({resource} and its alias {machine}). */
  resource: string;
  /** Accepted alias of {resource}. */
  machine: string;
  /** Name of the signal's resource ({resource_name}). */
  resource_name: string;
  key: string;
  ns: string;
}

export function placeholderContext(signal: SignalItem, resourceCode: string, resourceName: string): PlaceholderContext {
  const nodeId = String((signal.addressJson || {}).node_id || '');
  const ns = /^ns=(\d+);/.exec(nodeId)?.[1] || '';
  return { resource: resourceCode, machine: resourceCode, resource_name: resourceName, key: signal.key || '', ns };
}

export const PLACEHOLDERS: Array<{ token: string; description: string }> = [
  { token: '{resource}', description: 'code of the signal’s resource' },
  { token: '{machine}', description: 'alias of {resource}' },
  { token: '{resource_name}', description: 'name of the signal’s resource' },
  { token: '{ns}', description: 'namespace index of the signal’s node ID' },
  { token: '{key}', description: 'signal key' },
];

export function expandPattern(pattern: string, ctx: PlaceholderContext): { value: string; missing: string[] } {
  const missing: string[] = [];
  const value = pattern.replace(/\{(resource_name|machine|resource|ns|key)\}/g, (_match, token: keyof PlaceholderContext) => {
    if (!ctx[token]) missing.push(`{${token}}`);
    return ctx[token];
  });
  return { value, missing };
}

/** Keys a rule may target for every protocol in `protocols` (intersection). */
export function commonFields(protocols: ProtocolType[]): AddressFieldSpec[] {
  if (!protocols.length) return [];
  const [first, ...rest] = protocols;
  return ADDRESS_FIELDS[first].filter((spec) => rest.every((p) => ADDRESS_FIELDS[p].some((other) => other.key === spec.key)));
}

export interface BulkPreviewRow {
  signal: SignalItem;
  protocol: ProtocolType | null;
  field: string;
  before: unknown;
  after: unknown;
  patch: Record<string, unknown>;
  error: string | null;
  unchanged: boolean;
}

export const ALL_TEXT_FIELDS = '*';

export function previewRule(signal: SignalItem, protocol: ProtocolType | null, rule: BulkRule, ctx: PlaceholderContext): BulkPreviewRow[] {
  const address = (signal.addressJson || {}) as Record<string, unknown>;
  const base = { signal, protocol };
  if (!protocol) {
    return [{ ...base, field: rule.field, before: undefined, after: undefined, patch: {}, error: 'No source binding: the address cannot be edited.', unchanged: false }];
  }
  if (rule.mode === 'set') {
    const spec = fieldSpec(protocol, rule.field);
    if (!spec) return [{ ...base, field: rule.field, before: undefined, after: undefined, patch: {}, error: 'Not an address field of this protocol.', unchanged: false }];
    const before = address[rule.field];
    if (rule.remove) {
      const patch = addressPatch(address, { [rule.field]: null });
      return [{ ...base, field: rule.field, before, after: undefined, patch, error: spec.required ? `${spec.label} cannot be removed.` : null, unchanged: !Object.keys(patch).length }];
    }
    const { value, missing } = expandPattern(rule.pattern, ctx);
    const after = normaliseValue(protocol, rule.field, spec.kind === 'bool' ? value === 'true' : value);
    const error = missing.length ? `${missing.join(', ')} has no value for this signal.` : validateAddressValue(protocol, rule.field, after);
    const patch = error ? {} : addressPatch(address, { [rule.field]: after });
    return [{ ...base, field: rule.field, before, after, patch, error, unchanged: !error && !Object.keys(patch).length }];
  }
  // Find / replace in one or every textual field.
  const keys =
    rule.field === ALL_TEXT_FIELDS
      ? ADDRESS_FIELDS[protocol].filter((spec) => spec.textual).map((spec) => spec.key)
      : [rule.field];
  const rows: BulkPreviewRow[] = [];
  const edited: Record<string, unknown> = {};
  keys.forEach((key) => {
    const before = address[key];
    if (typeof before !== 'string' || !rule.find || !before.includes(rule.find)) return;
    const { value: replacement, missing } = expandPattern(rule.replace, ctx);
    const after = before.split(rule.find).join(replacement);
    const error = missing.length ? `${missing.join(', ')} has no value for this signal.` : validateAddressValue(protocol, key, after);
    if (!error) edited[key] = after;
    rows.push({ ...base, field: key, before, after, patch: {}, error, unchanged: before === after });
  });
  if (!rows.length) {
    return [{ ...base, field: rule.field === ALL_TEXT_FIELDS ? '—' : rule.field, before: undefined, after: undefined, patch: {}, error: null, unchanged: true }];
  }
  const patch = rows.some((row) => row.error) ? {} : addressPatch(address, edited);
  // The patch of the signal is carried by its first row.
  rows[0] = { ...rows[0], patch };
  return rows;
}

// ---------------------------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------------------------

export interface BulkAddressItem {
  signal_id: string;
  version: number;
  address_patch: Record<string, unknown>;
}

export interface BulkAddressResult {
  updated: Array<{ signal_id: string; version: number }>;
  unchanged: string[];
  count: number;
}

export function bulkEditAddresses(items: BulkAddressItem[]): Promise<BulkAddressResult> {
  return api<BulkAddressResult>('/api/v1/signals/bulk-address', { method: 'POST', body: JSON.stringify({ items }) });
}

/** Human message for an address edit error, with per-field / per-item messages when the Center sent them. */
export function describeAddressError(error: unknown): { message: string; fields: Record<string, string>; items: Record<string, string> } {
  const fields: Record<string, string> = {};
  const items: Record<string, string> = {};
  if (!(error instanceof ApiError)) {
    return { message: error instanceof Error ? error.message : 'The request failed.', fields, items };
  }
  error.fieldErrors.forEach((fe) => {
    const key = fe.path.replace(/^address_patch\.?/, '') || 'address';
    fields[key] = fe.message || fe.code;
  });
  error.itemErrors.forEach((ie) => {
    if (!ie.signal_id) return;
    const key = ie.path.replace(/^address_patch\.?/, '');
    const text = `${key ? `${key}: ` : ''}${ie.message || ie.code}`;
    items[ie.signal_id] = items[ie.signal_id] ? `${items[ie.signal_id]}; ${text}` : text;
  });
  let message = error.message || 'The request failed.';
  if (error.code === 'RESOURCE_VERSION_CONFLICT') {
    message = 'A signal was changed elsewhere in the meantime. Refresh the list and apply again.';
  } else if (error.code === 'BULK_ADDRESS_REJECTED') {
    const rejected = new Set(error.itemErrors.map(item => item.index)).size;
    message = rejected
      ? `No changes were saved. Correct the errors in ${countLabel(rejected, 'row')} and try again.`
      : 'No changes were saved. Check the signal addresses and try again.';
  } else if (error.code === 'ADDRESS_AND_MOVE') {
    message = 'Change the address or move the signal to another connection, not both at once.';
  }
  return { message, fields, items };
}
