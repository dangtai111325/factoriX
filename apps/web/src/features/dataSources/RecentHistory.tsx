import React,{useEffect,useState} from 'react';
import {queryHistorianSeries,type HistorianSeriesResult} from '../../lib/storagePhysicalApi';
import {serverNowMs} from '../../lib/serverClock';
import type {Source} from './api';

export function RecentHistory({source}:{source:Source}) {
  const [answer,setAnswer]=useState<{series?:HistorianSeriesResult;error?:string}>();
  useEffect(()=>{
    const ctrl=new AbortController(),end=serverNowMs();
    const token=source.kind==='signal'?source.point_id:'mod:'+source.model_id+':'+source.field_path;
    setAnswer(undefined);
    queryHistorianSeries({sources:[token],start:new Date(end-3600000).toISOString(),end:new Date(end).toISOString(),
      mode:source.capabilities.history_modes.includes('operational')?'operational':'recorded',
      resolution:'auto',max_points:100},ctrl.signal)
      .then(r=>{if(!ctrl.signal.aborted)setAnswer({series:r.series_list[0]});})
      .catch(e=>{if(!ctrl.signal.aborted)setAnswer({error:e.message});});
    return ()=>ctrl.abort();
  },[source]);
  if(!answer)return <p role="status">Loading the last hour…</p>;
  if(answer.error)return <p role="alert">{answer.error}</p>;
  const series=answer.series;
  if(!series?.points.length)return <p>No retained samples in the last hour.</p>;
  const points=series.points.map(p=>({t:Date.parse(p.ts),v:typeof p.value==='number' && p.quality==='GOOD'?p.value:null}));
  const valid=points.filter((p):p is {t:number;v:number}=>Number.isFinite(p.t)&&p.v!==null&&Number.isFinite(p.v));
  if(!valid.length)return <p>Last hour · {series.total} samples. No good numeric values to plot.</p>;
  const ts=points.filter(p=>Number.isFinite(p.t)).map(p=>p.t), t0=Math.min(...ts), dt=Math.max(1,Math.max(...ts)-t0);
  const min=Math.min(...valid.map(p=>p.v)),max=Math.max(...valid.map(p=>p.v));
  let fresh=true;const commands=points.map(p=>{
    if(p.v===null || !Number.isFinite(p.v) || !Number.isFinite(p.t)){fresh=true;return '';}
    const move=fresh;fresh=false;
    return (move?'M':'L')+(5+(p.t-t0)/dt*290)+' '+(max===min?35:65-(p.v-min)/(max-min)*60);
  }).join(' ');
  return <figure className="my-3"><figcaption>Last hour · {series.total} samples · {min}–{max} {source.unit}</figcaption>
    <svg role="img" aria-label="Recent good numeric samples" viewBox="0 0 300 70" className="w-full max-h-36 bg-slate-50">
      <path d={commands} fill="none" stroke="#134074" strokeWidth="2"/>
      {valid.length===1 && <circle cx={5+(valid[0].t-t0)/dt*290} cy="35" r="3" fill="#134074"/>}</svg>
    <small>{new Date(t0).toLocaleTimeString()} – {new Date(Math.max(...ts)).toLocaleTimeString()}</small></figure>;
}
