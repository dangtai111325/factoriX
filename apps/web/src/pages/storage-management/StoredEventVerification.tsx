/**
 * Real stored-event verification for a newly created (or existing) subtable.
 *
 * Reads the actual recorded rows through the Historian described query
 * (`POST /api/v1/historian/query`, mode=`recorded`, source `subtable:<db>.<table>:<column>`).
 * Nothing is generated or simulated: when recording has not started, or no row exists yet, the
 * panel says so honestly and waits for the first real stored event.
 */
import { storageObjectPath } from '../../lib/storageRoutes';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, CheckCircle2, Loader2, RefreshCw } from 'lucide-react';
import { errorText } from '../historian/hsUi';
import { queryHistorianSeries, type HistorianSeriesResult } from '../../lib/storagePhysicalApi';

export interface StoredEventVerificationProps {
  database: string;
  subtable: string;
  columns: string[];
  /** Whether recording was requested to start; false shows an explicit prompt instead of polling. */
  startRecording: boolean;
  objectId?: string;
  className?: string;
}

interface RowState {
  token: string;
  column: string;
  series: HistorianSeriesResult | null;
}

const STATUS_HINT: Record<string, string> = {
  NO_TABLE: 'The recorded table does not exist yet (or is not visible yet).',
  NO_VALUE_COLUMN: 'The table has no value column for this binding.',
  NOT_FOUND: 'The Historian did not return this series.',
  UNAVAILABLE: 'History storage is unavailable right now.',
  ERROR: 'The Historian query failed.',
  NO_DATA: 'No recorded row yet in the checked window.',
};

