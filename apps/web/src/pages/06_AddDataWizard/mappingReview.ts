import type { SignalItem } from '../../types';
import type { AddressSettings, FieldRow } from './wizardModel';

type Address = Record<string, unknown>;
type Candidate = { target: string; rows: FieldRow[]; addresses: Address[] };
type Existing = Pick<SignalItem, 'key' | 'name' | 'resourcePath' | 'addressJson' | 'sourceConnectionId' | 'mirrored'>;

export function sourceIdentity(settings: AddressSettings, address: Address): string | null {
  let parts: unknown[];
  switch (settings.protocol) {
    case 'modbus':
      if (address.offset == null) return null;
      parts = [Number(address.unit_id ?? settings.modbusUnitId), address.register_area || 'holding', Number(address.offset), Number(address.register_count ?? 1)];
      break;
    case 'opcua':
      if (!address.node_id) return null;
      parts = [String(address.node_id).trim().replace(/^ns=0;/, '')];
      break;
    case 'mqtt':
      if (!address.topic) return null;
      parts = [address.topic, address.jsonpath || '$'];
      break;
    case 'http':
      parts = [String(address.method || settings.httpMethod || 'GET').toUpperCase(), address.path || '/', address.jsonpath || '$'];
      break;
    case 'websocket':
      parts = [address.jsonpath || '$'];
      break;
    case 'sql_database':
      if (!address.column) return null;
      parts = [address.column];
      break;
    default:
      // Only compare equal structured addresses. Never infer overlaps from similar labels.
      parts = Object.keys(address).filter((key) => !['nullable', 'round_digits'].includes(key)).sort()
        .map((key) => [key, address[key]]);
      if (!parts.length) return null;
  }
  return JSON.stringify([settings.protocol, ...parts]);
}

export function reviewMapping(
  connectionId: string, settings: AddressSettings, targets: Candidate[], existing: Existing[],
) {
  const groups = new Map<string, string[]>();
  const missingUnits = targets[0]?.rows.filter((row) =>
    (row.dataType === 'float64' || row.dataType === 'int64') && !row.isTimestamp && !row.unit.trim(),
  ) ?? [];
  for (const target of targets) {
    target.rows.forEach((row, index) => {
      const id = sourceIdentity(settings, target.addresses[index]);
      if (!id) return;
      if (!groups.has(id)) groups.set(id, []);
      groups.get(id)!.push(target.target + ' / ' + (row.key.trim() || '(unnamed field)'));
    });
  }
  // SQL column aliases are local to each query. The signal catalog lacks the query identity.
  if (settings.protocol !== 'sql_database') {
    for (const signal of existing) {
      if (!signal.addressJson || signal.mirrored || signal.sourceConnectionId !== connectionId) continue;
      const id = sourceIdentity(settings, signal.addressJson);
      if (id) groups.get(id)?.push((signal.resourcePath || 'Existing') + ' / ' + (signal.key || signal.name) + ' (saved)');
    }
  }
  const aliases = Array.from(groups, ([id, labels]) => ({ id, labels })).filter(({ labels }) => labels.length > 1);
  return {
    aliases, missingUnits,
    aliasKey: JSON.stringify([connectionId, aliases]),
    unitKey: JSON.stringify([connectionId, targets.map((target) => target.target),
      missingUnits.map((row) => [row.id, row.key, row.dataType]), Array.from(groups.keys())]),
  };
}
