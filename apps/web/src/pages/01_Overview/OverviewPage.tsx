import { collectorAccess } from '../../features/collector/collectorAccess';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Layers,
  Radio,
  Network,
  Database,
  CheckCircle2,
  Circle,
  ArrowRight,
  Plus,
  RefreshCw,
  Activity,
  Timer,
  HardDrive,
  ShieldCheck,
} from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { useApp } from '../../store/AppContext';
import { useAuth } from '../../features/auth';
import { Button } from '../../components/common/Button';
import { LoadStateNotice } from '../../components/common/LoadStateNotice';
import { DonutChart } from '../../components/charts/DonutChart';
import { refreshCollectorHealth, useCollectorHealth } from '../../components/shell/collectorHealth';
import { useInstallation } from '../../features/installation';
import { api } from '../../api/client';
import { ACCOUNT_EVENTS, AuditRow, describeAudit } from '../../utils/auditText';
import { serverNowMs } from '../../lib/liveStream';
import { formatQualityPercent, formatBytes, formatTimestamp, timeAgo } from '../../lib/format';
import { connectivityDelay, onConnectivityRestored, useConnectivity } from '../../lib/connectivity';
import { useCatalogSync } from '../../lib/catalogSync';
import { qualityLine, summarizeQualities, useValuesReady } from './signalSummary';
import { signalFreshnessNotice, summarizeSignalFreshness } from './collectionFreshness';

/** Overview is a calm page: one reload every 30 s plus an explicit Refresh. */
const REFRESH_MS = 30000;

interface ResourceTypeCount {
  key: string;
  name: string;
  count: number;
}

interface ResourcesSummary {
  total: number;
  local_total?: number;
  mirrored_total?: number;
  with_signals: number;
  by_type: ResourceTypeCount[];
}

interface InfrastructureHealth {
  collector_status: string;
  broker_health: string;
  storage_health: string;
  ingest_per_minute: number;
  backlog_messages: number | null;
  unacked_messages?: number | null;
  quarantine_diagnostics?: {
    available: boolean;
    last_24h: number | null;
    window_days: number;
    total: number | null;
  };
}

interface StorageGrowth {
  total_observations: number;
  disk_bytes: number | null;
  historian_bytes?: number | null;
  metadata_bytes?: number | null;
  measured_at?: string | null;
  approximate?: boolean;
  oldest_at: string | null;
  newest_at: string | null;
  growth_per_day: number;
  recording_active: number;
  recording_paused: number;
  recording_error: number;
  outbox_pending: number;
  outbox_failed: number;
  hourly_ingestion_24h: Array<Record<string, unknown>>;
}

interface DegradedConnection {
  id: string;
  name: string;
  protocol: string;
  last_error: string | null;
  last_success_at: string | null;
}

interface ReliabilitySummary {
  disconnects_24h: number;
  disconnects_7d: number;
  recoveries_24h: number;
  failed_writes_24h: number | null;
  degraded_connections: DegradedConnection[];
  recent_incidents: Array<{ event_type: string; occurred_at: string | null; entity_id: string | null; detail: string | null }>;
}

interface OverviewStats {
  resources: number;
  /** Legacy key: kept by the API, not shown (the page reads `resources_summary`). */
  machines: number;
  active_connections: number;
  connections_online: number;
  connections_total: number;
  /** Connections without bound signals (never counted as offline, R3-CN-03). */
  connections_idle?: number;
  connections_degraded?: number;
  /** Server verdict over effective connection health: NOT_CONFIGURED | PAUSED | IDLE | DEGRADED | PENDING | HEALTHY. */
  data_collection_status?: string;
  connection_health?: Array<{ health: string; count: number }>;
  last_data_at: string | null;
  ingest_per_minute: number;
  messages_per_min: number;
  fleet_summary?: {
    total: number;
    online: number;
    offline: number;
    catching_up: number;
    unknown_progress?: number;
    transmitting?: number;
    pending_inbox: number;
    mirrored_resources: number;
    mirrored_signals: number;
    mirrored_connections: number;
  } | null;
  resources_summary?: ResourcesSummary | null;
  infrastructure_health?: InfrastructureHealth | null;
  storage_growth?: StorageGrowth | null;
  reliability_summary?: ReliabilitySummary | null;
}

const CHECKLIST_KEY = 'fx.getStarted.hidden';
/** Set once every step was done: a transient outage must not bring the card back (R3-OV-01). */
const CHECKLIST_DONE_KEY = 'fx.getStarted.completed';

function readFlag(key: string): boolean {
  try {
    return localStorage.getItem(key) === 'true';
  } catch {
    return false;
  }
}

function writeFlag(key: string): void {
  try {
    localStorage.setItem(key, 'true');
  } catch {
    // Storage unavailable: remembered for this page view only.
  }
}

interface ConnectionCounts {
  total: number;
  online: number;
  idle: number;
  paused: number;
  degraded: number;
  unknown: number;
  /** Connections expected to deliver data: not idle, not paused. */
  working: number;
  /** Same verdict as the Center's `data_collection_status`. */
  status: string;
}

/**
 * Connection counts and the overall verdict. The Center's `/overview` values are used when present
 * (idle connections never count as offline, R3-CN-03); the client fallback applies the same rule
 * (domain/health.py `data_collection_status`) to the connection list.
 */
function connectionCounts(stats: OverviewStats | null, connections: Array<{ status: string }>): ConnectionCounts {
  if (stats) {
    const byHealth = new Map((stats.connection_health || []).map((row) => [String(row.health).toUpperCase(), Number(row.count) || 0]));
    const total = stats.connections_total;
    const idle = stats.connections_idle ?? byHealth.get('IDLE') ?? 0;
    const paused = byHealth.get('PAUSED') ?? 0;
    const archived = byHealth.get('ARCHIVED') ?? 0;
    const degraded = stats.connections_degraded ?? byHealth.get('DEGRADED') ?? 0;
    const unknown = byHealth.get('UNKNOWN') ?? 0;
    const working = Math.max(0, total - idle - paused - archived);
    const status =
      stats.data_collection_status ||
      (total - archived === 0 ? 'NOT_CONFIGURED' : working === 0 ? (paused ? 'PAUSED' : 'IDLE') : degraded ? 'DEGRADED' : stats.connections_online >= working ? 'HEALTHY' : 'PENDING');
    return { total, online: stats.connections_online, idle, paused, degraded, unknown, working, status: status.toUpperCase() };
  }
  const states = connections.map((c) => String(c.status || '').toLowerCase());
  const total = states.length;
  const online = states.filter((s) => s === 'connected').length;
  const idle = states.filter((s) => s === 'idle').length;
  const paused = states.filter((s) => s === 'paused').length;
  const degraded = states.filter((s) => s === 'degraded').length;
  const working = total - idle - paused;
  const unknown = Math.max(0, working - online - degraded);
  const status =
    total === 0
      ? 'NOT_CONFIGURED'
      : total === paused
        ? 'PAUSED'
        : working === 0
          ? 'IDLE'
          : degraded > 0
            ? 'DEGRADED'
            : online < working
              ? 'PENDING'
              : 'HEALTHY';
  return { total, online, idle, paused, degraded, unknown, working, status };
}

