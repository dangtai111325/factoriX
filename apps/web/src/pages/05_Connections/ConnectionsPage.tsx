import { CatalogLayoutToggle, useCatalogLayout } from '../../components/common/CatalogLayout';
import { collectorAccess } from '../../features/collector/collectorAccess';
import { useAuth } from '../../features/auth';
import React, { useEffect, useState, useMemo } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  Plus,
  Search,
  Network,
  MoreVertical,
  Activity,
  Play,
  Pause,
  Edit2,
  Trash2,
  PlusCircle,
  X,
  Loader2,
  CheckCircle2,
  XCircle,
} from 'lucide-react';
import { connectionDisplayState, useApp } from '../../store/AppContext';
import { ConnectionItem, ProtocolType } from '../../types';
import { indexConnectionReadings } from './connectionReadings';
import { ConnectionDetailDrawer } from './ConnectionDetailDrawer';
import { ConnectionFormModal } from './ConnectionFormModal';
import { ConnectionStatusCell } from './connectionStatus';
import { TestResultPanel } from './TestResultPanel';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { Button } from '../../components/common/Button';
import { api, ApiError } from '../../api/client';
import { CommissionResult, runConnectionTest } from '../../lib/commissioning';
import { timeAgo } from '../../lib/format';
import { countLabel } from '../../lib/countLabel';
import { PROTOCOL_LABEL } from '../../lib/protocols';
import { LoadStateNotice } from '../../components/common/LoadStateNotice';
import { useSubmit } from '../../lib/useSubmit';
import { translateApiError } from '../../utils/apiErrors';
import { PauseConnectionDialog } from './PauseConnectionDialog';
import { collectorSiteLabel } from './collectorName';
import { ALL_PROTOCOLS } from './protocolCatalog';
import { getProtocolIcon } from './protocolVisuals';
import { notifyModelChanged } from '../../components/shell/modelSync';
import { notifyCatalogChanged } from '../../lib/catalogSync';
import { useInstallation } from '../../features/installation';

/** Lifecycle answered by the server for a pause / resume, applied until the lists catch up (R1-19). */
type LifecycleOverride = { lifecycleStatus: string; health: string; effectiveHealth: string; version: number };

type KpiFilter = 'all' | 'connected' | 'idle' | 'degraded' | 'paused';

export { getProtocolIcon };

/** R1-41: per-row state of a connection test (queued by "Test all", running, or its result). */
const RowTestState: React.FC<{ queued: boolean; running: boolean; result?: CommissionResult; onOpen: () => void }> = ({
  queued,
  running,
  result,
  onOpen,
}) => {
  if (running) {
    return (
      <div className="mt-1 inline-flex items-center gap-1 text-[12px] font-semibold text-[#134074]" role="status">
        <Loader2 className="w-3 h-3 animate-spin" aria-hidden="true" />
        Testing…
      </div>
    );
  }
  if (queued) return <div className="mt-1 text-[12px] font-semibold text-fx-muted">Test queued</div>;
  if (!result) return null;
  return (
    <button
      type="button"
      onClick={(event) => {
        event.stopPropagation();
        onOpen();
      }}
      className={`mt-1 flex items-center gap-1 text-[12px] font-semibold hover:underline ${result.passed ? 'text-emerald-700' : 'text-red-700'}`}
      title="Show the test result"
    >
      {result.passed ? <CheckCircle2 className="w-3 h-3" aria-hidden="true" /> : <XCircle className="w-3 h-3" aria-hidden="true" />}
      {result.passed ? 'Test passed' : 'Test failed'}
    </button>
  );
};

