import { InlineNotice } from '../../components/common/InlineNotice';
import { RemoteLoadingState } from '../../components/common/RemoteResourceState';
import { Checkbox as CheckboxControl, TextInput as InputControl, Select as SelectControl } from '../../components/common/FormControls';
import React, {useEffect,useMemo,useRef,useState} from 'react';
import { Button } from '../../components/common/Button';
import { Check, ListFilter } from 'lucide-react';
import {api} from '../../api/client';
import {subscribeSignals,type LatestMsg} from '../../lib/liveStream';
import {useApp} from '../../store/AppContext';
import {useInstallation} from '../installation';
import {checkBindings,sourcePath,type Kind,type Source} from './api';
import {SourceInspector} from './SourceInspector';
import {allMatches} from './selection';

const control = 'text-fx-body';
interface Props {
  onChoose:(sources:Source[])=>void; max?:number; kind?:Kind; assetId?:string; originId?:string;
  historyOnly?:boolean; dataType?:string; title?:string;
}
type Page={items:Source[];next_cursor:string|null};
function readPage(filter:string,cursor:string|null,signal:AbortSignal) {
  const params=new URLSearchParams(filter);
  if(cursor)params.set('cursor',cursor);
  return api<Page>('/api/v1/data-sources?'+params,{signal});
}
export function SharedSourcePicker({onChoose,max=1,kind:fixedKind,assetId,originId,historyOnly=false,dataType,title='Choose data sources'}:Props) {
  const {resources}=useApp(), {profile}=useInstallation();
  const [q,setQ]=useState(''),[kind,setKind]=useState<Kind|''>(fixedKind || '');
  const [quality,setQuality]=useState(''),[protocol,setProtocol]=useState(''),[dtype,setDtype]=useState(dataType || '');
  const [history,setHistory]=useState(historyOnly),[origin,setOrigin]=useState(originId || ''),[asset,setAsset]=useState(assetId || '');
  const [selection,setSelection]=useState<Source[]>([]),[inspect,setInspect]=useState<string|null>(null);
  const [work,setWork]=useState(false),[error,setError]=useState(''),[reload,setReload]=useState(0);
  const [nav,setNav]=useState<{filter:string;cursors:(string|null)[]}>({filter:'',cursors:[null]});
  const action=useRef<AbortController|null>(null);
  const maximum=Math.min(200,Math.max(1,max));
  const origins=useMemo(()=>{
    const options=new Map<string,string>();
    if(profile)options.set(profile.installation_id,profile.display_name);
    for(const r of resources)if(r.originInstallationId)options.set(r.originInstallationId,r.originLabel || r.name);
    return options;
  },[resources,profile]);
  const filter=useMemo(()=>{
    const p=new URLSearchParams({q:q.trim(),limit:'40'});
    for(const [key,value] of Object.entries({kind,asset_id:assetId || asset,origin_id:originId || origin,data_type:dtype,quality,protocol,history:history?'true':''})){
      if(value)p.set(key,value);
    }
    return p.toString();
  },[q,kind,assetId,asset,originId,origin,dtype,quality,protocol,history]);
  const cursors=nav.filter===filter?nav.cursors:[null],cursor=cursors[cursors.length-1],key=filter+'#'+cursor+'#'+reload;
  const [record,setRecord]=useState<{key:string;page?:Page;error?:string}>();
  const page=record?.key===key?record.page:undefined;
  const pageError=record?.key===key?record.error:'';
  useEffect(()=>{
    const ctrl=new AbortController();
    const timer=window.setTimeout(()=>{
      readPage(filter,cursor,ctrl.signal).then(page=>{if(!ctrl.signal.aborted)setRecord({key,page});})
        .catch(e=>{if(!ctrl.signal.aborted)setRecord({key,error:e.message});});
    },180);
    return ()=>{ctrl.abort();window.clearTimeout(timer);};
  },[key,filter,cursor]);
  useEffect(()=>{setError('');setWork(false);return ()=>action.current?.abort();},[filter]);
  const list=useRef<HTMLUListElement>(null);
  const [visible,setVisible]=useState<string[]>([]),[live,setLive]=useState<Record<string,LatestMsg>>({});
  useEffect(()=>{
    setVisible([]);setLive({});
    const root=list.current;
    if(!root || !page || typeof IntersectionObserver==='undefined')return;
    const ids=new Set<string>();
    const observer=new IntersectionObserver(entries=>{
      for(const e of entries){
        const id=(e.target as HTMLElement).dataset.signal;
        if(id){if(e.isIntersecting)ids.add(id);else ids.delete(id);}
      }
      setVisible([...ids].sort());
    },{root});
    root.querySelectorAll('[data-signal]').forEach(row=>observer.observe(row));
    return ()=>observer.disconnect();
  },[page]);
  const signalKey=visible.join(',');
  useEffect(()=>{
    if(!signalKey)return;
    const ids=signalKey.split(',');
    return subscribeSignals(ids,msg=>setLive(old=>({...old,[msg.signal_id]:msg})));
  },[signalKey]);
  const selected=new Set(selection.map(s=>s.point_id));
  function toggle(source:Source) {
    setSelection(old=>old.some(s=>s.point_id===source.point_id)?old.filter(s=>s.point_id!==source.point_id):
      maximum===1?[source]:old.length<maximum?[...old,source]:old);
  }
  function selectPage() {
    const next=new Map(selection.map(s=>[s.point_id,s]));
    for(const s of page?.items || [])next.set(s.point_id,s);
    if(next.size>maximum){setError('This page exceeds the selection limit of '+maximum+'. Narrow the filters.');return;}
    setError('');setSelection([...next.values()]);
  }
  async function run(all:boolean){
    const ctrl=new AbortController();action.current?.abort();action.current=ctrl;setWork(true);setError('');
    try{
      if(all){
        const choices=await allMatches(selection,maximum,c=>readPage(filter,c,ctrl.signal),ctrl.signal);
        if(!ctrl.signal.aborted)setSelection(choices);
      }else{
        const current=await checkBindings(selection,ctrl.signal);
        if(!ctrl.signal.aborted)onChoose(current);
      }
    }catch(e){if(!ctrl.signal.aborted)setError(e instanceof Error?e.message:'Source lookup failed.');}
    finally{if(!ctrl.signal.aborted)setWork(false);}
  }
  return <section aria-label={title} className="space-y-3 rounded-card border border-fx-border-strong bg-white p-3 text-[13px] text-fx-ink">
    <h3 className="flex items-center gap-2 font-semibold"><ListFilter size={16} className="text-fx-muted"/>{title}</h3><div className="flex flex-wrap gap-2">
      <InputControl type="search" value={q} placeholder="Search origin, asset, signal or field" aria-label="Search sources"
        className={control+" min-w-0 flex-1"} onChange={e=>setQ(e.target.value)}/>
      {!fixedKind && <SelectControl className={control+" !w-auto"} aria-label="Source kind" value={kind} onChange={e=>setKind(e.target.value as Kind|'')}>
        <option value="">All kinds</option><option value="signal">Signals</option><option value="model_field">Model fields</option></SelectControl>}</div>
    <div className="flex flex-wrap gap-2">
      {!originId && origins.size>0 && <SelectControl className={control+" !w-auto"} aria-label="Origin" value={origin} onChange={e=>{setOrigin(e.target.value);setAsset('');}}>
        <option value="">All origins</option>{[...origins].map(([id,name])=><option key={id} value={id}>{name}</option>)}</SelectControl>}
      {!assetId && <SelectControl aria-label="Factory, zone or asset" className={control+" !w-auto max-w-64"} value={asset} onChange={e=>setAsset(e.target.value)}>
        <option value="">All assets</option>{resources.filter(r=>!origin || (r.originInstallationId || profile?.installation_id)===origin).map(r=>
          <option key={r.id} value={r.id}>{r.originLabel || profile?.display_name} · {r.name} · {r.code}</option>)}</SelectControl>}
      <SelectControl className={control+" !w-auto"} aria-label="Quality or freshness" value={quality} onChange={e=>setQuality(e.target.value)}>
        <option value="">All qualities</option>{['GOOD','BAD','UNCERTAIN','STALE','NO_DATA'].map(v=><option key={v}>{v}</option>)}</SelectControl>
      {!dataType && <InputControl className={control+" w-28"} aria-label="Data type" placeholder="Data type" value={dtype} onChange={e=>setDtype(e.target.value)}/>}
      <InputControl className={control+" w-28"} aria-label="Protocol" placeholder="Protocol" value={protocol} onChange={e=>setProtocol(e.target.value)}/>
      {!historyOnly && <label className="flex items-center gap-1.5 text-[12px] text-fx-body"><CheckboxControl checked={history} onChange={e=>setHistory(e.target.checked)}/> Has history</label>}
    </div>
    {(error || pageError) && <InlineNotice>{error || pageError} <Button type="button" size="sm" variant="ghost" onClick={()=>setReload(n=>n+1)}>Reload</Button></InlineNotice>}
    <ul ref={list} className="max-h-72 overflow-auto divide-y divide-fx-border rounded border border-fx-border">{page?.items.map(s=>{
      const pushed=live[s.point_id], value=pushed?pushed.value:s.preview?.value;
      return <li data-signal={s.kind==='signal'?s.point_id:undefined} className={'flex items-center gap-2 px-2 py-2 ' + (selected.has(s.point_id) ? 'bg-fx-primary-tint' : 'hover:bg-fx-bg-soft')} key={s.point_id}>
        <label className="flex flex-1 items-center gap-2 min-w-0"><CheckboxControl checked={selected.has(s.point_id)}
          disabled={work || (maximum>1 && selected.size>=maximum && !selected.has(s.point_id))} onChange={()=>toggle(s)}/>
          <span>{s.label}<small className="block text-[12px] text-fx-muted">{sourcePath(s)} · {s.data_type}{s.unit?' · '+s.unit:''}</small>
            <small className="text-[12px] text-fx-muted">{value==null?'—':String(value)} · {pushed?.effective_status || s.preview?.quality || 'No reading'} · {pushed?.freshness || s.preview?.freshness || '—'}</small></span></label>
        <Button type="button" size="sm" variant="ghost" onClick={()=>setInspect(s.point_id)}>Inspect</Button></li>;
    })}</ul>
    {!page && !pageError && <RemoteLoadingState subject="sources" className="!py-3" />}
    {page?.items.length===0 && <p>No matching sources.</p>}
    <div className="flex gap-2">
      {cursors.length>1 && <Button type="button" size="sm" variant="secondary" onClick={()=>setNav({filter,cursors:cursors.slice(0,-1)})}>Previous page</Button>}
      {page?.next_cursor && <Button type="button" size="sm" variant="secondary" onClick={()=>setNav({filter,cursors:[...cursors,page.next_cursor]})}>Next page</Button>}</div>
    {maximum>1 && selection.length>0 && <ul aria-label="Selected sources" className="max-h-28 overflow-y-auto">{selection.map(s=>
      <li key={s.point_id}>{sourcePath(s)} <Button type="button" size="sm" variant="ghost" disabled={work} onClick={()=>toggle(s)}>Remove</Button></li>)}</ul>}
    <div className="flex flex-wrap gap-2">
      {maximum>1 && <><Button type="button" size="sm" variant="secondary" disabled={!page?.items.length || work} onClick={selectPage}>Select this page</Button>
        <Button type="button" size="sm" variant="secondary" disabled={!page?.items.length || work} onClick={()=>void run(true)}>Select all matching</Button>
        <span>Limit {maximum}</span></>}
      {selection.length>0 && <Button type="button" size="sm" variant="ghost" disabled={work} onClick={()=>setSelection([])}>Clear</Button>}
      <Button type="button" size="sm" icon={<Check size={14}/>} disabled={!selection.length || work} onClick={()=>void run(false)}>Choose ({selection.length})</Button>
      {work && <span role="status">Checking sources…</span>}</div>
    {inspect && <SourceInspector pointId={inspect} onClose={()=>setInspect(null)}/>}
  </section>;
}