function countText(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

type Tone = 'good' | 'warning' | 'error' | 'neutral';

const TONE_DOT: Record<Tone, string> = {
  good: 'bg-[#0DBA67]',
  warning: 'bg-[#F59E0B]',
  error: 'bg-[#EF4444]',
  neutral: 'bg-[#94A3B8]',
};

const TONE_TEXT: Record<Tone, string> = {
  good: 'text-[#0DBA67]',
  warning: 'text-[#B45309]',
  error: 'text-[#EF4444]',
  neutral: 'text-[#657794]',
};

/** Neutral tone of a server health word (never an alarm for an unknown value). */
function healthTone(value: string | null | undefined): Tone {
  const key = String(value || '').toUpperCase();
  if (key === 'HEALTHY' || key === 'ONLINE' || key === 'UP' || key === 'ACTIVE') return 'good';
  if (key === 'DEGRADED' || key === 'PENDING' || key === 'WARNING' || key === 'RATE_LIMITED') return 'warning';
  if (key === 'OFFLINE' || key === 'DOWN' || key === 'ERROR' || key === 'AUTH_FAILED') return 'error';
  return 'neutral';
}

function healthText(value: string | null | undefined): string {
  const key = String(value || '').trim().toUpperCase();
  if (!key || key === 'UNKNOWN') return 'Unknown';
  return key.charAt(0) + key.slice(1).toLowerCase();
}

const NUMBER = new Intl.NumberFormat();

function formatCount(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(Number(value))) return '—';
  return NUMBER.format(Math.max(0, Math.trunc(Number(value))));
}

interface HourPoint {
  label: string;
  value: number;
}

/** `hourly_ingestion_24h` is empty today; accept a few plausible point shapes when it is not. */
function toHourPoints(raw: Array<Record<string, unknown>> | null | undefined): HourPoint[] {
  return (raw || []).map((point, index) => {
    const value = Number(point.count ?? point.observations ?? point.value ?? point.messages ?? 0);
    const label = String(point.hour ?? point.ts ?? point.at ?? point.label ?? `${index}:00`);
    return { label, value: Number.isFinite(value) && value > 0 ? value : 0 };
  });
}

interface ChecklistStep {
  key: string;
  title: string;
  description: string;
  done: boolean;
  action: { label: string; to: string };
}

const Metric: React.FC<{ label: string; value: React.ReactNode; hint?: React.ReactNode; title?: string }> = ({
  label,
  value,
  hint,
  title,
}) => (
  <div className="p-3 bg-slate-50/70 rounded-lg border border-slate-100 min-w-0" title={title}>
    <div className="text-[12px] leading-snug text-fx-muted uppercase font-semibold">{label}</div>
    <div className="text-[18px] font-bold text-[#111B37] mt-1 tabular-nums truncate">{value}</div>
    {hint ? <div className="text-[12px] text-fx-muted mt-0.5 [overflow-wrap:anywhere]">{hint}</div> : null}
  </div>
);

const StatusLine: React.FC<{ value: string | null | undefined; label: string }> = ({ value, label }) => {
  const tone = healthTone(value);
  return (
    <div className="flex items-center gap-2 min-w-0">
      <span className={`w-2 h-2 rounded-full shrink-0 ${TONE_DOT[tone]}`} aria-hidden="true" />
      <span className="text-[11px] text-[#657794] uppercase font-semibold shrink-0">{label}</span>
      <span className={`text-[12px] font-semibold truncate ${TONE_TEXT[tone]}`}>{healthText(value)}</span>
    </div>
  );
};

