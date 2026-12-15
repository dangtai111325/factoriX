/**
 * Pure form values, client-side validation (immediate feedback only; the server is authoritative)
 * and config serialization for the seven structured protocols. Values are kept as strings while
 * editing and converted to the exact backend Pydantic schema on save.
 */
import type { StructuredProtocol } from '../../../types';

export type NewProtocolValues = Record<string, string>;
export type NewProtocolConfig = Record<string, unknown>;
export type NewProtocolErrors = Record<string, string>;

const S7_FAMILIES = ['S7-1200', 'S7-1500', 'S7-300', 'S7-400'] as const;
const S7_CONNECTION_TYPES = ['PG', 'OP', 'S7_BASIC'] as const;
const MC_SERIES = ['Q', 'L', 'iQ-F', 'iQ-L', 'iQ-R'] as const;
const FINS_EQUIPMENT = ['CP', 'CJ', 'CS', 'NJ', 'NX'] as const;
const BACNET_APDU = ['50', '128', '206', '480', '1024', '1476'] as const;
const SQL_ENGINES = ['postgresql', 'mysql', 'mariadb', 'sqlserver'] as const;
const SQL_TLS = ['verify_full', 'disable'] as const;
const AMS_PATTERN = /^[0-9]{1,3}(\.[0-9]{1,3}){5}$/;
const DADR_PATTERN = /^(?:[0-9A-Fa-f]{2}){1,6}$/;
const EIP_ROUTE_PATTERN = /^1,[0-9]{1,2}$/;
const IPV4_PATTERN = /^(?:\d{1,3}\.){3}\d{1,3}$/;

export const SQL_DEFAULT_PORTS: Record<string, number> = {
  postgresql: 5432,
  mysql: 3306,
  mariadb: 3306,
  sqlserver: 1433,
};

function defaultsFor(protocol: StructuredProtocol): NewProtocolValues {
  switch (protocol) {
    case 'siemens_s7':
      return {
        host: '',
        port: '102',
        plc_family: 'S7-1200',
        rack: '0',
        slot: '1',
        timeout_ms: '3000',
        retries: '1',
        connection_type: 'PG',
        pdu_size: '',
        local_tsap: '',
        remote_tsap: '',
      };
    case 'mitsubishi_mc':
      return {
        host: '',
        port: '5007',
        transport: 'tcp',
        frame: '3E',
        encoding: 'binary',
        plc_series: 'Q',
        network_no: '0',
        pc_no: '255',
        module_io: '1023',
        station_no: '0',
        timeout_ms: '3000',
        retries: '1',
      };
    case 'ethernet_ip':
      return {
        host: '',
        port: '44818',
        target_profile: 'logix',
        mode: 'explicit',
        route_path: '',
        cpu_slot: '',
        max_packet_bytes: '500',
        timeout_ms: '3000',
        retries: '1',
      };
    case 'omron_fins':
      return {
        host: '',
        port: '9600',
        transport: 'tcp',
        equipment_type: 'CP',
        local_node: '',
        target_node: '',
        network_no: '0',
        unit_no: '0',
        max_packet_bytes: '64',
        timeout_ms: '3000',
        retries: '1',
      };
    case 'beckhoff_ads':
      return {
        host: '',
        port: '48898',
        source_ams_net_id: '',
        target_ams_net_id: '',
        source_ads_port: '',
        target_ads_port: '851',
        timeout_ms: '3000',
        retries: '1',
      };
    case 'bacnet_ip':
      return {
        host: '',
        port: '47808',
        local_bind_ip: '',
        local_device_instance: '',
        target_device_instance: '',
        dnet: '0',
        dadr: '',
        max_apdu: '480',
        timeout_ms: '3000',
        retries: '1',
      };
    case 'sql_database':
      return {
        host: '',
        engine: 'postgresql',
        port: '',
        database: '',
        schema_name: '',
        username: '',
        tls_mode: 'verify_full',
        connect_timeout_ms: '5000',
        query_timeout_ms: '5000',
        pool_size: '2',
      };
    default:
      throw new Error(`Unsupported structured protocol: ${protocol}`);
  }
}

