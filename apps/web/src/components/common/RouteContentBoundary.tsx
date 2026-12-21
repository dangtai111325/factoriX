import React, { useEffect, useRef } from 'react';
import { AlertTriangle, Home, RefreshCw } from 'lucide-react';
import { useLocation, useNavigate } from 'react-router-dom';
import { isLazyModuleLoadError } from '../../lib/lazyModuleLoad';
import { Button } from './Button';

type PageFailure = 'module' | 'render';

interface RecoveryProps {
  failure: PageFailure;
  onRefresh: () => void;
  onOverview: () => void;
}

export function PageRecovery({ failure, onRefresh, onOverview }: RecoveryProps) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  return (
    <section role="alert" aria-labelledby="route-recovery-title" className="mx-auto mt-12 max-w-xl rounded-xl border border-slate-200 bg-white p-6 text-slate-700 shadow-sm">
      <div className="flex items-start gap-3">
        <div className="rounded-lg bg-amber-50 p-2.5 text-amber-700">
          <AlertTriangle className="h-5 w-5" aria-hidden="true" />
        </div>
        <div className="min-w-0 space-y-2">
          <h2 id="route-recovery-title" ref={heading} tabIndex={-1} className="text-lg font-semibold text-slate-900">
            {failure === 'module' ? 'This page could not load' : 'This page could not be displayed'}
          </h2>
          <p className="text-sm leading-relaxed">
            {failure === 'module'
              ? 'The required application files could not be loaded. FactoriX may have been updated, or the connection may have been interrupted. Refresh to open this same page with the current version.'
              : 'An unexpected error occurred while displaying this page. You can refresh it or navigate to another page.'}
          </p>
          <p className="text-xs text-slate-500">Refreshing may discard unsaved changes.</p>
          <div className="flex flex-wrap gap-2 pt-2">
            <Button type="button" onClick={onRefresh} icon={<RefreshCw className="h-4 w-4" aria-hidden="true" />}>Refresh page</Button>
            <Button type="button" onClick={onOverview} variant="outline" icon={<Home className="h-4 w-4" aria-hidden="true" />}>Return to Overview</Button>
          </div>
        </div>
      </div>
    </section>
  );
}

interface PageBoundaryProps {
  resetKey: string;
  onRefresh: () => void;
  onOverview: () => void;
  children: React.ReactNode;
}

interface PageBoundaryState {
  resetKey: string;
  failure: PageFailure | null;
}

/** Keep errors in lazy pages within the content area so shell navigation stays usable. */
export class PageErrorBoundary extends React.Component<PageBoundaryProps, PageBoundaryState> {
  state: PageBoundaryState = { resetKey: this.props.resetKey, failure: null };

  static getDerivedStateFromError(error: unknown): Partial<PageBoundaryState> {
    return { failure: isLazyModuleLoadError(error) ? 'module' : 'render' };
  }

  static getDerivedStateFromProps(props: PageBoundaryProps, state: PageBoundaryState): Partial<PageBoundaryState> | null {
    // A different navigation gets a fresh attempt. Healthy pages are never keyed/remounted.
    return props.resetKey !== state.resetKey ? { resetKey: props.resetKey, failure: null } : null;
  }

  render() {
    if (!this.state.failure) return this.props.children;
    return <PageRecovery failure={this.state.failure} onRefresh={this.props.onRefresh} onOverview={this.props.onOverview} />;
  }
}

export function RouteContentBoundary({ children }: { children: React.ReactNode }) {
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <PageErrorBoundary
      resetKey={location.key}
      onRefresh={() => window.location.reload()}
      onOverview={() => navigate('/overview')}
    >
      {children}
    </PageErrorBoundary>
  );
}
