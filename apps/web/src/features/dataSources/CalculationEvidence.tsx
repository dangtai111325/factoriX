import React from 'react';
import { InlineNotice } from '../../components/common/InlineNotice';
import type { CalculationObservation, Evidence } from './api';

type Calculation = NonNullable<Evidence['calculation']>;

function evaluationTime(value?: string | null, zone?: string) {
  if (!value || !Number.isFinite(Date.parse(value))) return <span>Time unavailable</span>;
  const d = new Date(value);
  const utc = d.toISOString().replace('T', ' ').replace('Z', ' UTC');
  let local: string | undefined;
  try {
    if (zone && zone !== 'UTC') {
      local = new Intl.DateTimeFormat('en-GB', { timeZone: zone, dateStyle: 'medium', timeStyle: 'medium', hourCycle: 'h23' }).format(d);
    }
  } catch { /* An old browser may not know the site timezone. Preserve UTC. */ }
  return <time dateTime={value}>{local && <span className="block">{local} · {zone}</span>}{utc}</time>;
}

export function sampleAge(sample?: string | null, evaluation?: string) {
  const age = Date.parse(evaluation || '') - Date.parse(sample || '');
  if (!Number.isFinite(age)) return 'Age unknown';
  if (age < 0) return 'Sample is later than the calculation. Check clocks.';
  if (age < 1000) return `${age} ms old`;
  if (age < 60000) return `${(age / 1000).toFixed(1)} s old`;
  return `${Math.floor(age / 60000)} min ${Math.floor(age / 1000) % 60} s old`;
}

function usage(o: CalculationObservation) {
  if (o.availability === 'MISSING') return 'No sample available';
  if (o.availability === 'NULL') return 'Sample was null';
  if (o.quality === 'BAD') return 'Value present with bad input quality';
  if (['STALE', 'DELAYED', 'PAUSED'].includes(o.quality)) return 'Previous value retained';
  return 'Value present';
}

export function CalculationVerdict({ item }: { item: Calculation }) {
  const trace = item.evidence === 'COALESCE_METADATA' ? item.decisions : undefined;
  if (!trace) return null;
  const held = item.observations?.some(o => o.quality !== 'GOOD');
  return <InlineNotice tone={trace.fallbacks || trace.unresolved || held ? 'warning' : 'info'} className="my-2">
    {trace.unresolved > 0 && <strong>{trace.unresolved} of {trace.calls} coalesce calls returned no value. </strong>}
    {trace.fallbacks > 0 && <strong>Fallback used in {trace.fallbacks} of {trace.calls} coalesce calls.</strong>}
    {!trace.unresolved && !trace.fallbacks && <strong>No coalesce fallback used.</strong>}
    {held && ' Check input quality before using this result.'}
  </InlineNotice>;
}

