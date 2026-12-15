import { PROTOCOL_LABEL, type ConnectorType } from '../../lib/protocols';
import type { ProtocolType, StoredProtocol } from '../../types';

export type ProtocolCategory = ConnectorType['category'];

export interface ProtocolGroup {
  category: ProtocolCategory;
  title: string;
  protocols: ProtocolType[];
}

/** Domain grouping of the 12 protocols (protocol.md §12.2). Capabilities/transport come from the backend catalog. */
export const PROTOCOL_GROUPS: ProtocolGroup[] = [
  {
    category: 'industrial_plc',
    title: 'Industrial PLC',
    protocols: ['modbus', 'siemens_s7', 'mitsubishi_mc', 'ethernet_ip', 'omron_fins', 'beckhoff_ads'],
  },
  {
    category: 'automation_bms',
    title: 'Industrial / Building Automation',
    protocols: ['opcua', 'bacnet_ip'],
  },
  {
    category: 'messaging_iot',
    title: 'Messaging / IoT',
    protocols: ['mqtt', 'websocket'],
  },
  {
    category: 'web_api',
    title: 'Web / API',
    protocols: ['http'],
  },
  {
    category: 'database',
    title: 'Database',
    protocols: ['sql_database'],
  },
];

export const ALL_PROTOCOLS: ProtocolType[] = PROTOCOL_GROUPS.flatMap((group) => group.protocols);

/** Stored protocol key from the connector catalog → the console ProtocolType. */
export function connectorProtocolKey(protocol: StoredProtocol): ProtocolType {
  return protocol === 'modbus_tcp' ? 'modbus' : protocol;
}

export function connectorMap(types: ConnectorType[]): Map<ProtocolType, ConnectorType> {
  const map = new Map<ProtocolType, ConnectorType>();
  types.forEach((item) => map.set(connectorProtocolKey(item.protocol), item));
  return map;
}

/** Polling or subscription source, from the backend's default Job mode and capabilities. */
export function connectorModeLabel(connector: ConnectorType): string {
  if (connector.default_job_mode === 'SUBSCRIBE') return 'Subscription';
  if (!connector.capabilities.can_poll && connector.capabilities.can_subscribe) return 'Subscription';
  return 'Polling';
}

/** Capabilities the backend says this protocol has (no frontend-only capability truth). */
export function connectorCapabilityLabels(connector: ConnectorType): string[] {
  const caps = connector.capabilities;
  const labels: string[] = [];
  if (caps.can_batch_read) labels.push('Batch read');
  if (caps.can_browse) labels.push(connector.protocol === 'sql_database' ? 'Schema browse' : 'Browse');
  if (caps.can_query_preview) labels.push('Query preview');
  if (caps.can_discover) labels.push('Discover');
  if (caps.can_write) labels.push('Write');
  return labels;
}

const SEARCH_TERMS: Record<ProtocolType, string> = {
  modbus: 'plc modbus tcp register coils',
  siemens_s7: 'plc siemens s7-300 s7-1200 s7-1500 snap7 iso-on-tcp',
  mitsubishi_mc: 'plc mitsubishi melsec slmp mc 3e gx works',
  ethernet_ip: 'plc rockwell allen bradley ab logix controllogix compactlogix cip eip',
  omron_fins: 'plc omron fins cj cs nj nx',
  beckhoff_ads: 'plc beckhoff twincat ads ams',
  opcua: 'opc ua unified architecture scada automation',
  bacnet_ip: 'bms hvac building automation bacnet udp',
  mqtt: 'mqtt broker telemetry messaging iot pub sub',
  websocket: 'websocket ws wss stream messaging',
  http: 'http https rest api json web',
  sql_database: 'sql database postgres postgresql mysql mariadb mssql sql server rdbms',
};

const searchWords = (value: string) => value.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);

export function categoryOfProtocol(protocol: ProtocolType): ProtocolGroup | undefined {
  return PROTOCOL_GROUPS.find((group) => group.protocols.includes(protocol));
}

export function matchesProtocolSearch(protocol: ProtocolType, query: string, connector?: ConnectorType): boolean {
  const words = searchWords([protocol, PROTOCOL_LABEL[protocol], SEARCH_TERMS[protocol], connector?.label, connector?.transport].filter(Boolean).join(' '));
  return searchWords(query).every((term) => words.some((word) => term.length < 3 ? word === term : word.startsWith(term)));
}