export function defaultNewProtocolValues(protocol: StructuredProtocol): NewProtocolValues {
  return { ...defaultsFor(protocol) };
}

/** Fill a form state from a stored/returned connection config without leaking unknown keys. */
export function loadNewProtocolValues(
  protocol: StructuredProtocol,
  config: Record<string, unknown> | null | undefined,
): NewProtocolValues {
  const values = defaultNewProtocolValues(protocol);
  if (!config) return values;
  Object.keys(values).forEach((key) => {
    const raw = config[key];
    if (raw === null || raw === undefined) values[key] = '';
    else if (typeof raw === 'string' || typeof raw === 'number' || typeof raw === 'boolean') values[key] = String(raw);
  });
  // SQL has no port default stored in old configs: show blank so the engine default is used.
  if (protocol === 'sql_database' && (config.port === null || config.port === undefined)) values.port = '';
  return values;
}

function trimmed(values: NewProtocolValues, key: string): string {
  return (values[key] ?? '').trim();
}

function parseInteger(raw: string): number | null {
  const text = raw.trim();
  if (!/^-?\d+$/.test(text)) return null;
  const value = Number(text);
  return Number.isSafeInteger(value) ? value : null;
}

function checkInt(
  errors: NewProtocolErrors,
  values: NewProtocolValues,
  key: string,
  label: string,
  min: number,
  max: number,
  message?: string,
): number | null {
  const raw = trimmed(values, key);
  const value = parseInteger(raw);
  if (value === null || value < min || value > max) {
    errors[key] = message || `${label} must be between ${min} and ${max}.`;
    return null;
  }
  return value;
}

function checkOptionalInt(
  errors: NewProtocolErrors,
  values: NewProtocolValues,
  key: string,
  label: string,
  min: number,
  max: number,
): number | null | undefined {
  if (!trimmed(values, key)) return undefined;
  return checkInt(errors, values, key, label, min, max);
}

function validateHost(errors: NewProtocolErrors, values: NewProtocolValues): void {
  const host = trimmed(values, 'host');
  if (!host) {
    errors.host = 'Host is required.';
    return;
  }
  if (host.length > 253) {
    errors.host = 'Host must be at most 253 characters.';
    return;
  }
  if (host.includes('://') || host.includes('/') || /\s/.test(host) || !/^[A-Za-z0-9:.\-\[\]]+$/.test(host)) {
    errors.host = 'Enter a host name or IP address, not a URL.';
  }
}

function validateTimeout(errors: NewProtocolErrors, values: NewProtocolValues): void {
  if (!trimmed(values, 'timeout_ms')) {
    errors.timeout_ms = 'Timeout is required.';
    return;
  }
  checkInt(errors, values, 'timeout_ms', 'Timeout', 200, 30000, 'Timeout must be 200–30000 ms.');
}

function validateRetries(errors: NewProtocolErrors, values: NewProtocolValues): void {
  if (!trimmed(values, 'retries')) {
    errors.retries = 'Retries must be between 0 and 5.';
    return;
  }
  checkInt(errors, values, 'retries', 'Retries', 0, 5);
}

function validatePort(errors: NewProtocolErrors, values: NewProtocolValues): number | null {
  if (!trimmed(values, 'port')) {
    errors.port = 'Port is required.';
    return null;
  }
  return checkInt(errors, values, 'port', 'Port', 1, 65535, 'Port must be between 1 and 65535.');
}

function validatePlcCommon(errors: NewProtocolErrors, values: NewProtocolValues): void {
  validateHost(errors, values);
  validatePort(errors, values);
  validateTimeout(errors, values);
  validateRetries(errors, values);
}

function parseAmsNetId(raw: string): number[] | null {
  if (!AMS_PATTERN.test(raw)) return null;
  const parts = raw.split('.').map((part) => Number(part));
  if (parts.some((part) => part < 0 || part > 255) || !parts.some((part) => part > 0)) return null;
  return parts;
}

