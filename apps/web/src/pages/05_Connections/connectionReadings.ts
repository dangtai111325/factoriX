import type { ConnectionItem, SignalItem } from '../../types';

type Connection = Pick<ConnectionItem, 'id' | 'originInstallationId'>;
type Reading = Pick<SignalItem, 'sourceConnectionId' | 'connectionId' | 'originInstallationId' | 'lastAcquiredAt' | 'receivedTime'>;

// Group only visible signals. A mirrored connection can share a source ID or a name
// with another installation. A health check is never evidence of a signal read.
export function indexConnectionReadings<T extends Reading>(signals: readonly T[]) {
  type Group = { signals: T[]; lastRead?: string };
  const origins = new Map<string, Map<string, Group>>();
  for (const signal of signals) {
    const id = signal.sourceConnectionId || signal.connectionId;
    if (!id) continue;
    const origin = signal.originInstallationId || '';
    let connections = origins.get(origin);
    if (!connections) {
      connections = new Map();
      origins.set(origin, connections);
    }
    let group = connections.get(id);
    if (!group) {
      group = { signals: [] };
      connections.set(id, group);
    }
    group.signals.push(signal);
    const read = signal.lastAcquiredAt || signal.receivedTime;
    if (read && Date.parse(read) > (group.lastRead ? Date.parse(group.lastRead) : -Infinity)) {
      group.lastRead = read;
    }
  }
  return (connection: Connection) => origins.get(connection.originInstallationId || '')?.get(connection.id);
}
