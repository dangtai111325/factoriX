import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Download, RefreshCw } from 'lucide-react';
import { ApiError } from '../../api/client';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { ConfirmDialog } from '../../components/common/ConfirmDialog';
import { useInstallation } from '../../features/installation';
import { useAuth } from '../../features/auth';
import { connectivityDelay, onConnectivityRestored, useConnectivity } from '../../lib/connectivity';
import { formatTimestamp } from '../../lib/format';
import { applySoftwareUpdate, checkForSoftwareUpdates, getSoftwareUpdateStatus } from '../../features/softwareUpdates/api';
import {
  appendLocalHistory,
  buildApplyPayload,
  canApplyUpdate,
  canCheckUpdates,
  checkedResultAge,
  compactHistory,
  describeUpdateStatus,
  displayReleaseNotes,
  isAdministratorRole,
  isTransientConnectionError,
  shouldPollStatus,
  type SoftwareUpdateApplyPayload,
  type SoftwareUpdateHistoryEntry,
  type SoftwareUpdateStatus,
} from '../../features/softwareUpdates/model';

interface Candidate {
  payload: SoftwareUpdateApplyPayload;
  target?: string;
}

function requestError(error: unknown, fallback: string) {
  if (error instanceof ApiError && error.status === 401) return 'Your session expired. Sign in again and refresh this page.';
  if (error instanceof ApiError && error.status === 403) return 'Administrator access is required.';
  return error instanceof ApiError && error.message ? error.message : fallback;
}

