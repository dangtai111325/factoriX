import { useEffect, useState } from 'react';
import { api, ApiError } from '../../api/client';
import { useAuth } from '../auth';
import { canAccessIntegrations } from './navigation';

export function useIntegrationManagement() {
  const { state } = useAuth();
  const identity = state.status === 'authenticated' && canAccessIntegrations(state.user.role) ? state.user.admin_id : '';
  const [attempt, setAttempt] = useState(0);
  const retry = () => setAttempt(value => value + 1);
  const [result, setResult] = useState<{ identity: string; capabilities: string[]; error?: string } | null>(null);
  useEffect(() => {
    if (!identity) { setResult(null); return; }
    setResult(null);
    const controller = new AbortController();
    api<{ management_capabilities?: string[] }>('/api/v1/integrations/explorer/info', { signal: controller.signal, cache: 'no-store' })
      .then(info => {
        if (!controller.signal.aborted) setResult({ identity, capabilities: info.management_capabilities || [] });
      }).catch(err => {
        if (!controller.signal.aborted) setResult({
          identity, capabilities: [],
          error: err instanceof ApiError && [401, 403].includes(err.status)
            ? 'This account cannot access Integrations.'
            : 'Could not check integration permissions. Try again.',
        });
      });
    return () => controller.abort();
  }, [identity, attempt]);
  return result?.identity === identity ? { capabilities: result.capabilities, loading: false, error: result.error, retry } :
    { capabilities: [] as string[], loading: !!identity, error: undefined, retry };
}
