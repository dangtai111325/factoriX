import React,{useEffect,useState} from 'react';
import {getRuleFunctions} from './api';
type Catalog = Awaited<ReturnType<typeof getRuleFunctions>>;
export function FunctionReference() {
  const [open,setOpen]=useState(false),[catalog,setCatalog]=useState<Catalog|null>(null),[error,setError]=useState('');
  useEffect(()=>{
    if(!open)return;
    let active=true;
    setCatalog(null);setError('');
    getRuleFunctions().then(c=>{if(active)setCatalog(c);}).catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;};
  },[open]);
  return <div className="text-sm"><button type="button" aria-expanded={open} className="fx-btn-secondary" onClick={()=>setOpen(!open)}>Functions</button>
    {open && <section aria-label="Formula functions" className="max-h-72 overflow-y-auto space-y-2 p-2">
      {error && <p role="alert">{error}</p>}{!error && !catalog && <p role="status">Loading functions…</p>}
      {catalog && <><dl>{catalog.functions.map(f=><div className="border-b py-1" key={f.name}><dt><code>{f.signature}</code> · {f.group}</dt><dd>{f.description}</dd></div>)}</dl>
      {catalog.examples.length>0 && <ul>{catalog.examples.map(e=><li key={e.expr}>{e.label} · <code>{e.expr}</code></li>)}</ul>}</>}
    </section>}
  </div>;
}
