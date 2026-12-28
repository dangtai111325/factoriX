import React, { lazy, Suspense } from 'react';
import { Dialog } from '../../../pages/13_DataModels/ui';
import { isLazyModuleLoadError, loadLazyModule } from '../../../lib/lazyModuleLoad';
import type { PopupTrendDialogProps } from './PopupTrendDialog';

const Trend = lazy(async () => ({
  default: await loadLazyModule(() => import('./PopupTrendDialog').then(m => m.PopupTrendDialog)),
}));

/** Keep the dashboard (including any Studio draft) mounted if a chart chunk
 * is unavailable. Closing is possible during loading as well as on failure. */
class TrendBoundary extends React.Component<PopupTrendDialogProps, { error: Error | null }> {
  state: { error: Error | null } = { error: null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  render() {
    const { title, onClose } = this.props;
    if (this.state.error) {
      return <Dialog open title={title || 'Ad hoc trend'} onClose={onClose}>
        <p role="alert">{isLazyModuleLoadError(this.state.error)
          ? 'The trend chart could not load. Check your connection and save any edits before refreshing the page.'
          : 'The trend could not be drawn. Close this window and try another source or time range.'}</p>
      </Dialog>;
    }
    return <Suspense fallback={<Dialog open title={title || 'Ad hoc trend'} onClose={onClose}>
      <p role="status">Loading the trend chart…</p>
    </Dialog>}>
      <Trend {...this.props} />
    </Suspense>;
  }
}

export function LazyTrendDialog(props: PopupTrendDialogProps) {
  return props.open ? <TrendBoundary {...props} /> : null;
}