export const OverviewPage: React.FC = () => {
  const navigate = useNavigate();
  const { resources, connections, signals, installationSignalStates, dataModels, refresh, loadState } = useApp();
  const { state: authState } = useAuth();
  const collector = useCollectorHealth();
  const { capabilities, profile } = useInstallation();
  const showFleet = profile?.role === 'CENTER' && capabilities.can_manage_fleet;
  const isCenterReadOnly = !capabilities.can_collect_ot;
  const collectorPermissions = collectorAccess(authState.status === 'authenticated' ? authState.user.permissions : null, capabilities);
  // R3-OV-01: nothing on this page is current while the appliance cannot be reached.
  const { lost: connectionLost } = useConnectivity();
  // R4-OV-01: relative times ("12 s ago") are computed at render; tick so they keep counting even
  // when no new data arrives (offline, the page otherwise froze at "0 s ago").
  const [, setClockTick] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => setClockTick((n) => n + 1), 5000);
    return () => window.clearInterval(timer);
  }, []);
  const valuesReady = useValuesReady(loadState, installationSignalStates);

  const [stats, setStats] = useState<OverviewStats | null>(null);
  const [auditRows, setAuditRows] = useState<AuditRow[] | null>(null);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [checklistDismissed, setChecklistDismissed] = useState<boolean>(() => readFlag(CHECKLIST_KEY));
  const [checklistCompleted, setChecklistCompleted] = useState<boolean>(() => readFlag(CHECKLIST_DONE_KEY));
  // Names of resources that are no longer in the live model (e.g. archived), resolved on demand.
  const [extraNames, setExtraNames] = useState<Record<string, string>>({});
  const requestedNames = useRef(new Set<string>());

  const overviewRequest = useRef(0);
  const [overviewLoadFailed, setOverviewLoadFailed] = useState(false);
  const loadOverview = useCallback(async () => {
    const request = ++overviewRequest.current;
    const [overview, audit] = await Promise.allSettled([
      api<OverviewStats>('/api/v1/overview'),
      api<{ items?: AuditRow[] }>('/api/v1/audit-events?limit=30'),
    ]);
    if (request !== overviewRequest.current) return;
    setOverviewLoadFailed(overview.status === 'rejected');
    if (overview.status === 'fulfilled') {
      setStats(overview.value);
      setLastUpdatedAt(new Date().toISOString());
    } else console.warn('Overview statistics could not be loaded', overview.reason);
    if (audit.status === 'fulfilled') setAuditRows(audit.value.items || []);
    else console.warn('Recent activity could not be loaded', audit.reason);
  }, []);

  // Every 30 s; backs off while the appliance is unreachable and reloads at once when it is back.
  useEffect(() => {
    let active = true;
    let timer: number | null = null;
    const schedule = (delay: number) => {
      if (!active) return;
      if (timer !== null) window.clearTimeout(timer);
      timer = window.setTimeout(async () => {
        timer = null;
        await loadOverview();
        schedule(connectivityDelay(REFRESH_MS));
      }, delay);
    };
    void loadOverview().finally(() => schedule(connectivityDelay(REFRESH_MS)));
    const offRestored = onConnectivityRestored(() => schedule(0));
    return () => {
      active = false;
      offRestored();
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [loadOverview]);

  // A catalog change (another tab, another admin, an Edge push) refreshes the page's own data too.
  useCatalogSync(['resources', 'signals', 'connections', 'data_models'], () => {
    void loadOverview();
    refreshCollectorHealth();
  });

  const handleRefresh = () => {
    setRefreshing(true);
    void Promise.allSettled([refresh(), loadOverview()]).finally(() => {
      refreshCollectorHealth();
      setRefreshing(false);
    });
  };

  // ---- quality (paused / disabled signals are neutral, not problems) ----
  const qualityCounts = useMemo(() => summarizeQualities(signals), [signals]);
  // The pipeline card is installation-wide, while the quality card respects the selected plant.
  const installationFreshness = useMemo(() => summarizeSignalFreshness(installationSignalStates), [installationSignalStates]);
  const signalLine = qualityLine(qualityCounts, valuesReady);
  const incompleteReads = qualityCounts.failed + qualityCounts.late + qualityCounts.pending > 0;

  // ---- connections (server verdict; idle connections are not "offline") ----
  const conn = connectionCounts(stats, connections);
  const totalConnections = conn.total;
  const onlineConnections = conn.online;

  // ---- resources (server summary; client fallback) ----
  const resourceSummary = stats?.resources_summary || null;
  const resourceTotal = resourceSummary?.total ?? resources.length;
  const typeBreakdown = (resourceSummary?.by_type || []).filter((row) => row.count > 0);
  const typeBreakdownText = typeBreakdown.length
    ? typeBreakdown.map((row) => `${row.count} ${row.name.toLowerCase()}`).join(' · ')
    : 'All resource types';

  // ---- getting started (real progress, in the order the product works) ----
  const signalResourceIds = useMemo(
    () => new Set(signals.map((signal) => signal.resourceId).filter(Boolean)),
    [signals],
  );
  const resourcesWithSignals = useMemo(
    () => resources.filter((resource) => signalResourceIds.has(resource.id)).length,
    [resources, signalResourceIds],
  );
  const modelDone = resourcesWithSignals > 0;
  const connectionDone = totalConnections > 0;
  const collectorDone = collector.state === 'online';
  const valuesDone = qualityCounts.good > 0;
  const steps: ChecklistStep[] = [
    {
      key: 'model',
      title: 'Model your assets',
      description: modelDone
        ? `${resourcesWithSignals} ${resourcesWithSignals === 1 ? 'resource has' : 'resources have'} signals.`
        : 'Add your sites, areas and assets, then bind signals to them.',
      done: modelDone,
      action: { label: 'Open hierarchy', to: '/factory/structure' },
    },
    {
      key: 'connection',
      title: 'Connect a data source',
      description: connectionDone
        ? `${totalConnections} ${totalConnections === 1 ? 'connection' : 'connections'} configured.`
        : 'MQTT, Modbus TCP, OPC UA, HTTP or WebSocket.',
      done: connectionDone,
      action: collectorPermissions.canConfigure
        ? { label: 'Add data', to: '/collector/add-data' }
        : { label: 'View connections', to: '/collector/connections' },
    },
    {
      key: 'collector',
      title: 'Bring the collector online',
      description: collectorDone ? 'The collector is connected and reporting.' : collector.detail,
      done: collectorDone,
      action: { label: 'View connections', to: '/collector/connections' },
    },
    {
      key: 'values',
      title: 'Receive good values',
      description: valuesDone
        ? `${qualityCounts.good} ${qualityCounts.good === 1 ? 'signal reports' : 'signals report'} good values.`
        : 'Check that your signals report Good quality.',
      done: valuesDone,
      action: { label: 'Check signals', to: '/collector/signals' },
    },
  ];
  const doneCount = steps.filter((step) => step.done).length;
  const nextStep = steps.find((step) => !step.done);
  const allStepsComplete = doneCount === steps.length;
  useEffect(() => {
    if (allStepsComplete && !checklistCompleted) {
      writeFlag(CHECKLIST_DONE_KEY);
      setChecklistCompleted(true);
    }
  }, [allStepsComplete, checklistCompleted]);
  // Shown for a new installation only: never while the state is unknown or still loading, and not
  // again once every step was done (an outage or a paused connection must not "undo" onboarding).
  const showChecklist =
    !isCenterReadOnly &&
    loadState === 'ready' &&
    !checklistDismissed &&
    !allStepsComplete &&
    (!checklistCompleted || resources.length === 0) &&
    !connectionLost &&
    valuesReady &&
    collector.state !== 'loading';

  // ---- data collection status ----
  const inactiveNote = [
    conn.idle ? `${countText(conn.idle, 'idle connection', 'idle connections')} without signals` : '',
    conn.paused ? `${countText(conn.paused, 'connection', 'connections')} paused` : '',
  ]
    .filter(Boolean)
    .join(', ');
  const withInactive = (hint: string) => (inactiveNote ? `${hint} (${inactiveNote}.)` : hint);

  const collection: { tone: Tone; label: string; hint: string } = (() => {
    if (showFleet && !connectionLost) {
      const fleet = stats?.fleet_summary;
      if (!fleet) return { tone: 'neutral', label: 'Checking fleet', hint: 'Fleet status unavailable' };
      const unknownProgress = fleet.unknown_progress ?? 0;
      const transmitting = fleet.transmitting ?? 0;
      if (fleet.offline > 0) return { tone: 'warning', label: 'Edge offline', hint: `${fleet.offline} Edge offline` };
      if (conn.degraded > 0) {
        return { tone: 'warning', label: 'Connection attention needed', hint: `${countText(conn.degraded, 'connection', 'connections')} reported degraded.` };
      }
      if (fleet.catching_up > 0 || installationFreshness.stale > 0 || installationFreshness.delayed > 0) {
        const syncHints = [
          fleet.catching_up > 0 ? `${fleet.catching_up} Edge${fleet.catching_up === 1 ? '' : 's'} catching up` : '',
          unknownProgress > 0 ? `${unknownProgress} Edge${unknownProgress === 1 ? '' : 's'} unknown` : '',
          installationFreshness.stale > 0 ? `${installationFreshness.stale} stale signal${installationFreshness.stale === 1 ? '' : 's'}` : '',
          installationFreshness.delayed > 0 ? `${installationFreshness.delayed} delayed signal${installationFreshness.delayed === 1 ? '' : 's'}` : '',
        ].filter(Boolean);
        return { tone: 'warning', label: 'Synchronization delayed', hint: syncHints.join(' · ') || 'Edge synchronization delayed' };
      }
      if (conn.unknown > 0) {
        return { tone: 'neutral', label: 'Connection health unknown', hint: `${countText(conn.unknown, 'connection', 'connections')} without current health evidence.` };
      }
      if (unknownProgress > 0) {
        return {
          tone: 'neutral',
          label: 'Sync progress unknown',
          hint: `${unknownProgress} of ${fleet.total} Edge${fleet.total === 1 ? '' : 's'} not measured yet${transmitting > 0 ? ` · ${transmitting} transmitting` : ''}`,
        };
      }
      if (transmitting > 0) {
        return {
          tone: 'neutral',
          label: 'Transmitting',
          hint: `${transmitting} Edge${transmitting === 1 ? '' : 's'} transmitting normally · ${fleet.online} / ${fleet.total} online`,
        };
      }
      return { tone: 'neutral', label: 'Fleet online', hint: `${fleet.online} / ${fleet.total} Edge online` };
    }

    if (connectionLost || collector.state === 'unknown') {
      return {
        tone: 'neutral',
        label: 'Unknown — no connection to appliance',
        hint: 'This browser cannot reach the FactoriX appliance. The status updates when the connection is back.',
      };
    }
    if (totalConnections === 0 && collector.total === 0) {
      return { tone: 'neutral', label: 'Not configured', hint: 'Add a data connection to start collecting.' };
    }
    if (collector.state === 'loading') {
      return { tone: 'neutral', label: 'Checking…', hint: 'Reading collector status.' };
    }
    if (collector.state === 'not_configured' || collector.state === 'waiting') {
      return { tone: 'neutral', label: 'Waiting for collector', hint: collector.detail };
    }
    if (collector.state === 'offline') {
      return { tone: 'error', label: 'Collector offline', hint: collector.detail };
    }
    // P6: the collector is alive but not reporting connection status: the connection states shown are
    // the last known ones, so this (not "N connections down") is the status.
    if (collector.reportLate) {
      return { tone: 'warning', label: 'Collector not reporting', hint: collector.detail };
    }
    switch (conn.status) {
      case 'NOT_CONFIGURED':
        return { tone: 'neutral', label: 'No connections', hint: 'The collector is online. Add a data connection.' };
      case 'PAUSED':
        return { tone: 'neutral', label: 'Collection paused', hint: 'Every connection is paused. Resume one in Connections.' };
      case 'IDLE':
        return { tone: 'neutral', label: 'No signals collected', hint: 'No connection has signals bound yet. Use Add data to bind fields.' };
      case 'DEGRADED':
        return {
          tone: 'warning',
          label: 'Attention needed',
          hint: withInactive(
            `${conn.degraded || conn.working - conn.online} of ${countText(conn.working, 'active connection reports', 'active connections report')} a problem.`,
          ),
        };
      case 'PENDING':
        return { tone: 'neutral', label: 'Waiting for first data', hint: withInactive('Waiting for the first report from the connections.') };
      default:
        if (collector.state === 'degraded') return { tone: 'warning', label: 'Attention needed', hint: collector.detail };
        const freshnessNotice = signalFreshnessNotice(installationFreshness, valuesReady);
        if (freshnessNotice) return { ...freshnessNotice, hint: withInactive(freshnessNotice.hint) };
        return { tone: 'good', label: 'Collecting normally', hint: withInactive('Active connections are online and signal data is current.') };
    }
  })();

  // ---- pipeline & storage summaries ----
  const fleetSummary = stats?.fleet_summary;
  const fleetUnknownProgress = fleetSummary?.unknown_progress ?? 0;
  const fleetTransmitting = fleetSummary?.transmitting ?? 0;
  const fleetCatchingValue = !fleetSummary
    ? '—'
    : fleetSummary.catching_up > 0
      ? formatCount(fleetSummary.catching_up)
      : fleetUnknownProgress > 0
        ? '—'
        : formatCount(0);
  const fleetCatchingHint = (() => {
    if (!fleetSummary) return undefined;
    const parts = [
      fleetSummary.catching_up > 0 ? `${fleetSummary.catching_up} catching up` : '',
      fleetUnknownProgress > 0 ? `${fleetUnknownProgress} unknown` : '',
      fleetTransmitting > 0 ? `${fleetTransmitting} transmitting` : '',
    ].filter(Boolean);
    return parts.length ? parts.join(' · ') : 'No measured backlog';
  })();
  const infra = stats?.infrastructure_health || null;
  const quarantine = !connectionLost && infra?.quarantine_diagnostics?.available
    ? infra.quarantine_diagnostics
    : null;
  const growth = stats?.storage_growth || null;
  const measuredAt = growth?.measured_at;
  const historyAgeMs = measuredAt ? serverNowMs() - Date.parse(measuredAt) : NaN;
  const historyStale = historyAgeMs > 5 * 60_000;
  const reliability = stats?.reliability_summary || null;
  const hourPoints = toHourPoints(growth?.hourly_ingestion_24h);
  const maxHour = hourPoints.reduce((max, point) => (point.value > max ? point.value : max), 0);
  const showChart = hourPoints.length > 0 && maxHour > 0;
  const injected = !connectionLost && (infra?.ingest_per_minute ?? stats?.messages_per_min ?? 0) > 0;

  // ---- recent activity ----
  const names = useMemo(() => {
    const map = new Map<string, string>();
    resources.forEach((r) => map.set(r.id, r.name));
    connections.forEach((c) => map.set(c.id, c.name));
    signals.forEach((s) => map.set(s.id, s.displayName || s.key || s.name));
    dataModels.forEach((m) => map.set(m.id, m.name));
    collector.edges.forEach((e) => map.set(e.id, e.name));
    Object.entries(extraNames).forEach(([id, name]) => {
      if (!map.has(id)) map.set(id, name);
    });
    return map;
  }, [resources, connections, signals, dataModels, collector.edges, extraNames]);
  const currentActorId = authState.status === 'authenticated' ? authState.user.admin_id : undefined;
  const recentActivities = useMemo(
    () =>
      (auditRows || [])
        .filter((row) => !ACCOUNT_EVENTS.has(row.event_type))
        .slice(0, 6)
        .map((row) => ({ row, text: describeAudit(row, { names, currentActorId, currentActorName: 'You' }) })),
    [auditRows, names, currentActorId],
  );

  useEffect(() => {
    const missing = recentActivities
      .map(({ row }) => row)
      .filter((row) => row.entity_type === 'resource' && row.entity_id && !names.has(String(row.entity_id)))
      .map((row) => String(row.entity_id))
      .filter((id) => !requestedNames.current.has(id));
    if (missing.length === 0) return;
    missing.forEach((id) => requestedNames.current.add(id));
    void Promise.allSettled(
      missing.map((id) => api<{ id: string; name: string }>(`/api/v1/resources/${encodeURIComponent(id)}`)),
    ).then((results) => {
      const found: Record<string, string> = {};
      results.forEach((result) => {
        if (result.status === 'fulfilled' && result.value?.id) found[String(result.value.id)] = result.value.name;
      });
      if (Object.keys(found).length) setExtraNames((prev) => ({ ...prev, ...found }));
    });
  }, [recentActivities, names]);

  const hideChecklist = () => {
    setChecklistDismissed(true);
    try {
      localStorage.setItem(CHECKLIST_KEY, 'true');
    } catch {
      // Storage unavailable: hidden for this session only.
    }
  };

  const kpiClass =
    'text-left bg-white border border-[#CBD5E1] rounded-xl p-4 hover:border-blue-400 hover:shadow-sm transition focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-400/50';
  const sectionTitle = 'text-[14px] font-bold text-[#111B37]';

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-[20px] font-bold text-[#111B37]">Overview</h1>
          <p className="text-[13px] text-[#657794]">
            Installation summary
          </p>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-[11px] text-[#657794] mr-1">
            {overviewLoadFailed ? 'Refresh failed' : lastUpdatedAt ? `Updated ${timeAgo(lastUpdatedAt)}` : 'Not updated yet'}
          </span>
          <Button
            variant="outline"
            size="sm"
            icon={<RefreshCw className={`w-3.5 h-3.5 ${refreshing ? 'animate-spin' : ''}`} />}
            onClick={handleRefresh}
            disabled={refreshing}
          >
            Refresh
          </Button>
          {collectorPermissions.canConfigure && (
            <Button variant="primary" size="sm" icon={<Plus className="w-3.5 h-3.5" />} onClick={() => navigate('/collector/add-data')}>
              Add data
            </Button>
          )}
        </div>
      </div>

      {loadState !== 'ready' && (
        <section className="fx-card border border-[#CBD5E1]">
          <LoadStateNotice subject="the overview" />
        </section>
      )}

      {showChecklist && (
        <section className="fx-card border border-[#CBD5E1] bg-gradient-to-r from-blue-50/50 to-indigo-50/30 p-5">
          <div className="flex items-start justify-between gap-4">
            <div>
              <h2 className="text-[14px] font-bold text-[#111B37]">Get started with FactoriX</h2>
              <p className="text-[12px] text-[#657794] mt-0.5">
                {doneCount} of {steps.length} steps done. {nextStep ? `Next: ${nextStep.title.toLowerCase()}.` : ''}
              </p>
              <div
                className="mt-2 h-1.5 w-56 max-w-full rounded-full bg-slate-200 overflow-hidden"
                role="progressbar"
                aria-label="Getting started progress"
                aria-valuemin={0}
                aria-valuemax={steps.length}
                aria-valuenow={doneCount}
              >
                <div className="h-full bg-[#0DBA67] transition-all" style={{ width: `${(doneCount / steps.length) * 100}%` }} />
              </div>
            </div>
            <button type="button" onClick={hideChecklist} className="text-[12px] text-[#657794] hover:text-[#111B37] underline">
              Hide
            </button>
          </div>

          <ol className="grid grid-cols-1 md:grid-cols-4 gap-4 mt-4">
            {steps.map((step, index) => {
              const isNext = nextStep?.key === step.key;
              return (
                <li
                  key={step.key}
                  className={`p-3 rounded-lg border flex flex-col justify-between ${
                    step.done
                      ? 'bg-white/80 border-emerald-200'
                      : isNext
                        ? 'bg-white border-blue-300 shadow-sm'
                        : 'bg-white/70 border-slate-200'
                  }`}
                >
                  <div className="flex items-start gap-2.5">
                    {step.done ? (
                      <CheckCircle2 className="w-4 h-4 text-[#0DBA67] flex-shrink-0 mt-0.5" aria-label="Done" />
                    ) : (
                      <Circle className={`w-4 h-4 flex-shrink-0 mt-0.5 ${isNext ? 'text-blue-400' : 'text-slate-300'}`} aria-label="To do" />
                    )}
                    <div>
                      <div className={`text-[12px] font-semibold ${step.done || isNext ? 'text-[#111B37]' : 'text-[#657794]'}`}>
                        {index + 1}. {step.title}
                      </div>
                      <div className="text-[11px] text-[#657794] mt-0.5">{step.description}</div>
                    </div>
                  </div>
                  {isNext && (
                    <Button
                      size="sm"
                      variant="outline"
                      className="mt-3 text-[11px] h-7 w-full justify-between"
                      onClick={() => navigate(step.action.to)}
                    >
                      {step.action.label}
                      <ArrowRight className="w-3 h-3 ml-1" aria-hidden="true" />
                    </Button>
                  )}
                </li>
              );
            })}
          </ol>
        </section>
      )}

      {loadState === 'ready' && (
        <>
          {/* Row 1 — neutral KPIs */}
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            <button type="button" onClick={() => navigate('/factory/structure')} className={kpiClass}>
              <div className="flex items-center justify-between text-[#657794]">
                <span className="text-[12px] font-semibold uppercase tracking-wider">Resources</span>
                <Layers className="w-4 h-4 text-blue-600" aria-hidden="true" />
              </div>
              <div className="text-[26px] font-extrabold text-[#111B37] mt-2 tabular-nums">{formatCount(resourceTotal)}</div>
              <div className="text-[12px] text-[#657794] mt-1 flex items-center justify-between gap-2">
                <span className="min-w-0 truncate" title={typeBreakdownText}>
                  {typeBreakdown.length
                    ? `${formatCount(typeBreakdown.length)} resource types${
                        (resourceSummary?.mirrored_total ?? 0) > 0
                          ? ` · ${formatCount(resourceSummary?.mirrored_total)} mirrored`
                          : ''
                      }`
                    : typeBreakdownText}
                </span>
                <span className="text-blue-600 text-[11px] font-medium flex items-center shrink-0">
                  Hierarchy <ArrowRight className="w-3 h-3 ml-0.5" aria-hidden="true" />
                </span>
              </div>
            </button>

            <button type="button" onClick={() => navigate('/collector/signals')} className={kpiClass}>
              <div className="flex items-center justify-between text-[#657794]">
                <span className="text-[12px] font-semibold uppercase tracking-wider">Signals</span>
                <Radio className="w-4 h-4 text-emerald-600" aria-hidden="true" />
              </div>
              <div className="text-[26px] font-extrabold text-[#111B37] mt-2 tabular-nums" aria-busy={signalLine.tone === 'loading' || undefined}>
                {qualityCounts.total === 0 ? (
                  '0'
                ) : signalLine.tone === 'loading' ? (
                  <span className="inline-block h-7 w-36 max-w-full rounded-md bg-slate-200 animate-pulse align-middle" aria-label="Loading" />
                ) : signalLine.tone === 'unknown' ? (
                  <span className="text-[20px] text-[#657794]">Unknown</span>
                ) : qualityCounts.active === 0 ? (
                  incompleteReads ? '—' : formatCount(qualityCounts.total)
                ) : (
                  `${qualityCounts.good} / ${qualityCounts.active}`
                )}
              </div>
              <div className="text-[12px] text-[#657794] mt-1 flex items-center justify-between gap-2">
                <span className="min-w-0 break-words">
                  {qualityCounts.total === 0
                    ? 'No signals bound yet'
                    : signalLine.tone === 'loading'
                      ? 'Loading signal values…'
                      : signalLine.tone === 'unknown'
                        ? 'No connection to appliance'
                        : qualityCounts.active === 0 || incompleteReads
                          ? signalLine.text
                          : `${formatQualityPercent(qualityCounts.good, qualityCounts.active)} of active signals are good${
                              qualityCounts.paused ? ` · ${qualityCounts.paused} paused` : ''
                            }${qualityCounts.disabled ? ` · ${qualityCounts.disabled} disabled` : ''}`}
                </span>
                <span className="text-blue-600 text-[11px] font-medium flex items-center shrink-0">
                  Signals <ArrowRight className="w-3 h-3 ml-0.5" aria-hidden="true" />
                </span>
              </div>
            </button>

            <button type="button" onClick={() => navigate('/collector/connections')} className={kpiClass}>
              <div className="flex items-center justify-between text-[#657794]">
                <span className="text-[12px] font-semibold uppercase tracking-wider">Connections</span>
                <Network className="w-4 h-4 text-indigo-600" aria-hidden="true" />
              </div>
              <div className="text-[26px] font-extrabold text-[#111B37] mt-2 tabular-nums">
                {totalConnections === 0 || connectionLost ? formatCount(totalConnections) : `${onlineConnections} online`}
              </div>
              <div className="text-[12px] text-[#657794] mt-1 flex items-center justify-between gap-2">
                <span className="min-w-0 truncate">
                  {totalConnections} configured
                  {conn.idle ? ` · ${conn.idle} idle` : ''}
                  {conn.paused ? ` · ${conn.paused} paused` : ''}
                  {conn.degraded ? ` · ${conn.degraded} degraded` : ''}
                  {conn.unknown ? ` · ${conn.unknown} unknown` : ''}
                </span>
                <span className="text-blue-600 text-[11px] font-medium flex items-center shrink-0">
                  Manage <ArrowRight className="w-3 h-3 ml-0.5" aria-hidden="true" />
                </span>
              </div>
            </button>

            <button type="button" onClick={() => navigate('/models')} className={kpiClass}>
              <div className="flex items-center justify-between text-[#657794]">
                <span className="text-[12px] font-semibold uppercase tracking-wider">Data models</span>
                <Database className="w-4 h-4 text-purple-600" aria-hidden="true" />
              </div>
              <div className="text-[26px] font-extrabold text-[#111B37] mt-2 tabular-nums">{dataModels.length}</div>
              <div className="text-[12px] text-[#657794] mt-1 flex items-center justify-between gap-2">
                <span className="min-w-0 truncate">
                  {dataModels.length === 1 ? 'Model defined' : 'Models defined'}
                  {dataModels.length > 0 && ` · ${dataModels.filter((m) => m.state === 'RUNNING').length} running`}
                </span>
                <span className="text-blue-600 text-[11px] font-medium flex items-center shrink-0">
                  Catalog <ArrowRight className="w-3 h-3 ml-0.5" aria-hidden="true" />
                </span>
              </div>
            </button>
          </div>

          {/* Row 2 — pipeline & infrastructure beside data quality */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            <section className="fx-card lg:col-span-2 p-5 border border-[#CBD5E1] bg-white">
              <div className="flex flex-wrap items-start justify-between gap-3 pb-3 border-b border-slate-100">
                <div>
                  <h3 className={sectionTitle}>Pipeline &amp; infrastructure health</h3>

                </div>
                <div className="flex items-center gap-2" title={collection.hint}>
                  <span className={`w-2.5 h-2.5 rounded-full ${TONE_DOT[collection.tone]}`} aria-hidden="true" />
                  <span className="text-[12px] font-medium text-[#111B37]">{collection.label}</span>
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 mt-3">
                {!showFleet && <StatusLine label="Collector" value={connectionLost ? 'unknown' : infra?.collector_status || collector.state} />}
                {!showFleet && <StatusLine label="Broker" value={connectionLost ? 'unknown' : infra?.broker_health} />}
                <StatusLine label="Storage" value={connectionLost ? 'unknown' : infra?.storage_health} />
                <div className="flex items-center gap-2 min-w-0">
                  <Activity className="w-3.5 h-3.5 text-[#657794] shrink-0" aria-hidden="true" />
                  <span className="text-[11px] text-[#657794] uppercase font-semibold shrink-0">Ingestion</span>
                  <span className="text-[12px] font-semibold text-[#111B37] truncate">
                    {injected ? `${formatCount(infra?.ingest_per_minute ?? stats?.messages_per_min)} values/min` : '—'}
                  </span>
                </div>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mt-4">
                <Metric
                  label={showFleet ? "Edges online" : "Collectors online"}
                  value={showFleet ? (stats?.fleet_summary ? `${stats.fleet_summary.online}/${stats.fleet_summary.total}` : '—') : collector.total === 0 || collector.state === 'unknown' ? '—' : `${collector.online}/${collector.total}`}
                />
                <Metric
                  label="Queue backlog"
                  value={formatCount(connectionLost ? null : infra?.backlog_messages)}
                  hint={connectionLost || infra?.backlog_messages == null
                    ? 'Not measured'
                    : [infra.backlog_messages > 0 ? 'Messages waiting' : 'Nothing waiting',
                      infra.unacked_messages == null ? '' : `${formatCount(infra.unacked_messages)} in flight`].filter(Boolean).join(' · ')}
                />
                <Metric
                  label="Quarantined · 24h"
                  value={formatCount(quarantine?.last_24h)}
                  hint={quarantine?.total == null ? 'Not measured' : `${formatCount(quarantine.total)} in the last ${quarantine.window_days} days`}
                />
                <Metric
                  label="Connections online"
                  value={totalConnections === 0 || connectionLost ? '—' : conn.working === 0 ? '0/0' : `${onlineConnections}/${conn.working}`}
                  hint={[conn.idle ? `${conn.idle} idle` : '', conn.paused ? `${conn.paused} paused` : '',
                    conn.degraded ? `${conn.degraded} degraded` : '', conn.unknown ? `${conn.unknown} unknown` : ''].filter(Boolean).join(' · ') || undefined}
                />
              </div>

              {showFleet ? (
                <div className="mt-4 pt-3 border-t border-slate-100">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[11px] text-[#657794] uppercase font-semibold">Edge fleet</span>
                    <button
                      type="button"
                      onClick={() => navigate('/edge/instances')}
                      className="text-[12px] font-semibold text-blue-600 hover:text-blue-700 flex items-center"
                    >
                      Manage Edges <ArrowRight className="w-3 h-3 ml-1" aria-hidden="true" />
                    </button>
                  </div>
                  {stats?.fleet_summary ? (
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mt-2">
                    <Metric label="Edges online" value={`${stats.fleet_summary.online} / ${stats.fleet_summary.total}`} />
                    <Metric label="Offline" value={formatCount(stats.fleet_summary.offline)} />
                    <Metric label="Catching up" value={fleetCatchingValue} hint={fleetCatchingHint} />
                    <Metric
                      label="Mirrored signals"
                      value={formatCount(stats.fleet_summary.mirrored_signals)}
                      hint={`${formatCount(stats.fleet_summary.pending_inbox)} pending inbox`}
                    />
                  </div>
                  ) : <p className="text-[12px] text-[#657794] mt-2">Fleet status unavailable</p>}
                </div>
              ) : (
                <div className="mt-4 pt-3 border-t border-slate-100 flex flex-wrap items-center justify-between gap-3 text-[12px]">
                  <span className="text-[#657794]">{collection.hint}</span>
                  <Button size="sm" variant="outline" className="h-7 text-[11px] shrink-0" onClick={() => navigate('/collector/connections')}>
                    View connections
                  </Button>
                </div>
              )}
            </section>

            <section className="fx-card p-5 border border-[#CBD5E1] bg-white flex flex-col justify-between">
              <div>
                <h3 className={`${sectionTitle} mb-1`}>Data quality</h3>

              </div>

              {qualityCounts.total === 0 ? (
                <div className="py-8 text-center my-auto">
                  <p className="text-[13px] font-medium text-[#111B37]">No signals yet</p>
                  <p className="text-[12px] text-[#657794] mt-1">Quality appears here once signals are bound to the model.</p>
                </div>
              ) : signalLine.tone === 'loading' ? (
                <div className="py-8 my-auto flex flex-col items-center gap-3" aria-busy="true">
                  <div className="w-32 h-32 rounded-full border-[14px] border-slate-100 animate-pulse" aria-hidden="true" />
                  <p className="text-[12px] text-[#657794]">Loading signal values…</p>
                </div>
              ) : signalLine.tone === 'unknown' ? (
                <div className="py-8 text-center my-auto">
                  <p className="text-[13px] font-medium text-[#111B37]">Unknown</p>
                  <p className="text-[12px] text-[#657794] mt-1">
                    No connection to the appliance. The quality is shown again when the connection is back.
                  </p>
                </div>
              ) : (
                <DonutChart
                  title=""
                  total={qualityCounts.total}
                  centerLabel="all signals"
                  segments={[
                    { label: 'Good', value: qualityCounts.good, color: '#0DBA67' },
                    { label: 'Uncertain', value: qualityCounts.uncertain, color: '#F59E0B' },
                    { label: 'Bad', value: qualityCounts.bad, color: '#EF4444' },
                    { label: 'Stale', value: qualityCounts.stale, color: '#64748B' },
                    { label: 'No data', value: qualityCounts.nodata, color: '#94A3B8' },
                    { label: 'Unread', value: qualityCounts.failed, color: '#B45309' },
                    { label: 'Overdue', value: qualityCounts.late, color: '#C2410C' },
                    { label: 'Pending', value: qualityCounts.pending, color: '#64748B' },
                    { label: 'Paused', value: qualityCounts.paused, color: '#A5B4C8' },
                    { label: 'Disabled', value: qualityCounts.disabled, color: '#CBD5E1' },
                  ].filter((s) => s.value > 0)}
                />
              )}

              <div className="pt-3 border-t border-slate-100 text-[11px] text-[#657794] flex justify-end">
                <button type="button" onClick={() => navigate('/collector/signals')} className="text-blue-600 font-medium hover:underline">
                  View signals
                </button>
              </div>
            </section>
          </div>

          {/* Row 3 — growth & storage + recent activity on the left, reliability on the right */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 items-start">
            <div className="lg:col-span-2 flex flex-col gap-6 min-w-0">
            <section className="fx-card p-5 border border-[#CBD5E1] bg-white">
              <div className="flex flex-wrap items-start justify-between gap-3 pb-3 border-b border-slate-100">
                <div>
                  <h3 className={sectionTitle}>Data growth &amp; storage</h3>

                </div>
                <span
                  className="text-[12px] text-[#657794] flex items-center gap-1.5"
                  title={`Historian ${formatBytes(growth?.historian_bytes, 2)} · Metadata ${formatBytes(growth?.metadata_bytes, 2)}. The total is calculated from bytes before rounding.`}
                >
                  <HardDrive className="w-3.5 h-3.5" aria-hidden="true" />
                  {growth?.disk_bytes == null ? 'Combined size unavailable' : `${formatBytes(growth.disk_bytes, 2)} combined`}
                </span>
              </div>

              <p className="mt-2 text-[12px] text-fx-muted">
                {measuredAt ? `History snapshot ${timeAgo(measuredAt)}${historyStale ? ' · Stale: showing the last successful measurement' : ''}` : 'History measurement unavailable'}
                {overviewLoadFailed && stats ? ' · Showing last successful data' : ''}
              </p>

              {showChart && (
                <div className="mt-4">
                  <div className="mb-1.5 flex flex-wrap gap-1 items-center justify-between text-[12px] text-fx-muted">
                    <span>Data points per hour (last 24 h)</span>
                    <span className="font-mono tabular-nums">Peak {formatCount(maxHour)} pts/h</span>
                  </div>
                  <div className="flex items-end gap-1.5 h-28" role="img" aria-label="Ingestion per hour over the last 24 hours">
                    {hourPoints.map((point, index) => (
                      <div
                        key={`${point.label}-${index}`}
                        className="flex-1 min-w-0 h-full flex flex-col justify-end"
                        title={`${point.label}: ${formatCount(point.value)}`}
                      >
                        {point.value > 0 ? (
                          <div
                            className="w-full rounded-t bg-blue-500/80"
                            style={{ height: `${Math.max(4, (point.value / maxHour) * 100)}%` }}
                          />
                        ) : (
                          <div className="w-full h-[2px] rounded-t bg-slate-200/80" />
                        )}
                      </div>
                    ))}
                  </div>
                  <div className="mt-1.5 flex justify-between text-[12px] text-fx-muted">
                    <span>24 h ago</span>
                    <span>now</span>
                  </div>
                </div>
              )}

              <div className="mt-4 grid grid-cols-2 gap-3">
                <Metric label="Retained raw points" value={growth?.approximate ? '—' : formatCount(growth?.total_observations)} hint="Operational signals only" />
                <Metric
                  label="Average raw points / day"
                  value={!growth?.approximate && (growth?.growth_per_day ?? 0) > 0 ? formatCount(growth?.growth_per_day) : '—'}
                  hint="Over retained time span; not disk growth"
                />
                <Metric
                  label="Tenant historian DB"
                  value={formatBytes(growth?.historian_bytes, 2)}
                  hint="On disk, including WAL; deletions may not free space immediately"
                />
                <Metric label="Metadata DB" value={formatBytes(growth?.metadata_bytes, 2)} hint="Whole PostgreSQL database" />
              </div>

              <div className="mt-4 pt-3 border-t border-slate-100 grid grid-cols-2 sm:grid-cols-4 gap-3 text-[12px]">
                <div className="flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-[#0DBA67]" aria-hidden="true" />
                  <span className="text-[#657794]">Recording</span>
                  <span className="font-semibold text-[#111B37] tabular-nums">{formatCount(growth?.recording_active)}</span>
                </div>
                <div className="flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-[#F59E0B]" aria-hidden="true" />
                  <span className="text-[#657794]">Paused</span>
                  <span className="font-semibold text-[#111B37] tabular-nums">{formatCount(growth?.recording_paused)}</span>
                </div>
                <div className="flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-[#EF4444]" aria-hidden="true" />
                  <span className="text-[#657794]">Error</span>
                  <span className="font-semibold text-[#111B37] tabular-nums">{formatCount(growth?.recording_error)}</span>
                </div>
                <div className="flex items-center gap-2" title="Managed recording delivery to the historian; separate from Edge replication">
                  <span className="w-2 h-2 rounded-full bg-[#94A3B8]" aria-hidden="true" />
                  <span className="text-[#657794]">Recording outbox</span>
                  <span className="font-semibold text-[#111B37] tabular-nums">{formatCount(growth?.outbox_pending)}</span>
                  <span className="text-[#94A3B8]">/ {formatCount(growth?.outbox_failed)} failed</span>
                </div>
              </div>
            </section>

            {/* Recent activity — right under the growth panel, so the wide column has no empty gap */}
            <section className="fx-card p-5 border border-[#CBD5E1] bg-white">
              <div className="flex items-center justify-between pb-3 border-b border-slate-100">
                <div>
                  <h3 className={sectionTitle}>Recent activity</h3>

                </div>
                <button
                  type="button"
                  onClick={() => navigate('/factory/structure')}
                  className="text-[12px] font-semibold text-blue-600 hover:text-blue-700 flex items-center"
                >
                  Open hierarchy <ArrowRight className="w-3 h-3 ml-1" aria-hidden="true" />
                </button>
              </div>

              {auditRows === null ? (
                <div className="py-8 text-center text-[#657794] text-[12px]">Loading…</div>
              ) : recentActivities.length === 0 ? (
                <div className="py-8 text-center text-[#657794] text-[12px]">No changes recorded yet.</div>
              ) : (
                <ol className="divide-y divide-slate-100 mt-1">
                  {recentActivities.map(({ row, text: entry }) => (
                    <li key={row.id} className="py-2.5 flex items-start gap-2.5">
                      <span
                        aria-hidden="true"
                        className={`mt-1.5 w-1.5 h-1.5 rounded-full shrink-0 ${
                          entry.tone === 'error'
                            ? 'bg-[#EF4444]'
                            : entry.tone === 'warning'
                              ? 'bg-[#F59E0B]'
                              : entry.tone === 'success'
                                ? 'bg-[#0DBA67]'
                                : 'bg-[#94A3B8]'
                        }`}
                      />
                      <div className="min-w-0 flex-1">
                        <p className="text-[12px] text-[#111B37] break-words">
                          <span className="font-semibold">{entry.actor}</span> {entry.action}
                        </p>
                        <div className="flex items-center justify-between gap-2 text-[11px] text-[#657794] mt-0.5">
                          <span className="truncate" title={entry.detail}>
                            {entry.detail || ''}
                          </span>
                          <time dateTime={row.occurred_at} title={formatTimestamp(row.occurred_at)} className="whitespace-nowrap shrink-0">
                            {timeAgo(row.occurred_at)}
                          </time>
                        </div>
                      </div>
                    </li>
                  ))}
                </ol>
              )}
            </section>
            </div>

            <section className="fx-card p-5 border border-[#CBD5E1] bg-white min-w-0">
              <div className="pb-3 border-b border-slate-100">
                <h3 className={sectionTitle}>Reliability &amp; faults</h3>

              </div>

              <div className="grid grid-cols-2 gap-3 mt-3">
                <Metric label="Disconnects 24 h" value={formatCount(reliability?.disconnects_24h)} />
                <Metric label="Disconnects 7 d" value={formatCount(reliability?.disconnects_7d)} />
                <Metric label="Recoveries 24 h" value={formatCount(reliability?.recoveries_24h)} />
                <Metric
                  label="Historian rejects 24 h"
                  value={formatCount(reliability?.failed_writes_24h)}

                />
              </div>

              <div className="mt-4">
                <div className="flex items-center justify-between">
                  <span className="text-[11px] text-[#657794] uppercase font-semibold">Degraded connections</span>
                  <span className="text-[11px] text-[#657794] tabular-nums">
                    {stats ? conn.degraded : '—'}
                  </span>
                </div>
                {(reliability?.degraded_connections?.length ?? 0) === 0 ? (
                  conn.degraded > 0 || conn.unknown > 0 || connectionLost || !stats ? (
                    <p className="text-[12px] text-[#657794] py-3">
                      {conn.degraded > 0 ? 'Degraded connections reported; individual details unavailable.' : 'Current connection health is incomplete.'}
                    </p>
                  ) : (
                    <div className="flex items-center gap-2 text-[12px] text-emerald-700 py-3">
                      <ShieldCheck className="w-4 h-4 shrink-0" aria-hidden="true" />
                      <span>No degraded connections.</span>
                    </div>
                  )
                ) : (
                  <ul className="divide-y divide-slate-100 mt-1">
                    {(reliability?.degraded_connections || []).map((item) => (
                      <li key={item.id || item.name} className="py-2 min-w-0">
                        <button
                          type="button"
                          onClick={() => navigate('/collector/connections')}
                          className="text-[12px] font-semibold text-[#111B37] hover:text-blue-600 truncate max-w-full text-left"
                        >
                          {item.name || 'Connection'}
                        </button>
                        <div className="text-[11px] text-[#657794] truncate" title={item.last_error || undefined}>
                          {item.last_error || 'No error reported'}
                        </div>
                        <div className="text-[12px] text-fx-muted flex items-center gap-1.5 mt-0.5">
                          <Timer className="w-3 h-3" aria-hidden="true" />
                          {item.last_success_at ? `Last good ${timeAgo(item.last_success_at)}` : 'No successful read yet'}
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </section>
          </div>

        </>
      )}
    </div>
  );
};
