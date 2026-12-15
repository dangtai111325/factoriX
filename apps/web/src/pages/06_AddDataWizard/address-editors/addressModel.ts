/**
 * Pure address model, validation, canonical summary and Quick-Parse helpers for the seven
 * structured acquisition protocols. Mirrors `apps/center/src/factorix/domain/source_address.py`
 * (the server validator remains authoritative).
 */
import type { ProtocolType } from '../../../types';
import type {
  AddressBrowseItem,
  AddressCapabilities,
  AddressFieldError,
  AddressProtocol,
  AddressValidationResult,
  QuickParseResult,
} from './types';

export const ADDRESS_PROTOCOLS = [
  'siemens_s7',
  'mitsubishi_mc',
  'ethernet_ip',
  'omron_fins',
  'beckhoff_ads',
  'bacnet_ip',
  'sql_database',
] as const;

export const COMMON_KEYS = ['nullable', 'round_digits'] as const;

export const NATIVE_TYPES = [
  'bool',
  'int8',
  'uint8',
  'int16',
  'uint16',
  'int32',
  'uint32',
  'int64',
  'uint64',
  'float32',
  'float64',
  'string',
] as const;

/** Backend `_CipAddress` accepts the generic native names and the Logix aliases. */
export const CIP_NATIVE_TYPES = [
  'bool',
  'sint',
  'usint',
  'int',
  'uint',
  'dint',
  'udint',
  'lint',
  'ulint',
  'real',
  'lreal',
  'string',
  'int8',
  'uint8',
  'int16',
  'uint16',
  'int32',
  'uint32',
  'int64',
  'uint64',
  'float32',
  'float64',
] as const;

export const NATIVE_TYPES_BY_PROTOCOL: Record<AddressProtocol, readonly string[]> = {
  siemens_s7: NATIVE_TYPES,
  mitsubishi_mc: NATIVE_TYPES,
  ethernet_ip: CIP_NATIVE_TYPES,
  omron_fins: NATIVE_TYPES,
  beckhoff_ads: NATIVE_TYPES,
  bacnet_ip: NATIVE_TYPES,
  sql_database: NATIVE_TYPES,
};

export const PROTOCOL_ADDRESS_KEYS: Record<AddressProtocol, readonly string[]> = {
  siemens_s7: ['area', 'db_number', 'byte_offset', 'bit_offset', 'native_type', 'string_length', 'byte_order'],
  mitsubishi_mc: ['device_code', 'device_number', 'device_radix', 'bit_offset', 'native_type', 'word_order', 'string_length'],
  ethernet_ip: ['address_mode', 'tag_path', 'class_id', 'instance_id', 'attribute_id', 'byte_offset', 'string_length', 'array_index', 'bit_offset', 'native_type'],
  omron_fins: ['memory_area', 'word_address', 'bit_offset', 'native_type', 'word_order', 'string_length'],
  beckhoff_ads: ['address_mode', 'symbol', 'index_group', 'index_offset', 'native_type', 'string_length', 'array_length'],
  bacnet_ip: ['object_type', 'object_instance', 'property', 'array_index', 'native_type'],
  sql_database: ['column', 'native_type'],
};

export const S7_AREAS = ['DB', 'I', 'Q', 'M', 'T', 'C'] as const;
export const MC_DEVICE_CODES = ['D', 'M', 'X', 'Y', 'W', 'R', 'ZR'] as const;
export const MC_BIT_DEVICES = new Set(['M', 'X', 'Y']);
export const FINS_AREAS = ['CIO', 'W', 'H', 'A', 'D', 'EM', 'F'] as const;
export const BACNET_OBJECT_TYPES = [
  'analog-input',
  'analog-output',
  'analog-value',
  'binary-input',
  'binary-output',
  'binary-value',
  'multi-state-input',
  'multi-state-output',
  'multi-state-value',
  'accumulator',
  'pulse-converter',
  'integer-value',
  'positive-integer-value',
  'large-analog-value',
  'characterstring-value',
  'device',
] as const;
export const BACNET_PROPERTIES = [
  'present-value',
  'status-flags',
  'reliability',
  'out-of-service',
  'units',
  'object-name',
  'description',
  'object-list',
] as const;

export const S7_AREA_LABELS: Record<string, string> = {
  DB: 'DB — Data Block',
  I: 'I — Input',
  Q: 'Q — Output',
  M: 'M — Merker',
  T: 'T — Timer',
  C: 'C — Counter',
};
export const MC_CODE_LABELS: Record<string, string> = {
  D: 'D — Data register',
  M: 'M — Internal relay',
  X: 'X — Input relay',
  Y: 'Y — Output relay',
  W: 'W — Link register',
  R: 'R — File register',
  ZR: 'ZR — Extended file register',
};
export const FINS_AREA_LABELS: Record<string, string> = {
  CIO: 'CIO — Core I/O',
  W: 'W — Work area',
  H: 'H — Holding area',
  A: 'A — Auxiliary area',
  D: 'D — Data memory',
  EM: 'EM — Extended data memory',
  F: 'F — File memory',
};
export const BACNET_OBJECT_LABELS: Record<string, string> = {
  'analog-input': 'Analog Input',
  'analog-output': 'Analog Output',
  'analog-value': 'Analog Value',
  'binary-input': 'Binary Input',
  'binary-output': 'Binary Output',
  'binary-value': 'Binary Value',
  'multi-state-input': 'Multi-state Input',
  'multi-state-output': 'Multi-state Output',
  'multi-state-value': 'Multi-state Value',
  accumulator: 'Accumulator',
  'pulse-converter': 'Pulse Converter',
  'integer-value': 'Integer Value',
  'positive-integer-value': 'Positive Integer Value',
  'large-analog-value': 'Large Analog Value',
  'characterstring-value': 'Character String Value',
  device: 'Device',
};
export const BACNET_PROPERTY_LABELS: Record<string, string> = {
  'present-value': 'Present value',
  'status-flags': 'Status flags',
  reliability: 'Reliability',
  'out-of-service': 'Out of service',
  units: 'Units',
  'object-name': 'Object name',
  description: 'Description',
  'object-list': 'Object list',
};

export const S7_NATIVE_LABELS: Record<string, string> = {
  bool: 'BOOL',
  int8: 'SINT',
  uint8: 'BYTE / USINT',
  int16: 'INT',
  uint16: 'WORD / UINT',
  int32: 'DINT',
  uint32: 'DWORD / UDINT',
  int64: 'LINT',
  uint64: 'ULINT',
  float32: 'REAL',
  float64: 'LREAL',
  string: 'STRING',
};

export const CIP_NATIVE_LABELS: Record<string, string> = {
  bool: 'BOOL',
  sint: 'SINT (int8)',
  usint: 'USINT (uint8)',
  int: 'INT (int16)',
  uint: 'UINT (uint16)',
  dint: 'DINT (int32)',
  udint: 'UDINT (uint32)',
  lint: 'LINT (int64)',
  ulint: 'ULINT (uint64)',
  real: 'REAL (float32)',
  lreal: 'LREAL (float64)',
  string: 'STRING',
  int8: 'int8',
  uint8: 'uint8',
  int16: 'int16',
  uint16: 'uint16',
  int32: 'int32',
  uint32: 'uint32',
  int64: 'int64',
  uint64: 'uint64',
  float32: 'float32',
  float64: 'float64',
};

export const QUICK_PARSE_EXAMPLES: Record<AddressProtocol, readonly string[]> = {
  siemens_s7: ['DB1.DBX10.0', 'DB1.DBD20', 'M20.3', 'DB10.DBB20 STRING[20]'],
  mitsubishi_mc: ['D100', 'M100', 'X1Fh', 'D200 float32'],
  ethernet_ip: ['Program:MainProgram.MotorSpeed', 'SpeedArray[0]', 'Motor.Status.Ready real', 'cip:4/100/3'],
  omron_fins: ['D100', 'CIO10.02', 'H20'],
  beckhoff_ads: ['GVL.MotorSpeed', 'MAIN.MotorSpeed float32', 'IG=16448 IO=51029'],
  bacnet_ip: ['analog-input,1 / present-value', 'binary-input,5 / present-value', 'device,1234 / object-list'],
  sql_database: ['temperature float64', 'pressure', 'updated_at string'],
};

