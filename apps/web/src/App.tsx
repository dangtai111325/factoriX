import { analysisSections } from './pages/FutureModules/analysisNavigation';
import React from 'react';
import { Routes, Route, Navigate, useLocation, useParams } from 'react-router-dom';
import {
  ForgotPasswordPage,
  GuestOnly,
  LoginPage,
  RegisterPage,
  RequireAuth,
  ResetPasswordPage,
  useAuth,
} from './features/auth';
import { useInstallation } from './features/installation';
import { SetupPage } from './pages/Setup/SetupPage';
import { AppProvider } from './store/AppContext';
import { AUDIT_HOME, auditOnly, sessionDestination } from './features/auth/loginDestination';
import { AuditSidebar, Sidebar } from './components/shell/Sidebar';
import { ConsoleHeader, Topbar } from './components/shell/Topbar';
import { SearchModal } from './components/shell/SearchModal';
import { canWriteStorage } from './pages/storage-management/access';
import { FeaturePage } from './components/common/FeaturePage';
import { InlineNotice } from './components/common/InlineNotice';
import { RouteContentBoundary } from './components/common/RouteContentBoundary';
import { legacyCatalogTarget } from './lib/storageRoutes';
import { loadLazyModule } from './lib/lazyModuleLoad';

import { OverviewPage } from './pages/01_Overview/OverviewPage';
import { NotFoundPage } from './pages/NotFound/NotFoundPage';