/** validate the protocol config; keys match the field names in the forms. */
export function validateNewProtocolValues(protocol: StructuredProtocol, values: NewProtocolValues): NewProtocolErrors {
  const errors: NewProtocolErrors = {};
  if (protocol !== 'sql_database') validatePlcCommon(errors, values);

  switch (protocol) {
    case 'siemens_s7': {
      const family = trimmed(values, 'plc_family');
      if (!S7_FAMILIES.includes(family as (typeof S7_FAMILIES)[number])) errors.plc_family = 'Choose a PLC family.';
      const rack = checkInt(errors, values, 'rack', 'Rack', 0, 7);
      const slot = checkInt(errors, values, 'slot', 'Slot', 0, 31);
      const connectionType = trimmed(values, 'connection_type');
      if (!S7_CONNECTION_TYPES.includes(connectionType as (typeof S7_CONNECTION_TYPES)[number])) {
        errors.connection_type = 'Choose a connection type.';
      }
      checkOptionalInt(errors, values, 'pdu_size', 'PDU size', 240, 960);
      checkOptionalInt(errors, values, 'local_tsap', 'Local TSAP', 0, 65535);
      const remote = checkOptionalInt(errors, values, 'remote_tsap', 'Remote TSAP', 0, 65535);
      if (remote !== undefined && remote !== null && !errors.connection_type && rack !== null && slot !== null) {
        const code = { PG: 1, OP: 2, S7_BASIC: 3 }[connectionType as 'PG' | 'OP' | 'S7_BASIC'] << 8;
        const expected = code | (rack << 5) | slot;
        if (remote !== expected) {
          errors.remote_tsap = `Classic S7 derives the remote TSAP from connection type, rack and slot (${expected} here). Leave it empty or use ${expected}.`;
        }
      }
      break;
    }
    case 'mitsubishi_mc': {
      if (!['tcp', 'udp'].includes(trimmed(values, 'transport') || 'tcp')) errors.transport = 'Choose TCP or UDP.';
      if (!['3E', '4E'].includes(trimmed(values, 'frame') || '3E')) errors.frame = 'Choose 3E or 4E.';
      if (!['binary', 'ascii'].includes(trimmed(values, 'encoding') || 'binary')) errors.encoding = 'Choose Binary or ASCII.';
      const series = trimmed(values, 'plc_series');
      if (!MC_SERIES.includes(series as (typeof MC_SERIES)[number])) errors.plc_series = 'Choose a PLC series.';
      checkInt(errors, values, 'network_no', 'Network number', 0, 239);
      checkInt(errors, values, 'pc_no', 'PC number', 0, 255);
      checkInt(errors, values, 'module_io', 'Module I/O number', 0, 65535);
      checkInt(errors, values, 'station_no', 'Station number', 0, 31);
      break;
    }
    case 'ethernet_ip': {
      if (!['logix', 'generic_cip'].includes(trimmed(values, 'target_profile') || 'logix')) errors.target_profile = 'Choose Logix or Generic CIP.';
      checkInt(errors, values, 'max_packet_bytes', 'Max packet bytes', 64, 4000);
      const route = trimmed(values, 'route_path');
      let routeSlot: number | null = null;
      if (route) {
        if (!EIP_ROUTE_PATTERN.test(route)) {
          errors.route_path = 'Enter a route path such as 1,0 (port 1, slot 0–16).';
        } else {
          const slot = Number(route.split(',')[1]);
          if (slot > 16) errors.route_path = 'CPU slot in the route must be 0–16.';
          else routeSlot = slot;
        }
      }
      const cpuSlot = checkOptionalInt(errors, values, 'cpu_slot', 'CPU slot', 0, 16);
      if (
        routeSlot !== null &&
        cpuSlot !== undefined &&
        cpuSlot !== null &&
        cpuSlot !== routeSlot &&
        !errors.route_path
      ) {
        errors.route_path = `Route path and CPU slot must agree (route slot ${routeSlot}, CPU slot ${cpuSlot}).`;
      }
      break;
    }
    case 'omron_fins': {
      if (!['tcp', 'udp'].includes(trimmed(values, 'transport') || 'tcp')) errors.transport = 'Choose TCP or UDP.';
      const equipment = trimmed(values, 'equipment_type');
      if (!FINS_EQUIPMENT.includes(equipment as (typeof FINS_EQUIPMENT)[number])) errors.equipment_type = 'Choose an equipment type.';
      checkOptionalInt(errors, values, 'local_node', 'Local FINS node', 0, 254);
      checkOptionalInt(errors, values, 'target_node', 'Target FINS node', 0, 254);
      checkInt(errors, values, 'network_no', 'Network number', 0, 127);
      checkInt(errors, values, 'unit_no', 'Unit number', 0, 255);
      checkInt(errors, values, 'max_packet_bytes', 'Max packet bytes', 16, 998);
      break;
    }
    case 'beckhoff_ads': {
      const source = trimmed(values, 'source_ams_net_id');
      const target = trimmed(values, 'target_ams_net_id');
      const sourceParts = parseAmsNetId(source);
      const targetParts = parseAmsNetId(target);
      if (!sourceParts) errors.source_ams_net_id = 'Enter a nonzero AMS Net ID of six octets (0–255).';
      if (!targetParts) errors.target_ams_net_id = 'Enter a nonzero AMS Net ID of six octets (0–255).';
      if (sourceParts && targetParts && sourceParts.join('.') === targetParts.join('.')) {
        errors.target_ams_net_id = 'Source and target AMS Net IDs must differ.';
      }
      if (!trimmed(values, 'target_ads_port')) errors.target_ads_port = 'Target ADS port is required.';
      else checkInt(errors, values, 'target_ads_port', 'Target ADS port', 1, 65535);
      checkOptionalInt(errors, values, 'source_ads_port', 'Source ADS port', 1, 65535);
      break;
    }
    case 'bacnet_ip': {
      if (!trimmed(values, 'local_device_instance')) {
        errors.local_device_instance = 'Local Device Instance is required.';
      } else {
        checkInt(errors, values, 'local_device_instance', 'Local Device Instance', 0, 4194302);
      }
      checkOptionalInt(errors, values, 'target_device_instance', 'Target Device Instance', 0, 4194302);
      const bindIp = trimmed(values, 'local_bind_ip');
      if (bindIp) {
        const octetsValid = IPV4_PATTERN.test(bindIp) && bindIp.split('.').every((part) => Number(part) >= 0 && Number(part) <= 255);
        if (!octetsValid) errors.local_bind_ip = 'Enter an IPv4 address such as 192.168.10.10, or leave it empty for automatic.';
      }
      const dnet = checkInt(errors, values, 'dnet', 'Target Device Network (DNET)', 0, 65534);
      const dadr = trimmed(values, 'dadr');
      if (dadr && !DADR_PATTERN.test(dadr)) {
        errors.dadr = 'Enter 1–6 octets as hex digits (for example 01020304), or leave empty for a direct device.';
      }
      if (dnet !== null && !errors.dadr && (dnet > 0) !== Boolean(dadr)) {
        errors.dadr = 'A downstream BACnet device requires both DNET and DADR; for a direct device use DNET 0 and leave DADR empty.';
      }
      const apdu = trimmed(values, 'max_apdu');
      if (!BACNET_APDU.includes(apdu as (typeof BACNET_APDU)[number])) errors.max_apdu = 'Choose a supported Max APDU size.';
      break;
    }
    case 'sql_database': {
      const engine = trimmed(values, 'engine');
      if (!SQL_ENGINES.includes(engine as (typeof SQL_ENGINES)[number])) errors.engine = 'Choose a database engine.';
      const portRaw = trimmed(values, 'port');
      if (portRaw) checkInt(errors, values, 'port', 'Port', 1, 65535, 'Port must be between 1 and 65535.');
      if (!trimmed(values, 'database')) errors.database = 'Database is required.';
      else if (trimmed(values, 'database').length > 128) errors.database = 'Database must be at most 128 characters.';
      if (trimmed(values, 'schema_name').length > 128) errors.schema_name = 'Schema must be at most 128 characters.';
      if (!trimmed(values, 'username')) errors.username = 'Username is required.';
      else if (trimmed(values, 'username').length > 128) errors.username = 'Username must be at most 128 characters.';
      const tlsMode = trimmed(values, 'tls_mode');
      if (!SQL_TLS.includes(tlsMode as (typeof SQL_TLS)[number])) errors.tls_mode = 'Choose a TLS mode.';
      checkInt(errors, values, 'connect_timeout_ms', 'Connect timeout', 200, 30000, 'Connect timeout must be 200–30000 ms.');
      checkInt(errors, values, 'query_timeout_ms', 'Query timeout', 200, 30000, 'Query timeout must be 200–30000 ms.');
      checkInt(errors, values, 'pool_size', 'Pool size', 1, 4);
      break;
    }
  }
  return errors;
}

