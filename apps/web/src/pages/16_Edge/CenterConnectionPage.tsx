import { useReplicationAccess } from './useReplicationAccess';
import { centerLink } from './centerLink';
import { useStatusRefresh } from './useStatusRefresh';
import React, { useCallback, useState } from 'react';
import {
  Check,
  Copy,
  Edit2,
  KeyRound,
  Link2,
  Loader2,
  Pause,
  Play,
  RefreshCw,
  ShieldCheck,
  Unlink,
} from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { Badge } from '../../components/common/Badge';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { ModalPortal } from '../../components/modals/ModalPortal';
import { useInstallation } from '../../features/installation';
import {
  connectToCenter,
  createSyncPairingCode,
  disconnectFromCenter,
  getSyncStatus,
  pauseEdgeSync,
  pushCatalogNow,
  resumeEdgeSync,
  revokeSyncPairingCode,
  testCenterConnection,
  updateSharingScope,
  type ExportScope,
  type PairingCodeResponse,
  type SyncStatusResponse,
} from '../../features/edge';
import { translateApiError } from '../../utils/apiErrors';
import { notifyCatalogChanged } from '../../lib/catalogSync';
import { SharingScopePicker, useSharingCatalog } from './SharingScopePicker';
import { toggleDeny, type DenyKey } from './sharingScopeCatalog';

const DEFAULT_SCOPE: ExportScope = {
  mode: 'ALL',
  resource_ids: [],
  denied_resource_ids: [],
  denied_signal_ids: [],
  denied_field_paths: [],
};

