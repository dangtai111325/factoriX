import React from 'react';
import { NavLink } from 'react-router-dom';
import { PageHeader } from './SelectionControls';

type FeaturePageProps = React.PropsWithChildren<{
  title: string;
  subtitle?: string;
  action?: React.ReactNode;
  tabs?: readonly { path: string; label: string }[];
  activePath?: string;
}>;

/** Keep link navigation and deep links while matching the console's local Tabs controls. */
export function FeaturePage({ title, subtitle, action, tabs, activePath, children }: FeaturePageProps) {
  return (
    <section className="min-w-0 space-y-4 text-[13px] text-fx-body">
      <PageHeader title={title} subtitle={subtitle} action={action} />
      {!!tabs?.length && (
        <nav aria-label={title} className="flex items-center gap-6 overflow-x-auto border-b border-fx-border">
          {tabs.map(tab => (
            <NavLink
              key={tab.path}
              to={tab.path}
              className={({ isActive }) =>
                'shrink-0 border-b-2 pb-3 font-semibold transition-colors focus-visible:outline-offset-[-2px] ' +
                ((activePath ? tab.path === activePath : isActive)
                  ? 'border-fx-primary text-fx-primary'
                  : 'border-transparent text-fx-muted hover:text-fx-ink')
              }
            >
              {tab.label}
            </NavLink>
          ))}
        </nav>
      )}
      {children}
    </section>
  );
}