// Every page except the landing Overview is code-split, so the first load only carries the shell and Overview.
// Heavy libraries (graph, grid, charts) are pulled in by the page that uses them.
function lazyNamed<K extends string>(load: () => Promise<Record<K, React.ComponentType>>, name: K) {
  return React.lazy(() => loadLazyModule(load).then((m) => ({ default: m[name] })));
}
const FactoryStructurePage = lazyNamed(() => import('./pages/02_FactoryStructure/FactoryStructurePage'), 'FactoryStructurePage');
const KnowledgeGraphPage = lazyNamed(() => import('./pages/04_KnowledgeGraph/KnowledgeGraphPage'), 'KnowledgeGraphPage');
const ConnectionsPage = lazyNamed(() => import('./pages/05_Connections/ConnectionsPage'), 'ConnectionsPage');
const AddDataWizardPage = lazyNamed(() => import('./pages/06_AddDataWizard/AddDataWizardPage'), 'AddDataWizardPage');
const SignalsCatalogPage = lazyNamed(() => import('./pages/08_SignalsCatalog/SignalsCatalogPage'), 'SignalsCatalogPage');
const StorageManagementPage = lazyNamed(() => import('./pages/storage-management/StorageManagementPage'), 'StorageManagementPage');
const CreateStorageObjectWizard = lazyNamed(() => import('./pages/storage-management/wizards/CreateStorageObjectWizard'), 'CreateStorageObjectWizard');
const EditStorageObjectWizard = lazyNamed(() => import('./pages/storage-management/wizards/EditStorageObjectWizard'), 'EditStorageObjectWizard');
const BulkSubtablesWizard = lazyNamed(() => import('./pages/storage-management/wizards/BulkSubtablesWizard'), 'BulkSubtablesWizard');
const StorageObjectDetailPage = lazyNamed(() => import('./pages/storage-management/StorageObjectDetailPage'), 'StorageObjectDetailPage');
const HistorianExplorerPage = lazyNamed(() => import('./pages/historian/HistorianExplorerPage'), 'HistorianExplorerPage');
const DataModelsPage = lazyNamed(() => import('./pages/13_DataModels/DataModelsPage'), 'DataModelsPage');
const ComingSoonPage = lazyNamed(() => import('./pages/FutureModules/ComingSoonPage'), 'ComingSoonPage');
const DashboardListPage = lazyNamed(() => import('./pages/15_Dashboards/DashboardListPage'), 'DashboardListPage');
const DashboardViewPage = lazyNamed(() => import('./pages/15_Dashboards/DashboardViewPage'), 'DashboardViewPage');
const DashboardStudioPage = lazyNamed(() => import('./pages/15_Dashboards/studio/DashboardStudioPage'), 'DashboardStudioPage');
const CenterConnectionPage = lazyNamed(() => import('./pages/16_Edge/CenterConnectionPage'), 'CenterConnectionPage');
const EdgeInstancesPage = lazyNamed(() => import('./pages/16_Edge/EdgeInstancesPage'), 'EdgeInstancesPage');
const EdgeDetailPage = lazyNamed(() => import('./pages/16_Edge/EdgeDetailPage'), 'EdgeDetailPage');
const SynchronizationPage = lazyNamed(() => import('./pages/16_Edge/SynchronizationPage'), 'SynchronizationPage');
import { IntegrationLayout } from './features/integrations/IntegrationLayout';
const SystemHealthPage = lazyNamed(() => import('./features/administration/SystemHealthPage'), 'SystemHealthPage');
const UsersPage = lazyNamed(() => import('./features/administration/UsersPage'), 'UsersPage');
const AuditPageView = lazyNamed(() => import('./features/administration/AuditPage'), 'AuditPageView');
const SystemSettingsPage = lazyNamed(() => import('./features/administration/SystemSettingsPage'), 'SystemSettingsPage');
const ReportsLayout = lazyNamed(() => import('./features/reports/ReportsPage'), 'ReportsLayout');
const ReportLibraryPage = lazyNamed(() => import('./features/reports/ReportsPage'), 'ReportLibraryPage');
const ReportRunsPage = lazyNamed(() => import('./features/reports/ReportsPage'), 'ReportRunsPage');
const ReportSchedulesPage = lazyNamed(() => import('./features/reports/ReportsPage'), 'ReportSchedulesPage');
const ActiveAlarmsPage = lazyNamed(() => import('./features/alarms/AlarmPage'), 'ActiveAlarmsPage');
const AlarmHistoryPage = lazyNamed(() => import('./features/alarms/AlarmPage'), 'AlarmHistoryPage');
const AlarmRulesPage = lazyNamed(() => import('./features/alarms/AlarmPage'), 'AlarmRulesPage');
const ExplorerPage = lazyNamed(() => import('./features/integrations/ExplorerPage'), 'ExplorerPage');
const OutputsPage = lazyNamed(() => import('./features/integrations/OutputsPage'), 'OutputsPage');
const DeliveryMonitorPage = lazyNamed(() => import('./features/integrations/OutputsPage'), 'DeliveryMonitorPage');
const ApplicationsPage = lazyNamed(() => import('./features/integrations/ApplicationsPage'), 'ApplicationsPage');
const SoftwareUpdatesPage = lazyNamed(() => import('./pages/Administration/SoftwareUpdatesPage'), 'SoftwareUpdatesPage');

const PageLoading: React.FC = () => (
  <div role="status" aria-live="polite" className="flex items-center justify-center py-16 text-[13px] text-[#657794]">
    Loading…
  </div>
);

// Query-preserving redirect helper (TC-UI-NAV-06)
const RedirectWithQuery: React.FC<{ to: string; extraParams?: Record<string, string> }> = ({
  to,
  extraParams,
}) => {
  const location = useLocation();
  const searchParams = new URLSearchParams(location.search);
  if (extraParams) {
    for (const [key, val] of Object.entries(extraParams)) {
      searchParams.set(key, val);
    }
  }
  const query = searchParams.toString();
  const destination = query ? `${to}?${query}` : to;
  return <Navigate to={destination} replace />;
};

// React Router already decoded the matched segment. Re-encoding the raw pathname
// would turn a valid stable%3A... bookmark into stable%253A....
const LegacyCatalogRedirect: React.FC = () => {
  const { id } = useParams<'id'>();
  const location = useLocation();
  return <Navigate to={legacyCatalogTarget(id, location)} replace />;
};

