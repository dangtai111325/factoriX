// React controls for creating/editing a strict two-Edge summary model in the Data Model wizard.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button } from '../../../components/common/Button';
import { errorText } from '../api';
import { getFleetEdgeMirrors, listFleetEdges } from '../../../features/edge/api';
import type { FleetEdgeItem } from '../../../features/edge/types';
import type { StrictSpec } from '../types';
import { Banner, fieldCls, labelCls } from '../ui';
import type {
  StrictDraft,
  StrictDraftIssue,
  StrictDraftValidation,
  StrictMirrorSignal,
  StrictMirrorSnapshot,
  StrictOriginOption,
  StrictSignalRole,
  StrictUnitField,
} from './strictModel';
import {
  confirmedOriginOptions,
  draftFromStrict,
  eligibleMirrorSignals,
  evaluateStrictDraft,
  findMirrorSignal,
  isStrictUuid,
  normalizeMirrorResponse,
  normalizeStrictId,
  strictSignalLabel,
  withStrictOrigin,
  withStrictSignal,
} from './strictModel';

export interface UseStrictModelControlsOptions {
  modelId: string | null;
  loadState: 'loading' | 'ready' | 'error';
  initialStrict: StrictSpec | undefined;
  onStrictSpecChange: (next: StrictSpec | undefined, previous: StrictSpec | undefined) => void;
}

export interface StrictControls {
  draft: StrictDraft;
  validation: StrictDraftValidation;
  origins: StrictOriginOption[];
  originsLoading: boolean;
  originsError: string | null;
  mirrors: Record<string, StrictMirrorSnapshot>;
  mirrorLoading: Record<string, boolean>;
  mirrorErrors: Record<string, string>;
  setEnabled: (enabled: boolean) => void;
  setUnit: (field: StrictUnitField, value: string) => void;
  setFactoryKey: (index: number, key: string) => void;
  setOrigin: (index: number, originId: string) => void;
  setSignal: (index: number, role: StrictSignalRole, signalId: string) => void;
  retryOrigins: () => void;
  retryMirror: (originId: string) => void;
}

