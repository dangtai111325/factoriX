import React from 'react';
import { starters } from '../../../features/dashboard/studioGuidance';
import type { WidgetTypeDef } from '../../../features/dashboard/types';

export function FirstWidget({ defs, add }: { defs: Map<string, WidgetTypeDef>; add: (d: WidgetTypeDef) => void }) {
  return (
    <div className="max-w-md rounded-xl border border-dashed px-6 py-5 text-left"
      style={{ borderColor: 'var(--dash-border)', color: 'var(--dash-text-muted)', background: 'var(--dash-surface)' }}>
      <h3 className="text-base font-semibold" style={{ color: 'var(--dash-text)' }}>Start with a widget</h3>
      <p className="mt-1 text-sm">Pick a task, then choose a signal or Data Model field in Data.</p>
      <div className="mt-3 grid gap-2">
        {starters.map(({ type, task, example }) => {
          const def = defs.get(type);
          return def && <button key={type} type="button" onClick={() => add(def)}
            className="pointer-events-auto rounded-lg border border-slate-300 bg-white px-3 py-2 text-left hover:border-blue-500 hover:bg-blue-50 focus-visible:ring-2 focus-visible:ring-blue-600">
            <span className="block text-sm font-semibold text-slate-900">{task} · {def.label}</span>
            <span className="text-xs text-slate-600">{example}</span>
          </button>;
        })}
      </div>
      <p className="mt-3 text-xs">Or drag a widget here. Preview the result, save the draft and publish when ready.</p>
    </div>
  );
}

export function EmptySymbols({ hint, choose }: { hint: string; choose: (term: string) => void }) {
  return (
    <div className="p-2 text-xs text-[#465977] space-y-2" role="status">
      <p>{hint}</p>
      <button type="button" onClick={() => choose('')} className="rounded border border-slate-300 px-2 py-1.5 font-semibold hover:bg-slate-50">
        Clear filters and show all
      </button>
      <p>Try a tag or equipment name</p>
      <div className="flex flex-wrap gap-1">
        {['PT', 'FT', 'van', 'bẫy hơi'].map(term => <button type="button" key={term}
          className="rounded border border-slate-300 px-2 py-1 text-blue-800 hover:bg-blue-50"
          onClick={() => choose(term)}>{term}</button>)}
      </div>
    </div>
  );
}