export const CenterConnectionPage: React.FC = () => {
  const { manageSync, rename } = useReplicationAccess();
  const navigate = useNavigate();
  const { profile, saveSettings, capabilities } = useInstallation();

  const [status, setStatus] = useState<SyncStatusResponse | null>(null);
  const connection = centerLink(status ?? {});
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  // Edit profile modal
  const [editOpen, setEditOpen] = useState(false);
  const [editName, setEditName] = useState('');
  const [savingProfile, setSavingProfile] = useState(false);

  // Allow Pairing modal (Edge generates code)
  const [allowOpen, setAllowOpen] = useState(false);
  const [scopeDraft, setScopeDraft] = useState<ExportScope>(DEFAULT_SCOPE);
  const [invite, setInvite] = useState<PairingCodeResponse | null>(null);
  const [codeRevealed, setCodeRevealed] = useState(false);
  const [invitePending, setInvitePending] = useState(false);

  // Connect to Center modal (alternate flow)
  const [connectOpen, setConnectOpen] = useState(false);
  const [centerUrl, setCenterUrl] = useState('');
  const [centerFp, setCenterFp] = useState('');
  const [centerCode, setCenterCode] = useState('');
  const [connectPending, setConnectPending] = useState(false);

  // Edit Sharing modal
  const [sharingOpen, setSharingOpen] = useState(false);
  const [sharingPending, setSharingPending] = useState(false);
  const sharingCatalog = useSharingCatalog(capabilities.can_pair_as_edge && (sharingOpen || connectOpen || (allowOpen && !invite)));
  const scopeReady = sharingCatalog.state.status === 'ready';

  // Disconnect confirm
  const [disconnectOpen, setDisconnectOpen] = useState(false);
  const [actionPending, setActionPending] = useState(false);

  const read = useCallback(async () => {
    const data = await getSyncStatus();
    // Sharing drafts are initialized when opening the editor, never by background requests.
    return () => setStatus(data);
  }, []);
  const { load, loading, refreshStatus, failure } = useStatusRefresh(
    read, editOpen || allowOpen || connectOpen || sharingOpen || disconnectOpen || actionPending,
  );

  if (!capabilities.can_pair_as_edge) {
    return (
      <div className="max-w-2xl mx-auto py-12">
        <Card className="p-6 space-y-3">
          <h1 className="fx-page-title">Center Mode Active</h1>
          <p className="text-[13px] text-[#657794]">
            This installation is configured as <strong>Center</strong>. Manage paired Edge nodes from Edge Instances.
          </p>
          <Button variant="primary" onClick={() => navigate('/edge/instances')}>
            Go to Edge Instances
          </Button>
        </Card>
      </div>
    );
  }

  const errorBanner = error && (
    <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-2.5 text-[13px] text-red-700">
      {error}
    </div>
  );

  const copyText = async (label: string, val: string) => {
    setError(null);
    setNotice(null);
    try {
      await navigator.clipboard.writeText(val);
      setCopiedKey(label);
      setTimeout(() => setCopiedKey(null), 2000);
    } catch {
      setError('Copy failed. Select the text and copy it manually.');
    }
  };

  const handleSaveProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!profile) return;
    setSavingProfile(true);
    setError(null);
    try {
      await saveSettings({ expected_version: profile.version, display_name: editName.trim() });
      setEditOpen(false);
      setNotice('Installation settings saved.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Save failed.');
    } finally {
      setSavingProfile(false);
    }
  };

  const handleGenerateInvite = async () => {
    if (!scopeReady) return;
    setInvitePending(true);
    setError(null);
    try {
      const created = await createSyncPairingCode(scopeDraft);
      notifyCatalogChanged('edge');
      setInvite(created);
      setCodeRevealed(true);
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not generate pairing code.');
    } finally {
      setInvitePending(false);
    }
  };

  const handleRevokeInvite = async () => {
    setInvitePending(true);
    setError(null);
    setNotice(null);
    try {
      await revokeSyncPairingCode();
      notifyCatalogChanged('edge');
      setInvite(null);
      setNotice('Pairing code revoked.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not revoke the pairing code.');
    } finally {
      setInvitePending(false);
    }
  };

  const handleConnect = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!scopeReady) return;
    setConnectPending(true);
    setError(null);
    try {
      await connectToCenter({
        center_url: centerUrl.trim(),
        expected_fingerprint: centerFp.trim(),
        pairing_code: centerCode.trim(),
        export_scope: scopeDraft,
      });
      notifyCatalogChanged('edge');
      setConnectOpen(false);
      setCenterCode('');
      setNotice('Connected to Center and pushed initial catalog.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Connection to Center failed.');
    } finally {
      setConnectPending(false);
    }
  };

  const handleSaveSharing = async () => {
    if (!scopeReady) return;
    setSharingPending(true);
    setError(null);
    try {
      await updateSharingScope(scopeDraft);
      await pushCatalogNow().catch(() => {});
      notifyCatalogChanged('edge');
      setSharingOpen(false);
      setNotice('Sharing scope updated and catalog re-synced.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Failed to update sharing scope.');
    } finally {
      setSharingPending(false);
    }
  };

  const handleTest = async () => {
    setActionPending(true);
    setError(null);
    setNotice(null);
    try {
      const res = await testCenterConnection();
      if (res.reachable && res.tls_verified) setNotice('Center reachable and TLS certificate verified.');
      else setError('Center probe failed.');
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Center probe failed.');
    } finally {
      setActionPending(false);
    }
  };

  const handlePauseToggle = async () => {
    if (!status) return;
    setActionPending(true);
    setError(null);
    try {
      const updated = status.local_paused ? await resumeEdgeSync() : await pauseEdgeSync();
      setStatus(updated);
      setNotice(updated.local_paused ? 'Local pause enabled.' : 'Local pause cleared.');
      notifyCatalogChanged('edge');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Could not change sync pause state.');
    } finally {
      setActionPending(false);
    }
  };

  const handlePushCatalog = async () => {
    setActionPending(true);
    setError(null);
    try {
      const res = await pushCatalogNow();
      notifyCatalogChanged('edge');
      setNotice(`Catalog synchronized (revision ${String(res.applied_revision ?? 'latest')}).`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Catalog push failed.');
    } finally {
      setActionPending(false);
    }
  };

  const handleDisconnect = async () => {
    setActionPending(true);
    try {
      await disconnectFromCenter();
      notifyCatalogChanged('edge');
      setDisconnectOpen(false);
      setNotice('Disconnected from Center. Local data and acquisition continue uninterrupted.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? translateApiError(err) : 'Disconnect failed.');
    } finally {
      setActionPending(false);
    }
  };

  const toggleDenied = (key: DenyKey, id: string) => {
    setScopeDraft((prev) => toggleDeny(prev, key, id));
  };

  const preparePairingScope = () => {
    setError(null);
    setScopeDraft(status?.export_scope ?? DEFAULT_SCOPE);
    sharingCatalog.reload();
  };

  const openSharing = () => {
    if (!status?.export_scope) {
      setError('Current sharing rules are unavailable. Refresh the connection state before editing.');
      return;
    }
    setScopeDraft(status.export_scope);
    sharingCatalog.reload();
    setError(null);
    setSharingOpen(true);
  };

  return (
    <div className="space-y-5 pb-10 animate-in fade-in duration-200">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <h1 className="fx-page-title">Center Connection</h1>
        </div>
        <Button variant="secondary" icon={<RefreshCw className="w-4 h-4" />} onClick={() => void load()} disabled={loading}>
          Refresh
        </Button>
      </div>

      {notice && (
        <div role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-[13px] text-emerald-800 flex items-center justify-between">
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice(null)} className="text-emerald-700 font-semibold text-xs">Dismiss</button>
        </div>
      )}
      {refreshStatus}
      {!editOpen && !allowOpen && !connectOpen && !sharingOpen && errorBanner}

      {/* Local Edge Identity Card */}
      <Card className="p-5 space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="[overflow-wrap:anywhere] text-[16px] font-bold text-[#111B37]">{profile?.display_name || status?.display_name || 'Edge Installation'}</h2>
              <Badge variant="neutral">Edge</Badge>
              {!status || failure ? (
                <Badge variant="neutral">{loading ? 'Checking…' : 'Unknown'}</Badge>
              ) : status.paired ? (
                <Badge variant={connection.variant}>{connection.label}</Badge>
              ) : (
                <Badge variant="neutral">Unpaired</Badge>
              )}
            </div>
            <p className="mt-1 text-[12px] text-[#657794]">
              Installation ID: <code className="font-mono text-[#111B37] break-all">{profile?.installation_id || status?.installation_id}</code>
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {rename && (
              <Button
                variant="secondary"
                size="sm"
                icon={<Edit2 className="w-3.5 h-3.5" />}
                onClick={() => {
                  setEditName(profile?.display_name || '');
                  setError(null);
                  setEditOpen(true);
                }}
              >
                Rename
              </Button>
            )}
            {(profile?.tls_fingerprint || status?.tls_fingerprint) && (
              <Button
                variant="secondary"
                size="sm"
                icon={copiedKey === 'fp' ? <Check className="w-3.5 h-3.5 text-emerald-600" /> : <Copy className="w-3.5 h-3.5" />}
                onClick={() => void copyText('fp', String(profile?.tls_fingerprint || status?.tls_fingerprint))}
              >
                {copiedKey === 'fp' ? 'Fingerprint copied' : 'Copy TLS fingerprint'}
              </Button>
            )}
          </div>
        </div>

        {(profile?.tls_fingerprint || status?.tls_fingerprint) && (
          <div className="rounded-xl border border-[#E3EAF3] bg-[#F8FAFC] px-3.5 py-2.5 text-[12px]">
            <div className="font-semibold text-[#334568] flex items-center gap-1.5">
              <ShieldCheck className="w-4 h-4 text-[#0B2545]" aria-hidden="true" />
              SHA-256 Certificate Fingerprint (verify on Center during pairing)
            </div>
            <code className="mt-1 block font-mono text-[12px] text-[#111B37] break-all">
              {profile?.tls_fingerprint || status?.tls_fingerprint}
            </code>
          </div>
        )}
      </Card>

      {/* Pairing / Active Center Panel */}
      {loading ? (
        <Card className="p-8 flex items-center justify-center gap-2 text-[13px] text-[#657794]">
          <Loader2 className="w-4 h-4 animate-spin" /> Loading connection state…
        </Card>
      ) : failure ? (
        <Button variant="secondary" onClick={() => void load()}>Retry</Button>
      ) : !status?.paired ? (
        <Card className="p-6 space-y-4">
          <h3 className="text-[15px] font-bold text-[#111B37]">Not paired to a Center</h3>
          <p className="text-[13px] text-[#657794]">
            This Edge can continue collecting, storing, and visualizing data without a Center.{manageSync && ' When ready, choose a pairing mode below.'}
          </p>
          {status?.active_invite && (
            <div className="rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-[12px] text-amber-800 flex flex-wrap items-center justify-between gap-2">
              <span>An active pairing invite is open until {new Date(status.active_invite.expires_at).toLocaleTimeString()}.</span>
              {manageSync && (
                <Button variant="secondary" size="sm" onClick={() => void handleRevokeInvite()} disabled={invitePending}>
                  Revoke code
                </Button>
              )}
            </div>
          )}
          {manageSync && (
            <div className="flex flex-wrap gap-3">
              <Button
                variant="primary"
                icon={<KeyRound className="w-4 h-4" />}
                onClick={() => {
                  preparePairingScope();
                  setInvite(null);
                  setAllowOpen(true);
                }}
              >
                Allow pairing
              </Button>
              <Button
                variant="secondary"
                icon={<Link2 className="w-4 h-4" />}
                onClick={() => { preparePairingScope(); setConnectOpen(true); }}
              >
                Connect to Center
              </Button>
            </div>
          )}
        </Card>
      ) : (
        <Card className="p-6 space-y-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0 [overflow-wrap:anywhere]">
              <h3 className="text-[16px] font-bold text-[#111B37]">
                Paired Center: {status.center?.label}
              </h3>
              <p className="text-[12px] text-[#657794] font-mono mt-0.5">{status.center?.endpoint}</p>
              <p className="text-[12px] text-[#657794] mt-1">
                Last heartbeat:{' '}
                {status.center?.last_heartbeat_at
                  ? new Date(status.center.last_heartbeat_at).toLocaleString()
                  : 'Waiting for first heartbeat'}
              </p>
            </div>
            {manageSync && (
              <div className="flex flex-wrap gap-2">
                <Button variant="secondary" size="sm" onClick={() => void handleTest()} disabled={actionPending}>
                  Test Connection
                </Button>
                <Button variant="secondary" size="sm" onClick={() => void handlePushCatalog()} disabled={actionPending}>
                  Sync Catalog Now
                </Button>
                <Button variant="secondary" size="sm" onClick={openSharing}>
                  Edit sharing
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  icon={status.local_paused ? <Play className="w-3.5 h-3.5" /> : <Pause className="w-3.5 h-3.5" />}
                  onClick={() => void handlePauseToggle()}
                  disabled={actionPending}
                >
                  {status.local_paused ? 'Resume local sync' : 'Pause local sync'}
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  icon={<Unlink className="w-3.5 h-3.5 text-red-600" />}
                  onClick={() => setDisconnectOpen(true)}
                >
                  Disconnect
                </Button>
              </div>
            )}
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 pt-2 border-t border-[#E3EAF3] text-[12px]">
            <div>
              <div className="text-[#657794]">Sharing mode</div>
              <div className="font-semibold text-[#111B37]">{status.export_scope?.mode || 'ALL'}</div>
            </div>
            <div>
              <div className="text-[#657794]">Denied resources</div>
              <div className="font-semibold text-[#111B37]">{status.export_scope?.denied_resource_ids.length ?? 0}</div>
            </div>
            <div>
              <div className="text-[#657794]">Denied signals</div>
              <div className="font-semibold text-[#111B37]">{status.export_scope?.denied_signal_ids.length ?? 0}</div>
            </div>
            <div>
              <div className="text-[#657794]">Sync policy</div>
              <div className="font-semibold text-[#111B37]">
                {status.security_suspended ? 'Suspended' : status.effective_paused || status.paused ? 'Paused' : 'Enabled'}
              </div>
            </div>
          </div>
        </Card>
      )}

      {/* Rename Modal */}
      {rename && editOpen && (
        <ModalPortal>
          <div className="fixed inset-0 z-50 bg-[#0B2545]/40 backdrop-blur-[1px] flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-labelledby="rename-edge-title">
          <div className="bg-white rounded-2xl border border-[#E3EAF3] p-6 w-full max-w-md shadow-xl space-y-4">
            <h2 id="rename-edge-title" className="text-[17px] font-bold text-[#111B37]">Rename Installation</h2>
            {errorBanner}
            <form onSubmit={(e) => void handleSaveProfile(e)} className="space-y-4">
              <div>
                <label htmlFor="edge-rename" className="block text-[12px] font-semibold text-[#334568] mb-1">
                  Display name
                </label>
                <input
                  id="edge-rename"
                  value={editName}
                  onChange={(e) => setEditName(e.target.value)}
                  className="fx-input w-full"
                  maxLength={100}
                  required
                />
              </div>
              <div className="flex flex-wrap justify-end gap-2">
                <Button variant="secondary" type="button" onClick={() => setEditOpen(false)}>Cancel</Button>
                <Button variant="primary" type="submit" disabled={savingProfile}>
                  {savingProfile ? 'Saving…' : 'Save'}
                </Button>
              </div>
            </form>
          </div>
          </div>
        </ModalPortal>
      )}

      {/* Allow Pairing Dialog (Edge LAN Invite) */}
      {manageSync && allowOpen && (
        <ModalPortal>
          <div className="fixed inset-0 z-50 bg-[#0B2545]/40 backdrop-blur-[1px] flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-labelledby="allow-scope-title">
          <div className="bg-white rounded-2xl border border-[#E3EAF3] p-6 w-full max-w-xl shadow-xl space-y-4 max-h-[85vh] overflow-y-auto">
            <h2 id="allow-scope-title" className="text-[17px] font-bold text-[#111B37]">Allow Center Pairing</h2>
            {errorBanner}
            {!invite ? (
              <div className="space-y-4">
                <p className="text-[13px] text-[#657794]">
                  Choose optional resource or signal exclusions before issuing a one-time pairing code.
                </p>
                <SharingScopePicker state={sharingCatalog.state} reload={sharingCatalog.reload}
                  scope={scopeDraft} onToggle={toggleDenied} disabled={invitePending} />
                <div className="flex flex-wrap justify-end gap-2">
                  <Button variant="secondary" onClick={() => setAllowOpen(false)}>Cancel</Button>
                  <Button variant="primary" onClick={() => void handleGenerateInvite()} disabled={invitePending || !scopeReady}>
                    {invitePending ? 'Generating…' : 'Generate pairing code'}
                  </Button>
                </div>
              </div>
            ) : (
              <div className="space-y-4">
                <div className="rounded-xl border border-[#D4DFEC] bg-[#F8FAFC] p-4 space-y-2">
                  <div className="text-[12px] font-semibold text-[#334568]">One-time pairing code (valid 10 minutes)</div>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <code className="font-mono text-[14px] font-bold text-[#111B37] break-all">
                      {codeRevealed ? invite.pairing_code : '••••••••••••••••••••••••'}
                    </code>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <Button variant="secondary" size="sm" onClick={() => setCodeRevealed((v) => !v)}>
                        {codeRevealed ? 'Hide' : 'Reveal'}
                      </Button>
                      <Button variant="primary" size="sm" onClick={() => void copyText('code', invite.pairing_code)}>
                        {copiedKey === 'code' ? 'Copied' : 'Copy'}
                      </Button>
                    </div>
                  </div>
                </div>
                <div className="rounded-xl border border-[#E3EAF3] p-3 text-[12px]">
                  <div className="font-semibold text-[#334568]">TLS Fingerprint to confirm on Center:</div>
                  <code className="block font-mono text-[12px] text-[#111B37] break-all mt-1">{invite.tls_fingerprint}</code>
                </div>
                <div className="flex justify-between">
                  <Button variant="secondary" onClick={() => void handleRevokeInvite()} disabled={invitePending}>
                    Revoke code
                  </Button>
                  <Button variant="primary" onClick={() => setAllowOpen(false)}>Done</Button>
                </div>
              </div>
            )}
          </div>
          </div>
        </ModalPortal>
      )}

      {/* Connect to Center Dialog (Alternate Flow) */}
      {manageSync && connectOpen && (
        <ModalPortal>
          <div className="fixed inset-0 z-50 bg-[#0B2545]/40 backdrop-blur-[1px] flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-labelledby="connect-scope-title">
          <div className="bg-white rounded-2xl border border-[#E3EAF3] p-6 w-full max-w-xl shadow-xl space-y-4 max-h-[85vh] overflow-y-auto">
            <h2 className="text-[17px] font-bold text-[#111B37]" id="connect-scope-title">Connect to Center</h2>
            {errorBanner}
            <form onSubmit={(e) => void handleConnect(e)} className="space-y-3">
              <div>
                <label htmlFor="center-url" className="block text-[12px] font-semibold text-[#334568] mb-1">Center HTTPS URL</label>
                <input id="center-url"
                  value={centerUrl}
                  onChange={(e) => setCenterUrl(e.target.value)}
                  placeholder="https://center.lan:8443"
                  className="fx-input w-full"
                  required
                />
              </div>
              <div>
                <label htmlFor="center-fingerprint" className="block text-[12px] font-semibold text-[#334568] mb-1">Expected Center SHA-256 Fingerprint</label>
                <input id="center-fingerprint"
                  value={centerFp}
                  onChange={(e) => setCenterFp(e.target.value)}
                  placeholder="64 hex characters from Center screen"
                  className="fx-input w-full font-mono"
                  required
                />
              </div>
              <div>
                <label htmlFor="center-code" className="block text-[12px] font-semibold text-[#334568] mb-1">Center Pairing Code</label>
                <input id="center-code"
                  type="password"
                  value={centerCode}
                  onChange={(e) => setCenterCode(e.target.value)}
                  className="fx-input w-full font-mono"
                  required
                />
              </div>
              <p className="text-[12px] text-[#657794]">Choose optional exclusions before pairing.</p>
              <SharingScopePicker state={sharingCatalog.state} reload={sharingCatalog.reload}
                scope={scopeDraft} onToggle={toggleDenied} disabled={connectPending} />
              <div className="flex flex-wrap justify-end gap-2 pt-2">
                <Button variant="secondary" type="button" onClick={() => setConnectOpen(false)}>Cancel</Button>
                <Button variant="primary" type="submit" disabled={connectPending || !scopeReady}>
                  {connectPending ? 'Connecting…' : 'Connect'}
                </Button>
              </div>
            </form>
          </div>
          </div>
        </ModalPortal>
      )}

      {/* Edit Sharing Scope Modal */}
      {manageSync && sharingOpen && (
        <ModalPortal>
          <div className="fixed inset-0 z-50 bg-[#0B2545]/40 backdrop-blur-[1px] flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-labelledby="edit-scope-title">
          <div className="bg-white rounded-2xl border border-[#E3EAF3] p-6 w-full max-w-xl shadow-xl space-y-4 max-h-[85vh] overflow-y-auto">
            <h2 id="edit-scope-title" className="text-[17px] font-bold text-[#111B37]">Edit Sharing Scope</h2>
            {errorBanner}
            <p className="text-[12px] text-[#657794]">
              Local exclusions immediately stop exporting denied resources or signals. Previously synchronized data at Center is governed by Center retention.
            </p>
            <SharingScopePicker state={sharingCatalog.state} reload={sharingCatalog.reload}
              scope={scopeDraft} onToggle={toggleDenied} disabled={sharingPending} />
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="secondary" onClick={() => setSharingOpen(false)}>Cancel</Button>
              <Button variant="primary" onClick={() => void handleSaveSharing()} disabled={sharingPending || !scopeReady}>
                {sharingPending ? 'Saving…' : 'Save sharing rules'}
              </Button>
            </div>
          </div>
          </div>
        </ModalPortal>
      )}

      {manageSync && disconnectOpen && (
        <ConfirmDialog
          isOpen={disconnectOpen}
          title="Disconnect from Center?"
          message="This Edge will stop sending metadata and telemetry to Center and revoke its credential locally. Local OT collection, models, and historical data are preserved."
          confirmLabel="Disconnect"
          variant="danger"
          onConfirm={() => void handleDisconnect()}
          onCancel={() => setDisconnectOpen(false)}
        />
      )}
    </div>
  );
};