export function useStrictModelControls(opts: UseStrictModelControlsOptions): StrictControls {
  const { modelId, loadState, initialStrict, onStrictSpecChange } = opts;
  const [draft, setDraft] = useState<StrictDraft>(() => draftFromStrict(initialStrict));
  const [origins, setOrigins] = useState<StrictOriginOption[]>([]);
  const [originsLoading, setOriginsLoading] = useState(false);
  const [originsError, setOriginsError] = useState<string | null>(null);
  const [mirrors, setMirrors] = useState<Record<string, StrictMirrorSnapshot>>({});
  const [mirrorLoading, setMirrorLoading] = useState<Record<string, boolean>>({});
  const [mirrorErrors, setMirrorErrors] = useState<Record<string, string>>({});

  const originsRef = useRef(origins);
  originsRef.current = origins;
  const originsInFlightRef = useRef(false);
  const originsLoadedRef = useRef(false);
  const mirrorInFlightRef = useRef<Set<string>>(new Set());

  const initKeyRef = useRef('');
  const initDraftRef = useRef<StrictDraft | null>(null);
  const initPendingRef = useRef(false);
  const lastEmittedSpecRef = useRef<string>('null');
  const lastSpecRef = useRef<StrictSpec | undefined>(undefined);

  // Reset the draft from the loaded model once it is ready; later parent updates of `initialStrict`
  // are our own emitted spec and must not reset the controls.
  useEffect(() => {
    if (loadState !== 'ready') return;
    const key = `${modelId ?? 'new'}:ready`;
    if (initKeyRef.current === key) return;
    initKeyRef.current = key;
    const nextDraft = draftFromStrict(initialStrict);
    initDraftRef.current = nextDraft;
    initPendingRef.current = true;
    setDraft(nextDraft);
  }, [loadState, modelId, initialStrict]);

  const loadOrigins = useCallback(async (force = false) => {
    if (originsInFlightRef.current) return;
    if (originsLoadedRef.current && !force) return;
    originsInFlightRef.current = true;
    setOriginsLoading(true);
    setOriginsError(null);
    try {
      const edges: FleetEdgeItem[] = [];
      let offset = 0;
      for (let page = 0; page < 5; page += 1) {
        const res = await listFleetEdges({ limit: 200, offset });
        const items = Array.isArray(res?.items) ? res.items : [];
        edges.push(...items);
        const total = typeof res?.total === 'number' ? res.total : edges.length;
        if (items.length === 0 || edges.length >= total || items.length < 200) break;
        offset += items.length;
      }
      setOrigins(confirmedOriginOptions(edges));
      originsLoadedRef.current = true;
    } catch (err) {
      setOriginsError(errorText(err, 'Could not load Edge origins.'));
    } finally {
      originsInFlightRef.current = false;
      setOriginsLoading(false);
    }
  }, []);

  const loadMirror = useCallback(async (originId: string) => {
    const id = normalizeStrictId(originId);
    if (!isStrictUuid(id) || mirrorInFlightRef.current.has(id)) return;
    const edge = originsRef.current.find((o) => o.originInstallationId === id);
    if (!edge) return;
    mirrorInFlightRef.current.add(id);
    setMirrorLoading((prev) => ({ ...prev, [id]: true }));
    setMirrorErrors((prev) => {
      if (!(id in prev)) return prev;
      const next = { ...prev };
      delete next[id];
      return next;
    });
    try {
      const raw = await getFleetEdgeMirrors(edge.edgeId);
      const snapshot = normalizeMirrorResponse(raw);
      if (snapshot.originInstallationId !== id) {
        throw new Error('Mirrored signals response belongs to a different Edge origin.');
      }
      setMirrors((prev) => ({ ...prev, [id]: snapshot }));
    } catch (err) {
      setMirrorErrors((prev) => ({ ...prev, [id]: errorText(err, 'Could not load mirrored signals.') }));
    } finally {
      mirrorInFlightRef.current.delete(id);
      setMirrorLoading((prev) => {
        if (!(id in prev)) return prev;
        const next = { ...prev };
        delete next[id];
        return next;
      });
    }
  }, []);

  useEffect(() => {
    if (!draft.enabled) return;
    if (originsLoadedRef.current || originsLoading || originsError) return;
    void loadOrigins(false);
  }, [draft.enabled, originsLoading, originsError, loadOrigins]);

  useEffect(() => {
    if (!draft.enabled || originsLoading || originsError) return;
    const ids = Array.from(
      new Set(
        draft.factories
          .map((f) => normalizeStrictId(f.originId))
          .filter((id) => isStrictUuid(id)),
      ),
    );
    ids.forEach((id) => {
      if (mirrors[id] || mirrorErrors[id] || mirrorLoading[id]) return;
      void loadMirror(id);
    });
  }, [draft.enabled, draft.factories, originsLoading, originsError, mirrors, mirrorErrors, mirrorLoading, loadMirror]);

  const validation = useMemo(
    () =>
      evaluateStrictDraft(draft, {
        originOptions: origins,
        originsLoading,
        originsError,
        mirrors,
        mirrorLoading,
        mirrorErrors,
      }),
    [draft, origins, originsLoading, originsError, mirrors, mirrorLoading, mirrorErrors],
  );

  const onSpecRef = useRef(onStrictSpecChange);
  onSpecRef.current = onStrictSpecChange;
  useEffect(() => {
    if (loadState !== 'ready') return;
    if (initPendingRef.current) {
      if (draft !== initDraftRef.current) return;
      initPendingRef.current = false;
      lastEmittedSpecRef.current = JSON.stringify(validation.spec ?? null);
      lastSpecRef.current = validation.spec;
      return;
    }
    const nextSpec = validation.spec;
    const fingerprint = JSON.stringify(nextSpec ?? null);
    if (fingerprint === lastEmittedSpecRef.current) return;
    const previous = lastSpecRef.current;
    lastEmittedSpecRef.current = fingerprint;
    if (nextSpec) lastSpecRef.current = nextSpec;
    onSpecRef.current(nextSpec, nextSpec ? previous : undefined);
  }, [draft, loadState, validation.spec]);

  const setEnabled = useCallback((enabled: boolean) => {
    setDraft((prev) => ({ ...prev, enabled }));
  }, []);
  const setUnit = useCallback((field: StrictUnitField, value: string) => {
    setDraft((prev) => ({ ...prev, [field]: value }));
  }, []);
  const setFactoryKey = useCallback((index: number, key: string) => {
    setDraft((prev) => ({
      ...prev,
      factories: prev.factories.map((f, i) => (i === index ? { ...f, key } : { ...f })),
    }));
  }, []);
  const setOrigin = useCallback((index: number, originId: string) => {
    setDraft((prev) => withStrictOrigin(prev, index, originId, originsRef.current));
  }, []);
  const setSignal = useCallback((index: number, role: StrictSignalRole, signalId: string) => {
    setDraft((prev) => withStrictSignal(prev, index, role, signalId));
  }, []);
  const retryOrigins = useCallback(() => {
    void loadOrigins(true);
  }, [loadOrigins]);
  const retryMirror = useCallback(
    (originId: string) => {
      void loadMirror(originId);
    },
    [loadMirror],
  );

  return {
    draft,
    validation,
    origins,
    originsLoading,
    originsError,
    mirrors,
    mirrorLoading,
    mirrorErrors,
    setEnabled,
    setUnit,
    setFactoryKey,
    setOrigin,
    setSignal,
    retryOrigins,
    retryMirror,
  };
}

