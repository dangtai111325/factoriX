import { Button } from '../../components/common/Button';
import { ArrowLeft, Search, ScanSearch, Network, Map as MapIcon } from 'lucide-react';
import React, {useEffect,useMemo,useState} from 'react';
import {ReactFlow,Controls,Background,MiniMap,Position,MarkerType} from '@xyflow/react';
import {api} from '../../api/client';
import {useCatalogSync} from '../../lib/catalogSync';
import {useAuth} from '../../features/auth';
import {SharedSourcePicker} from '../../features/dataSources/SharedSourcePicker';
import {SourceInspector} from '../../features/dataSources/SourceInspector';
import type {Source,Evidence} from '../../features/dataSources/api';

export function PointGraph({mode,assetId,originId,initialPointId}:{mode:'Data flow'|'Dependencies';assetId?:string;originId?:string;initialPointId?:string}) {
  const [source,setSource]=useState<Pick<Source,'point_id'|'label'>|null>(initialPointId?{point_id:initialPointId,label:'point'}:null), [history,setHistory]=useState<Pick<Source,'point_id'|'label'>[]>([]);
  const [record,setRecord]=useState<{id:string;e?:Evidence;error?:string}>(), [inspect,setInspect]=useState(false);
  const [pick,setPick]=useState(!initialPointId),[map,setMap]=useState(false),[limit,setLimit]=useState(20);
  const [direction,setDirection]=useState('both'),[opened,setOpened]=useState<Set<string>>(new Set());
  const [requestedOffset,setRequestedOffset]=useState<{id:string;offset:number}|null>(null);
  const id=source?.point_id;
  const [generation, setGeneration] = useState(0);
  const { state: auth } = useAuth();
  const identity = auth.status === 'authenticated' ? JSON.stringify([auth.user.tenant_id, auth.user.admin_id, auth.user.role]) : '';
  useCatalogSync(['resources', 'signals', 'data_models', 'dashboards', 'storage', 'edge'], () => {
    setRecord(undefined); setRequestedOffset(null); setGeneration(n => n + 1);
  });
  useEffect(()=>{
    if(!id || requestedOffset?.id!==id)return;
    const ctrl=new AbortController();
    api<Evidence>('/api/v1/data-sources/'+encodeURIComponent(id)+'/inspect?dependency_offset='+requestedOffset.offset,{signal:ctrl.signal})
      .then(next=>{if(!ctrl.signal.aborted)setRecord(previous=>{
        if(previous?.id!==id || !previous.e)return previous;
        if(previous.e.source.revision!==next.source.revision)return {id,e:next};
        const links=new Map([...previous.e.dependencies,...next.dependencies].map(d=>[JSON.stringify([d.kind,d.id,d.relation,d.label]),d]));
        return {id,e:{...next,dependencies:[...links.values()]}};
      });}).catch(e=>{if(!ctrl.signal.aborted)setRecord({id,error:e.message});});
    return ()=>ctrl.abort();
  },[id,requestedOffset,identity,generation]);
  useEffect(()=>{
    if (!id) return;
    const controller=new AbortController();
    setRecord(undefined);setInspect(false);setLimit(20);setOpened(new Set());setRequestedOffset(null);
    api<Evidence>('/api/v1/data-sources/'+encodeURIComponent(id)+'/inspect',{signal:controller.signal})
      .then(e=>{if(!controller.signal.aborted)setRecord({id,e});})
      .catch(e=>{if(!controller.signal.aborted)setRecord({id,error:e.message});});
    return ()=>controller.abort();
  },[id,identity,generation]);
  const evidence=record?.id===id?record?.e:undefined;
  const graph=useMemo(()=>{
    if(!evidence)return {nodes:[],edges:[],total:0};
    const center=evidence.source;
    const links=evidence.dependencies.filter(d=>mode==='Dependencies'||['input','collected_by','recorded_by','used_by'].includes(d.relation));
    const incoming=(d:typeof links[number])=>['input','collected_by'].includes(d.relation);
    const matching=links.filter(d=>direction==='both' || (direction==='upstream')===incoming(d));
    const left=matching.filter(incoming),right=matching.filter(d=>!incoming(d));
    const ordered=mode==='Data flow'?[...left,...right]:matching;
    const shown=ordered.slice(0,limit);
    const nodes=[{id:center.point_id,position:{x:360,y:0},data:{label:center.label},sourcePosition:Position.Right,targetPosition:Position.Left}];
    const edges=[];let before=0,after=0;
    if(mode==='Data flow'){
      const groups=Array.from(new Set(ordered.map(d=>d.kind+':'+d.relation)));
      for(const group of groups){
        const members=ordered.filter(d=>d.kind+':'+d.relation===group);
        const input=incoming(members[0]), n='group:'+group, index=input?before++:after++;
        nodes.push({id:n,position:{x:input?90:630,y:index*88},data:{label:members[0].kind+' · '+members.length},
          sourcePosition:Position.Right,targetPosition:Position.Left});
        edges.push({id:n,source:input?n:center.point_id,target:input?center.point_id:n,
          label:members[0].relation.replace(/_/g,' '),markerEnd:{type:MarkerType.ArrowClosed}});
        if(!opened.has(group))continue;
        for(const link of members.slice(0,limit)){
          const nid=link.kind+':'+link.id;
          if(!nodes.some(node=>node.id===nid))nodes.push({id:nid,position:{x:input?-200:920,y:(input?before++:after++)*76},
            data:{label:link.label},sourcePosition:Position.Right,targetPosition:Position.Left});
          edges.push({id:n+'-'+nid,source:input?nid:n,target:input?n:nid,label:'',markerEnd:{type:MarkerType.ArrowClosed}});
        }
      }
      return {nodes,edges,total:ordered.length};
    }
    for(const link of shown){
      const upstream=incoming(link), nid=link.kind+':'+link.id;
      if(!nodes.some(n=>n.id===nid)){
        const index=upstream?before++:after++;
        nodes.push({id:nid,position:{x:upstream?0:720,y:index*76},
          data:{label:link.label+' · '+link.kind},sourcePosition:Position.Right,targetPosition:Position.Left});
      }
      edges.push({id:nid+':'+link.relation,source:upstream?nid:center.point_id,target:upstream?center.point_id:nid,
        label:link.relation.replace(/_/g,' '),markerEnd:{type:MarkerType.ArrowClosed}});
    }
    return {nodes,edges,total:matching.length};
  },[evidence,mode,limit,opened,direction]);
  const choose=(next:Source)=>{if(source&&source.point_id!==next.point_id)setHistory(old=>[...old,source]);setSource(next);setPick(false);};
  return <section className="space-y-3">
    <div className="flex flex-wrap items-center gap-2">
      {history.length>0 && <Button type="button" size="sm" variant="secondary" icon={<ArrowLeft size={14}/>} onClick={()=>{setSource(history[history.length-1]);setHistory(history.slice(0,-1));}}>Back</Button>}
      {source && <><Button type="button" size="sm" variant="secondary" icon={<Search size={14}/>} onClick={()=>setPick(!pick)}>Choose source</Button>
        <Button type="button" size="sm" variant="secondary" icon={<ScanSearch size={14}/>} onClick={()=>setInspect(true)}>Inspect {evidence?.source.label || source.label}</Button></>}
      {evidence && <select className="h-8 rounded-control border border-[#D4DFEC] bg-white px-2 text-[12px] text-[#334568]" aria-label="Direction" value={direction} onChange={e=>setDirection(e.target.value)}>
        <option value="both">Both directions</option><option value="upstream">Upstream</option><option value="downstream">Downstream</option></select>}
      {mode==='Data flow' && evidence && [...new Set(evidence.dependencies.map(d=>d.kind+':'+d.relation))].map(g=>
        <Button key={g} type="button" size="sm" variant="secondary" icon={<Network size={14}/>} aria-pressed={opened.has(g)}
          onClick={()=>setOpened(old=>{const n=new Set(old);if(n.has(g))n.delete(g);else n.add(g);return n;})}>
          {opened.has(g)?'Collapse':'Expand'} {g.split(':')[0]}</Button>)}
      {evidence && <Button type="button" size="sm" variant="secondary" icon={<MapIcon size={14}/>} aria-pressed={map} onClick={()=>setMap(!map)}>Minimap</Button>}
    </div>
    {evidence && <p className="text-xs text-fx-muted">{evidence.source.origin_label} · {evidence.source.label} · {graph.total} matching {graph.total === 1 ? 'link' : 'links'} loaded</p>}
    {pick && <SharedSourcePicker assetId={assetId} originId={originId} onChoose={s=>choose(s[0])}/>}
    {id && !evidence && <p role="status">{record?.id===id&&record.error?record.error:'Loading source links…'}</p>}
    {evidence && <><div className="h-[520px] overflow-hidden rounded-lg border border-[#D4DFEC] bg-[#F8FAFC] text-[13px]"><ReactFlow key={id+mode} nodes={graph.nodes} edges={graph.edges}
      fitView fitViewOptions={{padding:0.18,maxZoom:1.15}} nodesConnectable={false} nodesDraggable={false}
      onNodeDoubleClick={(_,n)=>{if(n.id.startsWith('group:')){const g=n.id.slice(6);setOpened(old=>{const next=new Set(old);if(next.has(g))next.delete(g);else next.add(g);return next;});}
        else if(n.id===id)setInspect(true);else{
        const link=evidence.dependencies.find(d=>n.id===d.kind+':'+d.id);
        if(link && ['signal','model_field'].includes(link.kind)) {
          setHistory(old=>source?[...old,source]:old);setSource({point_id:link.id,label:link.label});}
      }}}><Controls/>{map&&<MiniMap/>}<Background/></ReactFlow></div>
      {!graph.total && <p>No recorded links visible for this source.</p>}
      {graph.total>limit && <button type="button" className="fx-btn-secondary" onClick={()=>setLimit(limit+20)}>Show more links</button>}
    </>}
    {evidence?.next_dependency_offset!=null && id && <Button type="button" size="sm" variant="secondary"
      onClick={()=>{setLimit(n=>n+50);setRequestedOffset({id,offset:evidence.next_dependency_offset!});}}>Load more linked objects</Button>}
    {inspect && id && <SourceInspector pointId={id} onClose={()=>setInspect(false)}/>}
  </section>;
}
