import React, { useState } from 'react';
import { Button } from '../../components/common/Button';
import type { FleetEdgeItem } from '../../features/edge/types';
import type { EdgeSignalState } from '../../types';
import { displayTimestamp, displayTimeZone } from '../../lib/displayFormat';
import { serverNowMs } from '../../lib/serverClock';
import { syncStateLabel } from './progressSummary';

export function displayState(value?: string | null) {
  if (!value) return 'Unknown';
  if (!/^[A-Z_]+$/.test(value)) return value;
  return value.charAt(0) + value.slice(1).toLowerCase().replace(/_/g, ' ');
}

export function deliveryLabel(edge: FleetEdgeItem) {
  return displayState(syncStateLabel(edge));
}

export function isRevoked(edge: FleetEdgeItem) {
  return edge.link_status === 'REVOKED' || edge.enrollment_state === 'REVOKED';
}

export function edgeName(edge: FleetEdgeItem) {
  if (edge.mount_status === 'ACTIVE' && edge.mount_alias?.trim()) return edge.mount_alias.trim();
  const label = edge.label.trim();
  if (label && label !== edge.peer_endpoint && !/^https?:\/\//i.test(label)) return label;
  try {
    const host = new URL(edge.peer_endpoint).hostname;
    return host || 'Unnamed Edge';
  } catch { return 'Unnamed Edge'; }
}

export function fleetDisplayNames(edges: FleetEdgeItem[]) {
  const names = new Map<string, string>();
  const count = new Map<string, number>();
  for (const edge of edges) {
    const label = edgeName(edge);
    names.set(edge.id, label);
    count.set(label, (count.get(label) || 0) + 1);
  }
  for (const edge of edges) {
    const label = names.get(edge.id)!;
    if ((count.get(label) || 0) > 1) {
      const short = edge.origin_installation_id.slice(0, 8);
      const ambiguous = edges.some(other => other.id !== edge.id && edgeName(other) === label
        && other.origin_installation_id.startsWith(short));
      names.set(edge.id, label + ' · ' + (ambiguous ? edge.origin_installation_id : short));
    }
  }
  return names;
}

export function stamp(value: string | null) {
  return value && Number.isFinite(Date.parse(value)) ? displayTimestamp(value, false) + ' ' + displayTimeZone() : 'Not reported';
}

export function historyApplied(edge: FleetEdgeItem) {
  if (isRevoked(edge)) return 'Unavailable';
  const value = edge.last_history_applied_at;
  return value && Number.isFinite(Date.parse(value))
    ? displayTimestamp(value, true) + ' ' + displayTimeZone() : 'Not confirmed';
}

export function age(value: string | null, now: number) {
  const delta = value ? (now - Date.parse(value)) / 1000 : NaN;
  if (!Number.isFinite(delta)) return 'Not reported';
  if (delta < 0) return 'Clock ahead';
  if (delta < 60) return Math.floor(delta) + ' s ago';
  if (delta < 3600) return Math.floor(delta / 60) + ' min ago';
  if (delta < 86400) return Math.floor(delta / 3600) + ' h ago';
  return Math.floor(delta / 86400) + ' d ago';
}

export function signalSnapshot(edge: FleetEdgeItem, states: EdgeSignalState[], now = serverNowMs()) {
  let active = 0, fresh = 0, latest: string | null = null, latestAt = -Infinity;
  if (!isRevoked(edge)) {
    for (const signal of states) {
      if (signal.originInstallationId !== edge.origin_installation_id
          || signal.quality === 'PAUSED' || signal.quality === 'DISABLED') continue;
      active++;
      const stamp = signal.lastAcquiredAt || signal.receivedTime;
      const at = stamp ? Date.parse(stamp) : NaN;
      if (stamp && at > latestAt) { latestAt = at; latest = stamp; }
      if (signal.quality === 'GOOD' && signal.freshness === 'FRESH' && Number.isFinite(at) && at <= now) fresh++;
    }
  }
  return { active, fresh, latest };
}

/** Group authorized states once per fleet view. Never count an offline cached sample as live. */
export function fleetSampleAges(edges: FleetEdgeItem[], states: EdgeSignalState[], ready: boolean, now = serverNowMs()) {
  const byOrigin = new Map<string, EdgeSignalState[]>();
  for (const s of states) {
    if (!s.originInstallationId) continue;
    const group = byOrigin.get(s.originInstallationId);
    if (group) group.push(s);
    else byOrigin.set(s.originInstallationId, [s]);
  }
  return new Map(edges.map(edge => {
    const sample = signalSnapshot(edge, byOrigin.get(edge.origin_installation_id) || [], now);
    const text = isRevoked(edge) ? 'Trust revoked' : !ready ? 'Checking…' : !sample.active ? 'None visible'
      : !sample.latest ? 'Time unavailable' : edge.link_status !== 'ONLINE' ? 'Last known · ' + age(sample.latest, now)
      : age(sample.latest, now) + ' · ' + sample.fresh + '/' + sample.active + ' good and fresh';
    return [edge.id, text];
  }));
}

export function EdgeReadings({ edge, states, ready, now = serverNowMs() }: {
  edge: FleetEdgeItem; states: EdgeSignalState[]; ready: boolean; now?: number;
}) {
  if (isRevoked(edge)) return <p>Trust revoked. Live and replicated data are unavailable.</p>;
  const signals = signalSnapshot(edge, states, now);
  return <dl className="mt-3 grid gap-2 text-[12px] text-fx-muted sm:grid-cols-2 xl:grid-cols-4">
    <div><dt className="font-semibold text-fx-ink">Heartbeat</dt>
      <dd>{age(edge.last_seen_at, now)}</dd>
      <dd>{stamp(edge.last_seen_at)}</dd>
    </div>
    <div><dt className="font-semibold text-fx-ink">Latest visible signal</dt>
      {!ready ? <dd>Checking signals…</dd> : signals.active ? <>
        <dd title={stamp(signals.latest)}>{age(signals.latest, now)}</dd>
        <dd>{edge.link_status === 'ONLINE' ? signals.fresh + ' of ' + signals.active + ' active signals good and fresh'
          : 'Last known sample · check the link'}</dd>
      </> : <dd>No active signals visible</dd>}
    </div>
    <div><dt className="font-semibold text-fx-ink">Last successful sync</dt>
      <dd>{stamp(edge.last_successful_sync_at)}</dd>
      <dd>May include catalog updates.</dd>
    </div>
    <div><dt className="font-semibold text-fx-ink">Last history write</dt>
      <dd>{historyApplied(edge)}</dd>
      <dd>Center apply time for this Edge, including backfill.</dd>
    </div>
  </dl>;
}

function CopyValue({ label, value }: { label: string; value: string }) {
  const [result, setResult] = useState('');
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setResult('Copied');
    } catch {
      setResult('Copy unavailable. Select the text to copy manually.');
    }
  };
  return <div className="flex flex-wrap items-center gap-2">
    <strong>{label}</strong>
    <code className="select-all break-all text-[12px]">{value}</code>
    <Button variant="ghost" size="sm" onClick={() => void copy()} aria-label={'Copy ' + label}>Copy</Button>
    {result && <span role="status" className="text-[12px]">{result}</span>}
  </div>;
}

export function EdgeDiagnostics({ edge }: { edge: FleetEdgeItem }) {
  return <details className="rounded-lg border border-fx-border p-3 text-[13px] [overflow-wrap:anywhere]">
    <summary className="cursor-pointer font-semibold text-fx-ink">Diagnostics · Identity, network and TLS</summary>
    <div className="mt-3 space-y-1">
      <div><strong>Registered name</strong> {edge.label}</div>
      <CopyValue label="Origin ID" key={edge.origin_installation_id} value={edge.origin_installation_id} />
      <CopyValue label="Endpoint" key={edge.peer_endpoint} value={edge.peer_endpoint} />
      <CopyValue label="TLS SHA-256" key={edge.tls_fingerprint} value={edge.tls_fingerprint} />
      <div><strong>Protocol</strong> v{edge.protocol_min}–v{edge.protocol_max}</div>
      <div><strong>Sync state</strong> {edge.sync_state} · {edge.sync_progress || 'UNKNOWN'}</div>
    </div>
  </details>;
}
