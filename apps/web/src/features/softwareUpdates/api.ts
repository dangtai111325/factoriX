import { api } from '../../api/client';
import {
  SOFTWARE_UPDATES_ENDPOINTS,
  type SoftwareUpdateApplyPayload,
  type SoftwareUpdateStatus,
} from './model';

export function getSoftwareUpdateStatus(): Promise<SoftwareUpdateStatus> {
  return api<SoftwareUpdateStatus>(SOFTWARE_UPDATES_ENDPOINTS.status);
}

export function checkForSoftwareUpdates(): Promise<SoftwareUpdateStatus> {
  return api<SoftwareUpdateStatus>(SOFTWARE_UPDATES_ENDPOINTS.check, {
    method: 'POST',
    body: JSON.stringify({}),
  });
}

export function applySoftwareUpdate(payload: SoftwareUpdateApplyPayload): Promise<SoftwareUpdateStatus> {
  return api<SoftwareUpdateStatus>(SOFTWARE_UPDATES_ENDPOINTS.apply, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}
