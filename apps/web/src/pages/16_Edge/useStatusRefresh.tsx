import React, { useCallback, useEffect, useRef, useState } from 'react';
import { translateApiError } from '../../utils/apiErrors';

type ReadStatus = () => Promise<() => void>;
const REFRESH_MS = 10_000;

/** A read returns a commit callback so responses from a prior filter or an open edit can be discarded. */
export function useBackgroundRefresh(active: boolean, read: ReadStatus) {
  const [missed, setMissed] = useState(false);
  useEffect(() => {
    if (!active) {
      setMissed(false);
      return;
    }
    let disposed = false;
    let running = false;
    let timer: number | undefined;
    const refresh = async () => {
      if (disposed || running || document.hidden) return;
      running = true;
      try {
        const apply = await read();
        if (disposed) return;
        apply();
        setMissed(false);
      } catch {
        if (!disposed) setMissed(true);
      } finally {
        running = false;
        if (!disposed && !document.hidden) timer = window.setTimeout(refresh, REFRESH_MS);
      }
    };
    const onVisibility = () => {
      window.clearTimeout(timer);
      if (!document.hidden) void refresh();
    };
    if (!document.hidden) timer = window.setTimeout(refresh, REFRESH_MS);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      disposed = true;
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [active, read]);

  if (!active) return null;
  return missed
    ? <div role="alert" className="text-xs text-amber-800">Refresh failed. Showing the previous status. Retrying automatically.</div>
    : <div className="text-xs text-fx-muted">Status refreshes every 10 seconds while visible.</div>;
}

/** Initial, manual and background reads share one request shape. Actions retain their own notices. */
export function useStatusRefresh(read: ReadStatus, paused: boolean, debounceMs = 0) {
  const generation = useRef(0);
  const [loading, setLoading] = useState(true);
  const [failure, setFailure] = useState<string | null>(null);
  const load = useCallback(async () => {
    const request = ++generation.current;
    setLoading(true);
    setFailure(null);
    try {
      const apply = await read();
      if (generation.current === request) apply();
    } catch (error) {
      if (generation.current === request) {
        setFailure(error instanceof Error ? translateApiError(error) : 'Could not load status.');
      }
    } finally {
      if (generation.current === request) setLoading(false);
    }
  }, [read]);

  useEffect(() => {
    setLoading(true);
    const timer = window.setTimeout(load, debounceMs);
    return () => {
      ++generation.current;
      window.clearTimeout(timer);
    };
  }, [load, debounceMs]);

  const hint = useBackgroundRefresh(!paused && !loading && !failure, read);
  const refreshStatus = failure ? <div role="alert" className="text-[13px] text-red-700">{failure}</div> : hint;
  return { loading, load, refreshStatus, failure };
}