const ROUTE_TITLES: Record<string, string> = {
  '/overview': 'Overview',
  '/factory/structure': 'Asset Hierarchy',
  '/factory/graph': 'Knowledge Graph',
  '/assets/structure': 'Asset Hierarchy',
  '/assets/graph': 'Knowledge Graph',
  '/collector/connections': 'Connections',
  '/collector/add-data': 'Add Data',
  '/collector/signals': 'Signals',
  '/models': 'Data Models',
  '/integrations': 'Integrations',
  '/dashboards': 'Dashboard',
  '/historian/storage': 'Storage Management',
  '/historian/historian': 'Historian',
  '/historian': 'Historian & Storage',
  '/alarms': 'Alarms & Events',
  '/analytics': 'Analytics',
  '/reports': 'Reports',
  '/administration/audit': 'Audit Log',
  '/administration/software-updates': 'Software Updates',
  '/administration': 'Administration',
  '/admin': 'Administration',
  '/edge/connection': 'Center Connection',
  '/edge/instances': 'Edge Instances',
  '/edge/sync': 'Synchronization',
  '/setup': 'Initial Setup',
};

const PageTitleUpdater: React.FC = () => {
  const location = useLocation();
  React.useEffect(() => {
    const matchedPath = Object.keys(ROUTE_TITLES).find((path) => location.pathname.startsWith(path));
    const title = matchedPath ? ROUTE_TITLES[matchedPath] : 'Page not found';
    document.title = `${title} · FactoriX`;
  }, [location.pathname]);
  return null;
};

