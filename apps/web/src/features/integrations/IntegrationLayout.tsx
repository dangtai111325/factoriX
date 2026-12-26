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
  const { capabilities, loading, error, retry } = useIntegrationManagement();
  const { lost } = useConnectivity();
  const { pathname } = useLocation();
  const required = integrationRouteCapability(pathname.replace(/\/$/, ''));
  if (state.status !== 'authenticated' || !canAccessIntegrations(state.user.role)) {
    return <Card><p role="alert">Administrator access is required for Integrations.</p></Card>;
  }
  return (
    <FeaturePage title="Integrations" subtitle="Explore data, manage client access and monitor delivery."
      tabs={integrationTabsFor(capabilities)}>
      {lost ? <Card><div role="alert" className="flex flex-wrap items-center gap-3">
        <StatusBadge status="OFFLINE" />
        <span>Connection to the appliance was lost. Reconnect to check current access and delivery status.</span>
        <Button variant="outline" size="sm" icon={<RefreshCw size={14} />} onClick={retry}>Retry</Button>
      </div></Card>
        : loading ? <Card><RemoteLoadingState subject="integration permissions" /></Card>
        : error ? <Card><div role="alert" className="flex flex-wrap items-center gap-3">
          <span>{error}</span>
          <Button variant="outline" size="sm" icon={<RefreshCw size={14} />} onClick={retry}>Retry</Button>
        </div></Card>
        : required && !capabilities.includes(required) ? <Card><p role="alert">This account cannot access this integration feature.</p></Card>
        : <Outlet />}
    </FeaturePage>
  );
}
