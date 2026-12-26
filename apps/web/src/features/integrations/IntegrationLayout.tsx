import { InlineNotice } from '../../components/common/InlineNotice';
import { useLayoutEffect, useState } from 'react';
import { flushSync } from 'react-dom';
import { SecretReveal } from './SecretReveal';
import { createSecretSession, type IntegrationContext, type RevealedSecret } from './secretSession';
import { Outlet, useLocation } from 'react-router-dom';
import { RefreshCw } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { FeaturePage } from '../../components/common/FeaturePage';
import { RemoteLoadingState } from '../../components/common/RemoteResourceState';
import { StatusBadge } from '../../components/common/StatusBadge';
import { useConnectivity } from '../../lib/connectivity';
import { useIntegrationManagement } from './useIntegrationManagement';
import { useAuth } from '../auth';
import { canAccessIntegrations, integrationTabsFor, integrationRouteCapability } from './navigation';

export function IntegrationLayout() {
  const { state } = useAuth();
  if (state.status !== 'authenticated' || !canAccessIntegrations(state.user.role)) {
    return <Card><InlineNotice>Administrator access is required for Integrations.</InlineNotice></Card>;
  }
  return <IntegrationSession key={JSON.stringify([state.user.tenant_id, state.user.admin_id])} />;
}

function IntegrationSession() {
  const { capabilities, loading, error, denied, retry } = useIntegrationManagement();
  const [secret, setSecret] = useState<RevealedSecret | null>(null);
  const [session] = useState(() => createSecretSession(setSecret));
  useLayoutEffect(() => {
    const clearPage = () => flushSync(session.clear);
    window.addEventListener('pagehide', clearPage);
    return () => {
      window.removeEventListener('pagehide', clearPage);
      session.invalidate();
    };
  }, [session]);
  const { lost } = useConnectivity();
  const { pathname } = useLocation();
  const required = integrationRouteCapability(pathname.replace(/\/$/, ''));
  const forbidden = denied || Boolean(required && !loading && !error && !capabilities.includes(required));
  useLayoutEffect(() => {
    if (forbidden) session.clear();
  }, [forbidden, session]);
  const context: IntegrationContext = { capabilities, reveal: session.capture() };
  // Keep the one-time credential outside the offline/loading branch, but inside the authenticated session.
  return (
    <FeaturePage title="Integrations" subtitle="Explore data, manage client access and monitor delivery."
      tabs={integrationTabsFor(lost ? [] : capabilities)}>
      {lost ? <Card><div role="alert" className="flex flex-wrap items-center gap-3">
        <StatusBadge status="OFFLINE" />
        <span>Connection to the appliance was lost. Reconnect to check current access and delivery status.</span>
        <Button variant="outline" size="sm" icon={<RefreshCw size={14} />} disabled={loading} onClick={retry}>Retry</Button>
      </div></Card>
        : loading ? <Card><RemoteLoadingState subject="integration permissions" /></Card>
        : error ? <Card><div role="alert" className="flex flex-wrap items-center gap-3">
          <span>{error}</span>
          <Button variant="outline" size="sm" icon={<RefreshCw size={14} />} onClick={retry}>Retry</Button>
        </div></Card>
        : required && !capabilities.includes(required) ? <Card><InlineNotice>This account cannot access this integration feature.</InlineNotice></Card>
        : <Outlet context={context} />}
      {secret && !forbidden && <SecretReveal secret={secret} close={session.clear} />}
    </FeaturePage>
  );
}
