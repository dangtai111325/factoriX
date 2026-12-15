import { useEffect, useState } from 'react';
import { api } from '../api/client';
import { JobMode, ProtocolType, StoredProtocol, StructuredProtocol } from '../types';

export const STRUCTURED_PROTOCOLS: readonly StructuredProtocol[] = [
  'siemens_s7', 'mitsubishi_mc', 'ethernet_ip', 'omron_fins', 'beckhoff_ads', 'bacnet_ip', 'sql_database',
];

/** Stable display names for saved connections, including when catalog fetch is not available. */
export const PROTOCOL_LABEL: Record<ProtocolType, string> = {
  mqtt: 'MQTT',
  modbus: 'Modbus TCP',
  opcua: 'OPC UA',
  http: 'HTTP',
  websocket: 'WebSocket',
  siemens_s7: 'Siemens S7',
  mitsubishi_mc: 'Mitsubishi MC / SLMP',
  ethernet_ip: 'EtherNet/IP (CIP)',
  omron_fins: 'Omron FINS',
  beckhoff_ads: 'Beckhoff ADS / AMS',
  bacnet_ip: 'BACnet/IP',
  sql_database: 'SQL / Database',
};

export function isNewProtocol(protocol: string): protocol is StructuredProtocol {
  return STRUCTURED_PROTOCOLS.some((item) => item === protocol);
}

export function protocolFromApi(value: string): ProtocolType {
  const v = value.toLowerCase();
  if (isNewProtocol(v)) return v;
  if (v.includes('modbus')) return 'modbus';
  if (v.includes('opc')) return 'opcua';
  if (v.includes('mqtt')) return 'mqtt';
  if (v.includes('websocket') || v === 'ws' || v === 'wss') return 'websocket';
  return 'http';
}

export function storedProtocol(value: ProtocolType): StoredProtocol {
  return value === 'modbus' ? 'modbus_tcp' : value;
}

export interface ConnectorType {
  protocol: StoredProtocol;
  label: string;
  category: 'industrial_plc' | 'automation_bms' | 'messaging_iot' | 'web_api' | 'database';
  transport: 'tcp' | 'udp' | 'http' | 'ws';
  default_port: number | null;
  help_text: string;
  default_job_mode: JobMode;
  default_interval_ms: number | null;
  min_interval_ms: number;
  capabilities: {
    can_test: boolean;
    can_poll: boolean;
    can_subscribe: boolean;
    can_batch_read: boolean;
    can_browse: boolean;
    can_discover: boolean;
    can_write: boolean;
    can_query_preview: boolean;
  };
}

export function useConnectorTypes(enabled = true): ConnectorType[] {
  const [items, setItems] = useState<ConnectorType[]>([]);
  useEffect(() => {
    if (!enabled) return;
    let current = true;
    api<{ items: ConnectorType[] }>('/api/v1/connector-types').then(
      (result) => { if (current) setItems(result.items); },
      () => { if (current) setItems([]); },
    );
    return () => { current = false; };
  }, [enabled]);
  return items;
}

const DEFAULT_SCHEME: Partial<Record<ProtocolType, string>> = {
  modbus: 'modbus',
  opcua: 'opc.tcp',
  mqtt: 'mqtt',
  http: 'http',
  websocket: 'ws',
};

/** Keep API-provided schemes intact; synthesize the legacy protocol's display scheme only. */
export function endpointWithScheme(protocol: ProtocolType, endpoint: string): string {
  const text = (endpoint || '').trim();
  const scheme = DEFAULT_SCHEME[protocol];
  if (!text || !scheme || /^[a-z][a-z0-9+.-]*:\/\//i.test(text)) return text;
  return `${scheme}://${text}`;
}
