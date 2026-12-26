import { DependencyLinks } from './DependencyLinks';
import React, { useEffect, useState } from 'react';
import { RecentHistory } from './RecentHistory';
import { api } from '../../api/client';
import { sourcePath, type Evidence } from './api';

const tabs = ['Overview','Source','Calculation','History','Dependencies','Diagnostics'] as const;
function detail(label:string, value:unknown) {
  const display = value == null ? 'Unavailable' : typeof value === 'object' ? JSON.stringify(value) : String(value);
  return <div key={label} className="grid grid-cols-[8rem_1fr] gap-2 border-b py-2 text-sm">
    <dt className="text-slate-500">{label}</dt><dd className="break-words min-w-0">{display}</dd></div>;
}
export function SourceInspector({pointId,onClose,initialTab='Overview'}:{pointId:string;onClose:()=>void;initialTab?:typeof tabs[number]}) {
  const [tab,setTab] = useState<typeof tabs[number]>(initialTab);
  const [record,setRecord] = useState<{id:string; value?:Evidence; error?:string}>();
  useEffect(() => {
    const abort = new AbortController();
    setTab(initialTab);
    api<Evidence>('/api/v1/data-sources/'+encodeURIComponent(pointId)+'/inspect',{signal:abort.signal})
      .then(value => { if (!abort.signal.aborted) setRecord({id:pointId,value}); })
      .catch(e => { if (!abort.signal.aborted) setRecord({id:pointId,error:e.message}); });
    return () => abort.abort();
  },[pointId,initialTab]);
  const active = record?.id === pointId ? record : undefined;
  const e=active?.value, s=e?.source, latest=e?.latest;
  return <aside role="dialog" aria-label="Data Inspector" className="fixed inset-y-0 right-0 z-50 w-full sm:max-w-lg overflow-y-auto border-l bg-white p-5 shadow-xl">
    <header className="flex justify-between items-center gap-3"><h2 className="text-lg font-bold">{s?.label || 'Data Inspector'}</h2>
      <button type="button" className="fx-btn-secondary" onClick={onClose}>Close</button></header>
    {active?.error && <p role="alert">{active.error}</p>}
    {!active && <p role="status">Loading source…</p>}
    {e && s && <><p className="my-3 text-xs text-slate-600">{sourcePath(s)}</p>
      <nav aria-label="Inspector sections" className="flex flex-wrap gap-1">{tabs.map(t=><button key={t} type="button" aria-pressed={t===tab}
        onClick={()=>setTab(t)} className={t===tab?'rounded bg-slate-800 px-2 py-1 text-white':'rounded border px-2 py-1'}>{t}</button>)}</nav>
      {tab==='Overview' && <dl>{detail('Value',latest?.value_json)}{detail('Unit',s.unit)}{detail('Quality',latest?.quality)}
        {detail('Freshness',latest?.freshness)}{detail('Source time',latest?.source_time)}</dl>}
      {tab==='Source' && <dl>{detail('Origin',s.origin_label)}{s.replica && detail('Origin link',s.link_status)}{detail('Protocol',s.protocol)}{detail('Asset',s.asset_path.join(' › '))}
        {detail('Type',s.data_type)}{detail('Revision',s.revision)}{detail('Point ID',s.point_id)}
        {detail('Source ID',s.source_id)}{s.field_path && detail('Field path',s.field_path)}</dl>}
      {tab==='Calculation' && (e.calculation ? <><dl>{detail('Mode',e.calculation.strict_mode || e.calculation.mode)}
        {detail('Expression',e.calculation.expression)}{e.calculation.substituted && detail('At evaluation',e.calculation.substituted)}{detail('Evaluation',e.calculation.evaluation_id)}
        {detail('Evaluated at',e.calculation.evaluated_at)}</dl><p className="py-2 text-sm">
        {e.calculation.evidence==='COMMITTED_INPUTS'?'Values captured in the same committed evaluation.':e.calculation.evidence==='OUTPUT_ONLY'?'The evaluation retained its output. Individual input samples were not retained.':e.calculation.evidence==='UNVERIFIED_REPLICA'?'The replica has no evaluation verified for the current field revision.':
          'No committed evaluation for this field revision.'}</p>
        {e.calculation.inputs && <><p>Coverage {e.calculation.coverage}</p><ul>{e.calculation.inputs.map(i=><li className="border-b py-2" key={i.role+i.point_id}>
          <strong>{i.origin_label} · {i.label}</strong><p>{i.valid?String(i.value)+' '+(i.unit || ''):'Unavailable'} · {i.quality || 'Unknown quality'}</p>
          <small>{i.reason || i.source_time || 'Source time unavailable'}</small></li>)}</ul></>}</> : <p className="py-2">Calculation evidence is unavailable for this source.</p>)}
      {tab==='History' && <><dl>{detail('Modes',s.capabilities.history_modes.join(', ') || 'Unavailable')}
        {detail('Fidelity',s.capabilities.fidelity)}</dl>{s.capabilities.notes.map(n=><p key={n}>{n}</p>)}
        {s.capabilities.historical && <RecentHistory source={s}/>}
        {s.capabilities.historical && <a className="underline" href={'/historian/historian?source_id='+encodeURIComponent(
          s.kind==='signal'?s.point_id:'mod:'+s.model_id+':'+s.field_path)+'&kind='+s.kind}>Open Historian</a>}</>}
      {tab==='Dependencies' && <><a className="inline-block py-2 text-blue-700 underline" href={'/factory/graph?pointId='+encodeURIComponent(pointId)}>Open in Knowledge Graph</a>
        <DependencyLinks key={pointId} pointId={pointId} initial={e}/></>}
      {tab==='Diagnostics' && <dl>{detail('Reason',latest?.reason_code)}{detail('Delivery lag (ms)',latest?.delivery_lag_ms)}{detail('Connection health',latest?.connection_health)}{detail('Received',latest?.received_time)}
        {detail('Last acquired',latest?.last_acquired_at)}{detail('Last changed',latest?.last_value_changed_at)}
        {detail('Expected interval (ms)',latest?.expected_interval_ms)}</dl>}
    </>}
  </aside>;
}
