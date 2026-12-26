import React, { useState, useEffect, useRef } from 'react';
import { Link, NavLink, useLocation } from 'react-router-dom';
import {
  House,
  Box,
  Database,
  Layers,
  LayoutDashboard,
  Network,
  Plug,
  Bell,
  LineChart,
  FileText,
  Settings,
  ChevronDown,
  LogOut,
  X,
} from 'lucide-react';
import { useAuth } from '../../features/auth';
import { canAccessIntegrations, integrationTabs, integrationTabsFor } from '../../features/integrations/navigation';
import { hasPermission } from '../../features/administration/adminApi';
import { useReportAccess } from '../../features/reports/reportApi';
import { useAlarmAccess } from '../../features/alarms/alarmApi';
import { useIntegrationManagement } from '../../features/integrations/useIntegrationManagement';
import { useInstallation } from '../../features/installation';
import factorixLogo from '../../assets/factorix_brand_logo.png';
import { MOBILE_QUERY, setSidebarOpen, useSidebarOpen } from './sidebarState';

interface NavChild {
  label: string;
  path: string;
  soon?: boolean;
}

interface NavGroup {
  id: string;
  label: string;
  icon: React.ElementType;
  path?: string;
  soon?: boolean;
  children?: NavChild[];
}

const baseNav: NavGroup[] = [
  {
    id: 'overview',
    label: 'Overview',
    icon: House,
    path: '/overview',
  },
  {
    id: 'factory',
    label: 'Asset Model',
    icon: Box,
    children: [
      { label: 'Asset Hierarchy', path: '/factory/structure' },
      { label: 'Knowledge Graph', path: '/factory/graph' },
    ],
  },
  {
    id: 'collector',
    label: 'Data Collector',
    icon: Database,
    children: [
      { label: 'Connections', path: '/collector/connections' },
      { label: 'Signals', path: '/collector/signals' },
    ],
  },
  {
    id: 'models',
    label: 'Data Models',
    icon: Layers,
    path: '/models',
  },
  {
    id: 'historian',
    label: 'Historian & Storage',
    icon: LineChart,
    children: [
      { label: 'Storage Management', path: '/historian/storage' },
      { label: 'Historian', path: '/historian/historian' },
    ],
  },
  {
    id: 'integrations',
    label: 'Integrations',
    icon: Plug,
    children: [...integrationTabs],
  },
  {
    id: 'dashboards',
    label: 'Dashboard',
    icon: LayoutDashboard,
    path: '/dashboards',
  },
];

// Software Updates shows availability for this release; the remaining items stay marked Soon.
const administrationGroup: NavGroup = {
  id: 'administration',
  label: 'Administration',
  icon: Settings,
  children: [
    { label: 'Software Updates', path: '/administration/software-updates' },
    { label: 'General Settings', path: '/administration/general', soon: true },
    { label: 'Users & Roles', path: '/administration/users', soon: true },
    { label: 'Audit Log', path: '/administration/audit', soon: true },
  ],
};

