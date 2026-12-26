import React from 'react';
import { Search } from 'lucide-react';
import { Button } from './Button';

export function SearchField({ label, value, onChange, placeholder, id, maxLength = 256 }: {
  label: string; value: string; onChange: (value: string) => void; placeholder: string; id?: string; maxLength?: number;
}) {
  return <div className="relative min-w-0">
    <Search size={15} aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-fx-muted" />
    <input id={id} type="search" aria-label={label} className="fx-input w-full !pl-9" value={value}
      placeholder={placeholder} maxLength={maxLength} onChange={e => onChange(e.target.value)}
      onKeyDown={e => { if (e.key === 'Enter') e.preventDefault(); }} />
  </div>;
}

export function PickerResults<T>({ rows, rowKey, render, empty, page, pageCount, onPage, name }: {
  rows: T[]; rowKey: (row: T) => React.Key; render: (row: T) => React.ReactNode; empty: string;
  page: number; pageCount: number; onPage: (page: number) => void; name: string;
}) {
  return <div className="space-y-2">
    <div className="max-h-52 overflow-y-auto rounded-lg border border-[#E3EAF3] divide-y divide-[#E3EAF3]">
      {rows.length ? rows.map(row => <React.Fragment key={rowKey(row)}>{render(row)}</React.Fragment>) :
        <p className="p-3 text-[12px] text-fx-muted">{empty}</p>}
    </div>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <Button type="button" variant="secondary" size="sm" aria-label={'Previous ' + name + ' page'}
        disabled={page <= 0} onClick={() => onPage(page - 1)}>Previous</Button>
      <span className="text-[12px] text-fx-muted" aria-live="polite">Page {page + 1} of {pageCount}</span>
      <Button type="button" variant="secondary" size="sm" aria-label={'Next ' + name + ' page'}
        disabled={page + 1 >= pageCount} onClick={() => onPage(page + 1)}>Next</Button>
    </div>
  </div>;
}
