import type { SyncStatusResponse } from '../../features/edge/types';

type CenterStatus = Pick<SyncStatusResponse,
  'paired' | 'link_status' | 'security_suspended' | 'effective_paused' | 'paused' | 'local_paused' | 'center_paused'>;

export function centerLink(status: CenterStatus) {
  if (!status.paired) return { label: 'Unpaired', variant: 'neutral', message: 'No Center is paired.' } as const;
  const label = status.link_status ?? 'UNKNOWN';
  if (status.security_suspended) {
    return { label, variant: 'error', message: 'Synchronization is suspended for security reasons. Review Center Connection.' } as const;
  }
  if (label === 'PAIRING') {
    return { label, variant: 'warning', message: 'Waiting for the first heartbeat from Center.' } as const;
  }
  if (label !== 'ONLINE') {
    const message = label === 'OFFLINE'
      ? 'Center heartbeat overdue. Local collection runs independently. Check Center Connection and sync progress.'
      : 'Center link unavailable. Review Center Connection.';
    return { label, variant: 'error', message } as const;
  }
  if (status.effective_paused || status.paused || status.local_paused || status.center_paused) {
    return { label, variant: 'warning', message: 'Synchronization is paused. Check the pause settings on Edge and Center.' } as const;
  }
  return { label, variant: 'good', message: null } as const;
}