function numberValue(values: NewProtocolValues, key: string, fallback: number): number {
  const parsed = parseInteger(trimmed(values, key));
  return parsed === null ? fallback : parsed;
}

function optionalNumber(values: NewProtocolValues, key: string): number | undefined {
  const raw = trimmed(values, key);
  if (!raw) return undefined;
  const parsed = parseInteger(raw);
  return parsed === null ? undefined : parsed;
}

function normalizeAmsNetId(raw: string): string {
  const parts = parseAmsNetId(raw.trim());
  return parts ? parts.join('.') : raw.trim();
}

/** Serialize a structured protocol form into the exact Pydantic config schema (no UI-only keys). */
export function buildNewProtocolConfig(
  protocol: StructuredProtocol,
  values: NewProtocolValues,
  base: Record<string, unknown> = {},
): NewProtocolConfig {
  switch (protocol) {
    case 'siemens_s7': {
      const config: NewProtocolConfig = {
        host: trimmed(values, 'host'),
        port: numberValue(values, 'port', 102),
        plc_family: trimmed(values, 'plc_family'),
        rack: numberValue(values, 'rack', 0),
        slot: numberValue(values, 'slot', 1),
        connection_type: trimmed(values, 'connection_type') || 'PG',
        timeout_ms: numberValue(values, 'timeout_ms', 3000),
        retries: numberValue(values, 'retries', 1),
      };
      const pduSize = optionalNumber(values, 'pdu_size');
      if (pduSize !== undefined) config.pdu_size = pduSize;
      const localTsap = optionalNumber(values, 'local_tsap');
      if (localTsap !== undefined) config.local_tsap = localTsap;
      const remoteTsap = optionalNumber(values, 'remote_tsap');
      if (remoteTsap !== undefined) config.remote_tsap = remoteTsap;
      return config;
    }
    case 'mitsubishi_mc':
      return {
        host: trimmed(values, 'host'),
        port: numberValue(values, 'port', 5007),
        transport: trimmed(values, 'transport') || 'tcp',
        frame: trimmed(values, 'frame') || '3E',
        encoding: trimmed(values, 'encoding') || 'binary',
        plc_series: trimmed(values, 'plc_series'),
        network_no: numberValue(values, 'network_no', 0),
        pc_no: numberValue(values, 'pc_no', 255),
        module_io: numberValue(values, 'module_io', 1023),
        station_no: numberValue(values, 'station_no', 0),
        timeout_ms: numberValue(values, 'timeout_ms', 3000),
        retries: numberValue(values, 'retries', 1),
      };
    case 'ethernet_ip': {
      const config: NewProtocolConfig = {
        host: trimmed(values, 'host'),
        port: numberValue(values, 'port', 44818),
        target_profile: trimmed(values, 'target_profile') || 'logix',
        mode: trimmed(values, 'mode') || 'explicit',
        max_packet_bytes: numberValue(values, 'max_packet_bytes', 500),
        timeout_ms: numberValue(values, 'timeout_ms', 3000),
        retries: numberValue(values, 'retries', 1),
      };
      const routePath = trimmed(values, 'route_path');
      if (routePath) config.route_path = routePath;
      const cpuSlot = optionalNumber(values, 'cpu_slot');
      if (cpuSlot !== undefined) config.cpu_slot = cpuSlot;
      return config;
    }
    case 'omron_fins': {
      const config: NewProtocolConfig = {
        host: trimmed(values, 'host'),
        port: numberValue(values, 'port', 9600),
        transport: trimmed(values, 'transport') || 'tcp',
        equipment_type: trimmed(values, 'equipment_type'),
        network_no: numberValue(values, 'network_no', 0),
        unit_no: numberValue(values, 'unit_no', 0),
        max_packet_bytes: numberValue(values, 'max_packet_bytes', 64),
        timeout_ms: numberValue(values, 'timeout_ms', 3000),
        retries: numberValue(values, 'retries', 1),
      };
      const localNode = optionalNumber(values, 'local_node');
      if (localNode !== undefined) config.local_node = localNode;
      const targetNode = optionalNumber(values, 'target_node');
      if (targetNode !== undefined) config.target_node = targetNode;
      return config;
    }
    case 'beckhoff_ads': {
      const config: NewProtocolConfig = {
        host: trimmed(values, 'host'),
        port: numberValue(values, 'port', 48898),
        source_ams_net_id: normalizeAmsNetId(trimmed(values, 'source_ams_net_id')),
        target_ams_net_id: normalizeAmsNetId(trimmed(values, 'target_ams_net_id')),
        target_ads_port: numberValue(values, 'target_ads_port', 851),
        timeout_ms: numberValue(values, 'timeout_ms', 3000),
        retries: numberValue(values, 'retries', 1),
      };
      const sourcePort = optionalNumber(values, 'source_ads_port');
      if (sourcePort !== undefined) config.source_ads_port = sourcePort;
      return config;
    }
    case 'bacnet_ip': {
      const config: NewProtocolConfig = {
        host: trimmed(values, 'host'),
        port: numberValue(values, 'port', 47808),
        local_device_instance: numberValue(values, 'local_device_instance', 0),
        dnet: numberValue(values, 'dnet', 0),
        max_apdu: numberValue(values, 'max_apdu', 480),
        timeout_ms: numberValue(values, 'timeout_ms', 3000),
        retries: numberValue(values, 'retries', 1),
      };
      const bindIp = trimmed(values, 'local_bind_ip');
      if (bindIp) config.local_bind_ip = bindIp;
      const targetDevice = optionalNumber(values, 'target_device_instance');
      if (targetDevice !== undefined) config.target_device_instance = targetDevice;
      const dadr = trimmed(values, 'dadr');
      if (dadr) config.dadr = dadr.toUpperCase();
      return config;
    }
    case 'sql_database': {
      const config: NewProtocolConfig = {
        engine: trimmed(values, 'engine'),
        host: trimmed(values, 'host'),
        database: trimmed(values, 'database'),
        username: trimmed(values, 'username'),
        tls_mode: trimmed(values, 'tls_mode') || 'verify_full',
        connect_timeout_ms: numberValue(values, 'connect_timeout_ms', 5000),
        query_timeout_ms: numberValue(values, 'query_timeout_ms', 5000),
        pool_size: numberValue(values, 'pool_size', 2),
      };
      const port = optionalNumber(values, 'port');
      if (port !== undefined) config.port = port;
      const schemaName = trimmed(values, 'schema_name');
      if (schemaName) config.schema_name = schemaName;
      // The CA reference is server-managed (not editable here); keep an existing stored value.
      if (typeof base.ca_secret_ref === 'string' && base.ca_secret_ref) config.ca_secret_ref = base.ca_secret_ref;
      return config;
    }
    default:
      throw new Error(`Unsupported structured protocol: ${protocol}`);
  }
}
