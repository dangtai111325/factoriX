import { InlineNotice } from '../../components/common/InlineNotice';
import { RemoteLoadingState } from '../../components/common/RemoteResourceState';
import { Button } from '../../components/common/Button';
import { X, ClipboardList, Calculator, History, Network } from 'lucide-react';
import { Link } from 'react-router-dom';
import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { RecentHistory } from './RecentHistory';
import { api } from '../../api/client';
import { sourcePath, type Evidence } from './api';

const tabs = ['Overview', 'Calculation', 'History'] as const;
const tabIcons = { Overview: ClipboardList, Calculation: Calculator, History };
function detail(label:string, value:unknown) {
  const display = value == null ? 'Unavailable' : typeof value === 'object' ? JSON.stringify(value) : String(value);
  return <div key={label} className="grid grid-cols-[7rem_minmax(0,1fr)] gap-3 border-b border-fx-border py-2 text-[13px]">
    <dt className="text-xs text-fx-muted">{label}</dt><dd className={'break-words min-w-0 text-fx-body'+(/ ID$|Field path/.test(label)?' font-mono text-[12px]':'')}>{display}</dd></div>;
}
export function SourceInspector({pointId,onClose,initialTab='Overview'}:{pointId:string;onClose:()=>void;initialTab?:typeof tabs[number]}) {
  // Mount in the top layer even when opened inside another drawer or modal.
  const inspector = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = inspector.current;
    if (!dialog) return;
    dialog.showModal();
    return () => dialog.close();
  }, []);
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
  return createPortal(
    <dialog ref={inspector} aria-label="Data Inspector" onCancel={event => { event.preventDefault(); onClose(); }}
      className="fixed inset-y-0 left-auto right-0 m-0 h-dvh max-h-none w-full max-w-full overflow-y-auto border-l border-fx-border bg-white px-5 pb-5 text-[13px] text-fx-body shadow-xl backdrop:bg-slate-900/20 sm:max-w-lg">
      <header className="sticky top-0 z-10 flex items-center justify-between gap-3 border-b border-fx-border bg-white py-4">
        <h2 className="min-w-0 break-words text-lg font-semibold text-fx-ink">{s?.label || 'Data Inspector'}</h2>
        <Button type="button" size="sm" variant="secondary" icon={<X size={14}/>} onClick={onClose}>Close</Button>
      </header>
    {active?.error && <InlineNotice className="my-3">{active.error}</InlineNotice>}
    {!active && <RemoteLoadingState subject="source" className="!py-3" />}
    {e && s && <><p className="my-3 break-words text-xs text-fx-muted">{sourcePath(s)}</p>
      {s.kind === 'signal' && s.resource_id && <Link className="inline-flex items-center gap-1.5 font-semibold text-fx-primary hover:underline"
        to={'/factory/graph?pointId=' + encodeURIComponent(s.point_id)}><Network size={14} />View in graph</Link>}
      <nav aria-label="Inspector sections" className="my-3 flex flex-wrap gap-1 border-b border-fx-border-strong pb-3">{tabs.filter(t => t !== 'Calculation' || s.kind === 'model_field').map(t=>{
        const Icon=tabIcons[t];
        return <Button key={t} type="button" size="sm" variant={t===tab?'secondary':'ghost'} aria-pressed={t===tab}
          icon={<Icon size={14}/>} onClick={()=>setTab(t)} className={t===tab?'!border-fx-primary !bg-fx-primary-tint !text-fx-ink':''}>{t}</Button>;
      })}</nav>
      {tab==='Overview' && <><dl>{detail('Value',latest?.value_json)}{detail('Unit',s.unit)}{detail('Quality',latest?.quality)}
        {detail('Freshness',latest?.freshness)}{detail('Source time',latest?.source_time)}</dl>
      <details className="mt-3"><summary className="cursor-pointer font-semibold text-fx-ink">Source details</summary><dl>{detail('Origin',s.origin_label)}{s.replica && detail('Origin link',s.link_status)}{detail('Protocol',s.protocol)}{detail('Asset',s.asset_path.join(' › '))}
        {detail('Type',s.data_type)}{detail('Revision',s.revision)}{detail('Point ID',s.point_id)}
        {detail('Source ID',s.source_id)}{s.field_path && detail('Field path',s.field_path)}</dl></details>
      <details className="mt-3"><summary className="cursor-pointer font-semibold text-fx-ink">Diagnostics</summary><dl>{detail('Reason',latest?.reason_code)}{detail('Delivery lag (ms)',latest?.delivery_lag_ms)}{detail('Connection health',latest?.connection_health)}{detail('Received',latest?.received_time)}
        {detail('Last acquired',latest?.last_acquired_at)}{detail('Last changed',latest?.last_value_changed_at)}
        {detail('Expected interval (ms)',latest?.expected_interval_ms)}</dl></details></>}
      {tab==='Calculation' && (e.calculation ? <><dl>{detail('Mode',e.calculation.strict_mode || e.calculation.mode)}
        {detail('Expression',e.calculation.expression)}{e.calculation.substituted && detail('At evaluation',e.calculation.substituted)}{detail('Evaluation',e.calculation.evaluation_id)}
        {detail('Evaluated at',e.calculation.evaluated_at)}</dl><p className="py-2 text-[13px]">
        {e.calculation.evidence==='COMMITTED_INPUTS'?'Values captured in the same committed evaluation.':e.calculation.evidence==='OUTPUT_ONLY'?'The evaluation retained its output. Individual input samples were not retained.':e.calculation.evidence==='UNVERIFIED_REPLICA'?'The replica has no evaluation verified for the current field revision.':
          'No committed evaluation for this field revision.'}</p>
        {e.calculation.inputs && <><p>Coverage {e.calculation.coverage}</p><ul>{e.calculation.inputs.map(i=><li className="border-b py-2" key={i.role+i.point_id}>
          <strong>{i.origin_label} · {i.label}</strong><p>{i.valid?String(i.value)+' '+(i.unit || ''):'Unavailable'} · {i.quality || 'Unknown quality'}</p>
          <small>{i.reason || i.source_time || 'Source time unavailable'}</small></li>)}</ul></>}</> : <p className="py-2">Calculation evidence is unavailable for this source.</p>)}
      {tab==='History' && <><dl>{detail('Modes',s.capabilities.history_modes.join(', ') || 'Unavailable')}
        {detail('Fidelity',s.capabilities.fidelity)}</dl>{s.capabilities.notes.map(n=><p key={n}>{n}</p>)}
        {s.capabilities.historical && <RecentHistory source={s}/>}
        {s.capabilities.historical && <a className="text-fx-primary underline" href={'/historian/historian?source_id='+encodeURIComponent(
          s.kind==='signal'?s.point_id:'mod:'+s.model_id+':'+s.field_path)+'&kind='+s.kind}>Open Historian</a>}</>}
    </>}
    </dialog>, document.body,
  );
}