export const ConnectionsPage: React.FC = () => {
  const { connections: listedConnections, signals, scopedResources, edges, refresh, loadState } = useApp();
  const { capabilities } = useInstallation();
  const { state: authState } = useAuth();
  const access = collectorAccess(authState.status === 'authenticated' ? authState.user.permissions : null, capabilities);
  const readingsFor = useMemo(() => indexConnectionReadings(signals), [signals]);

  // R1-19: after Pause / Resume the row, its menu and the drawer follow the server's answer at once,
  // not the next metadata reload (seconds on a busy appliance, during which the menu still offered
  // the old action). The override is dropped once the reloaded list has caught up.
  const [lifecycleOverride, setLifecycleOverride] = useState<Record<string, LifecycleOverride>>({});
  const [lifecyclePending, setLifecyclePending] = useState<Record<string, 'pause' | 'resume'>>({});
  const [notice, setNotice] = useState<string | null>(null);
  const connections = useMemo(
    () =>
      listedConnections.map((conn) => {
        const ov = lifecycleOverride[conn.id];
        if (!ov || conn.noConnection) return conn;
        const next = { ...conn, lifecycleStatus: ov.lifecycleStatus, health: ov.health, effectiveHealth: ov.effectiveHealth };
        next.status = connectionDisplayState(next);
        return next;
      }),
    [listedConnections, lifecycleOverride],
  );
  useEffect(() => {
    setLifecycleOverride((prev) => {
      const ids = Object.keys(prev);
      if (!ids.length) return prev;
      let changed = false;
      const next = { ...prev };
      for (const id of ids) {
        const listed = listedConnections.find((conn) => conn.id === id);
        if (!listed || ((listed.version ?? 0) >= prev[id].version && listed.lifecycleStatus === prev[id].lifecycleStatus)) {
          delete next[id];
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [listedConnections]);

  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();

  const [selectedConnId, setSelectedConnId] = useState<string | null>(null);
  const [kpiFilter, setKpiFilter] = useState<KpiFilter>('all');
  const view = useCatalogLayout('connections');
  const grid = view.layout === 'grid';
  const Container = grid ? 'div' : 'table';
  const Items = grid ? 'ul' : 'tbody';
  const Row = grid ? 'li' : 'tr';
  const Cell = grid ? 'div' : 'td';
  const [protocolFilter, setProtocolFilter] = useState<ProtocolType | 'all'>('all');
  const [searchTerm, setSearchTerm] = useState('');

  const [isFormOpen, setIsFormOpen] = useState(false);
  const [editingConn, setEditingConn] = useState<ConnectionItem | null>(null);
  const [archivingConn, setArchivingConn] = useState<ConnectionItem | null>(null);
  const [activeMenuId, setActiveMenuId] = useState<string | null>(null);
  const [menuPos, setMenuPos] = useState<{ top: number; left: number } | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  // R3-CN-02: pausing is confirmed in a dialog that states the impact.
  const [pausingConn, setPausingConn] = useState<ConnectionItem | null>(null);
  const [dialogError, setDialogError] = useState<string | null>(null);

  // Real collector test results, per connection.
  const [testing, setTesting] = useState<Record<string, boolean>>({});
  // R1-41: "Test all" shows its progress on every row (queued / testing / result).
  const [testQueued, setTestQueued] = useState<Record<string, boolean>>({});
  const [testAllProgress, setTestAllProgress] = useState<{ done: number; total: number } | null>(null);
  const [testResults, setTestResults] = useState<Record<string, CommissionResult>>({});
  const [testPanelId, setTestPanelId] = useState<string | null>(null);

  useEffect(() => {
    const qId = searchParams.get('connectionId');
    if (qId) setSelectedConnId(qId);
  }, [searchParams]);

  useEffect(() => {
    if (!activeMenuId) return;
    const close = () => setActiveMenuId(null);
    window.addEventListener('click', close);
    return () => window.removeEventListener('click', close);
  }, [activeMenuId]);

  const selectedConn = useMemo(() => connections.find((c) => c.id === selectedConnId) || null, [connections, selectedConnId]);

  const counts = useMemo(() => {
    const out: Record<KpiFilter, number> = { all: connections.length, connected: 0, idle: 0, degraded: 0, paused: 0 };
    connections.forEach((c) => {
      // R3-OV-01: while the appliance cannot be reached the state is unknown, not a problem to count.
      if (c.noConnection) return;
      if (c.status === 'connected') out.connected += 1;
      else if (c.status === 'idle') out.idle += 1;
      else if (c.status === 'paused') out.paused += 1;
      else out.degraded += 1;
    });
    return out;
  }, [connections]);

  const filteredConnections = useMemo(() => {
    const q = searchTerm.trim().toLowerCase();
    return connections.filter((conn) => {
      if (protocolFilter !== 'all' && conn.protocol !== protocolFilter) return false;
      if (kpiFilter === 'connected' && conn.status !== 'connected') return false;
      if (kpiFilter === 'idle' && conn.status !== 'idle') return false;
      if (kpiFilter === 'paused' && conn.status !== 'paused') return false;
      if (kpiFilter === 'degraded' && (conn.noConnection || !(conn.status === 'degraded' || conn.status === 'unknown'))) return false;
      if (q) {
        const hay = [
          conn.name,
          conn.endpoint,
          conn.protocol,
          conn.originLabel,
          conn.originInstallationId,
          conn.edgeName,
          conn.edgeId,
          conn.linkStatus,
        ]
          .filter(Boolean)
          .join(' ')
          .toLowerCase();
        return hay.includes(q);
      }
      return true;
    });
  }, [connections, protocolFilter, kpiFilter, searchTerm]);

  const edgeName = (conn: ConnectionItem) => conn.edgeName || edges.find((e) => e.id === conn.edgeId)?.name || '—';

  const handleTest = async (id: string) => {
    // In-flight guard per connection: a second click while the test runs is ignored.
    if (testing[id]) return;
    setTestPanelId(id);
    setTesting((prev) => ({ ...prev, [id]: true }));
    try {
      const result = await runConnectionTest(id, { mode: 'CONNECTIVITY' });
      setTestResults((prev) => ({ ...prev, [id]: result }));
    } finally {
      setTesting((prev) => ({ ...prev, [id]: false }));
    }
  };

  /**
   * "Test all shown": tests every connection the filters show, two at a time, instead of opening the
   * menu of each one. Results land in the same per-connection result store (drawer / panel).
   */
  const testAll = useSubmit(async (ids: string[]) => {
    const queue = ids.filter((id) => !testing[id]);
    setTestPanelId(null);
    // Earlier results of the tested rows are cleared so each row shows this run's outcome.
    setTestResults((prev) => {
      const next = { ...prev };
      queue.forEach((id) => delete next[id]);
      return next;
    });
    setTestQueued((prev) => ({ ...prev, ...Object.fromEntries(queue.map((id) => [id, true])) }));
    setTestAllProgress({ done: 0, total: queue.length });
    let next = 0;
    let done = 0;
    const worker = async () => {
      while (next < queue.length) {
        const id = queue[next++];
        setTestQueued((prev) => ({ ...prev, [id]: false }));
        setTesting((prev) => ({ ...prev, [id]: true }));
        try {
          const result = await runConnectionTest(id, { mode: 'CONNECTIVITY' });
          setTestResults((prev) => ({ ...prev, [id]: result }));
        } finally {
          done += 1;
          setTestAllProgress({ done, total: queue.length });
          setTesting((prev) => ({ ...prev, [id]: false }));
        }
      }
    };
    try {
      // Three tests at a time: each waits on its own source; the rows show which one runs.
      await Promise.all([worker(), worker(), worker()]);
    } finally {
      setTestQueued({});
      setTestAllProgress(null);
    }
  });
  const testableConnections = useMemo(() => filteredConnections.filter((c) => !c.readOnly), [filteredConnections]);
  const testedShown = testableConnections.filter((c) => testResults[c.id] && !testing[c.id]);
  const failedShown = testedShown.filter((c) => !testResults[c.id].passed);

  /**
   * Pause / resume, one request at a time (a double click sends one request). The server's answer
   * updates the row at once; the lists reload behind it.
   */
  const lifecycle = useSubmit(async (conn: ConnectionItem, action: 'pause' | 'resume'): Promise<boolean> => {
    setLifecyclePending((prev) => ({ ...prev, [conn.id]: action }));
    try {
      const row = await api<Record<string, unknown>>(`/api/v1/connections/${encodeURIComponent(conn.id)}/${action}`, { method: 'POST' });
      const status = String(row?.status || (action === 'pause' ? 'PAUSED' : 'ACTIVE')).toUpperCase();
      const health = String(row?.health || (action === 'pause' ? 'PAUSED' : 'UNKNOWN')).toUpperCase();
      setLifecycleOverride((prev) => ({
        ...prev,
        [conn.id]: {
          lifecycleStatus: status,
          health,
          effectiveHealth: String(row?.effective_health || health).toUpperCase(),
          version: Number(row?.version || (conn.version ?? 0) + 1),
        },
      }));
      setNotice(
        action === 'pause'
          ? `Paused "${conn.name}". Use Resume in its menu ⋮ or in its details to collect again.`
          : `Resumed "${conn.name}". It shows Connected again once the first new data arrives.`,
      );
      notifyModelChanged('connection');
      notifyCatalogChanged('connections', 'signals');
      void refresh().catch((error) => console.warn(`Refresh after ${action} failed`, error));
      return true;
    } catch (error) {
      const message = `Could not ${action} "${conn.name}": ${translateApiError(error)}`;
      if (action === 'pause') setDialogError(message);
      else setActionError(message);
      return false;
    } finally {
      setLifecyclePending((prev) => {
        const next = { ...prev };
        delete next[conn.id];
        return next;
      });
    }
  });

  const handlePauseResume = (conn: ConnectionItem) => {
    setActionError(null);
    setNotice(null);
    if (lifecyclePending[conn.id] || lifecycle.isRunning()) return;
    if (conn.lifecycleStatus === 'PAUSED') {
      void lifecycle.run(conn, 'resume');
      return;
    }
    setDialogError(null);
    setPausingConn(conn);
  };

  const confirmPause = async (conn: ConnectionItem) => {
    const ok = await lifecycle.run(conn, 'pause');
    if (ok) setPausingConn(null);
  };

  const handleArchive = async () => {
    const conn = archivingConn;
    if (!conn) return;
    setActionError(null);
    try {
      if (conn.lifecycleStatus !== 'PAUSED' && conn.lifecycleStatus !== 'DRAFT') {
        await api(`/api/v1/connections/${encodeURIComponent(conn.id)}/pause`, { method: 'POST' });
      }
      await api(`/api/v1/connections/${encodeURIComponent(conn.id)}`, { method: 'DELETE' });
      setArchivingConn(null);
      notifyModelChanged('connection');
      notifyCatalogChanged('connections', 'signals');
      if (selectedConnId === conn.id) {
        setSelectedConnId(null);
        setSearchParams({});
      }
      await refresh().catch((error) => console.warn('Refresh after archive failed', error));
    } catch (error) {
      setArchivingConn(null);
      const message = error instanceof ApiError || error instanceof Error ? translateApiError(error) : 'request failed';
      setActionError(`Could not archive "${conn.name}": ${message}`);
      await refresh().catch((refreshError) => console.warn('Refresh after a failed archive failed', refreshError));
    }
  };

  const openEdit = (conn: ConnectionItem) => {
    setEditingConn(conn);
    setIsFormOpen(true);
  };

  const panelConn = testPanelId ? connections.find((c) => c.id === testPanelId) : null;

  const isCenterReadOnly = !capabilities.can_collect_ot;

  if (!access.canRead) return <p role="alert">Connection access is required.</p>;

  return (
    <div className="space-y-4 animate-in fade-in duration-200 pb-8">
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h1 className="text-[20px] font-bold text-[#111B37]">Data Connections</h1>
        </div>
        {access.canConfigure && (
          <Button
            variant="primary"
            size="lg"
            className="shrink-0 self-start md:self-auto"
            icon={<Plus className="w-4 h-4" />}
            onClick={() => {
              setEditingConn(null);
              setIsFormOpen(true);
            }}
          >
            New connection
          </Button>
        )}
      </div>

      {isCenterReadOnly && (
        <div role="status" className="p-3 rounded-xl bg-blue-50/80 border border-blue-200 text-xs text-[#134074]">
          Local OT acquisition runs autonomously on each Edge installation. Mirrored Edge connections shown here are read-only.
        </div>
      )}

      {notice && !actionError && (
        <div role="status" className="p-3 rounded-xl bg-[#EFF6FF] border border-[#BFDBFE] text-xs text-[#134074] flex items-center justify-between gap-2">
          <span>{notice}</span>
          <button type="button" aria-label="Dismiss" onClick={() => setNotice(null)} className="text-[#134074]/70 hover:text-[#134074]">
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      {actionError && (
        <div role="alert" className="p-3 rounded-xl bg-red-50 border border-red-200 text-xs text-red-700 flex items-center justify-between gap-2">
          <span>{actionError}</span>
          <button type="button" aria-label="Dismiss" onClick={() => setActionError(null)} className="text-red-500 hover:text-red-700">
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
        {([
          { key: 'all', label: 'Total', color: 'text-[#0B2545]' },
          { key: 'connected', label: 'Connected', color: 'text-[#10B981]' },
          { key: 'idle', label: 'Idle', color: 'text-[#64748B]' },
          { key: 'degraded', label: 'Needs attention', color: 'text-[#EF4444]' },
          { key: 'paused', label: 'Paused', color: 'text-[#475569]' },
        ] as const).map((kpi) => {
          const active = kpiFilter === kpi.key;
          return (
            <button
              key={kpi.key}
              type="button"
              aria-pressed={active}
              onClick={() => setKpiFilter(kpi.key)}
              className={`p-3.5 rounded-2xl border text-left transition-all ${
                active ? 'bg-white border-[#134074] ring-2 ring-[#134074]/10 shadow-sm' : 'bg-white border-[#E2E8F0] hover:border-[#CBD5E1]'
              }`}
            >
              <div className="text-[11px] font-bold text-[#64748B] uppercase tracking-wider truncate">{kpi.label}</div>
              <div className={`text-2xl font-black mt-1 font-mono ${kpi.color}`}>{counts[kpi.key]}</div>
            </button>
          );
        })}
      </div>

      <div className="flex flex-col sm:flex-row sm:flex-wrap sm:items-center gap-2">
        <div className="flex items-center gap-2 px-3 py-1.5 rounded-xl border border-[#CBD5E1] bg-white text-xs shadow-sm w-full sm:w-64">
          <Search className="w-3.5 h-3.5 text-[#64748B]" />
          <input
            type="text"
            aria-label="Search connections"
            placeholder="Search connections…"
            value={searchTerm}
            onChange={(e) => setSearchTerm(e.target.value)}
            className="w-full text-xs font-medium text-[#0B2545] outline-none placeholder:text-fx-placeholder"
          />
        </div>
        {access.canOperate && (
          <button
            type="button"
            disabled={testAll.pending || testableConnections.length === 0}
            onClick={() => void testAll.run(testableConnections.map((c) => c.id))}
            title={
              testableConnections.length
                ? 'Test reachability and authentication of every editable connection shown'
                : filteredConnections.length ? 'Mirrored Edge connections are read-only and cannot be tested from Center'
                : 'No connections are shown to test'
            }
            className="sm:order-last sm:ml-auto py-1.5 px-3 rounded-xl border border-[#CBD5E1] bg-white text-xs font-bold text-[#134074] flex items-center justify-center gap-1.5 shadow-sm hover:border-[#134074] disabled:opacity-50"
          >
            <Activity className="w-3.5 h-3.5" />
            {testAll.pending
              ? testAllProgress
                ? `Testing… ${testAllProgress.done} of ${testAllProgress.total} done`
                : 'Testing…'
              : `Test all shown (${testableConnections.length})`}
          </button>
        )}
        <CatalogLayoutToggle label="Connection view" {...view} />
        <select
          aria-label="Filter by protocol"
          value={protocolFilter}
          onChange={(event) => setProtocolFilter(event.target.value as ProtocolType | 'all')}
          className="min-w-0 max-w-full rounded-xl border border-[#CBD5E1] bg-white px-2.5 py-1.5 text-xs font-semibold text-[#0B2545] shadow-sm focus-visible:ring-2 focus-visible:ring-blue-500"
        >
          <option value="all">All protocols ({connections.length})</option>
          {ALL_PROTOCOLS.map((protocol) => {
            const count = connections.filter((connection) => connection.protocol === protocol).length;
            return <option key={protocol} value={protocol}>{PROTOCOL_LABEL[protocol]}{count ? ` (${count})` : ''}</option>;
          })}
        </select>
        {(protocolFilter !== 'all' || kpiFilter !== 'all' || searchTerm.trim()) && (
          <button type="button" className="self-start whitespace-nowrap rounded-lg px-2 py-1.5 text-xs font-semibold text-[#134074] hover:bg-slate-100 sm:self-auto" onClick={() => { setProtocolFilter('all'); setKpiFilter('all'); setSearchTerm(''); }}>
            Reset filters
          </button>
        )}
      </div>

      {!testAll.pending && testedShown.length > 1 && !panelConn && (
        <div role="status" className={`p-3 rounded-xl border text-xs ${failedShown.length ? 'bg-amber-50 border-amber-200 text-amber-900' : 'bg-emerald-50 border-emerald-200 text-emerald-900'}`}>
          <span className="font-bold">
            {testedShown.length - failedShown.length} of {testedShown.length} connections passed the test.
          </span>
          {failedShown.length > 0 && (
            <span>
              {' '}Failed:{' '}
              {failedShown.map((c, index) => (
                <React.Fragment key={c.id}>
                  {index > 0 && ', '}
                  <button type="button" onClick={() => setTestPanelId(c.id)} className="font-semibold underline hover:no-underline">
                    {c.name}
                  </button>
                </React.Fragment>
              ))}
            </span>
          )}
        </div>
      )}

      {panelConn && (testing[panelConn.id] || testResults[panelConn.id]) && (
        <div className="bg-white rounded-2xl border border-[#E2E8F0] shadow-sm p-3 space-y-2">
          <div className="flex items-center justify-between text-xs">
            <span className="font-bold text-[#0B2545]">Test result · {panelConn.name}</span>
            <button type="button" aria-label="Close test result" onClick={() => setTestPanelId(null)} className="text-[#64748B] hover:text-[#0B2545]">
              <X className="w-4 h-4" />
            </button>
          </div>
          <TestResultPanel
            running={testing[panelConn.id]}
            runningLabel="The collector is testing reachability and authentication…"
            result={testResults[panelConn.id] || null}
            successLabel="The collector reached the endpoint"
          />
          {access.canConfigure && !panelConn.readOnly && !testing[panelConn.id] && testResults[panelConn.id] && (
            <div className="flex flex-wrap gap-3 text-xs font-semibold text-blue-700">
              <button type="button" className="underline" onClick={() => openEdit(panelConn)}>Edit connection</button>
              {testResults[panelConn.id].passed && (
                <button type="button" className="underline" onClick={() => navigate(`/collector/add-data?connectionId=${encodeURIComponent(panelConn.id)}`)}>
                  Add Data and verify a field
                </button>
              )}
            </div>
          )}
        </div>
      )}

      <div className="bg-white rounded-2xl border border-[#E2E8F0] shadow-sm overflow-visible">
        {loadState !== 'ready' ? (
          <LoadStateNotice subject="the connections" />
        ) : filteredConnections.length === 0 ? (
          <div role="status" className="space-y-3 px-4 py-8 text-center sm:py-12">
            <div className="w-12 h-12 rounded-full bg-[#F1F5F9] flex items-center justify-center mx-auto text-[#64748B]">
              <Network className="w-6 h-6" />
            </div>
            <h3 className="text-sm font-bold text-[#0B2545]">{connections.length ? 'No connections found' : 'No connections yet'}</h3>
            <p className="mx-auto max-w-sm text-xs leading-relaxed text-fx-muted">
              {connections.length ? 'Reset the filters to see all available connections.'
                : access.canConfigure ? 'Choose New connection to connect a data source.'
                : isCenterReadOnly ? 'Connections appear when an Edge installation shares its catalog.'
                : 'No connections are available to this account.'}
            </p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <Container className={grid ? 'p-3 text-left text-xs' : 'w-full min-w-[820px] text-left text-xs border-collapse'}>
              {!grid && <thead>
                <tr className="border-b border-[#E2E8F0] bg-[#F8FAFC] text-[11px] font-bold text-[#475569] uppercase tracking-wider">
                  <th className="py-3 px-4">Name & Protocol</th>
                  <th className="py-3 px-4">Endpoint</th>
                  <th className="py-3 px-4" title="Site whose built-in collector reads this connection">Collector site</th>
                  <th className="py-3 px-4">Signals</th>
                  <th className="py-3 px-4" title="Most recent acquisition among visible signals on this connection">Last signal read</th>
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>}
              <Items aria-label="Connections" className={grid ? 'grid grid-cols-1 gap-4 md:grid-cols-2 2xl:grid-cols-3' : 'divide-y divide-[#F1F5F9]'}>
                {filteredConnections.map((conn) => (
                  <Row
                    key={conn.id}
                    onClick={() => {
                      setSelectedConnId(conn.id);
                      setSearchParams({ connectionId: conn.id });
                    }}
                    className={grid
                      ? 'group grid min-w-0 cursor-pointer grid-cols-[minmax(0,1fr)_auto] items-center gap-2 rounded-xl border border-fx-border bg-white p-4 shadow-sm hover:border-slate-400'
                      : 'hover:bg-[#F8FAFC] cursor-pointer transition-colors group'}
                  >
                    <Cell className={grid ? 'col-span-2 min-w-0' : 'py-3.5 px-4'}>
                      <div className="flex min-w-0 items-center gap-2.5">
                        <div className="p-1.5 rounded-lg bg-[#F1F5F9]">{getProtocolIcon(conn.protocol)}</div>
                        <div className="min-w-0">
                          <div className="font-bold text-[#0B2545] group-hover:text-[#134074] transition-colors flex flex-wrap items-center gap-1.5">
                            <button type="button" className="text-left [overflow-wrap:anywhere] hover:underline"
                              aria-label={`Open ${conn.name}`}>{conn.name}</button>
                            {conn.originLabel && (
                              <span
                                className="px-1.5 py-0.5 rounded bg-slate-100 text-[10px] font-semibold text-slate-600"
                                title={[conn.originInstallationId ? `Origin installation ${conn.originInstallationId}` : '', conn.fleetInstallationId ? `Fleet ${conn.fleetInstallationId}` : '']
                                  .filter(Boolean)
                                  .join(' · ')}
                              >
                                Edge: {conn.originLabel}
                              </span>
                            )}
                            {conn.mirrored && conn.linkStatus && (
                              <span
                                className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                                  conn.linkStatus === 'ONLINE'
                                    ? 'bg-emerald-50 text-emerald-700'
                                    : conn.linkStatus === 'OFFLINE'
                                      ? 'bg-slate-100 text-slate-600'
                                      : 'bg-amber-50 text-amber-700'
                                }`}
                              >
                                {conn.linkStatus}
                              </span>
                            )}
                          </div>
                          <div className="text-[12px] font-mono text-fx-muted">{PROTOCOL_LABEL[conn.protocol]}</div>
                        </div>
                      </div>
                    </Cell>
                    <Cell className={grid ? 'col-span-2 truncate font-mono text-fx-muted' : 'py-3.5 px-4 font-mono text-xs text-[#475569] break-all max-w-[280px]'} title={conn.endpoint}>
                      {conn.endpoint}
                    </Cell>
                    <Cell className={grid ? 'col-span-2 flex min-w-0 justify-between gap-2 text-right font-semibold text-fx-body' : 'py-3.5 px-4 text-xs font-semibold text-[#0B2545]'} title={edgeName(conn)}>
                      {grid && <span className="shrink-0 font-normal text-fx-muted">Collector site</span>}
                      <span className="min-w-0 [overflow-wrap:anywhere]">{collectorSiteLabel(edgeName(conn))}</span>
                    </Cell>
                    <Cell className={grid ? 'col-span-2 flex min-w-0 justify-between gap-2 text-right font-semibold text-fx-body' : 'py-3.5 px-4 font-mono font-bold text-xs text-[#0B2545]'} title={conn.readOnly && conn.signalsCount === 0 ? 'No signal-to-connection catalog links replicated yet' : undefined}>
                      {grid && <span className="shrink-0 font-normal text-fx-muted">Signals</span>}
                      <span className="min-w-0 [overflow-wrap:anywhere]">{conn.readOnly && conn.signalsCount === 0 ? '—' : conn.signalsCount}</span>
                    </Cell>
                    <Cell className={grid ? 'col-span-2 flex min-w-0 justify-between gap-2 text-right font-semibold text-fx-body' : 'py-3.5 px-4 text-xs text-[#64748B]'} title={readingsFor(conn)?.lastRead || 'No reading available for visible signals'}>
                      {grid && <span className="shrink-0 font-normal text-fx-muted">Last signal read</span>}
                      <span className="min-w-0 [overflow-wrap:anywhere]">{timeAgo(readingsFor(conn)?.lastRead)}</span>
                    </Cell>
                    <Cell className={grid ? 'min-w-0 pt-1' : 'py-3.5 px-4'}>
                      {lifecyclePending[conn.id] ? (
                        <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-[#475569]" role="status">
                          <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
                          {lifecyclePending[conn.id] === 'pause' ? 'Pausing…' : 'Resuming…'}
                        </span>
                      ) : (
                        <ConnectionStatusCell conn={conn} compact />
                      )}
                      <RowTestState
                        queued={Boolean(testQueued[conn.id])}
                        running={Boolean(testing[conn.id])}
                        result={testResults[conn.id]}
                        onOpen={() => setTestPanelId(conn.id)}
                      />
                    </Cell>
                    <Cell className={grid ? 'pt-1 text-right' : 'py-3.5 px-4 text-right'} onClick={(e: React.MouseEvent) => e.stopPropagation()}>
                      {conn.readOnly || (!access.canConfigure && !access.canOperate) ? (
                        <span className="inline-flex flex-wrap items-center justify-end gap-2">
                          <span className="text-[11px] font-semibold text-[#64748B]">Read-only</span>
                          {conn.mirrored && conn.edgeId && (
                            <button
                              type="button"
                              onClick={(event) => {
                                event.stopPropagation();
                                if (conn.edgeId) navigate(`/edge/instances/${encodeURIComponent(conn.edgeId)}`);
                              }}
                              className="text-[11px] font-semibold text-blue-600 hover:text-blue-700 hover:underline"
                            >
                              Open Edge
                            </button>
                          )}
                        </span>
                      ) : (
                      <div className="relative inline-block">
                        <button
                          type="button"
                          aria-label={`Actions for ${conn.name}`}
                          aria-haspopup="menu"
                          aria-expanded={activeMenuId === conn.id}
                          onClick={(e) => {
                            e.stopPropagation();
                            if (activeMenuId === conn.id) {
                              setActiveMenuId(null);
                              setMenuPos(null);
                            } else {
                              const rect = (e.currentTarget as HTMLButtonElement).getBoundingClientRect();
                              const menuW = 208;
                              const menuH = 220;
                              const left = Math.max(8, Math.min(rect.right - menuW, window.innerWidth - menuW - 8));
                              const top = rect.bottom + 4 + menuH > window.innerHeight ? Math.max(8, rect.top - menuH - 4) : rect.bottom + 4;
                              setMenuPos({ top, left });
                              setActiveMenuId(conn.id);
                            }
                          }}
                          className="p-1.5 rounded-lg text-[#64748B] hover:text-[#0B2545] hover:bg-[#E2E8F0] transition-colors"
                        >
                          <MoreVertical className="w-4 h-4" />
                        </button>
                        {activeMenuId === conn.id &&
                          menuPos &&
                          createPortal(
                            <div
                              role="menu"
                              onClick={(e: React.MouseEvent) => e.stopPropagation()}
                              style={{ position: 'fixed', top: menuPos.top, left: menuPos.left }}
                              className="w-52 bg-white border border-[#CBD5E1] rounded-xl shadow-xl z-50 p-1 space-y-0.5 text-left text-xs font-semibold"
                            >
                              {access.canOperate && (
                              <button type="button" role="menuitem" onClick={() => { setActiveMenuId(null); void handleTest(conn.id); }} className="w-full px-3 py-1.5 rounded-lg hover:bg-[#F1F5FA] text-[#0B2545] flex items-center gap-2">
                                <Activity className="w-3.5 h-3.5 text-[#134074]" />
                                <span>Test connection</span>
                              </button>
                              )}
                              {access.canConfigure && (<>
                              <button type="button" role="menuitem" onClick={() => { setActiveMenuId(null); navigate(`/collector/add-data?connectionId=${encodeURIComponent(conn.id)}`); }} className="w-full px-3 py-1.5 rounded-lg hover:bg-[#F1F5FA] text-[#0B2545] flex items-center gap-2">
                                <PlusCircle className="w-3.5 h-3.5 text-[#10B981]" />
                                <span>Add data from this</span>
                              </button>
                              <button type="button" role="menuitem" onClick={() => { setActiveMenuId(null); openEdit(conn); }} className="w-full px-3 py-1.5 rounded-lg hover:bg-[#F1F5FA] text-[#0B2545] flex items-center gap-2">
                                <Edit2 className="w-3.5 h-3.5 text-[#64748B]" />
                                <span>Edit</span>
                              </button>
                              </>)}
                              {access.canOperate && (
                              <button type="button" role="menuitem" disabled={lifecycle.pending} onClick={() => { setActiveMenuId(null); handlePauseResume(conn); }} className="w-full px-3 py-1.5 rounded-lg hover:bg-[#F1F5FA] text-[#0B2545] flex items-center gap-2 disabled:opacity-50">
                                {conn.lifecycleStatus === 'PAUSED' ? <Play className="w-3.5 h-3.5 text-[#10B981]" /> : <Pause className="w-3.5 h-3.5 text-[#64748B]" />}
                                <span>
                                  {lifecyclePending[conn.id]
                                    ? lifecyclePending[conn.id] === 'pause' ? 'Pausing…' : 'Resuming…'
                                    : conn.lifecycleStatus === 'PAUSED' ? 'Resume' : 'Pause…'}
                                </span>
                              </button>
                              )}
                              {access.canConfigure && (<>
                              <div className="h-px bg-[#F1F5F9] my-1" />
                              <button type="button" role="menuitem" onClick={() => { setActiveMenuId(null); setArchivingConn(conn); }} className="w-full px-3 py-1.5 rounded-lg hover:bg-red-50 text-red-600 flex items-center gap-2">
                                <Trash2 className="w-3.5 h-3.5" />
                                <span>Archive</span>
                              </button>
                              </>)}
                            </div>,
                            document.body,
                          )}
                      </div>
                      )}
                    </Cell>
                  </Row>
                ))}
              </Items>
            </Container>
          </div>
        )}
      </div>

      {selectedConn && (
        <ConnectionDetailDrawer
          connection={selectedConn}
          signals={readingsFor(selectedConn)?.signals ?? []}
          lastRead={readingsFor(selectedConn)?.lastRead}
          resources={scopedResources}
          edgeName={edgeName(selectedConn)}
          testing={Boolean(testing[selectedConn.id])}
          testResult={testResults[selectedConn.id] || null}
          onClose={() => {
            setSelectedConnId(null);
            setSearchParams({});
          }}
          onTest={(id) => void handleTest(id)}
          onPauseResume={handlePauseResume}
          pauseBusy={lifecycle.pending}
          canConfigure={access.canConfigure}
          canOperate={access.canOperate}
          onEdit={openEdit}
          onJobsChanged={() => {
            notifyModelChanged('connection');
            notifyCatalogChanged('connections', 'signals');
            void refresh().catch((error) => console.warn('Refresh after a Job change failed', error));
          }}
        />
      )}

      <ConnectionFormModal
        isOpen={access.canConfigure && isFormOpen}
        onClose={() => setIsFormOpen(false)}
        connectionToEdit={editingConn}
        onSuccess={() => {
          notifyModelChanged('connection');
          notifyCatalogChanged('connections', 'signals');
          void refresh();
        }}
        edges={edges}
      />

      <ConfirmDialog
        isOpen={access.canConfigure && Boolean(archivingConn)}
        title={`Archive "${archivingConn?.name}"?`}
        message={archivingConn?.signalsCount
          ? `Pausing this connection stops data collection for ${countLabel(archivingConn.signalsCount, 'signal')} before archiving.`
          : 'This connection will be paused and archived.'}
        confirmText="Pause and archive"
        busyLabel="Archiving…"
        cancelText="Cancel"
        variant="danger"
        onConfirm={handleArchive}
        onCancel={() => setArchivingConn(null)}
      />

      <PauseConnectionDialog
        connection={pausingConn}
        signals={signals}
        error={dialogError}
        onConfirm={confirmPause}
        onCancel={() => setPausingConn(null)}
      />
    </div>
  );
};