export const GENERIC_CIP_QUICK_PARSE_EXAMPLES: readonly string[] = [
  'cip:4/100/3',
  'cip:0x04/0x64/0x03',
  'cip:4/100/3 uint16',
  'cip:4/100/3 real offset=2',
];

const INTEGER_KEYS_BY_PROTOCOL: Record<AddressProtocol, readonly string[]> = {
  siemens_s7: ['db_number', 'byte_offset', 'bit_offset', 'string_length', 'round_digits'],
  mitsubishi_mc: ['bit_offset', 'string_length', 'round_digits'],
  ethernet_ip: ['class_id', 'instance_id', 'attribute_id', 'byte_offset', 'string_length', 'array_index', 'bit_offset', 'round_digits'],
  omron_fins: ['word_address', 'bit_offset', 'string_length', 'round_digits'],
  beckhoff_ads: ['index_group', 'index_offset', 'string_length', 'array_length', 'round_digits'],
  bacnet_ip: ['object_instance', 'array_index', 'round_digits'],
  sql_database: ['round_digits'],
};

const S7_TYPE_SIZE: Record<string, number> = {
  bool: 1,
  int8: 1,
  uint8: 1,
  int16: 2,
  uint16: 2,
  int32: 4,
  uint32: 4,
  float32: 4,
  int64: 8,
  uint64: 8,
  float64: 8,
};

const CIP_TYPE_SIZE: Record<string, number> = {
  bool: 1,
  sint: 1, usint: 1, int8: 1, uint8: 1,
  int: 2, uint: 2, int16: 2, uint16: 2,
  dint: 4, udint: 4, int32: 4, uint32: 4, real: 4, float32: 4,
  lint: 8, ulint: 8, int64: 8, uint64: 8, lreal: 8, float64: 8,
};

const SCALAR_TYPE_SIZE: Record<string, number> = {
  bool: 1, int8: 1, uint8: 1,
  int16: 2, uint16: 2,
  int32: 4, uint32: 4, float32: 4,
  int64: 8, uint64: 8, float64: 8,
};

const CIP_PATTERN = /^(?:Program:[A-Za-z_][A-Za-z0-9_]*\.)?[A-Za-z_][A-Za-z0-9_]*(?:\[[0-9]{1,9}\])?(?:\.[A-Za-z_][A-Za-z0-9_]*(?:\[[0-9]{1,9}\])?)*$/;
const CIP_FORBIDDEN_BIT_TYPES = new Set(['real', 'lreal', 'float32', 'float64', 'string']);
const CIP_OBJECT_SELECTOR_KEYS = ['class_id', 'instance_id', 'attribute_id'] as const;
const ADS_SYMBOL_PATTERN = /^[A-Za-z_][A-Za-z0-9_.]*(?:\[[0-9]{1,9}\])?$/;
const SQL_COLUMN_PATTERN = /^[A-Za-z_][A-Za-z0-9_]*$/;
const MC_HEX_NUMBER = /^(?:0[xX])?[0-9A-Fa-f]{1,6}$/;

const GENERIC_TYPE_TOKENS: Record<string, string> = {
  BOOL: 'bool',
  BOOLEAN: 'bool',
  BYTE: 'uint8',
  SINT: 'int8',
  USINT: 'uint8',
  INT8: 'int8',
  UINT8: 'uint8',
  WORD: 'uint16',
  INT: 'int16',
  UINT: 'uint16',
  INT16: 'int16',
  UINT16: 'uint16',
  DWORD: 'uint32',
  DINT: 'int32',
  UDINT: 'uint32',
  INT32: 'int32',
  UINT32: 'uint32',
  LINT: 'int64',
  ULINT: 'uint64',
  INT64: 'int64',
  UINT64: 'uint64',
  REAL: 'float32',
  FLOAT: 'float32',
  FLOAT32: 'float32',
  LREAL: 'float64',
  DOUBLE: 'float64',
  FLOAT64: 'float64',
  STRING: 'string',
  CHAR: 'string',
};

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

export function isAddressProtocol(protocol: string): protocol is AddressProtocol {
  return (ADDRESS_PROTOCOLS as readonly string[]).includes(protocol);
}

/** True when the configured EtherNet/IP connection selects the Generic CIP object profile. */
export function isGenericCipProfile(config?: Record<string, unknown> | null): boolean {
  return Boolean(config) && config?.target_profile === 'generic_cip';
}

function pushError(errors: AddressFieldError[], path: string, code: string, message: string): void {
  errors.push({ path, code, message });
}

function asString(value: unknown): string | undefined {
  return typeof value === 'string' ? value : undefined;
}

function asInt(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isInteger(value) ? value : undefined;
}

function parseIntegerLike(value: unknown): unknown {
  if (typeof value !== 'string') return value;
  const text = value.trim();
  if (!/^-?\d+$/.test(text)) return value;
  const parsed = Number(text);
  return Number.isSafeInteger(parsed) ? parsed : value;
}

function parseCipIntegerLike(value: unknown): unknown {
  if (typeof value !== 'string') return value;
  const text = value.trim();
  if (/^0[xX][0-9A-Fa-f]+$/.test(text)) {
    const parsed = parseInt(text.slice(2), 16);
    return Number.isSafeInteger(parsed) ? parsed : value;
  }
  if (/^[0-9A-Fa-f]+[hH]$/.test(text)) {
    const parsed = parseInt(text.slice(0, -1), 16);
    return Number.isSafeInteger(parsed) ? parsed : value;
  }
  return parseIntegerLike(text);
}

function parseCipQuickNumber(text: string): number | undefined {
  const trimmed = text.trim();
  if (/^0[xX][0-9A-Fa-f]+$/.test(trimmed)) return parseInt(trimmed.slice(2), 16);
  if (/^[0-9A-Fa-f]+[hH]$/.test(trimmed)) return parseInt(trimmed.slice(0, -1), 16);
  if (!/^\d+$/.test(trimmed)) return undefined;
  const parsed = Number(trimmed);
  return Number.isSafeInteger(parsed) ? parsed : undefined;
}

/** Coerce form-style numeric strings and hex MC values into backend-shaped values; strips nulls. */
export function normalizeAddress(protocol: ProtocolType, input: Record<string, unknown> | null | undefined): Record<string, unknown> {
  if (!isPlainObject(input)) return {};
  const out: Record<string, unknown> = {};
  Object.entries(input).forEach(([key, value]) => {
    if (value === undefined || value === null) return;
    const next = typeof value === 'string' ? value.trim() : value;
    if (next === '') return;
    out[key] = next;
  });
  if (!isAddressProtocol(protocol)) return out;

  const integerKeys = new Set(INTEGER_KEYS_BY_PROTOCOL[protocol]);
  Object.keys(out).forEach((key) => {
    if (key === 'device_number' && protocol === 'mitsubishi_mc') return;
    if (integerKeys.has(key)) out[key] = protocol === 'ethernet_ip' ? parseCipIntegerLike(out[key]) : parseIntegerLike(out[key]);
  });

  if (protocol === 'mitsubishi_mc' && typeof out.device_number === 'string') {
    const raw = out.device_number.trim();
    const radix = asString(out.device_radix);
    if (radix === 'hex' && MC_HEX_NUMBER.test(raw)) {
      out.device_number = parseInt(raw.replace(/^0[xX]/, ''), 16);
    } else if (radix === 'decimal' && /^\d+$/.test(raw)) {
      out.device_number = Number(raw);
    }
  }
  return out;
}