export const StoredEventVerificationPanel: React.FC<StoredEventVerificationProps> = ({
  database,
  subtable,
  columns,
  startRecording,
  objectId,
  className = '',
}) => {
  const [rows, setRows] = useState<RowState[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [checkedAt, setCheckedAt] = useState<number | null>(null);
  const aliveRef = useRef(true);
  const inflightRef = useRef(false);

  const tokens = useMemo(
    () => columns.map((column) => ({ column, token: `subtable:${database}.${subtable}:${column}` })),
    [database, subtable, columns],
  );

  const check = useCallback(async () => {
    if (!tokens.length || inflightRef.current) return;
    inflightRef.current = true;
    setLoading(true);
    setError(null);
    try {
      const end = new Date();
      const start = new Date(end.getTime() - 15 * 60_000);
      const res = await queryHistorianSeries(
        {
          sources: tokens.map((t) => t.token),
          start: start.toISOString(),
          end: end.toISOString(),
          mode: 'recorded',
          resolution: 'auto',
          max_points: 20,
        },
        undefined,
      );
      if (!aliveRef.current) return;
      const byKey = new Map((res.series_list || []).map((s) => [s.series_key, s]));
      setRows(tokens.map((t) => ({ ...t, series: byKey.get(t.token) || null })));
      setCheckedAt(Date.now());
    } catch (err) {
      if (!aliveRef.current) return;
      setError(errorText(err));
    } finally {
      inflightRef.current = false;
      if (aliveRef.current) setLoading(false);
    }
  }, [tokens]);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (!startRecording || !tokens.length) return;
    void check();
    const timer = window.setInterval(() => void check(), 5000);
    return () => window.clearInterval(timer);
  }, [startRecording, tokens, check]);

  if (!columns.length) return null;
  const objectPath = objectId ? storageObjectPath(objectId) : null;

  if (!startRecording) {
    return (
      <section className={`rounded-xl border border-amber-200 bg-amber-50/80 p-4 text-[12px] text-amber-950 space-y-2 ${className}`}>
        <div className="flex items-center gap-2 font-semibold">
          <AlertTriangle className="w-4 h-4 text-amber-700" aria-hidden="true" />
          Recording was not started when this subtable was created
        </div>
        <p>
          No stored event can appear until recording is started and a bound source changes. Open the object and start recording to verify the first stored row.
        </p>
        {objectPath && (
          <Link to={objectPath} className="inline-flex items-center gap-1.5 h-8 px-3 rounded-lg border border-amber-300 bg-white text-[12px] font-semibold text-amber-950 hover:bg-amber-100">
            Open object to start recording
          </Link>
        )}
      </section>
    );
  }

  const anyStored = rows.some((r) => r.series && r.series.points.length > 0 && r.series.status === 'OK');

  return (
    <section className={`rounded-xl border border-[#E3EAF3] bg-white p-4 space-y-3 ${className}`} aria-live="polite">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-[13px] font-bold text-[#111B37]">Verify first stored event</h3>
          <p className="text-[11px] text-[#657794]">
            Real recorded rows queried from the Historian (<span className="font-mono">mode=recorded</span>, source{' '}
            <span className="font-mono">subtable:{database}.{subtable}:&lt;column&gt;</span>, last 15 min). No rows are generated or simulated.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {loading && <Loader2 className="w-3.5 h-3.5 animate-spin text-[#657794]" aria-label="Checking stored rows" />}
          <button
            type="button"
            onClick={() => void check()}
            disabled={loading}
            className="inline-flex items-center gap-1.5 h-8 px-2.5 rounded-lg border border-[#D4DFEC] bg-white text-[12px] font-semibold text-[#334568] hover:bg-[#F9FAFD] disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
            Check again
          </button>
        </div>
      </div>
      {error && (
        <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-[12px] text-red-800">
          Stored rows could not be checked: {error}
        </div>
      )}
      <div className="overflow-x-auto border border-[#E3EAF3] rounded-lg">
        <table className="fx-table min-w-[560px]">
          <thead>
            <tr>
              <th>Column / token</th>
              <th>Stored rows</th>
              <th>Last stored value</th>
              <th>Quality / time</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {tokens.map((t) => {
              const row = rows.find((r) => r.token === t.token);
              const s = row?.series || null;
              const pts = s?.points || [];
              const last = pts.length ? pts[pts.length - 1] : null;
              const total = s?.total ?? pts.length;
              const status = s ? s.status : loading || !checkedAt ? 'CHECKING' : 'NO_DATA';
              return (
                <tr key={t.token}>
                  <td>
                    <div className="font-mono font-semibold text-[#111B37]">{t.column}</div>
                    <div className="font-mono text-[10px] text-[#657794] break-all">{t.token}</div>
                  </td>
                  <td className="tabular-nums whitespace-nowrap">
                    {s && total > 0 ? (
                      <span className="inline-flex items-center gap-1 font-semibold text-[#0DBA67]">
                        <CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" /> {total} row{total === 1 ? '' : 's'}
                      </span>
                    ) : (
                      <span className="text-[#94A3B8]">0</span>
                    )}
                  </td>
                  <td className="font-mono text-[12px] break-all">{last ? String(last.value ?? 'null') : '—'}</td>
                  <td className="text-[11px] text-[#657794] whitespace-nowrap">
                    {last ? (
                      <>
                        <div>{last.quality || 'quality not stored'}</div>
                        <div>{new Date(last.ts).toLocaleString()}</div>
                      </>
                    ) : (
                      '—'
                    )}
                  </td>
                  <td className="text-[11px]">
                    {status === 'CHECKING' ? (
                      <span className="inline-flex items-center gap-1 text-[#657794]"><Loader2 className="w-3 h-3 animate-spin" /> Checking…</span>
                    ) : status === 'OK' && total > 0 ? (
                      <span className="text-emerald-800 font-semibold">Recorded row found</span>
                    ) : status === 'OK' ? (
                      <span className="text-amber-800">Waiting for first row (window has no change yet)</span>
                    ) : (
                      <span className="text-[#657794]">{STATUS_HINT[status] || status}</span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="text-[11px] text-[#657794]">
        {anyStored
          ? 'The first real stored row is visible through the Historian recorded query.'
          : 'No stored row has been written yet. Recording writes a row when the bound source changes (or on the configured rule); keep this panel open or check again.'}
        {checkedAt ? ` Last checked ${new Date(checkedAt).toLocaleTimeString()}.` : ''}
        {objectPath && (
          <>
            {' '}
            <Link to={objectPath} className="font-semibold text-[#0B2545] underline">
              Open object
            </Link>
          </>
        )}
      </p>
    </section>
  );
};
