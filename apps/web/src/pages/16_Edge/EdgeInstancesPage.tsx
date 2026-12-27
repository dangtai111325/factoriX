import { deliveryLabel, displayState, fleetDisplayNames, fleetSampleAges, historyApplied, stamp } from './edgePresentation';
import { CatalogLayoutToggle, useCatalogLayout } from '../../components/common/CatalogLayout';
import { useReplicationAccess } from './useReplicationAccess';
import { useStatusRefresh } from './useStatusRefresh';
import React, { useCallback, useState } from 'react';
import { KeyRound, Plus, RefreshCw } from 'lucide-react';
import { Link, useNavigate } from 'react-router-dom';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { SearchField } from '../../components/common/SearchPicker';
import { ModalPortal } from '../../components/modals/ModalPortal';
import { useApp } from '../../store/AppContext';
import { useInstallation } from '../../features/installation';
import {
  createCenterPairingCode,
  listFleetEdges,
  type FleetEdgeItem,
  type FleetSummary,
  type PairingCodeResponse,
} from '../../features/edge';
import { translateApiError } from '../../utils/apiErrors';
import { notifyCatalogChanged } from '../../lib/catalogSync';
import { AddEdgeDialog } from './AddEdgeDialog';

function linkBadgeVariant(status: string): 'good' | 'warning' | 'error' | 'neutral' {
  if (status === 'ONLINE') return 'good';
  if (status === 'PAIRING') return 'warning';
  if (status === 'OFFLINE' || status === 'REVOKED' || status === 'AUTH_ERROR') return 'error';
  return 'neutral';
}