export function defaultAddress(protocol: ProtocolType, config?: Record<string, unknown> | null): Record<string, unknown> {
  if (!isAddressProtocol(protocol)) return {};
  switch (protocol) {
    case 'siemens_s7':
      return { area: 'DB', byte_offset: 0, native_type: 'float32', byte_order: 'big' };
    case 'mitsubishi_mc':
      return { device_code: 'D', device_number: 0, device_radix: 'decimal', native_type: 'int16', word_order: 'ABCD' };
    case 'ethernet_ip':
      return isGenericCipProfile(config)
        ? { address_mode: 'cip_object', native_type: 'uint16' }
        : { native_type: 'real' };
    case 'omron_fins':
      return { memory_area: 'D', word_address: 0, native_type: 'int16', word_order: 'ABCD' };
    case 'beckhoff_ads':
      return { address_mode: 'symbol', native_type: 'float32' };
    case 'bacnet_ip':
      return { object_type: 'analog-input', object_instance: 0, property: 'present-value' };
    case 'sql_database':
      return { native_type: 'float64' };
  }
}

/** Replace protocol-specific keys while preserving common keys (`nullable`, `round_digits`). */
export function mergeProtocolAddress(
  protocol: ProtocolType,
  current: Record<string, unknown>,
  next: Record<string, unknown>,
): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  const protocolKeys = isAddressProtocol(protocol) ? new Set(PROTOCOL_ADDRESS_KEYS[protocol]) : new Set<string>();
  Object.entries(current).forEach(([key, value]) => {
    if (!protocolKeys.has(key)) out[key] = value;
  });
  return { ...out, ...next };
}

/**
 * Capability flags are supplied by the backend schema/config, not a second frontend catalog.
 * An absent capability does not block a supplied browse/columns callback; an explicit false does.
 */
export function addressCapabilities(protocol: ProtocolType, config?: Record<string, unknown>): AddressCapabilities {
  void protocol;
  const caps = config && isPlainObject(config.capabilities) ? config.capabilities : config;
  const read = (key: string) => (caps && typeof caps[key] === 'boolean' ? Boolean(caps[key]) : true);
  return {
    canBrowse: read('can_browse'),
    canQueryPreview: read('can_query_preview'),
    canWrite: false,
  };
}

function validateCommon(errors: AddressFieldError[], address: Record<string, unknown>): void {
  if ('nullable' in address && typeof address.nullable !== 'boolean') {
    pushError(errors, 'nullable', 'TYPE', 'nullable must be true or false.');
  }
  if ('round_digits' in address) {
    const value = address.round_digits;
    if (typeof value !== 'number' || !Number.isInteger(value) || value < 0 || value > 10) {
      pushError(errors, 'round_digits', 'RANGE', 'round_digits must be a whole number from 0 to 10.');
    }
  }
}

function readText(
  errors: AddressFieldError[],
  address: Record<string, unknown>,
  key: string,
  label: string,
  required: boolean,
): string | undefined {
  if (!(key in address) || address[key] === undefined || address[key] === '') {
    if (required) pushError(errors, key, 'REQUIRED', `Enter ${label}.`);
    return undefined;
  }
  if (typeof address[key] !== 'string') {
    pushError(errors, key, 'TYPE', `${label} must be text.`);
    return undefined;
  }
  return address[key] as string;
}

function readEnum(
  errors: AddressFieldError[],
  address: Record<string, unknown>,
  key: string,
  label: string,
  allowed: readonly string[],
  required: boolean,
): string | undefined {
  const value = readText(errors, address, key, label, required);
  if (value === undefined) return undefined;
  if (!allowed.includes(value)) {
    pushError(errors, key, 'INVALID', `${label} must be one of ${allowed.join(', ')}.`);
    return undefined;
  }
  return value;
}

function readInt(
  errors: AddressFieldError[],
  address: Record<string, unknown>,
  key: string,
  label: string,
  options: { required?: boolean; min?: number; max?: number } = {},
): number | undefined {
  if (!(key in address) || address[key] === undefined) {
    if (options.required) pushError(errors, key, 'REQUIRED', `Enter ${label}.`);
    return undefined;
  }
  const value = address[key];
  if (typeof value !== 'number' || !Number.isInteger(value)) {
    pushError(errors, key, 'TYPE', `${label} must be a whole number.`);
    return undefined;
  }
  if ((options.min !== undefined && value < options.min) || (options.max !== undefined && value > options.max)) {
    const range = options.min !== undefined && options.max !== undefined
      ? `${options.min} and ${options.max}`
      : options.min !== undefined ? `at least ${options.min}` : `at most ${options.max}`;
    pushError(errors, key, 'RANGE', `${label} must be between ${range}.`);
    return undefined;
  }
  return value;
}

function readBoolean(errors: AddressFieldError[], address: Record<string, unknown>, key: string, label: string): boolean | undefined {
  if (!(key in address) || address[key] === undefined) return undefined;
  if (typeof address[key] !== 'boolean') {
    pushError(errors, key, 'TYPE', `${label} must be true or false.`);
    return undefined;
  }
  return address[key] as boolean;
}

function validateS7(errors: AddressFieldError[], address: Record<string, unknown>): string | undefined {
  const area = readEnum(errors, address, 'area', 'Memory area', S7_AREAS, true);
  const dbNumber = readInt(errors, address, 'db_number', 'DB number', { min: 1, max: 65535 });
  readInt(errors, address, 'byte_offset', 'Byte offset', { required: true, min: 0, max: 0x1fffff });
  const nativeType = readEnum(errors, address, 'native_type', 'Native datatype', NATIVE_TYPES, true);
  const bitOffset = readInt(errors, address, 'bit_offset', 'Bit offset', { min: 0, max: 7 });
  const stringLength = readInt(errors, address, 'string_length', 'String length', { min: 1, max: 254 });
  readEnum(errors, address, 'byte_order', 'Byte order', ['big', 'little'], false);

  if (area) {
    if ((area === 'DB') !== (dbNumber !== undefined)) {
      pushError(errors, 'db_number', area === 'DB' ? 'REQUIRED' : 'INVALID', 'A DB number is required for DB area only.');
    }
    if ((area === 'T' || area === 'C') && nativeType && nativeType !== 'uint16') {
      pushError(errors, 'native_type', 'INVALID', 'Timer and counter addresses require uint16.');
    }
  }
  if (nativeType) {
    if ((nativeType === 'bool') !== (bitOffset !== undefined)) {
      pushError(errors, 'bit_offset', 'REQUIRED', 'A bit offset is required for a Boolean address only.');
    }
    if ((nativeType === 'string') !== (stringLength !== undefined)) {
      pushError(errors, 'string_length', 'REQUIRED', 'A string length is required for string addresses only.');
    }
  }
  return nativeType;
}

