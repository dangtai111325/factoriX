import React from 'react';
import { NavLink, Outlet, useLocation } from 'react-router-dom';
import { Plug } from 'lucide-react';

import { useIntegrationManagement } from './useIntegrationManagement';
import { useAuth } from '../auth';
import { canAccessIntegrations, integrationTabsFor, integrationRouteCapability } from './navigation';

export function IntegrationLayout() {
  const { state } = useAuth();
  const { capabilities, loading } = useIntegrationManagement();
  const { pathname } = useLocation();
  const required = integrationRouteCapability(pathname.replace(/\/$/, ''));
  if (state.status !== 'authenticated' || !canAccessIntegrations(state.user.role)) {
    return <p role="alert" className="fx-card p-5 text-[13px] text-[#334568]">Administrator access is required for Integrations.</p>;
  }
  return (
    <section className="space-y-5">
      <header className="flex items-start gap-3">
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-[#FEF2F2] text-[#D9141D]"><Plug size={21} aria-hidden="true" /></span>
        <div>
          <h1 className="text-[22px] font-bold tracking-tight text-[#111B37]">Integrations</h1>
          <p className="text-[13px] text-[#657794]">Discover data and manage application access.</p>
        </div>
      </header>
      <nav aria-label="Integrations" className="flex gap-6 overflow-x-auto border-b border-[#E3EAF3]">
        {integrationTabsFor(capabilities).map(tab => (
          <NavLink key={tab.path} to={tab.path} className={({ isActive }) =>
            'whitespace-nowrap border-b-2 pb-3 text-[13px] font-semibold ' +
            (isActive ? 'border-[#D9141D] text-[#D9141D]' : 'border-transparent text-[#657794] hover:text-[#111B37]')
          }>{tab.label}</NavLink>
        ))}
      </nav>
      {required && loading ? <p role="status">Checking integration access…</p>
        : required && !capabilities.includes(required) ? <p role="alert">This integration feature is unavailable.</p>
        : <Outlet />}
    </section>
  );
}
