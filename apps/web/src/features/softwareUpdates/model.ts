export const SOFTWARE_UPDATE_PHASES = [
  'idle',
  'checking',
  'available',
  'up_to_date',
  'downloading',
  'verifying',
  'preparing',
  'applying',
  'restarting',
  'committed',
  'rolled_back',
  'failed',
  'manual_recovery_required',
] as const;

export type SoftwareUpdatePhase = (typeof SOFTWARE_UPDATE_PHASES)[number];

export type PhaseTone = 'good' | 'warning' | 'error' | 'info' | 'neutral';

export interface SoftwareUpdateHistoryEntry {
  phase?: string;
  status?: string;
  target_version?: string;
  version?: string;
  release_id?: string;
  operation_id?: string;
  message?: string;
  error?: string;
  release_notes?: string;
  updated_at?: string;
  timestamp?: string;
}

export interface SoftwareUpdateStatus {
  managed: boolean;
  agent_online: boolean;
  current_version: string;
  current_commit: string;
  running_commit?: string;
  running_version?: string;
  phase: SoftwareUpdatePhase;
  target_version?: string;
  release_id?: string;
  plan_id?: string;
  release_notes?: string;
  operation_id?: string;
  message?: string;
  error?: string;
  updated_at?: string;
  /** Optional compact history when the appliance reports it. */
  history?: SoftwareUpdateHistoryEntry[];
}

export interface SoftwareUpdateApplyPayload {
  release_id: string;
  plan_id: string;
  confirm_downtime: true;
}

export interface PhasePresentation {
  label: string;
  tone: PhaseTone;
  description: string;
  busy: boolean;
}

export interface CompactHistoryRow {
  id: string;
  phase: string;
  label: string;
  tone: PhaseTone;
  version: string | null;
  detail: string | null;
  timestamp: string | null;
}

export const SOFTWARE_UPDATES_ENDPOINTS = {
  status: '/api/software-updates/status',
  check: '/api/software-updates/check',
  apply: '/api/software-updates/apply',
} as const;

const BUSY_INSTALL_PHASES: readonly SoftwareUpdatePhase[] = [
  'downloading',
  'verifying',
  'preparing',
  'applying',
  'restarting',
];

export const INSTALL_TIMELINE: readonly SoftwareUpdatePhase[] = [
  'downloading',
  'verifying',
  'preparing',
  'applying',
  'restarting',
  'committed',
];

export function trimmedText(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null;
}

export function versionLabel(version: unknown): string | null {
  const text = trimmedText(version);
  if (!text) return null;
  return /^\d/.test(text) ? `v${text}` : text;
}

export function normalizePhase(value: unknown): string {
  const phase = typeof value === 'string' ? value.trim().toLowerCase() : '';
  return phase || 'idle';
}