function validateMitsubishi(errors: AddressFieldError[], address: Record<string, unknown>): string | undefined {
  const code = readEnum(errors, address, 'device_code', 'Device code', MC_DEVICE_CODES, true);
  const radix = readEnum(errors, address, 'device_radix', 'Address radix', ['decimal', 'hex'], true);
  let deviceNumber: number | undefined;
  if (!('device_number' in address) || address.device_number === undefined || address.device_number === '') {
    pushError(errors, 'device_number', 'REQUIRED', 'Enter a device number.');
  } else if (typeof address.device_number === 'string') {
    if (radix !== 'hex' || !/^[0-9A-Fa-f]{1,6}$/.test(address.device_number)) {
      pushError(errors, 'device_number', 'INVALID', 'Enter a decimal integer or select Hex and enter hexadecimal digits.');
    } else {
      deviceNumber = parseInt(address.device_number, 16);
    }
  } else if (typeof address.device_number === 'number' && Number.isInteger(address.device_number)) {
    deviceNumber = address.device_number;
  } else {
    pushError(errors, 'device_number', 'TYPE', 'Enter a decimal integer or select Hex and enter hexadecimal digits.');
  }
  if (deviceNumber !== undefined && (deviceNumber < 0 || deviceNumber > 0xffffff)) {
    pushError(errors, 'device_number', 'RANGE', 'Device number is outside the 3E address range.');
  }
  const nativeType = readEnum(errors, address, 'native_type', 'Native datatype', NATIVE_TYPES, true);
  const bitOffset = readInt(errors, address, 'bit_offset', 'Bit offset', { min: 0, max: 15 });
  const stringLength = readInt(errors, address, 'string_length', 'String length', { min: 1, max: 256 });
  readEnum(errors, address, 'word_order', 'Word order', ['ABCD', 'CDAB'], false);

  if (code && nativeType) {
    if (MC_BIT_DEVICES.has(code)) {
      if (nativeType !== 'bool' || bitOffset !== undefined) {
        pushError(errors, 'native_type', 'INVALID', 'A bit device requires Boolean without an additional bit offset.');
      }
    } else if ((nativeType === 'bool') !== (bitOffset !== undefined)) {
      pushError(errors, 'bit_offset', 'REQUIRED', 'A word device requires a bit offset only when reading a Boolean.');
    }
  }
  if (nativeType) {
    if ((nativeType === 'string') !== (stringLength !== undefined)) {
      pushError(errors, 'string_length', 'REQUIRED', 'Set a string length for string fields only.');
    }
  }
  return nativeType;
}

function validateEthernetIp(errors: AddressFieldError[], address: Record<string, unknown>): string | undefined {
  const nativeType = readEnum(errors, address, 'native_type', 'Native datatype', CIP_NATIVE_TYPES, true);
  let mode: 'tag' | 'cip_object' = 'tag';
  if ('address_mode' in address && address.address_mode !== undefined) {
    if (address.address_mode === 'tag' || address.address_mode === 'cip_object') {
      mode = address.address_mode;
    } else {
      pushError(errors, 'address_mode', 'INVALID', 'Address mode must be one of tag, cip_object.');
      return nativeType;
    }
  }
  const bitOffset = readInt(errors, address, 'bit_offset', 'Bit selector', { min: 0, max: 63 });
  if (bitOffset !== undefined && nativeType && CIP_FORBIDDEN_BIT_TYPES.has(nativeType)) {
    pushError(errors, 'bit_offset', 'INVALID', 'A bit selector requires an integer tag.');
  }

  if (mode === 'tag') {
    const tagPath = readText(errors, address, 'tag_path', 'Tag path', true);
    if (tagPath !== undefined && (tagPath.length > 256 || !CIP_PATTERN.test(tagPath))) {
      pushError(errors, 'tag_path', 'INVALID', 'Enter a Logix tag path such as MotorSpeed or Program:MainProgram.Speed[0].');
    }
    const arrayIndex = readInt(errors, address, 'array_index', 'Array index', { min: 0, max: 0xffffffff });
    if (tagPath && tagPath.endsWith(']') && arrayIndex !== undefined) {
      pushError(errors, 'array_index', 'INVALID', 'Use an inline or separate array index, not both.');
    }
    const objectFields: string[] = [...CIP_OBJECT_SELECTOR_KEYS, 'byte_offset', 'string_length'];
    if (objectFields.some((key) => key in address && address[key] !== undefined)) {
      pushError(errors, 'address_mode', 'INVALID', 'Tag mode requires a tag path and no CIP object selectors.');
    }
  } else {
    readInt(errors, address, 'class_id', 'Class ID', { required: true, min: 1, max: 65535 });
    readInt(errors, address, 'instance_id', 'Instance ID', { required: true, min: 0, max: 65535 });
    readInt(errors, address, 'attribute_id', 'Attribute ID', { required: true, min: 1, max: 65535 });
    readInt(errors, address, 'byte_offset', 'Byte offset', { min: 0, max: 4096 });
    const stringLength = readInt(errors, address, 'string_length', 'String length', { min: 1, max: 256 });
    if (stringLength !== undefined && nativeType && nativeType !== 'string') {
      pushError(errors, 'string_length', 'INVALID', 'String length applies to string fields only.');
    }
    if ('tag_path' in address && address.tag_path !== undefined) {
      pushError(errors, 'tag_path', 'INVALID', 'CIP object mode requires Class, Instance and Attribute, with no tag path.');
    }
    if ('array_index' in address && address.array_index !== undefined) {
      pushError(errors, 'array_index', 'INVALID', 'CIP object mode does not allow an array selector.');
    }
  }
  return nativeType;
}

function validateFins(errors: AddressFieldError[], address: Record<string, unknown>): string | undefined {
  readEnum(errors, address, 'memory_area', 'Memory area', FINS_AREAS, true);
  readInt(errors, address, 'word_address', 'Word address', { required: true, min: 0, max: 65535 });
  const nativeType = readEnum(errors, address, 'native_type', 'Native datatype', NATIVE_TYPES, true);
  const bitOffset = readInt(errors, address, 'bit_offset', 'Bit offset', { min: 0, max: 15 });
  const stringLength = readInt(errors, address, 'string_length', 'String length', { min: 1, max: 256 });
  readEnum(errors, address, 'word_order', 'Word order', ['ABCD', 'CDAB'], false);
  if (nativeType) {
    if ((nativeType === 'bool') !== (bitOffset !== undefined)) {
      pushError(errors, 'bit_offset', 'REQUIRED', 'A bit offset is required for a Boolean address only.');
    }
    if ((nativeType === 'string') !== (stringLength !== undefined)) {
      pushError(errors, 'string_length', 'REQUIRED', 'Set a string length for string fields only.');
    }
  }
  return nativeType;
}

function validateAds(errors: AddressFieldError[], address: Record<string, unknown>): string | undefined {
  const mode = readEnum(errors, address, 'address_mode', 'Address mode', ['symbol', 'index_offset'], true);
  const symbol = readText(errors, address, 'symbol', 'Symbol', false);
  const indexGroup = readInt(errors, address, 'index_group', 'Index group', { min: 0, max: 0xffffffff });
  const indexOffset = readInt(errors, address, 'index_offset', 'Index offset', { min: 0, max: 0xffffffff });
  const nativeType = readEnum(errors, address, 'native_type', 'Native datatype', NATIVE_TYPES, true);
  const stringLength = readInt(errors, address, 'string_length', 'String length', { min: 1, max: 1024 });
  readInt(errors, address, 'array_length', 'Array length', { min: 1, max: 128 });
  if (mode === 'symbol') {
    if (!symbol || indexGroup !== undefined || indexOffset !== undefined) {
      pushError(errors, 'address_mode', 'INVALID', 'Symbol addressing requires only a symbol.');
    }
  } else if (mode === 'index_offset') {
    if (symbol !== undefined || indexGroup === undefined || indexOffset === undefined) {
      pushError(errors, 'address_mode', 'INVALID', 'Index addressing requires both group and offset and no symbol.');
    }
  }
  if (symbol !== undefined && (symbol.length > 256 || !ADS_SYMBOL_PATTERN.test(symbol))) {
    pushError(errors, 'symbol', 'INVALID', 'Enter an ADS symbol such as GVL.MotorSpeed or GVL.Speed[0].');
  }
  if (nativeType && (nativeType === 'string') !== (stringLength !== undefined)) {
    pushError(errors, 'string_length', 'REQUIRED', 'Set a string length for string fields only.');
  }
  return nativeType;
}

