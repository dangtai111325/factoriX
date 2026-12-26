import { useEffect, useState } from 'react';
import { api } from '../../api/client';
import { useAuth } from '../auth';
import { canAccessIntegrations } from './navigation';

export function useIntegrationManagement() {
  const { state } = useAuth();
  const identity = state.status === 'authenticated' && canAccessIntegrations(state.user.role) ? state.user.admin_id : '';
  const [result, setResult] = useState<{ identity: string; capabilities: string[] } | null>(null);
  useEffect(() => {
    if (!identity) { setResult(null); return; }
    const controller = new AbortController();
    api<{ management_capabilities?: string[] }>('/api/v1/integrations/explorer/info', { signal: controller.signal, cache: 'no-store' })
      .then(info => {
        if (!controller.signal.aborted) setResult({ identity, capabilities: info.management_capabilities || [] });
      }).catch(() => {
        if (!controller.signal.aborted) setResult({ identity, capabilities: [] });
      });
    return () => controller.abort();
  }, [identity]);
  return result?.identity === identity ? { capabilities: result.capabilities, loading: false } :
    { capabilities: [] as string[], loading: !!identity };
}
