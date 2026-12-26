import React, {useEffect,useState} from 'react';
import {Button} from '../../components/common/Button';
import {ScanSearch,Calculator} from 'lucide-react';
import {api} from '../../api/client';
import type {Source} from './api';
import {SourceInspector} from './SourceInspector';

export function InspectAction({signalId,modelId,path,revision}:{signalId?:string;modelId?:string;path?:string;revision?:number}) {
  const [open,setOpen]=useState(false), [resolved,setResolved]=useState<string|null>(null),[error,setError]=useState('');
  useEffect(()=>{
    setResolved(null);setError('');
    if(!open || signalId || !modelId || !path)return;
    const ctrl=new AbortController(), query=new URLSearchParams({kind:'model_field',model_id:modelId,field_path:path,limit:'1'});
    api<{items:Source[]}>('/api/v1/data-sources?'+query,{signal:ctrl.signal}).then(r=>{
      if(ctrl.signal.aborted)return;
      const source=r.items[0];
      if(!source || (revision!==undefined && source.revision!==revision))setError('The field changed or is unavailable. Reload the model.');
      else setResolved(source.point_id);
    }).catch(e=>{if(!ctrl.signal.aborted)setError(e.message);});
    return ()=>ctrl.abort();
  },[open,signalId,modelId,path,revision]);
  const id=signalId || resolved;
  return <><Button type="button" size="sm" variant="ghost" icon={modelId?<Calculator size={14}/>:<ScanSearch size={14}/>} onClick={()=>{setOpen(true);}}
    aria-label={modelId?'Explain field calculation':'Inspect source'}>{modelId?'Calculation':'Inspect source'}</Button>
    {open && id && <SourceInspector pointId={id} initialTab={modelId?'Calculation':'Overview'} onClose={()=>setOpen(false)}/>}
    {open && !id && <span role="status">{error || 'Resolving field…'} <Button size="sm" variant="ghost" onClick={()=>setOpen(false)} type="button">Close</Button></span>}</>;
}