export function CalculationEvidence({ item, latest }: { item: Calculation; latest: Evidence['latest'] }) {
  const trace = item.evidence === 'COALESCE_METADATA' && item.decisions;
  const expression = item.display_expression || item.expression;
  return <section className="space-y-3 text-[13px] text-fx-body [overflow-wrap:anywhere]">
    <div>
      <h3 className="font-semibold text-fx-ink">Calculation · {item.strict_mode || item.mode || 'Model field'}</h3>
      {item.evaluated_at && <div className="text-xs text-fx-muted">{evaluationTime(item.evaluated_at, item.site_timezone)}</div>}
      {item.schema_revision != null && <div className="text-xs text-fx-muted">Formula revision {item.schema_revision}</div>}
      {expression && <p className="mt-2 whitespace-pre-wrap rounded-lg bg-slate-50 p-2 font-mono text-xs">{expression}</p>}
      {item.substituted && <p className="mt-1">At evaluation · {item.substituted}</p>}
      {latest && <p className="mt-1">Result · {latest.value_json == null ? 'Unavailable' : typeof latest.value_json === 'object'
        ? JSON.stringify(latest.value_json) : String(latest.value_json)} · {String(latest.quality || 'Quality unknown')}</p>}
    </div>
    {latest?.freshness === 'STALE' && <InlineNotice tone="warning">
      This result is stale. Input ages refer to the calculation time.
    </InlineNotice>}
    <CalculationVerdict item={item} />
    {trace && <div>
      <p className="font-semibold">Inputs read at evaluation</p>
      <p className="text-xs text-fx-muted">Timing, status and units were retained for this evaluation. Names follow the current catalog.</p>
      <ul className="divide-y divide-fx-border">
        {item.observations?.map(o => <li key={o.point_id} className="space-y-0.5 py-2">
          <strong>{[o.origin_label, ...o.asset_path, o.label].filter(Boolean).join(' › ')}</strong>
          <p>{o.key} · {o.unit || 'No unit'} · {o.quality} · {usage(o)}</p>
          <p>At evaluation · {o.received_time_used && 'Time since receipt · '}{sampleAge(o.sample_at, item.evaluated_at)}</p>
          <div className="text-xs text-fx-muted">{o.received_time_used ? 'Received' : 'Source time'} · {evaluationTime(o.sample_at, item.site_timezone)}</div>
        </li>)}
      </ul>
      <details>
        <summary className="cursor-pointer font-semibold">How does fallback work?</summary>
        <p className="py-1">For coalesce(power, 0), a measured zero stays zero. A missing value also returns zero, but uses the fallback. A stale value can be retained without using the fallback.</p>
      </details>
    </div>}
    {!trace && <p>{item.evidence === 'COMMITTED_INPUTS' ? 'Values captured in the same committed evaluation.'
      : item.evidence === 'OUTPUT_ONLY' ? 'Only the output is available here. Input values and fallback use cannot be verified.'
      : item.evidence === 'UNVERIFIED_REPLICA' ? 'The replica has no evaluation verified for the current field revision.'
      : 'No committed evaluation for this field revision. Check that the model is running and refresh.'}</p>}
    {!!item.recent?.length && <details>
      <summary className="cursor-pointer font-semibold text-fx-ink">Previous calculations ({item.recent.length})</summary>
      <p className="my-2 text-xs text-fx-muted">Verified decisions from the previous five evaluations. Missing or restricted evidence is omitted. Names follow the current catalog.</p>
      <ol className="divide-y divide-fx-border">
        {item.recent.map(previous => <li key={previous.evaluation_id} className="space-y-1 py-3">
          {evaluationTime(previous.evaluated_at, item.site_timezone)}
          <p>Formula revision {previous.schema_revision}{previous.zero && ' · Result was zero'}</p>
          <CalculationVerdict item={previous} />
          {previous.observations.map(o => <p key={o.point_id}>
            {[o.origin_label, ...o.asset_path, o.label].filter(Boolean).join(' › ')} · {o.unit || 'No unit'} · {o.quality} · {usage(o)}
            {' · '}{o.received_time_used && 'Time since receipt · '}{sampleAge(o.sample_at, previous.evaluated_at)}
          </p>)}
          <p className="text-xs text-fx-muted">Evaluation ID · {previous.evaluation_id}</p>
        </li>)}
      </ol>
    </details>}
    {item.inputs && <div>
      {item.coverage && <p>Coverage · {item.coverage}</p>}
      <ul>{item.inputs.map(i => <li className="border-b py-2" key={i.role + i.point_id}>
        <strong>{i.origin_label} · {i.label}</strong>
        <p>{i.valid ? String(i.value) + ' ' + (i.unit || '') : 'Unavailable'} · {i.quality || 'Unknown quality'}</p>
        {i.reason && <p>{i.reason}</p>}
        <div className="text-xs text-fx-muted">{evaluationTime(i.source_time, item.site_timezone)}</div>
      </li>)}</ul>
    </div>}
    {(item.evaluation_id || item.display_expression) && <details>
      <summary className="cursor-pointer font-semibold">Technical details</summary>
      {item.evaluation_id && <p>Evaluation ID · {item.evaluation_id}</p>}
      {item.display_expression && <p className="font-mono text-xs">{item.expression}</p>}
      {item.observations?.map(o => <p key={o.point_id}>{o.label} · {o.point_id}</p>)}
    </details>}
  </section>;
}