export const EdgeInstancesPage: React.FC = () => {
  const { manageFleet } = useReplicationAccess();
  const navigate = useNavigate();
  const { capabilities } = useInstallation();

  const [items, setItems] = useState<FleetEdgeItem[]>([]);
  const { installationSignalStates, latestValuesLoaded } = useApp();
  const sampleAges = React.useMemo(
    () => fleetSampleAges(items, installationSignalStates, latestValuesLoaded),
    [items, installationSignalStates, latestValuesLoaded],
  );
  const [summary, setSummary] = useState<FleetSummary>({ total: 0, online: 0, offline: 0, catching_up: 0, revoked: 0 });
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<string | null>(null);

  const [search, setSearch] = useState('');
  const [linkFilter, setLinkFilter] = useState('ALL');
  const [syncFilter, setSyncFilter] = useState('ALL');
  const view = useCatalogLayout('edges');
  const [offset, setOffset] = useState(0);
  const limit = 50;

  const [addOpen, setAddOpen] = useState(false);
  const [inviteOpen, setInviteOpen] = useState(false);
  const [invite, setInvite] = useState<PairingCodeResponse | null>(null);

  const read = useCallback(async () => {
    const res = await listFleetEdges({
      q: search.trim() || undefined, link_status: linkFilter, sync_state: syncFilter, limit, offset,
    });
    return () => {
      if (offset && offset >= res.total) {
        setOffset(Math.max(0, Math.floor((res.total - 1) / limit) * limit));
        return;
      }
      setItems(res.items);
      setSummary(res.summary);
      setTotal(res.total);
    };
  }, [search, linkFilter, syncFilter, offset]);
  const { load, loading, refreshStatus, failure } = useStatusRefresh(read, addOpen || inviteOpen, 200);

  if (!capabilities.can_manage_fleet) {
    return (
      <div className="max-w-2xl mx-auto py-12">
        <Card className="p-6 space-y-3">
          <h1 className="fx-page-title">Edge Instances Require Center Role</h1>
          <p className="text-[13px] text-[#657794]">
            This installation is an Edge node. Manage its Center link from Center Connection.
          </p>
          <Button variant="primary" onClick={() => navigate('/edge/connection')}>Go to Center Connection</Button>
        </Card>
      </div>
    );
  }

  const names = fleetDisplayNames(items);
  const filtered = !!search.trim() || linkFilter !== 'ALL' || syncFilter !== 'ALL';

  const handleCenterInvite = async () => {
    try {
      const res = await createCenterPairingCode();
      notifyCatalogChanged('edge');
      setInvite(res);
      setInviteOpen(true);
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not create Center pairing code.');
    }
  };

  return (
    <div className="space-y-5 pb-10 animate-in fade-in duration-200">
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
        <div>
          <h1 className="fx-page-title">Edge Instances</h1>
        </div>
        {manageFleet && (
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" icon={<KeyRound className="w-4 h-4" />} onClick={() => void handleCenterInvite()}>
              Generate Center pairing code
            </Button>
            <Button variant="primary" icon={<Plus className="w-4 h-4" />} onClick={() => setAddOpen(true)}>
              Add Edge
            </Button>
          </div>
        )}
      </div>

      {refreshStatus}
      {error && (
        <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-2.5 text-[13px] text-red-700">
          {error}
        </div>
      )}

      {/* Summary KPI cards */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3" aria-busy={loading}>
        {[
          { label: 'Total paired', val: summary.total, filter: 'ALL', color: 'text-[#111B37]' },
          { label: 'Online', val: summary.online, filter: 'ONLINE', color: 'text-emerald-700' },
          { label: 'Offline', val: summary.offline, filter: 'OFFLINE', color: 'text-red-600' },
          { label: 'Revoked', val: summary.revoked, filter: 'REVOKED', color: 'text-[#657794]' },
        ].map((kpi) => (
          <button
            key={kpi.label}
            aria-pressed={linkFilter === kpi.filter}
            type="button"
            onClick={() => {
              setLinkFilter(kpi.filter);
              setOffset(0);
            }}
            className={`rounded-2xl border p-3 sm:p-4 text-left bg-white transition-all ${
              linkFilter === kpi.filter ? 'border-[#0B2545] ring-2 ring-[#0B2545]/10' : 'border-[#E3EAF3] hover:border-[#CBD5E1]'
            }`}
          >
            <div className="text-[12px] font-bold uppercase tracking-wide text-fx-muted">{kpi.label}</div>
            <div className={`text-2xl font-black mt-1 font-mono ${kpi.color}`}>{loading || failure ? '—' : kpi.val}</div>
          </button>
        ))}
      </div>

      {/* Filters */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex-1 min-w-[220px]">
          <SearchField label="Search Edge installations" value={search}
            onChange={value => { setSearch(value); setOffset(0); }}
            placeholder="Search name, address, or alias…" />
        </div>
        <select
          aria-label="Filter by link status"
          value={linkFilter}
          onChange={(e) => {
            setLinkFilter(e.target.value);
            setOffset(0);
          }}
          className="fx-input h-9 w-auto max-w-full"
        >
          <option value="ALL">Link: All</option>
          <option value="ONLINE">Online</option>
          <option value="OFFLINE">Offline</option>
          <option value="REVOKED">Revoked</option>
        </select>
        <select
          aria-label="Filter by sync state"
          value={syncFilter}
          onChange={(e) => {
            setSyncFilter(e.target.value);
            setOffset(0);
          }}
          className="fx-input h-9 w-auto max-w-full"
        >
          <option value="ALL">Sync: All</option>
          <option value="UP_TO_DATE">On schedule</option>
          <option value="INITIAL_SYNC">Initial sync</option>
          <option value="PAUSED">Paused</option>
        </select>
        <CatalogLayoutToggle label="Edge instance view" {...view} />
        <Button variant="secondary" icon={<RefreshCw className="w-3.5 h-3.5" />} onClick={() => void load()} disabled={loading}>
          Refresh
        </Button>
      </div>

      {/* Fleet Table */}
      <Card className="overflow-hidden">
        {loading ? (
          <p role="status" className="p-8 text-center text-[13px] text-fx-muted">Loading Edge installations…</p>
        ) : failure ? (
          <div className="p-8 text-center">
            <Button variant="secondary" onClick={() => void load()}>Retry</Button>
          </div>
        ) : items.length === 0 ? (
          <div className="p-5 sm:p-10 text-center space-y-3">
            <div className="text-[15px] font-bold text-[#111B37]">{filtered ? 'No Edge installations match' : 'No Edge installations yet'}</div>
            <p className="text-[13px] text-fx-muted">{filtered ? 'Try another name, address, alias or status.' : manageFleet ? 'Add your first Edge node over LAN.' : 'Contact an administrator to add an Edge node.'}</p>
            <div className="flex flex-wrap justify-center gap-2">
              {filtered && (
                <Button variant="secondary" onClick={() => { setSearch(''); setLinkFilter('ALL'); setSyncFilter('ALL'); setOffset(0); }}>
                  Clear filters
                </Button>
              )}
              {manageFleet && <Button variant="primary" onClick={() => setAddOpen(true)}>Add Edge</Button>}
            </div>
          </div>
        ) : view.layout === 'grid' ? (
          <ul aria-label="Edge instances" className="grid grid-cols-1 gap-4 p-3 lg:grid-cols-2 2xl:grid-cols-3">
            {items.map(edge => (
              <li key={edge.id} className="min-w-0">
                <Link to={`/edge/instances/${encodeURIComponent(edge.id)}`}
                  className="block h-full rounded-xl border border-fx-border bg-white p-4 text-[12px] text-fx-body shadow-sm hover:border-slate-400 focus-visible:outline-fx-ink">
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate text-[14px] font-semibold text-fx-ink" title={names.get(edge.id)}>{names.get(edge.id)}</span>
                    <Badge variant={linkBadgeVariant(edge.link_status)}>{displayState(edge.link_status)}</Badge>
                  </div>
                  <dl className="mt-3 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1.5 [&>dt]:text-fx-muted [&>dd]:break-words [&>dd]:text-right">
                    <dt>Software</dt><dd>{edge.software_version || 'Not reported'}</dd>
                    <dt>Mount</dt><dd>{displayState(edge.mount_status)}</dd>
                    <dt>Runtime</dt><dd>{displayState(edge.runtime_health)}</dd>
                    <dt>Delivery</dt><dd>{deliveryLabel(edge)}</dd>
                    <dt>Last seen</dt><dd>{stamp(edge.last_seen_at)}</dd>
                    <dt>Latest visible sample</dt><dd>{sampleAges.get(edge.id)}</dd>
                    <dt>Last history write</dt><dd>{historyApplied(edge)}</dd>
                    <dt>Last sync</dt><dd>{stamp(edge.last_successful_sync_at)}</dd>
                  </dl>
                </Link>
              </li>
            ))}
          </ul>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-[13px]">
              <thead className="bg-[#F8FAFC] border-b border-[#E3EAF3] text-[12px] font-bold uppercase tracking-wide text-fx-muted">
                <tr>
                  <th className="px-4 py-3">Name</th>
                  <th className="px-4 py-3">Mount</th>
                  <th className="px-4 py-3">Software</th>
                  <th className="px-4 py-3">Link</th>
                  <th className="px-4 py-3">Health</th>
                  <th className="px-4 py-3">Delivery</th>
                  <th className="px-4 py-3">Edge activity</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#EEF2F7]">
                {items.map((edge) => (
                  <tr
                    key={edge.id}
                    onClick={() => navigate(`/edge/instances/${encodeURIComponent(edge.id)}`)}
                    className="hover:bg-[#F8FAFC] cursor-pointer transition-colors"
                  >
                    <td className="px-4 py-3">
                      <Link className="font-semibold text-[#111B37]" onClick={event => event.stopPropagation()}
                        to={`/edge/instances/${encodeURIComponent(edge.id)}`}>{names.get(edge.id)}</Link>
                    </td>
                    <td className="px-4 py-3 text-[12px] text-[#334568]">
                      {displayState(edge.mount_status)}
                    </td>
                    <td className="px-4 py-3 text-[12px] text-[#334568] max-w-[240px]">{edge.software_version || 'Not reported'}</td>
                    <td className="px-4 py-3">
                      <Badge variant={linkBadgeVariant(edge.link_status)}>{displayState(edge.link_status)}</Badge>
                    </td>
                    <td className="px-4 py-3 text-[12px] text-[#334568]">{displayState(edge.runtime_health)}</td>
                    <td className="px-4 py-3 text-[12px] text-[#334568]">
                      {deliveryLabel(edge)}
                    </td>
                    <td className="px-4 py-3 text-[12px] text-[#657794]">
                      <div>Last seen · {stamp(edge.last_seen_at)}</div>
                      <div className="text-fx-body">Latest visible sample · {sampleAges.get(edge.id)}</div>
                      <div>Last history write · {historyApplied(edge)}</div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {!loading && !failure && total > limit && (
        <div className="flex flex-wrap gap-2 items-center justify-between text-[12px] text-fx-muted">
          <span>Showing {offset + 1}–{Math.min(offset + limit, total)} of {total}</span>
          <div className="flex gap-2">
            <Button variant="secondary" size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>
              Previous
            </Button>
            <Button variant="secondary" size="sm" disabled={offset + limit >= total} onClick={() => setOffset(offset + limit)}>
              Next
            </Button>
          </div>
        </div>
      )}

      <AddEdgeDialog open={manageFleet && addOpen} onClose={() => setAddOpen(false)} onPaired={load} />

      {inviteOpen && invite && (
        <ModalPortal>
          <div className="fixed inset-0 z-50 bg-[#0B2545]/40 backdrop-blur-[1px] flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-labelledby="center-pairing-title">
          <div className="bg-white rounded-2xl border border-[#E3EAF3] p-6 w-full max-w-lg shadow-xl space-y-4 max-h-[90dvh] overflow-y-auto">
            <h2 id="center-pairing-title" className="text-[17px] font-bold text-[#111B37]">Center Outbound Pairing Code</h2>
            <p className="text-[12px] text-[#657794]">
              Use this code and fingerprint on an Edge installation via <em>Connect to Center</em> (valid 10 minutes).
            </p>
            <div className="rounded-xl border border-[#D4DFEC] bg-[#F8FAFC] p-3 text-[12px] space-y-1">
              <div className="font-semibold text-[#334568]">Pairing code:</div>
              <code className="block font-mono text-[13px] font-bold text-[#111B37] break-all">{invite.pairing_code}</code>
            </div>
            <div className="rounded-xl border border-[#E3EAF3] p-3 text-[12px] space-y-1">
              <div className="font-semibold text-[#334568]">Center TLS Fingerprint:</div>
              <code className="block font-mono text-[12px] text-[#111B37] break-all">{invite.tls_fingerprint}</code>
            </div>
            <div className="flex justify-end">
              <Button variant="primary" onClick={() => setInviteOpen(false)}>Done</Button>
            </div>
          </div>
          </div>
        </ModalPortal>
      )}
    </div>
  );
};
