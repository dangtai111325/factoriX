import { formatValue } from '../../lib/format';
import { useEffect, useRef, useState } from 'react';
import { Activity, Database, History, X } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { InlineNotice } from '../../components/common/InlineNotice';
import { StatusBadge } from '../../components/common/StatusBadge';
import { ModalPortal } from '../../components/modals/ModalPortal';
import { useDialogA11y } from '../../components/modals/useDialogA11y';
import {ApiError} from '../../api/client';
import {preview,type Point} from './explorerApi';

/** Every tab revalidates the selected integration credential / grant. */
export function AppPointInspector({applicationId,pointId,canReadLatest,canHistory,onDenied,onClose}:{
  applicationId:string;pointId:string;canReadLatest:boolean;canHistory:boolean;onDenied:()=>void;onClose:()=>void;
}) {
  const dialog = useRef<HTMLElement>(null);
  useDialogA11y(true, dialog, onClose);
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
  const icons = { Source: Database, Latest: Activity, History };
  return <ModalPortal>
    <div className="fixed inset-0 z-50 bg-black/30" onClick={onClose} />
    <aside ref={dialog} role="dialog" aria-modal="true" aria-label="Application point inspector"
      className="fixed inset-y-0 right-0 z-50 w-full overflow-y-auto border-l border-fx-border bg-white p-5 text-[13px] text-fx-body shadow-lg sm:max-w-lg">
      <header className="flex items-center justify-between gap-2">
        <h2 className="text-[14px] font-semibold text-fx-ink">Application point inspector</h2>
        <Button variant="secondary" size="sm" icon={<X size={14} />} onClick={onClose}>Close</Button>
      </header>
      <nav aria-label="Application inspector sections" className="my-3 flex gap-1 border-b border-fx-border pb-3">
        {(['Source','Latest','History'] as const).filter(t => t === 'Source' || (t === 'Latest' ? canReadLatest : canHistory))
          .map(t => {
            const Icon = icons[t];
            return <Button key={t} size="sm" variant={t === tab ? 'secondary' : 'ghost'} icon={<Icon size={14} />}
              aria-pressed={t === tab} onClick={() => setTab(t)}>{t}</Button>;
          })}
      </nav>
      {!current && <p role="status">Loading permitted data…</p>}
      {current?.error && <InlineNotice>{current.error}</InlineNotice>}
      {current?.data && <dl>
        {Object.entries(current.data).map(([label, value]) => <div key={label}
          className="grid grid-cols-[7rem_minmax(0,1fr)] items-center gap-3 border-b border-fx-border py-2">
          <dt className="text-[12px] capitalize text-fx-muted">{label.replace(/_/g, ' ')}</dt>
          <dd className="break-words">
            {value == null ? 'Unavailable' : ['quality', 'freshness'].includes(label)
              ? <StatusBadge status={String(value)} label={value === 'FRESH' ? 'Fresh' : undefined} />
              : label === 'usable' ? (value ? 'Yes' : 'No')
              : label === 'value' ? <span className="font-semibold">{formatValue(value)}
                  {typeof current?.data?.unit === 'string' && current?.data?.unit && <span className="ml-1 text-[0.85em] font-medium">{' '}{current?.data?.unit}</span>}
                </span>
              : /(_id| ID|Origin|Asset)$/.test(label) ? <code className="text-[12px]">{String(value)}</code>
              : typeof value === 'object' ? JSON.stringify(value) : String(value)}
          </dd>
        </div>)}
      </dl>}
    </aside>
  </ModalPortal>;
}