export const Sidebar: React.FC = () => {
  const location = useLocation();
  const { signOut, state } = useAuth();
  const { capabilities, profile } = useInstallation();
  const { capabilities: integrationCapabilities } = useIntegrationManagement();
  const alarmAccess = useAlarmAccess();
  const reportAccess = useReportAccess();
  const mainNav = React.useMemo<NavGroup[]>(() => {
    const edgeGroup: NavGroup = capabilities.can_manage_fleet
      ? {
          id: 'edge',
          label: 'Edge',
          icon: Network,
          children: [
            { label: 'Edge Instances', path: '/edge/instances' },
            { label: 'Synchronization', path: '/edge/sync' },
          ],
        }
      : {
          id: 'edge',
          label: 'Edge',
          icon: Network,
          children: [
            { label: 'Center Connection', path: '/edge/connection' },
            { label: 'Synchronization', path: '/edge/sync' },
          ],
        };
    const integrationsAllowed = state.status === 'authenticated' && canAccessIntegrations(state.user.role);
    const alarmGroup: NavGroup[] = alarmAccess.capabilities.includes('alarms.read') ? [{
      id: 'alarms', label: 'Alarms & Events', icon: Bell, path: '/alarms',
      children: [{ label: 'Active Alarms', path: '/alarms/active' }, { label: 'Alarm History', path: '/alarms/history' },
        { label: 'Alarm Rules', path: '/alarms/rules' }],
    }] : [];
    const reportGroup: NavGroup[] = reportAccess.info?.capabilities.includes('reports.read') ? [{
      id: 'reports', label: 'Reports', icon: FileText, path: '/reports',
      children: [{ label: 'Report Library', path: '/reports/library' }, { label: 'Generated Reports', path: '/reports/generated' },
        { label: 'Schedules', path: '/reports/schedules' }],
    }] : [];
    const adminChildren: NavChild[] = [];
    if (state.status === 'authenticated') {
      if (hasPermission(state.user, 'admin.system')) adminChildren.push(
        { label: 'System Settings', path: '/administration/settings' },
        { label: 'System Health', path: '/administration/health' },
        { label: 'Software Updates', path: '/administration/software-updates' });
      if (hasPermission(state.user, 'admin.users')) adminChildren.push({ label: 'Users & Roles', path: '/administration/users' });
      if (hasPermission(state.user, 'audit.read')) adminChildren.push({ label: 'Audit Log', path: '/administration/audit' });
    }
    const groups = [...alarmGroup, ...reportGroup, ...baseNav.filter(group => group.id !== 'integrations' || integrationsAllowed)
      .map(group => group.id === 'integrations' ? { ...group, children: integrationTabsFor(integrationCapabilities) } : group),
      edgeGroup, ...(adminChildren.length ? [{ ...administrationGroup, children: adminChildren }] : [])];
    const order = ['overview', 'dashboards', 'alarms', 'reports', 'factory', 'collector', 'models', 'historian', 'integrations', 'edge', 'administration'];
    return groups.sort((a, b) => order.indexOf(a.id) - order.indexOf(b.id));
  }, [capabilities.can_manage_fleet, state, integrationCapabilities, alarmAccess.capabilities, reportAccess.info]);
  // R3-UI-01: below 768 px the sidebar is an off-canvas drawer opened from the top bar.
  const drawerOpen = useSidebarOpen();
  const studioOpen = /^\/dashboards\/[^/]+\/edit\/?$/.test(location.pathname);
  const asideRef = useRef<HTMLElement>(null);
  const [isMobile, setIsMobile] = useState(() =>
    typeof window !== 'undefined' && typeof window.matchMedia === 'function' ? window.matchMedia(MOBILE_QUERY).matches : false,
  );

  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const query = window.matchMedia(MOBILE_QUERY);
    const onChange = () => {
      setIsMobile(query.matches);
      if (!query.matches) setSidebarOpen(false);
    };
    query.addEventListener('change', onChange);
    return () => query.removeEventListener('change', onChange);
  }, []);

  // Navigating closes the drawer.
  useEffect(() => {
    setSidebarOpen(false);
  }, [location.pathname, location.search]);

  // Drawer open: Escape closes it, focus moves into it and returns to the hamburger afterwards.
  useEffect(() => {
    if (!drawerOpen || !isMobile) return;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const focusTimer = window.setTimeout(() => asideRef.current?.querySelector<HTMLElement>('a, button')?.focus(), 0);
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        setSidebarOpen(false);
      }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      window.clearTimeout(focusTimer);
      document.removeEventListener('keydown', onKey);
      if (opener && document.contains(opener)) opener.focus();
    };
  }, [drawerOpen, isMobile]);

  // Group open state persistence
  // Released groups are open by default. A remembered choice applies only to the groups it names:
  // a group added later (Historian & Storage) opens like the others instead of starting collapsed.
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>(() => {
    const defaults: Record<string, boolean> = { factory: true, collector: true, models: true, historian: true, integrations: true, edge: true, administration: true };
    try {
      const saved = localStorage.getItem('fx.sidebar.groups');
      if (saved) {
        const parsed: unknown = JSON.parse(saved);
        if (parsed && typeof parsed === 'object') return { ...defaults, ...(parsed as Record<string, boolean>) };
      }
    } catch {
      // fallback
    }
    return defaults;
  });

  // "Coming soon" section: collapsed by default so the released modules stay in view. The choice is
  // remembered per browser (".v2" keys: earlier builds stored "open" for everyone by default).
  useEffect(() => {
    try {
      localStorage.setItem('fx.sidebar.groups', JSON.stringify(openGroups));
    } catch {
      // Storage unavailable (private mode, quota): the state simply is not remembered.
    }
  }, [openGroups]);

  const toggleGroup = (id: string) => {
    setOpenGroups((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const isChildActive = (path: string): boolean => {
    if (path === '/collector/signals') {
      return (
        location.pathname === '/collector/signals' ||
        location.pathname === '/signals' ||
        location.pathname === '/live/monitor'
      );
    }
    if (path === '/collector/connections') {
      return (
        location.pathname === '/collector/connections' ||
        location.pathname === '/acquisition/connections'
      );
    }
    if (path === '/models') {
      return location.pathname === '/models';
    }
    if (path === '/factory/structure') {
      return location.pathname === '/factory/structure' || location.pathname === '/assets/structure';
    }
    if (path === '/factory/graph') {
      return location.pathname === '/factory/graph' || location.pathname === '/assets/graph';
    }
    if (path === '/historian/storage') {
      return location.pathname.startsWith('/historian/storage');
    }
    if (path === '/historian/historian') {
      return (
        location.pathname === '/historian/historian' ||
        location.pathname === '/historian' ||
        location.pathname === '/historian/explorer'
      );
    }
    // Detail pages stay under their list item (/edge/instances/:id keeps Edge Instances active).
    if (path === '/edge/instances') {
      return location.pathname === '/edge/instances' || location.pathname.startsWith('/edge/instances/');
    }
    if (path === '/edge/sync') {
      return location.pathname === '/edge/sync' || location.pathname === '/edge/diagnostics';
    }
    return location.pathname === path;
  };

  const isGroupActive = (group: NavGroup): boolean => {
    if (group.path) {
      if (group.path === '/models') {
        return location.pathname.startsWith('/models') || location.pathname.startsWith('/signals/output-groups');
      }
      if (group.path === '/dashboards') {
        return location.pathname === '/dashboards' || location.pathname.startsWith('/dashboards/');
      }
      return location.pathname === group.path;
    }
    if (group.children) {
      // Pages of a group that are not menu items (e.g. the Add Data wizard under /collector/...) mark the
      // group as active without highlighting an unrelated child.
      const prefixes = Array.from(new Set(group.children.map((c) => c.path.split('/').slice(0, 2).join('/')).filter((p) => p.length > 1)));
      return (
        group.children.some((c) => isChildActive(c.path)) ||
        prefixes.some((prefix) => location.pathname.startsWith(`${prefix}/`))
      );
    }
    return false;
  };

  // Reveal the group of the current page (e.g. Data Collector while the Add Data wizard is open).
  useEffect(() => {
    const activeGroup = mainNav.find((group) => group.children?.length && isGroupActive(group));
    if (activeGroup) setOpenGroups((prev) => (prev[activeGroup.id] ? prev : { ...prev, [activeGroup.id]: true }));
    // isGroupActive only depends on the location.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.pathname]);

  return (
    <>
      {isMobile && drawerOpen && (
        <div className="fx-sidebar-backdrop" aria-hidden="true" onClick={() => setSidebarOpen(false)} />
      )}
      <aside
        ref={asideRef}
        id="fx-main-navigation"
        className="fx-sidebar select-none flex flex-col"
        data-open={drawerOpen ? 'true' : 'false'}
        aria-label="Main navigation"
        // The desktop Studio covers the sidebar. Mobile can still open its drawer.
        {...((isMobile ? !drawerOpen : studioOpen) ? { 'aria-hidden': true, inert: '' } : {})}
      >
        {/* Brand Header: Logo only in red/white tone per user request */}
        <div className="flex-1 min-h-0 flex flex-col">
          <div className="h-[62px] px-5 flex items-center justify-between border-b border-[#E3EAF3] shrink-0">
            <Link
              to="/overview"
              aria-label="FactoriX — Go to Overview"
              onClick={() => {
                if (isMobile) setSidebarOpen(false);
              }}
              className="inline-flex items-center rounded-md focus:outline-none focus-visible:ring-2 focus-visible:ring-[#2A82E7]"
            >
              <img src={factorixLogo} alt="FactoriX" className="h-8 w-auto object-contain" />
            </Link>
            {isMobile && (
              <button
                type="button"
                onClick={() => setSidebarOpen(false)}
                className="p-2 -mr-2 rounded-lg text-[#657794] hover:bg-[#F1F5FA] hover:text-[#111B37]"
                aria-label="Close navigation"
              >
                <X className="w-5 h-5" aria-hidden="true" />
              </button>
            )}
          </div>

          {/* Navigation Links: scroll inside, never under the footer */}
          <nav className="px-3 py-4 space-y-1 overflow-y-auto flex-1 min-h-0">
            {mainNav.map((group, index) => {
              const section = ['overview', 'factory', 'edge'].includes(group.id) ? (group.id === 'overview' ? 'Operation' : group.id === 'factory' ? 'Engineering' : 'System') : '';
              const heading = section ? <div className={index ? 'pt-4 pb-1 px-3 text-[11px] font-bold text-fx-muted uppercase tracking-wide' : 'pb-1 px-3 text-[11px] font-bold text-fx-muted uppercase tracking-wide'}>{section}</div> : null;
              const Icon = group.icon;
              const active = isGroupActive(group);
              const hasChildren = group.children && group.children.length > 0;
              const isOpen = openGroups[group.id] ?? false;

              if (!hasChildren && group.path) {
                return (
                  <React.Fragment key={group.id}>{heading}<NavLink
                    to={group.path}
                    aria-current={active ? 'page' : undefined}
                    className={() =>
                      `flex items-center gap-3.5 px-3 py-2.5 rounded-lg text-[14px] font-medium transition-all ${
                        active
                          ? 'bg-[#FEF2F2] text-[#EF1B24] font-semibold border-l-4 border-[#EF1B24]'
                          : 'text-[#334568] hover:bg-[#FFF5F5] hover:text-[#EF1B24]'
                      }`
                    }
                  >
                    <Icon className={`w-5 h-5 ${active ? 'text-[#EF1B24]' : 'text-[#657794]'}`} />
                    <span>{group.label}</span>
                  </NavLink></React.Fragment>
                );
              }

              return (
                <React.Fragment key={group.id}>{heading}<div className="space-y-0.5">
                  <button
                    type="button"
                    onClick={() => toggleGroup(group.id)}
                    aria-expanded={isOpen}
                    className={`w-full flex items-center justify-between px-3 py-2.5 rounded-lg text-[14px] font-medium transition-colors ${
                      active
                        ? 'text-[#EF1B24] font-semibold bg-[#FEF2F2]/60'
                        : 'text-[#334568] hover:bg-[#FFF5F5] hover:text-[#EF1B24]'
                    }`}
                  >
                    <div className="flex items-center gap-3.5">
                      <Icon className={`w-5 h-5 ${active ? 'text-[#EF1B24]' : 'text-[#657794]'}`} />
                      <span>{group.label}</span>
                    </div>
                    <ChevronDown
                      className={`w-4 h-4 text-[#94A3B8] transition-transform duration-200 ${
                        isOpen ? 'rotate-180 text-[#EF1B24]' : ''
                      }`}
                    />
                  </button>

                  {isOpen && group.children && (
                    <div className="ml-5 pl-3 border-l border-[#E2E8F0] space-y-0.5 py-1">
                      {group.children.map((child) => {
                        const childActive = isChildActive(child.path);
                        return (
                          <Link
                            key={child.path}
                            to={child.path}
                            aria-current={childActive ? 'page' : undefined}
                            className={`flex items-center justify-between px-3 py-1.5 rounded-md text-[13px] font-medium transition-colors ${
                              childActive
                                ? 'text-[#EF1B24] font-bold bg-[#FEF2F2]'
                                : 'text-[#657794] hover:text-[#EF1B24] hover:bg-[#FFF5F5]'
                            }`}
                          >
                            <div className="flex items-center gap-2.5">
                              <span
                                className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${
                                  childActive ? 'bg-[#EF1B24]' : 'bg-transparent border border-[#CBD5E1]'
                                }`}
                              />
                              <span className="whitespace-nowrap">{child.label}</span>
                            </div>
                            {child.soon && (
                              <span className="text-[9px] font-medium px-1.5 py-0.2 rounded bg-[#FEF2F2] text-[#EF1B24] border border-[#FECACA] flex-shrink-0">
                                Soon
                              </span>
                            )}
                          </Link>
                        );
                      })}
                    </div>
                  )}
                </div></React.Fragment>
              );
            })}

          </nav>
        </div>

        {/* Footer Actions */}
        <div className="p-3 border-t border-[#E3EAF3] bg-[#F9FAFD] shrink-0">
          <div className="flex items-center justify-between px-1 pt-1 text-[11px] text-[#657794]">
            <span className="font-medium text-[#94A3B8]">FactoriX {profile?.release_version || "—"}</span>
            <button
              type="button"
              onClick={() => {
                void signOut().then(() => {
                  window.location.assign('/login');
                });
              }}
              className="flex items-center gap-1 hover:text-[#EF1B24] transition-colors font-medium"
            >
              <LogOut className="w-3 h-3" />
              <span>Sign out</span>
            </button>
          </div>
        </div>
      </aside>
    </>
  );
};