// The signed notes are plain text in the console. Strip only heading and
// inline-code delimiters. Never turn release metadata into executable HTML.
export function displayReleaseNotes(notes: string): string {
  return notes.replace(/^#{1,6}[ \t]+/gm, '').replace(/`([^`\n]+)`/g, '$1').trim();
}

export function normalizeStatus(status: SoftwareUpdateStatus): SoftwareUpdateStatus {
  return {
    ...status,
    managed: Boolean(status.managed),
    agent_online: Boolean(status.agent_online),
    current_version: typeof status.current_version === 'string' ? status.current_version : '',
    current_commit: typeof status.current_commit === 'string' ? status.current_commit : '',
    phase: normalizePhase(status.phase) as SoftwareUpdatePhase,
  };
}

export function isAdministratorRole(role: unknown): boolean {
  return typeof role === 'string' && role.trim().toUpperCase() === 'ADMINISTRATOR';
}

export function isInstallPhase(phase: unknown): boolean {
  return BUSY_INSTALL_PHASES.includes(normalizePhase(phase) as SoftwareUpdatePhase);
}

export function isBusyPhase(phase: unknown): boolean {
  const normalized = normalizePhase(phase);
  return normalized === 'checking' || isInstallPhase(normalized);
}

export function isTerminalPhase(phase: unknown): boolean {
  return !isBusyPhase(phase);
}

export function installTimelineIndex(phase: unknown): number {
  return INSTALL_TIMELINE.indexOf(normalizePhase(phase) as SoftwareUpdatePhase);
}

export function buildApplyPayload(
  status: Pick<SoftwareUpdateStatus, 'release_id' | 'plan_id'> | null | undefined,
): SoftwareUpdateApplyPayload | null {
  const releaseId = trimmedText(status?.release_id);
  const planId = trimmedText(status?.plan_id);
  if (!releaseId || !planId) return null;
  return { release_id: releaseId, plan_id: planId, confirm_downtime: true };
}

export function canCheckUpdates(status: SoftwareUpdateStatus | null | undefined): boolean {
  if (!status || !status.managed || !status.agent_online) return false;
  const phase = normalizePhase(status.phase);
  return !isBusyPhase(phase) && phase !== 'manual_recovery_required';
}

export function canApplyUpdate(status: SoftwareUpdateStatus | null | undefined): boolean {
  if (!status || !status.managed || !status.agent_online) return false;
  if (status.running_commit || normalizePhase(status.phase) !== 'available') return false;
  return buildApplyPayload(status) !== null;
}

export function isTransientConnectionError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false;
  const candidate = error as { status?: unknown; code?: unknown };
  if (candidate.status === 0 || candidate.status === 502 || candidate.status === 503 || candidate.status === 504) {
    return true;
  }
  if (typeof candidate.code === 'string') {
    return ['NETWORK', 'BAD_GATEWAY', 'SERVICE_UNAVAILABLE', 'GATEWAY_TIMEOUT', 'UNAVAILABLE'].includes(
      candidate.code.toUpperCase(),
    );
  }
  return error instanceof TypeError;
}

export function describePhase(phase: unknown): PhasePresentation {
  switch (normalizePhase(phase)) {
    case 'checking':
      return {
        label: 'Checking…',
        tone: 'info',
        description: 'Checking the signed release channel for an available update.',
        busy: true,
      };
    case 'available':
      return {
        label: 'Update available',
        tone: 'info',
        description: 'A new version is available and ready to install.',
        busy: false,
      };
    case 'up_to_date':
      return {
        label: 'Up to date',
        tone: 'good',
        description: 'This appliance is running the latest available version.',
        busy: false,
      };
    case 'downloading':
      return {
        label: 'Downloading',
        tone: 'info',
        description: 'Downloading the update package to this appliance.',
        busy: true,
      };
    case 'verifying':
      return {
        label: 'Verifying',
        tone: 'info',
        description: 'Verifying the update package and its signature.',
        busy: true,
      };
    case 'preparing':
      return {
        label: 'Preparing',
        tone: 'info',
        description: 'Preparing the update on this appliance.',
        busy: true,
      };
    case 'applying':
      return {
        label: 'Applying',
        tone: 'info',
        description: 'Applying the update. FactoriX services will restart automatically.',
        busy: true,
      };
    case 'restarting':
      return {
        label: 'Restarting',
        tone: 'warning',
        description: 'FactoriX services are restarting. Reconnecting for the authoritative status.',
        busy: true,
      };
    case 'committed':
      return {
        label: 'Update installed',
        tone: 'good',
        description: 'The update completed successfully.',
        busy: false,
      };
    case 'rolled_back':
      return {
        label: 'Rolled back',
        tone: 'warning',
        description: 'The update was rolled back to the previous version.',
        busy: false,
      };
    case 'failed':
      return {
        label: 'Failed',
        tone: 'error',
        description: 'The update did not complete.',
        busy: false,
      };
    case 'manual_recovery_required':
      return {
        label: 'Manual recovery required',
        tone: 'error',
        description: 'Automatic recovery is not possible. Administrator intervention is required on the appliance.',
        busy: false,
      };
    case 'idle':
    default:
      return {
        label: 'Idle',
        tone: 'neutral',
        description: 'Ready to check for available updates.',
        busy: false,
      };
  }
}

/** Agent phases describe the installed release. A different running image
 * cannot inherit a release-channel verdict or an install recommendation. */
