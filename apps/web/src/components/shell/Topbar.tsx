import React, { useState, useRef, useEffect, useMemo } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  Search,
  Bell,
  UserRound,
  ChevronDown,
  Lock,
  Info,
  LogOut,
  AlertCircle,
  Menu,
} from 'lucide-react';
import { useApp } from '../../store/AppContext';
import { AlarmBell } from '../../features/alarms/AlarmBell';
import { useAlarmAccess } from '../../features/alarms/alarmApi';
import { useAuth } from '../../features/auth';
import { useInstallation } from '../../features/installation';
import { CollectorState, useCollectorHealth } from './collectorHealth';
import { ChangePasswordModal } from '../modals/ChangePasswordModal';
import { AboutFactorixModal } from '../modals/AboutFactorixModal';
import { ConnectivityBanner } from './ConnectivityBanner';
import { toggleSidebar, useSidebarOpen } from './sidebarState';
import { useModelSync } from './modelSync';
import { api } from '../../api/client';
import { timeAgo } from '../../lib/format';
import { ACCOUNT_EVENTS, AuditRow, describeAudit } from '../../utils/auditText';

const ROUTE_BREADCRUMBS: Record<string, { group?: string; title: string }> = {
  '/overview': { title: 'Overview' },
  '/factory/structure': { group: 'Asset Model', title: 'Asset Hierarchy' },
  '/factory/graph': { group: 'Asset Model', title: 'Knowledge Graph' },
  '/assets/structure': { group: 'Asset Model', title: 'Asset Hierarchy' },
  '/assets/graph': { group: 'Asset Model', title: 'Knowledge Graph' },
  '/collector/connections': { group: 'Data Collector', title: 'Connections' },
  '/collector/signals': { group: 'Data Collector', title: 'Signals' },
  '/collector/add-data': { group: 'Data Collector', title: 'Add Data' },
  '/models': { title: 'Data Models' },
  '/dashboards': { title: 'Dashboard' },
  '/historian': { group: 'Historian & Storage', title: 'Storage Management' },
  '/historian/storage': { group: 'Historian & Storage', title: 'Storage Management' },
  '/historian/historian': { group: 'Historian & Storage', title: 'Historian' },
  '/edge/connection': { group: 'Edge', title: 'Center Connection' },
  '/edge/instances': { group: 'Edge', title: 'Edge Instances' },
  '/edge/sync': { group: 'Edge', title: 'Synchronization' },
  '/alarms': { group: 'Operation', title: 'Alarms & Events' },
  '/analytics': { group: 'Coming soon', title: 'Analytics' },
  '/reports': { title: 'Reports' },
  '/reports/library': { group: 'Reports', title: 'Report Library' },
  '/reports/generated': { group: 'Reports', title: 'Generated Reports' },
  '/reports/schedules': { group: 'Reports', title: 'Schedules' },
  '/administration/health': { group: 'Administration', title: 'System Health' },
  '/administration/settings': { group: 'Administration', title: 'System Settings' },
  '/administration/users': { group: 'Administration', title: 'Users & Roles' },
  '/administration/audit': { group: 'Administration', title: 'Audit Log' },
  '/administration/software-updates': { group: 'Administration', title: 'Software Updates' },
  '/administration': { group: 'Administration', title: 'Administration' },
};

/** How many activity rows the bell popover lists. */
const BELL_LIMIT = 8;

