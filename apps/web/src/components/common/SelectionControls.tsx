import React, { useMemo, useState } from 'react';
import { Button } from './Button';
import { Checkbox } from './FormControls';
import { SearchField } from './SearchPicker';

export function MultiSelect({ label, options, value, onChange }: {
  label: string; options: { id: string; label: string }[]; value: string[]; onChange: (value: string[]) => void;
}) {
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(0);
  const filtered = useMemo(() => options.filter(o => o.label.toLowerCase().includes(query.trim().toLowerCase())), [options, query]);
  const count = Math.max(1, Math.ceil(filtered.length / 50));
  const current = Math.min(page, count - 1);
  const names = new Map(options.map(o => [o.id, o.label]));
  return <fieldset className="space-y-2">
    <legend className="text-[13px] font-semibold">{label}</legend>
    <SearchField label={'Search ' + label} placeholder="Search name or path" value={query} onChange={q => { setQuery(q); setPage(0); }} />
    <div className="max-h-48 overflow-auto rounded-control border border-fx-border">
      {filtered.slice(current * 50, (current + 1) * 50).map(o => <label key={o.id} className="flex items-center gap-2 px-2 py-1.5 text-[13px]">
        <Checkbox checked={value.includes(o.id)} onChange={e => onChange(e.target.checked ? [...value, o.id] : value.filter(id => id !== o.id))} />{o.label}</label>)}
      {!filtered.length && <p className="p-2 text-xs text-fx-muted">No matching entries.</p>}
    </div>
    {count > 1 && <div className="flex items-center gap-2 text-xs"><Button size="sm" variant="outline" disabled={!current} onClick={() => setPage(current - 1)}>Previous</Button>
      <span>Page {current + 1} of {count}</span><Button size="sm" variant="outline" disabled={current + 1 >= count} onClick={() => setPage(current + 1)}>Next</Button></div>}
    <div className="flex flex-wrap gap-1">{value.map(id => <button type="button" key={id} className="rounded bg-fx-bg-soft px-2 py-1 text-xs"
      onClick={() => onChange(value.filter(x => x !== id))} aria-label={'Remove ' + (names.get(id) || id)}>{names.get(id) || id} ×</button>)}</div>
  </fieldset>;
}
export function FilterBar({ children }: { children: React.ReactNode }) {
  return <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">{children}</div>;
}
export function PageHeader({ title, subtitle, action }: { title: string; subtitle?: string; action?: React.ReactNode }) {
  return <header className="flex flex-wrap items-center justify-between gap-3"><div className="min-w-0"><h1 className="fx-page-title break-words">{title}</h1>
    {subtitle && <p className="fx-page-subtitle">{subtitle}</p>}</div>{action}</header>;
}
