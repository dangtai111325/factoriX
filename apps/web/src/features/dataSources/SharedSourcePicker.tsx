import React, { useEffect, useRef, useState } from 'react';
import { api } from '../../api/client';
import { checkBindings, sourcePath, type Kind, type Source } from './api';
import { SourceInspector } from './SourceInspector';

interface Props {
  onChoose: (sources:Source[])=>void; max?: number; kind?: Kind; assetId?:string; originId?:string;
  historyOnly?:boolean; dataType?:string; title?:string;
}
export function SharedSourcePicker({onChoose,max=1,kind:fixedKind,assetId,originId,historyOnly=false,dataType,title='Choose data sources'}:Props) {
  const [q,setQ]=useState(''), [kind,setKind]=useState<Kind|''>(fixedKind || '');
  const [quality,setQuality]=useState(''),[protocol,setProtocol]=useState(''),[dtype,setDtype]=useState(dataType || '');
  const [history,setHistory]=useState(historyOnly);
  const [cursor,setCursor]=useState<string|null>(null), [items,setItems]=useState<Source[]>([]);
  const [next,setNext]=useState<string|null>(null), [busy,setBusy]=useState(true), [error,setError]=useState('');
  const [picked,setPicked]=useState<Source[]>([]), [inspect,setInspect]=useState<string|null>(null);
  const [saving,setSaving]=useState(false), queryKey=JSON.stringify([q,kind,assetId,originId,dtype,history,quality,protocol]);
  const filterRef=useRef(queryKey);
  useEffect(()=>{
    const abort=new AbortController();
    if (filterRef.current!==queryKey) {
      filterRef.current=queryKey; setItems([]); setNext(null); setCursor(null);
      if (cursor!==null) return;
    }
    setBusy(true); setError('');
    const timer=window.setTimeout(()=>{
      const params=new URLSearchParams({q,limit:'40'});
      if (kind) params.set('kind',kind);
      if (assetId) params.set('asset_id',assetId);
      if (originId) params.set('origin_id',originId);
      if (dtype) params.set('data_type',dtype);
      if (quality) params.set('quality',quality);
      if (protocol) params.set('protocol',protocol);
      if (history) params.set('history','true');
      if (cursor) params.set('cursor',cursor);
      api<{items:Source[]; next_cursor:string|null}>('/api/v1/data-sources?'+params,{signal:abort.signal})
        .then(page=>{ if (abort.signal.aborted) return;
          const visible=page.items.filter(s=>!historyOnly || s.capabilities.historical);
          setItems(old=>Array.from(new Map([...(cursor?old:[]),...visible].map(s=>[s.point_id,s])).values()));
          setNext(page.next_cursor); })
        .catch(e=>{if (!abort.signal.aborted) {setError(e.message);setNext(null);} })
        .finally(()=>{if (!abort.signal.aborted) setBusy(false);});
    },180);
    return ()=>{abort.abort();window.clearTimeout(timer);};
  },[queryKey,cursor]);
  function toggle(source:Source) {
    setPicked(old=>old.some(s=>s.point_id===source.point_id)?old.filter(s=>s.point_id!==source.point_id):
      max===1?[source]:old.length<max?[...old,source]:old);
  }
  async function choose() {
    setSaving(true);setError('');
    try {onChoose(await checkBindings(picked));} catch(e){setError(e instanceof Error?e.message:'Unable to resolve sources.');}
    finally{setSaving(false);}
  }
  return <section aria-label={title} className="rounded-lg border bg-white p-3 space-y-2 text-sm">
    <h3 className="font-semibold">{title}</h3><div className="flex gap-2">
      <input type="search" value={q} placeholder="Search origin, asset, signal or field" aria-label="Search sources"
        className="min-w-0 flex-1 rounded border px-2 py-1" onChange={e=>setQ(e.target.value)}/>
      {!fixedKind && <select aria-label="Source kind" value={kind} onChange={e=>setKind(e.target.value as Kind|'')}>
        <option value="">All types</option><option value="signal">Signals</option><option value="model_field">Model fields</option></select>}</div>
    <div className="flex flex-wrap gap-2">
      <select aria-label="Quality or freshness" value={quality} onChange={e=>setQuality(e.target.value)}>
        <option value="">All qualities</option>{['GOOD','BAD','UNCERTAIN','STALE','NO_DATA'].map(v=><option key={v}>{v}</option>)}</select>
      {!dataType && <input className="rounded border px-2 w-28" aria-label="Data type" placeholder="Data type" value={dtype} onChange={e=>setDtype(e.target.value)}/>}
      <input className="rounded border px-2 w-28" aria-label="Protocol" placeholder="Protocol" value={protocol} onChange={e=>setProtocol(e.target.value)}/>
      {!historyOnly && <label><input type="checkbox" checked={history} onChange={e=>setHistory(e.target.checked)}/> Has history</label>}
    </div>
    {error && <p role="alert">{error}</p>}
    <ul className="max-h-72 overflow-auto divide-y">{items.map(s=><li className="flex items-center gap-2 py-1" key={s.point_id}>
      <label className="flex flex-1 items-center gap-2 min-w-0"><input type="checkbox" checked={picked.some(p=>p.point_id===s.point_id)}
        disabled={max>1 && picked.length>=max && !picked.some(p=>p.point_id===s.point_id)} onChange={()=>toggle(s)}/>
        <span>{s.label}<small className="block text-slate-500">{sourcePath(s)} · {s.data_type}{s.unit?' · '+s.unit:''}</small><small>{s.preview?.value==null?'—':String(s.preview.value)} · {s.preview?.quality || 'No reading'} · {s.preview?.freshness || '—'}</small></span></label>
      <button type="button" className="underline" onClick={()=>setInspect(s.point_id)}>Inspect</button></li>)}</ul>
    {!items.length && !busy && !error && <p>No matching sources.</p>}
    {busy && <p role="status">Loading sources…</p>}
    {next && <button type="button" className="fx-btn-secondary" disabled={busy} onClick={()=>setCursor(next)}>Show more</button>}
    {max>1 && picked.length>0 && <ul aria-label="Selected sources" className="max-h-28 overflow-y-auto">{picked.map(s=>
      <li key={s.point_id}>{sourcePath(s)} <button type="button" onClick={()=>toggle(s)}>Remove</button></li>)}</ul>}
    <div className="flex flex-wrap gap-2">
      {max>1 && <button type="button" disabled={!items.length || saving} onClick={()=>setPicked(old=>Array.from(new Map(
        [...old,...items].map(s=>[s.point_id,s])).values()).slice(0,max))}>Select visible (up to {max})</button>}
      {picked.length>0 && <button type="button" onClick={()=>setPicked([])}>Clear</button>}
      <button type="button" disabled={!picked.length || saving} className="fx-btn-primary" onClick={()=>void choose()}>
        {saving?'Checking sources…':'Choose ('+picked.length+')'}</button></div>
    {inspect && <SourceInspector pointId={inspect} onClose={()=>setInspect(null)}/>}
  </section>;
}
