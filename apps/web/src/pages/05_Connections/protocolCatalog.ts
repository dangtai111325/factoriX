import { PROTOCOL_LABEL, type ConnectorType } from '../../lib/protocols';
import type { ProtocolType, StoredProtocol } from '../../types';

/** Flat, alphabetical protocol choices. Driver categories remain in the API contract, not the picker UI. */
export const ALL_PROTOCOLS: ProtocolType[] = [
  'bacnet_ip', 'beckhoff_ads', 'ethernet_ip', 'http', 'mitsubishi_mc', 'modbus',
  'mqtt', 'omron_fins', 'opcua', 'siemens_s7', 'sql_database', 'websocket',
];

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

export function matchesProtocolSearch(protocol: ProtocolType, query: string, connector?: ConnectorType): boolean {
  const words = searchWords([protocol, PROTOCOL_LABEL[protocol], SEARCH_TERMS[protocol], connector?.label, connector?.transport].filter(Boolean).join(' '));
  return searchWords(query).every((term) => words.some((word) => term.length < 3 ? word === term : word.startsWith(term)));
}
