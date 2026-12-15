import React from 'react';
import { Activity, Cable, Cloud, Cpu, Database, Network, RadioTower, Waypoints } from 'lucide-react';
import type { ProtocolType } from '../../types';

const ICONS: Record<ProtocolType, React.ComponentType<{ className?: string }>> = {
  mqtt: RadioTower,
  modbus: Network,
  opcua: Cable,
  http: Cloud,
  websocket: Waypoints,
  siemens_s7: Cpu,
  mitsubishi_mc: Network,
  ethernet_ip: Cable,
  omron_fins: Activity,
  beckhoff_ads: Waypoints,
  bacnet_ip: RadioTower,
  sql_database: Database,
};

const COLORS: Record<ProtocolType, string> = {
  mqtt: 'text-[#149580]',
  modbus: 'text-[#1D63BD]',
  opcua: 'text-[#7B3AE0]',
  http: 'text-[#C76114]',
  websocket: 'text-[#0E7490]',
  siemens_s7: 'text-[#149580]',
  mitsubishi_mc: 'text-[#1D63BD]',
  ethernet_ip: 'text-[#7B3AE0]',
  omron_fins: 'text-[#0E7490]',
  beckhoff_ads: 'text-[#1D63BD]',
  bacnet_ip: 'text-[#149580]',
  sql_database: 'text-[#C76114]',
};

export const ProtocolIcon: React.FC<{ protocol: ProtocolType; className?: string }> = ({ protocol, className = 'w-4 h-4' }) => {
  const Icon = ICONS[protocol] || Cloud;
  return <Icon className={`${className} ${COLORS[protocol] || 'text-[#C76114]'}`} />;
};

/** Kept for ConnectionsPage callers: the same icon system every protocol. */
export const getProtocolIcon = (protocol: ProtocolType) => <ProtocolIcon protocol={protocol} />;