export function describeUpdateStatus(status: SoftwareUpdateStatus | null): PhasePresentation {
  const phase = describePhase(status?.phase);
  if (!status?.running_commit) return phase;
  if (status.phase === 'up_to_date') {
    return {
      ...phase,
      label: 'Installed release differs from running version',
      tone: 'warning',
      description: 'The check covers only the installed release. Open FactoriX Manager on the host to review the installation before updating.',
    };
  }
  if (status.phase === 'available') {
    return {
      ...phase,
      label: 'Update blocked by version mismatch',
      tone: 'warning',
      description: 'The Update Agent found a newer release. Installation is disabled while the running image differs.',
    };
  }
  return phase;
}

export function shouldPollStatus(status: SoftwareUpdateStatus | null | undefined, awaitingAuthoritative: boolean): boolean {
  if (awaitingAuthoritative) return true;
  return Boolean(status && isBusyPhase(status.phase));
}

export function compactHistory(status: SoftwareUpdateStatus | null | undefined, limit = 6): CompactHistoryRow[] {
  if (!Array.isArray(status?.history)) return [];
  const entries = status.history.filter(
    (entry): entry is SoftwareUpdateHistoryEntry => entry !== null && typeof entry === 'object',
  );
  return entries.slice(0, limit).map((entry, index) => {
    const phase = normalizePhase(entry.phase ?? entry.status);
    const presentation = status.running_commit && phase === 'up_to_date'
      ? { ...describePhase(phase), label: 'Installed release checked', tone: 'neutral' as const }
      : describePhase(phase);
    const version = trimmedText(entry.target_version) ?? trimmedText(entry.version);
    const detail = trimmedText(entry.error) ?? trimmedText(entry.message);
    const timestamp = trimmedText(entry.updated_at) ?? trimmedText(entry.timestamp);
    const id = trimmedText(entry.operation_id) ?? trimmedText(entry.release_id) ?? `${phase}-${timestamp ?? index}`;
    return {
      id,
      phase,
      label: presentation.label,
      tone: presentation.tone,
      version,
      detail,
      timestamp,
    };
  });
}

export function historyEntryFromStatus(status: SoftwareUpdateStatus): SoftwareUpdateHistoryEntry | null {
  const phase = normalizePhase(status.phase);
  if (
    phase === 'idle' &&
    !status.operation_id &&
    !status.target_version &&
    !status.release_notes &&
    !status.error &&
    !status.message
  ) {
    return null;
  }
  return {
    phase,
    target_version: status.target_version,
    version: status.current_version,
    release_id: status.release_id,
    operation_id: status.operation_id,
    message: status.message,
    error: status.error,
    release_notes: status.release_notes,
    updated_at: status.updated_at,
  };
}

export function appendLocalHistory(
  previous: SoftwareUpdateHistoryEntry[],
  status: SoftwareUpdateStatus,
  limit = 6,
): SoftwareUpdateHistoryEntry[] {
  const entry = historyEntryFromStatus(status);
  if (!entry) return previous;
  const signature = (item: SoftwareUpdateHistoryEntry): string =>
    [
      normalizePhase(item.phase ?? item.status),
      item.operation_id ?? '',
      item.target_version ?? item.version ?? '',
      item.error ?? '',
      item.message ?? '',
    ].join('|');
  if (previous[0] && signature(previous[0]) === signature(entry)) return previous;
  return [entry, ...previous].slice(0, limit);
}

/** Only a completed channel check has a reusable result. Reading status never renews it. */
export function checkedResultAge(status: Pick<SoftwareUpdateStatus, 'phase' | 'updated_at'>, now: number): string | null {
  if (status.phase !== 'available' && status.phase !== 'up_to_date') return null;
  const at = Date.parse(status.updated_at ?? '');
  if (!Number.isFinite(at)) return 'Check time unknown';
  const seconds = Math.floor((now - at) / 1000);
  if (seconds < -60) return 'Check time is ahead of this device clock';
  if (seconds < 60) return 'Checked less than a minute ago';
  if (seconds < 3600) return 'Checked ' + Math.floor(seconds / 60) + ' min ago';
  if (seconds < 86400) return 'Checked ' + Math.floor(seconds / 3600) + ' h ago';
  return 'Checked ' + Math.floor(seconds / 86400) + ' d ago';
}