function validateBacnet(errors: AddressFieldError[], address: Record<string, unknown>): string | undefined {
  readEnum(errors, address, 'object_type', 'Object type', BACNET_OBJECT_TYPES, true);
  readInt(errors, address, 'object_instance', 'Object instance', { required: true, min: 0, max: 4194302 });
  readEnum(errors, address, 'property', 'Property', BACNET_PROPERTIES, true);
  readInt(errors, address, 'array_index', 'Array index', { min: 0, max: 0xffffffff });
  if ('native_type' in address && address.native_type !== undefined && address.native_type !== '') {
    const nativeType = readEnum(errors, address, 'native_type', 'Native datatype', NATIVE_TYPES, false);
    return nativeType;
  }
  return undefined;
}

function validateSql(errors: AddressFieldError[], address: Record<string, unknown>): string | undefined {
  const column = readText(errors, address, 'column', 'Column alias', true);
  if (column !== undefined && (column.length > 128 || !SQL_COLUMN_PATTERN.test(column))) {
    pushError(errors, 'column', 'INVALID', 'Use a SQL result-column alias: letters, digits and underscore, starting with a letter or underscore.');
  }
  return readEnum(errors, address, 'native_type', 'Native datatype', NATIVE_TYPES, true);
}

/** Validate and coerce an address for a structured protocol. */
export function validateAddress(protocol: ProtocolType, input: unknown): AddressValidationResult {
  const errors: AddressFieldError[] = [];
  if (!isAddressProtocol(protocol)) {
    pushError(errors, 'protocol', 'PROTOCOL', `Protocol '${String(protocol)}' has no structured address editor.`);
    return { ok: false, errors, address: {} };
  }
  if (!isPlainObject(input)) {
    pushError(errors, 'address', 'TYPE', 'Address must be an object.');
    return { ok: false, errors, address: {} };
  }
  const address = normalizeAddress(protocol, input);
  const allowed = new Set<string>([...COMMON_KEYS, ...PROTOCOL_ADDRESS_KEYS[protocol]]);
  Object.keys(address).forEach((key) => {
    if (!allowed.has(key)) {
      pushError(errors, key, 'UNKNOWN_FIELD', `'${key}' is not an address field of ${protocol}.`);
    }
  });
  validateCommon(errors, address);
  let nativeType: string | undefined;
  switch (protocol) {
    case 'siemens_s7': nativeType = validateS7(errors, address); break;
    case 'mitsubishi_mc': nativeType = validateMitsubishi(errors, address); break;
    case 'ethernet_ip': nativeType = validateEthernetIp(errors, address); break;
    case 'omron_fins': nativeType = validateFins(errors, address); break;
    case 'beckhoff_ads': nativeType = validateAds(errors, address); break;
    case 'bacnet_ip': nativeType = validateBacnet(errors, address); break;
    case 'sql_database': nativeType = validateSql(errors, address); break;
  }
  return { ok: errors.length === 0, errors, address, nativeType };
}

/** Canonical operator-style address summary (empty when the core address parts are missing). */
export function addressSummary(protocol: ProtocolType, raw: Record<string, unknown> | null | undefined): string {
  if (!isAddressProtocol(protocol)) return '';
  const a = normalizeAddress(protocol, raw || {});
  switch (protocol) {
    case 'siemens_s7': {
      const area = asString(a.area);
      const byte = asInt(a.byte_offset);
      if (!area || byte === undefined) return '';
      const native = asString(a.native_type);
      const size = native ? S7_TYPE_SIZE[native] : undefined;
      const bit = asInt(a.bit_offset);
      const isBool = native === 'bool' || bit !== undefined;
      if (area === 'DB') {
        const db = asInt(a.db_number);
        if (db === undefined) return '';
        if (isBool) return `DB${db}.DBX${byte}.${bit ?? '?'}`;
        if (native === 'string') {
          const len = asInt(a.string_length);
          return `DB${db}.DBB${byte}${len !== undefined ? ` STRING[${len}]` : ''}`;
        }
        if (size === 1) return `DB${db}.DBB${byte}`;
        if (size === 2) return `DB${db}.DBW${byte}`;
        if (size === 4) return `DB${db}.DBD${byte}`;
        if (size === 8) return `DB${db}.DBB${byte} (${native})`;
        return `DB${db}.${byte}`;
      }
      if (area === 'T' || area === 'C') return `${area}${byte}`;
      if (isBool) return `${area}${byte}.${bit ?? '?'}`;
      if (native === 'string') {
        const len = asInt(a.string_length);
        return `${area}B${byte}${len !== undefined ? ` STRING[${len}]` : ''}`;
      }
      if (size === 1) return `${area}B${byte}`;
      if (size === 2) return `${area}W${byte}`;
      if (size === 4) return `${area}D${byte}`;
      if (size === 8) return `${area}B${byte} (${native})`;
      return `${area}${byte}`;
    }
    case 'mitsubishi_mc': {
      const code = asString(a.device_code);
      if (!code) return '';
      const number = asInt(a.device_number);
      if (number === undefined) return '';
      const radix = asString(a.device_radix);
      const digits = radix === 'hex' ? `${number.toString(16).toUpperCase()}h` : String(number);
      const bit = asInt(a.bit_offset);
      return `${code}${digits}${bit !== undefined ? `.${bit}` : ''}`;
    }
    case 'ethernet_ip': {
      if (asString(a.address_mode) === 'cip_object') {
        const classId = asInt(a.class_id);
        const instanceId = asInt(a.instance_id);
        const attributeId = asInt(a.attribute_id);
        if (classId === undefined || instanceId === undefined || attributeId === undefined) return '';
        const parts = [`cip:${classId}/${instanceId}/${attributeId}`];
        const byteOffset = asInt(a.byte_offset);
        if (byteOffset !== undefined) parts.push(`offset ${byteOffset}`);
        const bit = asInt(a.bit_offset);
        if (bit !== undefined) parts.push(`bit ${bit}`);
        const stringLength = asInt(a.string_length);
        if (stringLength !== undefined) parts.push(`string[${stringLength}]`);
        return parts.join(' ');
      }
      const tag = asString(a.tag_path);
      if (!tag) return '';
      const arrayIndex = asInt(a.array_index);
      const base = `${tag}${arrayIndex !== undefined && !tag.endsWith(']') ? `[${arrayIndex}]` : ''}`;
      const bit = asInt(a.bit_offset);
      return bit !== undefined ? `${base} bit ${bit}` : base;
    }
    case 'omron_fins': {
      const area = asString(a.memory_area);
      const word = asInt(a.word_address);
      if (!area || word === undefined) return '';
      const bit = asInt(a.bit_offset);
      return `${area}${word}${bit !== undefined ? `.${String(bit).padStart(2, '0')}` : ''}`;
    }
    case 'beckhoff_ads': {
      const mode = asString(a.address_mode);
      if (mode === 'index_offset' || (mode !== 'symbol' && a.symbol === undefined)) {
        const group = asInt(a.index_group);
        const offset = asInt(a.index_offset);
        if (group === undefined || offset === undefined) return '';
        return `IG=${group} IO=${offset}`;
      }
      return asString(a.symbol) || '';
    }
    case 'bacnet_ip': {
      const objectType = asString(a.object_type);
      const instance = asInt(a.object_instance);
      const property = asString(a.property);
      if (!objectType || instance === undefined || !property) return '';
      const arrayIndex = asInt(a.array_index);
      return `${objectType},${instance} / ${property}${arrayIndex !== undefined ? `[${arrayIndex}]` : ''}`;
    }
    case 'sql_database':
      return asString(a.column) || '';
  }
}

export function describeAddress(protocol: ProtocolType, address: Record<string, unknown> | null | undefined): string {
  return addressSummary(protocol, address);
}

export function formatCanonicalAddress(protocol: ProtocolType, address: Record<string, unknown> | null | undefined): string {
  return addressSummary(protocol, address);
}