const UpdateControls: React.FC = () => {
  const [status, setStatus] = useState<SoftwareUpdateStatus | null>(null);
  const [statusError, setStatusError] = useState('');
  const [connectionError, setConnectionError] = useState(false);
  const [actionError, setActionError] = useState('');
  const [denied, setDenied] = useState(false);
  const [pending, setPending] = useState<'status' | 'check' | 'apply' | null>('status');
  const [awaitingStatus, setAwaitingStatus] = useState(false);
  const [candidate, setCandidate] = useState<Candidate | null>(null);
  const [observed, setObserved] = useState<SoftwareUpdateHistoryEntry[]>([]);
  const inFlight = useRef(false);
  const { lost } = useConnectivity();
  const { profile, refresh: refreshInstallation } = useInstallation();
  const loadedVersion = useRef(profile?.release_version);
  useEffect(() => {
    if (status?.phase === 'committed' && !status.running_commit && status.current_version !== profile?.release_version) {
      void refreshInstallation();
    }
  }, [status?.phase, status?.running_commit, status?.current_version, profile?.release_version, refreshInstallation]);

  // Serializing requests prevents a stale status response from overwriting a queued operation.
  const refresh = useCallback(async (quiet = false) => {
    if (inFlight.current) return;
    inFlight.current = true;
    if (!quiet) setPending('status');
    try {
      const next = await getSoftwareUpdateStatus();
      setStatus(next);
      setConnectionError(false);
      setStatusError('');
      setAwaitingStatus(false);
    } catch (error) {
      if (error instanceof ApiError && [401, 403].includes(error.status)) setDenied(true);
      setConnectionError(error instanceof TypeError || isTransientConnectionError(error));
      setStatusError(requestError(error, 'Could not reach the appliance to read update status.'));
    } finally {
      inFlight.current = false;
      if (!quiet) setPending(null);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    if (status) setObserved((previous) => appendLocalHistory(previous, status, 5));
  }, [status]);
  useEffect(() => onConnectivityRestored(() => {
    if (!denied) void refresh(true);
  }), [denied, refresh]);

  const polling = !denied && (shouldPollStatus(status, awaitingStatus) || lost || Boolean(status?.managed && !status.agent_online));
  useEffect(() => {
    if (!polling) return;
    let stopped = false;
    let timer: number | undefined;
    const schedule = () => {
      timer = window.setTimeout(async () => {
        await refresh(true);
        if (!stopped) schedule();
      }, connectivityDelay(2500));
    };
    schedule();
    return () => {
      stopped = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [polling, refresh]);

  const controlsLocked = Boolean(denied || pending || awaitingStatus || lost || statusError);
  const canCheck = canCheckUpdates(status) && !controlsLocked;
  const canApply = canApplyUpdate(status) && !controlsLocked;
  const plan = buildApplyPayload(status);
  const matchesCandidate =
    candidate !== null &&
    plan !== null &&
    plan.release_id === candidate.payload.release_id &&
    plan.plan_id === candidate.payload.plan_id &&
    candidate.target === status?.target_version;

  async function submit(action: 'check' | 'apply', approval?: Candidate) {
    if (inFlight.current) return;
    if (action === 'check' && !canCheck) return;
    if (action === 'apply' && (!canApply || !matchesCandidate || !approval)) return;
    inFlight.current = true;
    setPending(action);
    setActionError('');
    if (action === 'apply') setCandidate(null);
    try {
      const next = await (approval ? applySoftwareUpdate(approval.payload) : checkForSoftwareUpdates());
      setStatus(next);
      setConnectionError(false);
      setStatusError('');
    } catch (error) {
      if (error instanceof ApiError && [401, 403].includes(error.status)) {
        setDenied(true);
        setStatusError(requestError(error, 'Administrator access is required.'));
        return;
      }
      if (isTransientConnectionError(error)) {
        // A dropped POST might have been accepted. Retry only the status read, never the mutation.
        setAwaitingStatus(true);
      } else {
        setActionError(requestError(error, `Could not ${action === 'check' ? 'check for updates' : 'start the update'}.`));
        setStatusError('Refresh the status before trying again.');
      }
    } finally {
      inFlight.current = false;
      setPending(null);
    }
  }

  const phase = status?.phase;
  const [clock, setClock] = useState(Date.now);
  useEffect(() => {
    setClock(Date.now());
    if (status?.phase !== 'available' && status?.phase !== 'up_to_date') return;
    const timer = window.setInterval(() => setClock(Date.now()), 30000);
    return () => window.clearInterval(timer);
  }, [status?.phase, status?.updated_at]);
  const age = status && checkedResultAge(status, clock);
  const presentation = describeUpdateStatus(status);
  const reconnecting = awaitingStatus || (presentation.busy && (lost || connectionError));
  const snapshot = lost || Boolean(statusError) || awaitingStatus || Boolean(status?.managed && !status.agent_online);
  const reportedHistory = Boolean(status?.history && status.history.length > 0);
  const history = compactHistory(
    reportedHistory ? status : status ? { ...status, history: observed } : null,
    6,
  );

  return (
    <div className="space-y-4 max-w-4xl">
      <header>
        <h1 className="fx-page-title">Software Updates</h1>
      </header>
      <Card className="space-y-4">
        {denied ? (
          <p role="alert" className="text-sm text-red-700">{statusError || actionError}</p>
        ) : (
          <>
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="text-xs font-semibold text-fx-muted">{snapshot && status ? 'Last reported installed version' : 'Installed version'}</p>
                <p className="mt-1 break-words text-xl font-bold text-fx-ink">{status?.current_version || '—'}</p>
                {status?.current_commit && <p className="mt-1 break-all font-mono text-xs text-fx-muted">{status.current_commit}</p>}
                {status?.running_commit && (
                  <div role="status" className="mt-2 rounded-md bg-fx-warning-soft p-3 text-sm text-amber-900">
                    <p>Updates are paused. The running image differs from the installed release. Check both versions in FactoriX Manager before you proceed.</p>
                    <p className="mt-1 break-all font-mono text-xs">Running image: {status.running_version && `${status.running_version} · `}{status.running_commit}</p>
                  </div>
                )}
              </div>
              <div className="flex flex-wrap gap-2">
                <Button type="button" variant="secondary" loading={pending === 'status'} disabled={Boolean(pending)} onClick={() => void refresh()}>
                  {statusError ? 'Retry status' : 'Refresh status'}
                </Button>
                {status?.managed && (
                  <Button type="button" variant={phase === 'available' ? 'secondary' : 'primary'}
                    icon={<RefreshCw className="h-4 w-4" aria-hidden="true" />} loading={pending === 'check' || phase === 'checking'}
                    disabled={!canCheck} onClick={() => void submit('check')}>
                    Check for updates
                  </Button>
                )}
              </div>
            </div>

            {status?.managed && (
              <p className="text-xs text-fx-muted">
                {age && <strong>{age}. </strong>}
                Refresh status reads the saved Agent response. Check for updates contacts the release channel.
              </p>
            )}
            {pending === 'status' && !status && <p role="status" className="text-sm text-fx-muted">Loading update status…</p>}
            {statusError && !(reconnecting && connectionError) && <p role="alert" className="rounded-md bg-fx-error-soft p-3 text-sm text-red-700">{statusError}</p>}
            {actionError && <p role="alert" className="rounded-md bg-fx-error-soft p-3 text-sm text-red-700">{actionError}</p>}
            {reconnecting ? (
              <p role="status" className="rounded-md bg-fx-warning-soft p-3 text-sm text-amber-900">
                Reconnecting to the appliance. Waiting for the update agent to report the current status. Do not start another update.
              </p>
            ) : status?.managed && !status.agent_online ? (
              <p role="status" className="rounded-md bg-fx-warning-soft p-3 text-sm text-amber-900">
                Update Agent offline. Open FactoriX Manager on the host to check the agent. This page will reconnect automatically.
              </p>
            ) : lost ? (
              <p role="status" className="text-sm text-fx-muted">The appliance cannot be reached. Retrying automatically.</p>
            ) : null}

            {status && !status.managed ? (
              <p className="rounded-md bg-fx-bg-soft p-3 text-sm text-fx-body">
                <strong>Unmanaged installation.</strong> Updates require a FactoriX installation with a registered Update Agent. Open FactoriX Manager on the host to check this installation.
              </p>
            ) : status && (
              <section aria-label="Update status" className="space-y-3 border-t border-fx-border pt-4">
                <div role="status" className="space-y-2 text-sm text-fx-body">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant={snapshot ? 'neutral' : presentation.tone}>
                      {snapshot ? `Last reported: ${presentation.label}` : presentation.label}
                    </Badge>
                    {status.target_version && <span className="break-all text-xs">Target: {status.target_version}</span>}
                  </div>
                  {!snapshot && <p>{presentation.description}</p>}
                  {status.message && <p className="whitespace-pre-wrap break-words">{status.running_commit && <strong>Update Agent: </strong>}{status.message}</p>}
                  {status.operation_id && <p className="break-all font-mono text-xs text-fx-muted">Operation: {status.operation_id}</p>}
                  {status.updated_at && <p className="text-xs text-fx-muted">Reported {formatTimestamp(status.updated_at)}</p>}
                </div>
                {status.error && <p className="whitespace-pre-wrap break-words rounded-md bg-fx-error-soft p-3 text-sm text-red-700">{status.error}</p>}
                {status.release_notes && (
                  <div className="rounded-md bg-fx-bg-soft p-3">
                    <h2 className="text-sm font-semibold">Release notes</h2>
                    <p className="mt-1 whitespace-pre-wrap break-words text-sm text-fx-body">{displayReleaseNotes(status.release_notes)}</p>
                  </div>
                )}
                {phase === 'committed' && !status.running_commit && loadedVersion.current !== status.current_version && (
                  <div className="flex flex-wrap items-center gap-3">
                    <p className="text-sm text-fx-body">Reload this tab to use the updated Web Console.</p>
                    <Button type="button" variant="secondary" onClick={() => window.location.reload()}>
                      Reload console
                    </Button>
                  </div>
                )}
                {phase === 'available' && (
                  <div className="flex flex-wrap items-center gap-3">
                    <Button type="button" icon={<Download className="h-4 w-4" aria-hidden="true" />}
                      disabled={!canApply} onClick={() => {
                        if (plan) setCandidate({ payload: plan, target: status.target_version });
                      }}>
                      Install update
                    </Button>
                    {!plan && !status.running_commit && <p className="text-xs text-fx-muted">Check again to get an install plan.</p>}
                  </div>
                )}
              </section>
            )}
          </>
        )}
      </Card>
      {!denied && history.length > 0 && (
        <Card
          title={<h2 className="text-sm font-bold">Update history</h2>}
          subtitle={status?.running_commit
            ? 'Recent checks of the installed release only'
            : reportedHistory ? 'Recent updates reported by this appliance' : 'Recent states observed in this browser'}
        >
          <ul className="divide-y divide-fx-border">
            {history.map((row, index) => (
              <li key={`${row.id}-${index}`} className="py-2 first:pt-0 last:pb-0 text-xs text-fx-body">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={row.tone}>{row.label}</Badge>
                  {row.version && <span className="font-semibold">{row.version}</span>}
                  {row.timestamp && <time dateTime={row.timestamp}>{formatTimestamp(row.timestamp)}</time>}
                </div>
                {row.detail && <p className="mt-1 break-all">{row.detail}</p>}
              </li>
            ))}
          </ul>
        </Card>
      )}
      <ConfirmDialog isOpen={Boolean(candidate) && !denied} variant="danger"
        title={candidate?.target ? `Install ${candidate.target}?` : 'Install software update?'}
        message="The FactoriX application will restart, interrupting the web interface and live data collection. This update does not replace storage services or volumes. Continue only during an approved downtime window."
        confirmLabel="Confirm downtime and install" confirmDisabled={!canApply || !matchesCandidate}
        onCancel={() => setCandidate(null)}
        onConfirm={() => {
          if (candidate) return submit('apply', candidate);
        }}>
        {!matchesCandidate && <p>The release plan changed. Close this dialog and review the current update before confirming.</p>}
      </ConfirmDialog>
    </div>
  );
};

export const SoftwareUpdatesPage: React.FC = () => {
  const { state } = useAuth();
  if (state.status === 'authenticated' && isAdministratorRole(state.user.role)) {
    return <UpdateControls />;
  }
  return (
    <Card className="max-w-2xl">
      <h1 className="fx-page-title">Software Updates</h1>
      <p className="fx-page-subtitle">
        Only administrators can view or install software updates.
      </p>
    </Card>
  );
};