const SkipToContent = () => (
  <a href="#fx-main-content" className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-[70] focus:bg-white focus:px-3 focus:py-2 focus:rounded-lg focus:shadow-lg focus:text-[13px] focus:font-semibold focus:text-[#111B37]">
    Skip to content
  </a>
);

function ConsoleLayout({ audit = false, children }: React.PropsWithChildren<{ audit?: boolean }>) {
  return (
    <div className="fx-app-shell">
      <PageTitleUpdater />
      {audit ? <AuditSidebar /> : <Sidebar />}
      <div className="flex-1 min-w-0">
        <SkipToContent />
        {audit ? <ConsoleHeader /> : <Topbar />}
        <main id="fx-main-content" tabIndex={-1} className="fx-main outline-none">
          <div className="fx-content">
            <RouteContentBoundary>
              <React.Suspense fallback={<PageLoading />}>{children}</React.Suspense>
            </RouteContentBoundary>
          </div>
        </main>
      </div>
      {!audit && <SearchModal />}
    </div>
  );
}

function ProtectedAppShell() {
  const { state } = useAuth();
  const location = useLocation();
  if (state.status !== 'authenticated') return null;
  const key = JSON.stringify([state.user.tenant_id, state.user.admin_id]);
  if (auditOnly(state.user.permissions)) {
    if (location.pathname !== AUDIT_HOME) return <Navigate to={AUDIT_HOME} replace />;
    return <ConsoleLayout key={key} audit><AuditPageView /></ConsoleLayout>;
  }
  return <AppProvider key={key}><ConsoleLayout><OperationalRoutes /></ConsoleLayout></AppProvider>;
}

function StorageWriteRoute({ children }: React.PropsWithChildren) {
  const { state } = useAuth();
  const { capabilities } = useInstallation();
  if (state.status !== 'authenticated' || !canWriteStorage(state.user.permissions) || !capabilities.can_manage_local_storage) {
    return (
      <FeaturePage title="Storage Management">
        <InlineNotice>Storage configuration permission is required.</InlineNotice>
      </FeaturePage>
    );
  }
  return <>{children}</>;
}

const OperationalRoutes: React.FC = () => (
  <Routes>
    {/* Canonical Routes */}
    <Route path="/" element={<Navigate to="/overview" replace />} />
    <Route path="/overview" element={<OverviewPage />} />
    <Route path="/factory/structure" element={<FactoryStructurePage />} />
    <Route path="/factory/graph" element={<KnowledgeGraphPage />} />
    {/* Asset model aliases: same pages as the /factory/* routes. */}
    <Route path="/assets/structure" element={<FactoryStructurePage />} />
    <Route path="/assets/graph" element={<KnowledgeGraphPage />} />
    <Route path="/collector/connections" element={<ConnectionsPage />} />
    <Route path="/collector/signals" element={<SignalsCatalogPage />} />
    <Route path="/collector/add-data" element={<AddDataWizardPage />} />
    <Route path="/models" element={<DataModelsPage />} />
    <Route path="/dashboards" element={<DashboardListPage />} />
    <Route path="/dashboards/:dashboardId" element={<DashboardViewPage />} />
    <Route path="/dashboards/:dashboardId/edit" element={<DashboardStudioPage />} />

    {/* Safe Redirects for Removed Product Features (Review 4 S5.4 / S5.8) */}
    <Route path="/factory/layout" element={<Navigate to="/factory/structure" replace />} />
    <Route path="/collector/edges" element={<Navigate to="/collector/connections" replace />} />
    <Route path="/collector/diagnostics" element={<Navigate to="/collector/connections" replace />} />

    {/* Storage & Historian Routes */}
    <Route path="/historian/storage" element={<StorageManagementPage />} />
    <Route path="/historian/storage/create" element={<StorageWriteRoute><CreateStorageObjectWizard /></StorageWriteRoute>} />
    <Route path="/historian/storage/bulk" element={<StorageWriteRoute><BulkSubtablesWizard /></StorageWriteRoute>} />
    <Route path="/historian/storage/edit/:objectId" element={<StorageWriteRoute><EditStorageObjectWizard /></StorageWriteRoute>} />
    <Route path="/historian/storage/object/:objectId" element={<StorageObjectDetailPage />} />
    <Route path="/historian/historian" element={<HistorianExplorerPage />} />

    {/* Edge & Fleet Replication Routes */}
    <Route path="/edge/connection" element={<CenterConnectionPage />} />
    <Route path="/edge/instances" element={<EdgeInstancesPage />} />
    <Route path="/edge/instances/:edgeId" element={<EdgeDetailPage />} />
    <Route path="/edge/sync" element={<SynchronizationPage />} />
    {/* Sync Health is the fourth tab of Synchronization. */}
    <Route path="/edge/diagnostics" element={<Navigate to="/edge/sync?tab=health" replace />} />

    {/* Legacy query-preserving redirects */}
    <Route path="/historian/designer" element={<RedirectWithQuery to="/historian/storage" />} />
    <Route path="/historian/designer/:designId" element={<RedirectWithQuery to="/historian/storage" />} />
    <Route path="/historian/catalog" element={<RedirectWithQuery to="/historian/storage" extraParams={{ tab: 'objects' }} />} />
    <Route path="/historian/catalog/:id" element={<LegacyCatalogRedirect />} />
    <Route path="/historian" element={<RedirectWithQuery to="/historian/storage" />} />
    <Route path="/storage" element={<RedirectWithQuery to="/historian/storage" />} />
    <Route path="/historian/explorer" element={<RedirectWithQuery to="/historian/historian" />} />
    <Route path="/historian/policies" element={<RedirectWithQuery to="/historian/storage" extraParams={{ tab: 'objects' }} />} />
    <Route path="/historian/retention" element={<RedirectWithQuery to="/historian/storage" extraParams={{ tab: 'objects' }} />} />

    <Route path="/integrations" element={<IntegrationLayout />}>
      <Route index element={<Navigate to="explorer" replace />} />
      <Route path="explorer" element={<ExplorerPage />} />
      <Route path="applications" element={<ApplicationsPage />} />
      <Route path="outputs" element={<OutputsPage />} />
      <Route path="deliveries" element={<DeliveryMonitorPage />} />
    </Route>
    <Route path="/administration/integrations" element={<RedirectWithQuery to="/integrations/explorer" />} />

    {/* Administration */}
    <Route path="/administration/software-updates" element={<SoftwareUpdatesPage />} />
    <Route path="/administration/settings" element={<SystemSettingsPage />} />
    <Route path="/administration/health" element={<SystemHealthPage />} />
    <Route path="/administration/general" element={<Navigate to="/administration/settings" replace />} />
    <Route path="/administration/users" element={<UsersPage />} />
    <Route path="/administration/audit" element={<AuditPageView />} />

    {/* Operational modules and Data Analyst preview */}
    <Route path="/alarms" element={<Navigate to="/alarms/active" replace />} />
    <Route path="/alarms/active" element={<ActiveAlarmsPage />} />
    <Route path="/alarms/history" element={<AlarmHistoryPage />} />
    <Route path="/alarms/rules" element={<AlarmRulesPage />} />
    <Route path="/analytics" element={<RedirectWithQuery to={analysisSections[0].path} />} />
    {analysisSections.map(section => <Route key={section.path} path={section.path} element={<ComingSoonPage />} />)}
    <Route path="/reports" element={<ReportsLayout />}>
      <Route index element={<Navigate to="library" replace />} />
      <Route path="library" element={<ReportLibraryPage />} />
      <Route path="generated" element={<ReportRunsPage />} />
      <Route path="schedules" element={<ReportSchedulesPage />} />
    </Route>
    <Route path="/administration" element={<RedirectWithQuery to="/administration/settings" />} />

    {/* Legacy Route Redirects with preserved Query Parameters (§2.3 & TC-UI-NAV-06) */}
    <Route path="/topology" element={<RedirectWithQuery to="/factory/structure" />} />
    <Route path="/factory-layout" element={<RedirectWithQuery to="/factory/structure" />} />
    <Route path="/knowledge-graph" element={<RedirectWithQuery to="/factory/graph" />} />
    <Route path="/acquisition/connections" element={<RedirectWithQuery to="/collector/connections" />} />
    <Route path="/acquisition/edges" element={<RedirectWithQuery to="/collector/connections" />} />
    <Route path="/acquisition/add-data" element={<RedirectWithQuery to="/collector/add-data" />} />
    <Route path="/acquisition/studio/mqtt" element={<RedirectWithQuery to="/collector/connections" />} />
    <Route path="/acquisition/studio/opc" element={<RedirectWithQuery to="/collector/connections" />} />
    <Route path="/acquisition/studio/opcua" element={<RedirectWithQuery to="/collector/connections" />} />
    <Route path="/acquisition/studio/http" element={<RedirectWithQuery to="/collector/connections" />} />
    <Route path="/signals" element={<RedirectWithQuery to="/collector/signals" />} />
    <Route path="/live/monitor" element={<RedirectWithQuery to="/collector/signals" extraParams={{ view: 'live' }} />} />
    <Route path="/live/diagnostics" element={<RedirectWithQuery to="/collector/connections" />} />
    <Route path="/live/activity" element={<RedirectWithQuery to="/collector/connections" />} />
    <Route path="/signals/output-groups" element={<RedirectWithQuery to="/models" />} />
    <Route path="/signals/calculated" element={<RedirectWithQuery to="/models" extraParams={{ tab: 'calculations' }} />} />

    {/* R3-NAV-01: unknown routes get a real Not Found page instead of a silent redirect. */}
    <Route path="*" element={<NotFoundPage />} />
  </Routes>
);

const RootRedirect: React.FC = () => {
  const { state, isFirstRun } = useAuth();
  const { loading: installLoading, setupRequired } = useInstallation();
  if (state.status === 'checking' || installLoading) {
    return (
      <div className="min-h-screen bg-[#F6F8FC] flex items-center justify-center text-[#657794]">
        Opening FactoriX…
      </div>
    );
  }
  if (state.status === 'authenticated') return <Navigate to={sessionDestination(state.user.permissions)} replace />;
  return <Navigate to={setupRequired ? '/setup' : isFirstRun ? '/register' : '/login'} replace />;
};

export const App: React.FC = () => (
  <Routes>
    <Route path="/setup" element={<SetupPage />} />
    <Route path="/login" element={<GuestOnly><LoginPage /></GuestOnly>} />
    <Route path="/register" element={<GuestOnly><RegisterPage /></GuestOnly>} />
    <Route path="/forgot-password" element={<GuestOnly><ForgotPasswordPage /></GuestOnly>} />
    <Route path="/reset-password" element={<GuestOnly><ResetPasswordPage /></GuestOnly>} />
    <Route path="/" element={<RootRedirect />} />
    <Route
      path="/*"
      element={(
        <RequireAuth>
          <ProtectedAppShell />
        </RequireAuth>
      )}
    />
  </Routes>
);