export function sqlNativeType(dbType: string): string {
  const cleaned = (dbType || '').trim().toLowerCase().replace(/\(.*$/, '').trim();
  if (!cleaned) return 'string';
  if (/^(bool|boolean|bit)$/.test(cleaned)) return 'bool';
  if (/^(tinyint|smallint|int2|smallserial|smallint unsigned|tinyint unsigned)$/.test(cleaned)) return 'int16';
  if (/^(integer|int|int4|serial|mediumint|integer unsigned|int unsigned)$/.test(cleaned)) return 'int32';
  if (/^(bigint|int8|bigserial|bigint unsigned)$/.test(cleaned)) return 'int64';
  if (/^(real|float4)$/.test(cleaned)) return 'float32';
  if (/^(double|double precision|float|float8|numeric|decimal|money|smallmoney)$/.test(cleaned)) return 'float64';
  return 'string';
}

function parseTypeToken(token: string, protocol: AddressProtocol): { native_type: string; string_length?: number } | null {
  let text = token.trim();
  if (text.startsWith('(') && text.endsWith(')')) text = text.slice(1, -1).trim();
  const stringMatch = /^string\s*[\[(]\s*(\d+)\s*[\])]$/i.exec(text);
  if (stringMatch) {
    const length = Number(stringMatch[1]);
    if (protocol === 'ethernet_ip' || protocol === 'bacnet_ip' || protocol === 'sql_database') return { native_type: 'string' };
    return { native_type: 'string', string_length: length };
  }
  const upper = text.toUpperCase();
  if (protocol === 'ethernet_ip') {
    const lower = text.toLowerCase();
    if ((CIP_NATIVE_TYPES as readonly string[]).includes(lower)) return { native_type: lower };
    if (upper === 'CHAR') return { native_type: 'string' };
    return null;
  }
  if (upper === 'CHAR') {
    if (protocol === 'bacnet_ip') return { native_type: 'string' };
    return { native_type: 'string', string_length: 1 };
  }
  const mapped = upper === 'STRING' ? 'string' : GENERIC_TYPE_TOKENS[upper];
  if (!mapped) return null;
  if (mapped === 'string') {
    if (protocol === 'bacnet_ip' || protocol === 'sql_database') return { native_type: 'string' };
    return { native_type: 'string' };
  }
  if (!(NATIVE_TYPES as readonly string[]).includes(mapped)) return null;
  return { native_type: mapped };
}

function finalizeQuickParse(protocol: AddressProtocol, candidate: Record<string, unknown>, text: string, explicitTypeToken?: string): QuickParseResult {
  if (explicitTypeToken) {
    const type = parseTypeToken(explicitTypeToken, protocol);
    if (!type) return { ok: false, error: `Unknown native datatype '${explicitTypeToken}'.` };
    candidate.native_type = type.native_type;
    if (type.string_length !== undefined) candidate.string_length = type.string_length;
  }
  // Textual width prefixes must agree with an explicit type (e.g. DBW cannot be REAL).
  if (protocol === 'siemens_s7' && explicitTypeToken) {
    const width = /\.DB([BWD])/i.exec(text.replace(/\s+\S+$/, ''))?.[1]?.toUpperCase();
    const native = asString(candidate.native_type);
    if (width && native) {
      const expected = native === 'string' ? 1 : S7_TYPE_SIZE[native];
      const widthBytes = width === 'B' ? 1 : width === 'W' ? 2 : 4;
      if (expected !== undefined && width !== 'B' && expected !== widthBytes) {
        return { ok: false, error: `${width === 'W' ? 'DBW' : 'DBD'} cannot be decoded as ${native} (${expected} byte${expected === 1 ? '' : 's'}).` };
      }
      if (native === 'string' && width !== 'B') {
        return { ok: false, error: 'Use DBB byte-start notation for S7 STRING values.' };
      }
    }
  }
  const checked = validateAddress(protocol, candidate);
  if (!checked.ok) return { ok: false, error: checked.errors[0]?.message || 'Invalid address.' };
  return { ok: true, address: checked.address };
}

/** Parse a pasted/typed operator address into structured address JSON. */
export function parseQuickAddress(protocol: ProtocolType, rawText: string): QuickParseResult {
  if (!isAddressProtocol(protocol)) return { ok: false, error: `Protocol '${String(protocol)}' has no quick parser.` };
  const original = (rawText || '').trim();
  if (!original) return { ok: false, error: 'Enter an address to parse.' };
  const typeSuffix = (text: string): { body: string; type?: string } => {
    const parts = text.split(/\s+/).filter(Boolean);
    if (parts.length > 1) {
      const last = parts[parts.length - 1];
      if (parseTypeToken(last, protocol)) return { body: parts.slice(0, -1).join(''), type: last };
    }
    return { body: text };
  };

  if (protocol === 'siemens_s7') {
    const { body, type } = typeSuffix(original);
    const address = body.replace(/^%/, '').trim();
    const db = /^DB(\d+)\.DB([XBWD])(\d+)(?:\.(\d+))?$/i.exec(address);
    if (db) {
      const area = 'DB';
      const dbNumber = Number(db[1]);
      const width = db[2].toUpperCase();
      const byte = Number(db[3]);
      const bit = db[4] !== undefined ? Number(db[4]) : undefined;
      const candidate: Record<string, unknown> = { area, db_number: dbNumber, byte_offset: byte };
      if (width === 'X' || bit !== undefined) {
        if (width !== 'X' || bit === undefined) return { ok: false, error: 'Use DBX<byte>.<bit> for a Boolean S7 address.' };
        candidate.native_type = 'bool';
        candidate.bit_offset = bit;
      } else if (width === 'B') candidate.native_type = 'uint8';
      else if (width === 'W') candidate.native_type = 'int16';
      else if (width === 'D') candidate.native_type = 'float32';
      return finalizeQuickParse(protocol, candidate, original, type);
    }
    const mem = /^([MIQ])([BWD])?(\d+)(?:\.(\d+))?$/i.exec(address);
    if (mem) {
      const area = mem[1].toUpperCase();
      const width = mem[2]?.toUpperCase();
      const byte = Number(mem[3]);
      const bit = mem[4] !== undefined ? Number(mem[4]) : undefined;
      if (bit !== undefined) {
        if (width) return { ok: false, error: `Use ${area}${byte}.${bit} for a bit address (no B/W/D prefix).` };
        return finalizeQuickParse(protocol, { area, byte_offset: byte, native_type: 'bool', bit_offset: bit }, original, type);
      }
      if (!width) return { ok: false, error: `Specify ${area}B, ${area}W or ${area}D, or a bit such as ${area}${byte}.0.` };
      const candidate: Record<string, unknown> = {
        area,
        byte_offset: byte,
        native_type: width === 'B' ? 'uint8' : width === 'W' ? 'int16' : 'float32',
      };
      return finalizeQuickParse(protocol, candidate, original, type);
    }
    const tc = /^([TC])(\d+)$/i.exec(address);
    if (tc) {
      const area = tc[1].toUpperCase();
      const candidate: Record<string, unknown> = { area, byte_offset: Number(tc[2]), native_type: 'uint16' };
      return finalizeQuickParse(protocol, candidate, original, type);
    }
    return { ok: false, error: 'S7 examples: DB1.DBX10.0, DB1.DBD20, M20.3, DB10.DBB20 STRING[20].' };
  }

  if (protocol === 'mitsubishi_mc') {
    const { body, type } = typeSuffix(original);
    const match = /^(ZR|D|M|X|Y|W|R)(.+)$/i.exec(body);
    if (!match) return { ok: false, error: 'Mitsubishi examples: D100, M100, X0x10, D200.3 float32.' };
    const code = match[1].toUpperCase();
    let rest = match[2];
    const dot = /^(.+?)\.(\d+)$/.exec(rest);
    let bitText: string | undefined;
    if (dot) {
      rest = dot[1];
      bitText = dot[2];
    }
    let radix: 'decimal' | 'hex';
    let number: number;
    if (/^0[xX][0-9A-Fa-f]{1,6}$/.test(rest)) {
      radix = 'hex';
      number = parseInt(rest.slice(2), 16);
    } else if (/^[0-9A-Fa-f]{1,6}[hH]$/.test(rest)) {
      radix = 'hex';
      number = parseInt(rest.slice(0, -1), 16);
    } else if (/^\d+$/.test(rest)) {
      radix = 'decimal';
      number = Number(rest);
    } else if (/^[0-9A-Fa-f]{1,6}$/.test(rest)) {
      radix = 'hex';
      number = parseInt(rest, 16);
    } else {
      return { ok: false, error: 'Enter a decimal device number, or use 0x… / …h for hexadecimal.' };
    }
    if (!Number.isInteger(number) || number < 0 || number > 0xffffff) {
      return { ok: false, error: 'Device number is outside the 3E address range.' };
    }
    const bit = bitText !== undefined ? Number(bitText) : undefined;
    const isBitDevice = MC_BIT_DEVICES.has(code);
    let native: string;
    if (type) {
      const parsedType = parseTypeToken(type, protocol);
      if (!parsedType) return { ok: false, error: `Unknown native datatype '${type}'.` };
      native = parsedType.native_type;
      if (isBitDevice && native !== 'bool') return { ok: false, error: 'A bit device requires Boolean without an additional bit offset.' };
      if (!isBitDevice && native === 'bool' && bit === undefined) {
        return { ok: false, error: 'A Boolean word device needs a bit offset, for example D100.0.' };
      }
      if (!isBitDevice && native !== 'bool' && bit !== undefined) {
        return { ok: false, error: 'A word device accepts a bit offset only for a Boolean address.' };
      }
    } else if (isBitDevice) {
      native = 'bool';
    } else if (bit !== undefined) {
      native = 'bool';
    } else {
      native = code === 'D' || code === 'R' || code === 'ZR' ? 'int16' : 'uint16';
    }
    const candidate: Record<string, unknown> = {
      device_code: code,
      device_number: number,
      device_radix: radix,
      native_type: native,
    };
    if (bit !== undefined) candidate.bit_offset = bit;
    if (type) {
      const parsedType = parseTypeToken(type, protocol);
      if (parsedType?.string_length !== undefined) candidate.string_length = parsedType.string_length;
    }
    return finalizeQuickParse(protocol, candidate, original);
  }

  if (protocol === 'ethernet_ip') {
    const cip = /^cip\s*:\s*(.+)$/i.exec(original);
    if (cip) {
      const tokens = cip[1].trim().split(/\s+/).filter(Boolean);
      const idParts = (tokens.shift() || '').split('/');
      if (idParts.length !== 3) {
        return { ok: false, error: 'CIP examples: cip:4/100/3, cip:0x04/0x64/0x03.' };
      }
      const ids = idParts.map(parseCipQuickNumber);
      if (ids.some((id) => id === undefined)) {
        return { ok: false, error: 'Enter decimal or hexadecimal CIP numbers, e.g. cip:4/100/3 or cip:0x04/0x64/0x03.' };
      }
      const candidate: Record<string, unknown> = {
        address_mode: 'cip_object',
        class_id: ids[0],
        instance_id: ids[1],
        attribute_id: ids[2],
        native_type: 'uint16',
      };
      for (const token of tokens) {
        const option = /^([A-Za-z_][A-Za-z0-9_-]*)\s*[=:]\s*(.+)$/.exec(token);
        if (option) {
          const key = option[1].toLowerCase();
          const number = parseCipQuickNumber(option[2]);
          if (number === undefined) return { ok: false, error: `Invalid CIP number '${option[2]}'.` };
          if (key === 'offset' || key === 'byte_offset' || key === 'byte-offset') candidate.byte_offset = number;
          else if (key === 'bit' || key === 'bit_offset' || key === 'bit-offset') candidate.bit_offset = number;
          else if (key === 'len' || key === 'length' || key === 'string_length' || key === 'string-length') candidate.string_length = number;
          else if (key === 'class' || key === 'class_id') candidate.class_id = number;
          else if (key === 'instance' || key === 'instance_id') candidate.instance_id = number;
          else if (key === 'attribute' || key === 'attr' || key === 'attribute_id') candidate.attribute_id = number;
          else return { ok: false, error: `Unknown CIP option '${option[1]}'.` };
          continue;
        }
        const stringMatch = /^string\s*[\[(]\s*(\d+)\s*[\])]$/i.exec(token);
        if (stringMatch) {
          candidate.native_type = 'string';
          candidate.string_length = Number(stringMatch[1]);
          continue;
        }
        const parsedType = parseTypeToken(token, protocol);
        if (parsedType) {
          candidate.native_type = parsedType.native_type;
          continue;
        }
        return { ok: false, error: `Unknown CIP modifier '${token}'.` };
      }
      return finalizeQuickParse(protocol, candidate, original);
    }
    const { body, type } = typeSuffix(original);
    const tagPath = body.trim();
    if (!tagPath) return { ok: false, error: 'Enter a Logix tag path.' };
    const candidate: Record<string, unknown> = { tag_path: tagPath, native_type: type ? '' : 'real' };
    if (type) {
      const parsedType = parseTypeToken(type, protocol);
      if (!parsedType) return { ok: false, error: `Unknown native datatype '${type}'.` };
      candidate.native_type = parsedType.native_type;
    }
    return finalizeQuickParse(protocol, candidate, original);
  }

  if (protocol === 'omron_fins') {
    const { body, type } = typeSuffix(original);
    const match = /^(CIO|EM|W|H|A|D|F)(\d+)(?:\.(\d+))?$/i.exec(body);
    if (!match) return { ok: false, error: 'FINS examples: D100, CIO10.02, H20.' };
    const area = match[1].toUpperCase();
    const word = Number(match[2]);
    const bit = match[3] !== undefined ? Number(match[3]) : undefined;
    let native: string;
    if (type) {
      const parsedType = parseTypeToken(type, protocol);
      if (!parsedType) return { ok: false, error: `Unknown native datatype '${type}'.` };
      native = parsedType.native_type;
    } else if (bit !== undefined) native = 'bool';
    else native = area === 'D' ? 'int16' : 'uint16';
    const candidate: Record<string, unknown> = { memory_area: area, word_address: word, native_type: native };
    if (bit !== undefined) candidate.bit_offset = bit;
    if (type) {
      const parsedType = parseTypeToken(type, protocol);
      if (parsedType?.string_length !== undefined) candidate.string_length = parsedType.string_length;
    }
    return finalizeQuickParse(protocol, candidate, original);
  }

  if (protocol === 'beckhoff_ads') {
    const indexWithType = /^(IG\s*[=:]?\s*\d+\s*[, ]\s*IO\s*[=:]?\s*\d+)\s+(\S+)$/i.exec(original);
    const bodyWithType = indexWithType ? { body: indexWithType[1], type: indexWithType[2] } : typeSuffix(original);
    const indexMatch = /^IG\s*[=:]?\s*(\d+)\s*[, ]\s*IO\s*[=:]?\s*(\d+)$/i.exec(bodyWithType.body);
    const colonMatch = /^(\d+)\s*:\s*(\d+)$/.exec(bodyWithType.body);
    if (indexMatch || colonMatch) {
      const group = Number((indexMatch || colonMatch)![1]);
      const offset = Number((indexMatch || colonMatch)![2]);
      let native = 'uint32';
      if (bodyWithType.type) {
        const parsed = parseTypeToken(bodyWithType.type, protocol);
        if (!parsed) return { ok: false, error: `Unknown native datatype '${bodyWithType.type}'.` };
        native = parsed.native_type;
      }
      return finalizeQuickParse(protocol, { address_mode: 'index_offset', index_group: group, index_offset: offset, native_type: native }, original);
    }
    const symbol = bodyWithType.body.trim();
    let native = 'float32';
    if (bodyWithType.type) {
      const parsed = parseTypeToken(bodyWithType.type, protocol);
      if (!parsed) return { ok: false, error: `Unknown native datatype '${bodyWithType.type}'.` };
      native = parsed.native_type;
    }
    return finalizeQuickParse(protocol, { address_mode: 'symbol', symbol, native_type: native }, original);
  }

  if (protocol === 'bacnet_ip') {
    const match = /^([a-z][a-z0-9-]*)\s*,\s*(\d+)\s*(?:\/\s*([a-z][a-z0-9-]*))?(?:\s*\[\s*(\d+)\s*\])?(?:\s+(\S+))?$/i.exec(original);
    if (!match) return { ok: false, error: 'BACnet example: analog-input,1 / present-value.' };
    const objectType = match[1].toLowerCase();
    const objectInstance = Number(match[2]);
    const property = (match[3] || (objectType === 'device' ? 'object-name' : 'present-value')).toLowerCase();
    const arrayIndex = match[4] !== undefined ? Number(match[4]) : undefined;
    const candidate: Record<string, unknown> = {
      object_type: objectType,
      object_instance: objectInstance,
      property,
    };
    if (arrayIndex !== undefined) candidate.array_index = arrayIndex;
    if (match[5]) {
      const parsed = parseTypeToken(match[5], protocol);
      if (!parsed) return { ok: false, error: `Unknown native datatype '${match[5]}'.` };
      candidate.native_type = parsed.native_type;
    }
    return finalizeQuickParse(protocol, candidate, original);
  }

  if (protocol === 'sql_database') {
    const { body, type } = typeSuffix(original);
    let native = 'string';
    if (type) {
      const parsed = parseTypeToken(type, protocol);
      if (!parsed) return { ok: false, error: `Unknown native datatype '${type}'.` };
      native = parsed.native_type;
    }
    return finalizeQuickParse(protocol, { column: body.trim(), native_type: native }, original);
  }

  return { ok: false, error: 'Unsupported protocol.' };
}

function validTypeForBrowse(protocol: AddressProtocol, candidate: unknown): string | undefined {
  if (typeof candidate !== 'string') return undefined;
  const lower = candidate.trim().toLowerCase();
  return NATIVE_TYPES_BY_PROTOCOL[protocol].includes(lower) ? lower : undefined;
}

function cipObjectFromBrowseItem(item: AddressBrowseItem): Record<string, unknown> | null {
  if (!isPlainObject(item)) return null;
  const nested = isPlainObject(item.address) ? item.address : {};
  const source: Record<string, unknown> = { ...item, ...nested };
  if (
    source.class_id === undefined
    || source.instance_id === undefined
    || source.attribute_id === undefined
  ) {
    return null;
  }
  if (source.address_mode !== undefined && source.address_mode !== 'cip_object') return null;
  const candidate: Record<string, unknown> = {
    address_mode: 'cip_object',
    class_id: source.class_id,
    instance_id: source.instance_id,
    attribute_id: source.attribute_id,
    native_type: validTypeForBrowse('ethernet_ip', source.native_type) || 'uint16',
  };
  if (typeof source.byte_offset === 'number' && Number.isInteger(source.byte_offset)) candidate.byte_offset = source.byte_offset;
  if (typeof source.bit_offset === 'number' && Number.isInteger(source.bit_offset)) candidate.bit_offset = source.bit_offset;
  if (typeof source.string_length === 'number' && Number.isInteger(source.string_length)) candidate.string_length = source.string_length;
  return candidate;
}

/** Map one browse result item to a structured address; null when the item is not usable. */
export function browseItemToAddress(protocol: ProtocolType, item: AddressBrowseItem): Record<string, unknown> | null {
  if (!isAddressProtocol(protocol) || !isPlainObject(item)) return null;
  if (isPlainObject(item.address)) {
    const checked = validateAddress(protocol, item.address);
    if (checked.ok) return checked.address;
  }
  let candidate: Record<string, unknown> | null = null;
  if (protocol === 'ethernet_ip') {
    const cip = cipObjectFromBrowseItem(item);
    if (cip) {
      candidate = cip;
    } else {
      const tag = asString(item.tag_path) || asString(item.tag) || asString(item.name);
      if (tag) {
        candidate = { tag_path: tag, native_type: validTypeForBrowse(protocol, item.native_type) || 'real' };
      }
    }
  } else if (protocol === 'beckhoff_ads') {
    const symbol = asString(item.symbol) || asString(item.name);
    if (symbol) {
      candidate = { address_mode: 'symbol', symbol, native_type: validTypeForBrowse(protocol, item.native_type) || 'float32' };
    }
  } else if (protocol === 'bacnet_ip') {
    const objectType = asString(item.object_type);
    const instance = item.object_instance;
    const property = asString(item.property) || 'present-value';
    if (objectType && typeof instance === 'number') {
      candidate = { object_type: objectType, object_instance: instance, property };
      const native = validTypeForBrowse(protocol, item.native_type);
      if (native) candidate.native_type = native;
      if (typeof item.array_index === 'number') candidate.array_index = item.array_index;
    }
  } else if (protocol === 'sql_database') {
    const rawColumn = asString(item.column) || asString(item.column_name) || asString(item.name);
    const column = rawColumn && rawColumn.includes('.') ? rawColumn.split('.').pop() || '' : rawColumn;
    if (column) {
      const native = validTypeForBrowse(protocol, item.native_type)
        || sqlNativeType(asString(item.data_type) || asString(item.type) || '');
      candidate = { column, native_type: native };
    }
  }
  if (!candidate) return null;
  const checked = validateAddress(protocol, candidate);
  return checked.ok ? checked.address : null;
}

export function browseItemLabel(protocol: ProtocolType, item: AddressBrowseItem): string {
  if (!isPlainObject(item)) return '';
  const text = (value: unknown, fallback = '') => (typeof value === 'string' && value ? value : fallback);
  if (protocol === 'ethernet_ip') {
    if (cipObjectFromBrowseItem(item)) return text(item.label) || text(item.name) || text(item.tag_path) || text(item.tag);
    return text(item.tag_path) || text(item.tag) || text(item.name) || text(item.label);
  }
  if (protocol === 'beckhoff_ads') return text(item.symbol) || text(item.name) || text(item.label);
  if (protocol === 'bacnet_ip') {
    return text(item.label) || text(item.object_identifier)
      || (item.object_type && item.object_instance !== undefined ? `${String(item.object_type)},${String(item.object_instance)}` : '')
      || text(item.name);
  }
  if (protocol === 'sql_database') return text(item.name) || text(item.column) || text(item.column_name);
  return text(item.label) || text(item.name) || '';
}

export function browseItemDetail(protocol: ProtocolType, item: AddressBrowseItem): string {
  if (!isPlainObject(item)) return '';
  const bits: string[] = [];
  if (protocol === 'ethernet_ip') {
    const cip = cipObjectFromBrowseItem(item);
    if (cip) {
      const summary = addressSummary('ethernet_ip', cip);
      if (summary) bits.push(summary);
      const native = asString(cip.native_type);
      if (native) bits.push(native);
    } else if (typeof item.native_type === 'string' && item.native_type) {
      bits.push(item.native_type);
    }
  }
  if (protocol === 'beckhoff_ads') {
    if (typeof item.native_type === 'string' && item.native_type) bits.push(item.native_type);
    if (typeof item.size === 'number') bits.push(`${item.size} B`);
  }
  if (protocol === 'bacnet_ip') {
    if (typeof item.property === 'string' && item.property) bits.push(item.property);
    if (typeof item.native_type === 'string' && item.native_type) bits.push(item.native_type);
  }
  if (protocol === 'sql_database') {
    const type = asString(item.data_type) || asString(item.type);
    if (type) bits.push(`${type} → ${sqlNativeType(type)}`);
  }
  return bits.join(' · ');
}
