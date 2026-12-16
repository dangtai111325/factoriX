import { firstRunHeader } from './firstRun';
import { readCookie } from '../auth/services/csrf';
import type { AuthApiError } from '../auth/services/authClient';
import type {
  HealthReadyStatus,
  InstallationProfile,
  InstallationPublicStatus,
  InstallationSettingsPatch,
  InstallationSetupPayload,
} from './types';

async function installFetch<T>(url: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method || 'GET').toUpperCase();
  const headers = new Headers(init.headers);
  if (init.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
    const csrf = readCookie('fx_csrf');
    if (csrf) headers.set('X-CSRF-Token', csrf);
  }

  let response: Response;
  try {
    response = await fetch(url, { ...init, credentials: 'include', headers });
  } catch {
    const offline: AuthApiError = {
      status: 0,
      code: 'NETWORK',
      message: "We couldn't reach FactoriX. Check your connection and try again.",
      fieldErrors: [],
      correlationId: null,
      retryable: true,
      retryAfter: null,
    };
    throw offline;
  }

  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    const err = (payload?.error || {}) as Record<string, unknown>;
    const rawFields = err.field_errors;
    const fieldErrors: AuthApiError['fieldErrors'] = Array.isArray(rawFields)
      ? (rawFields as AuthApiError['fieldErrors'])
      : rawFields && typeof rawFields === 'object'
        ? Object.entries(rawFields as Record<string, unknown>).map(([path, message]) => ({
            path,
            message: String(message),
          }))
        : [];
    const mapped: AuthApiError = {
      status: response.status,
      code: String(err.code || 'HTTP_ERROR'),
      message: String(err.message || 'Request failed'),
      fieldErrors,
      correlationId: err.correlation_id ? String(err.correlation_id) : null,
      retryable: Boolean(err.retryable),
      retryAfter: response.headers.get('Retry-After'),
    };
    throw mapped;
  }
  return payload as T;
}

export function getInstallationStatusOrProfile(): Promise<InstallationPublicStatus | InstallationProfile> {
  return installFetch<InstallationPublicStatus | InstallationProfile>('/api/v1/installation');
}

export function setupInstallation(payload: InstallationSetupPayload): Promise<InstallationProfile> {
  const proof = firstRunHeader();
  const headers: Record<string, string> = {};
  if (proof) headers['X-Factorix-Setup-Handoff'] = proof;
  return installFetch<InstallationProfile>('/api/v1/installation/setup', {
    method: 'POST',
    headers,
    body: JSON.stringify(payload),
  });
}

export function updateInstallationSettings(patch: InstallationSettingsPatch): Promise<InstallationProfile> {
  return installFetch<InstallationProfile>('/api/v1/installation/settings', {
    method: 'PATCH',
    body: JSON.stringify(patch),
  });
}

export function getHealthReadyVerbose(): Promise<HealthReadyStatus> {
  return installFetch<HealthReadyStatus>('/health/ready?verbose=1');
}
