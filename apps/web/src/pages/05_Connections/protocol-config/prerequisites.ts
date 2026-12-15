import type { ProtocolType } from '../../../types';

/** Short operator-side requirements shown in the selector tooltip and on each protocol form. */
export const PROTOCOL_PREREQUISITES: Partial<Record<ProtocolType, string[]>> = {
  siemens_s7: [
    'Classic S7 access only (not S7CommPlus). S7-1200/1500 need PUT/GET enabled in PLC security settings and non-optimized DBs for absolute DB offsets.',
    'Rack and slot identify the CPU; they are not the TCP port (ISO-on-TCP 102).',
  ],
  mitsubishi_mc: [
    'The TCP port is configured on the PLC (GX Works Ethernet open settings); 5007 is common but not universal.',
    'MC 3E binary over TCP only in this release.',
  ],
  ethernet_ip: [
    'CIP explicit messaging over TCP 44818 (not UDP 2222 implicit I/O).',
    'Logix symbolic tags; a backplane route/slot is needed only when the controller requires it.',
  ],
  omron_fins: [
    'FINS/TCP default port is 9600, but the PLC configuration may override it.',
    'Node numbers are allocated automatically unless set under Advanced; equipment type must match the PLC.',
  ],
  beckhoff_ads: [
    'AMS Net IDs are six dot-separated octets and are not the PLC IP address.',
    'The TwinCAT target must allow the source AMS Net ID in an ADS route; verify the target AMS Net ID in TwinCAT.',
    'Target ADS port 851 is common for TwinCAT 3 PLC runtime 1; override it when needed.',
  ],
  bacnet_ip: [
    'Unicast ReadProperty/ReadPropertyMultiple over UDP 47808; broadcast discovery is not enabled in this release.',
    'Local Device Instance identifies FactoriX; Target Device Instance identifies the remote device.',
    'Behind a BACnet router use the router IP with both DNET and DADR; direct devices use DNET 0 and no DADR.',
  ],
  sql_database: [
    'Use a SELECT-only database account; FactoriX validates queries and never writes.',
    'The SQL query and timestamp column belong to a Job (configured in Add Data), not to the Connection.',
    'The password is stored encrypted and never kept in host, database, URL or query text.',
    'Supported engines: PostgreSQL, MySQL, MariaDB, SQL Server. The collector manages trusted CA files server-side.',
  ],
};
