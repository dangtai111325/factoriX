import React,{useEffect,useState} from 'react';
import {Button} from '../../components/common/Button';
import {api} from '../../api/client';
import type {Evidence} from './api';

function link(kind:string,id:string) {
  const key=encodeURIComponent(id);
  if(kind==='model') return '/models?model='+key;
  if(kind==='dashboard_widget')return '/dashboards/'+key;
  if(kind==='connection')return '/collector/connections?connectionId='+key;
  return null;
}
export function DependencyLinks({pointId,initial}:{pointId:string;initial?:Evidence}) {
  const [offsets,setOffsets]=useState([0]), offset=offsets[offsets.length-1];
  const [record,setRecord]=useState<{key:string;data?:Evidence;error?:string}>(),key=pointId+':'+offset;
  useEffect(()=>{
    if(!offset && initial)return;
    const ctrl=new AbortController();
    api<Evidence>('/api/v1/data-sources/'+encodeURIComponent(pointId)+'/inspect?dependency_offset='+offset+'&dependency_limit=20',{signal:ctrl.signal})
      .then(data=>{if(!ctrl.signal.aborted)setRecord({key,data});})
      .catch(e=>{if(!ctrl.signal.aborted)setRecord({key,error:e.message});});
    return ()=>ctrl.abort();
  },[pointId,key,initial,offset]);
  const current=offset===0 && initial?initial:record?.key===key?record.data:undefined;
  if(!current)return <p role="status">{record?.key===key && record.error?record.error:'Loading dependency impact…'}</p>;
  return <div className="space-y-2 text-[13px] text-[#334568]">
    {Object.keys(current.dependency_counts).length>0 && <p>{Object.entries(current.dependency_counts)
      .map(([k,n])=>k.replace(/_/g,' ')+': '+n).join(' · ')}</p>}
    {!current.dependencies.length && <p>No recorded links visible.</p>}
    <ul className="max-h-72 overflow-y-auto">{current.dependencies.map((d,i)=>{
      const target=link(d.kind,d.id);
      return <li key={d.kind+d.id+d.relation+i} className="border-b border-[#E3EAF3] py-2">{target?<a className="text-[#275D9C] underline" href={target}>{d.label}</a>:d.label}
        <small className="block text-[12px] text-[#657794]">{d.kind.replace(/_/g,' ')} · {d.relation.replace(/_/g,' ')}</small></li>;
    })}</ul>
    {offsets.length>1 && <Button type="button" size="sm" variant="secondary" onClick={()=>setOffsets(offsets.slice(0,-1))}>Previous links</Button>}
    {current.next_dependency_offset!=null && <Button type="button" size="sm" variant="secondary"
      onClick={()=>setOffsets([...offsets,current.next_dependency_offset!])}>Next links</Button>}
  </div>;
}