const IssueList: React.FC<{ issues: StrictDraftIssue[] }> = ({ issues }) => {
  if (!issues.length) return null;
  return (
    <ul className="mt-1 space-y-0.5 text-[11px] text-red-700" role="alert">
      {issues.map((issue, idx) => (
        <li key={`${issue.code}:${idx}`}>{issue.message}</li>
      ))}
    </ul>
  );
};

export interface StrictModelSectionProps {
  controls: StrictControls;
  onToggle: (enabled: boolean) => void;
}

export const StrictModelSection: React.FC<StrictModelSectionProps> = ({ controls, onToggle }) => {
  const {
    draft,
    validation,
    origins,
    originsLoading,
    originsError,
    mirrors,
    mirrorLoading,
    mirrorErrors,
    setUnit,
    setFactoryKey,
    setOrigin,
    setSignal,
    retryOrigins,
    retryMirror,
  } = controls;
  const enabled = draft.enabled;
  const unitIssues = validation.issues.filter((it) => it.role === 'unit');
  const globalIssues = validation.issues.filter((it) => it.role === 'global');
  const issueFor = (factoryIndex: number, role: StrictDraftIssue['role']) =>
    validation.issues.filter((it) => it.factoryIndex === factoryIndex && it.role === role);

  const usedSignalsFor = (index: number, role: StrictSignalRole): Set<string> => {
    const used = new Set<string>();
    draft.factories.forEach((f, fi) => {
      const pairs: Array<[StrictSignalRole, string]> = [
        ['production', f.productionRateSignalId],
        ['power', f.powerSignalId],
      ];
      pairs.forEach(([r, value]) => {
        const id = normalizeStrictId(value);
        if (id && !(fi === index && r === role)) used.add(id);
      });
    });
    return used;
  };

  const renderSignalSelect = (
    index: number,
    role: StrictSignalRole,
    label: string,
    value: string,
    options: StrictMirrorSignal[],
    expectedUnit: string,
    mirror: StrictMirrorSnapshot | undefined,
    disabled: boolean,
  ) => {
    const id = `dm-strict-${role}-${index}`;
    const selectedId = normalizeStrictId(value);
    const choice = options.find((s) => s.id === selectedId);
    const inOptions = Boolean(choice);
    const extra = !inOptions && selectedId ? findMirrorSignal(mirror, selectedId) : undefined;
    const used = usedSignalsFor(index, role);
    const hasChoice = options.length > 0;
    const roleLabel = role === 'production' ? 'production-rate' : 'power';
    return (
      <div>
        <label htmlFor={id} className={labelCls}>
          {label}
        </label>
        <select
          id={id}
          value={selectedId}
          disabled={disabled || (!hasChoice && !selectedId)}
          aria-invalid={issueFor(index, role).length > 0}
          onChange={(e) => setSignal(index, role, e.target.value)}
          className={`${fieldCls} ${issueFor(index, role).length ? 'border-red-400' : ''}`}
        >
          <option value="">
            {hasChoice ? `Select ${roleLabel} signal (${expectedUnit})…` : `No active signals with unit ${expectedUnit}`}
          </option>
          {options.map((s) => (
            <option key={s.id} value={s.id} disabled={used.has(s.id) && s.id !== selectedId}>
              {strictSignalLabel(s)}
            </option>
          ))}
          {selectedId && !inOptions && (
            <option value={selectedId}>
              {extra
                ? `Unavailable (${extra.name || extra.key}) · ${extra.unit ?? 'no unit'} · ${selectedId.slice(0, 8)}…`
                : `Unavailable signal · ${selectedId.slice(0, 8)}…`}
            </option>
          )}
        </select>
        {choice?.resourcePath && <p className="mt-1 break-words text-xs text-slate-600">{choice.resourcePath}</p>}
        {selectedId && <p className="mt-1 break-all font-mono text-[10px] text-[#657794]">Signal ID: {selectedId}</p>}
        <IssueList issues={issueFor(index, role)} />
      </div>
    );
  };

  return (
    <section aria-label="Strict two-Edge summary" className="space-y-3 border-t border-slate-100 pt-4">
      <label className="flex cursor-pointer items-start gap-2.5">
        <input
          type="checkbox"
          checked={enabled}
          onChange={(e) => onToggle(e.target.checked)}
          className="mt-0.5 h-4 w-4 accent-[#111B37]"
        />
        <span className="min-w-0">
          <span className="block text-[13px] font-bold text-[#111B37]">Strict two-Edge summary</span>
          <span className="block text-[12px] leading-relaxed text-[#657794]">
            Evaluate two confirmed Edge origins from mirrored replica signals only, every second including unchanged data. Any
            missing, inactive, unauthorized, stale or skewed source returns null with a reason and coverage. Legacy models stay
            unchanged unless this option is enabled.
          </span>
        </span>
      </label>

      {enabled && (
        <div className="space-y-3">
          {originsError && (
            <Banner
              tone="error"
              action={
                <Button size="sm" variant="outline" onClick={retryOrigins}>
                  Retry
                </Button>
              }
            >
              Could not load confirmed Edge origins: {originsError}
            </Banner>
          )}
          {originsLoading && (
            <p className="text-[12px] text-[#657794]" role="status">
              Loading confirmed Edge origins…
            </p>
          )}
          {!originsLoading && !originsError && origins.length < 2 && (
            <Banner tone="warning">
              At least two confirmed Edge origins are required. Confirm Edge installations before creating a strict summary model.
            </Banner>
          )}

          <fieldset>
            <legend className={labelCls}>Expected signal units</legend>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              <div>
                <label htmlFor="dm-strict-unit-production" className="mb-1 block text-[11px] font-semibold text-[#334568]">
                  Production rate
                </label>
                <input
                  id="dm-strict-unit-production"
                  value={draft.productionUnit}
                  maxLength={32}
                  onChange={(e) => setUnit('productionUnit', e.target.value)}
                  placeholder="t/h"
                  className={fieldCls}
                />
              </div>
              <div>
                <label htmlFor="dm-strict-unit-power" className="mb-1 block text-[11px] font-semibold text-[#334568]">
                  Power
                </label>
                <input
                  id="dm-strict-unit-power"
                  value={draft.powerUnit}
                  maxLength={32}
                  onChange={(e) => setUnit('powerUnit', e.target.value)}
                  placeholder="kW"
                  className={fieldCls}
                />
              </div>
              <div>
                <label htmlFor="dm-strict-unit-ratio" className="mb-1 block text-[11px] font-semibold text-[#334568]">
                  Specific energy
                </label>
                <input
                  id="dm-strict-unit-ratio"
                  value={draft.specificEnergyUnit}
                  maxLength={32}
                  onChange={(e) => setUnit('specificEnergyUnit', e.target.value)}
                  placeholder="kWh/t"
                  className={fieldCls}
                />
              </div>
            </div>
            <p className="mt-1 text-[11px] text-[#657794]">Each bound signal must report exactly this unit; units are never converted.</p>
            <IssueList issues={unitIssues} />
          </fieldset>

          {draft.factories.slice(0, 2).map((factory, index) => {
            const originId = normalizeStrictId(factory.originId);
            const otherOrigin = normalizeStrictId(draft.factories[1 - index]?.originId);
            const originKnown = origins.some((o) => o.originInstallationId === originId);
            const originOption = origins.find((o) => o.originInstallationId === originId);
            const mirror = originId ? mirrors[originId] : undefined;
            const mirrorBusy = Boolean(mirrorLoading[originId]);
            const mirrorError = mirrorErrors[originId] || null;
            const productionOptions = eligibleMirrorSignals(mirror, originId, draft.productionUnit);
            const powerOptions = eligibleMirrorSignals(mirror, originId, draft.powerUnit);
            return (
              <div key={index} className="space-y-2 rounded-lg border border-[#E2E8F0] bg-[#F8FAFC] p-3">
                <h3 className="text-[12px] font-bold text-[#111B37]">Factory source {index + 1}</h3>
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                  <div>
                    <label htmlFor={`dm-strict-key-${index}`} className={labelCls}>
                      Factory key <span className="text-red-600">*</span>
                    </label>
                    <input
                      id={`dm-strict-key-${index}`}
                      value={factory.key}
                      maxLength={64}
                      spellCheck={false}
                      aria-invalid={issueFor(index, 'key').length > 0}
                      onChange={(e) => setFactoryKey(index, e.target.value)}
                      placeholder={index === 0 ? 'line_a' : 'line_b'}
                      className={`${fieldCls} font-mono ${issueFor(index, 'key').length ? 'border-red-400' : ''}`}
                    />
                    <p className="mt-1 text-[10px] text-[#657794]">Prefixes {factory.key.trim() || 'this factory'}_production_rate and _power.</p>
                    <IssueList issues={issueFor(index, 'key')} />
                  </div>
                  <div>
                    <label htmlFor={`dm-strict-origin-${index}`} className={labelCls}>
                      Confirmed Edge origin <span className="text-red-600">*</span>
                    </label>
                    <select
                      id={`dm-strict-origin-${index}`}
                      value={originId}
                      disabled={originsLoading || Boolean(originsError)}
                      aria-invalid={issueFor(index, 'origin').length > 0}
                      onChange={(e) => setOrigin(index, e.target.value)}
                      className={`${fieldCls} ${issueFor(index, 'origin').length ? 'border-red-400' : ''}`}
                    >
                      <option value="">Select a confirmed Edge origin…</option>
                      {origins.map((o) => (
                        <option
                          key={o.originInstallationId}
                          value={o.originInstallationId}
                          disabled={Boolean(otherOrigin) && o.originInstallationId === otherOrigin}
                        >
                          {o.label || 'Edge'} — {o.linkStatus || 'UNKNOWN'} · {o.originInstallationId}
                        </option>
                      ))}
                      {originId && !originKnown && (
                        <option value={originId}>
                          {originsLoading ? 'Loading origin' : 'Unavailable origin'} · {originId}
                        </option>
                      )}
                    </select>
                    {originId && <p className="mt-1 break-all font-mono text-[10px] text-[#657794]">Origin ID: {originId}</p>}
                    <IssueList issues={issueFor(index, 'origin')} />
                  </div>
                </div>

                {originOption && (
                  <div className="space-y-2">
                    {mirrorError ? (
                      <div className="flex flex-wrap items-center gap-2 text-[11px] text-red-700" role="alert">
                        <span className="min-w-0 flex-1">Could not load mirrored signals: {mirrorError}</span>
                        <Button size="sm" variant="outline" onClick={() => retryMirror(originId)}>
                          Retry
                        </Button>
                      </div>
                    ) : mirrorBusy || !mirror ? (
                      <p className="text-[11px] text-[#657794]" role="status">
                        Loading mirrored signals for this origin…
                      </p>
                    ) : (
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                        {renderSignalSelect(
                          index,
                          'production',
                          `Production-rate signal (${draft.productionUnit.trim() || 'unit'})`,
                          factory.productionRateSignalId,
                          productionOptions,
                          draft.productionUnit.trim(),
                          mirror,
                          false,
                        )}
                        {renderSignalSelect(
                          index,
                          'power',
                          `Power signal (${draft.powerUnit.trim() || 'unit'})`,
                          factory.powerSignalId,
                          powerOptions,
                          draft.powerUnit.trim(),
                          mirror,
                          false,
                        )}
                      </div>
                    )}
                  </div>
                )}
                {!originOption && originId && !issueFor(index, 'origin').length && (
                  <p className="text-[11px] text-[#657794]">Select a confirmed Edge origin to load its mirrored signals.</p>
                )}
              </div>
            );
          })}

          <IssueList issues={globalIssues} />
          {validation.pending && (
            <p className="text-[12px] text-[#657794]" role="status">
              Verifying confirmed Edge origins and mirrored signals…
            </p>
          )}
          {!validation.valid && !validation.pending && validation.issues.length > 0 && (
            <p className="text-[11px] font-semibold text-red-700" role="alert">
              Strict mode needs {validation.issues.length} fix{validation.issues.length === 1 ? '' : 'es'} before continuing.
            </p>
          )}

          {validation.spec && validation.outputKeys.length > 0 && (
            <div className="rounded-lg border border-[#E2E8F0] bg-white p-3">
              <h3 className="text-[12px] font-bold text-[#111B37]">Generated body output fields</h3>
              <p className="mt-0.5 text-[11px] text-[#657794]">
                Created or updated in Body for this strict model. Per-factory fields use your factory keys; totals, ratio, status
                and metadata use the strict evaluator output contract.
              </p>
              <ul className="mt-2 flex flex-wrap gap-1.5">
                {validation.outputKeys.map((key) => (
                  <li key={key} className="rounded border border-[#D4DFEC] bg-[#F8FAFC] px-1.5 py-0.5 font-mono text-[10px] text-[#334568]">
                    {key}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </section>
  );
};
