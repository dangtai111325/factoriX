import React,{useEffect,useState} from 'react';
import {ApiError} from '../../api/client';
import {preview,type Point} from './explorerApi';

/** Every tab revalidates the selected integration credential / grant. */
export function AppPointInspector({applicationId,pointId,canReadLatest,canHistory,onDenied,onClose}:{
  applicationId:string;pointId:string;canReadLatest:boolean;canHistory:boolean;onDenied:()=>void;onClose:()=>void;
}) {
  const [tab,setTab]=useState<'Source'|'Latest'|'History'>('Source');
  const [result,setResult]=useState<{key:string;data?:Record<string,unknown>;error?:string}>();
  const key=applicationId+'/'+pointId+'/'+tab;
  useEffect(()=>{
    const ctrl=new AbortController(),base='/points/'+encodeURIComponent(pointId);
    const load=async()=>{
      const meta=await preview<Point>(applicationId,{method:'GET',path:base},ctrl.signal);
      if(tab==='Source')return {Name:meta.name,Code:meta.code,Origin:meta.origin_id,Asset:meta.asset_id,
        Type:meta.data_type,Unit:meta.unit,Revision:meta.schema_revision,'Point ID':meta.id};
      if(tab==='Latest'&&canReadLatest&&meta.capabilities.latest)
        return preview<Record<string,unknown>>(applicationId,{method:'GET',path:base+'/latest'},ctrl.signal);
      if(tab==='History'&&canHistory&&meta.capabilities.history)
        return preview<Record<string,unknown>>(applicationId,{method:'GET',path:base+'/history/availability'},ctrl.signal);
      throw new Error('This capability is unavailable for this application and point.');
    };
    load().then(data=>{if(!ctrl.signal.aborted)setResult({key,data});}).catch(e=>{
      if(ctrl.signal.aborted)return;
      setResult({key,error:e instanceof Error?e.message:'Inspection unavailable.'});
      if(e instanceof ApiError && [401,403].includes(e.status))onDenied();
    });
    return ()=>ctrl.abort();
  },[key,onDenied,canReadLatest,canHistory]);
  const current=result?.key===key?result:undefined;
  return <aside role="dialog" aria-label="Application point inspector" className="fixed inset-y-0 right-0 z-50 w-full max-w-lg overflow-y-auto bg-white border-l shadow-xl p-4">
    <header className="flex justify-between"><h2 className="text-lg font-bold">Application point inspector</h2><button type="button" onClick={onClose}>Close</button></header>
    <nav aria-label="Application inspector sections" className="my-3 flex gap-2">{(['Source','Latest','History'] as const)
      .filter(t=>t==='Source'||(t==='Latest'?canReadLatest:canHistory)).map(t=><button type="button" className="fx-btn-secondary"
        key={t} aria-pressed={t===tab} onClick={()=>setTab(t)}>{t}</button>)}</nav>
    {!current&&<p role="status">Loading permitted data…</p>}{current?.error&&<p role="alert">{current.error}</p>}
    {current?.data&&<dl>{Object.entries(current.data).map(([label,val])=><div key={label} className="grid grid-cols-[8rem_1fr] gap-2 text-sm border-b py-2">
      <dt>{label.replace(/_/g,' ')}</dt><dd className="break-all">{val==null?'Unavailable':typeof val==='object'?JSON.stringify(val):String(val)}</dd></div>)}</dl>}
  </aside>;
}