export const Topbar: React.FC = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const { setSearchOpen, resources, connections, refresh } = useApp();
  // R1-42: a change made in another tab (or while this tab was hidden) reloads the lists here.
  useModelSync(refresh);
  const collector = useCollectorHealth();
  const { state, signOut } = useAuth();
  const alarmAccess = useAlarmAccess();
  const { profile, capabilities } = useInstallation();
  const navOpen = useSidebarOpen();
  const bannerRef = useRef<HTMLDivElement>(null);

  // Banners sit in a fixed stack under the top bar; their height pushes the page content down
  // (--fx-banner-height is read by .fx-main) instead of covering it.
  useEffect(() => {
    const el = bannerRef.current;
    if (!el) return;
    const root = document.documentElement;
    const apply = () => root.style.setProperty('--fx-banner-height', `${el.offsetHeight}px`);
    apply();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(apply);
    observer.observe(el);
    return () => {
      observer.disconnect();
      root.style.setProperty('--fx-banner-height', '0px');
    };
  }, []);

  const [userMenuOpen, setUserMenuOpen] = useState(false);
  const [changePasswordOpen, setChangePasswordOpen] = useState(false);
  const [aboutModalOpen, setAboutModalOpen] = useState(false);
  const [toastMessage, setToastMessage] = useState<string | null>(null);
  // Recent faults / activity popover: fetched lazily the first time it is opened.
  const [bellOpen, setBellOpen] = useState(false);
  const [bellRows, setBellRows] = useState<AuditRow[] | null>(null);
  const [bellError, setBellError] = useState<string | null>(null);

  const userMenuRef = useRef<HTMLDivElement>(null);
  const bellRef = useRef<HTMLDivElement>(null);
  const bellButtonRef = useRef<HTMLButtonElement>(null);

  const operatorName =
    state.status === 'authenticated'
      ? state.user.full_name || state.user.login
      : 'Administrator';

  // Breadcrumbs
  const breadcrumb = useMemo(() => {
    const matched = ROUTE_BREADCRUMBS[location.pathname];
    if (matched) return matched;
    if (location.pathname.startsWith('/factory/structure') || location.pathname.startsWith('/assets/structure')) {
      return { group: 'Asset Model', title: 'Asset Hierarchy' };
    }
    if (location.pathname.startsWith('/factory/graph') || location.pathname.startsWith('/assets/graph')) {
      return { group: 'Asset Model', title: 'Knowledge Graph' };
    }
    if (location.pathname.startsWith('/factory/') || location.pathname.startsWith('/assets/')) {
      return { group: 'Asset Model', title: 'Asset Hierarchy' };
    }
    if (location.pathname.startsWith('/edge/instances')) {
      return { group: 'Edge', title: 'Edge Instances' };
    }
    if (location.pathname.startsWith('/edge/sync')) {
      return { group: 'Edge', title: 'Synchronization' };
    }
    if (location.pathname.startsWith('/edge/connection')) {
      return { group: 'Edge', title: 'Center Connection' };
    }
    if (location.pathname.startsWith('/collector/signals')) {
      return { group: 'Data Collector', title: 'Signals' };
    }
    if (location.pathname.startsWith('/collector/connections')) {
      return { group: 'Data Collector', title: 'Connections' };
    }
    if (location.pathname.startsWith('/models')) {
      return { title: 'Data Models' };
    }
    if (location.pathname.endsWith('/edit') && location.pathname.startsWith('/dashboards/')) {
      return { group: 'Dashboard', title: 'Studio' };
    }
    if (location.pathname.startsWith('/dashboards/')) {
      return { group: 'Dashboard', title: 'View' };
    }
    if (location.pathname.startsWith('/historian/storage')) {
      return { group: 'Historian & Storage', title: 'Storage Management' };
    }
    if (location.pathname.startsWith('/historian')) {
      return { group: 'Historian & Storage', title: 'Historian' };
    }
    if (location.pathname.startsWith('/administration')) {
      return { group: 'Administration', title: 'Administration' };
    }
    return { title: 'FactoriX' };
  }, [location.pathname]);

  // Sites (used for offline edge banner label)
  const sites = useMemo(() => {
    return resources.filter((r) => r.type === 'site' || r.type === 'plant');
  }, [resources]);

  // Data collector status (TC-UI-NAV-08): effective edge health, updated by polling and the live stream.
  // Only a collector that had reported before and then stopped raises the red banner.
  const offlineEdge = collector.offlineEdges[0];
  const pillDot: Record<CollectorState, string> = {
    loading: 'bg-[#CBD5E1]',
    not_configured: 'bg-[#94A3B8]',
    waiting: 'bg-[#94A3B8]',
    online: 'bg-[#10B981]',
    degraded: 'bg-[#F59E0B]',
    offline: 'bg-[#EF1B24]',
    unknown: 'bg-[#CBD5E1]',
  };

  // Close dropdowns on click outside
  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (userMenuRef.current && !userMenuRef.current.contains(e.target as Node)) {
        setUserMenuOpen(false);
      }
      if (bellRef.current && !bellRef.current.contains(e.target as Node)) {
        setBellOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  // The bell lists the latest faults and changes; nothing is requested until it is opened.
  useEffect(() => {
    if (!bellOpen || bellRows !== null) return;
    let active = true;
    setBellError(null);
    void api<{ items?: AuditRow[] }>(`/api/v1/audit-events?limit=${BELL_LIMIT}`)
      .then((page) => {
        if (active) setBellRows(page.items || []);
      })
      .catch((error) => {
        console.warn('Recent activity could not be loaded', error);
        if (active) {
          setBellRows([]);
          setBellError('Recent activity is not available.');
        }
      });
    return () => {
      active = false;
    };
  }, [bellOpen, bellRows]);

  // R4-UI-01: Esc closes the open popover and returns focus to the bell.
  useEffect(() => {
    if (!bellOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      e.stopPropagation();
      setBellOpen(false);
      bellButtonRef.current?.focus();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [bellOpen]);

  // Names for the activity rows (resources, connections and Edge nodes).
  const activityNames = useMemo(() => {
    const map = new Map<string, string>();
    resources.forEach((item) => map.set(item.id, item.name));
    connections.forEach((item) => map.set(item.id, item.name));
    collector.edges.forEach((item) => map.set(item.id, item.name));
    return map;
  }, [resources, connections, collector.edges]);
  const activityEntries = useMemo(
    () =>
      (bellRows || [])
        .filter((row) => !ACCOUNT_EVENTS.has(row.event_type))
        .slice(0, BELL_LIMIT)
        .map((row) => ({ row, text: describeAudit(row, { names: activityNames, currentActorName: 'You' }) })),
    [bellRows, activityNames],
  );
  const activityAlarm = activityEntries.some((entry) => entry.text.tone === 'error' || entry.text.tone === 'warning');

  // R4-UI-01: Esc closes the open menu and returns focus to its button.
  const userMenuButtonRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!userMenuOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      e.stopPropagation();
      setUserMenuOpen(false);
      userMenuButtonRef.current?.focus();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [userMenuOpen]);

  // Toast timer
  useEffect(() => {
    if (!toastMessage) return;
    const t = setTimeout(() => setToastMessage(null), 3000);
    return () => clearTimeout(t);
  }, [toastMessage]);

  return (
    <>
      <div ref={bannerRef} className="fx-banner-stack">
      {/* R3-OV-01: browser offline / appliance unreachable / live stream interrupted. */}
      <ConnectivityBanner />
      {/* Offline banner if an enrolled edge is offline (EDGE mode only) */}
      {capabilities.can_collect_ot && offlineEdge && (
        <div className="bg-[#EF1B24] text-white text-[12px] font-semibold px-4 py-1.5 flex flex-wrap items-center justify-between gap-x-3 gap-y-1 shadow-xs">
          <div className="flex items-center gap-2 min-w-0">
            <AlertCircle className="w-4 h-4 shrink-0" />
            <span>
              Data collection for{' '}
              {sites.find((s) => s.id === offlineEdge.siteId)?.name || offlineEdge.name}{' '}
              stopped
              {offlineEdge.lastHeartbeat
                ? ` (last report at ${new Date(offlineEdge.lastHeartbeat).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })})`
                : ''}
            </span>
          </div>
          <button
            type="button"
            onClick={() => navigate('/collector/connections')}
            className="underline hover:text-white/80 text-[11px] font-bold"
          >
            View connections
          </button>
        </div>
      )}
      </div>

      <header className="fx-topbar select-none relative z-30">
        {/* Left: Breadcrumbs & Site Selector */}
        <div className="flex items-center gap-2 md:gap-3 min-w-0">
          {/* R3-UI-01: hamburger for the off-canvas navigation below 768 px. */}
          <button
            type="button"
            onClick={toggleSidebar}
            className="md:hidden -ml-1 p-2 rounded-lg text-[#334568] hover:bg-[#F1F5FA] shrink-0"
            aria-label={navOpen ? 'Close navigation' : 'Open navigation'}
            aria-controls="fx-main-navigation"
            aria-expanded={navOpen}
          >
            <Menu className="w-5 h-5" aria-hidden="true" />
          </button>
          {/* Breadcrumbs */}
          <div className="flex items-center gap-2 text-[13px] text-[#657794] min-w-0">
            {breadcrumb.group && (
              <>
                <span className="hidden md:inline font-medium text-[#475569] whitespace-nowrap">{breadcrumb.group}</span>
                <span className="hidden md:inline text-[#CBD5E1]">›</span>
              </>
            )}
            <span className="font-bold text-[#111B37] truncate">{breadcrumb.title}</span>
          </div>

          <span className="hidden md:inline text-[#CBD5E1] mx-1">|</span>

          {profile && (
            <span
              className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold tracking-wide border border-[#D4DFEC] bg-[#F8FAFC] text-[#334568] whitespace-nowrap shrink-0"
              title={`${profile.display_name} (${profile.role})`}
            >
              {profile.role === 'CENTER' ? 'Center' : 'Edge'}
            </span>
          )}

          {/* Data Collection Status Chip (Edge mode only) */}
          {capabilities.can_collect_ot && (
          <button
            type="button"
            onClick={() => navigate('/collector/connections')}
            className="inline-flex items-center gap-1.5 px-2 sm:px-2.5 py-1 rounded-full text-[11px] font-semibold tracking-wide border border-[#D4DFEC] bg-white hover:bg-[#F8FAFC] transition-colors whitespace-nowrap shrink-0"
            title={`${collector.detail} Open Connections.`}
            aria-label={`Collector: ${collector.label}. ${collector.detail} Open Connections.`}
          >
            <span
              aria-hidden="true"
              className={`w-2 h-2 rounded-full ${pillDot[collector.state]}`}
            />
            <span className="hidden sm:inline text-[#334568]">
              Collector: {collector.state === 'waiting' ? 'waiting' : collector.state === 'unknown' ? 'unknown (no connection to appliance)' : collector.label.toLowerCase()}
            </span>
          </button>
          )}
        </div>

        {/* Right Controls */}
        <div className="flex items-center gap-1.5 sm:gap-3 shrink-0">
          {/* Global Search Bar (Ctrl+K) */}
          <button
            type="button"
            onClick={() => setSearchOpen(true)}
            aria-label="Search resources, signals, connections and data models (Ctrl+K)"
            aria-keyshortcuts="Control+K Meta+K"
            title="Search resources, signals, connections and data models (Ctrl+K)"
            className="w-9 lg:w-[200px] xl:w-[260px] 2xl:w-[340px] h-[36px] px-0 lg:px-3 shrink-0 whitespace-nowrap rounded-lg border border-[#D4DFEC] bg-white flex items-center justify-center lg:justify-between gap-2 text-[13px] text-[#94A3B8] hover:border-[#0B2545] hover:text-[#334568] transition-colors shadow-2xs"
          >
            {/* R4-UI-02: one line at every width; the label names data models too. */}
            <div className="flex items-center gap-2 min-w-0">
              <Search className="w-4 h-4 shrink-0 text-[#657794]" />
              <span className="hidden lg:inline xl:hidden truncate">Search…</span>
              <span className="hidden xl:inline 2xl:hidden truncate">Search signals, models…</span>
              <span className="hidden 2xl:inline truncate">Search resources, signals, models…</span>
            </div>
            <kbd className="hidden lg:inline shrink-0 px-1.5 py-0.5 text-[10px] font-mono bg-[#F1F5FA] border border-[#CBD5E1] rounded text-[#657794]">
              Ctrl K
            </kbd>
          </button>

          {/* Recent activity / faults popover (no navigation) */}
          {alarmAccess.capabilities.includes('alarms.read') ? <AlarmBell /> : (
          <div className="relative" ref={bellRef}>
            <button
              ref={bellButtonRef}
              type="button"
              onClick={() => setBellOpen((open) => !open)}
              className="w-9 h-9 rounded-lg border border-[#E3EAF3] bg-white hover:bg-[#F9FAFD] flex items-center justify-center text-[#334568] transition-colors relative"
              title="Recent faults and activity"
              aria-label="Recent faults and activity"
              aria-haspopup="menu"
              aria-expanded={bellOpen}
            >
              <Bell className="w-4 h-4" />
              {activityAlarm && (
                <span className="absolute top-1.5 right-1.5 w-1.5 h-1.5 rounded-full bg-[#EF1B24]" aria-hidden="true" />
              )}
            </button>

            {bellOpen && (
              <div className="absolute right-0 top-full mt-1.5 w-[320px] sm:w-[360px] rounded-xl bg-white border border-[#D4DFEC] shadow-xl z-50 animate-in fade-in slide-in-from-top-1 duration-150 overflow-hidden">
                <div className="px-3.5 py-2.5 border-b border-[#F1F5F9] flex items-center justify-between gap-2">
                  <span className="text-[12px] font-bold text-[#111B37]">Recent activity</span>
                  <button
                    type="button"
                    onClick={() => {
                      setBellOpen(false);
                      navigate('/overview');
                    }}
                    className="text-[11px] font-semibold text-[#2A82E7] hover:underline"
                  >
                    Overview
                  </button>
                </div>
                {bellRows === null ? (
                  <div className="px-3.5 py-4 text-[12px] text-[#657794]">Loading…</div>
                ) : bellError ? (
                  <div className="px-3.5 py-4 text-[12px] text-[#657794]">{bellError}</div>
                ) : activityEntries.length === 0 ? (
                  <div className="px-3.5 py-4 text-[12px] text-[#657794]">No faults or changes recorded.</div>
                ) : (
                  <ol className="max-h-[320px] overflow-y-auto divide-y divide-[#F1F5F9]">
                    {activityEntries.map(({ row, text: entry }) => (
                      <li key={row.id} className="px-3.5 py-2.5 flex items-start gap-2.5">
                        <span
                          aria-hidden="true"
                          className={`mt-1.5 w-1.5 h-1.5 rounded-full shrink-0 ${
                            entry.tone === 'error'
                              ? 'bg-[#EF1B24]'
                              : entry.tone === 'warning'
                                ? 'bg-[#F59E0B]'
                                : entry.tone === 'success'
                                  ? 'bg-[#0DBA67]'
                                  : 'bg-[#94A3B8]'
                          }`}
                        />
                        <div className="min-w-0 flex-1">
                          <p className="text-[12px] text-[#111B37] break-words">
                            <span className="font-semibold">{entry.actor}</span> {entry.action}
                          </p>
                          <div className="flex items-center justify-between gap-2 text-[11px] text-[#657794] mt-0.5">
                            <span className="truncate" title={entry.detail}>
                              {entry.detail || ''}
                            </span>
                            <time dateTime={row.occurred_at} className="whitespace-nowrap shrink-0">
                              {timeAgo(row.occurred_at)}
                            </time>
                          </div>
                        </div>
                      </li>
                    ))}
                  </ol>
                )}
              </div>
            )}
          </div>
          )}

          {/* User Menu Dropdown */}
          <div className="relative pl-1 sm:pl-2 border-l border-[#E2E8F0]" ref={userMenuRef}>
            <button
              ref={userMenuButtonRef}
              type="button"
              onClick={() => setUserMenuOpen(!userMenuOpen)}
              aria-haspopup="menu"
              aria-expanded={userMenuOpen}
              aria-label={`Account menu for ${operatorName}`}
              className="flex items-center gap-2.5 p-1 rounded-lg hover:bg-[#F8FAFC] transition-colors"
            >
              <div className="w-8 h-8 rounded-full bg-[#0B2545] text-white flex items-center justify-center text-[12px] font-bold">
                <UserRound className="w-4 h-4" />
              </div>
              <div className="hidden md:flex flex-col text-left">
                <span className="text-[12px] font-bold text-[#111B37] leading-tight">
                  {operatorName}
                </span>
                <span className="text-[10px] text-[#657794]">Administrator</span>
              </div>
              <ChevronDown className="hidden sm:block w-3.5 h-3.5 text-[#64748B]" />
            </button>

            {userMenuOpen && (
              <div className="absolute right-0 top-full mt-1.5 w-52 rounded-xl bg-white border border-[#D4DFEC] shadow-xl py-1.5 z-50 animate-in fade-in slide-in-from-top-1 duration-150 text-[13px]">
                <div className="px-3 py-2 border-b border-[#F1F5F9]">
                  <p className="font-semibold text-[#111B37] truncate">{operatorName}</p>
                  <p className="text-[11px] text-[#64748B] truncate">Administrator</p>
                </div>

                <div className="py-1">
                  <button
                    type="button"
                    onClick={() => {
                      setUserMenuOpen(false);
                      setChangePasswordOpen(true);
                    }}
                    className="w-full text-left px-3 py-2 flex items-center gap-2 text-[#334568] hover:bg-[#F8FAFC]"
                  >
                    <Lock className="w-4 h-4 text-[#64748B]" />
                    <span>Change password</span>
                  </button>

                  <button
                    type="button"
                    onClick={() => {
                      setUserMenuOpen(false);
                      setAboutModalOpen(true);
                    }}
                    className="w-full text-left px-3 py-2 flex items-center gap-2 text-[#334568] hover:bg-[#F8FAFC]"
                  >
                    <Info className="w-4 h-4 text-[#64748B]" />
                    <span>About FactoriX</span>
                  </button>
                </div>

                <div className="pt-1 border-t border-[#F1F5F9]">
                  <button
                    type="button"
                    onClick={() => {
                      setUserMenuOpen(false);
                      void signOut().then(() => {
                        window.location.assign('/login');
                      });
                    }}
                    className="w-full text-left px-3 py-2 flex items-center gap-2 text-[#EF1B24] hover:bg-[#FFF5F5]"
                  >
                    <LogOut className="w-4 h-4 text-[#EF1B24]" />
                    <span>Sign out</span>
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      </header>

      {/* Modals */}
      <ChangePasswordModal
        isOpen={changePasswordOpen}
        onClose={() => setChangePasswordOpen(false)}
        onSuccessToast={(msg) => setToastMessage(msg)}
      />

      <AboutFactorixModal
        isOpen={aboutModalOpen}
        onClose={() => setAboutModalOpen(false)}
      />

      {/* Toast Notification */}
      {toastMessage && (
        <div className="fixed bottom-5 right-5 z-50 bg-[#0B2545] text-white text-[13px] font-semibold px-4 py-2.5 rounded-lg shadow-xl animate-in fade-in duration-200">
          {toastMessage}
        </div>
      )}
    </>
  );
};
